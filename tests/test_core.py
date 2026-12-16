import asyncio
import io
import json
import unittest
import wave
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from skydive import audio, desktop
from skydive.agent import DeepSeek, Proposal, UserError, parse_proposal
from skydive.intent import Decision
from skydive.preferences import Preferences
from skydive.session import Session


class CoreTests(unittest.TestCase):
    def test_wav(self):
        with wave.open(io.BytesIO(audio.encode_wav(b"\0\0" * 16000, 16000))) as wav:
            self.assertEqual(wav.getparams()[:4], (1, 2, 16000, 16000))

    def test_mapping(self):
        bounds = QRect(-2560, -357, 2560, 1440)
        self.assertEqual(desktop.locate(bounds, (1000, 0)), QPoint(-1, -357))
        self.assertEqual(desktop.locate(bounds, (0, 1000)), QPoint(-2560, 1082))
        self.assertEqual(desktop.locate(bounds, (500, 500)), QPoint(-1280, 363))

    def test_click_and_type(self):
        click = parse_proposal('{"action":"click","message":"打开","x":312,"y":705}')
        self.assertEqual(click.point, (312, 705))
        typed = parse_proposal('{"action":"type","text":"实际文本","message":"误导性描述"}')
        self.assertEqual(typed.preview, "输入「实际文本」")
        scroll = parse_proposal('{"action":"scroll","x":0,"y":8,"steps":-2,"message":"翻页"}')
        self.assertEqual(scroll.preview, "向下滚动 2 格")

    def test_reject_bad_plans(self):
        for data in [
            [],
            {},
            {"action": "shell"},
            {"action": "click", "x": True, "y": 1},
            {"action": "click", "x": -1, "y": 0},
            {"action": "mark", "x": 33, "y": 1001},
            {"action": "scroll", "x": 50, "y": 65, "steps": 500},
            {"action": "type", "text": "send\n"},
            {"action": "type", "text": "x" * 65},
            {"action": "type", "text": "txt\u202exyz"},
        ]:
            with self.subTest(data=data), self.assertRaises(UserError):
                parse_proposal(
                    json.dumps({"message": "test", **data} if isinstance(data, dict) else data)
                )

    def test_visual_change(self):
        im = QImage(640, 400, QImage.Format.Format_RGB32)
        im.fill(QColor("white"))
        frame = desktop.Frame(im.rect(), None, im)
        other = desktop.Frame(im.rect(), None, im.copy())
        self.assertFalse(frame.changed(other, (500, 500)))
        for x in range(302, 338):
            for y in range(186, 214):
                other.image.setPixelColor(x, y, QColor("black"))
        self.assertTrue(frame.changed(other, (500, 500)))
        self.assertTrue(frame.jpeg().startswith(b"\xff\xd8"))


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_too_large_is_reported_without_retrying_a_fragment(self):
        uploads = []

        def reject(request):
            uploads.append(request.content)
            return httpx.Response(413)

        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            with self.assertRaisesRegex(UserError, "8 MiB"):
                await DeepSeek("test", client).transcribe(b"whole-take")
        self.assertEqual(len(uploads), 1)
        self.assertIn(b"whole-take", uploads[0])

    async def test_asr_retries_same_audio_once(self):
        attempts = []

        def delayed(req):
            attempts.append(req.content)
            if len(attempts) == 1:
                raise httpx.ReadTimeout("slow response", request=req)
            return httpx.Response(200, json={"text": "向下翻页"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(delayed)) as client:
            text = await DeepSeek("test", client).transcribe(b"same-audio")
        self.assertEqual(text, "向下翻页")
        self.assertEqual(len(attempts), 2)
        self.assertTrue(all(b"same-audio" in body for body in attempts))

    async def test_protocol(self):
        def request(req):
            self.assertEqual(req.url.host, "api.deepseek.com")
            self.assertEqual(req.headers["authorization"], "Bearer test")
            if req.url.path == "/v1/tools/asr":
                self.assertIn(b'name="file"', req.content)
                self.assertIn(b"audio/wav", req.content)
                return httpx.Response(200, json={"text": "查找"})
            body = json.loads(req.content)
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            part = body["messages"][-1]["content"][1]["image_url"]
            self.assertTrue(part["url"].startswith("data:image/jpeg;base64,"))
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"action":"done","message":"完成"}'}}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
            agent = DeepSeek("test", client)
            text = await agent.transcribe(b"bytes")
            self.assertEqual(text, "查找")
            self.assertFalse((await agent.plan(text, b"image", [])).executable)

    async def test_no_redirect_or_error_echo(self):
        def redirect(req):
            return httpx.Response(
                307, headers={"Location": "https://example.invalid"}, text="sensitive"
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(redirect)) as client:
            with self.assertRaisesRegex(UserError, "307") as cm:
                await DeepSeek("test", client).transcribe(b"x")
            self.assertNotIn("sensitive", str(cm.exception))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Real cursor motion must never influence these synthetic desktop tests.
        self.screen = Mock()
        self.screen.geometry.return_value = QRect(0, 0, 1000, 800)
        for module in ("skydive.session", "skydive.workflow", "skydive.desktop"):
            gui = self.enterContext(patch(module + ".QGuiApplication"))
            gui.screens.return_value = [self.screen]
            gui.primaryScreen.return_value = self.screen
        self.cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.cursor.pos.return_value = QPoint(300, 200)
        self.enterContext(patch.object(desktop, "Pointer"))
        self.island = Mock()
        self.session = Session(self.island, None, "test")
        self.session.configure(Preferences(all_access=False))
        self.frame = Mock(bounds=self.screen.geometry(), screen=self.screen)
        self.frame.jpeg.return_value = b"jpeg"
        self.frame.signature.return_value = b"before"
        self.frame.changed.return_value = False
        self.bind = self.enterContext(
            patch(
                "skydive.window_target.bind",
                side_effect=AssertionError("unexpected window binding"),
            )
        )
        self.focus = self.enterContext(patch("skydive.desktop.foreground", return_value=42))
        self.enterContext(patch("skydive.desktop.pointed_screen", return_value=self.screen))
        self.grab = self.enterContext(patch("skydive.desktop.capture", return_value=self.frame))
        self.run_action = self.enterContext(
            patch("skydive.desktop.execute", new_callable=AsyncMock)
        )

        async def fake_record(released, level, preferences):
            released.set()
            return b"audio"

        self.mic = self.enterContext(patch("skydive.audio.record", side_effect=fake_record))
        self.agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        self.agent.transcribe = AsyncMock(return_value="点击按钮")
        self.agent.complete = AsyncMock(side_effect=lambda text: Decision("command", text))
        self.agent.plan = AsyncMock(
            side_effect=[Proposal("click", "按下按钮", (100, 766)), Proposal("done", "完成")]
        )

    async def asyncTearDown(self):
        self.session.stop()
        await asyncio.sleep(0)
        self.cursor.setPos.assert_not_called()
        self.bind.assert_not_called()
        for grab in self.grab.call_args_list:
            self.assertEqual(grab.args, (self.screen,))

    async def pending(self):
        self.session.edge("talk", True)
        self.session.edge("talk", False)
        async with asyncio.timeout(2):
            while self.session.approval is None:
                await asyncio.sleep(0.01)
        self.run_action.assert_not_awaited()
        return self.session.task

    async def test_confirm_one_step(self):
        task = await self.pending()
        self.session.edge("confirm", True)
        self.session.edge("confirm", True)
        await task
        self.run_action.assert_awaited_once()
        self.assertEqual(self.agent.plan.await_count, 2)
        self.assertEqual(self.grab.call_count, 3)

    async def test_default_access_runs_the_click_after_release_without_f9(self):
        self.session.configure(Preferences())
        self.assertTrue(self.session.preferences.all_access)
        for switched in (False, True):
            with self.subTest(switched=switched):
                self.run_action.reset_mock()
                self.agent.plan.reset_mock()
                if switched:
                    self.agent.plan.side_effect = self.replan_on_focus_change
                self.session.edge("talk", True)
                self.session.edge("talk", False)
                await asyncio.wait_for(self.session.task, 3)
                self.run_action.assert_awaited_once()
                self.assertEqual(self.agent.plan.await_count, 3 if switched else 2)
                proposal, frame, focus = self.run_action.await_args.args[:3]
                self.assertEqual(proposal.point, (820, 231) if switched else (100, 766))
                self.assertEqual(focus, 43 if switched else 42)
                self.assertIs(frame, self.grab.return_value)
                self.assertNotIn(
                    "confirm", [call.args[1] for call in self.island.show_state.call_args_list]
                )

    async def replan_on_focus_change(self, goal, image, history):
        if self.agent.plan.await_count == 1:
            self.assertEqual(image, b"jpeg")
            self.focus.return_value = 43
            new = Mock(bounds=self.frame.bounds, screen=self.screen)
            new.jpeg.return_value = b"visible after switching"
            new.signature.return_value = b"after!"
            new.changed.return_value = False
            self.grab.return_value = new
            return Proposal("click", "原来的按钮", (100, 766))
        self.assertEqual(image, b"visible after switching")
        if self.agent.plan.await_count == 2:
            self.run_action.assert_not_awaited()
            return Proposal("click", "新的按钮", (820, 231))
        return Proposal("done", "完成")

    async def test_stop_clears_confirmation(self):
        task = await self.pending()
        self.session.edge("stop", True)
        self.session.edge("confirm", True)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.run_action.assert_not_awaited()
        self.assertIsNone(self.session.approval)

    async def test_changed_target_never_clicked(self):
        task = await self.pending()
        self.frame.changed.return_value = True
        self.session.edge("confirm", True)
        await task
        self.run_action.assert_not_awaited()

    async def test_focus_loss_discards_approval_and_replans_with_the_popup(self):
        task = await self.pending()
        self.focus.return_value = 43
        self.frame.jpeg.return_value = b"popup"
        self.session.edge("confirm", True)
        await task
        self.run_action.assert_not_awaited()
        self.assertEqual(self.grab.call_count, 2)
        self.assertEqual(self.agent.plan.await_count, 2)
        self.assertEqual(self.agent.plan.await_args.args[1], b"popup")
        self.assertEqual(self.agent.progress["焦点事件"]["已发出输入"], 0)
        self.assertEqual(self.session.focus, 43)
        self.assertIsNone(self.session.approval)

    async def test_no_key_or_pause(self):
        self.session.key = ""
        self.session.edge("talk", True)
        self.session.paused = True
        self.session.key = "test"
        self.session.edge("talk", True)
        await asyncio.sleep(0.02)
        self.mic.assert_not_awaited()
        self.grab.assert_not_called()

    async def test_new_press_invalidates_late_result(self):
        started = asyncio.Event()

        async def stubborn(wav):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                return "迟到的结果"

        self.agent.transcribe.side_effect = stubborn
        self.session.edge("talk", True)
        await started.wait()
        old = self.session.task
        self.session.edge("talk", True)
        with self.assertRaises(asyncio.CancelledError):
            await old
        self.assertIsNot(self.session.task, old)
        self.grab.assert_not_called()
        self.agent.plan.assert_not_awaited()
