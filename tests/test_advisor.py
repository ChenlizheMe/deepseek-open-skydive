"""A stale or unavailable strategy must be as cheap to ignore as a missing one."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from skydive import advisor


class AdvisorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hints = advisor.Advisor()
        self.addAsyncCleanup(self.hints.close)
        self.agent = AsyncMock()
        self.agent.advise.return_value = "观察边缘"
        self.clock = self.enterContext(patch("skydive.advisor.monotonic", return_value=0))

    def ask(self, turn):
        self.hints.ask(self.agent, "继续", "下一步？", b"frame", turn, "original")
        return self.hints.job

    def progress(self, turn, scope="original"):
        progress = {}
        self.hints.update(progress, turn, scope)
        return progress

    async def test_one_in_flight_no_backlog_and_at_least_three_turns_between_requests(self):
        release = asyncio.Event()

        async def delayed(*args):
            await release.wait()
            return "结果"

        self.agent.advise.side_effect = delayed
        first = self.ask(0)
        self.assertIs(self.ask(1), first)
        self.assertEqual(self.progress(1), {"策略分析中": True})
        release.set()
        await first
        self.assertEqual(self.progress(2), {"策略建议": "结果"})
        self.assertIsNone(self.ask(2))
        self.agent.advise.assert_awaited_once()
        await self.ask(3)
        self.assertEqual(self.agent.advise.await_count, 2)
        self.assertEqual(self.progress(4), {"策略建议": "结果"})
        self.assertFalse(self.progress(5))

    async def test_discard_after_focus_change_excessive_turns_or_age(self):
        await self.ask(0)
        self.assertFalse(self.progress(1, scope="other"))
        await self.ask(3)
        self.assertFalse(self.progress(3 + advisor.MAX_TURNS + 1))
        await self.ask(10)
        self.clock.return_value = advisor.MAX_AGE + 0.01
        self.assertFalse(self.progress(11))

    async def test_timeout_or_failure_does_not_supply_a_hint(self):
        async def stalled(*args):
            await asyncio.Event().wait()

        self.agent.advise.side_effect = stalled
        with patch.object(advisor, "TIMEOUT", 0.01):
            await asyncio.wait_for(self.ask(0), 1)
        self.assertFalse(self.progress(1))
        self.agent.advise.side_effect = RuntimeError("provider unavailable")
        await self.ask(3)
        self.assertFalse(self.progress(4))
