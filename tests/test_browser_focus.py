"""Window activation tests with synthetic handles, never the user's keyboard or desktop."""

import asyncio
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from skydive import applications as apps
from skydive import desktop, running_apps, shell_apps, windows, workflow
from skydive.agent import UserError


class ActivationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = Mock()
        self.user.SetForegroundWindow.return_value = 0
        self.user.IsHungAppWindow.return_value = False
        self.owner = (91, Path("Apps/Browser.exe"))
        self.active = Mock(return_value=8)
        self.enterContext(patch.object(windows, "sys", platform="win32"))
        self.enterContext(patch.object(windows, "foreground", self.active))
        self.identity = self.enterContext(patch.object(apps, "identity", return_value=self.owner))
        self.queue = self.enterContext(patch.object(windows, "_retry_foreground"))
        self.enterContext(patch.object(asyncio, "sleep", new=AsyncMock()))

    async def test_native_refusal_can_be_recovered_without_moving_the_mouse(self):
        def focus(handle, owner, current, cancel):
            self.assertEqual((handle, owner, current), (17, self.owner, 8))
            self.assertFalse(cancel.is_set())
            self.active.return_value = handle

        with patch.object(windows, "_uia_worker", side_effect=focus) as worker:
            self.assertTrue(await windows.present_window(17, self.active, self.user))
        self.user.SetForegroundWindow.assert_called_once_with(17)
        worker.assert_called_once()
        self.queue.assert_not_called()

    async def test_acknowledgement_without_actual_focus_does_not_succeed(self):
        self.user.SetForegroundWindow.return_value = 1
        with patch.object(windows, "_uia_worker", return_value=True) as worker:
            self.assertFalse(await windows.present_window(17, self.active, self.user))
        self.assertTrue(worker.call_args.args[-1].is_set())
        self.queue.assert_called_once_with(self.user, 17, 8)

    def test_automation_checks_again_after_lookup(self):
        control = Mock(CurrentNativeWindowHandle=17, CurrentProcessId=91)
        cancel = threading.Event()

        def apply():
            windows._focus_control(control, 17, self.owner, 8, cancel)

        self.active.return_value = 12
        apply()
        self.active.return_value = 8
        self.identity.return_value = (98, self.owner[1])
        apply()
        self.identity.return_value = self.owner
        control.CurrentNativeWindowHandle = 19
        apply()
        control.CurrentNativeWindowHandle = 17
        control.SetFocus.assert_not_called()
        apply()
        cancel.set()
        apply()
        control.SetFocus.assert_called_once_with()

    def test_provider_disconnection_retries_once_with_fresh_element(self):
        com = Mock(COMError=ConnectionError)
        control = Mock(CurrentNativeWindowHandle=17, CurrentProcessId=91)
        cancel = Mock()
        cancel.wait.return_value = cancel.is_set.return_value = False
        with (
            patch.dict(sys.modules, {"comtypes": com}),
            patch.object(windows, "_uia_element", side_effect=[ConnectionError, control]) as lookup,
        ):
            windows._uia_worker(17, self.owner, 8, cancel)
        self.assertEqual(lookup.call_count, 2)
        control.SetFocus.assert_called_once_with()
        com.CoUninitialize.assert_called_once_with()


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.exe = Path("Apps/msedge.exe")
        self.owner = (18, self.exe)
        self.owners = {h: self.owner for h in (7, 17, 27, 37)}
        self.active = self.enterContext(patch.object(desktop, "foreground", return_value=8))
        self.enterContext(patch.object(apps, "sys", platform="win32"))
        self.enterContext(patch.object(apps, "identity", side_effect=self.owners.get))
        self.enterContext(patch.object(apps, "resolve", return_value=self.exe))
        self.enterContext(patch.object(asyncio, "sleep", new=AsyncMock()))
        self.user = Mock()
        self.user.IsIconic.return_value = False
        self.user.SetForegroundWindow.side_effect = self.focus
        self.enterContext(patch.object(apps, "_win_api", return_value=(self.user, None)))
        self.reveal = self.enterContext(patch.object(shell_apps, "reveal"))
        self.spawn = self.enterContext(patch.object(apps, "_spawn"))
        self.frames = [windows.Window(h, "") for h in self.owners]
        self.available = self.enterContext(
            patch.object(apps, "_candidates", return_value=self.frames)
        )
        self.enterContext(patch.object(running_apps, "browser_frame", side_effect=lambda h: h != 7))

    def focus(self, handle):
        self.active.return_value = handle
        return True

    async def test_minimized_browser_beats_helper_window_without_relaunch(self):
        self.user.IsIconic.side_effect = [True, False, False]
        result = await apps.open_app("浏览器", present=True, reuse_only=True)
        self.assertEqual(result.handle, 17)
        self.user.ShowWindowAsync.assert_called_once_with(17, 9)
        self.spawn.assert_not_called()
        self.reveal.assert_not_awaited()

    async def test_url_handoff_waits_for_real_frame_after_transient_browser_popup(self):
        flow = Mock(focus=8)
        flow.pace.delay = AsyncMock()
        self.active.side_effect = [7, 17]
        with patch.object(workflow, "sys", platform="win32"):
            self.assertTrue(await workflow.Workflow.follow_browser(flow))
        flow.follow_app.assert_called_once_with(windows.Window(17, "浏览器"))
        self.assertEqual(flow.pace.delay.await_count, 2)

    async def test_url_handoff_recovers_when_original_window_stays_in_front(self):
        flow = Mock(focus=8)
        flow.pace.delay = AsyncMock()
        flow.prefs.handoff = True
        with patch.object(apps, "default_browser", return_value=self.exe):
            self.assertTrue(await workflow.Workflow.follow_browser(flow))
        flow.follow_app.assert_called_once_with(self.frames[1])
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.spawn.assert_not_called()

    async def test_replaced_startup_handle_excludes_preexisting_browser(self):
        old, startup, final = self.frames[1:]
        self.available.side_effect = [[old], [old, startup], [old, final]]

        def replace_window(handle):
            self.assertEqual(handle, startup.handle)
            del self.owners[handle]
            self.focus(final.handle)

        self.user.SetForegroundWindow.side_effect = replace_window
        result = await apps.open_app("Edge", present=True, new_window=True)
        self.assertEqual(result, final)
        self.user.SetForegroundWindow.assert_called_once_with(startup.handle)
        self.spawn.assert_called_once_with(self.exe, ["--new-window", "about:blank"])
        self.reveal.assert_not_awaited()

    async def test_intervening_user_switch_is_not_overridden(self):
        self.user.SetForegroundWindow.side_effect = lambda h: self.focus(123)
        with self.assertRaisesRegex(UserError, "前台已切换"):
            await apps.open_app("Edge", present=True)
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.spawn.assert_not_called()

    async def test_recycled_handle_is_never_treated_as_a_replacement(self):
        first = self.frames[1]
        self.owners[first.handle] = (81, self.exe)
        with self.assertRaisesRegex(UserError, "窗口已改变"):
            await apps.present_browser(self.exe, 8, match=(first, self.owner))
        self.available.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()


class BrowserFrameTests(unittest.TestCase):
    def test_cloaked_and_tiny_windows_are_excluded_but_minimized_is_restorable(self):
        gui = Mock()
        gui.GetWindow.return_value = 0
        gui.GetWindowLong.side_effect = lambda h, flag: 0x00CF0000 if flag == -16 else 0
        gui.GetWindowRect.return_value = (0, 0, 40, 30)
        gui.IsIconic.return_value = False

        def cloaked(hwnd, attribute, data, size):
            data._obj.value = 2
            return 0

        with (
            patch.dict(sys.modules, {"win32gui": gui}),
            patch.object(running_apps.ctypes, "windll", create=True) as api,
        ):
            query = api.dwmapi.DwmGetWindowAttribute
            query.return_value = 0
            self.assertFalse(running_apps.browser_frame(17))
            gui.IsIconic.return_value = True
            self.assertTrue(running_apps.browser_frame(17))
            query.side_effect = cloaked
            self.assertFalse(running_apps.browser_frame(17))
