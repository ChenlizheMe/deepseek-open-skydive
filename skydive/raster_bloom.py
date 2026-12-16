"""CPU bloom for the island's emissive layer when OpenGL is unavailable."""

from functools import lru_cache
from math import ceil

from PySide6.QtGui import QImage


def _smoothstep(low, high, values):
    t = ((values - low) / (high - low)).clip(0, 1)
    return t * t * (3 - 2 * t)


@lru_cache(maxsize=3)
def _kernel(radius):
    """Distribute each bilinear shader tap between its two adjacent texels."""
    import numpy as np

    weights = np.zeros(ceil(3.230769 * radius) + 1, dtype=np.float32)
    weights[0] = 0.227027
    for offset, weight in ((1.384615, 0.316216), (3.230769, 0.070270)):
        position = offset * radius
        index = int(position)
        fraction = position - index
        weights[index] += weight * (1 - fraction)
        weights[index + 1] += weight * fraction
    return np.concatenate((weights[:0:-1], weights))


@lru_cache(maxsize=4)
def _fade(width, height):
    import numpy as np

    def edge(size):
        centers = np.arange(size, dtype=np.float32) + 0.5
        return _smoothstep(1, 13, np.minimum(centers, centers[::-1]))

    return np.minimum(edge(height)[:, None], edge(width))


def halo(emission: QImage, energy: float) -> QImage:
    """Return only premultiplied light spill. Paint the original emission over it."""
    if emission.isNull():
        return QImage()

    import cv2
    import numpy as np

    width, height = emission.width(), emission.height()
    source = emission.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    pixels = np.ndarray(
        (height, width, 4), np.uint8, source.constBits(), strides=(source.bytesPerLine(), 4, 1)
    )
    half = cv2.resize(pixels, (max(1, width // 2), max(1, height // 2)))
    rgb = half[:, :, :3].astype(np.float32) / 255
    peak = np.max(rgb, axis=2, keepdims=True)
    tint = rgb / np.maximum(peak, 0.001)
    radiance = 4 * peak * _smoothstep(0.04, 0.32, peak)
    light = np.concatenate((tint * tint * radiance, radiance), axis=2)

    def blur(image, radius):
        kernel = _kernel(radius)
        return cv2.sepFilter2D(image, -1, kernel, kernel, borderType=cv2.BORDER_REPLICATE)

    near = blur(light, 1.0)
    far = blur(blur(near, 2.0), 3.65)
    combined = cv2.addWeighted(near, 0.48, far, 0.62, 0)
    red, green, blue, peak = cv2.split(cv2.resize(combined, (width, height)))
    power = 0.38 + 0.78 * energy
    alpha = 0.90 * (1 - np.exp(-peak * power)) * _fade(width, height)
    scale = 1 / np.maximum(peak, 0.0001)
    tight = cv2.resize(near[:, :, 3], (width, height))
    shoulder = _smoothstep(0.32, 1.88, tight * power)

    def glow(channel):
        tint = np.minimum(1, channel * scale)
        color = np.sqrt(tint + (1.0 - tint) * shoulder)
        return cv2.convertScaleAbs(color * alpha, alpha=255)

    result = QImage(width, height, QImage.Format.Format_RGBA8888_Premultiplied)
    output = np.ndarray((height, width, 4), np.uint8, result.bits())
    channels = glow(red), glow(green), glow(blue), cv2.convertScaleAbs(alpha, alpha=255)
    cv2.merge(channels, dst=output)
    result.setDevicePixelRatio(emission.devicePixelRatio())
    return result.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
