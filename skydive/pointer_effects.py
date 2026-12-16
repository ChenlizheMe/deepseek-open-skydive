"""The assistant cursor and its input feedback, rendered as light.

A macOS-style arrow, slightly larger than the system one, with a solid white
outline and a cached signal-green bloom. Clicks, presses and scrolls are short
emissive events: an expanding ring with a hot flash, lock-on brackets for the
right button and a streak of light for the wheel. Nothing has a dark outline.
"""

import sys
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen

from . import theme

SIZE = QSize(120, 120)
HOTSPOT = QPoint(60, 60)
OUTLINE = 1.7
SYSTEM_SCALE = 1.2
_RADIUS = 26
_FORMAT = QImage.Format.Format_ARGB32_Premultiplied
_BUTTON_ANGLES = {"left": 180, "right": 0, "middle": 90}
# A macOS-style arrow in a 12 x 19 unit box, tip at the origin.
_SHAPE = (
    (0.0, 0.0),
    (0.0, 16.6),
    (3.9, 12.9),
    (6.55, 18.9),
    (9.15, 17.75),
    (6.55, 11.85),
    (11.9, 11.85),
)


def _pen(color, width):
    pen = QPen(QColor(color), width)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


def _blank(scale):
    image = QImage(SIZE * scale, _FORMAT)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    return image


@lru_cache(maxsize=1)
def system_arrow_height():
    """Logical height of the visible arrow, excluding transparent padding."""
    fallback = 19.0
    if sys.platform != "win32":
        return fallback
    try:
        import ctypes

        import win32gui

        cursor = win32gui.LoadCursor(0, 32512)  # IDC_ARROW, shared by the OS
        _, _, _, mask, color = win32gui.GetIconInfo(cursor)
        try:
            image = QImage.fromHBITMAP(int(mask))
            # For monochrome pointers the lower half is a second, XOR mask.
            rows = image.height() if color else image.height() // 2
            ink = [
                y
                for y in range(rows)
                if any(image.pixelColor(x, y).lightness() < 128 for x in range(image.width()))
            ]
            dpi = ctypes.windll.user32.GetDpiForSystem() or 96
            if ink:
                return (ink[-1] - ink[0] + 1) * 96 / dpi
        finally:
            for bitmap in (mask, color):
                if bitmap:
                    win32gui.DeleteObject(bitmap)
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        pass
    return fallback


def _arrow():
    """The black body. Its white outline sits entirely outside it."""
    height = min(40, max(16, system_arrow_height() * SYSTEM_SCALE))
    k = (height - 2 * OUTLINE) / 18.9
    inset = OUTLINE * 0.55
    path = QPainterPath(QPointF(inset, inset))
    for x, y in _SHAPE[1:]:
        path.lineTo(inset + x * k, inset + y * k)
    path.closeSubpath()
    return path


@lru_cache(maxsize=1)
def _silhouette():
    stroker = QPainterPathStroker()
    stroker.setWidth(OUTLINE * 2)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return (stroker.createStroke(_arrow()) + _arrow()).simplified()


@lru_cache(maxsize=16)
def _light(shape, scale=2.0):
    """Blur once per shape and pixel ratio. Effects scale and fade the result."""
    emission = _blank(scale)
    with QPainter(emission) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(HOTSPOT)
        if shape == "arrow":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.SIGNAL))
            p.drawPath(_silhouette())
            radii, weights, gain = (1.4, 3.8, 8.5), (0.75, 0.55, 0.45), 1.0
        elif shape == "ring":
            p.setPen(_pen(theme.SIGNAL, 2.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(), _RADIUS, _RADIUS)
            radii, weights, gain = (1.6, 4.5), (0.8, 0.6), 1.0
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.SIGNAL))
            p.drawEllipse(QPointF(), 3.2, 3.2)
            radii, weights, gain = (2.0, 5.0), (0.8, 0.6), 1.2
    glow = theme.bloom(emission, radii=radii, weights=weights, gain=gain)
    if glow.isNull():
        from .raster_bloom import halo

        glow = halo(emission, 1.0)
    return glow


def draw_light(painter):
    painter.drawImage(-HOTSPOT, _light("arrow"))


@lru_cache(maxsize=16)
def sprite(scale, *, lit=True):
    """The arrow at one device pixel ratio, optionally over its green halo."""
    image = _blank(scale)
    with QPainter(image) as p:
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        p.translate(HOTSPOT)
        if lit:
            p.drawImage(-HOTSPOT, _light("arrow", float(scale)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(_silhouette())
        p.setBrush(QColor("#000000"))
        p.drawPath(_arrow())
    return image


def ring(p, button, radius, strength=1.0):
    """A held or travelling ring of light. Brighter on the side of the button."""
    p.save()
    p.setOpacity(p.opacity() * strength)
    k = radius / _RADIUS
    p.save()
    p.scale(k, k)
    p.drawImage(-HOTSPOT, _light("ring"))
    p.restore()
    circle = QRectF(-radius, -radius, 2 * radius, 2 * radius)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(theme.tint(theme.SIGNAL, 210), 1.3))
    p.drawEllipse(circle)
    angle = _BUTTON_ANGLES.get(button, 180)
    p.setPen(_pen(theme.HOT, 2.0))
    p.drawArc(circle, (angle - 28) * 16, 56 * 16)
    p.restore()


def _flash(p, strength, size):
    p.save()
    p.setOpacity(p.opacity() * strength)
    p.scale(size, size)
    p.drawImage(-HOTSPOT, _light("dot"))
    p.restore()


def _brackets(p, radius, strength):
    """Four lock-on corners, the right-button signature."""
    p.save()
    p.setOpacity(p.opacity() * strength)
    p.setPen(_pen(theme.HOT, 1.6))
    arm = 5.5
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        corner = QPointF(sx * radius * 0.72, sy * radius * 0.72)
        p.drawLine(corner, corner - QPointF(sx * arm, 0))
        p.drawLine(corner, corner - QPointF(0, sy * arm))
    p.restore()


def _streak(p, angle, t):
    """Smooth bloom droplets gliding in the scroll direction beside the arrow."""
    p.save()
    if angle in (0, 180):
        p.translate(-12, 8)
    else:
        p.translate(8, -12)
    p.rotate(angle)
    travel = 25 * theme.ease_out(t)
    p.setPen(_pen(theme.tint(theme.SIGNAL, 195 * max(0.0, 1 - t)), 1.55))
    p.drawLine(QPointF(0, 8), QPointF(0, 8 - travel))
    p.setPen(Qt.PenStyle.NoPen)
    for index in range(3):
        lag = index * 7.2
        offset = max(0.0, travel - lag)
        alpha = max(0.0, 1 - t) * (1 - index * 0.25)
        if offset <= 0 or alpha <= 0:
            continue
        y = 8 - offset
        p.save()
        p.translate(0, y)
        _flash(p, alpha, 0.9)
        p.setBrush(theme.tint(theme.HOT, 255 * alpha))
        r = 2.2 - index * 0.35
        p.drawEllipse(QPointF(), r, r)
        p.restore()
    p.restore()


@dataclass(frozen=True)
class Pulse:
    """One short-lived response anchored in global logical desktop coordinates."""

    point: QPoint
    start: float
    button: str = "left"
    duration: float = 0.46
    inward: bool = False
    scroll_angle: float | None = None

    def paint(self, p, now):
        t = (now - self.start) / self.duration
        if not 0 <= t < 1:
            return
        p.save()
        p.translate(self.point)
        if self.scroll_angle is not None:
            _streak(p, self.scroll_angle, t)
        elif self.inward:
            radius = 20 - 11 * theme.ease_out(t)
            ring(p, self.button, radius, 0.35 + 0.65 * t)
        else:
            grow = theme.ease_out(t)
            fade = (1 - t) ** 1.6
            _flash(p, fade * (0.92 if t < 0.5 else 0.62), 0.92 + 0.82 * grow)
            ring(p, self.button, 6 + (_RADIUS - 6) * grow, fade)
            if self.button == "right":
                _brackets(p, 25 - 9 * grow, fade)
            elif self.button == "middle":
                ring(p, self.button, 4 + 12 * grow, fade * 0.72)
        p.restore()


__all__ = ["HOTSPOT", "SIZE", "Pulse", "draw_light", "ring", "sprite"]
