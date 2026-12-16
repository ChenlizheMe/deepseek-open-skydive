"""Keep brief, disappearing visual states separately from ordinary motion."""

from copy import copy
from dataclasses import dataclass
from math import isfinite, sqrt
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

MAX_BYTES = 6 * 1024 * 1024
MAX_EVENTS = 4
MAX_ONSETS = 5
ROI = tuple[int, int, int, int]


def _thumbnail(jpeg):
    import cv2
    import numpy as np

    decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
    if decoded is None:
        return None
    return cv2.resize(decoded, (128, 72), interpolation=cv2.INTER_AREA)


def _same(left, right):
    import cv2

    # A small popup may barely affect the mean. Compare its peak as well.
    delta = cv2.absdiff(left, right)
    return delta.max() < 18 and delta.mean() < 2.2


def _difference(left, right):
    import cv2

    b, g, r = cv2.split(cv2.absdiff(left, right))
    return cv2.max(cv2.max(b, g), r)


def _inside(mask, roi):
    if roi is None:
        return False
    x1, y1, x2, y2 = roi
    if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
        return False
    h, w = mask.shape
    area = mask[y1 * h // 1000 : (y2 * h + 999) // 1000, x1 * w // 1000 : (x2 * w + 999) // 1000]
    return area.sum() >= max(1, min(0.25 * mask.sum(), 0.12 * area.size))


@dataclass(frozen=True, slots=True)
class _Frame:
    image: bytes
    time: float
    view: "np.ndarray"


@dataclass(frozen=True, slots=True)
class _Onset:
    time: float
    before: "np.ndarray"
    after: "np.ndarray"
    mask: "np.ndarray"
    count: int
    action: bool
    local: bool


@dataclass(frozen=True, slots=True)
class _Event:
    frame: _Frame
    priority: int
    action: bool


class EventBuffer:
    """One sequential stream. Timestamps are seconds on the caller's clock."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.timestamps: tuple[float, ...] = ()
        self._baseline = None
        self._previous = None
        self._onsets = ()
        self._events = ()
        self._noise = None
        self._activity = 0.0
        self._action_time = -float("inf")

    def push(
        self, jpeg: bytes, timestamp: float, *, action: bool = False, roi: ROI | None = None
    ) -> bool:
        """Report meaningful visual changes. A hint can prioritize, never create, an event."""
        if not jpeg or len(jpeg) > MAX_BYTES or not isfinite(timestamp):
            return False
        if self._previous and timestamp < self._previous.time:
            return False
        if self._previous and jpeg == self._previous.image:
            view = self._previous.view
        else:
            view = _thumbnail(jpeg)
        if view is None:
            return False
        return self._push(_Frame(jpeg, timestamp, view), action, roi)

    def _push(self, frame, action=False, roi=None):
        import cv2

        if action:
            self._action_time = frame.time
        previous, self._previous = self._previous, frame
        if previous is None:
            self._baseline = frame.view
            return True
        if frame.view is previous.view or _same(previous.view, frame.view):
            self._activity *= 0.7
            if self._noise is not None:
                self._noise = cv2.convertScaleAbs(self._noise, alpha=0.8)
            return False

        # Downweight frequently moving parts of the screen without masking a new popup.
        delta = _difference(previous.view, frame.view)
        mask = delta > 17
        if self._noise is not None:
            mask &= delta > cv2.convertScaleAbs(self._noise, alpha=2.2, beta=6)
            self._noise = cv2.addWeighted(self._noise, 0.8, delta, 0.2, 0)
        else:
            self._noise = cv2.convertScaleAbs(delta, alpha=0.2)
        count = int(mask.sum())
        energy = float(delta[mask].sum()) / 255
        typical = self._activity
        self._activity = 0.7 * typical + 0.3 * energy
        if not count:
            return True
        local = _inside(mask, roi)
        acted = frame.time - self._action_time <= 0.35
        if energy < max(0.5, 1.4 * typical) and not (local or acted):
            return True

        onset = _Onset(frame.time, previous.view, frame.view, mask, count, acted, local)
        for earlier in reversed(self._onsets):
            event = self._departing(earlier, onset, previous)
            if event:
                self._remember(event)
                break
        # Only thumbnails of recent onsets are needed. The last visible frame before
        # disappearance supplies the full-resolution JPEG if an event is confirmed.
        self._onsets = (*self._onsets, onset)[-MAX_ONSETS:]
        return True

    @staticmethod
    def _departing(start, end, previous):
        common = start.mask & end.mask
        size = sqrt(start.count * end.count)
        if common.sum() < 0.5 * size:
            return None
        # At least half the same region must have held the new appearance.
        common &= _difference(start.after, end.before) < 18
        overlap = common.sum() / size
        if overlap < 0.5:
            return None
        restored = (common & (_difference(start.before, end.after) < 24)).sum() / size
        pulse = restored >= 0.6
        # A -> B -> C also matters when B settled briefly between two distinct edits.
        settled = previous.time > start.time and end.time - start.time >= 0.15
        if not pulse and (not settled or size < 8):
            return None
        broad_motion = size > common.size * 0.4 and not (start.action or start.local)
        if broad_motion and (not settled or not _same(start.after, end.before)):
            return None
        acted = start.action or end.action
        local = start.local or end.local
        # Prefer the most recent event within each evidence tier. Tiny differences
        # in the overlap of two consecutive edits rarely imply higher importance.
        priority = 4 * int(pulse) + 2 * int(local) + int(acted)
        return _Event(previous, priority, acted)

    def _remember(self, event):
        if _same(event.frame.view, self._baseline):
            return
        candidates = [event, *self._events]
        candidates.sort(key=lambda e: (e.priority, e.frame.time), reverse=True)
        kept = []
        size = 0
        for candidate in candidates:
            frame = candidate.frame
            if size + len(frame.image) > MAX_BYTES:
                continue
            if any(_same(frame.view, other.frame.view) for other in kept):
                continue
            kept.append(candidate)
            size += len(frame.image)
            if len(kept) == MAX_EVENTS:
                break
        self._events = tuple(kept)

    def select(self, latest: bytes, timestamp: float, budget: int) -> list[bytes]:
        """Always finish with the exact latest bytes. Most streams need only this view."""
        self.timestamps = ()
        if budget <= 0:
            return []
        self.timestamps = (timestamp,)
        if budget == 1 or self._previous is None or not latest or len(latest) > MAX_BYTES:
            return [latest]
        if timestamp < self._previous.time or not isfinite(timestamp):
            return [latest]
        view = self._previous.view if self._previous.image == latest else _thumbnail(latest)
        if view is None:
            return [latest]
        selected = self._selected(_Frame(latest, timestamp, view), budget)
        self.timestamps = tuple(frame.time for frame in selected)
        return [frame.image for frame in selected]

    def _selected(self, current, budget):
        # The fresh observation can itself close the last event. Keep select repeatable.
        snapshot = copy(self)
        snapshot._push(current)
        extra = []
        for event in snapshot._events:
            if len(extra) >= min(2, budget - 1):
                break
            if extra and not (event.action and extra[0].action):
                continue
            if event.frame.time < current.time and not _same(event.frame.view, current.view):
                extra.append(event)
        selected = sorted((item.frame for item in extra), key=lambda frame: frame.time)
        return [*selected, current]
