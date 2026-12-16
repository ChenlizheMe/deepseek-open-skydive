"""Exercise voice-to-screen flows against a local DeepSeek protocol double.

Whole-take ASR transport, semantic decisions, planning, approval,
observation and overlay updates. The only pixels are synthetic Qt images.
"""

import asyncio
import base64
import json
import unittest
from collections import deque
from unittest.mock import patch

import httpx
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from skydive import audio, desktop, windows
from skydive.agent import parse_proposal
from skydive.drawing import parse_scene
from skydive.island import Island
from skydive.preferences import Preferences
from skydive.session import Session


class WorkflowIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    async def asyncSetUp(self):
        self.requests = []
        self.narrations = []
        self.uploads = []
        self.handler = None
        self.transcriptions = deque()
        self.replies = deque()
        self.images = []
        self.batch_ready = asyncio.Event()
        self.screen = self.app.primaryScreen()
        # The synthetic capture source stays attached for the entire scenario.
        # Live monitor changes are covered separately in test_screen_input.
        gui = self.enterContext(patch("skydive.workflow.QGuiApplication", wraps=QApplication))
        gui.screens.return_value = [self.screen]
        self.enterContext(patch.object(desktop, "pointed_screen", return_value=self.screen))
        self.enterContext(patch.object(desktop.QCursor, "pos", return_value=QPoint(20, 50)))
        self.enterContext(patch.object(desktop, "Pointer"))
        self.enterContext(patch("skydive.window_target.bind", return_value=None))
        self.foreground = self.enterContext(patch.object(desktop, "foreground", return_value=12))
        self.enterContext(patch.object(desktop, "capture", side_effect=self.frame))
        self.execute = self.enterContext(patch.object(desktop, "execute"))
        self.activate = self.enterContext(
            patch.object(windows, "activate", side_effect=self.switch)
        )
        self.available = self.enterContext(patch.object(windows, "windows", return_value=[]))
        self.enterContext(patch.object(audio, "record", side_effect=self.record))
        client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(self.api))
        )
        self.island = Island()
        self.session = Session(self.island, client, "test")
        self.session.configure(Preferences(all_access=False, identity="用中文解释", motion=False))
        canvas = self.session.canvas
        for widget in (self.island, self.island.marker, canvas):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.display = self.enterContext(patch.object(canvas, "display", wraps=canvas.display))

    async def asyncTearDown(self):
        task = self.session.task
        self.session.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        self.execute.assert_not_awaited()

    async def api(self, request):
        if self.handler is not None:
            return await self.handler(request)
        if request.url.path == "/v1/tools/asr":
            self.uploads.append(request.content)
            return httpx.Response(200, json={"text": self.transcriptions.popleft()})
        content = json.loads(request.content)["messages"][-1]["content"]
        if isinstance(content, str):
            payload, images = json.loads(content), []
        else:
            payload = json.loads(content[0]["text"])
            images = [
                base64.b64decode(part["image_url"]["url"].split(",")[1]) for part in content[1:]
            ]
        if payload.get("旁白"):
            # Parallel narration never consumes a scripted planner reply.
            self.narrations.append(payload)
            narration = json.dumps({"text": "在画面中寻找目标"})
            return httpx.Response(200, json={"choices": [{"message": {"content": narration}}]})
        self.requests.append((payload, images))
        if payload.get("上轮状态") == "":
            # Keep the first response in flight until the sampler has time
            # for a second, multi-image request, independent of timer jitter.
            await self.batch_ready.wait()
        result = json.dumps(self.replies.popleft())
        return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

    def frame(self, screen):
        image = QImage(96, 54, QImage.Format.Format_RGB32)
        image.fill(QColor(20 * len(self.images) % 256, self.foreground.return_value, 120))
        frame = desktop.Frame(image.rect(), screen, image)
        self.images.append(frame.jpeg())
        if len(self.images) == 5:
            self.batch_ready.set()
        return frame

    async def switch(self, target):
        self.foreground.return_value = target.handle

    async def record(self, released, level, prefs):
        sample = b"\x00\x09" * 8000
        pcm = sample + bytes(16000 * 2 * 3) + sample
        level(0.5)
        self.session.edge("talk", False)
        return audio.encode_wav(pcm, 16000)

    def say(self, phrase, *replies):
        self.transcriptions.append(phrase)
        self.replies.extend(replies)
        self.session.edge("talk", True)
        return self.session.task

    async def review(self):
        async with asyncio.timeout(2):
            while self.session.approval is None:
                self.assertIsNotNone(self.session.task, self.island.title)
                await asyncio.sleep(0.01)
        self.assertEqual(self.island.mode, "confirm")

    async def test_complete_recording_draw_and_followup(self):
        drawing = "ring(700,300,40)\narrow(560,420,675,350,'ice')"
        task = self.say("请在右侧 画个圈", {"action": "draw", "code": drawing, "message": "已标注"})
        await asyncio.wait_for(task, 2)
        self.assertEqual(len(self.uploads), 1)
        self.assertTrue(all(b"RIFF" in body and b"audio/wav" in body for body in self.uploads))
        plan, images = self.requests[0]
        self.assertEqual(plan["用户口述"], "请在右侧 画个圈")
        self.assertFalse(self.narrations)
        self.assertEqual(plan["用户偏好"], "用中文解释")
        self.assertEqual(images, self.images)
        self.assertEqual(self.session.canvas.scene, parse_scene(drawing))
        self.assertEqual(self.island.title, "已标注")

        followup = self.say(
            "把刚才的圈改成蓝色",
            {
                "action": "draw",
                "code": "ring(700,300,40,'blue')",
                "message": "已变更",
            },
        )
        await asyncio.wait_for(followup, 2)
        history = self.requests[-1][0]["已结束的最近对话"]
        self.assertEqual(history[0]["图形"], drawing)
        self.assertEqual(self.session.canvas.scene[0].color, "blue")
        self.session.edge("stop", True)
        self.assertFalse(self.session.canvas.scene)

    async def test_shortened_model_prefix_never_reaches_planning(self):
        full = "点击右侧按钮，然后"
        self.transcriptions.append(full)
        self.replies.append({"kind": "command", "prefix": "点击右侧按钮"})
        self.session.edge("talk", True)
        await asyncio.wait_for(self.session.task, 2)
        self.assertEqual(self.session.pending, full)
        self.assertEqual(self.island.mode, "resume")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.images)
        self.display.assert_not_called()

    async def test_switch_shows_resolved_title_and_carries_only_approved_text(self):
        target = windows.Window(55, "草稿 A · 记事本")
        self.available.return_value = [target]
        switch = {"action": "switch", "message": "切换", "app": "草稿 A", "carry": "项目列表"}
        task = self.say("把项目列表带到草稿 A", switch, {"action": "done", "message": "已切换"})
        await self.review()
        self.activate.assert_not_awaited()
        self.assertEqual(len(self.images), 1)
        self.assertIn(target.title, self.island.title)
        self.assertIn("项目列表", self.island.code)
        self.session.edge("confirm", True)
        await asyncio.wait_for(task, 2)
        self.activate.assert_awaited_once_with(target)
        self.assertEqual(self.session.focus, 55)
        payload, images = self.requests[-1]
        self.assertEqual(payload["已执行"][0]["carry"], "项目列表")
        self.assertEqual(images, [self.images[1]])
        self.assertNotEqual(images[0], self.images[0])
        self.assertEqual(self.island.title, "已切换")

    async def test_cancel_switch_sends_nothing_further(self):
        self.available.return_value = [windows.Window(55, "草稿 A · 记事本")]
        task = self.say("切换到草稿 A", {"action": "switch", "message": "切换", "app": "草稿 A"})
        await self.review()
        self.session.edge("stop", True)
        self.session.edge("confirm", True)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.activate.assert_not_awaited()
        self.assertEqual(len(self.images), 1)
        self.assertEqual(len(self.requests), 1)

    async def test_disabled_observation_rejects_even_valid_watch(self):
        self.session.configure(Preferences(all_access=False, watch=False, motion=False))
        watch = {"action": "watch", "message": "观察", "goal": "查看变化", "seconds": 60}
        await asyncio.wait_for(self.say("观察变化", watch), 2)
        self.assertFalse(self.requests[-1][0]["允许监看"])
        self.assertEqual(len(self.images), 1)
        self.assertEqual(self.island.mode, "error")
        self.assertIn("关闭", self.island.title)
        self.display.assert_not_called()

    async def test_limited_watch_uses_ordered_frames_and_replaces_score(self):
        self.session.configure(
            Preferences(all_access=False, watch_seconds=5, interval_ms=800, frames=3, motion=False)
        )
        first = "score(80,100,'甲',1,'乙',0)"
        final = "score(80,100,'甲',2,'乙',0)"
        task = self.say(
            "看比分，甲到两分就停",
            {"action": "watch", "message": "观察", "goal": "甲到两分就停", "seconds": 60},
            {"message": "甲得分", "state": "1比0", "code": first},
            {"message": "比赛结束", "state": "2比0", "code": final, "finished": True},
        )
        await self.review()
        self.assertIn("5 秒", self.island.title)
        self.assertEqual(len(self.images), 1)
        self.display.assert_not_called()
        self.session.edge("confirm", True)
        await asyncio.wait_for(task, 4)
        self.assertEqual(len(self.requests), 3)
        previous, current = self.requests[1:]
        self.assertEqual(previous[0]["上轮状态"], "")
        self.assertEqual(current[0]["上轮状态"], "1比0")
        self.assertEqual(current[0]["目标"], "甲到两分就停")
        batch = current[1]
        self.assertIn(len(batch), (2, 3))
        # Another image may still be encoding on the worker thread.
        indices = [self.images.index(image) for image in batch]
        self.assertGreater(indices[0], self.images.index(previous[1][-1]))
        # Adaptive sampling discards redundant intermediate frames.
        self.assertEqual(indices, sorted(set(indices)))
        self.assertGreater(indices[-1], indices[0])
        self.assertEqual(
            [call.args[1] for call in self.display.call_args_list],
            [parse_scene(first), parse_scene(final)],
        )
        self.assertFalse(self.session.monitoring)
        self.assertEqual(self.island.title, "比赛结束")

    async def test_full_transcript_precedes_task_and_all_access_sends_only_once(self):
        self.session.configure(Preferences(all_access=True, watch=False, motion=True))
        self.batch_ready.set()
        goal = "在飞书给我自己发消息，内容是明天见"
        frame = self.frame(self.screen)
        order = []
        present = self.island.present_transcript
        begin = self.island.begin_task

        def show(screen, words):
            present(screen, words)
            self.island.grab()
            order.append(("caption", self.island.speech.text))
            self.assertEqual(self.island.speech.locked, len(words))

        def start(screen, request, status):
            order.append(("task", request))
            begin(screen, request, status)

        with (
            patch.object(desktop, "capture", return_value=frame),
            patch.object(self.island, "present_transcript", side_effect=show),
            patch.object(self.island, "begin_task", side_effect=start),
            patch.object(self.session, "_approve") as approval,
        ):
            task = self.say(
                goal,
                {
                    "action": "type", "x": 500, "y": 800, "text": "明天见",
                    "enter": True, "confirm": True, "message": "向本人发送消息",
                },
                {"action": "done", "message": "消息已显示在会话中"},
            )
            await asyncio.wait_for(task, 4)
        self.assertEqual(order, [("caption", goal), ("task", goal)])
        approval.assert_not_called()
        self.execute.assert_awaited_once()
        proposal = self.execute.await_args.args[0]
        self.execute.reset_mock()
        self.assertTrue(proposal.submit)
        self.assertEqual(proposal.text, "明天见")

    async def test_all_access_does_not_pause_on_legacy_model_confirmation_flags(self):
        self.session.configure(
            Preferences(all_access=True, watch_seconds=5, interval_ms=80, frames=2, motion=False)
        )
        self.batch_ready.set()
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(30, 70, 60))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)
        guide = "checklist(80,80,['定位片段','暂停视频'],0)"
        done_guide = "checklist(80,80,['定位片段','暂停视频'],2)"
        with patch.object(desktop, "capture", return_value=static_frame):
            task = self.say(
                "观察当前画面并暂停",
                {"action": "draw", "code": guide, "continue": True, "message": "显示步骤"},
                {
                    "action": "watch",
                    "goal": "出现戴墨镜的人",
                    "seconds": 5,
                    "continue": True,
                    "message": "观察画面",
                },
                {"message": "目标已出现", "state": "命中", "finished": True},
                {
                    "action": "click",
                    "x": 500,
                    "y": 500,
                    "confirm": True,
                    "drawing": done_guide,
                    "message": "点击暂停",
                },
                {"action": "done", "message": "已在目标帧暂停"},
            )
            with patch.object(self.session, "_approve") as approve:
                await asyncio.wait_for(task, 4)
            approve.assert_not_called()
        self.execute.assert_awaited_once()
        self.execute.reset_mock()
        self.assertEqual(self.session.canvas.scene, parse_scene(done_guide))
        self.assertEqual(self.island.title, "已在目标帧暂停")

    async def test_stationary_inactive_window_clicks_same_turn_with_child_control_focus_change(
        self,
    ):
        self.session.configure(Preferences(all_access=True, watch=False, motion=False))
        target = windows.Window(55, "记事本")
        control = 101
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(40, 60, 80))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)

        async def do_type(proposal, frame, focus, progress, pace, guard):
            nonlocal control
            self.assertEqual(focus, 55)
            guard.before_input("click")
            guard.on_input()
            control = 202  # Clicking the input box changes child focus inside HWND 55
            guard.before_input("type")
            guard.on_input()

        self.execute.side_effect = do_type
        with (
            patch.object(desktop, "capture", return_value=static_frame),
            patch.object(windows, "inactive_window", side_effect=[target, None]),
            patch.object(windows, "window_rect", return_value=(960, 0, 1920, 1032)),
            patch.object(windows, "window_at_point", return_value=55),
            patch("skydive.window_input.foreground_control", side_effect=lambda h: control),
        ):
            task = self.say(
                "在右侧输入框写 hello",
                {
                    "action": "type",
                    "x": 750,
                    "y": 300,
                    "text": "hello",
                    "enter": True,
                    "message": "输入文字",
                },
                {"action": "done", "message": "已输入"},
            )
            await asyncio.wait_for(task, 3)
        self.activate.assert_awaited_once_with(target)
        self.execute.assert_awaited_once()
        self.execute.reset_mock()
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("焦点事件", self.requests[-1][0].get("工作记忆", {}))
        self.assertEqual(self.island.title, "已输入")

    async def test_desktop_steer_cancels_inflight_plan_and_clears_steering_on_completion(self):
        self.session.configure(Preferences(all_access=True, watch=False, motion=False))
        in_flight = asyncio.Event()
        cancelled = asyncio.Event()
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(50, 70, 90))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)

        async def steered_api(request):
            if request.url.path == "/v1/tools/asr":
                self.uploads.append(request.content)
                return httpx.Response(200, json={"text": self.transcriptions.popleft()})
            content = json.loads(request.content)["messages"][-1]["content"]
            payload = json.loads(content[0]["text"])
            self.requests.append((payload, []))
            if len(self.requests) == 1:
                in_flight.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            result = json.dumps(self.replies.popleft())
            return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

        self.handler = steered_api
        with patch.object(desktop, "capture", return_value=static_frame):
            task = self.say(
                "在文档里写总结然后保存",
                {"action": "done", "steering_complete": True, "message": "已加粗标题"},
                {"action": "done", "message": "总结已保存"},
            )
            await asyncio.wait_for(in_flight.wait(), 2)
            self.assertIsNotNone(self.session.viewer.planning)
            self.session.viewer.steer("先把标题加粗")
            await asyncio.wait_for(cancelled.wait(), 1)
            await asyncio.wait_for(task, 3)
        self.assertEqual(self.requests[1][0]["工作记忆"]["临时要求"], "先把标题加粗")
        self.assertNotIn("临时要求", self.requests[2][0].get("工作记忆", {}))
        self.assertEqual(self.island.title, "总结已保存")

    async def test_watch_timeout_with_continue_reports_timeout_not_target_found(self):
        self.session.configure(
            Preferences(all_access=True, watch_seconds=1, interval_ms=80, frames=2, motion=False)
        )
        self.batch_ready.set()
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(25, 45, 65))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)

        async def slow_observe_api(request):
            if request.url.path == "/v1/tools/asr":
                self.uploads.append(request.content)
                return httpx.Response(200, json={"text": self.transcriptions.popleft()})
            content = json.loads(request.content)["messages"][-1]["content"]
            payload = json.loads(content[0]["text"])
            if "上轮状态" in payload:
                await asyncio.sleep(2)
            self.requests.append((payload, []))
            result = json.dumps(self.replies.popleft())
            return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

        self.handler = slow_observe_api
        with patch.object(desktop, "capture", return_value=static_frame):
            task = self.say(
                "观察画面变化后点击",
                {
                    "action": "watch",
                    "goal": "出现目标人物",
                    "seconds": 1,
                    "continue": True,
                    "message": "等待目标",
                },
                {"action": "done", "message": "未出现目标，未暂停"},
            )
            await asyncio.wait_for(task, 4)
        summary = self.requests[-1][0]["工作记忆"]["上段执行"]
        self.assertIn("观察超时未发现目标", summary)
        self.assertNotIn("已观察到目标", summary)
        self.assertEqual(self.island.title, "未出现目标，未暂停")

    async def test_isolated_browser_supports_hover_and_unified_type_with_point_and_submit(self):
        from unittest.mock import AsyncMock, Mock

        from skydive.browser import Browser
        from skydive.workflow import Workflow

        browser = Browser(headless=True)
        browser.page = Mock(url="https://example.org")
        browser.page.is_closed.return_value = False
        browser.page.viewport_size = {"width": 1001, "height": 801}
        browser.page.mouse = AsyncMock()
        browser.page.keyboard = AsyncMock()
        self.session.browser = browser
        self.session.configure(Preferences(all_access=True, watch=False, motion=False))
        try:
            flow = Workflow(self.session, self.screen, None, "网页输入", Mock())
            flow.url = "https://example.org"
            hover = parse_proposal(
                json.dumps({"action": "hover", "x": 300, "y": 200, "message": "悬停菜单"}),
                desktop_keys=True,
            )
            self.assertEqual(await flow.act(hover), "已执行")
            browser.page.mouse.move.assert_awaited_with(300, 160)

            typed = parse_proposal(
                json.dumps(
                    {
                        "action": "type",
                        "x": 400,
                        "y": 100,
                        "text": "第一行\n第二行",
                        "enter": True,
                        "message": "搜索框输入",
                    }
                ),
                desktop_keys=True,
            )
            self.assertEqual(await flow.act(typed), "已执行")
            browser.page.mouse.down.assert_awaited_once_with(button="left", click_count=1)
            self.assertEqual(
                [c.args[0] for c in browser.page.keyboard.insert_text.await_args_list],
                ["第一行", "第二行"],
            )
            self.assertEqual(
                [c.args[0] for c in browser.page.keyboard.press.await_args_list],
                ["Shift+Enter", "Enter"],
            )
        finally:
            self.session.browser = None

    async def test_compound_draw_and_watch_chain_into_action_even_when_continue_omitted(self):
        self.session.configure(
            Preferences(all_access=True, watch_seconds=5, interval_ms=80, frames=2, motion=False)
        )
        self.batch_ready.set()
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(35, 55, 75))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)
        checklist = "checklist(80,80,['画表盘','画指针'],0)"
        with patch.object(desktop, "capture", return_value=static_frame):
            # 1) Compound draw + click without "continue": true
            draw_then_click = self.say(
                "先在右上角画出清单，然后点击左侧椭圆工具",
                {"action": "draw", "code": checklist, "message": "画出清单"},
                {"action": "click", "x": 80, "y": 320, "message": "点击椭圆工具"},
                {"action": "done", "message": "已选中椭圆工具"},
            )
            await asyncio.wait_for(draw_then_click, 3)
            self.assertEqual(self.execute.await_count, 1)
            self.assertEqual(self.island.title, "已选中椭圆工具")
            self.execute.reset_mock()

            # 2) Compound watch + press space without "continue": true
            watch_then_pause = self.say(
                "观察当前画面，看到戴墨镜的人出现就按空格暂停",
                {"action": "watch", "goal": "戴墨镜的人出现", "seconds": 5, "message": "盯着画面"},
                {"message": "戴墨镜的人已出现", "state": "命中", "finished": True},
                {"action": "key", "key": "space", "message": "按空格暂停"},
                {"action": "done", "message": "已暂停在目标帧"},
            )
            await asyncio.wait_for(watch_then_pause, 4)
            self.assertEqual(self.execute.await_count, 1)
            self.assertEqual(self.execute.await_args.args[0].program.source, "press('space')")
            self.assertEqual(self.island.title, "已暂停在目标帧")
            self.execute.reset_mock()

            # 3) Restyle followup emitting clear without continue chains into draw
            restyle = self.say(
                "把刚才的标注改成橙色",
                {"action": "clear", "message": "先清除旧标注"},
                {"action": "draw", "code": "ring(700,300,40,'orange')", "message": "已改成橙色"},
            )
            await asyncio.wait_for(restyle, 3)
            self.assertEqual(self.session.canvas.scene[0].color, "#FF9F43")
            self.assertEqual(self.island.title, "已改成橙色")

    async def test_bare_type_on_unfocused_shell_or_non_edit_control_is_guarded_and_repaired(self):
        from skydive import window_input

        self.session.configure(Preferences(all_access=True, watch=False, motion=False))
        static_image = QImage(96, 54, QImage.Format.Format_RGB32)
        static_image.fill(QColor(20, 30, 40))
        static_frame = desktop.Frame(static_image.rect(), self.screen, static_image)
        shell_focus = window_input.FocusSnapshot(
            app="桌面",
            shell=True,
            focus_box=None,
            input_focused=False,
        )
        with (
            patch.object(desktop, "capture", return_value=static_frame),
            patch.object(window_input, "inspect_focus", return_value=shell_focus),
        ):
            task = self.say(
                "在搜索框输入深圳天气",
                {"action": "type", "text": "深圳天气", "message": "盲打输入"},
                {
                    "action": "type",
                    "x": 500,
                    "y": 320,
                    "text": "深圳天气",
                    "enter": True,
                    "message": "点击搜索框并输入",
                },
                {"action": "done", "message": "已聚焦并搜索"},
            )
            await asyncio.wait_for(task, 3)
        # Only the repaired coordinate-bearing type was allowed to execute!
        self.execute.assert_awaited_once()
        dispatched = self.execute.await_args.args[0]
        self.assertEqual(dispatched.point, (500, 320))
        self.execute.reset_mock()
        first_mem = self.requests[0][0]["工作记忆"]
        self.assertIn("未聚焦输入框", first_mem["输入焦点"])
        second_mem = self.requests[1][0]["工作记忆"]
        self.assertIn("当前未聚焦输入框", second_mem["上段执行"])
        self.assertEqual(self.island.title, "已聚焦并搜索")
