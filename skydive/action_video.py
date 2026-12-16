"""Keep a bounded, local visual history while one action sequence runs."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import copy
from time import monotonic

from .visual_events import EventBuffer, _Frame, _same, _thumbnail

FIRST_DELAY = 0.12
MAX_FRAMES = 16
MAX_BYTES = 6 * 1024 * 1024
MAX_SECONDS = 300


def _choose(frames, budget):
    from .video import select_batch

    # Keep both sides of A -> B -> A so the scorer can recognize a short-lived B.
    # An unchanged final screen can have a different resolution from the samples.
    latest, current = frames[-1]
    images = [latest if _same(view, current) else jpeg for jpeg, view in frames]
    selected = select_batch(images, budget) if len(images) > budget else images
    kept = [frames[-1]]
    for jpeg, view in reversed(frames[:-1]):
        if len(kept) == budget:
            break
        if jpeg in selected and not any(_same(view, other) for _, other in kept):
            kept.append((jpeg, view))
    return kept[::-1]


def _retain(frames, jpeg, events, timestamp):
    thumbnail = frames[-1][1] if frames and frames[-1][0] == jpeg else _thumbnail(jpeg)
    if thumbnail is not None:
        events._push(_Frame(jpeg, timestamp, thumbnail))
    if thumbnail is None or (frames and _same(thumbnail, frames[-1][1])):
        return frames
    updated = [*frames, (jpeg, thumbnail)]
    # Events survive independently. Keep a short recent tail for general video
    # selection without repeatedly scoring and decoding an ever-changing history.
    while len(updated) > MAX_FRAMES or sum(len(image) for image, _ in updated) > MAX_BYTES:
        updated.pop(0)
    return updated


def _finish(frames, pending, latest, budget, events, timestamp):
    if pending and pending[0] != latest:
        frames = _retain(frames, pending[0], events, pending[1])
    current = frames[-1][1] if frames and frames[-1][0] == latest else _thumbnail(latest)
    if current is None:
        return [latest]
    selected = _choose([*frames, (latest, current)], budget)
    protected = events._selected(_Frame(latest, timestamp, current), budget)
    if len(protected) > 1:
        return [frame.image for frame in protected]
    return [image for image, _ in selected]


class ActionVideo:
    """Sample asynchronously, then select keyframes once the action has completed."""

    def __init__(self, sample: Callable[[], Awaitable[bytes]]):
        self._sample = sample
        self._frames = []
        self._pending = None
        self._task = None
        self._events = EventBuffer()

    async def __aenter__(self):
        if self._task is not None:
            raise RuntimeError("Sampling is already active")
        self._frames = []
        self._pending = None
        self._events.clear()
        self._task = asyncio.create_task(self._record())
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        task, self._task = self._task, None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if exc_type is not None:
            self._frames = []
            self._pending = None
            self._events.clear()

    async def _capture(self):
        async with asyncio.timeout(1):
            jpeg = await self._sample()
        if not isinstance(jpeg, bytes) or not 0 < len(jpeg) <= MAX_BYTES:
            return False
        # If execution ends during decoding, select() can still use this frame.
        self._pending = jpeg, asyncio.get_running_loop().time()
        events = copy(self._events)
        frames = await asyncio.to_thread(_retain, self._frames, jpeg, events, self._pending[1])
        changed = frames is not self._frames
        self._frames = frames
        self._events = events
        return changed

    async def _record(self):
        start = monotonic()
        delay = FIRST_DELAY
        while True:
            await asyncio.sleep(delay)
            elapsed = monotonic() - start
            if elapsed >= MAX_SECONDS:
                return
            try:
                changed = await self._capture()
            except Exception:  # noqa: BLE001 - optional observation must never abort input
                changed = False
            self._pending = None
            # Slow down on long actions and back off further while the picture is still.
            active = min(0.55, 0.09 + elapsed * 0.004)
            delay = active if changed else min(0.85, max(active, delay * 1.6))

    async def select(self, latest: bytes, budget: int) -> list[bytes]:
        """Return chronological JPEGs, reserving the last slot for the fresh observation."""
        if budget <= 0:
            return []
        if budget == 1 or not latest or not (self._frames or self._pending):
            return [latest]
        try:
            return await asyncio.to_thread(
                _finish,
                self._frames,
                self._pending,
                latest,
                budget,
                copy(self._events),
                asyncio.get_running_loop().time(),
            )
        except Exception:  # noqa: BLE001 - the current observation is sufficient on its own
            return [latest]
