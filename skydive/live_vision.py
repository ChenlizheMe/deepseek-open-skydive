"""One task-local camera. The model receives evidence only at decision boundaries."""

import asyncio
from collections import deque
from dataclasses import dataclass
from time import monotonic

from .visual_events import EventBuffer

PREVIEW = 640
MAX_HISTORY = 32
MAX_HISTORY_BYTES = 3 * 1024 * 1024
DECISIONS_PER_EXTRA = 3


@dataclass(frozen=True)
class Packet:
    images: list[bytes]
    timing: tuple[int, ...] = ()
    motion: dict | None = None
    target_moved: bool = False

    def annotate(self, progress):
        if len(self.images) > 1:
            progress["各帧相对当前毫秒"] = list(self.timing)
        if self.motion:
            progress["上次关注区"] = self.motion


def _motion(track):
    if not track:
        return None
    if track.lost:
        return {"状态": "已切景" if track.scene_changed else "失去跟踪"}
    if track.confidence < 0.75 or track.stationary:
        return None
    return {"当前位置": track.roi, "速度千分比每秒": tuple(map(round, track.velocity))}


def _preview(frame):
    return frame if isinstance(frame, bytes) else frame.jpeg(PREVIEW)


class _Analysis:
    """Called serially off the GUI thread. History bridges the cost of inferring the ROI."""

    def __init__(self):
        self.events = EventBuffer()
        self.history = deque()
        self.size = 0
        self.anchor = None
        self.tracker = None
        self.track = None
        self.target_moved = False
        self.signature = None
        self.cuts = 0

    def _remember(self, jpeg, timestamp):
        if self.history and self.history[-1][0] == jpeg:
            self.history[-1] = jpeg, timestamp
            return
        self.history.append((jpeg, timestamp))
        self.size += len(jpeg)
        while self.size > MAX_HISTORY_BYTES or len(self.history) > MAX_HISTORY:
            self.size -= len(self.history.popleft()[0])

    def _update(self, jpeg, timestamp):
        self.track = self.tracker.update(jpeg, timestamp)
        if self.track.scene_changed:
            self.tracker = None
        elif not self.track.lost and self.track.confidence >= 0.75:
            dx = self.track.roi[0] - self.origin[0]
            dy = self.track.roi[1] - self.origin[1]
            if max(abs(dx), abs(dy)) >= 8:
                self.target_moved = True

    def select(self, latest, frame, timestamp, budget):
        small = _preview(frame)
        if self.tracker:
            self._update(small, timestamp)
        # Use the same scale and encoder for comparisons, then restore the
        # original decision image for precise localization.
        images = self.events.select(small, timestamp, budget)
        images[-1] = latest
        timing = tuple(round((t - timestamp) * 1000) for t in self.events.timestamps)
        packet = Packet(images, timing, _motion(self.track), self.target_moved)
        self.events.clear()
        self.anchor = small, timestamp
        self.seeded = False
        self.history.clear()
        self.size = 0
        self.tracker = self.track = self.signature = None
        self.target_moved = False
        self.cuts = 0
        return packet

    def watch(self, roi):
        from .tracking import Tracker

        self.tracker = Tracker()
        self.origin = roi
        self.tracker.start(*self.anchor, roi)
        for jpeg, timestamp in self.history:
            self._update(jpeg, timestamp)
            if not self.tracker:
                break
        self.history.clear()
        self.size = 0
        return self.track

    def push(self, frame, timestamp, acted, verifying):
        jpeg = _preview(frame)
        if self.anchor and not self.seeded:
            self.events.push(*self.anchor)
            self.seeded = True
        if self.tracker:
            self._update(jpeg, timestamp)
        elif not self.track:
            self._remember(jpeg, timestamp)
        roi = self.track.roi if self.track and not self.track.lost else None
        changed = self.events.push(jpeg, timestamp, action=acted, roi=roi)
        # A single flash should not cancel a sequence. Check two samples against
        # the *verified* scene. The next decision always gets its own baseline.
        if not isinstance(frame, bytes):
            if verifying:
                self.signature = frame.signature()
                self.cuts = 0
            elif self.signature:
                current = frame.signature()
                different = sum(abs(a - b) > 45 for a, b in zip(current, self.signature))
                self.cuts = self.cuts + 1 if different > len(current) * 0.72 else 0
        return changed, self.track, self.cuts >= 2


class LiveVision:
    """The sampler owns at most one capture/encode in flight. Slow work drops ticks."""

    def __init__(self, capture, *, fast=False):
        self.capture = capture
        self.fast = fast
        self._analysis = _Analysis()
        self._lock = asyncio.Lock()
        self._task = None
        self.active = False
        self._changed = asyncio.Event()
        self._last_change = self._last_action = -float("inf")
        self.track = None
        self.cut = False
        self.samples = self.errors = self.inputs = 0
        # Two event images can arrive together. Refill one slot per three
        # decisions in continuous play, even on a scene with constant flicker.
        self._credit = 2 * DECISIONS_PER_EXTRA

    @property
    def interval(self):
        elapsed = monotonic() - max(self._last_action, self._last_change)
        if elapsed < 0.45 or (self.track and not self.track.lost and not self.track.stationary):
            return 0.04 if self.fast else 0.065
        if elapsed < 1.4:
            return 0.07 if self.fast else 0.115
        return 0.12 if self.fast else 0.24

    async def begin(self, latest, frame, timestamp, budget):
        async with self._lock:
            limit = max(1, min(3, budget))
            if self.fast:
                limit = min(limit, 1 + self._credit // DECISIONS_PER_EXTRA)
            try:
                packet = await asyncio.to_thread(
                    self._analysis.select, latest, frame, timestamp, limit
                )
            except Exception:  # noqa: BLE001 - optional decoder plugins have their own error types
                # A failed optional decoder must not replace a good primary image.
                self.errors += 1
                self._analysis = _Analysis()
                packet = Packet([latest])
            used = len(packet.images) - 1
            self._credit = min(
                2 * DECISIONS_PER_EXTRA,
                self._credit + 1 - used * DECISIONS_PER_EXTRA,
            )
            if self._task is None:
                self._last_change = monotonic()
                self._task = asyncio.create_task(self._run())
            self.active = True
            self.inputs = 0
            self.cut = False
            self.track = None
            self._changed.clear()
            return packet

    async def watch(self, roi):
        async with self._lock:
            if roi and self._analysis.anchor:
                self.track = await asyncio.to_thread(self._analysis.watch, roi)

    def acted(self):
        self.inputs += 1
        self._last_action = monotonic()
        self._changed.clear()

    async def _push(self, frame, verifying=False):
        timestamp = monotonic()
        acted = verifying or timestamp - self._last_action <= 0.12
        changed, self.track, self.cut = await asyncio.to_thread(
            self._analysis.push, frame, timestamp, acted, verifying
        )
        if changed and not verifying:
            self._last_change = timestamp
            if timestamp >= self._last_action:
                self._changed.set()

    async def verify(self, frame):
        async with self._lock:
            await self._push(frame, verifying=True)
            self.active = True

    async def wait_for_change(self, timeout):
        try:
            async with asyncio.timeout(timeout):
                await self._changed.wait()
        except TimeoutError:
            return False
        return True

    async def _run(self):
        delay = self.interval
        while True:
            await asyncio.sleep(delay)
            delay = self.interval
            if not self.active:
                continue
            started = monotonic()
            try:
                async with self._lock:
                    if not self.active:
                        continue
                    async with asyncio.timeout(0.5):
                        frame = await self.capture()
                    if frame is not None and self.active:
                        await self._push(frame)
                        self.samples += 1
                # Leave room for input handling even if a slow grab exceeds the period.
                delay = max(0.012, self.interval - (monotonic() - started))
            except Exception:  # noqa: BLE001 - errors vary between Qt and browser backends
                # A missed sample is harmless. Primary capture/focus checks still
                # report real screen loss or permission errors before any input.
                self.errors += 1
                delay = max(0.1, self.interval)

    async def close(self):
        self.active = False
        task, self._task = self._task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._analysis = _Analysis()
        self.track = None
