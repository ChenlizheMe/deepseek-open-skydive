"""Bound window input. Synthetic message traces plus real, off-screen Win32 controls."""

import ctypes
import sys
import unittest
from ctypes import wintypes as win
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QCursor

from skydive import window_input as target
from skydive.agent import UserError
from tests import test_native_controls as fixture


class Windows:
    """A 200x120 client area on a negative-coordinate display, with two children."""

    def __init__(self):
        self.pid = {10: 20, 11: 20, 12: 20}
        self.messages = []
        self.kind = "Canvas"
        self.focus = None
        self.enabled = True
        self.timeout = False

    def GetWindowThreadProcessId(self, window, out):
        out._obj.value = self.pid.get(window, 0)
        return 5

    def IsWindowVisible(self, window):
        return window in self.pid

    def IsWindowEnabled(self, window):
        return window == 10 or self.enabled

    def IsIconic(self, window):
        return False

    def IsChild(self, parent, window):
        return parent == 10 and window in (11, 12)

    def GetClientRect(self, window, out):
        out._obj.right = 200
        out._obj.bottom = 120
        return True

    def ClientToScreen(self, window, out):
        out._obj.x -= 600
        out._obj.y += 35
        return True

    def ScreenToClient(self, window, out):
        out._obj.x += 500 if window == 12 else 600
        out._obj.y -= 35
        return True

    def ChildWindowFromPointEx(self, window, point, flags):
        return (11 if point.x < 100 else 12) if window == 10 else window

    def GetGUIThreadInfo(self, thread, out):
        out._obj.focus = self.focus
        return True

    def GetClassNameW(self, window, out, size):
        out.value = self.kind
        return len(self.kind)

    def GetWindowLongW(self, window, field):
        return 0

    def GetParent(self, window):
        return 10

    def GetDlgCtrlID(self, window):
        return 8

    def MapVirtualKeyW(self, key, mode):
        return 7

    def PostMessageW(self, *args):
        self.messages.append(args)
        return True

    def SendMessageTimeoutW(self, window, event, keys, data, flags, timeout, out):
        self.messages.append((window, event, keys, data))
        return not self.timeout


class BoundInputTests(unittest.TestCase):
    def setUp(self):
        self.api = Windows()
        self.enterContext(patch.object(target, "_user32", return_value=self.api))
        self.window = target.WindowInput(10)

    def test_drag_stays_in_original_child_and_cleanup_uses_latest_coordinates(self):
        self.window.dispatch("mouse_down", "left", point=(140, 21))
        self.window.dispatch("move", point=(70, 10))
        self.assertEqual(self.window.held, {"left"})
        self.window.release_all()
        self.window.release_all()
        self.assertFalse(self.window.held)
        self.assertEqual(
            self.api.messages,
            [
                (12, 0x201, 1, 21 << 16 | 40),
                (12, 0x200, 1, 10 << 16 | (-30 & 0xFFFF)),
                (12, 0x202, 0, 10 << 16 | (-30 & 0xFFFF)),
            ],
        )

    def test_double_click_and_horizontal_vertical_scroll(self):
        self.window.dispatch("double_click", "right", point=(120, 40))
        self.window.dispatch("scroll", 2, -1, point=(120, 40))
        self.assertEqual(
            [msg[1] for msg in self.api.messages], [0x204, 0x205, 0x206, 0x205, 0x20E, 0x20A]
        )
        self.assertEqual(
            self.api.messages[-1], (12, 0x20A, (-120 & 0xFFFF) << 16, 75 << 16 | (-480 & 0xFFFF))
        )

    def test_multiple_buttons_release_independently(self):
        self.window.dispatch("mouse_down", "middle", point=(25, 10))
        self.window.dispatch("mouse_down", "left", point=(55, 10))
        self.window.dispatch("mouse_up", "middle", point=(110, 10))
        self.window.release_all()
        self.assertEqual([msg[2] for msg in self.api.messages], [16, 17, 1, 0])
        self.assertEqual({msg[0] for msg in self.api.messages}, {11})

    def test_keyboard_is_bound_to_the_clicked_child_and_accepts_unicode(self):
        self.window.dispatch("click", "left", point=(135, 80))
        self.api.focus = 999
        self.window.dispatch("press", "up", point=(5, 7))
        self.window.dispatch("type", "中文🌙", point=(5, 7))
        self.assertEqual({msg[0] for msg in self.api.messages}, {12})
        self.assertEqual(
            [msg[1] for msg in self.api.messages[2:]],
            [target.WM_KEYDOWN, target.WM_KEYUP] + [target.WM_CHAR] * 4,
        )
        units = b"".join(msg[2].to_bytes(2, "little") for msg in self.api.messages[-4:])
        self.assertEqual(units.decode("utf-16-le"), "中文🌙")

    def test_foreign_focus_does_not_receive_navigation(self):
        self.api.focus = 999
        self.window.dispatch("press", "home", point=(135, 80))
        self.assertEqual([msg[0] for msg in self.api.messages], [10, 10])
        self.api.focus = 11
        self.window.dispatch("press", "home", point=(135, 80))
        self.assertEqual([msg[0] for msg in self.api.messages[-2:]], [11, 11])

    def test_pid_change_or_recycled_child_never_receives_a_release(self):
        self.window.dispatch("mouse_down", "left", point=(35, 55))
        self.api.pid[11] = 99
        with self.assertRaises(UserError):
            self.window.dispatch("move", point=(123, 67))
        self.window.release_all()
        self.assertEqual(len(self.api.messages), 1)
        self.assertFalse(self.window.held)
        self.api.pid[10] = 101
        with self.assertRaises(UserError):
            self.window.check()

    def test_validation_rejects_bad_requests_before_delivery(self):
        for point in ((-1, 0), (200, 10), (11, 120), (4.5, 9), (1,), (True, 8)):
            with self.subTest(point=point), self.assertRaises(UserError):
                self.window.dispatch("click", "left", point=point)
        for args in (
            ("press", "unknown"),
            ("mouse_up", "left"),
            ("type", "\n"),
            ("scroll", 0, 111),
        ):
            with self.subTest(args=args), self.assertRaises(UserError):
                self.window.dispatch(*args, point=(150, 80))
        self.api.enabled = False
        self.window.dispatch("move", point=(9, 6))
        with self.assertRaises(UserError):
            self.window.dispatch("click", "left", point=(9, 6))
        self.assertFalse(self.api.messages)

    def test_timeout_does_not_replay_or_fall_back(self):
        self.api.kind = "Button"
        self.api.GetWindowLongW = lambda *_: 3
        self.api.timeout = True
        with self.assertRaises(UserError):
            self.window.dispatch("double_click", "left", point=(10, 10))
        self.assertEqual(self.api.messages, [(11, target.BM_GETCHECK, 0, 0)])


@unittest.skipUnless(sys.platform == "win32", "Win32 native controls only")
class NativeInputTests(unittest.TestCase):
    """Use the same nonactivating, transparent window as the native control tests."""

    @classmethod
    def setUpClass(cls):
        fixture.NativeControlsTests.setUpClass()

    def setUp(self):
        self.host = fixture.NativeControlsTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.api = self.host.api
        self.api.PeekMessageW.argtypes = (
            ctypes.POINTER(win.MSG),
            win.HWND,
            win.UINT,
            win.UINT,
            win.UINT,
        )
        self.api.DispatchMessageW.argtypes = (ctypes.POINTER(win.MSG),)
        self.window = target.WindowInput(self.host.root)
        self.addCleanup(self.window.release_all)
        # The user can move their cursor and switch apps throughout this test.
        # Guard against this backend calling a global input API directly.
        for method in (
            "SetCursorPos",
            "SendInput",
            "SetForegroundWindow",
            "SetActiveWindow",
            "SetFocus",
        ):
            self.enterContext(
                patch.object(self.window.api, method, side_effect=AssertionError(method))
            )
        self.enterContext(
            patch.object(QCursor, "setPos", side_effect=AssertionError("cursor warp"))
        )

    def assert_background(self):
        surface = self.window.api.GetParent(self.host.root)
        self.assertNotIn(self.api.GetForegroundWindow(), (surface, self.host.root))

    def pump(self, control, first, last):
        # Only drain targeted messages for a control owned by this fixture.
        message = win.MSG()
        while self.api.PeekMessageW(ctypes.byref(message), control, first, last, 1):
            self.api.DispatchMessageW(ctypes.byref(message))

    def test_background_button_selection_and_wheel(self):
        button = self.host.button
        listing = self.host.listbox
        send = self.api.SendMessageW
        for index in range(30):
            label = ctypes.create_unicode_buffer(str(index))
            self.assertEqual(send(listing, fixture.LB_ADDSTRING, 0, ctypes.addressof(label)), index)
        row_height = send(listing, 0x01A1, 0, 0)
        row_two = (16, 35 + row_height + row_height // 2)
        self.window.dispatch("click", "left", point=(17, 13))
        self.assertEqual(send(button, fixture.BM_GETCHECK, 0, 0), 1)
        self.window.dispatch("click", "left", point=row_two)
        self.assertEqual(send(listing, target.LB_GETCURSEL, 0, 0), 1)
        self.window.dispatch("scroll", 0, -2, point=row_two)
        self.pump(listing, target.WM_MOUSEWHEEL, target.WM_MOUSEWHEEL)
        self.assertGreater(send(listing, fixture.LB_GETTOPINDEX, 0, 0), 0)
        self.assert_background()

    def test_edit_receives_text_and_navigation_without_foreground_focus(self):
        edit = self.host.create_window(
            "Edit", fixture.WS_CHILD | fixture.WS_VISIBLE | 0x0080, 150, 6, 26, 22, self.host.root
        )
        self.window.dispatch("click", "left", point=(155, 16))
        self.window.dispatch("type", "输入abc", point=(17, 13))
        self.window.dispatch("press", "home", point=(17, 13))
        self.pump(edit, target.WM_KEYDOWN, target.WM_CHAR)
        result = ctypes.create_unicode_buffer(32)
        self.api.SendMessageW(edit, 0x000D, len(result), ctypes.addressof(result))
        self.assertEqual(result.value, "输入abc")
        self.assertEqual(self.api.SendMessageW(edit, 0x00B0, 0, 0), 0)
        self.assert_background()


class FocusInspectionTests(unittest.TestCase):
    def test_normalize_screen_rect_handles_fractional_dpi_and_negative_monitor_origins(self):
        primary = Mock()
        primary.geometry.return_value = QRect(0, 0, 1280, 720)
        primary.devicePixelRatio.return_value = 1.5  # 1920x1080 physical
        self.assertEqual(
            target.normalize_screen_rect(primary, (0, 0, 960, 1080)),
            (0, 0, 500, 1000),
        )
        secondary = Mock()
        secondary.geometry.return_value = QRect(-2560, -357, 1280, 720)
        secondary.devicePixelRatio.return_value = 2.0  # 2560x1440 physical
        self.assertEqual(
            target.normalize_screen_rect(secondary, (-2560, -357, -1280, 363)),
            (0, 0, 500, 500),
        )

    def test_inspect_focus_identifies_shell_and_editable_vs_non_editable_controls(self):
        screen = Mock()
        screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        screen.devicePixelRatio.return_value = 1.0

        fake_user = Mock()
        fake_user.IsWindow.return_value = True
        fake_user.GetWindowThreadProcessId.return_value = 77

        classes = {100: "Progman", 200: "Notepad", 201: "Edit", 202: "Button"}

        def get_class(hwnd, buf, length):
            val = getattr(hwnd, "value", hwnd)
            name = classes.get(val, "Window")
            buf.value = name
            return len(name)

        def get_rect(hwnd, rect_ptr):
            val = getattr(hwnd, "value", hwnd)
            box = (200, 100, 800, 160) if val == 201 else (0, 0, 960, 1080)
            rect_ptr._obj.left, rect_ptr._obj.top, rect_ptr._obj.right, rect_ptr._obj.bottom = box
            return True

        focused_child = 0

        def get_gui_info(tid, info_ptr):
            info_ptr._obj.focus = focused_child
            info_ptr._obj.caret = 0
            info_ptr._obj.flags = 0
            return True

        fake_user.GetClassNameW.side_effect = get_class
        fake_user.GetWindowRect.side_effect = get_rect
        fake_user.GetGUIThreadInfo.side_effect = get_gui_info
        fake_user.GetWindowLongW.return_value = 0

        fake_dwm = Mock()
        fake_dwm.DwmGetWindowAttribute.return_value = 1  # fallback to GetWindowRect
        fake_windll = Mock(user32=fake_user, dwmapi=fake_dwm)

        with (
            patch.object(target, "sys", platform="win32"),
            patch.object(target.ctypes, "windll", fake_windll),
            patch("skydive.applications.foreground_name", return_value=""),
            patch("skydive.applications.identity", return_value=None),
        ):
            shell_snap = target.inspect_focus(screen, 100, allow_uia=False)
            self.assertTrue(shell_snap.shell)
            self.assertIs(shell_snap.input_focused, False)

            focused_child = 201  # Edit control
            edit_snap = target.inspect_focus(screen, 200, allow_uia=False)
            self.assertFalse(edit_snap.shell)
            self.assertIs(edit_snap.input_focused, True)
            self.assertIsNotNone(edit_snap.focus_box)
            self.assertIsNotNone(edit_snap.edit_box)

            focused_child = 202  # Button control
            btn_snap = target.inspect_focus(screen, 200, allow_uia=False)
            self.assertIs(btn_snap.input_focused, False)
            self.assertIsNone(btn_snap.edit_box)

    def test_uia_focus_probe_returns_immediately_without_queue_pileup_when_busy(self):
        import time

        probe = target._UIAFocusProbe()
        probe._thread = Mock()
        probe._thread.is_alive.return_value = True
        probe._busy = True
        started = time.perf_counter()
        results = [probe.query(77) for _ in range(10)]
        elapsed = time.perf_counter() - started
        self.assertEqual(results, [None] * 10)
        self.assertEqual(probe._jobs.qsize(), 0)
        self.assertLess(elapsed, 0.02)

    def test_normalize_screen_rect_matches_175_percent_fractional_dpi_panel(self):
        panel = Mock()
        panel.geometry.return_value = QRect(0, 0, 859, 573)
        panel.devicePixelRatio.return_value = 1.75  # 1504x1003 physical
        self.assertEqual(
            target.normalize_screen_rect(panel, (0, 0, 1504, 1003)),
            (0, 0, 1000, 1000),
        )
        self.assertIsNone(target.normalize_screen_rect(panel, (1502, 0, 1504, 1003)))
