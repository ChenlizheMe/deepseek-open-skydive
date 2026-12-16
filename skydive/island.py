"""Transient, non-activating ink-green overlays. All positions are logical Qt points.

Iconic centered-emblem Dynamic Island architecture:
- An enlarged, continuously rotating 3D glowing faceted/wireframe Cube (with the
  luminous white agent cursor inside) floats prominently at the top-center of
  the horizontal status pill, casting multi-layered signal-green bloom.
- During a task the pill uses a clean two-line hierarchy:
  - Top row (smaller font): the user's command, pinned for the whole task.
  - Bottom row (larger font): specific summary of what the agent is doing now.
- A stable padded Win32 layered stage `QRect` avoids per-frame `setGeometry()`
  DWM surface reallocation; capsule geometry morphs in floating-point subpixels
  inside `paintEvent` via a continuous velocity-preserving 2nd-order spring at
  60 FPS, sleeping at 0% CPU when settled and idle.
"""

from collections import deque
from dataclasses import dataclass
from math import ceil, cos, tau
from time import monotonic

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QWidget

from . import equalizer, matrix, radiance, theme
from .capsule import (
    FRAME_MS,
    LISTEN_HEIGHT,
    OUTER,
    STATUS_HEIGHT,
    input_rect,
    outline,
    pulse,
    status_rect,
    surface,
)
from .logo import EMBLEM_SIZE, draw_emblem
from .logo import tray_icon as tray_icon  # noqa: PLC0414 - public re-export
from .preferences import Preferences
from .reveal import CLOSE_MS, OPEN_MS, SWITCH_MS, paint_glitched
from .skins import RESONANCE, skin_for

CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
IVORY = RESONANCE.voice
SIGNAL = RESONANCE.signals
HEIGHT = STATUS_HEIGHT
ROW = 32
SECONDARY_HEIGHT = 50
WRAP_PADDING = 8
CROWN = 96
EMBLEM_LIFT = 30.0
INSET = 17
BADGE_SPACE = 32
MIN_WIDTH = 124
MAX_WIDTH = 528
STAGE_BODY_HEIGHT = 114
HEADER_LINES = 3
HEADER_SIZE = 13
MORPH_MS = 210
TEXT_SLIDE_S = 0.185
WAIT_DWELL_S = 0.45
WIDTH_DEADBAND = 18


def font(size, mono=False, family="", weight=QFont.Weight.Normal):
    return theme.font(size, mono=mono, family=family, weight=weight)


def line(
    p,
    box,
    text,
    size=15,
    color=IVORY,
    *,
    mono=False,
    tail=False,
    align=LEFT,
    family="",
    weight=QFont.Weight.Normal,
):
    p.setPen(QColor(color))
    p.setFont(font(size, mono=mono, family=family, weight=weight))
    mode = Qt.TextElideMode.ElideLeft if tail else Qt.TextElideMode.ElideRight
    p.drawText(box, int(align), p.fontMetrics().elidedText(text, mode, int(box.width())))


def wrap(text, qfont, width, limit):
    """Break text into at most `limit` lines, eliding the last one."""
    if not text:
        return []
    layout = QTextLayout(text, qfont)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    spans = []
    layout.beginLayout()
    while True:
        row = layout.createLine()
        if not row.isValid():
            break
        row.setLineWidth(width)
        spans.append((row.textStart(), row.textLength()))
    layout.endLayout()
    units = text.encode("utf-16-le")

    def piece(start, length=None):
        end = len(units) if length is None else 2 * (start + length)
        return units[2 * start : end].decode("utf-16-le", errors="ignore")

    lines = [piece(s, n).rstrip() for s, n in spans]
    if len(lines) > limit:
        rest = piece(spans[limit - 1][0]).replace("\n", " ")
        metrics = QFontMetricsF(qfont)
        lines = lines[: limit - 1] + [metrics.elidedText(rest, Qt.TextElideMode.ElideRight, width)]
    return lines


def spectrum(p, x, y, values, colors, thickness=2.6):
    p.setPen(Qt.PenStyle.NoPen)
    for index, value in enumerate(values):
        band = round(index * (len(colors) - 1) / max(1, len(values) - 1))
        p.setBrush(QColor(colors[band]))
        left = x + (index - (len(values) - 1) / 2) * 4.4 - thickness / 2
        height = thickness + max(0, value) * 16
        p.drawRoundedRect(
            QRectF(left, y - height / 2, thickness, height), thickness / 2, thickness / 2
        )


class Glass(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        for attr in (
            Qt.WidgetAttribute.WA_TranslucentBackground,
            Qt.WidgetAttribute.WA_TransparentForMouseEvents,
            Qt.WidgetAttribute.WA_ShowWithoutActivating,
        ):
            self.setAttribute(attr)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setProperty("skydiveOverlay", True)


class Marker(Glass):
    """Minimal luminous target ring on the point the next action will use."""

    SIZE = 54

    def show_at(self, point: QPoint):
        half = self.SIZE // 2
        self.setGeometry(point.x() - half, point.y() - half, self.SIZE, self.SIZE)
        self.show()

    def paintEvent(self, event):
        half = self.SIZE / 2
        center = QPointF(half, half)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            glow = theme.glow_dot(theme.SIGNAL, 24, self.devicePixelRatioF())
            p.setOpacity(0.65)
            p.drawImage(center - QPointF(24, 24), glow)
            p.setOpacity(1.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.SIGNAL), 1.6))
            p.drawEllipse(center, 13.5, 13.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.HOT))
            p.drawEllipse(center, 2.6, 2.6)


@dataclass(frozen=True)
class Pose:
    rect: QRectF
    presence: float


@dataclass(frozen=True)
class Block:
    kind: str
    top: float
    height: float
    lines: tuple = ()
    size: float = 15


class _TextSlot:
    """Smooth iPhone Dynamic Island vertical-slide + opacity crossfade between phrases."""

    __slots__ = ("changed", "current", "prev_scrambler", "previous", "scrambler")

    def __init__(self):
        self.current = ""
        self.previous = ""
        self.changed = -10.0
        self.scrambler = matrix.SpeechScrambler()
        self.prev_scrambler = matrix.SpeechScrambler()

    def set_text(self, text: str, now: float, *, animate: bool):
        text = text or ""
        if text == self.current:
            return
        if animate and self.current:
            self.previous = self.current
            self.prev_scrambler.reset()
            self.prev_scrambler.update(self.previous, 0.0)
            self.changed = now
        else:
            self.previous = ""
            self.changed = -10.0
        self.current = text
        self.scrambler.reset()
        self.scrambler.update(text, 0.0)

    def settle(self):
        self.previous = ""
        self.changed = -10.0

    def active(self, now: float) -> bool:
        return bool(self.previous) and (now - self.changed) < TEXT_SLIDE_S

    def draw(self, p: QPainter, box: QRectF, face: QFont, color, accent, now: float | None, *, glow: bool):
        if now is None or not self.previous or (now - self.changed) >= TEXT_SLIDE_S:
            self.previous = ""
            matrix.draw_cyber_speech(
                p, box, self.scrambler, face, color, accent, None, listening=False, glow=glow
            )
            return
        t = max(0.0, min(1.0, (now - self.changed) / TEXT_SLIDE_S))
        e = theme.ease_out(t)
        base_op = p.opacity()
        p.save()
        p.setClipRect(box.adjusted(-4, -2, 4, 2), Qt.ClipOperation.IntersectClip)
        out_alpha = max(0.0, (1.0 - e) ** 1.35)
        if out_alpha > 0.01:
            p.setOpacity(base_op * out_alpha)
            matrix.draw_cyber_speech(
                p,
                box.translated(0.0, -5.0 * e),
                self.prev_scrambler,
                face,
                color,
                accent,
                None,
                listening=False,
                glow=glow,
            )
        in_alpha = theme.ease_out(min(1.0, t * 1.15))
        p.setOpacity(base_op * in_alpha)
        matrix.draw_cyber_speech(
            p,
            box.translated(0.0, 5.0 * (1.0 - e)),
            self.scrambler,
            face,
            color,
            accent,
            None,
            listening=False,
            glow=glow,
        )
        p.restore()


class _SpringTimeline:
    """Velocity-preserving 2nd-order spring controller with deterministic test-time seeking."""

    State = QVariantAnimation.State
    OMEGA = 28.5
    ZETA = 0.86
    ALPHA_OMEGA = 32.0

    def __init__(self, on_step, on_settled, on_sim_settle=None):
        self._on_step = on_step
        self._on_settled = on_settled
        self._on_sim_settle = on_sim_settle
        self._state = self.State.Stopped
        self._duration_ms = MORPH_MS
        self._elapsed = 0.0
        self.pos = [0.0, 0.0, 0.0, 0.0, 1.0]  # cx, top, w, h, presence
        self.vel = [0.0, 0.0, 0.0, 0.0, 0.0]
        self.target = [0.0, 0.0, 0.0, 0.0, 1.0]
        self._anchor_pos = list(self.pos)
        self._anchor_vel = list(self.vel)
        self.glitch_kind = ""
        self.glitch_elapsed = 0.0
        self.glitch_duration = 0.0
        self.initialized = False

    def state(self):
        return self._state

    def duration(self) -> int:
        return int(self._duration_ms)

    def setDuration(self, ms: int):
        self._duration_ms = max(1, int(ms))

    def currentTime(self) -> int:
        if self._state != self.State.Running:
            return int(self._duration_ms)
        return min(int(self._duration_ms), round(self._elapsed * 1000.0))

    def currentValue(self) -> float:
        if self._state != self.State.Running or self._duration_ms <= 0:
            return 1.0
        return max(0.0, min(1.0, (self._elapsed * 1000.0) / self._duration_ms))

    def glitch_progress(self) -> float:
        if not self.glitch_kind or self.glitch_duration <= 0.0:
            return 1.0
        return max(0.0, min(1.0, self.glitch_elapsed / self.glitch_duration))

    def stop(self):
        self._state = self.State.Stopped

    def reset(self):
        self._state = self.State.Stopped
        self.vel = [0.0] * 5
        self.glitch_kind = ""
        self.glitch_elapsed = self.glitch_duration = 0.0
        self._elapsed = 0.0
        self.initialized = False

    @staticmethod
    def _unpack(pose: Pose):
        r = pose.rect
        return [r.center().x(), r.top(), r.width(), r.height(), pose.presence]

    def pose(self) -> Pose | None:
        if not self.initialized:
            return None
        cx, top, w, h, presence = self.pos
        w = max(0.0, w)
        h = max(0.0, h)
        return Pose(QRectF(cx - w / 2.0, top, w, h), max(0.0, min(1.0, presence)))

    def snap(self, pose: Pose):
        vals = self._unpack(pose)
        self.pos = list(vals)
        self.target = list(vals)
        self.vel = [0.0] * 5
        self._anchor_pos = list(vals)
        self._anchor_vel = [0.0] * 5
        self._elapsed = self._duration_ms / 1000.0
        self.glitch_kind = ""
        self.glitch_elapsed = self.glitch_duration = 0.0
        self.initialized = True
        self._state = self.State.Stopped

    def retarget(
        self,
        goal: Pose,
        *,
        start: Pose | None = None,
        duration_ms: int = MORPH_MS,
        glitch_kind: str = "",
        glitch_ms: int = 0,
    ):
        if start is not None or not self.initialized:
            init = self._unpack(start if start is not None else goal)
            self.pos = list(init)
            self.vel = [0.0] * 5
            self.initialized = True
        self.target = self._unpack(goal)
        self._anchor_pos = list(self.pos)
        self._anchor_vel = list(self.vel)
        self._duration_ms = max(1, int(duration_ms))
        self._elapsed = 0.0
        if glitch_kind and glitch_ms > 0:
            self.glitch_kind = glitch_kind
            self.glitch_elapsed = 0.0
            self.glitch_duration = glitch_ms / 1000.0
        elif glitch_kind == "clear":
            self.glitch_kind = ""
            self.glitch_elapsed = self.glitch_duration = 0.0
        if self._is_settled():
            self.pos = list(self.target)
            self.vel = [0.0] * 5
            self._state = self.State.Stopped
        else:
            self._state = self.State.Running

    def _integrate_from(self, base_pos, base_vel, dt: float):
        out_p, out_v = [0.0] * 5, [0.0] * 5
        for i in range(4):
            out_p[i], out_v[i] = theme.spring_step(
                base_pos[i], base_vel[i], self.target[i], dt, omega=self.OMEGA, zeta=self.ZETA
            )
        out_p[4], out_v[4] = theme.spring_step(
            base_pos[4], base_vel[4], self.target[4], dt, omega=self.ALPHA_OMEGA, zeta=1.0
        )
        return out_p, out_v

    def _is_settled(self) -> bool:
        for i in range(4):
            if abs(self.pos[i] - self.target[i]) > 0.18 or abs(self.vel[i]) > 2.2:
                return False
        if abs(self.pos[4] - self.target[4]) > 0.004 or abs(self.vel[4]) > 0.04:
            return False
        return not (self.glitch_kind and self.glitch_elapsed < self.glitch_duration)

    def step(self, dt: float):
        if self._state != self.State.Running or not self.initialized:
            return
        dt = max(0.0, min(0.05, dt))
        if dt <= 0.0:
            return
        self.pos, self.vel = self._integrate_from(self.pos, self.vel, dt)
        self._elapsed += dt
        if self.glitch_kind:
            self.glitch_elapsed += dt
            if self.glitch_elapsed >= self.glitch_duration:
                self.glitch_kind = ""
        if self._is_settled():
            self.pos = list(self.target)
            self.vel = [0.0] * 5
            self._state = self.State.Stopped
            self._on_settled()
        else:
            self._on_step(self.currentValue())

    def setCurrentTime(self, ms: int):
        """Deterministic time seek for offscreen unit tests and preview contact sheets."""
        if not self.initialized:
            if self._on_sim_settle is not None and ms >= self._duration_ms:
                self._on_sim_settle()
            return
        if ms >= self._duration_ms:
            was_running = self._state == self.State.Running
            self.pos = list(self.target)
            self.vel = [0.0] * 5
            self._elapsed = self._duration_ms / 1000.0
            self.glitch_kind = ""
            self.glitch_elapsed = self.glitch_duration
            self._state = self.State.Stopped
            if self._on_sim_settle is not None:
                self._on_sim_settle()
            if was_running:
                self._on_settled()
            else:
                self._on_step(1.0)
            return
        target_s = max(0.0, ms / 1000.0)
        self.pos, self.vel = self._integrate_from(self._anchor_pos, self._anchor_vel, target_s)
        self._elapsed = target_s
        if self.glitch_duration > 0.0 and self.glitch_kind:
            self.glitch_elapsed = target_s
        self._on_step(self.currentValue())


class Island(Glass):
    """Centered floating 3D glowing Cube + two-row Dynamic Island status pill."""

    def __init__(self):
        super().__init__()
        self.preferences = Preferences()
        self.marker = Marker()
        self.animation = _SpringTimeline(self._step, self._settled, self._sim_settled)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self._dwell_timer = QTimer(self)
        self._dwell_timer.setSingleShot(True)
        self._dwell_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._dwell_timer.timeout.connect(self._flush_pending_wait)
        self._pending_wait = None
        self._wait_shown_at = -10.0
        self.mode = self.title = self.detail = self.code = self.live = ""
        self.request = ""
        self.refined = False
        self.continuous = False
        self.started = self.changed = self._last_tick = monotonic()
        self.levels = deque([0.0] * 10, maxlen=10)
        self.listening = self.closing = False
        self.caption_width = 0
        self.body_width = self.body_height = 0
        self.blocks = ()
        self.wrap = False
        self.target = None
        self._from = self._to = None
        self._last_screen = None
        self._screen_name = ""
        self._entering = False
        self._concealed = False
        self._stage = None
        self._stage_cap_h = STAGE_BODY_HEIGHT
        self._anchor_bottom = None
        self.speech = matrix.SpeechScrambler()
        self._slots: dict[object, _TextSlot] = {}

    # ----- public state -------------------------------------------------

    @property
    def skin(self):
        return skin_for(self.preferences.skin)

    def set_continuous(self, active: bool):
        """Toggle ambient hands-free continuous listening visual state (`Ctrl+Alt+Q`)."""
        active = bool(active)
        if active == self.continuous:
            return
        now = monotonic()
        self.continuous = active
        if active:
            self.started = now
            if self.closing:
                self.closing = False
        else:
            self.speech.finalize(now)
        if self.isVisible():
            self._schedule()
            self.update()

    def set_request(self, text, refined=False):
        """Pin the user's command on the compact top row until the task ends."""
        text = " ".join((text or "").split())
        if text == self.request and refined == self.refined:
            return
        self.request, self.refined = text, refined
        if self.mode and self.isVisible() and not self.closing:
            # Avoid flashing a duplicate intermediate transcribe frame right before `wait`.
            if self.mode == "transcribe" and self.title == text and not refined:
                return
            self._layout(self._resolve_screen(self._last_screen))

    def begin_task(self, screen, request: str, status: str = "", detail: str = "", target=None):
        """Atomically pin the user's command on top and transition into the initial task summary."""
        self._dwell_timer.stop()
        self._pending_wait = None
        self.request = " ".join((request or "").split())
        self.refined = False
        self.live = ""
        self.show_state(
            screen,
            "wait",
            status or "正在查看当前画面",
            detail,
            target=target,
            _immediate=True,
        )

    def forget(self):
        self._dwell_timer.stop()
        self._pending_wait = None
        self._wait_shown_at = -10.0
        self._slots.clear()
        self.request = ""
        self.refined = False

    def microphone(self, active):
        if not active and not self.listening and not self.live:
            return
        if active:
            self.started = monotonic()
            self.levels = deque([0.0] * 10, maxlen=10)
            self.caption_width = 0
            self.speech.reset()
        else:
            self.speech.finalize(monotonic())
        self.live = ""
        self.listening = active
        if self.mode and self.isVisible() and not self.closing:
            self._layout(self._resolve_screen(self._last_screen))

    def live_text(self, text):
        if text == self.live:
            return
        now = monotonic()
        self.live = text
        if text:
            self.speech.update(text, now, listening=self.listening or self.continuous)
        else:
            self.speech.reset()
        if self.isVisible() and not self.closing:
            self._layout(self._resolve_screen(self._last_screen), now=now)
            self._schedule()

    def clear(self):
        """Immediate hide, also before screen capture. The request survives;
        `forget` drops it when the task itself ends."""
        self.timer.stop()
        self._dwell_timer.stop()
        self._pending_wait = None
        self._wait_shown_at = -10.0
        self.animation.reset()
        self.marker.hide()
        self.hide()
        self.closing = False
        self.target = None
        self._from = self._to = None
        self._stage = None
        self._stage_cap_h = STAGE_BODY_HEIGHT
        self._anchor_bottom = None
        self._entering = False
        self._concealed = False
        self.mode = self.title = self.detail = self.code = ""
        self.speech.reset()
        self._slots.clear()

    def conceal(self):
        """Hide the island when private frame filtering is unavailable."""
        self.timer.stop()
        self._dwell_timer.stop()
        if self._pending_wait is not None:
            _scr, title, detail, target = self._pending_wait
            self._pending_wait = None
            self.title, self.detail, self.target = title, detail, target
        self.animation.reset()
        self.marker.hide()
        self.hide()
        self.closing = False
        self._from = self._to = None
        self._concealed = bool(self.mode)

    def retire(self):
        self._dwell_timer.stop()
        self._pending_wait = None
        if not self.isVisible():
            return
        self.marker.hide()
        if not self.preferences.motion or self._to is None:
            self.clear()
            self.forget()
            return
        current = self._pose()
        self.closing = True
        self._from = current
        self._to = Pose(current.rect, 0.0)
        self._entering = False
        self.animation.retarget(
            self._to,
            duration_ms=CLOSE_MS,
            glitch_kind="exit",
            glitch_ms=CLOSE_MS,
        )
        self._last_tick = monotonic()
        self._schedule()
        self.update()

    def level(self, value):
        self.levels.append(max(0, min(1, value)))
        # The animation clock consumes the latest samples at display cadence.
        if self.timer.isActive() and self.timer.interval() == FRAME_MS:
            return
        if (
            self.listening or self.continuous or self.mode in ("record", "listen")
        ) and not self.closing:
            self.update()

    def _resolve_screen(self, screen):
        screens = QGuiApplication.screens()
        if screen is not None and screen in screens:
            return screen
        # QScreen wrappers are replaced during DPI and display changes.
        # Recover a still-present monitor by its OS name before falling back.
        try:
            name = screen.name() if screen is not None else ""
        except RuntimeError:
            name = self._screen_name if screen is self._last_screen else ""
        if name:
            matches = [candidate for candidate in screens if candidate.name() == name]
            if len(matches) == 1:
                return matches[0]
        return QGuiApplication.primaryScreen()

    def _flush_pending_wait(self):
        if self._pending_wait is None:
            return
        screen, title, detail, target = self._pending_wait
        self._pending_wait = None
        if not self.isVisible() or self.closing or self.mode != "wait":
            return
        self.show_state(screen, "wait", title, detail, target=target, _immediate=True)

    def _sim_settled(self):
        """Advance dwell clock when deterministic unit tests call `setCurrentTime(duration)`."""
        if self._pending_wait is not None:
            self._dwell_timer.stop()
            self._flush_pending_wait()
        self._wait_shown_at -= WAIT_DWELL_S

    def show_state(self, screen, mode, title="", detail="", target=None, *, _immediate=False):
        now = monotonic()
        screen = self._resolve_screen(screen)
        if screen is None:
            self._dwell_timer.stop()
            self._pending_wait = None
            self.conceal()
            return
        if mode != "wait" or _immediate:
            self._dwell_timer.stop()
            self._pending_wait = None
        elif (
            self.mode == "wait"
            and self.isVisible()
            and not self.closing
            and not self._concealed
            and self.preferences.motion
            and self._last_screen is screen
        ):
            if (
                (title, detail, target) == (self.title, self.detail, self.target)
                and self._pending_wait is None
            ):
                return
            elapsed = now - self._wait_shown_at
            if elapsed < WAIT_DWELL_S:
                self._pending_wait = (screen, title, detail, target)
                self._dwell_timer.start(max(1, ceil((WAIT_DWELL_S - elapsed) * 1000.0)))
                return

        self.marker.hide()
        if self._last_screen is not screen:
            # Never create a transparent animation window spanning two displays.
            self._dwell_timer.stop()
            self._pending_wait = None
            self.animation.reset()
            self._from = self._to = None
            self._stage = None
            self._stage_cap_h = STAGE_BODY_HEIGHT
            self._anchor_bottom = None
        self._last_screen = screen
        self._screen_name = screen.name()
        prev_mode = self.mode
        if mode != prev_mode:
            self.changed = now
            if mode not in ("record", "transcribe", "listen"):
                self.caption_width = 0
        if mode == "wait":
            self._wait_shown_at = now
        if mode == "record" and not self.listening:
            self.microphone(True)
        self.mode, self.detail, self.target = mode, detail, target
        self.title, self.code = title, ""
        if mode == "confirm":
            self.title, _, self.code = title.partition("\n")
        if mode in ("record", "transcribe") and not self.request:
            spoken = (
                detail if mode == "record" else (detail or ("" if title == "正在识别…" else title))
            )
            self.speech.update(spoken, now, listening=mode == "record", final=mode == "transcribe")
            if mode == "record":
                self.detail = self.speech.text
        elif mode == "listen" and not self.request and detail and not title:
            self.speech.update(detail, now, listening=True)
            self.detail = self.speech.text
        self._layout(screen, prev_mode=prev_mode, now=now)
        if target is not None:
            self.marker.show_at(target)

    # ----- layout -------------------------------------------------------

    def present_transcript(self, screen, words):
        """Show the final ASR result including corrections beyond the live prefix."""
        self.microphone(False)
        self.forget()
        self.show_state(screen, "transcribe", words, words)
        self.speech.reveal_all()
        self.update()

    def _content(self):
        if self.mode in ("record", "transcribe"):
            return self.detail or self.title, ""
        if self.mode == "listen":
            if self.live:
                return self.live, self.title
            if not self.title and self.detail:
                return self.detail, ""
            if self.title and self.detail == self.title:
                return self.title, ""
            return self.title, self.detail
        if self.mode == "resume":
            return self.detail, self.title
        if self.mode == "confirm":
            return self.title, ""
        if self.live:
            return self.live, self.title
        return self.title, self.detail

    def _row(self):
        primary, secondary = self._content()
        if (
            self.mode == "transcribe"
            and self.request
            and primary in ("", self.detail)
            and self.title
            and self.title != self.request
        ):
            primary = self.title
        if self.request and primary == self.request:
            primary, secondary = (secondary if secondary != self.request else ""), ""
        if self.request and not primary and self.mode in ("transcribe", "wait"):
            primary = "正在准备…"
        return primary, secondary

    def _header_font(self):
        return font(HEADER_SIZE, family=self.skin.family, weight=QFont.Weight.Normal)

    def _row_size(self):
        return 14 if self.mode == "listen" else 15.5

    def _row_font(self, size=None):
        return font(
            size or self._row_size(),
            family=self.skin.family,
            weight=QFont.Weight.Normal,
        )

    def _speech_streaming(self):
        if self.mode == "confirm" or (self.mode == "transcribe" and self.wrap):
            return False
        if self.request:
            return bool(self.live)
        if self.mode == "listen" and not self.title and bool(self.detail or self.speech.text):
            return True
        return self.mode in ("record", "transcribe") and (
            self.listening or bool(self.speech.text) or self.mode == "record"
        )

    def _has_side_badge(self, primary: str) -> bool:
        if not primary:
            return False
        if self.listening or self.continuous or self.mode in ("record", "listen"):
            return True
        return self.mode in ("wait", "transcribe", "done", "error", "resume")

    def _text_margins(self, primary: str):
        """Return `(left_inset, right_inset)` inside the pill."""
        badge = BADGE_SPACE
        if primary and self.mode in ("wait", "transcribe") and not self.listening:
            badge = BADGE_SPACE + 22
        right = INSET + (badge if self._has_side_badge(primary) else 0)
        return INSET, right

    def _measure(self, limit):
        """Return (width, height, blocks) for the current content."""
        family = self.skin.family
        primary, secondary = self._row()
        head = self._header_font()
        head_metrics = QFontMetricsF(head)
        size = self._row_size()
        row_qfont = self._row_font(size)
        main = QFontMetricsF(row_qfont)
        small = QFontMetricsF(font(12.5, family=family))
        left_pad, right_pad = self._text_margins(primary)
        natural = max(main.horizontalAdvance(primary), small.horizontalAdvance(secondary))
        if (
            self._speech_streaming()
            and (self.listening or self.mode in ("record", "listen"))
            and primary
        ):
            natural += 36
        width = natural + left_pad + right_pad + 6
        if self.request:
            width = max(width, head_metrics.horizontalAdvance(self.request) + 2 * INSET + 8)
        if self.mode in ("record", "listen") and not primary and not self.request:
            width = MIN_WIDTH
        if self.mode == "confirm":
            code = QFontMetricsF(font(12.5, mono=True))
            longest = max((code.horizontalAdvance(s) for s in self.code.splitlines()), default=0)
            width = max(width, 268, longest + 2 * INSET + 26)
        w = min(limit, max(MIN_WIDTH if not self.request else 236, width))
        if (
            self.mode in ("record", "transcribe")
            and (primary or self.caption_width)
            and not self.request
        ):
            self.caption_width = min(limit, max(w, self.caption_width))
            w = self.caption_width

        blocks = []
        # Top clearance ensures text sits cleanly below the centered 3D Cube's bottom vertex.
        y = 0.0
        if self.request:
            lines = wrap(self.request, head, w - 2 * INSET, HEADER_LINES)
            step = head_metrics.lineSpacing() + 1
            top = 7
            blocks.append(Block("header", top, step * len(lines), tuple(lines), HEADER_SIZE))
            y = top + step * len(lines) + 4
            blocks.append(Block("rule", y, 1))
            y += 1
        if self.mode == "confirm":
            title_font = font(14.5, family=family)
            lines = wrap(self.title, title_font, w - 2 * INSET, 6)
            step = QFontMetricsF(title_font).lineSpacing()
            y += 10 if not self.request else 7
            blocks.append(Block("title", y, step * len(lines), tuple(lines), 14.5))
            y += step * len(lines)
            if self.code:
                code_font = font(12.5, mono=True)
                code_lines = []
                for source in self.code.splitlines() or [""]:
                    code_lines += wrap(source, code_font, w - 2 * INSET - 20, 4) or [""]
                code_lines = code_lines[:12]
                step = QFontMetricsF(code_font).lineSpacing()
                y += 9
                height = step * len(code_lines) + 16
                blocks.append(Block("code", y, height, tuple(code_lines), 12.5))
                y += height
            if self.listening:
                y += 8
                blocks.append(Block("listen", y, 24))
                y += 24
            y += 10
            blocks.append(Block("keys", y, 24))
            y += 24 + 12
            self.wrap = False
            return w, y, tuple(blocks)

        text_width = max(40.0, w - left_pad - right_pad)
        self.wrap = (
            not secondary
            and self.mode in ("done", "error", "wait", "transcribe")
            and main.horizontalAdvance(primary) > text_width
        )
        if self.wrap:
            lines = wrap(primary, row_qfont, text_width, 10 if self.mode == "transcribe" else 4)
            step = main.lineSpacing()
            height = step * len(lines) + 2 * WRAP_PADDING
            blocks.append(Block("row", y, height, tuple(lines), size))
            y += height
        else:
            if secondary:
                height = SECONDARY_HEIGHT
            elif self.request:
                height = ROW
            else:
                height = LISTEN_HEIGHT if self.mode == "listen" else HEIGHT
            blocks.append(Block("row", y, height, (primary, secondary), size))
            y += height
        return w, y, tuple(blocks)

    def _compute_goal_and_stage(self, bounds: QRect, limit: int, w: int, h: int):
        """Compute exact screen `goal` rect and a stable padded stage `QRect`.

        Keeps the capsule at the identical screen position above `Composer` (or at
        top of screen) while holding `Glass` geometry constant across resizes so
        Win32 DWM never reallocates the layered window surface per frame.
        """
        raw = status_rect(bounds, w, h, self.preferences.bottom, self.target)
        top_y = bounds.top() + 4
        at_bottom = raw.top() > top_y or (
            self.preferences.bottom
            and (self.target is None or not raw.adjusted(-24, -24, 24, 24).contains(self.target))
        )
        current_pose = self._pose()
        cur_h = ceil(current_pose.rect.height()) if current_pose is not None else h
        needed_h = max(h, cur_h)
        if self._anchor_bottom != at_bottom:
            self._stage_cap_h = STAGE_BODY_HEIGHT
            self._anchor_bottom = at_bottom
        if needed_h > self._stage_cap_h:
            self._stage_cap_h = ceil(needed_h / 64) * 64

        pad_x, pad_bottom = 4, 8
        stage_w = limit + 2 * OUTER + 2 * pad_x
        stage_h = self._stage_cap_h + CROWN + 2 * OUTER + pad_bottom
        stage_left = bounds.left() + (bounds.width() - stage_w) // 2
        if at_bottom:
            editor_top = input_rect(bounds).top()
            stage_top = max(top_y, editor_top - stage_h)
            stage = QRect(stage_left, stage_top, stage_w, stage_h)
            goal_top = float(stage.bottom() + 1 - OUTER - pad_bottom - h)
        else:
            stage = QRect(stage_left, top_y, stage_w, stage_h)
            goal_top = float(stage.top() + OUTER + CROWN)
        cx = bounds.left() + bounds.width() / 2.0
        goal = QRectF(cx - w / 2.0, goal_top, float(w), float(h))
        return goal, stage

    def _layout(self, screen, *, prev_mode: str = "", now: float | None = None):
        if screen is None:
            return
        if now is None:
            now = monotonic()
        bounds = screen.availableGeometry()
        limit = min(MAX_WIDTH, bounds.width() - 2 * OUTER - 8)
        w, h, blocks = self._measure(limit)
        w, h = round(w), round(h)
        was_concealed = self._concealed
        self._concealed = False
        arriving = not self.isVisible() or self._to is None
        # Width hysteresis deadband prevents minor horizontal jitter on consecutive `wait` captions.
        if (
            prev_mode == "wait"
            and self.mode == "wait"
            and not arriving
            and not was_concealed
            and not self.closing
            and self._to is not None
        ):
            prev_w = round(self._to.rect.width())
            prev_h = round(self._to.rect.height())
            if h == prev_h and 0 < (prev_w - w) <= WIDTH_DEADBAND:
                w = prev_w
        self.body_width, self.body_height, self.blocks = w, h, blocks

        entering = (arriving and not was_concealed) or self.closing
        motion = self.preferences.motion

        goal, stage = self._compute_goal_and_stage(bounds, limit, w, h)
        self._stage = stage
        if self.geometry() != stage:
            self.setGeometry(stage)

        endpoint = Pose(goal, 1.0)
        major_switch = (
            motion
            and not arriving
            and not was_concealed
            and not self.closing
            and bool(prev_mode)
            and prev_mode != self.mode
            and (self.mode in ("confirm", "error") or prev_mode == "confirm")
        )

        # Sync text slots with smooth crossfade when already visible.
        self._sync_text_slots(now, animate=motion and not arriving and not was_concealed)

        if not arriving and not self.closing and self._to == endpoint and motion and not major_switch:
            self._schedule()
            self.update()
            return

        start = self._pose() if not arriving else endpoint
        if entering:
            # Slightly compact initial seed springs open organically on arrival.
            seed = QRectF(
                goal.center().x() - goal.width() * 0.44,
                goal.top() + 3.0,
                goal.width() * 0.88,
                goal.height(),
            )
            start = Pose(seed if motion else goal, 0.0)

        self.closing = False
        self._entering = entering and motion
        self._from, self._to = start, endpoint

        if not self.isVisible():
            self.show()

        if motion and (start != endpoint or major_switch):
            if entering:
                self.animation.retarget(
                    endpoint,
                    start=start,
                    duration_ms=OPEN_MS,
                    glitch_kind="enter",
                    glitch_ms=OPEN_MS,
                )
            elif major_switch:
                self.animation.retarget(
                    endpoint,
                    duration_ms=MORPH_MS,
                    glitch_kind="switch",
                    glitch_ms=SWITCH_MS,
                )
            else:
                self.animation.retarget(endpoint, duration_ms=MORPH_MS)
        else:
            self._from = endpoint
            self.animation.snap(endpoint)

        self._last_tick = now
        self._schedule()
        self.update()

    def _sync_text_slots(self, now: float, *, animate: bool):
        active_keys = set()
        for block in self.blocks:
            if block.kind in ("header", "title"):
                for idx, txt in enumerate(block.lines):
                    key = (block.kind, idx)
                    active_keys.add(key)
                    slot = self._slots.get(key)
                    if slot is None:
                        self._slots[key] = slot = _TextSlot()
                        slot.set_text(txt, now, animate=False)
                    else:
                        slot.set_text(txt, now, animate=animate)
            elif block.kind == "row" and not self._speech_streaming():
                if self.wrap:
                    for idx, txt in enumerate(block.lines):
                        key = ("body", idx)
                        active_keys.add(key)
                        slot = self._slots.get(key)
                        if slot is None:
                            self._slots[key] = slot = _TextSlot()
                            slot.set_text(txt, now, animate=False)
                        else:
                            slot.set_text(txt, now, animate=animate)
                else:
                    primary, secondary = block.lines
                    for name, txt in (("primary", primary), ("secondary", secondary)):
                        if txt:
                            active_keys.add(name)
                            slot = self._slots.get(name)
                            if slot is None:
                                self._slots[name] = slot = _TextSlot()
                                slot.set_text(txt, now, animate=False)
                            else:
                                slot.set_text(txt, now, animate=animate)
        for stale in tuple(self._slots.keys() - active_keys):
            del self._slots[stale]

    def _speech_animating(self, now):
        if not self.preferences.motion:
            return False
        if self.speech.text and self.speech.settled_count(now) < len(self.speech.text):
            return True
        return self._speech_streaming() and (
            self.listening or self.continuous or self.mode in ("record", "listen")
        )

    def _text_animating(self, now) -> bool:
        if not self.preferences.motion:
            return False
        return any(slot.active(now) for slot in self._slots.values())

    def _needs_frames(self, now: float) -> bool:
        if not self.preferences.motion:
            return False
        return (
            self.animation.state() == QVariantAnimation.State.Running
            or self.closing
            or self.listening
            or self.continuous
            or self.mode in ("record", "wait", "transcribe", "listen")
            or self._speech_animating(now)
            or self._text_animating(now)
        )

    def _schedule(self):
        now = monotonic()
        if not self.preferences.motion:
            primary, _ = self._row()
            if self.mode == "record" and not primary and not self.live:
                self.timer.start(1000)
            else:
                self.timer.stop()
            return
        if self._needs_frames(now):
            if not self.timer.isActive() or self.timer.interval() != FRAME_MS:
                self._last_tick = now
                self.timer.start(FRAME_MS)
        else:
            self.timer.stop()

    def _tick(self):
        now = monotonic()
        dt = max(0.0, now - self._last_tick)
        self._last_tick = now
        if self.animation.state() == QVariantAnimation.State.Running:
            self.animation.step(dt)
        if not self.isVisible():
            return
        if not self._needs_frames(now):
            self.timer.stop()
        self.update()

    def _progress(self):
        return self.animation.currentValue()

    def _pose(self):
        if self._to is None:
            return None
        pose = self.animation.pose()
        return pose if pose is not None else self._to

    def _content_alpha(self):
        # The shell and foreground have a single shared transition opacity.
        pose = self._pose()
        return pose.presence if pose is not None else 1.0

    def _step(self, _value):
        self.update()

    def _settled(self):
        for slot in self._slots.values():
            slot.settle()
        if self.closing:
            self.clear()
            self.forget()
            return
        if self._to is not None:
            self._from = self._to
            self._entering = False
            self._schedule()
            self.update()

    def closeEvent(self, event):
        self.timer.stop()
        self._dwell_timer.stop()
        self._pending_wait = None
        self.marker.close()
        super().closeEvent(event)

    # ----- painting -----------------------------------------------------

    def _energy(self):
        if not self.preferences.motion:
            return 0.5
        return min(1.0, sum(self.levels) * 0.17)

    def _light_state(self, now: float):
        if self.listening or self.mode == "record":
            phase = ((now - self.started) / 2.2) % 1.0 if self.preferences.motion else 0.0
            return phase, 0.54 + 0.46 * self._energy()
        if self.mode == "listen" or self.continuous:
            if not self.preferences.motion:
                return 0.0, 0.48
            phase = ((now - self.started) / 2.8) % 1.0
            ambient = 0.38 - 0.12 * cos(tau * phase)
            return phase, min(1.0, ambient + 0.56 * self._energy())
        if self.mode in ("wait", "transcribe"):
            return pulse(now - self.changed if self.preferences.motion else None)
        if self.mode == "error":
            return 0.0, 0.34
        return 0.0, 0.54

    def _cube_phase(self, now: float) -> float:
        if not self.preferences.motion:
            return 0.0
        if (
            self.listening
            or self.continuous
            or self.mode in ("record", "listen", "wait", "transcribe")
        ):
            rate = 2.4 if (self.listening or self.mode in ("record", "wait", "transcribe")) else 3.2
            return ((now - self.started) / rate) % 1.0
        return 0.0

    def _signal(self, p, x, y):
        if self.skin.wave in ("色带", "单色"):
            phase = (monotonic() - self.started) / 1.45 if self.preferences.motion else 0
            equalizer.signal(p, QPointF(x, y), self.skin, phase, self._energy(), self.levels)
            return
        if self.skin.wave == "光谱":
            levels = []
            for index, weight in enumerate((0.35, 0.75, 1.0, 0.88, 0.65, 0.30)):
                sample = sum(self.levels[n] for n in range(index, index + 5)) / 5
                levels.append(sample * weight)
            spectrum(p, x, y, levels, self.skin.signals)
            return
        p.setPen(Qt.PenStyle.NoPen)
        for index, weight in enumerate((0.48, 0.85, 1.0, 0.82, 0.45)):
            sample = sum(self.levels[n] for n in range(index, index + 6)) / 6
            p.setBrush(QColor(self.skin.signals[round(index * 0.75)]))
            p.drawEllipse(QPointF(x + (index - 2) * 4.2, y - sample * weight * 8), 1.4, 1.4)

    def _paint_badge(self, p, center: QPointF):
        """Compact trailing status/stop badge inside the pill (click-through Glass)."""
        skin = self.skin
        if self.listening or (
            (self.continuous or self.mode in ("record", "listen"))
            and self.mode not in ("wait", "transcribe", "done", "error", "resume")
        ):
            self._signal(p, center.x(), center.y())
            return
        p.save()
        p.translate(center)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.mode in ("wait", "transcribe"):
            # Iconic circular stop affordance (■) + whisper-quiet Esc hint, matching Skydive HUD.
            p.setFont(font(10.5, mono=True))
            p.setPen(theme.tint(skin.muted, 155))
            p.drawText(QRectF(-40, -9, 26, 18), int(CENTER), "Esc")
            p.setPen(QPen(theme.tint(skin.accent, 118), 1.15))
            p.setBrush(theme.tint(theme.mix(skin.island, "#000000", 0.45), 220))
            p.drawEllipse(QPointF(0, 0), 10.5, 10.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(skin.voice))
            p.drawRoundedRect(QRectF(-3.6, -3.6, 7.2, 7.2), 1.7, 1.7)
        elif self.mode == "done":
            pen = QPen(
                QColor(skin.accent),
                2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            p.setPen(pen)
            check = QPainterPath(QPointF(-5.5, 0.3))
            check.lineTo(-1.8, 4.0)
            check.lineTo(5.8, -4.2)
            p.drawPath(check)
        elif self.mode == "error":
            p.setPen(QPen(QColor(theme.AMBER), 1.7))
            p.drawEllipse(QPointF(), 7.5, 7.5)
            p.setPen(QPen(QColor(theme.AMBER), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(0, -3.6), QPointF(0, 0.9))
            p.drawPoint(QPointF(0, 3.8))
        elif self.mode == "resume":
            p.setPen(QPen(QColor(skin.voice), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for dx in (-2.6, 2.6):
                p.drawLine(QPointF(dx, -5), QPointF(dx, 5))
        p.restore()

    def _slot(self, key, text: str) -> _TextSlot:
        slot = self._slots.get(key)
        if slot is None:
            self._slots[key] = slot = _TextSlot()
            slot.set_text(text, 0.0, animate=False)
        elif slot.current != text and not self.preferences.motion:
            slot.set_text(text, 0.0, animate=False)
        return slot

    def _paint_slot(self, p, key, box: QRectF, text: str, face: QFont, color, now: float | None):
        slot = self._slot(key, text)
        slot.draw(p, box, face, color, self.skin.accent, now, glow=self.skin.shadow)

    def _paint_header(self, p, block, w, now):
        """Smaller top row showing the user's command."""
        skin = self.skin
        step = block.height / max(1, len(block.lines))
        motion_now = now if self.preferences.motion else None
        for index, text in enumerate(block.lines):
            self._paint_slot(
                p,
                ("header", index),
                QRectF(INSET, block.top + index * step, w - 2 * INSET, step),
                text,
                self._header_font(),
                theme.mix(skin.voice, skin.muted, 0.40),
                motion_now,
            )

    def _paint_rule(self, p, block, w):
        skin = self.skin
        y = block.top + 0.5
        p.setPen(QPen(theme.tint(skin.voice, 26), 1))
        p.drawLine(QPointF(INSET, y), QPointF(w - INSET, y))
        p.setPen(QPen(theme.tint(skin.accent, 120), 1))
        p.drawLine(QPointF(w / 2 - 12, y), QPointF(w / 2 + 12, y))

    def _paint_row(self, p, block, w, phase, energy, now):
        skin = self.skin
        primary_hint = block.lines[0] if block.lines else ""
        left_pad, right_pad = self._text_margins(primary_hint)
        width = max(32.0, w - left_pad - right_pad)
        size = block.size
        row_qfont = self._row_font(size)
        tone = skin.voice
        motion_now = now if self.preferences.motion else None
        # Empty ambient listen / push-to-talk pill: center the glowing audio equalizer below the Cube.
        if not primary_hint and self.mode in ("record", "listen"):
            if not self.preferences.motion and self.mode == "record":
                seconds = int(now - self.started)
                line(
                    p,
                    QRectF(INSET, block.top, w - 2 * INSET, block.height),
                    f"{seconds // 60:02}:{seconds % 60:02}",
                    13.5,
                    tone,
                    mono=True,
                    align=CENTER,
                )
            else:
                self._signal(p, w / 2.0, block.top + block.height / 2.0)
            return

        if self._has_side_badge(primary_hint):
            badge_y = block.top + (18.0 if self.wrap else block.height / 2.0)
            self._paint_badge(p, QPointF(w - INSET - 8.0, badge_y))

        if self._speech_streaming():
            box = QRectF(left_pad, block.top, width, block.height)
            if self.request and self.live:
                top_box = QRectF(left_pad, block.top + 4, width, 22)
                matrix.draw_cyber_speech(
                    p,
                    top_box,
                    self.speech,
                    row_qfont,
                    tone,
                    skin.accent,
                    motion_now,
                    listening=self.listening or self.continuous,
                    energy=self._energy(),
                    glow=skin.shadow,
                )
                line(
                    p,
                    QRectF(left_pad, block.top + 26, width, 18),
                    self.title,
                    12.5,
                    skin.muted,
                    family=skin.family,
                )
                return
            matrix.draw_cyber_speech(
                p,
                box,
                self.speech,
                row_qfont,
                tone,
                skin.accent,
                motion_now,
                listening=(self.listening or self.mode in ("record", "listen")),
                energy=self._energy(),
                glow=skin.shadow,
            )
            return

        if self.wrap:
            step = (block.height - 2 * WRAP_PADDING) / max(1, len(block.lines))
            for index, text in enumerate(block.lines):
                self._paint_slot(
                    p,
                    ("body", index),
                    QRectF(left_pad, block.top + WRAP_PADDING + index * step, width, step),
                    text,
                    row_qfont,
                    tone,
                    motion_now,
                )
            return

        primary, secondary = block.lines
        if secondary:
            y0 = block.top + (block.height - 40) / 2.0
            self._paint_slot(
                p,
                "primary",
                QRectF(left_pad, y0, width, 22),
                primary,
                row_qfont,
                tone,
                motion_now,
            )
            self._paint_slot(
                p,
                "secondary",
                QRectF(left_pad, y0 + 22.0, width, 18),
                secondary,
                font(12.5, family=skin.family),
                skin.muted,
                motion_now,
            )
        else:
            # Center single-line standalone status captions symmetrically beneath the 3D Cube.
            box_x = left_pad
            if not self.request and not self._has_side_badge(primary):
                adv = QFontMetricsF(row_qfont).horizontalAdvance(primary)
                if adv < width - 4:
                    box_x = max(left_pad, (w - adv) / 2.0)
            self._paint_slot(
                p,
                "primary",
                QRectF(box_x, block.top, w - box_x - right_pad + 2, block.height),
                primary,
                row_qfont,
                tone,
                motion_now,
            )

    def _paint_confirm(self, p, block, w, now):
        skin = self.skin
        width = w - 2 * INSET
        motion_now = now if self.preferences.motion else None
        if block.kind == "title":
            step = block.height / max(1, len(block.lines))
            for index, text in enumerate(block.lines):
                self._paint_slot(
                    p,
                    ("title", index),
                    QRectF(INSET, block.top + index * step, width, step),
                    text,
                    font(block.size, family=skin.family),
                    skin.voice,
                    motion_now,
                )
        elif block.kind == "code":
            panel = QRectF(INSET, block.top, width, block.height)
            p.setPen(QPen(theme.tint(skin.voice, 28), 1))
            p.setBrush(theme.tint("#000000", 85))
            p.drawRoundedRect(panel.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            p.setFont(font(block.size, mono=True))
            p.setPen(theme.mix(skin.voice, skin.accent, 0.16))
            step = (block.height - 16) / max(1, len(block.lines))
            for index, text in enumerate(block.lines):
                p.drawText(
                    QRectF(INSET + 12, block.top + 8 + index * step, width - 20, step),
                    int(LEFT),
                    text,
                )
        elif block.kind == "listen":
            self._signal(p, INSET + 9, block.top + block.height / 2)
            box = QRectF(INSET + 26, block.top, width - 26, block.height)
            matrix.draw_cyber_speech(
                p,
                box,
                self.speech,
                font(13, family=skin.family),
                skin.voice,
                skin.accent,
                motion_now,
                listening=True,
                energy=self._energy(),
                glow=skin.shadow,
            )
        elif block.kind == "keys":
            x = INSET
            for key, action, primary in (("F9", "执行", True), ("Esc", "取消", False)):
                metrics = QFontMetricsF(font(11.5, mono=True))
                key_w = max(28, metrics.horizontalAdvance(key) + 14)
                rect = QRectF(x, block.top + 2, key_w, 20)
                if primary:
                    scale = p.device().devicePixelRatioF() if p.device() else 1.0
                    p.save()
                    p.setOpacity(p.opacity() * 0.45)
                    glow = theme.glow_dot(QColor(skin.accent).name(), 18, scale)
                    p.drawImage(rect.center() - QPointF(18, 18), glow)
                    p.restore()
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(skin.accent))
                else:
                    p.setPen(QPen(theme.tint(skin.voice, 82), 1))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
                line(
                    p,
                    rect,
                    key,
                    11.5,
                    skin.island if primary else skin.voice,
                    mono=True,
                    align=CENTER,
                )
                line(
                    p,
                    QRectF(rect.right() + 8, block.top, 48, 24),
                    action,
                    13,
                    skin.voice,
                    family=skin.family,
                )
                x = rect.right() + 8 + QFontMetricsF(font(13)).horizontalAdvance(action) + 22

    def _local_pose(self):
        pose = self._pose()
        if pose is None:
            # Embedded SkinEditor preview widget.
            if self.height() >= self.body_height + CROWN + 2 * OUTER:
                top = float(OUTER + CROWN)
            else:
                top = float(max(OUTER, self.height() - self.body_height - OUTER))
            rect = QRectF(
                (self.width() - self.body_width) / 2.0,
                top,
                self.body_width,
                self.body_height,
            )
            return Pose(rect, 1.0)
        origin = QPointF(self.geometry().topLeft())
        return Pose(pose.rect.translated(-origin), pose.presence)

    def paintEvent(self, event):
        if not self.mode:
            return
        if not self.blocks:
            self.body_width, self.body_height, self.blocks = self._measure(MAX_WIDTH)
        pose = self._local_pose()
        rect = pose.rect
        if rect.width() < 1 or rect.height() < 1 or pose.presence <= 0:
            return
        now = monotonic()
        skin = self.skin
        radius = min(self.body_height / 2, skin.radius)
        phase, energy = self._light_state(now)
        cube_phase = self._cube_phase(now)
        dpr = self.devicePixelRatioF()

        glitch_kind = self.animation.glitch_kind
        glitch_t = self.animation.glitch_progress()
        active_glitch = bool(glitch_kind) and glitch_t < 1.0

        with QPainter(self) as p:
            p.setOpacity(pose.presence)
            if active_glitch:
                bounds = QRectF(self.rect())
                paint_glitched(
                    p,
                    rect,
                    bounds,
                    lambda gp: self._paint(gp, rect, radius, phase, cube_phase, energy, now, dpr),
                    glitch_t,
                    closing=(self.closing or glitch_kind == "exit"),
                    kind=glitch_kind,
                    accent=skin.accent,
                    dpr=dpr,
                )
            else:
                self._paint(p, rect, radius, phase, cube_phase, energy, now, dpr)

    def _paint(self, p, rect: QRectF, radius, phase, cube_phase, energy, now, dpr):
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        skin = self.skin
        emblem_accent = (
            theme.mix(skin.accent, theme.AMBER, 0.55).name()
            if self.mode == "error"
            else skin.accent
        )

        # Compute floating 3D Cube size & top-center anchor (adapts gracefully if embedded in SkinEditor).
        headroom = rect.top()
        emblem_size = EMBLEM_SIZE if headroom >= CROWN + 8 else max(24.0, headroom * 0.85)
        lift = EMBLEM_LIFT * (emblem_size / EMBLEM_SIZE)
        emblem_center = QPointF(rect.center().x(), rect.top() - lift)

        # 1. Capsule nine-slice glass body and rim rails.
        shell = surface(radius, skin, self.preferences.opacity, dpr)
        shell.draw(p, rect, energy)
        age = now - self.started if self.preferences.motion else 0.0
        if skin.shadow:
            radiance.reflections(p, rect, emblem_accent, age, energy, crown=True)
            if self.preferences.motion and headroom >= CROWN:
                radiance.dust(p, rect, emblem_accent, age, energy, crown=True)

        # 2. Clipped interior: top-center crown reflection from the floating Cube + text rows.
        p.save()
        p.setClipPath(outline(rect, radius))
        if skin.shadow:
            crown_glow = QRadialGradient(emblem_center + QPointF(0, 8), emblem_size * 0.95)
            crown_glow.setColorAt(0.0, theme.tint(theme.HOT, round(68 + 52 * energy)))
            crown_glow.setColorAt(0.55, theme.tint(emblem_accent, round(20 + 12 * energy)))
            crown_glow.setColorAt(1.0, theme.tint(emblem_accent, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(crown_glow)
            p.drawRect(QRectF(rect.left(), rect.top(), rect.width(), min(rect.height(), 30.0)))

        # Center content inside the animated capsule width so symmetric spring morphing
        # keeps single-line centered labels aligned directly under the floating 3D Cube.
        w = self.body_width
        dx = (rect.width() - w) / 2.0 if not self._speech_streaming() and not self.request else 0.0
        p.translate(round((rect.left() + dx) * dpr) / dpr, round(rect.top() * dpr) / dpr)
        for block in self.blocks:
            if block.kind == "header":
                self._paint_header(p, block, w, now)
            elif block.kind == "rule":
                self._paint_rule(p, block, w)
            elif block.kind == "row":
                self._paint_row(p, block, w, phase, energy, now)
            else:
                self._paint_confirm(p, block, w, now)
        p.restore()

        # 3. Iconic enlarged rotating 3D faceted/wireframe Cube floating at top-center.
        draw_emblem(
            p,
            emblem_center,
            emblem_size,
            cube_phase,
            accent=emblem_accent,
            energy=energy,
            glow=skin.shadow,
        )
