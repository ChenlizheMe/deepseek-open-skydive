"""No user applications, shortcuts or registry entries are touched in these tests."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from skydive import applications as apps
from skydive import desktop, running_apps, shell_apps, windows
from skydive.agent import UserError


class ApplicationTests(unittest.TestCase):
    def test_unambiguous_launch_and_composite_request(self):
        for text, name in (
            ("skydive，帮我打开腾讯会议", "腾讯会议"),
            ("请你帮我打开微信。", "微信"),
            ("帮我把微信打开", "微信"),
            ("帮我打开一下微信", "微信"),
            ("帮我开一下微信", "微信"),
            ("打开微信，谢谢。", "微信"),
            ("打开微信，可以吗？", "微信"),
            ("能帮我打开微信吗？", "微信"),
            ("你帮我把这个微信打开啊", "微信"),
            ("打开一个记事本", "记事本"),
            ("麻烦打开个腾讯会议呗", "腾讯会议"),
            ("Skydive，开下谷歌浏览器哈！", "Chrome"),
            ("打开 PS，辛苦了。", "Photoshop"),
            ("Open Firefox, thank you.", "Firefox"),
            ("点击任务栏上的微信图标", "微信"),
            ("点开右下角任务栏中的微信图标", "微信"),
            ("你看一下我的桌面，帮我打开微信", "微信"),
            ("麻烦你在系统托盘里双击 WeChat 的图标", "微信"),
            ("请把任务栏中的谷歌浏览器打开", "Chrome"),
            ("帮我把应用程序 Studio One 打开一下", "Studio One"),
            ("点击通知区里的腾讯会议图标", "腾讯会议"),
            ("open WeChat", "微信"),
            ("启动 Weixin", "微信"),
            ("把微信的窗口切到前台", "微信"),
            ("切换到微信", "微信"),
            ("帮我把微信调出来", "微信"),
            ("switch to WeChat", "微信"),
            ("启动应用程序 Studio One", "Studio One"),
            ("请打开PS", "Photoshop"),
            ("打开Blender", "Blender"),
            ("嘿，把微信打开", "微信"),
            ("诶，帮我开一下腾讯会议", "腾讯会议"),
            ("那个，打开记事本", "记事本"),
            ("请问能帮我把微信打开吗？", "微信"),
            ("切到飞书", "飞书"),
            ("打开 VS Code", "VS Code"),
            ("打开 vscode", "VS Code"),
            ("打开 QQ", "QQ"),
            ("打开钉钉", "钉钉"),
            ("打开网易云音乐", "网易云音乐"),
            ("打开网易云", "网易云音乐"),
            ("切到资源管理器", "资源管理器"),
            ("打开文件资源管理器", "资源管理器"),
            ("打开 B 站", "哔哩哔哩"),
            ("打开哔哩哔哩", "哔哩哔哩"),
        ):
            with self.subTest(text):
                self.assertEqual(apps.local_request(text), name)
                self.assertEqual(apps.launch_target(text), name)
                self.assertTrue(apps.requested(text, name))
        for text, name in (
            ("打开blender，和我一起建模吧。先搞一个房子的四面", "Blender"),
            ("打开ps修一下这些照片。拉高一下曝光", "Photoshop"),
            ("打开微信，然后查看文件传输助手", "微信"),
            ("打开微信，然后告诉我它显示了什么", "微信"),
            ("打开腾讯会议，接着打开微信，谢谢。", "腾讯会议"),
            ("帮我开一下微信，然后帮我看下消息，可以吗？", "微信"),
            ("你看一下我的桌面，帮我打开微信，然后查看文件传输助手", "微信"),
            ("打开微信看看别人发的消息", "微信"),
            ("打开微信看看怎么回事", "微信"),
        ):
            with self.subTest(text):
                self.assertIsNone(apps.local_request(text))
                self.assertEqual(apps.launch_target(text), name)
                self.assertTrue(apps.requested(text, name))
                self.assertFalse(apps.requested(text, "Firefox"))

    def test_no_executable_strings_links_negation_or_unrelated_web_commands(self):
        for text in (
            "如何打开微信",
            "不要打开微信",
            "打开微信吗",
            "开一下微信吗？",
            "不要帮我开一下微信，谢谢。",
            "你能教我打开微信吗？",
            "帮我开一下微信和腾讯会议。",
            "能帮我打开微信还是记事本？",
            "打开腾讯会议，别打开了",
            "打开2048",
            "你看看桌面上有没有微信",
            "如果帮我打开微信会怎样",
            "输入打开微信",
            "点击任务栏上的微信教程图标",
            "请打开微信的官方网站",
            "打开 Codex 里面的微信项目",
            "打开微信公众号",
            "打开微信.exe",
            "别点任务栏上的微信图标",
            "不要把微信打开",
            "打开微信还是打开腾讯会议？",
            "打开百度网页",
            "打开应用程序 cmd.exe",
            "运行应用程序 Python -c print(1)",
            "启动软件 ../tool",
            "打开软件 https://example.org",
            "打开软件 powershell",
            "打开应用 Paint.lnk",
            "打开软件 a.exe & b",
        ):
            with self.subTest(text):
                self.assertIsNone(apps.local_request(text))
                self.assertIsNone(apps.launch_target(text))

    def test_planner_requires_an_explicit_name_or_complete_alias(self):
        for text, name in (
            ("请帮我去 WeChat 里找最后一条消息", "微信"),
            ("用 PS 修一下照片", "Photoshop"),
            ("帮我在谷歌浏览器打开一个网页", "Chrome"),
            ("用 Studio One 录一段音", "Studio One"),
            ("打开别的浏览器", "浏览器"),
            ("打开微信看看别人发的消息", "微信"),
            ("打开微信看看怎么回事", "微信"),
        ):
            with self.subTest(text=text):
                self.assertTrue(apps.mentioned(text, name))
        for text, name in (
            ("帮我打开微信", "Codex"),
            ("打开 Apps", "PS"),
            ("打开 Knowledge", "Edge"),
            ("https://example.org/WeChat", "微信"),
            ("不要打开微信", "WeChat"),
            ("怎么打开微信", "微信"),
            ("点击右下角的图标", "微信"),
            ("打开这个程序", "../tool"),
            ("打开 Studio OneX", "Studio One"),
        ):
            with self.subTest(text=text):
                self.assertFalse(apps.mentioned(text, name))
        self.assertIsNone(apps.known_name("打开微信 - Codex"))
        self.assertEqual(apps.known_name("Google Chrome"), "Chrome")

    def test_win32_candidate_list_does_not_read_window_captions(self):
        gui = Mock()
        gui.EnumWindows.side_effect = lambda visit, data: [
            visit(hwnd, data) for hwnd in range(1, 7)
        ]
        gui.IsWindowVisible.side_effect = lambda hwnd: hwnd != 2
        gui.IsWindowEnabled.side_effect = lambda hwnd: hwnd != 3
        gui.GetWindow.side_effect = lambda hwnd, flag: 42 if hwnd == 4 else 0
        gui.GetWindowLong.side_effect = lambda hwnd, flag: {5: 0x80, 6: 0x08000000}.get(hwnd, 0)
        self.assertEqual(apps._main_handles(gui), [1])
        gui.GetWindowText.assert_not_called()

    def test_multiple_background_windows_are_not_a_reason_to_start_another_instance(self):
        exe = Path("app/Editor.exe")
        pair = [windows.Window(13, ""), windows.Window(14, "")]
        with (
            patch.object(apps, "_candidates", return_value=pair),
            patch.object(apps, "identity", return_value=(51, exe)),
            patch.object(desktop, "foreground", return_value=777) as active,
        ):
            with self.assertRaises(UserError):
                apps._matching(exe)
            self.assertEqual(apps._matching(exe, first=True), (pair[0], (51, exe)))
            active.return_value = 14
            self.assertEqual(apps._matching(exe), (pair[1], (51, exe)))

    def test_only_program_files_executables_via_explicit_shortcuts_or_registry(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        program = folder / "Program Files"
        program.mkdir()
        app = program / "Writer.exe"
        app.touch()
        outside = folder / "Writer.exe"
        outside.touch()
        command = program / "powershell.exe"
        command.touch()
        self.enterContext(patch.object(apps, "_windows_roots", return_value=(program,)))
        registry = self.enterContext(patch.object(apps, "_registry", return_value=[outside]))
        shortcut = self.enterContext(patch.object(apps, "_shortcuts", return_value=[command]))
        with self.assertRaises(UserError):
            apps._windows_app("Writer")
        shortcut.return_value = [app, outside]
        self.assertEqual(apps._windows_app("Writer"), app)
        registry.return_value = [app]
        shortcut.reset_mock()
        self.assertEqual(apps._windows_app("Writer"), app)
        shortcut.assert_not_called()

    def test_exact_path_beats_spoofed_window_title_and_different_pid(self):
        exe = Path("app/WeMeetApp.exe")
        self.enterContext(patch.object(apps.sys, "platform", "linux"))
        self.enterContext(
            patch.object(
                windows,
                "windows",
                return_value=[windows.Window(2, "腾讯会议"), windows.Window(3, "verified")],
            )
        )
        self.enterContext(
            patch.object(
                apps,
                "identity",
                side_effect={
                    2: (9, Path("unknown/WeMeetApp.exe")),
                    3: (4, Path("app/3.2.1/WeMeetApp.exe")),
                }.get,
            )
        )
        self.assertIsNone(apps._matching(exe, pid=9))
        self.assertEqual(apps._matching(exe, pid=4)[0].handle, 3)

    def test_dynamic_catalog_discovers_arbitrary_shortcuts_running_apps_and_explorer_frames(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        program = folder / "Program Files"
        obsidian_dir = program / "Obsidian"
        obsidian_dir.mkdir(parents=True)
        obsidian_exe = obsidian_dir / "Obsidian.exe"
        obsidian_exe.touch()

        start_menu = folder / "StartMenu"
        start_menu.mkdir()
        (start_menu / "OBS Studio.lnk").touch()
        (start_menu / "Uninstall OBS.lnk").touch()

        with (
            patch.object(apps.sys, "platform", "win32"),
            patch.object(apps, "_shortcut_dirs", return_value=(start_menu,)),
            patch.object(
                running_apps, "visible_apps", return_value=[(obsidian_exe, " vault - Obsidian")]
            ),
            patch.object(apps, "_windows_roots", return_value=(program,)),
        ):
            apps.clear_catalog_cache()
            self.addCleanup(apps.clear_catalog_cache)
            # Derived edition-stripped shortcut alias ("OBS Studio" -> "OBS") & running app ("Obsidian")
            self.assertEqual(apps.local_request("打开 OBS"), "OBS Studio")
            self.assertEqual(apps.local_request("切到 Obsidian"), "Obsidian")
            self.assertIsNone(apps.known_name("Uninstall OBS"))
            self.assertEqual(apps._windows_app("Obsidian"), obsidian_exe.resolve())
            with patch.object(apps, "identity", return_value=(77, obsidian_exe)):
                self.assertEqual(apps.foreground_name(500), "Obsidian")

        # Explorer matching only accepts CabinetWClass/ExploreWClass, never Progman/Shell_TrayWnd.
        explorer = Path(r"C:\Windows\explorer.exe")
        fake_gui = Mock()
        fake_gui.GetClassName.side_effect = {1: "Progman", 2: "CabinetWClass"}.get
        with (
            patch.object(apps.sys, "platform", "win32"),
            patch.dict("sys.modules", {"win32gui": fake_gui}),
            patch.object(
                apps,
                "_candidates",
                return_value=[windows.Window(1, ""), windows.Window(2, "此电脑")],
            ),
            patch.object(apps, "identity", return_value=(88, explorer)),
        ):
            matched = apps._matching(explorer, first=True)
            self.assertEqual(matched[0].handle, 2)

    def test_expanded_browsers_localappdata_patterns_and_registry_flag_rejection(self):
        # Registry `App Paths` parser rejects trailing CLI flags and unclosed quotes.
        self.assertEqual(
            apps._parse_reg_exe_path(r'"C:\Program Files\Brave\brave.exe"'),
            Path(r"C:\Program Files\Brave\brave.exe"),
        )
        self.assertIsNone(apps._parse_reg_exe_path(r'"C:\Program Files\Brave\brave.exe" --flag'))
        self.assertIsNone(apps._parse_reg_exe_path(r'"C:\Program Files\Brave\brave.exe'))

        # `%LOCALAPPDATA%\<App>` roots match `<App>/...` installed patterns without folder doubling.
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        feishu_root = folder / "Feishu"
        feishu_exe = feishu_root / "app-7.18.0" / "Feishu.exe"
        feishu_exe.parent.mkdir(parents=True)
        feishu_exe.touch()
        with patch.object(apps, "_windows_roots", return_value=(feishu_root,)):
            self.assertEqual(apps._windows_app("飞书"), feishu_exe.resolve())

        # Mainstream Chromium/Gecko/domestic browsers resolve cleanly via `foreground_name`.
        for stem, canonical in (
            ("brave.exe", "Brave"),
            ("Arc.exe", "Arc"),
            ("vivaldi.exe", "Vivaldi"),
            ("opera.exe", "Opera"),
            ("waterfox.exe", "Waterfox"),
            ("zen.exe", "Zen"),
            ("quark.exe", "夸克"),
            ("QQBrowser.exe", "QQ浏览器"),
            ("360chromex.exe", "360极速浏览器"),
            ("SogouExplorer.exe", "搜狗浏览器"),
        ):
            with patch.object(apps, "identity", return_value=(91, Path(f"C:/Apps/{stem}"))):
                self.assertEqual(apps.foreground_name(601), canonical)
                self.assertTrue(apps.is_browser_name(canonical))
        for non_browser in ("资源管理器", "File Explorer", "图片浏览器", "PDF Browser", "微信", ""):
            self.assertFalse(apps.is_browser_name(non_browser))


class OpenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.executable = Path("Trusted/Blender.exe")
        self.window = windows.Window(42, "Blender")
        self.owner = (123, self.executable)
        self.enterContext(patch.object(apps.sys, "platform", "linux"))
        self.enterContext(patch.object(apps, "resolve", return_value=self.executable))
        self.identity = self.enterContext(patch.object(apps, "identity", return_value=self.owner))
        self.match = self.enterContext(patch.object(apps, "_matching"))
        self.spawn = self.enterContext(patch.object(apps, "_spawn"))
        self.spawn.return_value.pid = 123
        self.spawn.return_value.poll.return_value = None
        self.studio = Mock(blender_pid=None)
        self.studio.ready.return_value = True

    async def test_controlled_blender_waits_for_own_pid_and_binds_once(self):
        self.match.side_effect = [None, (self.window, self.owner)]
        with patch.object(asyncio, "sleep", new=AsyncMock()):
            opened = await apps.open_app("blender", creative=self.studio)
        self.assertEqual(opened, self.window)
        self.spawn.assert_called_once_with(
            self.executable, self.studio.prepare_blender.return_value
        )
        self.match.assert_called_with(
            self.executable, 123, first=False, exclude=set(), browser=False
        )
        self.studio.bind.assert_called_once_with("blender", 42, self.owner)

    async def test_invalidated_window_aborts_without_relaunch(self):
        self.match.return_value = self.window, self.owner
        self.identity.return_value = (222, self.executable)
        with self.assertRaises(UserError):
            await apps.open_app("blender")
        self.spawn.assert_not_called()

    async def test_timeout_does_not_start_a_second_process_or_bind(self):
        self.match.return_value = None
        with self.assertRaises(UserError):
            await apps.open_app("blender", creative=self.studio, timeout=0.01)
        self.spawn.assert_called_once()
        self.studio.bind.assert_not_called()


class PresentationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.exe = Path("Trusted/Weixin.exe")
        self.owner = (42, self.exe)
        self.editor = windows.Window(8, "打开微信 - Codex")
        self.target = windows.Window(17, "")
        self.available = [self.editor]
        self.owners = {8: (59, Path("Trusted/Codex.exe")), 17: self.owner}
        self.enterContext(patch.object(apps, "sys", platform="win32"))
        self.resolve = self.enterContext(patch.object(apps, "resolve", return_value=self.exe))
        self.shell_focus = self.enterContext(
            patch.object(apps, "_shell_surface", return_value=False)
        )
        self.enterContext(patch.object(apps, "identity", side_effect=self.owners.get))
        self.enterContext(patch.object(apps, "_candidates", return_value=self.available))
        self.enterContext(patch.object(windows, "windows", side_effect=AssertionError))
        self.enterContext(patch.object(windows, "activate", side_effect=AssertionError))
        self.enterContext(patch.object(desktop, "execute", side_effect=AssertionError))
        self.focus = self.enterContext(patch.object(desktop, "foreground", return_value=8))
        self.user = Mock()
        self.user.IsIconic.return_value = False
        self.user.IsWindowVisible.return_value = True
        self.running = self.enterContext(
            patch.object(running_apps, "running_image", return_value=None)
        )
        self.main = self.enterContext(
            patch.object(
                running_apps, "preferred_main", side_effect=lambda app, exe, window: window
            )
        )
        self.user.SetForegroundWindow.side_effect = self.focus_window
        self.enterContext(patch.object(apps, "_win_api", return_value=(self.user, None)))
        self.reveal = self.enterContext(patch.object(shell_apps, "reveal", return_value=False))
        self.spawn = self.enterContext(patch.object(apps, "_spawn"))

    def focus_window(self, hwnd):
        self.focus.return_value = hwnd
        return True

    async def test_already_restored_and_activated_window_skips_all_grace_periods(self):
        self.available.append(self.target)
        self.user.IsIconic.side_effect = [True, False, False]
        with patch.object(asyncio, "sleep", new=AsyncMock()) as sleep:
            opened = await apps.open_app("微信", present=True)
        self.assertEqual(opened, self.target)
        sleep.assert_not_awaited()
        self.user.ShowWindowAsync.assert_called_once_with(17, 9)
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.reveal.assert_not_awaited()
        self.spawn.assert_not_called()

    async def test_asynchronous_activation_does_not_toggle_the_taskbar_button(self):
        self.available.append(self.target)
        self.user.SetForegroundWindow.side_effect = None

        async def activate(delay):
            self.assertGreater(delay, 0)
            self.assertLess(delay, 0.2)
            self.focus_window(17)

        with patch.object(asyncio, "sleep", side_effect=activate) as sleep:
            opened = await apps.open_app("微信", present=True)
        self.assertEqual(opened, self.target)
        sleep.assert_awaited_once()
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.reveal.assert_not_awaited()
        self.spawn.assert_not_called()

    async def test_verified_shell_launch_rechecks_early_then_backs_off(self):
        self.reveal.return_value = True
        delays = []

        async def reveal_later(delay):
            delays.append(delay)
            if len(delays) == 5:
                self.available.append(self.target)
                self.focus_window(17)

        with patch.object(asyncio, "sleep", side_effect=reveal_later):
            opened = await apps.open_app("微信", present=True)
        self.assertEqual(opened, self.target)
        self.assertGreater(delays[0], 0)
        self.assertLess(delays[0], delays[-1])
        self.assertEqual(delays, sorted(delays))
        self.assertEqual(delays[-1], 0.2)
        self.reveal.assert_awaited_once()
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_exact_owner_of_untitled_window_beats_spoofed_editor_caption(self):
        self.available.append(self.target)
        self.user.IsIconic.side_effect = [True, False, False]
        opened = await apps.open_app("微信", present=True)
        self.assertEqual(opened, self.target)
        self.user.ShowWindowAsync.assert_called_once_with(17, 9)
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.reveal.assert_not_awaited()
        self.spawn.assert_not_called()

    async def test_foreground_prefers_topmost_verified_window_when_several_are_visible(self):
        self.available.extend((windows.Window(26, ""), self.target))
        self.owners[26] = self.owner
        opened = await apps.open_app("微信", present=True)
        self.assertEqual(opened.handle, 26)
        self.user.SetForegroundWindow.assert_called_once_with(26)
        self.reveal.assert_not_awaited()
        self.spawn.assert_not_called()

    async def test_background_request_never_forces_foreground_or_touches_shell(self):
        self.available.append(self.target)
        self.assertEqual(await apps.open_app("微信"), self.target)
        self.user.SetForegroundWindow.assert_not_called()
        self.reveal.assert_not_awaited()
        self.assertEqual(self.focus.return_value, 8)

    async def test_hidden_app_is_verified_after_shell_invocation(self):
        async def reveal(name, exe):
            self.available.append(self.target)
            self.focus_window(17)
            return True

        self.reveal.side_effect = reveal
        with patch.object(asyncio, "sleep", new=AsyncMock()) as sleep:
            self.assertEqual(await apps.open_app("WeChat", present=True), self.target)
        sleep.assert_not_awaited()
        self.reveal.assert_awaited_once_with("微信", self.exe)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_transient_explorer_popup_does_not_mask_a_hidden_window(self):
        async def reveal(name, exe):
            self.available.append(self.target)
            self.focus_window(99)
            return True

        self.shell_focus.side_effect = lambda hwnd: hwnd == 99
        self.reveal.side_effect = reveal
        self.assertEqual(await apps.open_app("微信", present=True), self.target)
        self.shell_focus.assert_called_with(99)
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.spawn.assert_not_called()

    async def test_no_icon_in_transient_popup_still_allows_a_single_verified_launch(self):
        async def reveal(name, exe):
            self.focus_window(99)
            return False

        def spawn(exe, args):
            self.available.append(self.target)
            return Mock()

        self.shell_focus.side_effect = lambda hwnd: hwnd == 99
        self.reveal.side_effect = reveal
        self.spawn.side_effect = spawn
        self.assertEqual(await apps.open_app("微信", present=True), self.target)
        self.spawn.assert_called_once_with(self.exe, [])
        self.user.SetForegroundWindow.assert_called_once_with(17)

    async def test_new_user_window_during_icon_search_never_triggers_spawn_or_refocus(self):
        async def reveal(name, exe):
            self.focus_window(99)
            return False

        self.reveal.side_effect = reveal
        with self.assertRaisesRegex(UserError, "前台已切换"):
            await apps.open_app("微信", present=True)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_known_app_without_install_path_requires_verified_foreground_process(self):
        async def reveal(name, exe, *, running_only):
            self.available.append(self.target)
            self.focus_window(17)
            return True

        self.resolve.return_value = None
        self.reveal.side_effect = reveal
        with patch.object(asyncio, "sleep", new=AsyncMock()) as sleep:
            self.assertEqual(await apps.open_app("微信", present=True), self.target)
        sleep.assert_not_awaited()
        self.reveal.assert_awaited_once_with("微信", None, running_only=False)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_unresolved_path_never_accepts_a_codex_caption_or_arbitrary_name(self):
        self.resolve.return_value = None
        self.reveal.return_value = True
        with self.assertRaises(UserError):
            await apps.open_app("微信", present=True, timeout=0.01)
        with self.assertRaises(UserError):
            await apps.open_app("Studio One", present=True)
        self.reveal.assert_awaited_once_with("微信", None, running_only=False)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_unavailable_shell_launches_the_resolved_executable_only_once(self):
        def spawn(exe, args):
            self.available.append(self.target)
            return Mock()

        self.spawn.side_effect = spawn
        self.assertEqual(await apps.open_app("微信", present=True), self.target)
        self.reveal.assert_awaited_once_with("微信", self.exe)
        self.spawn.assert_called_once_with(self.exe, [])
        self.user.SetForegroundWindow.assert_called_once_with(17)

    async def test_failed_activation_never_claims_success_if_editor_is_still_active(self):
        self.available.append(self.target)
        self.user.SetForegroundWindow.side_effect = None
        with self.assertRaisesRegex(UserError, "前台"):
            await apps.open_app("微信", present=True)
        self.reveal.assert_awaited_once_with("微信", self.exe, running_only=True)
        self.spawn.assert_not_called()

    async def test_user_switch_or_recycled_handle_aborts_without_reclaiming_focus(self):
        self.available.append(self.target)
        self.user.SetForegroundWindow.side_effect = lambda hwnd: self.focus_window(91)
        with self.assertRaisesRegex(UserError, "前台已切换"):
            await apps.open_app("微信", present=True)
        self.focus.return_value = 8

        def recycled(hwnd):
            self.owners[hwnd] = self.owners[8]
            self.focus_window(hwnd)

        self.user.SetForegroundWindow.side_effect = recycled
        with self.assertRaisesRegex(UserError, "窗口已改变"):
            await apps.open_app("微信", present=True)
        self.reveal.assert_not_awaited()
        self.spawn.assert_not_called()

    async def test_running_without_a_window_never_launches_a_second_process(self):
        self.running.return_value = self.exe
        with self.assertRaisesRegex(UserError, "已在运行"):
            await apps.open_app("微信", present=True)
        self.reveal.assert_awaited_once_with("微信", self.exe, running_only=True)
        self.spawn.assert_not_called()

    async def test_switch_only_never_starts_a_pinned_app(self):
        with self.assertRaisesRegex(UserError, "未找到正在运行"):
            await apps.open_app("微信", present=True, reuse_only=True)
        self.reveal.assert_awaited_once_with("微信", self.exe, running_only=True)
        self.spawn.assert_not_called()

    async def test_window_appears_during_unconfirmed_shell_call(self):
        async def show(name, exe):
            self.available.append(self.target)
            self.focus_window(17)
            return False

        self.reveal.side_effect = show
        result = await apps.open_app("微信", present=True)
        self.assertEqual(result, self.target)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_tray_restores_original_main_not_secondary_instance(self):
        self.available.append(windows.Window(19, "微信"))
        self.owners[19] = (126, self.exe)
        self.main.side_effect = None
        self.main.return_value = self.target, self.owner
        self.user.IsWindowVisible.return_value = False

        async def tray(name, exe, *, running_only):
            self.assertTrue(running_only)
            self.user.IsWindowVisible.return_value = True
            self.focus_window(17)
            return True

        self.reveal.side_effect = tray
        self.assertEqual(await apps.open_app("微信", present=True), self.target)
        self.spawn.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    async def test_native_frame_restore_if_tray_is_unavailable(self):
        self.running.return_value = self.exe
        self.main.side_effect = None
        self.main.return_value = self.target, self.owner
        self.user.IsWindowVisible.return_value = False

        def show(handle, mode):
            self.assertEqual((handle, mode), (17, 5))
            self.user.IsWindowVisible.return_value = True

        self.user.ShowWindowAsync.side_effect = show
        self.assertEqual(await apps.open_app("微信", present=True), self.target)
        self.user.SetForegroundWindow.assert_called_once_with(17)
        self.spawn.assert_not_called()
