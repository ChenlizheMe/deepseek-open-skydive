"""Exercise requests through Session and Workflow with synthetic service inputs."""

import asyncio
import json
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

import httpx
from PySide6.QtCore import QPoint, QRect

from skydive import applications, desktop, services, windows
from skydive.agent import UserError
from skydive.meeting_report import MeetingResult
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.video import Sample

MEETING = "直到这场会议结束，帮我整理图文会议纪要"
SEND = MEETING + "，最后通过微信发送给文件传输助手"


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.screen = Mock()
        self.screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        for module in ("skydive.session", "skydive.workflow"):
            gui = self.enterContext(patch(f"{module}.QGuiApplication"))
            gui.screens.return_value = [self.screen]
            gui.primaryScreen.return_value = self.screen
        self.enterContext(patch("skydive.session.Canvas"))
        self.enterContext(patch("skydive.session.Attention"))
        self.enterContext(patch.object(desktop, "pointed_screen", return_value=self.screen))
        self.enterContext(patch.object(desktop.QCursor, "pos", return_value=QPoint(40, 20)))
        self.enterContext(patch.object(desktop, "Pointer"))
        self.focus = self.enterContext(patch.object(desktop, "foreground", return_value=12))
        self.enterContext(patch.object(desktop, "capture"))
        self.enterContext(patch.object(desktop, "execute"))
        self.launch = self.enterContext(patch.object(applications, "open_app"))
        self.enterContext(
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen)
        )
        self.enterContext(patch.object(windows, "windows", return_value=[]))
        self.windows = {}
        for hwnd in (12, 55):
            self.windows[hwnd] = Mock(
                hwnd=hwnd,
                identity=("test", hwnd),
                screen=self.screen,
                capture=AsyncMock(),
                execute=AsyncMock(),
            )
        self.bind = self.enterContext(
            patch(
                "skydive.window_target.bind", side_effect=lambda hwnd, pointer: self.windows[hwnd]
            )
        )
        self.enterContext(patch.object(services, "sys", platform="win32"))
        locations = self.enterContext(patch.object(services, "QStandardPaths"))
        locations.writableLocation.return_value = str(self.folder)
        self.record = self.enterContext(patch("skydive.meeting.record_meeting"))
        self.send = self.enterContext(patch("skydive.delivery.send_to_helper"))
        self.requests = []
        self.replies = deque()
        client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(self.api))
        )
        self.island = Mock(mode="", title="")
        self.island.show_state.side_effect = self.show_state
        self.session = Session(self.island, client, "unit-test")
        self.session.configure(Preferences(motion=False))
        studio = self.session.creative
        self.inspect = self.enterContext(patch.object(studio, "inspect"))
        self.apply = self.enterContext(patch.object(studio, "apply"))

    async def asyncTearDown(self):
        task = self.session.task
        self.session.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        # No general-purpose desktop actions or captures belong in these requests.
        for target in (desktop, *self.windows.values()):
            target.capture.assert_not_called()
            target.execute.assert_not_called()
        self.assertIsNone(self.session.finish_event)
        self.assertFalse(self.replies)

    def show_state(self, screen, mode, title, detail="", target=None):
        self.island.mode = mode
        self.island.title = title

    def api(self, request):
        self.requests.append(request)
        payload = self.replies.popleft()
        if request.url.path.endswith("/chat/completions"):
            payload = {"choices": [{"message": {"content": json.dumps(payload)}}]}
        return httpx.Response(200, json=payload)

    def start(self, text):
        self.session.submit_text(text)
        self.assertIsNotNone(self.session.task)
        return self.session.task

    async def submit(self, text, mode="done"):
        await asyncio.wait_for(self.start(text), 3)
        self.assertEqual(self.island.mode, mode, self.island.title)
        return self.island.title

    async def approval(self, message):
        async with asyncio.timeout(2):
            while self.session.approval is None or self.session.approval.done():
                self.assertIsNotNone(self.session.task, self.island.title)
                await asyncio.sleep(0.01)
        self.assertEqual(self.island.mode, "confirm")
        self.assertIn(message, self.island.title)

    async def test_public_question_clarifies_without_opening_or_capturing_a_desktop(self):
        self.replies.append({"message": "想查询哪个城市？"})
        self.assertEqual(await self.submit("今天的天气怎么样"), "想查询哪个城市？")
        self.assertEqual(self.session.route.kind, "chat")
        self.assertEqual(len(self.requests), 1)
        payload = json.loads(self.requests[0].content)
        self.assertEqual(payload["thinking"]["type"], "enabled")
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(payload["max_tokens"], 834)
        self.assertIn("web_search", payload["messages"][0]["content"])
        self.launch.assert_not_awaited()

    async def test_polite_typed_launch_uses_no_model_or_speech_requests(self):
        self.launch.return_value = windows.Window(55, "微信")
        self.assertEqual(await self.submit("打开微信，可以吗？"), "已打开 微信")
        self.launch.assert_awaited_once_with("微信", creative=self.session.creative, present=True)
        self.assertFalse(self.requests)
        self.assertEqual(self.session.latency.model.count, 0)
        self.assertEqual(self.session.latency.speech.count, 0)
        self.assertEqual(self.session.latency.app.count, 1)

    async def test_neighboring_app_is_only_a_landmark_without_a_planner_call(self):
        self.launch.return_value = windows.Window(55, "微信")
        await self.submit("点一下任务栏上 Steam 旁边的微信图标")
        self.launch.assert_awaited_once_with("微信", creative=self.session.creative, present=True)
        self.assertFalse(self.requests)

    async def test_switch_to_foreground_only_reuses_existing_instance(self):
        self.launch.return_value = windows.Window(55, "微信")
        await self.submit("帮我把微信窗口切到前台")
        self.launch.assert_awaited_once_with(
            "微信", creative=self.session.creative, present=True, reuse_only=True
        )
        self.assertFalse(self.requests)

    async def test_polite_voice_launch_only_transcribes_once_without_planning(self):
        self.launch.return_value = windows.Window(55, "微信")
        self.replies.append({"text": "能帮我打开微信吗？"})
        with patch("skydive.audio.record", return_value=b"synthetic audio") as record:
            self.session.edge("talk", True)
            self.session.edge("talk", False)
            await asyncio.wait_for(self.session.task, 3)
        record.assert_awaited_once()
        self.assertEqual(self.island.mode, "done", self.island.title)
        self.launch.assert_awaited_once_with("微信", creative=self.session.creative, present=True)
        self.assertEqual([r.url.path for r in self.requests], ["/v1/tools/asr"])
        self.assertEqual(self.session.latency.model.count, 0)
        self.assertEqual(self.session.latency.speech.count, 1)
        self.assertEqual(self.session.latency.app.count, 1)

    async def test_explicit_launch_waits_for_review_and_follows_desktop_without_key(self):
        self.session.key = ""
        self.session.configure(Preferences(all_access=False, motion=False))
        self.launch.return_value = windows.Window(55, "腾讯会议")
        job = self.start("帮我打开腾讯会议")
        await self.approval("腾讯会议")
        self.launch.assert_not_awaited()
        self.session.edge("confirm", True)
        await asyncio.wait_for(job, 2)
        self.launch.assert_awaited_once_with(
            "腾讯会议", creative=self.session.creative, present=True
        )
        self.assertEqual(self.session.focus, 55)
        self.bind.assert_not_called()
        self.assertIn("已打开", self.island.title)
        self.record.assert_not_awaited()
        self.assertFalse(self.requests)

    def report(self, complete=True):
        path = self.folder / "Open Skydive" / "会议纪要-测试.html"
        path.parent.mkdir(exist_ok=True)
        path.write_text("<p>合成纪要</p>", encoding="utf-8")
        return MeetingResult(path, "手动结束", "合成纪要", complete)

    async def begin_recording(self, text):
        started = asyncio.Event()

        async def record(agent, goal, capture, *, stop, directory, **kwargs):
            started.set()
            await stop.wait()
            return self.report()

        self.record.side_effect = record
        job = self.start(text)
        async with asyncio.timeout(2):
            while not started.is_set():
                self.assertFalse(job.done(), self.island.title)
                await asyncio.sleep(0.01)
        sent = self.record.await_args
        self.assertEqual(sent.args[1], text)
        self.assertEqual(sent.kwargs["directory"], self.folder / "Open Skydive")
        self.assertIs(sent.kwargs["stop"], self.session.finish_event)
        return job

    async def test_finish_command_drains_existing_meeting_without_launching_another(self):
        job = await self.begin_recording(MEETING)
        self.session.submit_text("结束本次会议记录")
        await asyncio.wait_for(job, 2)
        self.record.assert_awaited_once()
        self.send.assert_not_awaited()
        self.assertIn("已保存", self.island.title)
        self.assertIn("会议纪要-测试.html", self.island.title)
        self.assertFalse(self.session.memory.turns)
        self.assertFalse(self.requests)

    async def test_escape_cancels_recording_without_finalizing_or_sending(self):
        job = await self.begin_recording(SEND)
        stop = self.session.finish_event
        self.session.edge("stop", True)
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.assertFalse(stop.is_set())
        self.send.assert_not_awaited()
        self.assertFalse(list(self.folder.rglob("*.html")))

    async def test_complete_report_requires_separate_record_and_delivery_approval(self):
        self.session.configure(Preferences(all_access=False, motion=False))
        result = self.report()
        self.record.return_value = result
        self.send.return_value = "已确认新附件"
        job = self.start(SEND)
        await self.approval("记录会议窗口")
        self.record.assert_not_awaited()
        self.session.edge("confirm", True)
        await self.approval("文件传输助手")
        self.record.assert_awaited_once()
        self.send.assert_not_awaited()
        self.session.edge("confirm", True)
        await asyncio.wait_for(job, 2)
        self.send.assert_awaited_once_with(result.path)
        self.assertIn("已确认新附件", self.island.title)
        self.assertTrue(result.path.is_file())

    async def test_escape_at_delivery_review_keeps_complete_local_report(self):
        self.session.configure(Preferences(all_access=False, motion=False))
        result = self.report()
        self.record.return_value = result
        job = self.start(SEND)
        await self.approval("记录会议窗口")
        self.session.edge("confirm", True)
        await self.approval("文件传输助手")
        self.session.edge("stop", True)
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.record.assert_awaited_once()
        self.send.assert_not_awaited()
        self.assertEqual(result.path.read_text(encoding="utf-8"), "<p>合成纪要</p>")

    async def test_failed_delivery_keeps_local_file_and_does_not_retry(self):
        result = self.report()
        self.record.return_value = result
        self.send.side_effect = UserError("微信未确认新附件")
        title = await self.submit(SEND)
        self.send.assert_awaited_once_with(result.path)
        self.assertIn("微信未确认新附件", title)
        self.assertIn(str(result.path), title)
        self.assertEqual(result.path.read_text(encoding="utf-8"), "<p>合成纪要</p>")

    async def test_partial_report_and_unspecified_recipient_skip_delivery(self):
        for goal, complete in ((SEND, False), (MEETING + "，最后用微信发送", True)):
            with self.subTest(goal=goal, complete=complete):
                self.record.return_value = self.report(complete)
                self.assertIn("已保存", await self.submit(goal))
                self.send.assert_not_awaited()

    async def test_observation_disabled_blocks_both_capture_services(self):
        self.session.configure(Preferences(watch=False, motion=False))
        with patch("skydive.video_tasks.run_video") as video:
            for text in (SEND, "分析当前窗口的视频"):
                self.assertIn("关闭", await self.submit(text, mode="error"))
            video.assert_not_awaited()
        self.record.assert_not_awaited()
        self.send.assert_not_awaited()
        self.assertFalse(self.requests)

    async def test_video_sends_only_selected_frames_and_omits_local_filename(self):
        source = self.folder / "private-name.mp4"
        frames = [Sample(0.5, b"frame1"), Sample(2, b"frame2")]
        self.replies.append({"summary": "会议页面出现了图表"})
        with patch("skydive.video.select_frames", return_value=frames) as select:
            result = await self.submit(f"帮我分析视频 {source}")
        self.assertEqual(result, "会议页面出现了图表")
        self.assertEqual(select.call_args.args[0], str(source))
        (request,) = self.requests
        payload = json.loads(request.content)["messages"][-1]["content"]
        self.assertNotIn(b"private-name", request.content)
        self.assertEqual(json.loads(payload[0]["text"])["时间秒"], [0.5, 2])
        self.assertEqual([item["type"] for item in payload[1:]], ["image_url", "image_url"])
        self.assertFalse(self.session.memory.turns)

    async def test_blender_followup_reuses_bound_scene_and_recent_edit(self):
        async def launch(app, *, creative, present):
            self.focus.return_value = 55
            creative.bind("blender", 55, (123, "test"))
            return windows.Window(55, app)

        self.launch.side_effect = launch
        self.inspect.side_effect = [
            {"app": "blender", "objects": []},
            {"app": "blender", "objects": [{"id": "wall"}]},
        ]
        self.apply.side_effect = ["已加入墙面", "已加入屋顶"]
        for name in ("wall", "roof"):
            self.replies.append(
                {
                    "action": "creative",
                    "app": "blender",
                    "message": "更新模型",
                    "objects": [{"id": name, "shape": "box"}],
                }
            )
        first = "打开 Blender，然后新建一面墙"
        self.assertEqual(await self.submit(first), "已加入墙面")
        self.assertEqual(await self.submit("再加个屋顶"), "已加入屋顶")
        self.launch.assert_awaited_once_with(
            "Blender", creative=self.session.creative, present=True
        )
        self.assertEqual(self.inspect.await_args_list, [call(hwnd=55), call(hwnd=55)])
        applied = self.apply.await_args_list
        self.assertEqual([c.args[0].objects[0]["id"] for c in applied], ["wall", "roof"])
        self.assertTrue(all(c.kwargs["hwnd"] == 55 for c in applied))
        content = json.loads(self.requests[1].content)["messages"][-1]["content"]
        payload = json.loads(content)
        self.assertEqual(payload["已绑定的应用和场景"]["objects"], [{"id": "wall"}])
        self.assertEqual(payload["最近修改"][-1]["口述"], first)
        self.assertEqual(payload["最近修改"][-1]["结果"], "已加入墙面")
