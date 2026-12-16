"""Exercise concurrent strategy advice without a real desktop, model or input."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from skydive import desktop
from skydive.agent import Proposal
from skydive.harness import Task
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.workflow import Workflow

GOAL = "继续玩这个游戏"
QUESTION = "下一步应该优先收集什么？"
ADVICE = "先收集左侧资源，再向右移动。"


class AdvisorWorkflowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = self.app.primaryScreen()
        image = QImage(96, 54, QImage.Format.Format_RGB32)
        image.fill(QColor("#164638"))
        self.frame = desktop.Frame(image.rect(), self.screen, image)
        self.enterContext(patch.object(desktop, "capture", return_value=self.frame))
        self.enterContext(patch.object(desktop, "foreground", return_value=12))
        self.enterContext(patch.object(desktop.QCursor, "pos", return_value=QPoint(10, 20)))
        self.enterContext(patch.object(desktop, "Pointer"))
        self.execute = self.enterContext(patch.object(desktop, "execute", return_value=None))

        self.session = Session(Mock(), None)
        self.session.configure(Preferences(all_access=True, watch=False, motion=False))
        self.agent = Mock()
        self.agent.advise = AsyncMock(side_effect=self.advise)
        self.advising = asyncio.Event()
        self.release_advice = asyncio.Event()
        self.advice_returned = asyncio.Event()
        self.advice_cancelled = asyncio.Event()
        self.second_plan = asyncio.Event()
        self.resume_planner = asyncio.Event()
        self.progress = []
        self.task = None

    async def asyncTearDown(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.session.stop()

    async def advise(self, goal, question, jpeg):
        self.advising.set()
        try:
            await self.release_advice.wait()
        except asyncio.CancelledError:
            self.advice_cancelled.set()
            raise
        self.advice_returned.set()
        return ADVICE

    def start(self, *proposals, single=False):
        moves = iter(proposals)

        async def plan(goal, jpeg, recent):
            self.progress.append(dict(self.agent.progress))
            if len(self.progress) >= 2:
                # Keep the task alive after a redirect as well, so cleanup cannot
                # masquerade as cancellation caused by steering.
                self.second_plan.set()
                await self.resume_planner.wait()
            return next(moves, Proposal("done", "完成"))

        self.session.route = Task("play", continuous=not single, single=single)
        self.agent.plan = AsyncMock(side_effect=plan)
        self.flow = Workflow(self.session, self.screen, 12, GOAL, self.agent)
        self.task = asyncio.create_task(self.flow.run())

    async def test_filtered_frames_leave_visible_status_undisturbed(self):
        self.session.route = Task("play", continuous=True)
        flow = Workflow(self.session, self.screen, 12, GOAL, self.agent)
        flow.island.isVisible.return_value = True
        with patch.object(desktop, "filtered_frame", return_value=self.frame) as filtered:
            self.assertIs(await flow.desktop_frame(), self.frame)
            self.assertIs(await flow.local_frame(), self.frame)
            self.assertEqual(filtered.await_count, 2)
        flow.island.conceal.assert_not_called()
        desktop.capture.assert_not_called()

    async def test_unavailable_filter_uses_ordinary_capture_after_concealing_status(self):
        self.session.route = Task("play", continuous=True)
        flow = Workflow(self.session, self.screen, 12, GOAL, self.agent)
        flow.island.isVisible.return_value = True
        with patch.object(desktop, "filtered_frame", return_value=None):
            self.assertIs(await flow.desktop_frame(), self.frame)
        flow.island.conceal.assert_called_once()
        desktop.capture.assert_called_once_with(self.screen)

    async def test_slow_advice_does_not_block_input_or_next_plan_and_is_used_once(self):
        first = Proposal("click", "选择", (200, 300), think=QUESTION)
        self.start(
            first, Proposal("wait", "观察"), Proposal("scroll", "向下", (400, 500), steps=-1)
        )
        async with asyncio.timeout(3):
            await self.advising.wait()
            await self.second_plan.wait()
            self.execute.assert_awaited_once()
            self.assertEqual(self.execute.await_args.args[0], first)
            self.assertFalse(self.advice_returned.is_set())
            self.agent.advise.assert_awaited_once_with(GOAL, QUESTION, self.frame.jpeg(960))
            self.release_advice.set()
            await self.advice_returned.wait()
            self.resume_planner.set()
            self.assertEqual(await self.task, ("完成", None))
        self.assertEqual(
            [step.get("策略建议") for step in self.progress], [None, None, ADVICE, None]
        )

    async def test_steer_cancels_outdated_advice_before_the_workflow_finishes(self):
        self.start(Proposal("wait", "观察", think=QUESTION))
        async with asyncio.timeout(3):
            await self.advising.wait()
            await self.second_plan.wait()
            self.flow.steer("改走右边")
            await self.advice_cancelled.wait()
            self.assertFalse(self.task.done())
            self.resume_planner.set()
            await self.task
        self.assertEqual(self.progress[-1]["临时要求"], "改走右边")
        self.assertNotIn("策略建议", self.progress[-1])

    async def test_workflow_exit_cancels_pending_advice(self):
        self.start(Proposal("scroll", "向下", (400, 500), steps=-1, think=QUESTION))
        async with asyncio.timeout(3):
            await self.advising.wait()
            await self.second_plan.wait()
            self.resume_planner.set()
            self.assertEqual(await self.task, ("完成", None))
        self.assertTrue(self.advice_cancelled.is_set())
        self.assertFalse(self.advice_returned.is_set())

    async def test_single_move_does_not_start_advice(self):
        self.start(Proposal("click", "选择", (200, 300), think=QUESTION), single=True)
        await asyncio.wait_for(self.task, 3)
        self.execute.assert_awaited_once()
        self.agent.advise.assert_not_called()
        self.agent.plan.assert_awaited_once()

    async def test_key_json_starts_advice_and_later_plan_receives_it_in_memory(self):
        plans = []
        consultations = []

        async def reply(request):
            body = json.loads(request.content)
            parts = body["messages"][-1]["content"]
            payload = json.loads(parts[0]["text"])
            if "策略问题" in payload:
                consultations.append(payload)
                self.advising.set()
                await self.second_plan.wait()
                result = {"advice": ADVICE}
                self.advice_returned.set()
            else:
                plans.append(payload["工作记忆"])
                if len(plans) == 1:
                    result = {"action": "key", "key": "up", "message": "向上", "think": QUESTION}
                elif len(plans) == 2:
                    await self.advising.wait()
                    self.second_plan.set()
                    await self.advice_returned.wait()
                    result = {"action": "wait", "message": "观察"}
                else:
                    result = {"action": "done", "message": "完成"}
            response = {"choices": [{"message": {"content": json.dumps(result)}}]}
            return httpx.Response(200, json=response)

        self.enterContext(patch.object(desktop, "pointed_screen", return_value=self.screen))
        self.session.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(reply))
        )
        self.session.key = "test"
        self.session.submit_text(GOAL)
        self.task = self.session.task
        await asyncio.wait_for(self.task, 3)
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].program.source, "press('up')")
        self.assertEqual(consultations, [{"用户目标": GOAL, "策略问题": QUESTION}])
        self.assertEqual([m.get("策略建议") for m in plans], [None, None, ADVICE])
