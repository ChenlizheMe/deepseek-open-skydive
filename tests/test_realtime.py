"""Deterministic voice and observation scenarios. No microphone, input or network."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from skydive import audio, desktop
from skydive.agent import Proposal
from skydive.control import Memory, Pace
from skydive.intent import Decision, classify_result, voice_control
from skydive.observation import Observation, observe
from skydive.preferences import Preferences
from skydive.scripts import Program
from skydive.session import Session
from skydive.workflow import Workflow


class SpeechPolicyTests(unittest.TestCase):
    def test_complete_prefix_and_unfinished_suffix(self):
        words = "打开文档，然后帮我"
        reply = '{"kind":"command","prefix":"打开文档"}'
        self.assertEqual(classify_result(reply, words), Decision("hold", tail=words))
        self.assertEqual(classify_result('{"kind":"command"}', words), Decision("command", words))
        self.assertEqual(classify_result(reply, "不" + words).kind, "hold")
        self.assertEqual(classify_result('{"kind":"ignore"}', "天气好").kind, "ignore")

    def test_standalone_controls(self):
        self.assertEqual(voice_control("慢一点。"), "slower")
        self.assertEqual(voice_control("调到1.5倍速"), 1.5)
        self.assertIsNone(voice_control("在文档里输入慢一点"))

    def test_memory_pruned_by_scope_count_and_time(self):
        prefs = Preferences(memory=1, expiry=1)
        memory = Memory()
        with patch("skydive.control.monotonic", return_value=10):
            memory.add("desktop", prefs, "earlier", "ok")
            memory.add("browser", prefs, "unrelated", "ok")
            memory.add("desktop", prefs, "latest", "ok")
            self.assertEqual(len(memory.turns), 2)
            self.assertEqual(memory.context("desktop", prefs)[0]["口述"], "latest")
        with patch("skydive.control.monotonic", return_value=71):
            self.assertEqual(memory.context("desktop", prefs), [])
            self.assertFalse(memory.turns)


class SpeechFlowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("skydive.window_target.bind", return_value=None))
        self.enterContext(patch.object(desktop, "foreground", return_value=23))
        self.enterContext(
            patch.object(desktop, "pointed_screen", return_value=self.app.primaryScreen())
        )
        self.session = Session(Mock(), None, "test")
        self.agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        self.agent.active_goal = ""
        self.agent.scope = "桌面"
        self.agent.transcribe = AsyncMock(side_effect=bytes.decode)
        self.agent.complete = AsyncMock(side_effect=lambda text: Decision("command", text))
        self.action = self.enterContext(
            patch.object(self.session, "_perform", return_value=("完成", None))
        )

    async def asyncTearDown(self):
        task = self.session.task
        self.session.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def test_premature_recorder_exit_never_sends_partial_take(self):
        with patch.object(audio, "record", return_value=b"aborted"):
            self.session.edge("talk", True)
            await asyncio.wait_for(self.session.task, 1)
        self.agent.transcribe.assert_not_awaited()
        self.action.assert_not_awaited()

    async def test_new_press_replaces_a_running_operation(self):
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        words = iter(("向上滚动", "改成向下滚动"))

        async def record(released, level, prefs):
            self.session.edge("talk", False)
            return next(words).encode()

        async def execute(screen, focus, text, agent):
            if text == "向上滚动":
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            return "向下完成", None

        self.agent.complete.side_effect = [
            Decision("command", "向上滚动"),
            Decision("revise", "改成向下滚动"),
        ]
        self.action.side_effect = execute
        with patch.object(audio, "record", side_effect=record):
            async with asyncio.timeout(2):
                self.session.edge("talk", True)
                task = self.session.task
                await entered.wait()
                self.session.edge("talk", True)
                self.assertIs(self.session.task, task)
                await task
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.action.await_count, 2)
        self.assertIn("向下滚动", self.action.await_args.args[2])
        self.assertEqual(len(self.session.memory.turns), 1)

    async def test_new_press_during_browser_cleanup_discards_old_command(self):
        clearing = asyncio.Event()
        words = iter(("first", "replacement"))

        async def clear_art():
            if not clearing.is_set():
                clearing.set()
                await asyncio.Future()

        async def record(released, level, prefs):
            self.session.edge("talk", False)
            return next(words).encode()

        with (
            patch.object(self.session, "clear_art", clear_art),
            patch.object(audio, "record", side_effect=record),
        ):
            self.session.edge("talk", True)
            old = self.session.task
            await asyncio.wait_for(clearing.wait(), 1)
            self.session.edge("talk", True)
            with self.assertRaises(asyncio.CancelledError):
                await old
            await asyncio.wait_for(self.session.task, 1)
        self.action.assert_awaited_once()
        self.assertEqual(self.action.await_args.args[2], "replacement")

    async def test_released_controls_bypass_a_slow_semantic_request(self):
        started = asyncio.Event()
        waiting = asyncio.Event()
        phrases = iter(("开始滚动", "然后画图", "暂停", "加速", "继续", "停止"))

        async def decide(text):
            if text == "开始滚动":
                return Decision("command", text)
            waiting.set()
            await asyncio.Future()

        async def stall(*args):
            started.set()
            await asyncio.Future()

        async def record(released, level, prefs):
            self.session.edge("talk", False)
            return next(phrases).encode()

        self.action.side_effect = stall
        self.agent.complete.side_effect = decide
        with patch.object(audio, "record", side_effect=record):
            async with asyncio.timeout(2):
                self.session.edge("talk", True)
                task = self.session.task
                await started.wait()
                self.session.edge("talk", True)
                await waiting.wait()
                for paused in (True, True, False):
                    self.session.edge("talk", True)
                    await self.session.dialogue.listeners[-1]
                    self.assertEqual(self.session.pace.paused, paused)
                self.session.edge("talk", True)
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertGreater(self.session.pace.speed, 1)
        self.action.assert_awaited_once()

    def test_physical_motion_does_not_change_virtual_pointer(self):
        with (
            patch.object(desktop, "Pointer"),
            patch.object(desktop.QCursor, "pos", return_value=QPoint(42, 42)) as cursor,
        ):
            guard = desktop.PointerGuard(self.session.pointer)
            bounds = QRect(0, 0, 640, 480)
            guard.show(bounds)
            self.assertEqual(guard.state.position, bounds.center())
            cursor.return_value = QPoint(60, 50)
            self.assertEqual(guard.check(), QPoint(60, 50))
            self.assertEqual(guard.state.position, bounds.center())


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_request_takes_only_two_freshest_frames(self):
        calls = []
        frames = []
        ready = asyncio.Event()

        async def capture():
            if len(frames) == 5:
                await asyncio.Future()
            frames.append(str(len(frames)).encode())
            if len(frames) == 5:
                ready.set()
            return frames[-1]

        async def inspect(goal, batch, state):
            calls.append((batch, state))
            if len(calls) == 1:
                await ready.wait()
                return "first", "score 1", "partial", False
            return "done", "score 2", "final", True

        agent = SimpleNamespace(preferences=Preferences(interval_ms=40, frames=2), observe=inspect)
        paint = AsyncMock()
        result = await observe(agent, "count", capture, paint, 2, Pace())
        self.assertEqual(result, Observation("done", "final"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], (tuple(frames[-2:]), "score 1"))
        paint.assert_awaited_once_with("first", "partial")

    async def test_observer_timeout_cancels_inflight_work(self):
        cancelled = asyncio.Event()

        async def slow(*args):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        agent = SimpleNamespace(preferences=Preferences(), observe=slow)
        result = await observe(
            agent, "watch", AsyncMock(return_value=b"image"), AsyncMock(), 0.10, Pace()
        )
        self.assertTrue(cancelled.is_set())
        self.assertIn("观察时间到", result.message)

    async def test_pause_and_resume_obey_new_speed(self):
        pace = Pace(paused=True)
        waiter = asyncio.create_task(pace.delay(0.05))
        await asyncio.sleep(0.07)
        self.assertFalse(waiter.done())
        pace.change("faster")
        pace.change("resume")
        await asyncio.wait_for(waiter, 1)
        self.assertEqual(pace.speed, 1.25)

    async def test_monitor_stops_script_before_final_paint_and_no_replan(self):
        session = Mock(
            preferences=Preferences(all_access=False, script_seconds=12, watch_seconds=8),
            browser=None,
            pace=Pace(),
        )
        session.paint = AsyncMock()
        session._approve = AsyncMock()
        with patch.object(desktop, "PointerGuard"):
            workflow = Workflow(session, "screen", 42, "observe", Mock())
        workflow.check = Mock()
        ended = asyncio.Event()
        started = asyncio.Event()

        async def script(proposal):
            started.set()
            try:
                await asyncio.Future()
            finally:
                ended.set()

        async def monitor(goal, seconds):
            await started.wait()
            return Observation("stop", "final")

        async def paint(screen, code):
            self.assertTrue(ended.is_set())

        session.paint.side_effect = paint
        workflow.act = script
        workflow.monitor = monitor
        proposal = Proposal(
            "script", "run", program=Program.parse("press('up')", 30), monitor=True, observe=True
        )
        review = workflow.restrict(proposal)
        self.assertEqual(review.program.seconds, 8)
        self.assertEqual(await workflow.perform(review, None), "stop")
        session._approve.assert_awaited_once()
        session.paint.assert_awaited_once_with("screen", "final")
