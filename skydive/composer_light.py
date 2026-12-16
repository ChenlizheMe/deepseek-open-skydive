"""Light sources for the input island. Static emission is filtered once per accent."""

from functools import lru_cache
from math import sin, tau

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsEffect

from . import bloom, equalizer, theme

# Use a fixed, supersampled grid for the blur. The shader measures its kernel
# in device pixels, whereas the sharp glyphs are drawn at the display's DPR.
LIGHT_RADIUS = 24


def _arrow(p, color, width):
    path = QPainterPath(QPointF(0, 7))
    path.lineTo(0, -7)
    path.moveTo(-6.5, -0.5)
    path.lineTo(0, -7)
    path.lineTo(6.5, -0.5)
    p.strokePath(
        path,
        QPen(
            color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        ),
    )


@lru_cache(maxsize=16)
def _halo(accent):
    emission = theme.blank(2 * LIGHT_RADIUS, 2 * LIGHT_RADIUS, 2)
    with QPainter(emission) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(LIGHT_RADIUS, LIGHT_RADIUS)
        _arrow(p, QColor(accent), 3.6)
    glow = bloom.postprocess(emission, 0.95, halo_only=True)
    if glow is None:
        glow = theme.bloom(emission, radii=(1.6, 4.5, 8.0), weights=(0.84, 0.68, 0.48))
    return glow


def warm_up(accent):
    """Initialise the shader and cache the two sources before the first Alt+W."""
    equalizer.warm_up(accent)
    _halo(theme.secondary(accent))


def _light(p, accent, opacity):
    p.save()
    p.setOpacity(p.opacity() * opacity)
    p.drawImage(QPointF(-LIGHT_RADIUS, -LIGHT_RADIUS), _halo(accent))
    p.restore()


def draw_send(p, center, accent, phase, *, ready, hover, pressed):
    """The arrow itself emits light, including in the empty editor."""
    p.save()
    lift = 0 if pressed else 0.75 * sin(tau * phase)
    p.translate(center - QPointF(0, lift))
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if pressed:
        p.scale(0.93, 0.93)
    elif hover:
        p.scale(1.08, 1.08)
    _light(p, accent, 1.0 if hover or ready else 0.42)
    white = QColor("#FFFFFF") if ready else theme.mix(accent, "#FFFFFF", 0.65)
    _arrow(p, white, 2.3 if ready else 1.9)
    p.restore()


class TextBloom(QGraphicsEffect):
    """Use Qt's actual editor pixels, including the placeholder, IME and scrolling."""

    def draw(self, painter):
        offset = QPoint()
        source = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, offset)
        if source.isNull():
            return
        emission = source.toImage()
        with QPainter(emission) as tint:
            tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            tint.fillRect(emission.rect(), QColor(theme.SIGNAL))
        halo = bloom.postprocess(emission, 0.58, halo_only=True)
        if halo is None:
            halo = theme.bloom(emission, radii=(1.25, 3.0), weights=(0.75, 0.5), gain=0.62)
        painter.save()
        # The GL kernel is measured in physical pixels. Dense glyphs at higher
        # display scales concentrate more energy immediately beside their stems.
        density = min(1.6, max(1.0, source.devicePixelRatioF()))
        painter.setOpacity(painter.opacity() * 0.38 / density)
        painter.drawImage(offset, halo)
        painter.restore()
        painter.drawPixmap(offset, source)
