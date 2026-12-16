"""Stand-in process/window records only. No input events or desktop captures."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from skydive import applications, desktop, running_apps, shell_apps, taskbar, windows
from skydive.agent import Proposal, UserError, parse_proposal


class RunningTests(unittest.TestCase):
    def test_switch_grammar(self):
        for text in ("切换到微信", "把微信放到前台", "调出微信", "切回微信", "switch to WeChat"):
            self.assertTrue(applications.switch_requested(text))
            self.assertEqual(applications.local_request(text), "微信")
        for text in ("打开微信", "不要切到微信", "启动软件", "打开微信，然后切到浏览器"):
            self.assertFalse(applications.switch_requested(text))

    def test_running_process_verified_by_full_executable(self):
        executable = Path("Trusted/Weixin.exe")
        with (
            patch.object(running_apps, "_session_processes", return_value=[(1, "Weixin.exe")]),
            patch.object(applications, "_win_image") as process,
            patch.object(applications, "_windows_roots", return_value=()),
        ):
            process.return_value = 1, Path("Foreign/Weixin.exe")
            self.assertIsNone(running_apps.running_image("微信", executable))
            process.return_value = 1, executable
            self.assertEqual(running_apps.running_image("微信", executable), executable)

    def test_main_frame_beats_secondary_dialog_and_tray_message_window(self):
        gui = Mock()
        gui.IsWindowEnabled.return_value = True
        gui.IsWindowVisible.side_effect = lambda handle: handle == 10
        gui.GetWindow.return_value = 0
        gui.GetWindowRect.return_value = (100, 200, 1000, 960)
        styles = {10: 0x96C40000, 20: 0x86C70000, 30: 0x04C00000, 40: 0x86C70000}
        gui.GetWindowLong.side_effect = lambda h, n: styles[h] if n == -16 else 0x100
        gui.GetWindowText.return_value = "微信"
        gui.EnumWindows.side_effect = lambda visit, data: [visit(h, data) for h in styles]
        exe = Path("Trusted/Weixin.exe")
        shadow = (windows.Window(10, "微信"), (1234, exe))
        owners = {20: (12, exe), 40: (13, Path("Trusted/Codex.exe"))}
        with (
            patch.dict(sys.modules, {"win32gui": gui}),
            patch.object(applications, "identity", side_effect=owners.get),
        ):
            target, owner = running_apps.preferred_main("微信", exe, shadow)
        self.assertEqual((target.handle, owner), (20, owners[20]))
        gui.GetWindowText.assert_called_once_with(20)

    def test_foreground_thread_detaches_even_on_error(self):
        user = Mock()
        user.IsHungAppWindow.return_value = False
        user.GetWindowThreadProcessId.return_value = 72
        user.GetForegroundWindow.return_value = 5
        user.SetForegroundWindow.side_effect = OSError("window closed")
        with patch.object(windows.ctypes, "windll", create=True) as api:
            api.kernel32.GetCurrentThreadId.return_value = 61
            with self.assertRaises(OSError):
                windows._retry_foreground(user, 8, 5)
        self.assertEqual(
            [c.args for c in user.AttachThreadInput.call_args_list],
            [(61, 72, True), (61, 72, False)],
        )


class ShellTargetTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(taskbar, "sys", platform="win32"))
        screen = Mock()
        screen.availableGeometry.return_value = QRect(0, 0, 1920, 1032)
        image = QImage(1920, 1080, QImage.Format.Format_RGB32)
        self.frame = desktop.Frame(image.rect(), screen, image)
        self.steam = (808, 979)
        self.click = Proposal("click", "微信图标", point=self.steam)

    def test_steam_point_routes_by_identity_before_input(self):
        self.assertEqual(desktop.locate(self.frame.bounds, self.steam).x(), 1551)
        for action in (
            self.click,
            parse_proposal(
                '{"action":"sequence","message":"微信图标","commands":[["move_to",808,979],["click","left"]]}'
            ),
        ):
            proposal = taskbar.resolve_click(
                action, "点一下任务栏上 Steam 旁边的微信图标", self.frame, []
            )
            self.assertEqual((proposal.action, proposal.app), ("switch", "微信"))
            self.assertIsNone(proposal.point)
            self.assertIsNone(proposal.program)

    def test_neighbor_never_becomes_the_app_to_launch(self):
        for goal in ("点一下任务栏上 Steam 旁边的微信图标", "打开托盘里 Steam 右侧的微信"):
            self.assertEqual(applications.local_request(goal), "微信")
        self.assertIsNone(applications.local_request("点击任务栏上微信旁边的图标"))
        self.assertIsNone(applications.local_request("打开托盘里 Steam 旁边的微信，然后搜索"))
        for action in ("launch", "switch"):
            wrong = Proposal(action, "切换到 Steam", app="Steam")
            resolved = taskbar.resolve_click(
                wrong, "你去找任务栏上 Steam 旁边的微信", self.frame, []
            )
            self.assertEqual((resolved.action, resolved.app), ("switch", "微信"))

    def test_other_monitors_and_private_labels_are_excluded(self):
        items = [
            shell_apps.Item("Steam", (1535, 1032, 1567, 1080), "tray"),
            shell_apps.Item("微信", (1567, 1032, 1599, 1080), "tray"),
            shell_apps.Item("微信", (-1191, 1035, -1147, 1083), "taskbar"),
        ]
        self.assertEqual(taskbar.icon_centers(items, self.frame, "微信"), [["托盘", 825, 979]])
        self.frame.bounds = QRect(-2560, -357, 1280, 720)
        self.frame.image = QImage(2560, 1440, QImage.Format.Format_RGB32)
        self.assertEqual(taskbar.icon_centers(items, self.frame, "微信"), [["任务栏", 544, 984]])

    def test_unknown_neighbor_stops_and_desktop_click_is_untouched(self):
        with self.assertRaises(UserError):
            taskbar.resolve_click(self.click, "点击任务栏上微信旁边的图标", self.frame, [])
        self.assertIs(
            taskbar.resolve_click(self.click, "点击任务栏图标", self.frame, [self.click.record()]),
            self.click,
        )
        inside = Proposal("click", "点搜索", point=(808, 150))
        self.assertIs(taskbar.resolve_click(inside, "打开微信搜索", self.frame, []), inside)


class FramelessWindowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(windows, "sys", platform="win32"))
        self.screen = Mock()
        self.screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        self.screen.availableGeometry.return_value = QRect(0, 0, 1920, 1032)
        self.screen.devicePixelRatio.return_value = 1.0
        self.gui = Mock()
        self.gui.IsWindow.return_value = True
        self.gui.IsWindowEnabled.return_value = True
        self.gui.IsWindowVisible.return_value = True
        self.gui.WindowFromPoint.return_value = 201
        self.gui.GetAncestor.return_value = 200
        self.gui.GetWindow.return_value = 0
        self.gui.GetClassName.return_value = "Qt672QWindowIcon"
        self.gui.GetWindowRect.return_value = (960, 40, 1880, 980)
        self.gui.GetWindowText.return_value = "微信"
        self.style = 0x96000000  # Frameless WS_POPUP | WS_VISIBLE without WS_CAPTION
        self.ex_style = 0x00000100
        self.gui.GetWindowLong.side_effect = lambda h, idx: self.style if idx == -16 else self.ex_style
        self.enterContext(patch.dict(sys.modules, {"win32gui": self.gui}))
        self.enterContext(patch.object(windows, "_is_cloaked", return_value=False))

    def test_frameless_custom_titlebar_app_is_recognized(self):
        from PySide6.QtCore import QPoint

        found = windows.inactive_window(QPoint(1200, 300), self.screen, 100)
        self.assertEqual(found, windows.Window(200, "微信"))
        self.assertEqual(windows.window_rect(200), (960, 40, 1880, 980))

    def test_shell_tool_owned_popup_and_cloaked_surfaces_are_filtered(self):
        from PySide6.QtCore import QPoint

        pt = QPoint(1200, 300)
        self.gui.GetClassName.return_value = "Progman"
        self.assertIsNone(windows.inactive_window(pt, self.screen, 100))

        self.gui.GetClassName.return_value = "#32768"
        self.assertIsNone(windows.inactive_window(pt, self.screen, 100))

        self.gui.GetClassName.return_value = "Chrome_WidgetWin_1"
        self.ex_style = 0x00000080  # WS_EX_TOOLWINDOW
        self.assertIsNone(windows.inactive_window(pt, self.screen, 100))

        self.ex_style = 0
        self.gui.GetWindow.return_value = 100  # Owned by current foreground window
        self.assertIsNone(windows.inactive_window(pt, self.screen, 100))

        self.gui.GetWindow.return_value = 0
        with patch.object(windows, "_is_cloaked", return_value=True):
            self.assertIsNone(windows.inactive_window(pt, self.screen, 100))

        self.style |= 0x20000000  # WS_MINIMIZE
        self.assertIsNone(windows.inactive_window(pt, self.screen, 100))
