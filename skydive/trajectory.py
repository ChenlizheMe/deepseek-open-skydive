"""Color and motion tracking for a yellow or green ball. No inferred positions are exported."""

import csv
import json
from collections import deque
from dataclasses import asdict, dataclass, field
from itertools import groupby
from math import hypot, log, pi
from pathlib import Path

import cv2
import numpy as np

from .video import open_clip


@dataclass(frozen=True, slots=True)
class BallPoint:
    frame: int
    time: float
    x: float
    y: float
    radius: float
    confidence: float
    segment: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class _Blob:
    frame: int
    x: float
    y: float
    radius: float
    quality: float
    motion: float
    hue: int

    def distance(self, other):
        return hypot(self.x - other.x, self.y - other.y)


def _candidates(frame, previous, index, scale):
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (18, 46, 146), (78, 255, 255))
    if cv2.countNonZero(mask) > mask.size * 0.07:
        # On grass or a green court isolate small peaks in color or brightness.
        background = cv2.blur(frame, (31, 31))
        residual = cv2.subtract(frame, background)
        contrast = cv2.cvtColor(residual, cv2.COLOR_BGR2GRAY)
        mask = cv2.bitwise_and(mask, cv2.compare(contrast, 18, cv2.CMP_GT))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) > 1200:
        # Do not spend unbounded Python time on individual pixels in noisy footage.
        cleaned = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(cleaned, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if len(contours) > 1200:
            return []
    max_diameter = min(frame.shape[:2]) * 0.14
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if min(w, h) < 2 or max(w, h) > max_diameter:
            continue
        aspect = min(w, h) / max(w, h)
        area = cv2.contourArea(contour)
        if aspect < 0.35 or area < 1.5 or area < 0.28 * w * h:
            continue
        if min(w, h) >= 6 and area > 0.95 * (w - 1) * (h - 1):
            continue  # Rectangular score graphics.
        perimeter = cv2.arcLength(contour, True)
        roundness = 4 * pi * area / max(1, perimeter**2)
        if roundness < 0.38:
            continue
        # A line crossing a ball can give its mask a thin spur. A centroid
        # and area-equivalent radius are less sensitive to that single edge.
        moments = cv2.moments(contour)
        cx = moments["m10"] / moments["m00"]
        cy = moments["m01"] / moments["m00"]
        radius = (area / pi) ** 0.5 + 0.5
        hue, saturation, value = map(int, hsv[round(cy), round(cx)])
        if not 21 <= hue <= 75 or saturation < 35 or (value < 195 and saturation < 120):
            continue
        if hue > 60 and saturation < 130:
            continue
        if radius < 2.2 and hue < 26 and saturation < 95:
            continue  # Weak color fringing along white court lines.
        movement = 0.0
        if previous is not None:
            region = np.s_[y : y + h, x : x + w]
            delta = cv2.absdiff(frame[region], previous[region])
            movement = min(1, max(cv2.mean(delta)[:3]) / 65)
        color = min(1, value / 220) * min(1, saturation / 160)
        merit = 0.32 * roundness + 0.2 * aspect + 0.32 * color + 0.16 * movement
        candidates.append(
            _Blob(index, cx / scale, cy / scale, radius / scale, min(1, merit), movement, hue)
        )
    candidates.sort(key=lambda item: item.quality, reverse=True)
    return candidates[:24]


@dataclass(eq=False)
class _Track:
    history: deque = field(default_factory=lambda: deque(maxlen=5))

    @property
    def last(self):
        return self.history[-1]

    def cost(self, ball, diagonal):
        """Use velocity to bridge short occlusions. Allow a sudden bounce or return."""
        last = self.last
        gap = ball.frame - last.frame
        size_error = abs(log(ball.radius / last.radius))
        if (
            abs(ball.hue - last.hue) > 23
            or size_error > 0.76
            or last.distance(ball) > diagonal * 0.14 * gap
        ):
            return float("inf")
        uncertainty = max(last.radius * 2.4, 0.009 * diagonal)
        error = last.distance(ball)
        if len(self.history) > 1:
            prior = self.history[-2]
            elapsed = last.frame - prior.frame
            vx = (last.x - prior.x) / elapsed
            vy = (last.y - prior.y) / elapsed
            predicted = hypot(last.x + vx * gap - ball.x, last.y + vy * gap - ball.y)
            speed = hypot(vx, vy)
            gate = uncertainty * gap**0.5 + 0.5 * speed * gap
            if predicted > gate and error > max(uncertainty, speed * 1.7):
                return float("inf")
            error = min(predicted, error + 0.55 * speed)
        return error / (uncertainty * gap) + size_error + 0.7 * (1 - ball.quality)

    def confirmed(self):
        if len(self.history) < 3:
            return False
        a, b, c = list(self.history)[-3:]
        if c.frame - a.frame > 4 or b.motion + c.motion < 0.12:
            return False
        if min(b.distance(a), c.distance(b)) < 0.45:
            return False
        if c.distance(a) < 0.42 * (c.distance(b) + b.distance(a)):
            return False
        initial = a.distance(b) / (b.frame - a.frame)
        final = b.distance(c) / (c.frame - b.frame)
        if max(initial, final) > max(3 * min(initial, final), 2.5 * c.radius):
            return False
        # Ignore compression jitter and repeated bright logos.
        if max(c.distance(a), c.distance(b)) < max(1.8, 0.48 * c.radius):
            return False
        return min(a.quality, b.quality, c.quality) > 0.48


class BallTracker:
    """Incremental tracker. A confirmed track includes its first three observations."""

    def __init__(self, fps):
        self.fps = fps
        self.max_gap = max(3, min(16, round(fps * 0.4)))
        self.tracks = []
        self.active = None
        self.previous = None
        self.thumbnail = None
        self.segment = -1
        self.emitted = -1

    def _associate(self, index, candidates, diagonal):
        self.tracks = [t for t in self.tracks if index - t.last.frame <= self.max_gap + 1]
        if self.active not in self.tracks:
            self.active = None
        self.tracks.sort(key=lambda t: (t is self.active, len(t.history)), reverse=True)
        for track in self.tracks:
            if not candidates:
                break
            cost, slot = min((track.cost(ball, diagonal), i) for i, ball in enumerate(candidates))
            if cost < float("inf"):
                track.history.append(candidates.pop(slot))
        for ball in candidates[: max(0, 32 - len(self.tracks))]:
            track = _Track()
            track.history.append(ball)
            self.tracks.append(track)

        if self.active is not None and index - self.active.last.frame <= 3:
            return [self.active.last] if self.active.last.frame == index else []
        reliable = [t for t in self.tracks if t.last.frame == index and t.confirmed()]
        if not reliable:
            return []
        self.active = max(
            reliable, key=lambda t: sum(b.quality for b in t.history) / len(t.history)
        )
        self.segment += 1
        return list(self.active.history)[-3:]

    def push(self, frame, index):
        """Accept sequential BGR images. Coordinates remain in source pixels."""
        height, width = frame.shape[:2]
        scale = min(1.0, 1280 / max(width, height))
        if scale < 1:
            frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        thumbnail = cv2.resize(frame, (48, 28), interpolation=cv2.INTER_AREA)
        if self.thumbnail is not None:
            delta = cv2.absdiff(thumbnail, self.thumbnail)
            if self.previous.shape != frame.shape or float(delta.mean()) > 40:
                self.tracks.clear()
                self.active = self.previous = None
        balls = _candidates(frame, self.previous, index, scale)
        self.previous = frame
        self.thumbnail = thumbnail
        found = self._associate(index, balls, hypot(width, height))
        result = []
        for ball in found:
            if ball.frame <= self.emitted:
                continue
            self.emitted = ball.frame
            result.append(
                BallPoint(
                    frame=ball.frame,
                    time=ball.frame / self.fps,
                    x=ball.x,
                    y=ball.y,
                    radius=ball.radius,
                    confidence=ball.quality,
                    segment=self.segment,
                    width=width,
                    height=height,
                )
            )
        return result


def track_ball(path, start=0, end=None, *, cancel=None):
    with open_clip(path, start, end, cancel=cancel) as clip:
        tracker = BallTracker(clip.fps)
        points = []
        for index, frame in clip.frames():
            points.extend(tracker.push(frame, index))
        return points


def export_points(points, output):
    """Write absolute source times, pixel coordinates and shot identifiers."""
    output = Path(output)
    extension = output.suffix.lower()
    if extension not in (".json", ".csv"):
        raise ValueError("轨迹数据请使用 .csv 或 .json")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="") as stream:
        if extension == ".json":
            json.dump([asdict(point) for point in points], stream, ensure_ascii=False)
        else:
            writer = csv.DictWriter(stream, fieldnames=BallPoint.__dataclass_fields__)
            writer.writeheader()
            writer.writerows(asdict(point) for point in points)
    return output


def _longest(points):
    runs = (list(group) for _, group in groupby(points, key=lambda p: p.segment))
    return max(runs, key=len, default=[])


def trajectory_drawing(points):
    """Use one shot and at most 80 vertices for the application's drawing grammar."""
    segment = _longest(points)
    if not segment:
        return ""
    vertices = []
    for i in np.linspace(0, len(segment) - 1, min(80, len(segment)), dtype=int):
        point = segment[i]
        x = round(1000 * point.x / max(1, point.width - 1))
        y = round(1000 * point.y / max(1, point.height - 1))
        vertices.append((min(1000, max(0, x)), min(1000, max(0, y))))
    x, y = vertices[-1]
    lines = [f"path({vertices},'#45E59A')"] if len(vertices) > 1 else []
    lines.append(f"ring({x},{y},18,'#AEFFDA')")
    return "\n".join(lines)


def _paint(frame, points, current):
    if not points:
        return frame
    if len(points) > 320:
        points = [points[i] for i in np.linspace(0, len(points) - 1, 320, dtype=int)]
    vertices = np.array([(round(p.x), round(p.y)) for p in points], np.int32)
    stroke = max(2, round(min(frame.shape[:2]) / 350))
    if len(vertices) >= 2:
        cv2.polylines(frame, [vertices], False, (18, 34, 22), stroke + 2, cv2.LINE_AA)
        cv2.polylines(frame, [vertices], False, (154, 229, 69), stroke, cv2.LINE_AA)
    if points[-1].frame == current:
        radius = max(6, round(points[-1].radius + 2 * stroke))
        cv2.circle(frame, tuple(vertices[-1]), radius, (218, 255, 174), stroke, cv2.LINE_AA)
    return frame


def save_still(frame, segment, output):
    output = Path(output)
    ok, data = cv2.imencode(output.suffix.lower(), _paint(frame, segment, segment[-1].frame))
    if not ok:
        raise ValueError("轨迹图编码失败")
    with output.open("xb") as stream:
        stream.write(data.tobytes())


def render_trajectory(path, points, output, start=0, end=None, *, cancel=None):
    """Render a still from the longest shot, or a silent video with a rolling trail."""
    output = Path(output)
    extension = output.suffix.lower()
    if extension not in (".mp4", ".avi", ".png", ".jpg", ".jpeg"):
        raise ValueError("请选择 PNG、JPEG、MP4 或 AVI 格式")
    if output.exists():
        raise FileExistsError(output)
    with open_clip(path, start, end, cancel=cancel) as clip:
        selected = [p for p in points if clip.first <= p.frame < clip.stop]
        if not selected:
            raise ValueError("没有检测到可靠的网球轨迹")
        output.parent.mkdir(parents=True, exist_ok=True)
        if extension in (".png", ".jpg", ".jpeg"):
            segment = _longest(selected)
            index = segment[-1].frame
            item = next(clip.frames([index]), None)
            if item is None:
                raise ValueError("无法读取轨迹所在帧")
            save_still(item[1], segment, output)
        else:
            _write_movie(clip, selected, output, extension)
    return output


def _write_movie(clip, selected, output, extension):
    codec = "mp4v" if extension == ".mp4" else "MJPG"
    writer = None
    pending = iter(selected)
    point = next(pending)
    trail = deque()
    previous = None
    complete = False
    try:
        for index, frame in clip.frames():
            if writer is None:
                size = frame.shape[1], frame.shape[0]
                writer = cv2.VideoWriter(
                    str(output), cv2.VideoWriter_fourcc(*codec), clip.fps, size
                )
                if not writer.isOpened():
                    raise ValueError("当前环境没有可用的视频编码器")
            stamp = cv2.resize(frame, (48, 28), interpolation=cv2.INTER_AREA)
            if previous is not None and cv2.absdiff(stamp, previous).mean() > 40:
                trail.clear()
            previous = stamp
            if point and point.frame == index:
                if trail and point.segment != trail[-1].segment:
                    trail.clear()
                trail.append(point)
                point = next(pending, None)
            while trail and index - trail[0].frame > clip.fps * 1.6:
                trail.popleft()
            writer.write(_paint(frame, trail, index))
            complete = index == clip.stop - 1
        if not complete:
            raise ValueError("原视频提前结束")
    finally:
        if writer is not None:
            writer.release()
            if not complete:
                output.unlink(missing_ok=True)
