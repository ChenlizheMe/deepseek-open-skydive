"""The user window can cover the assistant's window without becoming its input target."""

import asyncio
import ctypes
import sys
import threading
import unittest
from ctypes import wintypes as win
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from skydive import desktop, window_target
from skydive.agent import Proposal, UserError
from skydive.control import Pace
from skydive.intent import Decision
from skydive.scripts import Program
from skydive.session import Session
from tests import test_native_controls as fixture


class WindowPair:
    """A pair of overlapping, nonactivating Win32 windows on a separate GUI thread."""

    def __init__(self):
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.pump, daemon=True)
        self.worker.start()
        if not self.ready.wait(3):
            self.stop.set()
            raise RuntimeError("Window test fixture did not start")

    def pump(self):
        factory = fixture.NativeControlsTests()
        api = self.api = factory.api
        api.RedrawWindow.argtypes = (win.HWND, win.LPVOID, win.HANDLE, win.UINT)
        api.SetWindowTextW.argtypes = (win.HWND, win.LPCWSTR)
        api.PeekMessageW.argtypes = (
            ctypes.POINTER(win.MSG),
            win.HWND,
            win.UINT,
            win.UINT,
            win.UINT,
        )
        api.DispatchMessageW.argtypes = (ctypes.POINTER(win.MSG),)

        def build(title, x):
            root = factory.create_window(
                "Static",
                fixture.WS_POPUP,
                -24000,
                -24000,
                400,
                240,
                extended=fixture.WS_EX_TOOLWINDOW | fixture.WS_EX_NOACTIVATE,
            )
            button = factory.create_window(
                "Button",
                fixture.WS_CHILD | fixture.WS_VISIBLE | fixture.BS_AUTOCHECKBOX,
                x,
                28,
                140,
                40,
                root,
            )
            api.SetWindowTextW(button, title)
            api.ShowWindow(root, fixture.SW_SHOWNOACTIVATE)
            # Showing the root queues the checkbox's first paint separately.
            # Paint the entire control tree before a capture can observe it.
            invalidate, all_children, update_now = 0x0001, 0x0080, 0x0100
            api.RedrawWindow(root, None, None, invalidate | all_children | update_now)
            return root, button

        self.target, self.first = build("Assistant", 20)
        self.cover, self.second = build("Other", 215)
        message = win.MSG()
        try:
            while not self.stop.wait(0.003):
                while api.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    api.TranslateMessage(ctypes.byref(message))
                    api.DispatchMessageW(ctypes.byref(message))
                if not self.ready.is_set():
                    ctypes.windll.dwmapi.DwmFlush()
                    self.ready.set()
        finally:
            api.DestroyWindow(self.cover)
            api.DestroyWindow(self.target)

    def close(self):
        self.stop.set()
        self.worker.join(1)

    def result(self):
        return tuple(
            self.api.SendMessageW(button, fixture.BM_GETCHECK, 0, 0)
            for button in (self.first, self.second)
        )


@unittest.skipUnless(sys.platform == "win32", "Win32 window capture")
class WindowTargetTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        fixture.NativeControlsTests.setUpClass()

    def setUp(self):
        self.windows = WindowPair()
        self.addCleanup(self.windows.close)
        self.enterContext(
            patch.object(QCursor, "setPos", side_effect=AssertionError("physical pointer moved"))
        )
        self.enterContext(
            patch.object(desktop, "execute", side_effect=AssertionError("global input attempted"))
        )
        self.enterContext(
            patch.object(
                desktop, "capture", side_effect=AssertionError("desktop capture attempted")
            )
        )
        self.enterContext(
            patch("skydive.windows.activate", side_effect=AssertionError("focus requested"))
        )
        self.pointer = desktop.PointerState()
        self.bound = window_target.bind(self.windows.target, self.pointer)
        self.addCleanup(self.bound.release)

    async def test_occluded_client_has_its_own_pixels_and_receives_the_only_click(self):
        other = window_target.bind(self.windows.cover, desktop.PointerState())
        self.addCleanup(other.release)
        before = await self.bound.capture()
        cover = await other.capture()
        self.assertEqual(before.image.width(), 400)
        self.assertEqual(before.image.height(), 240)
        self.assertNotEqual(before.jpeg(), cover.jpeg())
        self.assertEqual(self.windows.result(), (0, 0))
        await self.bound.execute(Proposal("click", "check", (160, 200)), Mock(), Pace())
        after = await self.bound.capture()
        self.assertEqual(self.windows.result(), (1, 0))
        self.assertNotEqual(before.jpeg(), after.jpeg())
        self.assertEqual(cover.jpeg(), (await other.capture()).jpeg())
        self.assertIsNone(self.bound.overlay)
        self.assertEqual(window_target.bind(self.windows.target, self.pointer).position, (160, 200))
        self.assertEqual(window_target.bind(self.windows.cover, self.pointer).position, (500, 500))
        self.assertNotIn(
            self.windows.api.GetForegroundWindow(), (self.windows.target, self.windows.cover)
        )

    async def test_voice_observes_visible_desktop_after_user_switch_during_transcription(self):
        session = Session(Mock(), None, "test")
        foreground = self.enterContext(
            patch.object(desktop, "foreground", return_value=self.windows.target)
        )
        # Only the foreground window changes during the simulated recording.
        screen = Mock()
        screen.name.return_value = "Synthetic display"
        screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        screen.availableGeometry.return_value = QRect(0, 0, 1920, 1032)
        self.enterContext(patch.object(desktop, "pointed_screen", return_value=screen))
        for module in ("skydive.workflow", "skydive.session"):
            gui = self.enterContext(patch(module + ".QGuiApplication", wraps=QApplication))
            gui.screens.return_value = [screen]
            gui.primaryScreen.return_value = screen
        frame = Mock(bounds=screen.geometry(), screen=screen)
        frame.changed.return_value = False
        frame.jpeg.return_value = b"entire desktop"
        grab = self.enterContext(patch.object(desktop, "capture", return_value=frame))
        execute = self.enterContext(patch.object(desktop, "execute"))
        bind = self.enterContext(patch.object(window_target, "bind"))
        self.enterContext(patch.object(desktop, "Pointer"))
        agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        agent.transcribe = AsyncMock(return_value="点击复选框")
        agent.complete = AsyncMock(return_value=Decision("command", "点击复选框"))
        agent.plan = AsyncMock(
            side_effect=[Proposal("click", "check", (160, 200)), Proposal("done", "完成")]
        )

        async def record(released, level, prefs):
            foreground.return_value = self.windows.cover
            released.set()
            return b"recorded"

        self.enterContext(patch("skydive.audio.record", side_effect=record))
        try:
            session.edge("talk", True)
            await asyncio.wait_for(session.task, 4)
            self.assertEqual(session.focus, self.windows.cover, session.island.show_state.call_args)
            self.assertEqual(agent.plan.await_count, 2)
            self.assertEqual(grab.call_count, 3)
            bind.assert_not_called()
            execute.assert_awaited_once()
            self.assertEqual(execute.await_args.args[2], self.windows.cover)
            self.assertEqual(self.windows.result(), (0, 0))
        finally:
            session.stop()

    async def test_target_closes_without_redirecting_input(self):
        await self.bound.capture()
        self.windows.close()
        with self.assertRaises(UserError):
            await self.bound.execute(Proposal("click", "check", (160, 200)), Mock(), Pace())

    async def test_cancel_releases_only_the_bound_window(self):
        await self.bound.capture()
        program = Program.parse("move_to(160,200)\nmouse_down('left')\nsleep(5)", 6)
        job = asyncio.create_task(
            self.bound.execute(Proposal("script", "hold", program=program), Mock(), Pace())
        )
        try:
            async with asyncio.timeout(2):
                while not self.bound.inputs.held:
                    if job.done():
                        await job
                    await asyncio.sleep(0.02)
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        self.assertEqual(self.bound.inputs.held, set())
        self.assertFalse(self.pointer.held)
        self.assertEqual(self.windows.result()[1], 0)
