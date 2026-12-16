"""Voice, text and action lifetimes. Both input methods can steer an active task."""

import asyncio
import threading
from dataclasses import dataclass

from PySide6.QtGui import QGuiApplication, QScreen

from . import audio, creative, desktop, harness, screen_intent, screenshots
from .agent import DeepSeek, NoSpeech, UserError
from .attention import Attention
from .canvas import Canvas
from .composer import Composer
from .control import Memory, Pace
from .drawing import parse_scene
from .intent import (
    Decision,
    is_dangling_fragment,
    is_explicit_revision,
    is_noise_or_filler,
    voice_control,
)
from .latency import Latency
from .narrator import initial_brief
from .preferences import KEY_PATTERN, Preferences
from .warm_mic import Take, WarmMicrophone
from .workflow import Workflow

PREVIEW_DELAY = 0.16
PREVIEW_STEP_SEC = 0.22
PREVIEW_POLL = 0.05
PREVIEW_WINDOW_MAX_SEC = 4.2
PREVIEW_VALLEY_MS = 300
PREVIEW_HEAD_GUARD_SEC = 1.2
PREVIEW_OVERLAP_MS = 250


@dataclass
class Origin:
    """A focus snapshot taken before our own editor can become foreground."""

    screen: QScreen
    focus: int | None


class Session:
    def __init__(self, island, client, key=""):
        self.island = island
        self.client = client
        self.key = key
        self.latency = None
        self.latency_changed = lambda: None
        self.listening_changed = lambda: None
        self.continuous_listening = False
        self.preferences = Preferences()
        self.paused = False
        self.warm_mic = WarmMicrophone()
        self.shortcut = desktop.HOTKEYS[0]
        self.browser = None
        self.task = None
        self.operation = None
        self.released = None
        self.approval = None
        self.dismiss = None
        self.pending = ""
        self.memory = Memory()
        self.creative = creative.Studio()
        self.finish_event = None
        self.route = harness.Task("desktop")
        self.last_goal_scope = None
        self.pointer = desktop.PointerState()
        self.attention = Attention()
        self.viewer = None
        self.canvas = Canvas()
        self.drawing = ""
        self._overlay_deadline = None
        self.local_result = False
        self.exported_capture = False
        self.pace = Pace()
        self.monitoring = False
        self.local_running = False
        self.local_stop = None
        self.focus = None
        self.screen = None
        self.dialogue = None
        self.composer = None
        self.input_origin = None
        self.origin = None

    def scope(self):
        if self.browser:
            return "独立浏览器"
        return "桌面"

    def choose(self, text, hint=""):
        same_target = self.last_goal_scope == self.scope()
        studio = self.creative.hwnd and self.creative.hwnd == self.focus
        return harness.choose(
            text,
            studio=studio,
            hint=hint,
            previous=self.route.kind if same_target else "",
        )

    def configure(self, prefs):
        self.preferences = prefs
        self.island.preferences = prefs
        self.memory.clear()
        self.last_goal_scope = None

    async def paint(self, screen, code):
        scene = parse_scene(code)
        if self.browser:
            await self.browser.display(scene, self.preferences)
        else:
            self.canvas.display(screen, scene, self.preferences)
            self.island.raise_()
        self.drawing = code

    async def clear_art(self):
        self._overlay_deadline = None
        self.canvas.clear()
        self.drawing = ""
        if self.browser:
            await self.browser.clear_layer()
            await self.browser.clear_marker()

    def _remove_art(self):
        self._overlay_deadline = None
        self.canvas.clear()
        self.drawing = ""
        browser = self.browser
        if browser:
            for attr, method in (("layer", browser.clear_layer), ("marker", browser.clear_marker)):
                if getattr(browser, attr, None) is not None:
                    asyncio.get_event_loop().create_task(method())

    def _set_island_continuous(self, active: bool):
        if hasattr(self.island, "set_continuous"):
            self.island.set_continuous(active)

    def _current_screen(self, screen=None):
        if screen is not None:
            return screen
        if self.screen is not None:
            return self.screen
        try:
            return desktop.pointed_screen()
        except UserError:
            return QGuiApplication.primaryScreen()

    def _show_listening(self, screen=None):
        screen = self._current_screen(screen)
        self.screen = screen
        self._set_island_continuous(True)
        if screen is not None:
            title = "继续说…" if self.pending else "持续聆听中"
            self.island.show_state(screen, "listen", title, self.pending)
        if self.drawing and self.dismiss is None:
            loop = asyncio.get_event_loop()
            deadline = self._overlay_deadline or (loop.time() + self.preferences.overlay_seconds)
            self._overlay_deadline = deadline
            self.dismiss = loop.call_at(max(loop.time(), deadline), self._expire_overlay)

    def set_continuous_listening(self, active: bool, *, retire: bool = True):
        if active:
            if self.paused or not self.key:
                if not self.paused:
                    self.notice("请先在设置中填写 DeepSeek API Key", error=True)
                return
            if self.continuous_listening:
                return
            self.continuous_listening = True
            loop = asyncio.get_event_loop()
            self.warm_mic.set_continuous(
                True,
                on_take=lambda take: loop.call_soon_threadsafe(self._on_vad_take, take),
                on_level=lambda val: loop.call_soon_threadsafe(self._on_vad_level, val),
                seconds=self.preferences.hold_seconds,
            )
            self.warm_mic.configure(self.preferences.device)
            self._set_island_continuous(True)
            if self.task is None:
                if self.dismiss:
                    self.dismiss.cancel()
                    self.dismiss = None
                self._show_listening()
            self.listening_changed()
            return

        was_active = self.continuous_listening
        self.continuous_listening = False
        self.warm_mic.set_continuous(False)
        if not (self.preferences.warm_mic and self.key and not self.paused):
            self.warm_mic.configure(None)
        self._set_island_continuous(False)
        if was_active:
            self.listening_changed()
        if retire and was_active and self.task is None and self.dismiss is None:
            self.island.retire()

    def _on_vad_level(self, value: float):
        if not self.continuous_listening or self.paused:
            return
        if self.task is None or (
            isinstance(self.released, Take)
            and self.released.continuous
            and not self.released.is_set()
        ):
            self.island.level(value)

    def _on_vad_take(self, take: Take):
        if (
            take.discarded
            or not self.continuous_listening
            or self.paused
            or not self.key
            or self.composing
        ):
            take.discard()
            return
        if self.released is not None and not self.released.is_set():
            take.discard()
            return
        self.press(take)

    def stop(self, *, keep_continuous: bool = False):
        if not keep_continuous and self.continuous_listening:
            self.set_continuous_listening(False, retire=False)
        self.attention.clear(immediate=True)
        self._reset()
        self._remove_art()
        self.island.clear()
        self.island.forget()
        if keep_continuous and self.continuous_listening:
            self._set_island_continuous(True)

    def _reset(self):
        self.pending = ""
        if self.local_running and self.local_stop:
            self.local_stop()
        if isinstance(self.released, Take):
            self.released.discard()
        elif self.released:
            self.released.set()
        if self.task and self.task is not asyncio.current_task():
            # The consumer awaits the operation. Cancelling it twice can
            # interrupt mouse-button cleanup in an operation's finally block.
            self.task.cancel()
        if self.dismiss:
            self.dismiss.cancel()
        self.task = self.operation = self.dialogue = None
        self.released = self.approval = self.dismiss = None
        self.island.microphone(False)

    def _expire_overlay(self):
        self._overlay_deadline = None
        if self.continuous_listening and not self.paused:
            self.dismiss = None
            self._remove_art()
        else:
            self.stop()

    def _retire(self, overlay_until=None):
        self.attention.clear(immediate=True)
        self._reset()
        if overlay_until is None:
            self._remove_art()
        else:
            # Keep Esc and the next request able to cancel the remaining overlay.
            self._overlay_deadline = overlay_until
            self.dismiss = asyncio.get_event_loop().call_at(overlay_until, self._expire_overlay)
        if self.continuous_listening and not self.paused:
            self.island.forget()
            self._show_listening()
        else:
            self.island.retire()

    def notice(self, title, error=False, screen=None, detail="", target=None, *, brief=False):
        if screen is None and self.task is not None:
            screen = self.screen
        self._reset()
        if error:
            self._remove_art()
        if screen is None:
            try:
                screen = desktop.pointed_screen()
            except UserError:
                screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.island.clear()
            return
        self.island.show_state(screen, "error" if error else "done", title, detail, target=target)
        loop = asyncio.get_event_loop()
        seconds = 8 if error and not brief else 2
        overlay_until = loop.time() + self.preferences.overlay_seconds if self.drawing else None
        self.dismiss = loop.call_later(seconds, self._retire, overlay_until)

    def _failure(self, exc):
        reason = str(exc) if isinstance(exc, UserError) else "操作未完成，请检查设备和权限"
        self.notice(reason, error=True, brief=isinstance(exc, NoSpeech))

    @property
    def composing(self):
        # The keyboard listener reads this flag from a non-Qt thread.
        return self.input_origin is not None

    def capture_origin(self):
        if self.input_origin:
            return self.input_origin
        return Origin(desktop.pointed_screen(), desktop.foreground())

    def toggle_composer(self):
        if self.composing:
            self.close_composer()
            return
        if self.composer is None:
            self.composer = Composer()
            self.composer.submitted.connect(self.submit_text)
            self.composer.dismissed.connect(self.close_composer)
        self.input_origin = self.capture_origin()
        self.composer.open_on(self.input_origin.screen, self.preferences)

    def close_composer(self):
        origin, self.input_origin = self.input_origin, None
        if origin:
            self.composer.dismiss(origin.focus)

    def submit_text(self, words):
        words = words.strip()
        if not words or self.paused:
            return
        origin = self.input_origin
        self.close_composer()
        if self.dialogue:
            self.dialogue.attach(None, words)
        else:
            self.start(words, origin)

    def arm_voice(self):
        if (self.preferences.warm_mic or self.continuous_listening) and self.key and not self.paused:
            return self.warm_mic.press(self.preferences.hold_seconds)
        return None

    def edge(self, key, down, take=None):
        if key == "compose" and down and not self.paused:
            self.toggle_composer()
        elif key == "listen" and down:
            if not self.paused:
                self.set_continuous_listening(not self.continuous_listening)
        elif key == "stop" and down:
            if self.composing:
                self.close_composer()
            else:
                if self.continuous_listening:
                    self.set_continuous_listening(False, retire=False)
                self._retire()
        elif key == "confirm" and down and self.approval and not self.approval.done():
            self.approval.set_result(True)
        elif key == "talk" and not down and self.released:
            if take is not None and take is not self.released:
                return
            if getattr(self.released, "continuous", False):
                return
            self.released.set()
            self.pace.speaking = False
            self.island.microphone(False)
            if self.island.mode == "record":
                # Keep the live preview visible as-is; never insert a separate polishing stage.
                self.island.show_state(
                    self.screen,
                    "transcribe",
                    self.island.detail or "正在识别…",
                    self.island.detail,
                )
        elif key == "talk" and down:
            if self.paused or not self.key:
                if take is not None:
                    take.discard()
                if not self.paused:
                    self.notice("请先在设置中填写 DeepSeek API Key", error=True)
                return
            self.press(take or self.arm_voice())

    def press(self, take=None):
        # A VAD onset may just be noise. Keep the previous ASR alive until
        # the new turn produces an actual command.
        finishing = (
            getattr(take, "continuous", False)
            and self.dialogue
            and self.released is not None
            and self.released.is_set()
            and any(not job.done() for job in self.dialogue.listeners)
        )
        if self.dialogue and (finishing or (self.operation and not self.operation.done())):
            if (
                isinstance(self.released, Take)
                and self.released.continuous
                and not self.released.is_set()
                and not getattr(take, "continuous", False)
            ):
                self.released.discard()
            if self.released.is_set():
                self.released = take or threading.Event()
                self.pace.speaking = not self.released.is_set()
                self.island.microphone(self.pace.speaking)
                self.dialogue.attach(self.released)
            elif take is not None:
                take.discard()
            return
        self.start(take=take)

    def start(self, words=None, origin=None, *, take=None):
        pending = self.pending
        vad_onset = bool(self.continuous_listening and getattr(take, "continuous", False))
        if vad_onset:
            # Morph the island in-place from "listen" -> "record" without hiding
            # the window or wiping an active Canvas drawing before ASR runs.
            self.attention.clear(immediate=True)
            self._reset()
            self.island.forget()
            self._set_island_continuous(True)
        else:
            self.stop(keep_continuous=True)
        self.pending = pending
        if not self.key and words is None:
            if take is not None:
                take.discard()
            self.notice("请先在设置中填写 DeepSeek API Key", error=True)
            return
        self.released = take or threading.Event()
        # Pin the display at the GUI key-down event, before the async task can be delayed.
        try:
            self.origin = origin or self.capture_origin()
        except Exception as exc:  # noqa: BLE001 - avoid exposing request data
            if take is not None:
                take.discard()
            self._failure(exc)
            return
        self.focus = self.origin.focus
        self.screen = self.origin.screen
        if words is not None:
            self.released.set()
        self.pace = Pace(speed=self.preferences.speed, speaking=not self.released.is_set())
        self.task = asyncio.get_event_loop().create_task(self._run(self.released, words))

    async def _approve(self, screen, proposal, target=None):
        operation = self.operation
        self.island.show_state(screen, "confirm", proposal.preview, target=target)
        await asyncio.sleep(0.25)
        if operation is not self.operation:
            raise asyncio.CancelledError
        pending = asyncio.get_running_loop().create_future()
        self.approval = pending
        try:
            await asyncio.wait_for(pending, timeout=self.preferences.review_seconds)
        except TimeoutError:
            raise UserError("确认超时，操作已取消") from None
        finally:
            if self.approval is pending:
                self.approval = None

    async def _run(self, released, words=None):
        dialogue = None
        try:
            screen = self.screen
            agent = DeepSeek(self.key, self.client)
            self.latency = Latency.of(agent)
            self.latency.refresh = self.latency_changed
            self.latency_changed()
            agent.preferences = self.preferences
            agent.scope = "独立浏览器" if self.browser else "桌面"
            agent.context = self.memory.context(self.scope(), self.preferences)
            if words is None:
                if released.is_set():
                    self.island.show_state(
                        screen, "transcribe", self.pending or "正在识别…", self.pending
                    )
                else:
                    self.island.microphone(True)
                    self.island.show_state(screen, "record", "", self.pending)
            self.dialogue = dialogue = Dialogue(self, screen, agent)
            dialogue.attach(released, words)
            last = await dialogue.consume()
            if self.task is not asyncio.current_task():
                raise asyncio.CancelledError
            screen = self.screen
            if self.pending:
                self.island.microphone(False)
                if self.continuous_listening and not self.paused:
                    self._show_listening(screen)
                else:
                    self.island.show_state(
                        screen, "resume", f"按住 {self.shortcut} 继续说", self.pending
                    )
            elif last:
                self.notice(last[0], screen=screen, target=last[1])
            elif self.continuous_listening and not self.paused:
                self._show_listening(screen)
            else:
                self.stop()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - avoid exposing request data
            if self.task is asyncio.current_task():
                self._failure(exc)
        finally:
            released.set()
            if dialogue:
                await dialogue.close()
            if self.task is asyncio.current_task():
                self.task = self.operation = self.dialogue = self.released = self.approval = None

    async def _perform(self, screen, focus, transcript, agent):
        flow = Workflow(self, screen, focus, transcript, agent)
        try:
            return await flow.run()
        except UserError as exc:
            if not self.exported_capture and self.route.kind in ("desktop", "play", "launch"):
                self.memory.add(
                    self.scope(), self.preferences, transcript, flow.state.failure_summary(exc)
                )
            raise


@dataclass
class _PreviewState:
    rate: int = 0
    heard: int = 0
    text: str = ""
    inflight: asyncio.Task | None = None
    inflight_bytes: int = 0
    window_start: int = 0
    committed_prefix: str = ""
    pending_prev_window: str = ""
    exact_anchor: bool = True
    window_text: str = ""
    transcript: str = ""

    def reset_for_rate(self, rate: int):
        self.rate = rate
        self.heard = 0
        self.text = ""
        self.inflight_bytes = 0
        self.window_start = 0
        self.committed_prefix = ""
        self.pending_prev_window = ""
        self.exact_anchor = True
        self.window_text = ""
        self.transcript = ""


def _stabilize_interim(previous: str, current: str) -> str:
    """Prevent backward length jitter or trailing punctuation flicker while still speaking."""
    current = current.strip()
    if not previous or not current:
        return current or previous
    prev_core = previous.rstrip("。，,.!！？?… ")
    curr_core = current.rstrip("。，,.!！？?… ")
    if prev_core and curr_core and prev_core.startswith(curr_core) and len(prev_core) - len(curr_core) <= 2:
        return previous
    return current


class Dialogue:
    """Accept the latest complete request without waiting on older inference."""

    def __init__(self, session, screen, agent):
        self.session = session
        # Commands retain their selected target. Feedback follows the active workflow screen.
        self.screen = screen
        self.agent = agent
        self.commands = asyncio.Queue()
        self.listeners = []
        self.releases = []
        self.revision = 0
        self.accepted = -1
        self.failure = None
        self.goals = 0

    @property
    def active(self):
        return self.session.dialogue is self

    def attach(self, released, words=None):
        if released:
            self.releases.append(released)
        sequence = len(self.listeners)
        self.listeners.append(asyncio.create_task(self.stream(released, sequence, words)))

    def caption(self, text, typed=False, *, will_wait=False):
        if not self.active:
            return
        session = self.session
        words = " ".join(filter(None, (session.pending, text)))
        if session.operation:
            session.island.live_text(words)
        elif session.released.is_set():
            if typed or not will_wait:
                # Skip redundant intermediate "transcribe" redraws when handing off
                # directly into `consume()` / `begin_task()` in the same turn.
                return
            if session.island.mode == "transcribe" and session.island.detail == words:
                return
            session.island.forget()
            session.island.show_state(session.screen, "transcribe", words, words)
        else:
            session.island.show_state(session.screen, "record", "", words)

    def show_preview(self, released, text):
        """Interim transcript of the take in progress. Never used as a command."""
        session = self.session
        if not self.active or session.released is not released or released.is_set():
            return
        if KEY_PATTERN.search(text):
            return
        words = " ".join(filter(None, (session.pending, text)))
        if session.operation:
            session.island.live_text(words)
        else:
            session.island.show_state(session.screen, "record", "", words)

    async def preview(self, released, state: _PreviewState | None = None):
        """Stream low-latency sliding-window ASR previews without O(T^2) full-buffer uploads."""
        draft = getattr(released, "draft", None)
        if draft is None:
            return
        if state is None:
            state = _PreviewState()
        await asyncio.sleep(PREVIEW_DELAY)
        trimmed_lead = False
        while self.active and not released.is_set():
            snapshot = draft.snapshot()
            if not snapshot:
                await asyncio.sleep(PREVIEW_POLL)
                continue
            pcm, rate = snapshot
            if rate <= 0:
                del pcm
                await asyncio.sleep(PREVIEW_POLL)
                continue
            if state.rate and state.rate != rate:
                state.reset_for_rate(rate)
                trimmed_lead = False
            state.rate = rate
            step = max(2, int(rate * 2 * PREVIEW_STEP_SEC) & ~1)
            if not trimmed_lead and state.heard == 0:
                if not audio.pcm_has_speech(pcm, rate, min_speech_ms=80.0):
                    del pcm
                    await asyncio.sleep(PREVIEW_POLL)
                    continue
                state.window_start = audio.trim_leading_silence(pcm, rate, keep_lead_ms=200)
                trimmed_lead = True

            # Only send a new preview tick when at least `step` (~220 ms) of new audio
            # containing actual speech energy arrived since the last preview snapshot.
            if (
                len(pcm) - state.heard < step
                or len(pcm) - state.window_start < step
                or not audio.pcm_has_speech(
                    pcm, rate, start=state.heard, min_speech_ms=60.0
                )
            ):
                del pcm
                await asyncio.sleep(PREVIEW_POLL)
                continue

            # Once the active window exceeds ~4.2 s, anchor at the latest >=300 ms silence
            # valley (>=1.2 s before the live head) so preview WAVs stay tiny (<50-130 KB).
            max_win_bytes = int(PREVIEW_WINDOW_MAX_SEC * rate * 2)
            if state.window_text and len(pcm) - state.window_start > max_win_bytes:
                min_valley = state.window_start + int(1.6 * rate * 2)
                # Never slide `window_start` past `state.heard`, or audio between
                # `state.heard` and `v_start` would be skipped by both windows.
                max_valley = min(
                    len(pcm) - int(PREVIEW_HEAD_GUARD_SEC * rate * 2),
                    state.heard + int(0.08 * rate * 2),
                )
                valley = audio.find_silence_valley(
                    pcm,
                    rate,
                    min_offset=min_valley,
                    max_offset=max_valley,
                    valley_ms=PREVIEW_VALLEY_MS,
                )
                if valley is not None:
                    v_start, v_end = valley
                    overlap_bytes = (rate * PREVIEW_OVERLAP_MS // 1000) * 2
                    new_start = max(v_start, v_end - overlap_bytes) & ~1
                    if new_start > state.window_start:
                        exact = v_start <= state.heard <= v_end + int(0.08 * rate * 2)
                        if exact:
                            _, state.committed_prefix = audio.stitch_transcript(
                                state.committed_prefix, "", state.window_text, exact_boundary=True
                            )
                            state.pending_prev_window = ""
                        else:
                            state.pending_prev_window = state.window_text
                            state.exact_anchor = False
                        state.window_start = new_start
                        state.window_text = ""

            nbytes = len(pcm)
            window_pcm = pcm[state.window_start : nbytes]
            del pcm
            wav = await asyncio.to_thread(audio.encode_wav, window_pcm, rate)
            del window_pcm
            if released.is_set() or not self.active:
                return
            task = asyncio.create_task(self.agent.transcribe(wav))
            state.inflight, state.inflight_bytes = task, nbytes
            try:
                chunk_text = await task
            except UserError:
                chunk_text = ""
            finally:
                if state.inflight is task:
                    state.inflight = None

            if chunk_text:
                state.heard = nbytes
                state.window_text = chunk_text
                if state.pending_prev_window:
                    state.committed_prefix, combined = audio.stitch_transcript(
                        state.committed_prefix,
                        state.pending_prev_window,
                        chunk_text,
                        exact_boundary=False,
                    )
                    state.pending_prev_window = ""
                elif state.committed_prefix:
                    _, combined = audio.stitch_transcript(
                        state.committed_prefix, "", chunk_text, exact_boundary=True
                    )
                else:
                    combined = chunk_text
                state.transcript = combined
                stabilized = _stabilize_interim(state.text, combined)
                state.text = stabilized
                self.show_preview(released, stabilized)

            # Zero post-sleep if >=220 ms of new speech already arrived while ASR was in flight!
            latest = draft.snapshot()
            if latest:
                latest_pcm, latest_rate = latest
                ready_now = (
                    len(latest_pcm) - nbytes >= step
                    and audio.pcm_has_speech(
                        latest_pcm, latest_rate, start=state.heard, min_speech_ms=60.0
                    )
                )
                del latest_pcm
                if ready_now:
                    continue
            await asyncio.sleep(PREVIEW_POLL)

    def fail(self, exc):
        if self.active and self.failure is None:
            self.failure = exc
            if self.session.operation:
                self.session.operation.cancel()
            self.commands.put_nowait(None)

    async def _resolve_transcript(
        self, recording: bytes, state: _PreviewState, *, last_voice_byte: int
    ) -> str:
        request = state.inflight
        covered = state.inflight_bytes if request is not None else state.heard
        # Respect even soft speech tracked by the live detector. Manual
        # recordings have no trailing silence guarantee.
        can_reuse = (
            state.exact_anchor
            and not state.pending_prev_window
            and covered > 0
            and covered >= last_voice_byte
            and not audio.wav_tail_has_speech(recording, covered, 160.0 if last_voice_byte else 0.0)
        )
        if can_reuse:
            if request is None and state.transcript:
                return state.transcript
            if request is not None:
                try:
                    fresh = await request
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    fresh = ""
                except UserError:
                    fresh = ""
                if fresh:
                    _, result = audio.stitch_transcript(
                        state.committed_prefix, "", fresh, exact_boundary=True
                    )
                    return result
        elif request is not None:
            request.cancel()
        return await self.agent.transcribe(recording)

    async def _listen(self, released, continuous):
        session = self.session

        def level(value):
            if self.active and session.released is released and not released.is_set():
                session.island.level(value)

        if not hasattr(released, "draft"):
            released.draft = audio.Draft()
        state = _PreviewState()
        preview = asyncio.create_task(self.preview(released, state))
        try:
            if isinstance(released, Take):
                recording = await released.recording(level)
            else:
                recording = await audio.record(released, level, session.preferences)
            if not self.active or getattr(released, "discarded", False):
                return None
            if not released.is_set():
                raise UserError("录音提前中断，整段已取消，请重新按住说话")
            if session.released is released:
                session.pace.speaking = False
                session.island.microphone(False)
                if continuous and not session.operation and session.island.mode == "record":
                    words = session.island.detail
                    session.island.show_state(session.screen, "transcribe", words or "正在识别…", words)
            # The preview task owns its ASR request. Let finalization reuse it
            # before cancelling the producer, including on a same-frame release.
            return await self._resolve_transcript(
                recording, state, last_voice_byte=getattr(released, "last_voice_byte", 0)
            )
        except NoSpeech:
            if getattr(released, "discarded", False):
                return None
            if continuous and not state.transcript and not getattr(released, "last_voice_byte", 0):
                return None
            if continuous:
                raise NoSpeech("没有听清，请再说一次") from None
            raise
        finally:
            preview.cancel()
            await asyncio.gather(preview, return_exceptions=True)

    async def stream(self, released, sequence, text=None):
        session = self.session
        is_continuous = bool(getattr(released, "continuous", False))
        enqueued = False
        try:
            typed = text is not None
            if not typed:
                text = await self._listen(released, is_continuous)
                if text is None:
                    return
            if KEY_PATTERN.search(text):
                raise UserError("指令中含有密钥，已取消发送")
            if not self.active or sequence < self.accepted:
                return
            if is_continuous and is_noise_or_filler(text) and not session.pending:
                return
            transcript = " ".join(filter(None, (session.pending, text)))
            cleaned = harness.clean(text)
            will_wait = (
                not typed
                and cleaned
                and voice_control(cleaned) is None
                and is_dangling_fragment(" ".join(filter(None, (session.pending, cleaned))))
            )
            if (typed or session.released is released) and session.approval is None:
                self.caption(text, typed, will_wait=will_wait)
            # A false VAD onset or a speed control must not preempt a task.
            text = cleaned
            if not text:
                return
            if session.finish_event and harness.finish_recording(text):
                session.finish_event.set()
                return
            action = voice_control(text)
            if action is not None and (action != "resume" or session.pace.paused):
                await self.control(action)
                return
            if self.active:
                enqueued = await self.phrase(
                    text, typed, sequence=sequence, transcript="" if typed else transcript
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - re-raised by the command consumer
            if sequence >= self.accepted:
                self.fail(exc)
        finally:
            if self.active and session.released is released:
                session.pace.speaking = False
                session.island.microphone(False)
                if not enqueued and session.operation:
                    session.island.live_text(session.pending)
            self.commands.put_nowait(None)

    async def control(self, action):
        session = self.session
        if action == "stop_listening":
            session.set_continuous_listening(False, retire=False)
            session._retire()
        elif action == "stop":
            session._retire()
        elif action == "clear":
            await session.clear_art()
        else:
            status = session.pace.change(action)
            if session.operation and session.island.mode != "confirm" and session.approval is None:
                session.island.show_state(session.screen, "wait", status)

    def _accept(self, sequence):
        self.accepted = sequence
        for listener in self.listeners[:sequence]:
            if not listener.done():
                listener.cancel()

    async def phrase(self, text, typed=False, *, sequence, transcript) -> bool:
        session = self.session
        self.agent.context = session.memory.context(session.scope(), session.preferences)
        candidate = " ".join(filter(None, (session.pending, text)))
        if (
            session.viewer
            and session.route.kind in ("play", "desktop")
            and not session.route.single
            and session.approval is None
            and harness.redirects_play(candidate)
            and harness.is_steering(candidate, playing=session.route.kind == "play")
            and not is_dangling_fragment(candidate)
        ):
            route = await asyncio.to_thread(session.choose, candidate)
            if not self.active or sequence < self.accepted:
                return False
            if (
                session.viewer
                and not route.key
                and route.kind in ("play", "desktop")
                and not route.subject
            ):
                self._accept(sequence)
                session.pending = ""
                session.viewer.steer(candidate)
                return False
        if session.operation and is_explicit_revision(candidate):
            decision = Decision("revise", candidate)
        elif not typed and (
            is_dangling_fragment(candidate)
            or (session.operation and candidate.startswith(("然后", "接着", "再帮我")))
        ):
            decision = await self.agent.complete(candidate)
        else:
            decision = Decision("command", candidate)
        if not self.active or sequence < self.accepted:
            return False
        if decision.kind == "ignore":
            if is_noise_or_filler(candidate):
                return False
            # Keep real words visible for a continuation. A classifier miss
            # should never silently erase the user's unfinished sentence.
            decision = Decision("hold", tail=candidate)
        session.pending = decision.tail
        if decision.kind == "hold":
            return False
        self._accept(sequence)
        self.revision += 1
        session.pace.paused = False
        if session.operation and not session.operation.done() and not session.operation.cancelling():
            session.operation.cancel()
        # Display the complete transcript while the worker resolves installed
        # apps. Cold registry/shortcut lookups must not stall Qt or the microphone.
        loop = asyncio.get_running_loop()
        visible_until = loop.time()
        if transcript and session.released.is_set():
            present = getattr(type(session.island), "present_transcript", None)
            if present:
                session.island.present_transcript(session.screen, transcript)
                visible_until = loop.time() + 0.22
        route = await asyncio.to_thread(session.choose, decision.text, decision.hint)
        if not route.local and not session.key:
            raise UserError("请先在设置中填写 DeepSeek API Key")
        delay = visible_until - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        if not self.active or sequence != self.accepted:
            return False
        self.commands.put_nowait((self.revision, decision, route))
        return True

    async def consume(self):
        session = self.session
        last = None
        remaining = 0
        while self.active:
            packet = await self.commands.get()
            if self.failure:
                raise self.failure
            if packet is None:
                remaining += 1
                if remaining == len(self.listeners) and self.commands.empty():
                    break
                continue
            version, decision, route = packet
            if version != self.revision:
                continue
            session.island.live_text("")
            self.goals += 1
            await session.clear_art()
            if self.failure:
                raise self.failure
            if version != self.revision or not self.active:
                continue
            goal = decision.text
            # The origin is a reference for "current window" exports only.
            # Visual actions work on the visible monitor, including the shell.
            if route.kind in {"desktop", "play", "video"} and not session.browser:
                selection = screen_intent.select_display(goal)
                if selection:
                    self.screen = screenshots.resolve_screen(selection, session.origin.screen)
                session.screen = self.screen
            session.route = route
            # Pin the user's command on the compact top line once work begins.
            # Non-local workflows transition atomically into "wait" without an
            # intermediate single-frame duplicate-row layout.
            if not route.local and callable(getattr(type(session.island), "begin_task", None)):
                brief = initial_brief(goal, browser=bool(session.browser))
                session.island.begin_task(self.screen, decision.text, brief)
            else:
                session.island.set_request(decision.text)
            if decision.kind == "revise" and self.agent.active_goal and route.kind == "desktop":
                goal = f"替换旧任务「{self.agent.active_goal[-300:]}」，只执行新的要求「{goal}」"
            self.agent.active_goal = (
                route.kind if route.kind in ("video", "meeting", "screenshot") else goal
            )
            session.local_result = False
            session.exported_capture = False
            operation = asyncio.create_task(
                session._perform(self.screen, session.focus, goal, self.agent)
            )
            session.operation = operation
            try:
                last = await operation
            except asyncio.CancelledError:
                if self.failure:
                    raise self.failure from None
                if (
                    version != self.revision
                    and self.active
                    and not asyncio.current_task().cancelling()
                ):
                    continue
                raise
            finally:
                if session.operation is operation:
                    session.operation = None
            if not self.active:
                break
            if self.failure:
                raise self.failure
            if version != self.revision:
                continue
            # Native export paths and window names stay out of subsequent model context.
            session.last_goal_scope = session.scope()
            if not session.exported_capture:
                session.memory.add(
                    session.scope(),
                    session.preferences,
                    goal,
                    "已运行本地 Python" if session.local_result else last[0],
                    session.drawing,
                )
            self.agent.context = session.memory.context(session.scope(), session.preferences)
            self.agent.active_goal = ""
            if not session.released.is_set():
                session.island.show_state(
                    session.screen,
                    "record",
                    "",
                    session.island.live or session.pending or last[0],
                    target=last[1],
                )
        return last

    async def close(self):
        for released in self.releases:
            if isinstance(released, Take):
                released.discard()
            else:
                released.set()
        for listener in self.listeners:
            listener.cancel()
        await asyncio.gather(*self.listeners, return_exceptions=True)
