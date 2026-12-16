"""Keep only the freshest visual samples. Never build a backlog of API requests."""

import asyncio
from collections import deque
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True)
class Observation:
    """A terminal result. Paint it only after all input has stopped."""

    message: str
    drawing: str = ""
    finished: bool = True


def _select(batch, budget):
    if not batch[-1].startswith(b"\xff\xd8"):
        return batch[-budget:]
    from .video import select_batch

    return select_batch(batch, budget)


async def observe(agent, goal, capture, present, seconds, pace):
    prefs = agent.preferences
    period = prefs.interval_ms / 1000
    active_period = min(period, 0.8)
    frames = deque(maxlen=prefs.frames * 4)
    ready = asyncio.Event()
    state = ""
    message = "未收到分析结果"

    async def sample():
        while True:
            await pace.checkpoint()
            start = monotonic()
            image = await capture()
            if not frames or image != frames[-1]:
                frames.append(image)
            ready.set()
            cadence = active_period / max(1, prefs.frames * 3)
            await asyncio.sleep(max(0.02, cadence - (monotonic() - start)))

    async def interpret():
        nonlocal state, message
        while True:
            await ready.wait()
            await pace.checkpoint()
            ready.clear()
            batch = tuple(frames)
            frames.clear()
            start = monotonic()
            if len(batch) > 1:
                batch = await asyncio.to_thread(_select, batch, prefs.frames)
            message, state, code, finished = await agent.observe(goal, batch, state)
            changed = len(batch) > 1 or bool(frames)
            del batch
            if finished:
                return Observation(message, code, finished=True)
            await pace.checkpoint()
            await present(message, code)
            target_wait = active_period if changed else min(period, 1.0)
            await asyncio.sleep(max(0, target_wait - (monotonic() - start)))

    jobs = [asyncio.create_task(sample()), asyncio.create_task(interpret())]
    try:
        done, _ = await asyncio.wait(jobs, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
        if jobs[1] in done:
            return jobs[1].result()
        return Observation(f"观察时间到 · {message}", finished=False)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        frames.clear()


async def supervise(operation, monitor):
    """Stop keyboard/mouse output as soon as the observer finishes or fails."""
    jobs = [asyncio.create_task(operation), asyncio.create_task(monitor)]
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
        if jobs[1] in done:
            return jobs[1].result()
        return jobs[0].result()
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
