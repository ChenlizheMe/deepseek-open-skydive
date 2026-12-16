"""Black-Ice ("墨冰") visual language shared by every surface.

Deep glacial obsidian-slate carries the structure. One luminous arctic ice-cyan
(Blue > Green >> Red) is reserved for light: rims, the 3D crystal cube, cursor
halo and live indicators. Everything that glows is rendered once into cached
premultiplied images at the device pixel ratio of the surface that draws it, so
nothing is resampled at paint time.
"""

import os
import sys
from functools import lru_cache
from math import cos, exp, sin, sqrt

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QRadialGradient,
)

# Ink glass with independent mint and sky sources. Peak emission rolls into white.
VOID = "#030909"
INK = "#041215"
DEEP = "#07181B"
PANEL = "#0A1C20"
FIELD = "#0D2429"
RAISED = "#132E34"
LINE = "#1A3C42"
EDGE = "#26585E"
TEXT = "#EBFAFA"
SOFT = "#BDDDE0"
MUTED = "#86ACB3"
SIGNAL = "#32F6B1"
SKY = "#3BB4FF"
HOT = "#F4FFFC"
MOSS = "#0D967D"
FOREST = "#074C45"
GLACIER = MOSS
ABYSS = FOREST
AMBER = "#FFCB7D"

UI_FAMILIES = (
    "MiSans",
    "HarmonyOS Sans SC",
    "Noto Sans SC",
    "PingFang SC",
    "Microsoft YaHei UI",
    "Segoe UI Variable Text",
    "Noto Sans",
)
FORMAT = QImage.Format.Format_ARGB32_Premultiplied


def secondary(accent: str) -> str:
    """The stock glass pairs two lights. Custom accents stay monochromatic."""
    return SKY if accent.upper() == SIGNAL else accent


def tint(color, alpha):
    result = QColor(color)
    result.setAlpha(max(0, min(255, round(alpha))))
    return result


def mix(a, b, t):
    a, b = QColor(a), QColor(b)
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * t,
        a.greenF() + (b.greenF() - a.greenF()) * t,
        a.blueF() + (b.blueF() - a.blueF()) * t,
        a.alphaF() + (b.alphaF() - a.alphaF()) * t,
    )


@lru_cache(maxsize=1)
def _ensure_offscreen_fonts():
    """Load system CJK & monospace faces once when running under Qt's offscreen plugin."""
    if sys.platform != "win32" or QGuiApplication.instance() is None:
        return
    if QGuiApplication.platformName() != "offscreen":
        return
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for filename in ("msyh.ttc", "msyhbd.ttc", "CascadiaMono.ttf", "consola.ttf"):
        candidate = os.path.join(fonts_dir, filename)
        if os.path.isfile(candidate):
            QFontDatabase.addApplicationFont(candidate)


@lru_cache(maxsize=64)
def _font_template(pixel_size: int, mono: bool, family: str, weight_val: int) -> QFont:
    _ensure_offscreen_fonts()
    result = QFont()
    result.setFamilies(
        ["Cascadia Mono", "JetBrains Mono", "SF Mono", "Consolas", "Menlo", "DejaVu Sans Mono"]
        if mono
        else list(UI_FAMILIES)
    )
    if family and not mono:
        result.setFamilies([family, *result.families()])
    result.setPixelSize(pixel_size)
    result.setWeight(QFont.Weight(weight_val))
    result.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias
        | QFont.StyleStrategy.PreferOutline
        | QFont.StyleStrategy.NoSubpixelAntialias
    )
    result.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return result


def font(size, *, mono=False, family="", weight=QFont.Weight.Normal):
    """Use scalable outlines even when a font ships small embedded bitmaps."""
    w_val = int(weight.value if hasattr(weight, "value") else weight)
    return QFont(_font_template(max(1, round(size)), bool(mono), str(family or ""), w_val))


def ease_out(t):
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def ease_in_out(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def spring(t, *, damping=0.78, frequency=2.6):
    """Unit step response of a slightly underdamped spring, exact at t = 0 and 1."""
    from math import cos, exp, pi, sin, sqrt

    t = max(0.0, min(1.0, t))
    if t >= 1:
        return 1.0
    omega = 2 * pi * frequency
    decay = damping * omega
    damped = omega * sqrt(1 - damping * damping)
    value = 1 - exp(-decay * t) * (cos(damped * t) + decay / damped * sin(damped * t))
    # Remove the residual so the curve lands exactly on 1.
    end = 1 - exp(-decay) * (cos(damped) + decay / damped * sin(damped))
    return value / end


def spring_step(
    pos: float,
    vel: float,
    target: float,
    dt: float,
    *,
    omega: float = 28.0,
    zeta: float = 0.86,
) -> tuple[float, float]:
    """Exact closed-form dt step of a 2nd-order damped spring, preserving velocity."""
    if dt <= 0.0:
        return pos, vel
    x0 = pos - target
    if abs(x0) < 1e-6 and abs(vel) < 1e-5:
        return target, 0.0
    if zeta < 1.0 - 1e-4:
        wd = omega * sqrt(1.0 - zeta * zeta)
        decay = exp(-zeta * omega * dt)
        c, s = cos(wd * dt), sin(wd * dt)
        b = (vel + zeta * omega * x0) / wd
        x = decay * (x0 * c + b * s)
        v = decay * ((b * wd - x0 * zeta * omega) * c - (x0 * wd + b * zeta * omega) * s)
        return target + x, v
    decay = exp(-omega * dt)
    b = vel + omega * x0
    x = (x0 + b * dt) * decay
    v = (b - omega * (x0 + b * dt)) * decay
    return target + x, v


def blank(width, height, scale):
    image = QImage(max(1, round(width * scale)), max(1, round(height * scale)), FORMAT)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    return image


def bloom(emission: QImage, *, radii=(1.6, 4.5, 11.0), weights=(0.9, 0.7, 0.55), gain=1.0):
    """Multi-scale float bloom with soft-knee tone mapping and dithered output.

    The input is a premultiplied emissive layer. The result contains only the
    light spill and is meant to be drawn underneath a sharp copy of the source.
    Radii are logical pixels, so the look is identical at every pixel ratio.
    """
    if emission.isNull():
        return QImage()
    import cv2
    import numpy as np

    scale = emission.devicePixelRatio()
    source = emission.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    h, w = source.height(), source.width()
    pixels = np.ndarray(
        (h, w, 4), np.uint8, source.constBits(), strides=(source.bytesPerLine(), 4, 1)
    )
    light = pixels.astype(np.float32) / 255.0
    total = np.zeros_like(light)
    reduced = None
    for radius, weight in zip(radii, weights, strict=True):
        sigma = max(0.5, radius * scale)
        if sigma >= 5 and min(h, w) >= 24:
            if reduced is None:
                reduced = cv2.resize(light, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
            lobe = cv2.GaussianBlur(reduced, (0, 0), sigma / 2, borderType=cv2.BORDER_CONSTANT)
            lobe = cv2.resize(lobe, (w, h))
        else:
            lobe = cv2.GaussianBlur(light, (0, 0), sigma, borderType=cv2.BORDER_CONSTANT)
        total += lobe * weight
    total *= gain
    alpha = 1.0 - np.exp(-total[:, :, 3] * 1.6)
    color = total[:, :, :3] / np.maximum(total[:, :, 3:4], 1e-4)
    peak = np.max(total[:, :, :3], axis=2, keepdims=True)
    shoulder = np.clip((peak - 0.26) / 0.9, 0.0, 1.0)
    color += (1.0 - color) * shoulder**2 * (3.0 - 2.0 * shoulder)
    color = np.minimum(color, 1.0) * alpha[:, :, None]
    out = np.dstack((color, alpha[:, :, None]))
    # Triangular dither removes banding in the long, faint tails.
    rng = np.random.default_rng(7)
    noise = (rng.random(out.shape, np.float32) - rng.random(out.shape, np.float32)) / 255.0
    out = np.clip(out * 255.0 + noise * 255.0 * 0.5 + 0.5, 0, 255).astype(np.uint8)
    out[:, :, :3] = np.minimum(out[:, :, :3], out[:, :, 3:4])
    result = QImage(w, h, QImage.Format.Format_RGBA8888_Premultiplied)
    target = np.ndarray((h, w, 4), np.uint8, result.bits(), strides=(result.bytesPerLine(), 4, 1))
    target[:] = out
    result.setDevicePixelRatio(scale)
    return result.convertToFormat(FORMAT)


@lru_cache(maxsize=48)
def _glow_dot(color_hex: str, radius_q: float, scale_q: float):
    size = radius_q * 2
    image = blank(size, size, scale_q)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QRadialGradient(QPointF(radius_q, radius_q), radius_q)
        for stop, alpha in ((0, 255), (0.18, 170), (0.42, 70), (0.7, 18), (1, 0)):
            gradient.setColorAt(stop, tint(color_hex, alpha))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(QRectF(0, 0, size, size))
    return image


def glow_dot(color, radius, scale):
    """A soft radial light, cheap to draw many times per frame."""
    return _glow_dot(
        QColor(color).name(),
        round(float(radius) * 4) / 4,
        round(float(scale) * 100) / 100,
    )


def rounded(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path
