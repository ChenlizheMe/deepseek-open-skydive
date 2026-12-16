"""Click-through assistant cursor and feedback for completed native events."""

from math import exp, hypot
from time import monotonic

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QImage, QPainter

from .island import Glass
from .motion import ease_motion, motion_duration
from .pointer_effects import HOTSPOT, SIZE, Pulse, ring
from .pointer_effects import sprite as _sprite

MIN_OPACITY = 0.62
MAX_PULSES = 8
MAX_AREA = 512 * 512

__all__ = [
    "HOTSPOT",
    "MIN_OPACITY",
    "SIZE",
    "Pointer",
    "cursor_image",
    "ease_motion",
    "fade_opacity",
    "motion_duration",
    "opacity_for_distance",
]


def opacity_for_distance(distance: float) -> float:
    """Use logical pixels on every display and blend the two ends smoothly."""
    ratio = max(0.0, min(1.0, (distance - 12) / 92))
    return MIN_OPACITY + (1 - MIN_OPACITY) * ratio * ratio * (3 - 2 * ratio)


def fade_opacity(current: float, target: float, elapsed: float) -> float:
    """Frame-rate independent easing, snapping when the difference is subpixel."""
    value = target + (current - target) * exp(-max(elapsed, 0) / 0.105)
    return target if abs(value - target) < 1 / 255 else value


def cursor_image() -> QImage:
    """Return a detached-on-write copy of the transparent logical-size cursor."""
    return QImage(_sprite(1))


class Pointer(Glass):
    def __init__(self):
        super().__init__()
        self.resize(SIZE)
        self.pulses: list[Pulse] = []
        self.held: set[str] = set()
        self.opacity = 1.0
        self.pinned = False
        self.hotspot = QPoint()
        self.last_tick = monotonic()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)

    def show_at(self, point: QPoint):
        self.hotspot = QPoint(point)
        screen = QGuiApplication.screenAt(point)
        if screen is not None and self.screen() != screen:
            self.pulses.clear()
            self.setScreen(screen)
        self._place()
        if not self.isVisible():
            self.show()
        elif self.timer.interval() != 16:
            self.timer.setInterval(16)

    def _place(self):
        """Keep events at their screen coordinates inside the same overlay window."""
        bounds = QRect(self.hotspot - HOTSPOT, SIZE)
        for i in range(len(self.pulses) - 1, -1, -1):
            candidate = bounds.united(QRect(self.pulses[i].point - HOTSPOT, SIZE))
            if candidate.width() * candidate.height() > MAX_AREA:
                # A jump across the desktop must not allocate a screen-sized surface.
                del self.pulses[: i + 1]
                break
            bounds = candidate
        self.setGeometry(bounds)
        if self.pulses:
            self.update()

    def feedback(self, name, *args):
        """Called only after successful input, with the arrow already at the target."""
        if not self.isVisible():
            return
        now = monotonic()
        point = QPoint(self.hotspot)
        if name == "scroll" and len(args) == 2:
            dx, dy = args
            if dy:
                self.pulses.append(Pulse(point, now, scroll_angle=0 if dy > 0 else 180))
            if dx:
                self.pulses.append(Pulse(point, now, scroll_angle=90 if dx > 0 else -90))
        elif len(args) == 1 and args[0] in ("left", "right", "middle"):
            button = args[0]
            if name == "mouse_down":
                self.held.add(button)
                self.pulses.append(Pulse(point, now, button, 0.22, inward=True))
            elif name == "mouse_up":
                self.held.discard(button)
                self.pulses.append(Pulse(point, now, button, 0.36))
            elif name in ("click", "double_click"):
                self.pulses.append(Pulse(point, now, button))
                if name == "double_click":
                    self.pulses.append(Pulse(point, now + 0.12, button))
        if self.pulses:
            del self.pulses[:-MAX_PULSES]
            if self.timer.interval() != 16:
                self.timer.setInterval(16)
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.opacity = self.target_opacity()
        self.last_tick = monotonic()
        self.timer.start(16)

    def hide(self):
        # A shared task overlay also receives transient hides from browser
        # and background-window actions. The guard owns the actual lifetime.
        if not self.pinned:
            super().hide()

    def hideEvent(self, event):
        self.timer.stop()
        self.pulses.clear()
        self.held.clear()
        super().hideEvent(event)

    def target_opacity(self):
        delta = QCursor.pos() - self.hotspot
        return opacity_for_distance(hypot(delta.x(), delta.y()))

    def tick(self):
        now = monotonic()
        target = self.target_opacity()
        value = fade_opacity(self.opacity, target, now - self.last_tick)
        self.last_tick = now
        if self.pulses:
            remaining = [pulse for pulse in self.pulses if now < pulse.start + pulse.duration]
            if len(remaining) != len(self.pulses):
                self.pulses = remaining
                self._place()
            self.update()
        if self.opacity != value:
            self.opacity = value
            self.update()
        # Keep sensing proximity without repainting at rest.
        interval = 60 if value == target and not self.pulses else 16
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            painter.translate(self.hotspot - self.pos())
            if self.pulses or self.held:
                painter.save()
                painter.translate(-self.hotspot)
                now = monotonic()
                for pulse in self.pulses:
                    pulse.paint(painter, now)
                painter.restore()
                for button in self.held:
                    ring(painter, button, 9, 0.85)
            painter.setOpacity(self.opacity)
            painter.drawImage(-HOTSPOT, _sprite(self.devicePixelRatioF()))
