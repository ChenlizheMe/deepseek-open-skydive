"""Single-object tracking on small JPEG frames from one sampling thread."""

from dataclasses import dataclass
from math import isfinite

import cv2
import numpy as np

Region = tuple[int, int, int, int]
Vector = tuple[float, float]
ZERO = (0.0, 0.0)


@dataclass(frozen=True, slots=True)
class Track:
    """Coordinates and derivatives are in thousandths of the frame and seconds.

    A lost track carries its last confirmed box for display only. Confidence
    measures visual agreement, not the probability that a click is safe.
    """

    roi: Region
    timestamp: float
    velocity: Vector = ZERO
    acceleration: Vector = ZERO
    confidence: float = 0.0
    lost: bool = False
    stationary: bool = False
    scene_changed: bool = False
    neighborhood_change: float = 0.0


def _decode(jpeg):
    if not jpeg:
        return None
    try:
        return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None


def _pixels(roi, width, height):
    if not isinstance(roi, (tuple, list)) or len(roi) != 4 or any(type(v) is not int for v in roi):
        raise ValueError("跟踪区域需要四个整数坐标")
    left, top, right, bottom = roi
    if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
        raise ValueError("跟踪区域超出画面或为空")
    w = max(1, round(width * (right - left) / 1000))
    h = max(1, round(height * (bottom - top) / 1000))
    x = min(width - w, round(width * left / 1000))
    y = min(height - h, round(height * top / 1000))
    return x, y, w, h


def _crop(image, box, padding):
    """Retain the same margin even when the tracked box touches an edge."""
    x, y, w, h = box
    height, width = image.shape[:2]
    left, top = x - padding, y - padding
    right, bottom = x + w + padding, y + h + padding
    patch = image[max(0, top) : bottom, max(0, left) : right]
    if left >= 0 and top >= 0 and right <= width and bottom <= height:
        return patch
    return cv2.copyMakeBorder(
        patch,
        max(0, -top),
        max(0, bottom - height),
        max(0, -left),
        max(0, right - width),
        cv2.BORDER_REPLICATE,
    )


def _changed(before, after, threshold):
    """Fraction of pixels with a noticeable change in any color channel."""
    delta = cv2.absdiff(before, after)
    stable = cv2.inRange(delta, (0, 0, 0), (threshold,) * 3)
    return 1 - cv2.countNonZero(stable) / stable.size


class Tracker:
    """Local template search with bounded prediction and a fixed identity anchor."""

    def __init__(self):
        self._last = None

    def start(self, jpeg: bytes, timestamp: float, roi: Region) -> None:
        self._last = None
        image = _decode(jpeg)
        if image is None or not isfinite(timestamp):
            raise ValueError("跟踪起始画面或时间无效")
        height, width = image.shape[:2]
        self._origin = self._box = _pixels(roi, width, height)
        self._roi = tuple(roi)
        _, _, w, h = self._box
        self._margin = min(32, max(10, min(w, h) // 2))
        self._nearby = _crop(image, self._box, self._margin).copy()
        # A flat button can be identified by its outline. A truly featureless
        # patch is monitored in place and never promoted to a reliable match.
        self._padding = 0
        template = _crop(image, self._box, 0)
        contrast = cv2.meanStdDev(template)[1]
        if contrast.max() < 10 or min(w, h) < 8:
            self._padding = 5
            template = _crop(image, self._box, self._padding)
            contrast = cv2.meanStdDev(template)[1]
        self._channel = int(contrast.argmax())
        self._fixed = contrast.max() < 7 or (w == width and h == height)
        self._anchor = template.copy()
        self._pattern = cv2.extractChannel(template, self._channel)
        self._shape = image.shape
        self._scene = cv2.resize(image, (48, 27))
        self._last = Track(self._roi, timestamp)
        self._misses = 0
        self._speed_dt = None

    def _match(self, image, dt):
        x, y, w, h = self._box
        if self._fixed:
            patch = _crop(image, self._box, self._padding)
            return self._box, 0.4 if _changed(self._anchor, patch, 18) < 0.05 else 0.0

        # Search near both the previous observation and the short-term prediction.
        # The prediction only bounds search, it is never emitted as an observation.
        height, width = self._shape[:2]
        radius = max(36, min(84, max(width, height) // 8))
        vx, vy = self._last.velocity
        dx = round(max(-radius, min(radius, vx * dt * width / 1000)))
        dy = round(max(-radius, min(radius, vy * dt * height / 1000)))
        left = max(0, x - radius + min(dx, 0))
        top = max(0, y - radius + min(dy, 0))
        right = min(width, x + w + radius + max(dx, 0))
        bottom = min(height, y + h + radius + max(dy, 0))
        search = _crop(image, (left, top, right - left, bottom - top), self._padding)
        channel = cv2.extractChannel(search, self._channel)
        scores = cv2.matchTemplate(channel, self._pattern, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (px, py) = cv2.minMaxLoc(scores)
        # A second plausible instance outside this peak makes identity ambiguous.
        rx, ry = max(2, w // 4), max(2, h // 4)
        scores[max(0, py - ry) : py + ry + 1, max(0, px - rx) : px + rx + 1] = -1
        gap = peak - cv2.minMaxLoc(scores)[1]
        if peak < 0.62 or gap < 0.035:
            return self._box, 0.0
        box = left + px, top + py, w, h
        patch = _crop(image, box, self._padding)
        # Correlation ignores absolute brightness and hue. Verify all channels
        # against the initial appearance before accepting a matching silhouette.
        error = max(cv2.mean(cv2.absdiff(self._anchor, patch)))
        confidence = min(1.0, peak, 1 - error / 100, 0.5 + gap * 3)
        return box, max(0.0, confidence)

    def _region(self, box):
        height, width = self._shape[:2]
        x1, y1, x2, y2 = self._roi
        dx = round((box[0] - self._origin[0]) * 1000 / width)
        dy = round((box[1] - self._origin[1]) * 1000 / height)
        dx = max(-x1, min(1000 - x2, dx))
        dy = max(-y1, min(1000 - y2, dy))
        return x1 + dx, y1 + dy, x2 + dx, y2 + dy

    def _lost(self, timestamp, *, scene=False, change=0.0):
        self._misses += 1
        self._speed_dt = None
        self._last = Track(
            self._last.roi, timestamp, lost=True, scene_changed=scene, neighborhood_change=change
        )
        return self._last

    def update(self, jpeg: bytes, timestamp: float) -> Track:
        previous = self._last
        if previous is None:
            raise RuntimeError("请先指定跟踪区域")
        if not isfinite(timestamp) or timestamp <= previous.timestamp:
            raise ValueError("跟踪时间必须递增")
        if previous.scene_changed or self._misses >= 3:
            return self._lost(timestamp, scene=previous.scene_changed)
        image = _decode(jpeg)
        if image is None:
            return self._lost(timestamp)
        scene = cv2.resize(image, (48, 27))
        if image.shape != self._shape or _changed(self._scene, scene, 40) > 0.72:
            return self._lost(timestamp, scene=True, change=1.0)
        self._scene = scene
        dt = timestamp - previous.timestamp
        box, confidence = self._match(image, dt)
        threshold = 0.8 if previous.lost else 0.6
        if not confidence or (not self._fixed and confidence < threshold):
            nearby = _crop(image, self._box, self._margin)
            return self._lost(timestamp, change=_changed(self._nearby, nearby, 25))

        nearby = _crop(image, box, self._margin)
        change = _changed(self._nearby, nearby, 25)
        self._nearby = nearby.copy()
        height, width = self._shape[:2]
        dx, dy = box[0] - self._box[0], box[1] - self._box[1]
        velocity = ZERO if previous.lost else (dx * 1000 / width / dt, dy * 1000 / height / dt)
        acceleration = ZERO
        if self._speed_dt is not None:
            # Each finite-difference velocity belongs to the midpoint of its
            # sampling interval. Account for jitter in the capture cadence.
            elapsed = (self._speed_dt + dt) / 2
            vx, vy = previous.velocity
            acceleration = (velocity[0] - vx) / elapsed, (velocity[1] - vy) / elapsed
        self._speed_dt = None if previous.lost else dt
        self._misses = 0
        self._box = box
        self._last = Track(
            self._region(box),
            timestamp,
            velocity=velocity,
            acceleration=acceleration,
            confidence=confidence,
            stationary=not previous.lost and dx == dy == 0,
            neighborhood_change=change,
        )
        return self._last
