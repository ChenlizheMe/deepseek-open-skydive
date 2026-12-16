"""Desktop tasks use visible pixels. Native exports retain their original target."""

import asyncio
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from skydive import desktop, screenshots
from skydive.agent import Proposal, UserError, parse_proposal
from skydive.composer import Composer
from skydive.intent import Decision
from skydive.island import Island
from skydive.preferences import Preferences
from skydive.session import Session


def synthetic_screen(test, bounds):
    screen = Mock()
    screen.geometry.return_value = bounds
    screen.availableGeometry.return_value = bounds
    for module in ("skydive.session", "skydive.workflow", "skydive.desktop", "skydive.island"):
        gui = test.enterContext(patch(module + ".QGuiApplication"))
        gui.screens.return_value = [screen]
        gui.primaryScreen.return_value = screen
    test.enterContext(patch.object(desktop, "pointed_screen", return_value=screen))
    return screen


class Commands(unittest.TestCase):
    def test_alt_w_repeat_and_release_do_not_start_or_finish_a_recording(self):
        for shortcut in desktop.HOTKEYS:
            with self.subTest(shortcut=shortcut):
                self.check_chord(shortcut)

    def check_chord(self, shortcut):
        chord = desktop.Chord()
        events = []

        def feed(name, down=True, enabled=True):
            return chord.accept(
                name, down, shortcut, enabled, False, False, lambda *event: events.append(event)
            )

        feed("Alt")
        self.assertTrue(feed("W"))
        self.assertTrue(feed("W"))
        feed("Alt", False)
        self.assertTrue(feed("W", False))
        self.assertFalse(feed("W"))
        feed("Alt")
        self.assertFalse(feed("W", enabled=False))
        self.assertEqual(events, [("compose", True)])

    def test_screenshot_preview_uses_validated_parameters(self):
        tool = {
            "action": "screenshot",
            "message": "无操作",
            "target": "window",
            "selector": "记事本",
            "destination": "both",
            "folder": "downloads",
        }
        proposal = parse_proposal(json.dumps(tool))
        self.assertTrue(proposal.executable)
        self.assertIn("记事本", proposal.preview)
        self.assertIn("下载", proposal.preview)
        self.assertIn("剪贴板", proposal.preview)
        self.assertNotIn("无操作", proposal.preview)
        for invalid in ({"filename": "../bad.png"}, {"destination": "url"}, {"selector": 0}):
            with self.assertRaises(UserError):
                parse_proposal(json.dumps(tool | invalid))


class TextIsland(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = synthetic_screen(self, QRect(0, 0, 1280, 800))
        self.island = Island()
        self.enterContext(patch.object(self.island, "setScreen"))
        self.session = Session(self.island, None, "test")
        self.session.configure(Preferences(motion=False))
        self.editor = Composer()
        self.editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.island.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.enterContext(patch("skydive.session.Composer", return_value=self.editor))
        self.foreground = self.enterContext(patch.object(desktop, "foreground", return_value=123))
        self.bind = self.enterContext(
            patch(
                "skydive.window_target.bind",
                side_effect=AssertionError("unexpected window binding"),
            )
        )
        self.cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.cursor.pos.return_value = QPoint(100, 100)
        self.enterContext(patch.object(desktop, "Pointer"))
        self.execute = self.enterContext(patch.object(desktop, "execute"))
        self.frame = self.enterContext(patch.object(desktop, "capture"))
        self.frame.return_value.bounds = self.screen.geometry()
        self.frame.return_value.screen = self.screen
        self.frame.return_value.signature.return_value = b"fixture"
        self.frame.return_value.jpeg.return_value = b"fixture"
        self.mic = self.enterContext(patch("skydive.audio.record"))
        self.agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        self.agent.transcribe = AsyncMock()
        self.agent.complete = AsyncMock(side_effect=lambda text: Decision("command", text))
        self.agent.plan = AsyncMock(return_value=Proposal("done", "完成"))
        self.take = self.enterContext(patch.object(screenshots, "take", return_value="已复制"))

    async def asyncTearDown(self):
        work = self.session.task
        self.session.close_composer()
        self.session.stop()
        if work:
            await asyncio.gather(work, return_exceptions=True)
        self.editor.close()
        self.island.close()
        self.bind.assert_not_called()
        self.cursor.setPos.assert_not_called()
        self.execute.assert_not_awaited()

    def open(self):
        self.session.edge("compose", True)
        self.app.processEvents()

    def send(self, text):
        self.editor.editor.setText(text)
        QTest.keyClick(self.editor.editor, Qt.Key.Key_Return)
        self.assertFalse(self.session.composing)
        return self.session.task

    async def test_editor_at_bottom_esc_and_toggle_leave_upper_alone(self):
        self.island.show_state(self.screen, "wait", "正在查看窗口")
        self.open()
        self.assertFalse(self.editor.grab().isNull())
        self.assertGreater(self.editor.y(), self.screen.availableGeometry().center().y())
        self.assertGreater(self.editor.width(), self.island.width())
        self.assertTrue(self.island.isVisible())
        self.assertFalse(self.editor.geometry().intersects(self.island.geometry()))
        self.editor.editor.setText("  ")
        QTest.keyClick(self.editor.editor, Qt.Key.Key_Return)
        self.assertTrue(self.session.composing)
        self.session.edge("stop", True)
        self.assertFalse(self.editor.isVisible())
        self.assertTrue(self.island.isVisible())
        self.open()
        self.assertFalse(self.editor.editor.text())
        self.session.edge("compose", True)
        self.assertFalse(self.editor.isVisible())
        self.assertTrue(self.island.isVisible())
        self.session.edge("stop", True)
        self.assertFalse(self.island.isVisible())

    async def test_enter_skips_audio_and_observes_original_display(self):
        self.open()
        self.assertIs(self.session.input_origin.screen, self.screen)
        self.assertEqual(self.session.input_origin.focus, 123)
        await self.send("  看一下  ")
        self.frame.assert_called_once_with(self.screen)
        self.agent.plan.assert_awaited_once_with("看一下", b"fixture", [])
        self.mic.assert_not_called()
        self.agent.transcribe.assert_not_called()
        self.assertFalse(self.session.pace.speaking)
        self.assertEqual(self.island.title, "完成")

    async def test_screenshot_keeps_origin_before_focus_change_without_key_or_planner(self):
        self.session.key = ""
        self.open()
        self.foreground.return_value = 456
        await self.send("把当前窗口截图放到剪贴板")
        self.assertEqual(self.take.await_args.kwargs["focus"], 123)
        self.assertEqual(self.take.await_args.args[0].target, "window")
        self.assertFalse(self.session.memory.turns)
        self.frame.assert_not_called()
        self.mic.assert_not_called()
        self.agent.plan.assert_not_called()
        self.agent.complete.assert_not_called()

    async def test_voice_export_uses_only_transcription_and_review(self):
        self.session.configure(Preferences(motion=False, all_access=False))

        async def record(released, *args):
            released.set()
            return b"wav"

        self.mic.side_effect = record
        self.agent.transcribe.return_value = "把第二块屏幕截图保存到桌面"
        self.session.edge("talk", True)
        job = self.session.task
        async with asyncio.timeout(1):
            while self.session.approval is None:
                await asyncio.sleep(0.01)
        self.assertIn("桌面", self.island.title)
        self.take.assert_not_called()
        self.session.edge("confirm", True)
        await job
        request = self.take.await_args.args[0]
        self.assertEqual((request.selector, request.folder), ("2", "desktop"))
        self.agent.transcribe.assert_awaited_once()
        self.agent.complete.assert_not_called()
        self.agent.plan.assert_not_called()
        self.frame.assert_not_called()

    async def test_no_foreground_does_not_prevent_explicit_screen_capture(self):
        self.foreground.return_value = None
        self.open()
        await self.send("把主屏截图复制到剪贴板")
        self.assertEqual(self.take.await_args.args[0].selector, "primary")
        self.frame.assert_not_called()

    async def test_typed_followup_queues_behind_active_command(self):
        started, finish = asyncio.Event(), asyncio.Event()
        goals = []

        async def execute(screen, focus, goal, agent):
            goals.append(goal)
            started.set()
            await finish.wait()
            return "完成", None

        with patch.object(self.session, "_perform", side_effect=execute):
            self.open()
            job = self.send("第一条")
            await asyncio.wait_for(started.wait(), 1)
            self.open()
            self.assertIs(job, self.send("第二条"))
            finish.set()
            await asyncio.wait_for(job, 1)
        self.assertEqual(goals, ["第一条", "第二条"])
        self.mic.assert_not_called()

    async def test_page_cannot_request_a_capture_without_user_intent(self):
        self.agent.plan.return_value = Proposal(
            "screenshot", "截图", screenshot=screenshots.ScreenshotRequest()
        )
        for words in ("这个窗口是什么", "不要截图", "如何截图", "Do not take a screenshot"):
            self.open()
            self.agent.plan.reset_mock()
            await asyncio.wait_for(self.send(words), 3)
            self.assertLessEqual(self.agent.plan.await_count, 3)
            self.take.assert_not_called()
        self.open()
        await self.send("整理好表格然后截图")
        self.take.assert_awaited_once()


class BoundTextTask(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    async def test_enter_after_alt_w_clicks_only_the_visible_checkbox_and_restores_cursor(self):
        bounds = QRect(-640, 0, 640, 400)
        screen = synthetic_screen(self, bounds)
        original, cover = 123, 456
        points = {original: (160, 200), cover: (725, 620)}
        checked = {original: False, cover: False}

        def render(window, selected):
            image = QImage(bounds.size(), QImage.Format.Format_RGB32)
            image.fill(QColor("#333333" if window == original else "#eeeeee"))
            target = desktop.locate(image.rect(), points[window])
            with QPainter(image) as painter:
                box = QRect(target.x() - 12, target.y() - 12, 24, 24)
                painter.fillRect(box, QColor("#00aa33" if selected else "#111111"))
            return desktop.Frame(bounds, screen, image)

        foreground = self.enterContext(patch.object(desktop, "foreground", return_value=original))
        bind = self.enterContext(
            patch(
                "skydive.window_target.bind",
                side_effect=AssertionError("unexpected window binding"),
            )
        )

        def capture(display):
            self.assertIs(display, screen)
            active = foreground.return_value
            return render(active, checked[active])

        grab = self.enterContext(patch.object(desktop, "capture", side_effect=capture))
        pointer = self.enterContext(patch.object(desktop, "Pointer")).return_value
        cursor = self.enterContext(patch.object(desktop, "QCursor"))
        start = QPoint(-611, 49)
        cursor.pos.return_value = start

        def move(point):
            cursor.pos.return_value = QPoint(point)

        cursor.setPos.side_effect = move

        def click(button, count):
            active = foreground.return_value
            self.assertEqual((button, count), ("left", 1))
            self.assertTrue(pointer.pinned)
            self.assertEqual(cursor.pos(), desktop.locate(bounds, points[active]))
            checked[active] = True

        mouse = Mock()
        mouse.Button.left = "left"
        mouse.Controller.return_value.click.side_effect = click
        self.enterContext(patch.dict(sys.modules, {"pynput": SimpleNamespace(mouse=mouse)}))
        execute = self.enterContext(patch.object(desktop, "execute", wraps=desktop.execute))
        agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        agent.plan = AsyncMock(
            side_effect=[Proposal("click", "勾选", points[cover]), Proposal("done", "完成")]
        )
        session = Session(Mock(), None, "test")
        session.configure(Preferences(motion=False))
        widget = Composer()
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.enterContext(patch("skydive.session.Composer", return_value=widget))
        try:
            session.edge("compose", True)
            self.assertEqual(session.input_origin.focus, original)
            grab.assert_not_called()
            foreground.return_value = cover
            widget.editor.setText("点击复选框")
            widget.send.click()
            await asyncio.wait_for(session.task, 4)
            bind.assert_not_called()
            self.assertEqual(agent.plan.await_count, 2)
            self.assertEqual(agent.input_mode, "桌面前台")
            self.assertIn("完整显示器", agent.surface)
            images = [item.args[1] for item in agent.plan.await_args_list]
            self.assertEqual(images, [render(cover, False).jpeg(), render(cover, True).jpeg()])
            execute.assert_awaited_once()
            self.assertEqual(execute.await_args.args[2], cover)
            self.assertEqual(checked, {original: False, cover: True})
            destination = desktop.locate(bounds, points[cover])
            pointer.show_at.assert_any_call(destination)
            self.assertEqual(cursor.setPos.call_args_list, [call(destination), call(start)])
            self.assertEqual(cursor.pos(), start)
            self.assertFalse(pointer.pinned)

            # Moving the assistant's own marker must not borrow the physical cursor at all.
            cursor.setPos.reset_mock()
            pointer.show_at.reset_mock()
            marker = (320, 440)
            agent.plan.side_effect = [Proposal("move", "指向标题", marker)]
            session.submit_text("请把黑色助手指针移到当前窗口的标题")
            await asyncio.wait_for(session.task, 4)
            pointer.show_at.assert_any_call(desktop.locate(bounds, marker))
            cursor.setPos.assert_not_called()
            self.assertEqual(cursor.pos(), start)
            execute.assert_awaited_once()
            bind.assert_not_called()
        finally:
            session.close_composer()
            session.stop()
            widget.close()
