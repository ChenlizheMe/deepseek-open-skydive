"""Real Win32 control delivery inside a disabled, non-activating test surface."""

import ctypes
import sys
import unittest
from ctypes import wintypes as win
from unittest.mock import patch

from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from skydive.window_input import WindowInput

WS_POPUP = 0x80000000
WS_DISABLED = 0x08000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_VSCROLL = 0x00200000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SW_SHOWNOACTIVATE = 4
LWA_ALPHA = 2
BS_AUTOCHECKBOX = 3
BM_GETCHECK = 0x00F0
LB_ADDSTRING = 0x0180
LB_GETTOPINDEX = 0x018E


@unittest.skipUnless(sys.platform == "win32", "Win32 native controls only")
class NativeControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.CreateWindowExW.restype = win.HWND
        api.CreateWindowExW.argtypes = (
            win.DWORD,
            win.LPCWSTR,
            win.LPCWSTR,
            win.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            win.HWND,
            win.HMENU,
            win.HINSTANCE,
            win.LPVOID,
        )
        api.SendMessageW.restype = ctypes.c_ssize_t
        api.SendMessageW.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
        api.ShowWindow.argtypes = (win.HWND, ctypes.c_int)
        api.SetLayeredWindowAttributes.argtypes = (win.HWND, win.DWORD, ctypes.c_ubyte, win.DWORD)
        api.ClientToScreen.argtypes = (win.HWND, ctypes.POINTER(win.POINT))
        api.GetForegroundWindow.restype = win.HWND
        api.DestroyWindow.argtypes = (win.HWND,)
        cls.api = api

    def create_window(self, kind, style, x, y, width, height, parent=None, extended=0):
        handle = self.api.CreateWindowExW(
            extended, kind, "", style, x, y, width, height, parent, None, None, None
        )
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def setUp(self):
        self.front = self.api.GetForegroundWindow()
        # The parent cannot receive activation or keyboard focus. Its transparent
        # layer makes it invisible while allowing the real IsWindowVisible check.
        surface = self.create_window(
            "Static",
            WS_POPUP | WS_DISABLED,
            -28000,
            -28000,
            180,
            140,
            extended=WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
        )
        self.addCleanup(self.api.DestroyWindow, surface)
        self.assertTrue(self.api.SetLayeredWindowAttributes(surface, 0, 0, LWA_ALPHA))
        # ChildWindowFromPointEx requires an enabled search root. Keep it
        # inside the disabled surface so the OS can never activate the fixture.
        self.root = self.create_window("Static", WS_CHILD | WS_VISIBLE, 0, 0, 180, 140, surface)
        self.button = self.create_window(
            "Button", WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX, 8, 5, 140, 25, self.root
        )
        self.listbox = self.create_window(
            "ListBox", WS_CHILD | WS_VISIBLE | WS_VSCROLL, 8, 35, 140, 99, self.root
        )
        self.api.ShowWindow(surface, SW_SHOWNOACTIVATE)
        self.assertTrue(self.api.GetForegroundWindow() == self.front)
        self.controls = WindowInput(self.root)
        self.addCleanup(self.controls.release_all)

    def deliver(self, control, action, args):
        point = win.POINT(8, 9)
        self.assertTrue(self.api.ClientToScreen(control, ctypes.byref(point)))
        self.assertTrue(self.controls.api.ScreenToClient(self.root, ctypes.byref(point)))
        with patch.object(QCursor, "setPos", side_effect=AssertionError("cursor warp")):
            self.controls.dispatch(action, *args, point=(point.x, point.y))
            self.app.processEvents()
        self.assertNotIn(self.api.GetForegroundWindow(), (self.root, control))

    def test_button_click_toggles_checked_state(self):
        self.assertEqual(self.api.SendMessageW(self.button, BM_GETCHECK, 0, 0), 0)
        self.deliver(self.button, "click", ("left",))
        self.assertEqual(self.api.SendMessageW(self.button, BM_GETCHECK, 0, 0), 1)

    def test_list_scroll_changes_the_first_visible_row(self):
        send = self.api.SendMessageW
        for index in range(30):
            item = ctypes.create_unicode_buffer(f"Item {index}")
            self.assertEqual(send(self.listbox, LB_ADDSTRING, 0, ctypes.addressof(item)), index)
        self.assertEqual(send(self.listbox, LB_GETTOPINDEX, 0, 0), 0)
        self.deliver(self.listbox, "scroll", (0, -3))
        self.assertGreater(send(self.listbox, LB_GETTOPINDEX, 0, 0), 0)
