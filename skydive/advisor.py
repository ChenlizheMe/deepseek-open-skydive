"""One optional strategy request per running visual workflow."""

import asyncio
from time import monotonic

TIMEOUT = 4.0
MAX_AGE = 5.0
MAX_TURNS = 4
MIN_INTERVAL = 3


def can_consult(proposal):
    """A strategy is only useful for actions with a subsequent visual decision."""
    if not proposal.think or proposal.steering_complete or proposal.monitor:
        return False
    if proposal.program:
        return proposal.observe
    return proposal.action in ("click", "type", "scroll", "wait")


class Advisor:
    """Poll for a hint at frame boundaries. Never wait for it before an input."""

    def __init__(self):
        self.job = None
        self.scope = None
        self.started = 0.0
        self.turn = -MIN_INTERVAL

    def ask(self, agent, goal, question, jpeg, turn, scope):
        if not question or self.job is not None or turn - self.turn < MIN_INTERVAL:
            return
        self.scope = scope
        self.turn = turn
        self.started = monotonic()
        self.job = asyncio.create_task(self._consult(agent, goal, question, jpeg))

    @staticmethod
    async def _consult(agent, goal, question, jpeg):
        try:
            async with asyncio.timeout(TIMEOUT):
                return await agent.advise(goal, question, jpeg)
        except Exception:  # noqa: BLE001 - a failed optional consultation cannot stop input
            return ""

    def update(self, progress, turn, scope):
        job = self.job
        if job is None:
            return
        if (
            scope != self.scope
            or turn - self.turn > MAX_TURNS
            or monotonic() - self.started > MAX_AGE
        ):
            self.discard()
        if not job.done():
            if self.scope is not None:
                progress["策略分析中"] = True
            return
        self.job = None
        if self.scope is not None and not job.cancelled():
            advice = job.result()
            if advice:
                progress["策略建议"] = advice

    def discard(self):
        self.scope = None
        if self.job is not None:
            self.job.cancel()

    async def close(self):
        self.discard()
        if self.job is not None:
            await asyncio.gather(self.job, return_exceptions=True)
            self.job = None
