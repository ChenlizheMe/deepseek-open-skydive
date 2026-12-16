"""Synthetic Explorer accessibility trees only. Never enumerate or invoke a real window."""

import asyncio
import os
import threading
import unittest
from pathlib import PureWindowsPath
from unittest.mock import Mock, patch

from skydive import applications, shell_apps

OWNER = (42, PureWindowsPath("C:/Windows/explorer.exe"))
WECHAT = PureWindowsPath("C:/Program Files/Tencent/Weixin/Weixin.exe")
BAR = "Shell_TrayWnd"
POPUP = "TopLevelWindowForOverflowXamlIsland"
TASK = "Taskbar.TaskListButtonAutomationPeer"
ICON = "SystemTray.NormalIconView"
CHEVRON = "SystemTray.ChevronIconView"


def node(label, cls, *, kind="ButtonControl", pid=42, identifier="", children=()):
    item = Mock(
        Name=label,
        ClassName=cls,
        AutomationId=identifier,
        ControlTypeName=kind,
        ProcessId=pid,
        IsOffscreen=False,
        IsEnabled=True,
    )
    item.GetChildren.return_value = list(children)
    item.GetRuntimeId.return_value = [pid, id(item)]
    item.GetInvokePattern.return_value.Invoke.return_value = True
    item.GetLegacyIAccessiblePattern.return_value = None
    return item


class ShellTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.gui = Mock()
        self.auto = Mock()
        self.handles = {}
        self.gui.FindWindowEx.side_effect = self.find
        self.gui.IsWindowVisible.side_effect = self.handles.__contains__
        self.gui.GetClassName.side_effect = lambda hwnd: self.handles[hwnd].ClassName
        self.auto.ControlFromHandle.side_effect = self.handles.get
        self.identity = self.enterContext(
            patch.object(applications, "identity", return_value=OWNER)
        )

    def find(self, parent, previous, kind, label):
        self.assertEqual(parent, 0)
        self.assertIn(kind, shell_apps._BARS + shell_apps._POPUPS)
        return next((h for h, n in self.handles.items() if h > previous and n.ClassName == kind), 0)

    def window(self, kind, *children):
        handle = len(self.handles) + 1
        root = node("", kind, kind="PaneControl", children=children)
        root.NativeWindowHandle = handle
        self.handles[handle] = root
        return root

    def reveal(self, name="微信", exe=WECHAT):
        shell = shell_apps._Shell(name, exe, self.cancel, OWNER, self.gui, self.auto)
        result = shell.reveal()
        self.gui.SetForegroundWindow.assert_not_called()
        self.auto.GetRootControl.assert_not_called()
        return result

    def test_taskbar_with_codex_title_and_appid_decoys(self):
        wrong_title = node("打开微信 - Codex", TASK)
        wrong_id = node("微信", TASK, identifier="Appid:OpenAI.Codex")
        wrong_app = node("微信助手", TASK, identifier="Appid:WeChat")
        right = node("微信，1 个正在运行的窗口", TASK, identifier=f"Appid:{WECHAT}")
        hidden = node("显示隐藏的图标", CHEVRON)
        self.window(BAR, wrong_title, wrong_id, wrong_app, hidden, right)
        self.assertTrue(self.reveal())
        right.GetInvokePattern.return_value.Invoke.assert_called_once_with(waitTime=0)
        for other in (wrong_title, wrong_id, wrong_app, hidden):
            other.GetInvokePattern.assert_not_called()

    def test_known_folder_appid_taskbar_button_beats_tray_icon(self):
        # Windows 11 labels unpackaged apps with a known-folder GUID, not a drive path.
        gid = "{6D809377-6AF0-444B-8957-A3773F02200E}"
        right = node(
            "微信 - 1 个正在运行的窗口", TASK, identifier=rf"Appid: {gid}\Tencent\Weixin\Weixin.exe"
        )
        other = node("微信", TASK, identifier=rf"Appid: {gid}\Other\Weixin.exe")
        local = node(
            "微信",
            TASK,
            identifier=r"Appid: {F1B32785-6FBA-4FCF-9D55-7B8E7F157091}\Tencent\Weixin\Weixin.exe",
        )
        icon = node("微信", ICON)
        folders = {"ProgramW6432": r"C:\Program Files", "ProgramFiles": r"C:\Program Files"}
        with patch.dict(os.environ, folders):
            self.window(BAR, other, local, icon, right)
            self.assertTrue(self.reveal())
        right.GetInvokePattern.return_value.Invoke.assert_called_once_with(waitTime=0)
        for item in (other, local, icon):
            item.GetInvokePattern.assert_not_called()

    def test_visible_tray_icon_precedes_expanding_the_tray(self):
        icon = node("WeChat", ICON, identifier="SystemTrayIcon")
        hidden = node("Show hidden icons", CHEVRON)
        self.window(BAR, icon, hidden)
        self.assertTrue(self.reveal(exe=None))
        hidden.GetInvokePattern.assert_not_called()
        icon.GetInvokePattern.return_value.Invoke.assert_called_once_with(waitTime=0)

    def test_effect_is_requested_only_after_verified_invocation(self):
        icon = node("微信", ICON)
        self.window(BAR, icon)
        loop, feedback = Mock(), Mock()
        with (
            patch.object(shell_apps, "_indicate", return_value=True),
            patch.object(shell_apps, "_INDICATOR") as indicator,
        ):
            indicator.get.return_value = loop, None, feedback
            icon.GetInvokePattern.return_value.Invoke.return_value = False
            self.assertFalse(self.reveal())
            loop.call_soon_threadsafe.assert_not_called()
            icon.GetInvokePattern.return_value.Invoke.return_value = True
            self.assertTrue(self.reveal())
            loop.call_soon_threadsafe.assert_called_once_with(feedback)

    def test_hidden_tray_is_searched_only_after_verified_expander_invocation(self):
        icon = node("腾讯会议", ICON)
        codex = node("腾讯会议 · Codex", ICON)
        expander = node("显示隐藏图标", CHEVRON)
        self.window(BAR, expander)

        def open_panel(waitTime):
            self.window(POPUP, codex, icon)
            return True

        expander.GetInvokePattern.return_value.Invoke.side_effect = open_panel
        self.assertTrue(self.reveal("腾讯会议", None))
        expander.GetInvokePattern.return_value.Invoke.assert_called_once()
        icon.GetInvokePattern.return_value.Invoke.assert_called_once()
        codex.GetInvokePattern.assert_not_called()

    def test_unlisted_app_can_match_its_resolved_executable_or_exact_display_name(self):
        executable = PureWindowsPath("C:/Program Files/Example/BoardViewer.exe")
        for title in ("BoardViewer", "Sketch Board, 1 running window"):
            with self.subTest(title=title):
                self.handles.clear()
                decoy = node("Sketch Board - Codex", TASK)
                app = node(title, TASK, identifier="Appid:Example.BoardViewer")
                self.window(BAR, decoy, app)
                self.assertTrue(self.reveal("Sketch Board", executable))
                decoy.GetInvokePattern.assert_not_called()
                app.GetInvokePattern.return_value.Invoke.assert_called_once()

    def test_visible_items_exclude_private_titles_and_never_expand_or_click(self):
        app = node("Sketch, 1 running window", TASK, identifier="Appid:Example.Sketch")
        app.BoundingRectangle = Mock(left=-420, top=960, right=-380, bottom=1000)
        tray = node("WeChat", ICON)
        tray.BoundingRectangle = Mock(left=100, top=900, right=124, bottom=924)
        unknown = node("Confidential draft", TASK)
        titled = node("Draft - Sketch", TASK, identifier="Appid:Example.Sketch")
        disabled = node("Blender", TASK)
        disabled.IsEnabled = False
        expander = node("Show hidden icons", CHEVRON)
        buttons = (app, tray, unknown, titled, disabled, expander)
        self.window(BAR, *buttons)
        shell = shell_apps._Shell(None, None, self.cancel, OWNER, self.gui, self.auto)
        self.assertCountEqual(
            shell.items(),
            [
                shell_apps.Item("Sketch", (-420, 960, -380, 1000), "taskbar"),
                shell_apps.Item("微信", (100, 900, 124, 924), "tray"),
            ],
        )
        for button in buttons:
            button.GetInvokePattern.return_value.Invoke.assert_not_called()

    def test_button_title_change_during_scan_prevents_activation(self):
        icon = node("微信", TASK)
        self.window(BAR, icon)
        invoke = Mock()

        def changed():
            icon.Name = "Codex"
            return invoke

        icon.GetInvokePattern.side_effect = changed
        self.assertFalse(self.reveal())
        invoke.Invoke.assert_not_called()

    def test_legacy_buttons_are_allowed_only_under_a_recognized_container(self):
        stray = node("微信", "Button")
        icon = node("微信", "Button")
        region = node("", "TrayNotifyWnd", kind="PaneControl", children=[icon])
        self.window(BAR, stray, region)
        self.assertTrue(self.reveal())
        stray.GetInvokePattern.assert_not_called()
        icon.GetInvokePattern.return_value.Invoke.assert_called_once()

    def test_no_fuzzy_titles_or_untrusted_controls(self):
        excluded = [
            node("Codex 微信", TASK),
            node("微信 - Codex", TASK),
            node("微信, 2 running windows", TASK),
            node("微信", ICON, pid=7),
            node("微信", ICON, kind="TextControl"),
            node("微信", "CustomButton"),
            node("微信", TASK, identifier="Appid:C:/Other/Weixin.exe"),
            node("显示隐藏的图标", "Button"),
        ]
        self.window(BAR, *excluded)
        self.assertFalse(self.reveal())
        for item in excluded:
            item.GetInvokePattern.assert_not_called()

    def test_running_only_reveals_tray_not_neighbour_or_pinned_launcher(self):
        steam = node("Steam", ICON)
        wechat = node("微信", ICON)
        pinned = node("微信", TASK, identifier=f"Appid:{WECHAT}")
        login = node("微信 - 1 个正在运行的窗口", TASK, identifier=f"Appid:{WECHAT}")
        self.window(BAR, steam, wechat, pinned, login)
        shell = shell_apps._Shell("微信", WECHAT, self.cancel, OWNER, self.gui, self.auto)
        self.assertTrue(shell.reveal(running_only=True))
        wechat.GetInvokePattern.return_value.Invoke.assert_called_once()
        for other in (pinned, steam, login):
            other.GetInvokePattern.assert_not_called()

    def test_switch_skips_pinned_shortcut_and_revalidates_running_caption(self):
        pinned = node("微信", TASK, identifier=f"Appid:{WECHAT}")
        self.window(BAR, pinned)
        shell = shell_apps._Shell("微信", WECHAT, self.cancel, OWNER, self.gui, self.auto)
        self.assertFalse(shell.reveal(running_only=True))
        pinned.GetInvokePattern.assert_not_called()
        pinned.Name = "微信, 1 running window"
        self.assertTrue(shell.reveal(running_only=True))
        invoked = pinned.GetInvokePattern.return_value.Invoke
        invoked.assert_called_once()
        invoked.reset_mock()

        def unpin(*args):
            pinned.Name = "微信"
            return True

        with patch.object(shell_apps, "_indicate", side_effect=unpin):
            self.assertFalse(shell.reveal(running_only=True))
        invoked.assert_not_called()

    def test_multiple_monitors_or_existing_open_tray_with_duplicates_are_ambiguous(self):
        first = node("微信", TASK)
        second = node("Wechat", TASK)
        expander = node("Show hidden icons", CHEVRON)
        self.window(BAR, first, expander)
        self.window("Shell_SecondaryTrayWnd", second)
        self.window(POPUP, node("微信", ICON))
        self.assertFalse(self.reveal())
        for item in (first, second, expander):
            item.GetInvokePattern.assert_not_called()

    def test_forged_shell_owner_or_root_is_rejected_before_descending(self):
        root = self.window(BAR, node("微信", ICON))
        self.identity.return_value = (99, OWNER[1])
        self.assertFalse(self.reveal())
        self.auto.ControlFromHandle.assert_not_called()
        self.identity.return_value = OWNER
        root.ProcessId = 99
        self.assertFalse(self.reveal())
        root.GetChildren.assert_not_called()

    def test_cancellation_stale_controls_and_disabled_buttons_abort_before_invoke(self):
        for change in ("cancel", "title", "runtime", "disabled", "offscreen", "owner"):
            with self.subTest(change=change):
                self.handles.clear()
                self.cancel.clear()
                self.identity.return_value = OWNER
                icon = node("微信", ICON)
                self.window(BAR, icon)
                if change == "cancel":
                    self.cancel.set()
                elif change == "title":
                    icon.Name = "Codex"
                elif change == "runtime":
                    icon.GetRuntimeId.side_effect = [[1, 5], [1, 6]]
                elif change == "disabled":
                    icon.IsEnabled = False
                elif change == "offscreen":
                    icon.IsOffscreen = True
                elif change == "owner":
                    self.identity.side_effect = [OWNER, (43, OWNER[1])]
                self.assertFalse(self.reveal())
                icon.GetInvokePattern.return_value.Invoke.assert_not_called()

    def test_unavailable_patterns_never_fall_back_to_coordinates(self):
        icon = node("微信", ICON)
        icon.GetInvokePattern.return_value = None
        self.window(BAR, icon)
        self.assertFalse(self.reveal())
        icon.Click.assert_not_called()
        icon.DoubleClick.assert_not_called()


class PublicInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_button_position_returns_to_gui_and_cancel_prevents_motion(self):
        cancel = threading.Event()
        button = node("App", TASK)
        button.BoundingRectangle = Mock(left=-72, right=-16, top=500, bottom=560)
        events = []
        thread = threading.get_ident()

        async def move(x, y):
            events.append((x, y, threading.get_ident()))
            return True

        with shell_apps.indicating(move):
            self.assertTrue(await asyncio.to_thread(shell_apps._indicate, button, cancel))
            cancel.set()
            self.assertFalse(await asyncio.to_thread(shell_apps._indicate, button, cancel))
        cancel.clear()
        self.assertTrue(await asyncio.to_thread(shell_apps._indicate, button, cancel))
        self.assertEqual(events, [(-44, 530, thread)])

    async def test_restrict_targets_and_validate_executable_before_starting_worker(self):
        with (
            patch.object(shell_apps, "sys", platform="win32"),
            patch.object(shell_apps, "_worker", return_value=True) as worker,
        ):
            self.assertFalse(await shell_apps.reveal("Codex", None))
            self.assertFalse(await shell_apps.reveal("微信助手", None))
            self.assertFalse(await shell_apps.reveal("腾讯会议", WECHAT))
            self.assertFalse(await shell_apps.reveal("微信", PureWindowsPath("WeChat.exe")))
            worker.assert_not_called()
            self.assertTrue(await shell_apps.reveal("微信", WECHAT))
            self.assertTrue(await shell_apps.reveal("腾讯会议", None))
            self.assertTrue(
                await shell_apps.reveal("Sketch Board", PureWindowsPath("C:/Apps/sketch.exe"))
            )
            worker.side_effect = OSError("unavailable")
            self.assertFalse(await shell_apps.reveal("微信", None))
            self.assertEqual(shell_apps.items(), [])

    async def test_coroutine_cancellation_notifies_inflight_shell_scan(self):
        started = threading.Event()
        stopped = threading.Event()

        def pending(name, exe, cancel):
            started.set()
            if cancel.wait(2):
                stopped.set()
            return False

        with (
            patch.object(shell_apps, "sys", platform="win32"),
            patch.object(shell_apps, "_worker", side_effect=pending),
        ):
            job = asyncio.create_task(shell_apps.reveal("微信", None))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job
            self.assertTrue(await asyncio.to_thread(stopped.wait, 1))
