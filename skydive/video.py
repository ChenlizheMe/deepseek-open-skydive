"""Select complementary frames from a local clip or a live JPEG burst."""

from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path
from threading import Event

import cv2
import numpy as np

# Only tiny signatures survive the first pass. Decode selected full frames on demand.
MAX_PROBES = 1800
THUMBNAIL = (320, 192)
GRID = (40, 24)


@dataclass(frozen=True, slots=True)
class Sample:
    time: float
    jpeg: bytes


@dataclass(slots=True)
class Clip:
    reader: cv2.VideoCapture
    fps: float
    first: int
    stop: int
    cancel: Event | None = None

    def frames(self, indices=None):
        """Read increasing source frame indices, seeking across long gaps only."""
        if indices is None:
            indices = range(self.first, self.stop)
        cursor = int(self.reader.get(cv2.CAP_PROP_POS_FRAMES))
        for index in indices:
            if self.cancel and self.cancel.is_set():
                raise InterruptedError("视频处理已取消")
            if index < cursor or index - cursor > 48:
                if not self.reader.set(cv2.CAP_PROP_POS_FRAMES, index):
                    raise ValueError("视频无法定位到指定帧")
                cursor = index
            while cursor < index:
                if not self.reader.grab():
                    return
                cursor += 1
            success, frame = self.reader.read()
            if not success:
                return
            cursor += 1
            yield index, frame


@contextmanager
def open_clip(path, start=0, end=None, *, cancel=None):
    """Times are seconds on the original timeline. The end boundary is exclusive."""
    if (
        not isfinite(start)
        or start < 0
        or (end is not None and (not isfinite(end) or end <= start))
    ):
        raise ValueError("请指定有效的视频起止时间")
    source = Path(path)
    if not source.is_file():
        raise ValueError("找不到本地视频文件")
    reader = cv2.VideoCapture(str(source))
    try:
        fps = reader.get(cv2.CAP_PROP_FPS)
        count = reader.get(cv2.CAP_PROP_FRAME_COUNT)
        if (
            not reader.isOpened()
            or not isfinite(fps)
            or not isfinite(count)
            or fps <= 0
            or count < 1
        ):
            raise ValueError("无法读取视频或帧率")
        # Some WebM demuxers report the stream time base (e.g. 30,000) as FPS.
        # Check frame timestamps before converting a time range to frame indices.
        if fps > 500:
            stamps = []
            while len(stamps) < 31 and reader.grab():
                stamps.append(reader.get(cv2.CAP_PROP_POS_MSEC))
            if len(stamps) > 1 and stamps[-1] > stamps[0]:
                measured = (len(stamps) - 1) * 1000 / (stamps[-1] - stamps[0])
                if measured < fps / 2:
                    count = round(count * measured / fps)
                    fps = measured
            reader.set(cv2.CAP_PROP_POS_FRAMES, 0)
        first = ceil(start * fps - 1e-7)
        stop = int(count) if end is None else min(int(count), ceil(end * fps - 1e-7))
        if first >= stop:
            raise ValueError("选取的时间段超出视频范围")
        yield Clip(reader, fps, first, stop, cancel)
    finally:
        reader.release()


@dataclass(slots=True)
class _View:
    bgr: np.ndarray
    edges: np.ndarray
    histogram: np.ndarray
    signature: np.ndarray
    focus: float


def _grid(image):
    return cv2.resize(image, GRID, interpolation=cv2.INTER_AREA)


def _view(frame):
    small = cv2.resize(frame, THUMBNAIL, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    # Magnitudes retain text structure even on a stationary slide or terminal.
    dx = cv2.convertScaleAbs(cv2.Sobel(gray, cv2.CV_16S, 1, 0))
    dy = cv2.convertScaleAbs(cv2.Sobel(gray, cv2.CV_16S, 0, 1))
    edges = cv2.addWeighted(dx, 0.5, dy, 0.5, 0)
    detail = cv2.convertScaleAbs(cv2.Laplacian(gray, cv2.CV_16S))
    focus = min(1.0, cv2.mean(detail)[0] / (3 + cv2.mean(edges)[0]) * 2)
    histogram = cv2.calcHist([small], [0, 1, 2], None, [6, 6, 6], [0, 256] * 3)
    histogram /= gray.size
    signature = np.concatenate((_grid(small).ravel(), _grid(edges).ravel()))
    return _View(small, edges, histogram, signature, focus)


def _change(previous, current):
    """Measure local bursts separately so a tiny object can outweigh a camera pan."""
    if previous is None:
        return 0.0, 0.0, False
    color = _grid(cv2.absdiff(current.bgr, previous.bgr))
    structure = _grid(cv2.absdiff(current.edges, previous.edges))
    added = _grid(cv2.subtract(current.edges, previous.edges))
    local = min(float(color.max()) / 48, 1)
    lines = min(float(structure.max()) / 55, 1)
    mean = float(color.mean())
    magnitude = 0.38 * local + 0.34 * lines + 0.28 * min(mean / 32, 1)
    gain = min(float(added.max()) / 48, 1)
    drift = cv2.compareHist(previous.histogram, current.histogram, cv2.HISTCMP_BHATTACHARYYA)
    cut = mean > 55 or (mean > 15 and drift > 0.42)
    return magnitude, gain, cut


def _pick(frames, budget, *, latest=False):
    signatures, positions, quality, changes, shots = [], [], [], [], []
    previous = None
    shot = 0
    for index, frame in frames:
        current = _view(frame)
        change, gain, cut = _change(previous, current)
        shot += int(cut)
        shots.append(shot)
        signatures.append(current.signature)
        positions.append(index)
        quality.append(0.33 * current.focus + 0.18 * gain + 0.15 * cut)
        changes.append(change)
        previous = current
    if not signatures:
        return []

    # A brief event has changes on both sides. Favor the novel frame itself,
    # with a separate reward for clean, stable detail after a transition.
    incoming = np.asarray(changes)
    outgoing = np.append(incoming[1:], 0)
    score = np.asarray(quality) + 0.40 * incoming + 0.32 * np.minimum(incoming, outgoing)
    stable = 1 - outgoing
    score += 0.10 * stable
    times = np.asarray(positions)
    scenes = np.asarray(shots)
    descriptors = np.asarray(signatures, dtype=np.int16)
    time_scale = max(1, (times[-1] - times[0]) / max(1, budget))
    distance = np.full(len(times), max(1.0, budget**0.5))
    novelty = np.ones(len(times))
    unseen = np.ones(len(times), dtype=bool)
    eligible = unseen.copy()
    selected = []
    while len(selected) < budget and eligible.any():
        utility = score + 0.56 * np.sqrt(distance) + 0.42 * novelty + 0.36 * unseen
        if latest and not selected:
            choice = len(times) - 1
        else:
            choice = int(np.argmax(np.where(eligible, utility, -1)))
        selected.append(positions[choice])
        if len(selected) == budget:
            break
        # Compare only against the new winner. This avoids an all-pairs distance matrix.
        delta = np.abs(descriptors - descriptors[choice])
        mean = delta.mean(axis=1)
        peak = delta.max(axis=1)
        eligible &= (mean > 2.2) | (peak > 13)
        visual = 0.56 * np.minimum(mean / 30, 1) + 0.44 * np.minimum(peak / 60, 1)
        novelty = np.minimum(novelty, visual)
        distance = np.minimum(distance, np.abs(times - times[choice]) / time_scale)
        unseen &= scenes != scenes[choice]
    return sorted(selected)


def select_batch(images, budget):
    """Return original JPEG bytes in order, always retaining the latest live view."""
    if budget < 1:
        return ()
    burst = tuple(images)
    if len(burst) <= 1 or budget == 1:
        return burst[-1:]

    def decoded():
        for index, image in enumerate(burst):
            if image:
                frame = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
                if frame is not None:
                    yield index, frame

    chosen = _pick(decoded(), budget, latest=True)
    if not chosen:
        # Alternate capture backends may provide opaque, non-JPEG payloads.
        return tuple(dict.fromkeys(burst))[-budget:]
    return tuple(burst[index] for index in chosen)


def select_frames(path, budget=8, start=0, end=None, *, cancel=None):
    """Return up to budget distinct JPEGs with absolute source timestamps."""
    if budget < 1:
        return []
    with open_clip(path, start, end, cancel=cancel) as clip:
        count = clip.stop - clip.first
        probes = np.linspace(clip.first, clip.stop - 1, min(MAX_PROBES, count), dtype=int)
        selected = _pick(clip.frames(probes.tolist()), budget)
        result = []
        for index, frame in clip.frames(selected):
            height, width = frame.shape[:2]
            scale = min(1.0, 1440 / max(width, height))
            if scale < 1:
                frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            success, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
            if not success:
                raise ValueError("视频帧编码失败")
            result.append(Sample(index / clip.fps, encoded.tobytes()))
    if not result:
        raise ValueError("所选区间没有可读的视频帧")
    return result
