"""Capture on audio and keyboard threads. Qt never defines a recording boundary."""

import asyncio
import threading
from collections import deque
from concurrent.futures import Future
from time import monotonic_ns

from . import audio, audio_devices
from .agent import NoSpeech, UserError

PRE_ROLL_MS = 300
SECOND = 1_000_000_000
VAD_FRAME_MS = 20
VAD_ONSET_FRAMES = 3
VAD_SILENCE_MS = 1000
VAD_MIN_SPEECH_MS = 100
VAD_MAX_SECONDS = audio.ASR_SECONDS


class Take(threading.Event):
    """One press or VAD utterance. The release timestamp is final."""

    def __init__(self, down, seconds, *, continuous=False):
        super().__init__()
        self.down = down
        self.up = None
        self.seconds = min(seconds, audio.ASR_SECONDS)
        self.continuous = continuous
        self.last_voice_byte = 0
        self.result = Future()
        # The audio worker is the sole producer, even when the Qt waiter cancels.
        self.result.set_running_or_notify_cancel()
        self.discarded = False
        self.level = None
        # Interim previews read the growing take. The final WAV is unaffected.
        self.draft = audio.Draft()
        self._edge = threading.Lock()

    def _set_up(self, when=None):
        if self.up is None:
            self.up = monotonic_ns() if when is None else when
            super().set()

    def set(self):
        with self._edge:
            self._set_up()

    def complete(self, pcm, rate, *, up_ns=None):
        with self._edge:
            self._set_up(up_ns)
            if not self.discarded and not self.result.done():
                self.result.set_result((pcm, rate))
                return True
        pcm.clear()
        return False

    def fail(self, message):
        with self._edge:
            self._set_up()
            if not self.result.done():
                self.result.set_exception(UserError(message))

    def discard(self):
        with self._edge:
            self.discarded = True
            self._set_up()
            if not self.result.done():
                self.result.set_result((None, 0))

    async def recording(self, level):
        if self.discarded:
            raise NoSpeech("录音已取消")
        loop = asyncio.get_running_loop()
        self.level = lambda value: loop.call_soon_threadsafe(level, value)
        try:
            async with asyncio.timeout(self.seconds + 2):
                pcm, rate = await asyncio.wrap_future(self.result)
            if self.discarded or pcm is None:
                if pcm is not None:
                    pcm.clear()
                raise NoSpeech("录音已取消")
            return await asyncio.to_thread(_encode, pcm, rate)
        except asyncio.CancelledError:
            self.discard()
            raise
        except TimeoutError:
            self.set()
            raise UserError("录音超时，整段已取消，请重试") from None
        finally:
            self.level = None


def _encode(pcm, rate):
    try:
        return audio.encode_speech(pcm, rate)
    finally:
        pcm.clear()


class PreRoll:
    """One device generation. Idle history never crosses another take's release."""

    def __init__(self, rate):
        self.rate = rate
        self.capacity = rate * PRE_ROLL_MS // 1000 * 2
        self.history = bytearray()
        self.takes = deque()
        self.pcm = None
        self.prefix = 0
        self.last_level = 0

    def _remember(self, samples):
        self.history.extend(samples)
        if len(self.history) > self.capacity:
            del self.history[: -self.capacity]

    def _finish(self, take):
        held = len(self.pcm) - self.prefix
        byte_limit = audio.ASR_BYTES - audio.WAV_HEADER_BYTES
        limit = min(audio.ASR_SECONDS * self.rate * 2, byte_limit)
        if held > take.seconds * self.rate * 2:
            take.fail(f"录音达到 {take.seconds} 秒上限，整段已取消，请缩短后重试")
        elif held > limit:
            take.fail("录音超过 DeepSeek 的 8 MiB 上限，整段已取消，请缩短后重试")
        elif take.up is not None:
            # A full-length hold takes priority over optional pre-roll.
            if len(self.pcm) > limit:
                del self.pcm[: len(self.pcm) - limit]
            take.complete(self.pcm, self.rate)

    def feed(self, data, end_ns):
        """Split only at physical key edges, including edges inside a driver packet."""
        if not data or len(data) % 2:
            raise UserError("麦克风丢失音频，整段已取消，请重试")

        def boundary(when):
            frames_after = round((end_ns - when) * self.rate / SECOND)
            return max(0, min(len(data), len(data) - frames_after * 2))

        offset = 0
        while self.takes:
            take = self.takes[0]
            if take.down > end_ns:
                break
            if self.pcm is None:
                start = max(offset, boundary(take.down))
                self._remember(data[offset:start])
                self.pcm, self.history = self.history, bytearray()
                self.prefix = len(self.pcm)
                take.draft.pcm, take.draft.rate = self.pcm, self.rate
                offset = start
            up = take.up
            finished = up is not None and up <= end_ns
            stop = max(offset, boundary(up)) if finished else len(data)
            if not take.discarded and not take.result.done():
                level = take.level
                self.pcm.extend(data[offset:stop])
                if finished or len(self.pcm) - self.prefix > min(
                    take.seconds * self.rate * 2, audio.ASR_BYTES - audio.WAV_HEADER_BYTES
                ):
                    self._finish(take)
                elif level and end_ns - self.last_level >= SECOND // audio.BLOCKS_PER_SECOND:
                    self.last_level = end_ns
                    level(min(1.0, (audio.amplitude(data) / 4200) ** 0.6))
            if not finished:
                if take.discarded or take.result.done():
                    self.pcm.clear()
                    self.prefix = 0
                return
            self.takes.popleft()
            self.pcm = None
            offset = stop
        self._remember(data[offset:])

    def clear(self, reason):
        self.history.clear()
        self.pcm = None
        while self.takes:
            self.takes.popleft().fail(reason)


class VadSegmenter:
    """Adaptive noise-floor VAD segmenter with 300 ms pre-roll and post-speech silence."""

    def __init__(self, rate: int):
        self.rate = rate
        self.frame_bytes = max(2, (rate * VAD_FRAME_MS // 1000) * 2)
        self.pre_roll_bytes = (rate * PRE_ROLL_MS // 1000) * 2
        self.pending = bytearray()
        self.pre_roll = bytearray()
        self.onset_buf = bytearray()
        self.onset_count = 0
        self.onset_strong = 0
        self.noise_floor = 55.0
        self.take: Take | None = None
        self.pcm: bytearray | None = None
        self.speech_ms = 0
        self.silence_ms = 0
        self.last_level_ns = 0

    @property
    def onset_threshold(self) -> float:
        return max(180.0, self.noise_floor * 2.8 + 80.0)

    @property
    def sustain_threshold(self) -> float:
        return max(115.0, self.noise_floor * 1.85 + 45.0)

    def _voice_continues(self, rms: float) -> bool:
        # After a confident onset, follow softer syllables above the room floor.
        # Keep the stricter onset filter for isolated clicks and short coughs.
        if self.speech_ms < VAD_MIN_SPEECH_MS:
            return rms >= self.sustain_threshold
        return rms >= max(55.0, self.noise_floor * 1.45 + 10.0)

    def _remember_pre_roll(self, samples: bytes | bytearray):
        self.pre_roll.extend(samples)
        if len(self.pre_roll) > self.pre_roll_bytes:
            del self.pre_roll[: -self.pre_roll_bytes]

    def _clear_active(self):
        self.take = None
        self.pcm = None
        self.speech_ms = 0
        self.silence_ms = 0

    def reset(self):
        if self.take is not None and not self.take.result.done():
            self.take.discard()
        self._clear_active()
        self.onset_buf.clear()
        self.onset_count = 0
        self.onset_strong = 0
        self.pending.clear()
        self.pre_roll.clear()

    def feed(self, data: bytes, end_ns: int, *, max_seconds: int = VAD_MAX_SECONDS):
        """Process audio packets into `(started_takes, level_updates)` without blocking."""
        if not data or len(data) % 2:
            return (), ()
        self.pending.extend(data)
        total_frames = len(self.pending) // self.frame_bytes
        if not total_frames:
            return (), ()
        started_takes = []
        levels = []
        frame_ns = SECOND * VAD_FRAME_MS // 1000
        first_end = end_ns - (total_frames - 1) * frame_ns
        limit_seconds = min(max_seconds, VAD_MAX_SECONDS, audio.ASR_SECONDS)
        byte_limit = min(limit_seconds * self.rate * 2, audio.ASR_BYTES - audio.WAV_HEADER_BYTES)

        for idx in range(total_frames):
            chunk = bytes(self.pending[idx * self.frame_bytes : (idx + 1) * self.frame_bytes])
            chunk_end = first_end + idx * frame_ns
            rms = audio.amplitude(chunk)
            scaled = min(1.0, (rms / 4200) ** 0.6)

            if self.take is None:
                if chunk_end - self.last_level_ns >= SECOND // audio.BLOCKS_PER_SECOND:
                    self.last_level_ns = chunk_end
                    levels.append((None, scaled))
                onset = self.onset_threshold
                sustain = self.sustain_threshold
                if rms >= sustain and (self.onset_count > 0 or rms >= onset):
                    self.onset_buf.extend(chunk)
                    self.onset_count += 1
                    if rms >= onset:
                        self.onset_strong += 1
                    if self.onset_count >= VAD_ONSET_FRAMES and self.onset_strong >= 2:
                        pcm = bytearray(self.pre_roll)
                        pcm.extend(self.onset_buf)
                        self.pre_roll.clear()
                        self.onset_buf.clear()
                        take = Take(chunk_end, limit_seconds, continuous=True)
                        take.draft.pcm, take.draft.rate = pcm, self.rate
                        take.last_voice_byte = len(pcm)
                        self.take = take
                        self.pcm = pcm
                        self.speech_ms = self.onset_count * VAD_FRAME_MS
                        self.silence_ms = 0
                        self.onset_count = 0
                        self.onset_strong = 0
                        started_takes.append(take)
                    elif self.onset_count > VAD_ONSET_FRAMES:
                        # Single transient followed by low ambient sustain: bound onset_buf
                        # and allow noise_floor to adapt instead of accumulating stale audio.
                        self._remember_pre_roll(self.onset_buf)
                        self.onset_buf.clear()
                        self.onset_count = 0
                        self.onset_strong = 0
                        alpha = 0.12 if rms < self.noise_floor else 0.03
                        self.noise_floor = min(
                            900.0, max(25.0, (1.0 - alpha) * self.noise_floor + alpha * rms)
                        )
                else:
                    if self.onset_buf:
                        self._remember_pre_roll(self.onset_buf)
                        self.onset_buf.clear()
                        self.onset_count = 0
                        self.onset_strong = 0
                    alpha = 0.12 if rms < self.noise_floor else 0.03
                    self.noise_floor = min(
                        900.0, max(25.0, (1.0 - alpha) * self.noise_floor + alpha * rms)
                    )
                    self._remember_pre_roll(chunk)
                continue

            take = self.take
            if take.discarded or take.result.done():
                self._clear_active()
                self._remember_pre_roll(chunk)
                continue

            self.pcm.extend(chunk)
            if chunk_end - self.last_level_ns >= SECOND // audio.BLOCKS_PER_SECOND:
                self.last_level_ns = chunk_end
                levels.append((take, scaled))

            if self._voice_continues(rms):
                take.last_voice_byte = len(self.pcm)
                self.speech_ms += VAD_FRAME_MS
                self.silence_ms = 0
            else:
                self.silence_ms += VAD_FRAME_MS

            if self.silence_ms >= VAD_SILENCE_MS or len(self.pcm) >= byte_limit:
                pcm = self.pcm
                spoken_ms = self.speech_ms
                if self.silence_ms >= VAD_SILENCE_MS and len(pcm) >= self.pre_roll_bytes:
                    self._remember_pre_roll(pcm[-self.pre_roll_bytes :])
                self._clear_active()
                if take.last_voice_byte >= byte_limit:
                    take.fail("说话时间超过单次录音上限，请分段重试")
                elif spoken_ms < VAD_MIN_SPEECH_MS:
                    pcm.clear()
                    take.discard()
                else:
                    del pcm[byte_limit:]
                    take.complete(pcm, self.rate, up_ns=chunk_end)

        del self.pending[: total_frames * self.frame_bytes]
        return started_takes, levels


class WarmMicrophone:
    """The worker owns the native stream. Only short in-memory operations hold the lock."""

    def __init__(self):
        self._lock = threading.Lock()
        self._buffer = None
        self._vad = None
        self._stop = None
        self._workers = set()
        self._device = None
        self._endpoint = ""
        self._error = ""
        self._checking = False
        self._continuous = False
        self._on_take = None
        self._on_level = None
        self._hold_seconds = audio.ASR_SECONDS

    @property
    def status(self):
        if self._device is None:
            return ""
        if self._error:
            return "麦克风重连中"
        if self._continuous:
            return "持续聆听中 · 免提语音" if self._buffer else "正在启动持续聆听"
        return f"麦克风已就绪 · 预录 {PRE_ROLL_MS} ms" if self._buffer else "正在预热麦克风"

    def set_continuous(
        self, active: bool, *, on_take=None, on_level=None, seconds: int = audio.ASR_SECONDS
    ):
        with self._lock:
            self._continuous = active
            self._on_take = on_take if active else None
            self._on_level = on_level if active else None
            self._hold_seconds = seconds
            if not active and self._vad is not None:
                self._vad.reset()
                self._vad = None

    def configure(self, device):
        """None pauses capture, an empty string follows the system default."""
        if device == self._device:
            return
        if self._stop:
            self._stop.set()
        with self._lock:
            self._reset("麦克风已切换，录音已取消")
            self._device = device
            self._error = ""
            self._stop = None
        if device is not None:
            self._stop = threading.Event()
            worker = asyncio.create_task(asyncio.to_thread(self._run, device, self._stop))
            self._workers.add(worker)
            worker.add_done_callback(self._workers.discard)

    def press(self, seconds):
        with self._lock:
            if self._vad is not None:
                self._vad.reset()
            take = Take(monotonic_ns(), seconds)
            if self._buffer is None:
                take.fail(self._error or "麦克风尚未就绪，请稍后再按住说话")
            else:
                self._buffer.takes.append(take)
            return take

    def _reset(self, reason):
        if self._vad is not None:
            self._vad.reset()
        self._vad = None
        if self._buffer:
            self._buffer.clear(reason)
        self._buffer = None
        self._endpoint = ""

    def _run(self, device, stop):
        while not stop.is_set():
            try:
                with audio._MIC:
                    if stop.is_set():
                        return
                    with audio.open_packets(device) as (stream, rate):
                        buffer = PreRoll(rate)
                        vad = VadSegmenter(rate)
                        while not stop.is_set():
                            data, end_ns = stream.read_packet()
                            started_takes = ()
                            levels = ()
                            on_take = on_level = None
                            with self._lock:
                                if stop.is_set():
                                    return
                                buffer.feed(data, end_ns)
                                self._buffer = buffer
                                self._vad = vad
                                self._endpoint = stream.endpoint_key
                                self._error = ""
                                if self._continuous:
                                    if buffer.takes:
                                        if (
                                            vad.take is not None
                                            or vad.onset_count
                                            or vad.pending
                                            or vad.pre_roll
                                        ):
                                            vad.reset()
                                    else:
                                        on_take = self._on_take
                                        on_level = self._on_level
                                        started_takes, levels = vad.feed(
                                            data, end_ns, max_seconds=self._hold_seconds
                                        )
                            if on_take:
                                for take in started_takes:
                                    on_take(take)
                            for owner, value in levels:
                                cb = owner.level if owner is not None else None
                                if cb:
                                    cb(value)
                                elif on_level:
                                    on_level(value)
            except Exception as exc:  # noqa: BLE001 - never expose driver details
                message = (
                    str(exc) if isinstance(exc, UserError) else "麦克风不可用，请检查设备和权限"
                )
                with self._lock:
                    if stop.is_set():
                        return
                    self._error = message
                    self._reset(message)
                stop.wait(2)

    async def check_default(self):
        """Enumerate off the audio path. Never splice devices during a recording."""
        if self._device != "" or not self._endpoint or self._checking:
            return
        self._checking = True
        owner = self._stop
        try:
            devices = await asyncio.to_thread(audio_devices.enumerate_devices)
            # PortAudio can report a different default for each host API.
            # Don't reopen an active stream on an ambiguous snapshot.
            if sum(device.default for device in devices.inputs) != 1:
                return
            current = audio_devices.selected_input("", devices)
            with self._lock:
                if (
                    self._stop is not owner
                    or self._buffer is None
                    or self._buffer.takes
                    or (self._vad is not None and self._vad.take is not None)
                    or self._endpoint == current.key
                ):
                    return
                owner.set()
                self._reset("系统麦克风已更换")
                self._device = None
            self.configure("")
        except Exception:  # noqa: BLE001 - a transient lookup failure must not drop audio
            return
        finally:
            self._checking = False

    async def close(self):
        self.configure(None)
        if self._workers:
            await asyncio.gather(*self._workers)
