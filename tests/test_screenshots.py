"""Synthetic frames and our own offscreen windows. Never read the desktop or clipboard."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QRect, QStandardPaths
from PySide6.QtGui import QImage

from skydive import desktop, screenshots, window_target, windows
from skydive.agent import UserError
from skydive.screenshots import ScreenshotRequest, local_request, take


class RequestTests(unittest.TestCase):
    def test_local_commands(self):
        cases = {
            "把当前窗口截图放到剪贴板": ScreenshotRequest("window"),
            "截下第二块屏幕，保存到桌面": ScreenshotRequest("screen", "2", "file", "desktop"),
            "请帮我截个图。": ScreenshotRequest(),
            "诶，帮我截个图": ScreenshotRequest(),
            "嘿，把当前窗口截图放到剪贴板": ScreenshotRequest("window"),
            "请问，帮我截个图": ScreenshotRequest(),
            "截图": ScreenshotRequest(),
            "截图到桌面": ScreenshotRequest(destination="file", folder="desktop"),
            "截屏保存为PNG": ScreenshotRequest(destination="file"),
            "截取一下屏幕": ScreenshotRequest(),
            "给我截一下当前窗口吧": ScreenshotRequest("window"),
            "请截取当前窗口的屏幕截图": ScreenshotRequest("window"),
            "截取主屏幕截图": ScreenshotRequest("screen", "primary"),
            "将副屏截图存到图片文件夹": ScreenshotRequest("screen", "secondary", "file"),
            "截下左边的屏幕": ScreenshotRequest("screen", "left"),
            "截右屏并拷贝到剪切板": ScreenshotRequest("screen", "right"),
            "截取“工作记录”窗口": ScreenshotRequest("window", "工作记录"),
            "把「画图」窗口截图": ScreenshotRequest("window", "画图"),
            "截下 DELL U27 显示器": ScreenshotRequest("screen", "DELL U27"),
            "截屏并保存到下载，命名为年报": ScreenshotRequest(
                "screen", "current", "file", "downloads", "年报"
            ),
            "截下第三块屏幕，保存到桌面并复制到剪贴板": ScreenshotRequest(
                "screen", "3", "both", "desktop"
            ),
            "主屏截图放入剪贴板，同时保存": ScreenshotRequest("screen", "primary", "both"),
            "Take a screenshot of the current window and copy it to the clipboard": ScreenshotRequest(
                "window"
            ),
            "Screenshot the second screen and save it to Desktop": ScreenshotRequest(
                "screen", "2", "file", "desktop"
            ),
        }
        for command, expected in cases.items():
            with self.subTest(command):
                self.assertEqual(local_request(command), expected)

    def test_negative_questions_conversation_and_partial_commands(self):
        for text in (
            "不要截屏",
            "别给我窗口截图",
            "如果我说截图",
            "怎样截屏",
            "什么是窗口截图",
            "截屏吗？",
            "你能帮我截图",
            "截图后发给他",
            "先截屏，再删除原图",
            "把屏幕截图发给朋友",
            "截取当前窗口，并把文字复制到剪贴板",
            "看看我的窗口截图",
            "请分析这张窗口截图",
            "这是我昨天的屏幕截图",
            "截图保存到桌面或者下载",
            "截图保存到",
            "请解释这个窗口截图",
            "截图保存到桌面并保存到下载",
            "把图片保存到下载",
            "截图后不要保存",
            "截第0块屏幕",
            "Do not take a screenshot",
            "What is a screenshot?",
            "screenshot the current window and send it",
        ):
            with self.subTest(text):
                self.assertIsNone(local_request(text))

    def test_model_arguments_and_truthful_preview(self):
        request = ScreenshotRequest.parse(
            {
                "action": "screenshot",
                "message": "只查看",
                "target": "screen",
                "selector": 2,
                "destination": "both",
                "folder": "downloads",
                "filename": "方案？.PNG",
            }
        )
        self.assertEqual(request, ScreenshotRequest("screen", "2", "both", "downloads", "方案_"))
        self.assertIn("第 2 块屏幕", request.preview)
        self.assertIn("下载 / 方案_.png", request.preview)
        self.assertIn("剪贴板", request.preview)
        self.assertNotIn("只查看", request.preview)
        self.assertEqual(ScreenshotRequest.parse({"folder": "desktop"}).destination, "file")
        self.assertEqual(ScreenshotRequest(filename="con.PNG").filename, "_con")
        self.assertEqual(ScreenshotRequest(filename="LPT1.log").filename, "_LPT1.log")

    def test_invalid_requests_are_rejected_before_any_side_effect(self):
        for args in (
            {"target": "everything"},
            {"selector": False},
            {"selector": "  "},
            {"selector": -2},
            {"selector": "0"},
            {"selector": "a\nb"},
            {"selector": "sk-" + "x" * 25},
            {"destination": "email"},
            {"folder": "../Desktop"},
            {"filename": r"..\escape.png"},
            {"filename": "．．／escape"},
            {"filename": r"C:\target.png"},
            {"filename": "C:target.png"},
            {"filename": "..."},
            {"filename": "\0bad.png"},
            {"filename": "malicious\u202e.png"},
            {"path": "other.png"},
            {"selector": []},
            {"folder": None},
        ):
            with self.subTest(args):
                self.assertRaises(ValueError, ScreenshotRequest.parse, args)


def monitor(name, x, image):
    screen = Mock()
    screen.name.return_value = name
    screen.geometry.return_value = QRect(x, -8, 64, 48)
    pixmap = screen.grabWindow.return_value
    pixmap.isNull.return_value = False
    pixmap.toImage.side_effect = lambda: image.copy()
    return screen


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = self.enterContext(patch.object(screenshots, "QStandardPaths"))
        self.paths.writableLocation.return_value = str(self.folder)
        self.qt = self.enterContext(patch.object(screenshots, "QGuiApplication"))
        self.enterContext(patch.object(desktop, "QGuiApplication", self.qt))
        self.clipboard = self.qt.clipboard.return_value
        self.image = QImage(128, 96, QImage.Format.Format_RGB32)
        self.image.fill(0xFF0066BB)
        self.image.setPixel(127, 95, 0xFF123456)
        self.image.setDevicePixelRatio(2)
        self.primary = monitor("Panel", 0, self.image)
        self.left = monitor("Panel 2", -64, self.image)
        self.right = monitor("External", 64, self.image)
        self.qt.screens.return_value = [self.primary, self.left]
        self.qt.primaryScreen.return_value = self.primary
        self.target = Mock()
        self.target.capture = AsyncMock(return_value=SimpleNamespace(image=self.image))
        self.bind = self.enterContext(patch.object(window_target, "bind", return_value=self.target))
        self.windows = self.enterContext(patch.object(windows, "windows", return_value=[]))

    async def test_multiscreen_resolution_uses_monitor_local_pixels(self):
        for selector, expected in (
            ("current", self.left),
            ("primary", self.primary),
            ("secondary", self.left),
            ("left", self.left),
            ("right", self.primary),
            ("2", self.left),
            ("panel", self.primary),
            ("EL 2", self.left),
        ):
            with self.subTest(selector):
                self.primary.grabWindow.reset_mock()
                self.left.grabWindow.reset_mock()
                self.clipboard.reset_mock()
                result = await take(ScreenshotRequest(selector=selector), screen=self.left, focus=1)
                self.assertIn("剪贴板", result)
                expected.grabWindow.assert_called_once_with(0)
                other = self.primary if expected is self.left else self.left
                other.grabWindow.assert_not_called()
                self.clipboard.setImage.assert_called_once()
                copied = self.clipboard.setImage.call_args.args[0]
                self.assertEqual(copied.devicePixelRatio(), 1)
                self.assertEqual(copied.size(), self.image.size())
                self.assertEqual(copied.pixel(127, 95), 0xFF123456)
                self.paths.writableLocation.assert_not_called()

    async def test_disconnected_or_ambiguous_monitor_does_not_fall_back(self):
        self.qt.screens.return_value = [self.primary, self.left, self.right]
        for selector in ("secondary", "pan", "4", "missing", "current"):
            with self.subTest(selector), self.assertRaises(UserError):
                await take(ScreenshotRequest(selector=selector), screen=None, focus=None)
        self.qt.screens.return_value = [self.primary]
        with self.assertRaises(UserError):
            await take(ScreenshotRequest(selector="left"), screen=self.primary, focus=None)
        for screen in (self.primary, self.left, self.right):
            screen.grabWindow.assert_not_called()
        self.qt.clipboard.assert_not_called()

    async def test_hidden_before_capture_and_no_copy_on_failure(self):
        self.primary.grabWindow.return_value.isNull.return_value = True
        hide = Mock()
        self.primary.grabWindow.side_effect = lambda _: (
            hide.assert_called_once_with() or self.primary.grabWindow.return_value
        )
        with self.assertRaisesRegex(UserError, "录屏权限"):
            await take(ScreenshotRequest(), screen=self.primary, focus=None, hide=hide)
        self.primary.grabWindow.assert_called_once()
        self.qt.clipboard.assert_not_called()

    async def test_named_window_uses_native_client_not_desktop_pixels(self):
        self.windows.return_value = [windows.Window(17, "Report"), windows.Window(18, "Report 2")]
        with patch.object(screenshots.sys, "platform", "win32"):
            await take(ScreenshotRequest("window", "report"), screen=self.primary, focus=28)
        self.assertEqual(self.bind.call_args.args[0], 17)
        self.target.capture.assert_awaited_once()
        self.clipboard.setImage.assert_called_once_with(self.image)
        self.primary.grabWindow.assert_not_called()

    async def test_current_window_keeps_original_binding(self):
        with patch.object(screenshots.sys, "platform", "win32"):
            await take(ScreenshotRequest("window"), screen=None, focus=28)
            self.assertEqual(self.bind.call_args.args[0], 28)
            await take(ScreenshotRequest("window"), screen=None, focus=99, window=self.target)
            self.bind.assert_called_once()
            self.assertEqual(self.target.capture.await_count, 2)
        self.windows.assert_not_called()

    async def test_unsupported_ambiguous_or_blocked_window_never_copies_the_screen(self):
        self.windows.return_value = [windows.Window(1, "Report 1"), windows.Window(2, "Report 2")]
        with (
            patch.object(screenshots.sys, "platform", "linux"),
            self.assertRaisesRegex(UserError, "Windows"),
        ):
            await take(ScreenshotRequest("window"), screen=self.primary, focus=5)
        with patch.object(screenshots.sys, "platform", "win32"):
            with self.assertRaisesRegex(UserError, "多个窗口"):
                await take(ScreenshotRequest("window", "report"), screen=self.primary, focus=5)
            self.bind.assert_not_called()
            self.target.capture.side_effect = UserError("已最小化")
            with self.assertRaisesRegex(UserError, "已最小化"):
                await take(ScreenshotRequest("window"), screen=self.primary, focus=5)
        self.primary.grabWindow.assert_not_called()
        self.qt.clipboard.assert_not_called()

    async def test_non_destructive_png_and_both_destinations(self):
        output = self.folder / "Open Skydive"
        output.mkdir()
        existing = output / "实验.png"
        existing.write_bytes(b"keep me")
        request = ScreenshotRequest(destination="both", filename="实验.png")
        result = await take(request, screen=self.primary, focus=None)
        self.paths.writableLocation.assert_called_once_with(QStandardPaths.PicturesLocation)
        self.assertEqual(existing.read_bytes(), b"keep me")
        written = output / "实验 (2).png"
        self.assertIn(str(written), result)
        self.assertIn("剪贴板", result)
        self.assertEqual(written.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        loaded = QImage(str(written))
        self.assertEqual(loaded.size(), self.image.size())
        self.assertEqual(loaded.pixel(127, 95), 0xFF123456)
        self.clipboard.setImage.assert_called_once()

    async def test_file_only_targets_system_locations(self):
        for folder, location in (
            ("desktop", QStandardPaths.DesktopLocation),
            ("downloads", QStandardPaths.DownloadLocation),
        ):
            request = ScreenshotRequest(destination="file", folder=folder)
            await take(request, screen=self.primary, focus=None)
            self.paths.writableLocation.assert_called_with(location)
        self.assertEqual(len(list(self.folder.glob("*.png"))), 2)
        self.qt.clipboard.assert_not_called()

    async def test_save_failure_is_not_reported_as_success(self):
        self.paths.writableLocation.return_value = ""
        request = ScreenshotRequest(destination="both")
        with self.assertRaisesRegex(UserError, "保存失败"):
            await take(request, screen=self.primary, focus=None)
        self.qt.clipboard.assert_not_called()

    async def test_copy_error_reports_already_saved_file(self):
        self.clipboard.setImage.side_effect = RuntimeError
        request = ScreenshotRequest(destination="both", folder="desktop", filename="result")
        with self.assertRaisesRegex(UserError, r"result\.png.*无法复制"):
            await take(request, screen=self.primary, focus=None)
        self.assertTrue((self.folder / "result.png").is_file())

    async def test_silent_windows_clipboard_failure_without_reading_or_retrying(self):
        self.clipboard.ownsClipboard.return_value = False
        with (
            patch.object(screenshots.sys, "platform", "win32"),
            self.assertRaisesRegex(UserError, "无法复制到剪贴板"),
        ):
            await take(ScreenshotRequest(), screen=self.primary, focus=None)
        self.clipboard.setImage.assert_called_once()
        self.clipboard.ownsClipboard.assert_called_once()
        self.clipboard.image.assert_not_called()
        self.clipboard.mimeData.assert_not_called()

    async def test_cancel_before_capture_or_commit_has_no_side_effects(self):
        request = ScreenshotRequest(destination="both")
        task = asyncio.create_task(take(request, screen=self.primary, focus=None, hide=Mock()))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.primary.grabWindow.assert_not_called()
        with (
            patch.object(screenshots.asyncio, "to_thread", side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            await take(request, screen=self.primary, focus=None)
        self.primary.grabWindow.assert_called_once()
        self.qt.clipboard.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])


@unittest.skipUnless(sys.platform == "win32", "Win32 client capture")
class NativeScreenshotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from tests.test_native_controls import NativeControlsTests
        from tests.test_window_target import WindowPair

        NativeControlsTests.setUpClass()
        self.pair = WindowPair()
        self.addCleanup(self.pair.close)

    async def test_save_only_our_occluded_test_window_to_temporary_png(self):
        pair = self.pair
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths = self.enterContext(patch.object(screenshots, "QStandardPaths"))
        paths.writableLocation.return_value = str(folder)
        self.enterContext(
            patch.object(desktop, "capture", side_effect=AssertionError("desktop access"))
        )
        self.enterContext(
            patch.object(screenshots.QGuiApplication, "clipboard", side_effect=AssertionError)
        )
        self.enterContext(patch.object(windows, "activate", side_effect=AssertionError))
        bound = window_target.bind(pair.target, desktop.PointerState())
        self.addCleanup(bound.release)
        cover = window_target.bind(pair.cover, desktop.PointerState())
        self.addCleanup(cover.release)
        behind = (await bound.capture()).image
        front = (await cover.capture()).image
        self.assertNotEqual(behind, front)

        request = ScreenshotRequest("window", destination="file", filename="occluded")
        result = await take(request, screen=None, focus=pair.cover, window=bound)
        output = folder / "Open Skydive" / "occluded.png"
        self.assertIn(str(output), result)
        saved = QImage(str(output)).convertToFormat(behind.format())
        self.assertEqual((saved.width(), saved.height()), (400, 240))
        self.assertEqual(saved, behind)
        self.assertNotEqual(saved, front)
        self.assertNotIn(pair.api.GetForegroundWindow(), (pair.target, pair.cover))
