"""Timed, cancellable pointer interpolation shared by all input backends."""

import asyncio
from collections.abc import AsyncIterator
from math import hypot
from time import monotonic

from .control import Pace

# Leave several visible steps even at the highest speed. Do not replay stale
# samples in a burst if dispatch or the event loop misses a deadline.
FRAME = 0.010
MIN_DURATION = 0.055


def motion_duration(distance: float, *, fast: bool = False) -> float:
    if distance <= 0:
        return 0
    if fast:
        return min(0.090, 0.055 + distance * 0.00004)
    return min(0.170, 0.063 + distance * 0.000105)


def ease_motion(t: float) -> float:
    """Quintic smoothstep with zero speed and acceleration at either endpoint."""
    t = max(0.0, min(1.0, t))
    return t * t * t * (10 + t * (6 * t - 15))


async def motion_steps(
    pace: Pace, duration: float, *, minimum: float = MIN_DURATION
) -> AsyncIterator[float]:
    """Emit eased progress, including the exact destination, on the input task."""
    await pace.checkpoint()
    if duration <= 0:
        yield 1.0
        return

    progress = 0.0
    started = monotonic()
    while progress < 1:
        speed = pace.speed
        wall_time = max(minimum, duration / speed)
        remaining = (1 - progress) * wall_time
        interval = min(FRAME, remaining)
        # Include the cost of the previous native event in the frame budget.
        wait = interval - (monotonic() - started)
        if wait > 0:
            await pace.delay(wait * speed)
        else:
            await asyncio.sleep(0)
        elapsed = monotonic() - started
        await pace.checkpoint()
        # A suspended task must resume along the path, never jump to a click.
        step = max(interval, min(1.5 * FRAME, elapsed))
        # Avoid a duplicate last frame from accumulated floating-point error.
        progress = 1.0 if remaining - step < 1e-9 else progress + step / wall_time
        started = monotonic()
        yield ease_motion(progress)


async def surface_path(
    origin: tuple[int, int],
    target: tuple[int, int],
    size: tuple[int, int],
    pace: Pace,
    duration: float | None = None,
) -> AsyncIterator[tuple[int, int]]:
    """Move in 0..1000 surface coordinates, timing by actual pixel distance."""
    dx, dy = target[0] - origin[0], target[1] - origin[1]
    if duration is None:
        distance = hypot(dx * (size[0] - 1), dy * (size[1] - 1)) / 1000
        duration = motion_duration(distance)
    previous = origin
    async for fraction in motion_steps(pace, duration):
        point = round(origin[0] + dx * fraction), round(origin[1] + dy * fraction)
        if point != previous or (origin == target and fraction == 1):
            previous = point
            yield point
