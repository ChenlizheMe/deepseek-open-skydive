"""Small, reusable optical sprites around the glass. No per-frame textures."""

from functools import lru_cache
from math import cos, sin, tau

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter

from . import bloom, theme


@lru_cache(maxsize=16)
def _spark(accent: str, streak: bool):
    """Filter the light source once at 2x. The sharp reflection goes on last."""
    image = theme.blank(84 if streak else 24, 24, 2)
    half = image.width() / 4
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(half, 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(accent))
        if streak:
            p.drawEllipse(QPointF(), 5.4, 1.55)
            light = QLinearGradient(-32, 0, 32, 0)
            light.setColorAt(0, theme.tint(accent, 0))
            light.setColorAt(0.5, QColor(accent))
            light.setColorAt(1, theme.tint(accent, 0))
            p.fillRect(QRectF(-32, -0.75, 64, 1.5), light)
        else:
            p.drawRect(QRectF(-1.5, -1.5, 3, 3))
    sprite = bloom.postprocess(image, 1.0, halo_only=True)
    if sprite is None:
        sprite = theme.bloom(image, radii=(0.85, 2.6), weights=(1.2, 0.6))
    with QPainter(sprite) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(half, 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.mix(accent, "#FFFFFF", 0.78))
        if streak:
            p.drawEllipse(QPointF(), 22, 0.42)
            p.setBrush(Qt.GlobalColor.white)
            p.drawEllipse(QPointF(), 2.6, 0.94)
    return sprite


def warm_up(accent):
    for color in (accent, theme.secondary(accent)):
        _spark(color, True)
        _spark(color, False)
    _spark(theme.HOT, True)


def reflections(p, rect, accent, age, energy, *, crown=False):
    """Two highlights travel over opposite lips of the glass."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    opacity = p.opacity()
    cx = rect.center().x()
    for side, color in ((-1, accent), (1, theme.secondary(accent))):
        wave = sin(age * 1.7 + side)
        offset = rect.width() * (0.26 + 0.1 * wave)
        y = rect.bottom() - 0.65 if side < 0 else rect.top() + 0.65
        p.setOpacity(opacity * (0.38 + 0.24 * energy + 0.18 * wave))
        p.drawImage(QPointF(cx + side * offset - 42, y - 12), _spark(color, True))
    if crown:
        p.setOpacity(opacity * (0.52 + 0.37 * energy))
        p.drawImage(QPointF(cx - 42, rect.top() - 11.5), _spark(theme.HOT, True))
    p.restore()


def dust(p, rect, accent, age, energy, *, crown=False):
    """Rotate crisp quads in logical pixels over a shared bloom texture."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    opacity = p.opacity()
    for side, color in ((-1, accent), (1, theme.secondary(accent))):
        sprite = _spark(color, False)
        core = theme.mix(color, "#FFFFFF", 0.44)
        for i in range(11 if crown else 4):
            seed = i * 0.618034 + side * 0.173
            t = (age / (1.8 + 0.28 * (i % 6)) + seed) % 1.0
            fade = sin(t * tau * 0.5)
            if fade < 0.09:
                continue
            drift = sin(t * 4.2 + seed * tau)
            if i < 4:
                x = rect.center().x() + side * (rect.width() / 2 + 3 + 8 * t + 2 * drift)
                y = rect.bottom() - (rect.height() + 6) * t
            else:
                spread = 0.55 + 0.45 * cos(i * 3.9)
                x = rect.center().x() + side * (24 + spread * 61 + 12 * t + 7 * drift)
                y = rect.top() - 2 - t * (46 + 38 * (1 - spread))
            size = (1.6 + 0.58 * (i % 4)) * (0.92 + 0.15 * energy)
            intensity = opacity * fade * (0.6 + 0.31 * energy)
            p.setOpacity(intensity * 0.62)
            p.drawImage(QPointF(x - 12, y - 12), sprite)
            p.save()
            p.translate(x, y)
            p.rotate(side * (seed * 90 + t * 74))
            p.setOpacity(intensity)
            p.fillRect(QRectF(-size / 2, -size / 2, size, size), core)
            p.restore()
    p.restore()
