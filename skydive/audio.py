"""Microphone packet streams and whole-take WAV encoding. No audio files on disk."""

import asyncio
import io
import threading
import wave
from array import array
from contextlib import contextmanager
from queue import Empty, Full, Queue
from time import monotonic_ns

from . import audio_devices
from .agent import NoSpeech, UserError

_MIC = threading.Lock()


def _input_config(name):
    """Resolve a selection once so its address and stable key describe the same device."""
    address, key = None, ""
    if name or audio_devices.WINDOWS:
        device = audio_devices.selected_input(name, audio_devices.enumerate_devices())
        address, key = device.address, device.key
    if audio_devices.WINDOWS:
        return address, 16000, key

    import sounddevice as sd

    for rate in (16000, 24000, 22050, 32000, 48000, 44100):
        try:
            sd.check_input_settings(device=address, channels=1, dtype="int16", samplerate=rate)
            return address, rate, key
        except sd.PortAudioError:
            continue
    raise UserError("没有可用的麦克风")


def input_format(name):
    """Resolve the same endpoint for the meter and each new recording."""
    address, rate, _ = _input_config(name)
    return address, rate


class CaptureBuffer:
    """One stream, one reader. Native callbacks copy packets without waiting on the consumer."""

    def __init__(self, endpoint_key="", rate=16000):
        self.endpoint_key = endpoint_key
        self.rate = rate
        self.packets = Queue(maxsize=100)
        self.pending = bytearray()
        self.overrun = threading.Event()
        self.disconnected = threading.Event()
        self._last_end = 0

    def _put(self, packet):
        try:
            self.packets.put_nowait(packet)
        except Full:
            self.overrun.set()

    def disconnect(self):
        self.disconnected.set()
        self._put(None)  # Wake the reader, even when the device stops between packets.

    def receive(self):
        """miniaudio supplies signed samples, but no ADC clock."""
        while True:
            samples = yield
            end = monotonic_ns()
            if samples:
                self._put((samples.tobytes(), end))

    def portaudio(self, data, frames, timing, status):
        """Map PortAudio's stream-relative first sample to monotonic packet end time."""
        now = monotonic_ns()
        if status.input_overflow or len(data) != frames * 2:
            self.overrun.set()
            self._put(None)
            return
        if not frames:
            return
        duration = frames / self.rate
        # PortAudio's time base has an unspecified origin. Subtract within it,
        # then apply only the measured lag to the local callback arrival time.
        adc = timing.inputBufferAdcTime if timing else 0
        lag = timing.currentTime - adc - duration if adc else 0
        end = now - round(lag * 1_000_000_000) if 0 <= lag <= 1 else now
        if end <= self._last_end:
            end = min(now, self._last_end + round(duration * 1_000_000_000))
        self._last_end = end
        self._put((bytes(data), end))

    def _check(self):
        if self.disconnected.is_set():
            raise UserError("麦克风已断开，请重新连接")
        if self.overrun.is_set():
            raise UserError("麦克风丢失音频，整段已取消，请重试")

    def read_packet(self) -> tuple[bytes, int]:
        """Return one real signed 16-bit mono packet and its exclusive end in monotonic ns."""
        self._check()
        try:
            packet = self.packets.get(timeout=1)
        except Empty:
            self._check()
            raise UserError("麦克风未返回音频，请检查连接和权限") from None
        self._check()
        return packet

    def read(self, count):
        """Fixed-size adapter for the local level meter and the original cold path."""
        size = count * 2
        while len(self.pending) < size:
            data, _ = self.read_packet()
            self.pending.extend(data)
        self._check()
        data = bytes(self.pending[:size])
        del self.pending[:size]
        return data, False


@contextmanager
def open_packets(name):
    """Yield a timestamped input stream. The caller coordinates microphone ownership."""
    address, rate, key = _input_config(name)
    packets = CaptureBuffer(key, rate)
    if audio_devices.WINDOWS:
        import miniaudio as ma

        receiver = packets.receive()
        next(receiver)
        with ma.CaptureDevice(
            backends=[ma.Backend.WASAPI],
            device_id=address,
            input_format=ma.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=rate,
            buffersize_msec=10,
        ) as stream:
            stream.stop_callback = packets.disconnect
            stream.start(receiver)
            yield packets, rate
        return

    import sounddevice as sd

    with sd.RawInputStream(
        device=address,
        channels=1,
        samplerate=rate,
        dtype="int16",
        blocksize=0,
        latency="low",
        callback=packets.portaudio,
        finished_callback=packets.disconnect,
    ) as stream:
        if not key:
            # Multiple hosts may claim a default. Trust the actual opened device
            # index, leaving the key empty if the backend hides this endpoint.
            try:
                inputs = audio_devices.enumerate_devices().inputs
                packets.endpoint_key = next(
                    (item.key for item in inputs if item.address == stream.device), ""
                )
            except (sd.PortAudioError, OSError, UserError):
                pass
        yield packets, rate


@contextmanager
def open_input(name, blocks_per_second):
    """Keep the original fixed-size read API for callers without a packet timeline."""
    if audio_devices.WINDOWS:
        with open_packets(name) as opened:
            yield opened
        return

    import sounddevice as sd

    address, rate = input_format(name)
    with sd.RawInputStream(
        device=address,
        channels=1,
        samplerate=rate,
        dtype="int16",
        blocksize=rate // blocks_per_second,
        latency="low",
    ) as stream:
        yield stream, rate


def amplitude(data):
    if len(data) < 2:
        return 0.0
    if len(data) % 2:
        data = memoryview(data)[:-1]
    samples = array("h", data)
    return (sum(x * x for x in samples) / max(1, len(samples))) ** 0.5


def measure(device, stop, report):
    """User-initiated local input meter. Discard samples after computing each level."""
    with _MIC:
        if stop.is_set():
            return
        with open_input(device, 20) as (stream, rate):
            block = rate // 20
            while not stop.is_set():
                data, _ = stream.read(block)
                if not stop.is_set():
                    report(min(100, round(100 * (amplitude(bytes(data)) / 4200) ** 0.6)))


def encode_wav(pcm: bytes, rate: int) -> bytes:
    sink = io.BytesIO()
    with wave.open(sink, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return sink.getvalue()


def encode_speech(pcm, rate):
    if pcm.count(0) == len(pcm):
        raise NoSpeech("没有听到声音，请检查麦克风")
    return encode_wav(pcm, rate)


def pcm_has_speech(
    pcm: bytes | bytearray,
    rate: int,
    *,
    start: int = 0,
    min_speech_ms: float = 80.0,
    speech_rms: float = 140.0,
) -> bool:
    """Check for real above-noise speech energy so mic hiss never triggers empty ASR calls."""
    aligned_start = max(0, start) & ~1
    limit = len(pcm) & ~1
    if rate <= 0 or aligned_start >= limit:
        return False
    block_bytes = max(2, (rate // BLOCKS_PER_SECOND) * 2)
    block_ms = (block_bytes // 2) * 1000.0 / rate
    needed_blocks = max(1, round(min_speech_ms / max(1.0, block_ms)))
    active = 0
    for offset in range(aligned_start, limit, block_bytes):
        chunk = pcm[offset : min(limit, offset + block_bytes)]
        if len(chunk) >= 2 and amplitude(chunk) >= speech_rms:
            active += 1
            if active >= needed_blocks:
                return True
    return False


def trim_leading_silence(
    pcm: bytes | bytearray,
    rate: int,
    *,
    keep_lead_ms: int = 200,
    speech_rms: float = 140.0,
) -> int:
    """Return a sample-aligned byte offset trimming dead air before the first spoken syllable."""
    if rate <= 0 or not pcm:
        return 0
    block_bytes = max(2, (rate // BLOCKS_PER_SECOND) * 2)
    lead_bytes = max(0, (rate * keep_lead_ms // 1000) * 2)
    limit = len(pcm) & ~1
    for offset in range(0, limit, block_bytes):
        chunk = pcm[offset : min(limit, offset + block_bytes)]
        if len(chunk) >= 2 and amplitude(chunk) >= speech_rms:
            return max(0, offset - lead_bytes) & ~1
    return max(0, limit - lead_bytes) & ~1


def find_silence_valley(
    pcm: bytes | bytearray,
    rate: int,
    *,
    min_offset: int,
    max_offset: int,
    valley_ms: int = 300,
    silence_rms: float = 135.0,
) -> tuple[int, int] | None:
    """Locate the latest `>= valley_ms` low-energy pause in `[min_offset, max_offset)`."""
    if rate <= 0:
        return None
    start = max(0, min_offset) & ~1
    stop = min(len(pcm), max_offset) & ~1
    block_bytes = max(2, (rate // BLOCKS_PER_SECOND) * 2)
    needed_blocks = max(1, (rate * valley_ms // 1000) // max(1, block_bytes // 2))
    if stop - start < needed_blocks * block_bytes:
        return None

    best: tuple[int, int] | None = None
    run_start: int | None = None
    run_blocks = 0
    for offset in range(start, stop - block_bytes + 1, block_bytes):
        chunk = pcm[offset : offset + block_bytes]
        if amplitude(chunk) < silence_rms:
            if run_start is None:
                run_start = offset
            run_blocks += 1
            if run_blocks >= needed_blocks:
                best = (run_start, offset + block_bytes)
        else:
            run_start = None
            run_blocks = 0
    return best


_CLAUSE_PUNCT = "，,。！？!?；;、 "


def _norm_chars(text: str) -> tuple[str, list[int]]:
    chars = []
    indices = []
    for idx, ch in enumerate(text):
        if ch not in _CLAUSE_PUNCT:
            chars.append(ch.casefold())
            indices.append(idx)
    return "".join(chars), indices


def stitch_transcript(
    committed_prefix: str,
    prev_window_text: str,
    tail_text: str,
    *,
    exact_boundary: bool = False,
) -> tuple[str, str]:
    """Anchor and stitch a committed clause prefix with a sliding-window tail transcript."""
    committed = (committed_prefix or "").strip()
    prev_text = (prev_window_text or "").strip()
    tail = (tail_text or "").strip()
    if exact_boundary or not prev_text:
        locked = committed
    else:
        # Align the leading tokens of `tail` against the trailing region of `prev_text`
        # so the 250 ms audio overlap never duplicates or drops words across the valley.
        prev_norm, prev_idx = _norm_chars(prev_text)
        tail_norm, _ = _norm_chars(tail)
        cut = None
        if prev_norm and tail_norm:
            search_from = max(0, len(prev_norm) // 3)
            for probe_len in range(min(10, len(tail_norm)), 1, -1):
                needle = tail_norm[:probe_len]
                pos = prev_norm.rfind(needle, search_from)
                if pos != -1:
                    cut = prev_idx[pos]
                    break
        if cut is None:
            # Fall back only to clause punctuation in the trailing half of `prev_text`
            # so an early comma in a multi-clause prefix can never drop a middle clause.
            half = len(prev_text) // 2
            limit = max(half + 1, int(len(prev_text) * 0.9))
            punct_positions = [
                i + 1
                for i in range(half, min(len(prev_text), limit))
                if prev_text[i] in "，,。！？!?；;"
            ]
            cut = punct_positions[-1] if punct_positions else len(prev_text)
        clause = prev_text[:cut].rstrip()
        if committed and clause:
            sep = "" if committed[-1] in _CLAUSE_PUNCT or not committed[-1].isascii() else " "
            locked = committed + sep + clause
        else:
            locked = committed or clause

    if not locked:
        return "", tail
    if not tail:
        return locked, locked
    need_space = locked[-1].isascii() and locked[-1].isalnum() and tail[0].isascii() and tail[0].isalnum()
    return locked, f"{locked} {tail}" if need_space else f"{locked}{tail}"


def wav_tail_has_speech(wav: bytes, heard_pcm_bytes: int, speech_rms: float = 160.0) -> bool:
    """Return False when the un-transcribed WAV tail after `heard_pcm_bytes` has no new speech."""
    if heard_pcm_bytes <= 0 or len(wav) <= WAV_HEADER_BYTES:
        return True
    try:
        with wave.open(io.BytesIO(wav), "rb") as reader:
            rate = reader.getframerate()
            total_frames = reader.getnframes()
            if rate <= 0 or reader.getsampwidth() != 2 or reader.getnchannels() != 1:
                return True
            heard_frames = heard_pcm_bytes // 2
            if heard_frames > total_frames:
                return True
            reader.setpos(heard_frames)
            tail = reader.readframes(total_frames - heard_frames)
    except (wave.Error, EOFError):
        return True
    if len(tail) != (total_frames - heard_frames) * 2:
        return True
    if not tail or tail.count(0) == len(tail):
        return False
    # Manual release has no guaranteed silence padding. Even a short, quiet
    # final consonant may change a name or a number.
    if speech_rms <= 0:
        return True
    block_bytes = max(2, (rate // BLOCKS_PER_SECOND) * 2)
    for offset in range(0, len(tail), block_bytes):
        chunk = tail[offset : offset + block_bytes]
        if len(chunk) >= 2 and amplitude(chunk) >= speech_rms:
            return True
    return False


# DeepSeek accepts one complete WAV of at most 120 seconds and 8 MiB.
# Prefer rates that fit this size even for a full two-minute hold.
ASR_SECONDS = 120
ASR_BYTES = 8 * 1024 * 1024
WAV_HEADER_BYTES = 44
BLOCKS_PER_SECOND = 50


class Draft:
    """Read-only view of a take in progress, used only for interim previews."""

    def __init__(self):
        self.pcm = None
        self.rate = 0

    def snapshot(self):
        pcm = self.pcm
        if not pcm or not self.rate:
            return None
        return bytes(pcm), self.rate


def capture_pcm(stream, rate, released, report, seconds):
    """Keep every 20 ms block, including all silence. A partial take is never a command."""
    block = rate // BLOCKS_PER_SECOND
    pcm = bytearray()
    draft = getattr(released, "draft", None)
    if isinstance(draft, Draft):
        draft.pcm, draft.rate = pcm, rate
    while not released.is_set():
        if len(pcm) >= seconds * rate * 2:
            raise UserError(f"录音达到 {seconds} 秒上限，整段已取消，请缩短后重试")
        data, overflow = stream.read(block)
        if overflow or len(data) != block * 2:
            raise UserError("麦克风丢失音频，整段已取消，请重试")
        data = bytes(data)
        pcm.extend(data)
        if len(pcm) + WAV_HEADER_BYTES > ASR_BYTES:
            raise UserError("录音超过 DeepSeek 的 8 MiB 上限，整段已取消，请缩短后重试")
        report(min(1.0, (amplitude(data) / 4200) ** 0.6))
    return encode_speech(pcm, rate)


async def record(released, level, preferences):
    loop = asyncio.get_running_loop()
    seconds = min(preferences.hold_seconds, ASR_SECONDS)

    def read():
        with _MIC:
            if released.is_set():
                raise NoSpeech("请按住快捷键再说话")
            with open_input(preferences.device, BLOCKS_PER_SECOND) as (stream, rate):
                return capture_pcm(
                    stream,
                    rate,
                    released,
                    lambda value: loop.call_soon_threadsafe(level, value),
                    seconds,
                )

    try:
        async with asyncio.timeout(seconds + 2):
            return await asyncio.to_thread(read)
    except UserError:
        raise
    except TimeoutError:
        released.set()
        raise UserError(f"录音超时（上限 {seconds} 秒），整段已取消") from None
    except Exception:  # noqa: BLE001 - keep native driver errors and device identifiers private
        raise UserError("无法完整录音，请检查麦克风和权限") from None
    except asyncio.CancelledError:
        released.set()
        raise
