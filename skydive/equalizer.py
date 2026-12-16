"""Small, beat-responsive banks of segmented lights for the two islands."""

from functools import lru_cache
from math import cos, sin, tau

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QPainter

from . import bloom, theme

_HALF = 21
_PROFILE = (0.22, 0.58, 0.90, 0.54, 1.0, 0.64, 0.26)


@lru_cache(maxsize=32)
def _spill(accent, height):
    """Reuse one optical response per column height. No shader calls in the meter loop."""
    source = theme.blank(_HALF * 2, _HALF * 2, 2)
    with QPainter(source) as p:
        p.fillRect(QRectF(_HALF - 1.6, _HALF - height / 2, 3.2, height), QColor(accent))
    glow = bloom.postprocess(source, 0.95, halo_only=True)
    if glow is None:
        glow = theme.bloom(source, radii=(1.25, 3.0, 5.2), weights=(0.95, 0.7, 0.54))
    return glow


def warm_up(accent):
    for n in range(1, 9):
        _spill(accent, n * 3 - 1)
        _spill(theme.secondary(accent), n * 3 - 1)


def signal(p, center, skin, phase, energy, samples=None):
    """Typing drives a travelling wave. Voice levels drive columns with staggered peaks."""
    heights = []
    for i, weight in enumerate(_PROFILE):
        step = tau * (phase * 2 - i / 7)
        if samples is None:
            level = (0.48 + 0.42 * energy) * weight * (0.76 + 0.24 * sin(step))
        else:
            sample = sum(samples[i + j] for j in range(4)) * 0.25
            level = weight * min(1.0, 0.14 + sample * (1.2 + 0.23 * sin(step)))
        heights.append(1 + round(7 * level))

    p.save()
    dpr = p.device().devicePixelRatioF()
    p.translate(round(center.x() * dpr) / dpr, round(center.y() * dpr) / dpr)
    opacity = p.opacity()
    if skin.shadow:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setOpacity(opacity * (0.38 + 0.25 * energy))
        for i, count in enumerate(heights):
            accent = skin.accent if i < 3 else theme.secondary(skin.accent)
            p.drawImage(QPointF(4 * (i - 3) - _HALF, -_HALF), _spill(accent, count * 3 - 1))
        p.setOpacity(opacity)
    colors = skin.signals
    hot = theme.mix(skin.accent, "#FFFFFF", 0.82)
    for i, count in enumerate(heights):
        x = (i - 3) * 4 - 1
        y = round((1 - count * 3) / 2)
        power = 0.5 + 0.5 * cos(tau * (phase - i / 7))
        color = theme.mix(colors[round(i / 2)], hot, 0.16 + power * 0.36)
        for j in range(count):
            ink = hot if j == 0 and count > 3 else color
            p.fillRect(QRectF(x, y + 3 * j, 2.5, 2), ink)
    p.restore()
