"""Simulated desktop data only. No real capture, keyboard, APIs or accounts."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from skydive import desktop, harness, screen_intent
from skydive.agent import DeepSeek, Proposal, UserError, parse_proposal
from skydive.control import Memory
from skydive.intent import classify_result, is_dangling_fragment, voice_control
from skydive.preferences import Preferences
from skydive.session import Session


class Routing(unittest.TestCase):
    def test_requests(self):
        for text, expected in [
            ("Skydive，帮我打开腾讯会议。", "launch"),
            ("你好", "greet"),
            ("你是谁？", "chat"),
            ("今天北京天气怎么样", "chat"),
            ("今天的天气怎么样", "chat"),
            ("嘿深圳的天气怎么样", "chat"),
            ("查询深圳的天气", "chat"),
            ("帮我查一下体育馆的开放时间", "chat"),
            ("帮我算一下 1 到 999 的求和", "compute"),
            (
                "直到这场会议结束，帮我做会议摘要。图文并茂。最后把摘要整理成文件，微信发送给文件传输助手。",
                "meeting",
            ),
            ("怎么写会议摘要？", "chat"),
            ("打开blender，和我一起建模吧。先搞一个房子的四面。", "creative"),
            ("打开ps修一下这些照片。拉高一下曝光", "creative"),
            ("帮我买个大帽，然后走下路", "play"),
            ("自己看看这个视频，然后画一下这场网球比赛打网球的轨迹线。", "video"),
            ("我想看看这个窗口的内容", "desktop"),
            ("去浏览器打开一个游戏网站", "desktop"),
            ("嘿，今天深圳的天气怎么样", "chat"),
            ("嘿，Skydive，今天深圳的天气怎么样", "chat"),
            ("你好，Skydive", "greet"),
            ("Hey Skydive!", "greet"),
            ("你好，今天北京天气怎么样", "chat"),
            ("嘿，把微信打开", "launch"),
            ("诶，帮我截个图", "screenshot"),
            ("那个，帮我打开腾讯会议", "launch"),
            ("那个按钮点一下", "desktop"),
            ("这是什么", "desktop"),
            ("这上面写的啥", "desktop"),
            ("它涨了多少", "desktop"),
            ("帮我看看这个报错", "desktop"),
            ("翻译一下这段话", "desktop"),
            ("网页打不开怎么办", "chat"),
            ("这个网页打不开怎么办", "desktop"),
            ("play music", "desktop"),
            ("play video", "desktop"),
            ("play a song", "desktop"),
            ("搜一下儿童玩具", "chat"),
        ]:
            with self.subTest(text):
                self.assertEqual(harness.choose(text).kind, expected)

    def test_autonomous_play_and_natural_voice_controls(self):
        for text in ("自己玩", "自动玩", "继续玩", "play autonomously", "keep playing"):
            with self.subTest(text=text):
                task = harness.choose(text, previous="desktop")
                self.assertEqual(task.kind, "play")
                self.assertTrue(task.continuous)
        for text in ("走一步", "先走一步", "帮我走一步", "动一步", "移一步", "make one move"):
            with self.subTest(text=text):
                task = harness.choose(text, previous="desktop")
                self.assertEqual(task.kind, "play")
                self.assertTrue(task.single)
                self.assertFalse(task.continuous)
        for non_game in ("把鼠标移一步", "把窗口移一步", "点击下一步", "下一步怎么办"):
            with self.subTest(non_game=non_game):
                self.assertNotEqual(harness.choose(non_game, previous="desktop").kind, "play")
        # Short deictic / focus follow-ups after a `chat` turn MUST route to visual `desktop`!
        for followup in (
            "点它",
            "点第一个",
            "把焦点放到输入框",
            "聚焦搜索框",
            "切过去",
            "往下拉",
        ):
            with self.subTest(followup=followup):
                self.assertEqual(harness.choose(followup, previous="chat").kind, "desktop")
                self.assertFalse(is_dangling_fragment(followup))
        self.assertFalse(is_dangling_fragment("点一下"))
        self.assertFalse(is_dangling_fragment("双击"))
        self.assertEqual(harness.choose("明天呢", previous="chat").kind, "chat")
        self.assertEqual(harness.requested_key("按一下回撤"), "enter")
        self.assertEqual(voice_control("清楚标注"), "clear")
        self.assertEqual(voice_control("俩倍速"), 2.0)
        for phrase, expected in (
            ("两倍速", 2.0),
            ("二倍速", 2.0),
            ("改成两倍速", 2.0),
            ("2x", 2.0),
            ("1.5×", 1.5),
            ("一点五倍速", 1.5),
            ("半倍速", 0.5),
            ("原速", 1.0),
            ("稍微快一点", "faster"),
            ("玩快一点", "faster"),
            ("动作慢一点", "slower"),
            ("等一下", "pause"),
            ("先等一下", "pause"),
            ("算了", "stop"),
            ("继续玩", "resume"),
            ("把标注清掉", "clear"),
            ("关闭免提聆听", "stop_listening"),
            ("退出免提模式", "stop_listening"),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(voice_control(phrase), expected)
        for literal in ("在文档里输入两倍速", "点击暂停按钮", "为什么这么慢"):
            self.assertIsNone(voice_control(literal))

    def test_single_press_counts_the_key_and_respects_other_instructions(self):
        for text, key in (
            ("在 2048 页面帮我按上", "up"),
            ("帮我按一下上方向键。", "up"),
            ("帮我按下", "down"),
            ("按 Ctrl+L", "ctrl+l"),
            ("press up", "up"),
            ("tap enter once", "enter"),
        ):
            with self.subTest(text=text):
                task = harness.choose(text, hint="play")
                self.assertTrue(task.single)
                self.assertEqual(task.key, key)
        for text in ("按上三次", "连续按上", "按住上键", "不要按上", "按上再按下", "如何按回车"):
            with self.subTest(text=text):
                self.assertFalse(harness.requested_key(text))

    def test_separate_creative_state_and_visual_commands(self):
        self.assertEqual(harness.choose("帮我加个屋顶", studio=True).kind, "creative")
        self.assertEqual(harness.choose("好再看看对比度", studio=True).kind, "creative")
        self.assertEqual(harness.choose("低一点低一点", studio=True).kind, "creative")
        self.assertEqual(harness.choose("帮我加个屋顶").kind, "desktop")
        self.assertEqual(harness.choose("看看这个窗口", hint="chat").kind, "desktop")
        self.assertEqual(classify_result('{"kind":"command","hint":"play"}', "继续").hint, "play")
        self.assertFalse(classify_result('{"kind":"command","hint":"python"}', "继续").hint)

    def test_modes_and_duration(self):
        self.assertTrue(harness.choose("玩一步").single)
        self.assertTrue(harness.choose("帮我玩一不。").single)
        self.assertTrue(harness.choose("帮我玩一下").fast)
        self.assertTrue(harness.choose("帮我打一把 LOL").continuous)
        self.assertEqual(harness.choose("自己玩2分钟").duration, 120)
        self.assertEqual(harness.choose("自己玩十秒").duration, 10)
        self.assertEqual(harness.choose("自己玩半小时").duration, 1800)
        self.assertEqual(harness.choose("自己玩二十一秒").duration, 21)
        for text in ("后台玩一步", "玩一下，不要抢我的鼠标"):
            self.assertTrue(harness.choose(text).single)
            self.assertFalse(screen_intent.wants_pointer(text))
        for text in ("点击工具栏", "在前台点击工具栏", "操作当前窗口的按钮"):
            self.assertEqual(harness.choose(text).kind, "desktop")
            self.assertFalse(screen_intent.wants_pointer(text))

    def test_never_deliver_by_mention_or_negation(self):
        for text in (
            "微信里有文件传输助手",
            "不要微信发送给文件传输助手",
            "怎么用微信发送给文件传输助手？",
            "发给其他人，并打开微信文件传输助手",
        ):
            self.assertFalse(harness.asks_for_delivery(text))
        self.assertTrue(harness.asks_for_delivery("整理成文件，微信发送给文件传输助手。"))

    def test_long_run_is_bounded_with_initial_goal_and_latest_evidence(self):
        state = harness.RunState(harness.choose("自己玩一局"))
        for index in range(10000):
            state.view(bytes([index % 256]) * 10)
            state.remember(Proposal("wait", str(index), checkpoint=f"stage{index}"))
        self.assertEqual(state.turns, 10000)
        self.assertEqual(len(state.recent), 5)
        packet = state.packet()
        self.assertEqual(packet["进展摘要"][0], "stage0")
        self.assertEqual(packet["进展摘要"][-1], "stage9999")
        self.assertLess(len(json.dumps(packet)), 1000)

    def test_window_memory_isolated_and_bounded(self):
        bank = Memory()
        prefs = Preferences(memory=2)
        for scope in range(500):
            bank.add(("desktop", scope), prefs, f"hello{scope}", "ok")
        self.assertLessEqual(len(bank.turns), 16)
        self.assertFalse(bank.context(("desktop", 0), prefs))
        self.assertEqual(bank.context(("desktop", 498), prefs)[0]["口述"], "hello498")

    def test_direction_normalization_requires_no_conflicting_fields(self):
        raw = '{"action":"up","key":"up","message":"top"}'
        self.assertEqual(parse_proposal(raw, visual_step=True).program.source, "press('up')")
        with self.assertRaises(UserError):
            parse_proposal(raw)
        for bad in (
            raw.replace('"key":"up"', '"key":"down"'),
            raw + " trailing",
            raw.replace('"message"', '"code":"x","message"'),
        ):
            with self.assertRaises(UserError):
                parse_proposal(bad, visual_step=True)


class Play(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Initialize Qt on the main thread before worker threads encode the first JPEG.
        cls.app = QApplication.instance() or QApplication([])

    async def asyncSetUp(self):
        self.screen = Mock()
        self.screen.name.return_value = "Synthetic display"
        self.screen.geometry.return_value = QRect(0, 0, 128, 80)
        self.second = Mock()
        self.second.name.return_value = "Synthetic secondary display"
        self.second.geometry.return_value = QRect(-128, 0, 128, 80)
        self.expected_screen = self.screen
        for module in (
            "skydive.session",
            "skydive.workflow",
            "skydive.desktop",
            "skydive.screenshots",
        ):
            gui = self.enterContext(patch(module + ".QGuiApplication"))
            gui.screens.return_value = [self.screen, self.second]
            gui.primaryScreen.return_value = self.screen
        for widget in ("Canvas", "Attention"):
            self.enterContext(patch("skydive.session." + widget))
        self.island = Mock()
        self.session = Session(self.island, Mock(), "test")
        self.focus = self.enterContext(patch.object(desktop, "foreground", return_value=10))
        self.enterContext(patch.object(desktop, "pointed_screen", return_value=self.screen))
        self.cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.cursor.pos.return_value = QPoint(8, 8)
        self.pointer = self.enterContext(patch.object(desktop, "Pointer")).return_value
        self.capture = self.enterContext(
            patch.object(desktop, "capture", return_value=self.frame(40))
        )
        self.native_execute = desktop.execute
        self.execute = self.enterContext(patch.object(desktop, "execute", new_callable=AsyncMock))
        self.bind = self.enterContext(
            patch(
                "skydive.window_target.bind",
                side_effect=AssertionError("unexpected window binding"),
            )
        )
        self.chat = self.enterContext(patch.object(DeepSeek, "_chat"))
        self.python = self.enterContext(patch("skydive.workflow.run_python"))

    async def asyncTearDown(self):
        self.session.stop()
        self.cursor.setPos.assert_not_called()
        self.bind.assert_not_called()
        self.python.assert_not_called()
        for grab in self.capture.call_args_list:
            self.assertEqual(grab.args, (self.expected_screen,))

    def frame(self, value):
        image = QImage(128, 80, QImage.Format.Format_RGB32)
        image.fill(0xFF000000 + 0x010101 * value)
        return desktop.Frame(self.expected_screen.geometry(), self.expected_screen, image)

    async def submit(self, goal):
        self.session.submit_text(goal)
        await asyncio.wait_for(self.session.task, 4)
        return self.island.show_state.call_args.args[2]

    async def test_greet_and_question_never_capture(self):
        self.assertIn("你好", await self.submit("你好"))
        self.chat.assert_not_awaited()
        self.chat.return_value = '{"message":"介绍"}'
        self.assertEqual(await self.submit("你是谁？"), "介绍")
        self.assertEqual(len(self.chat.await_args.args), 3)
        self.capture.assert_not_called()

    async def test_named_and_default_browser_use_native_new_window(self):
        with (
            patch("skydive.applications.default_browser", return_value="registered"),
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
            patch("skydive.applications.open_app", return_value=Mock(handle=20)) as launch,
        ):
            for text, expected in (
                ("帮我打开浏览器", "浏览器"),
                ("帮我打开edge浏览器", "Edge"),
                ("再开一个Firefox浏览器", "Firefox"),
            ):
                result = await self.submit(text)
                self.assertEqual(result, f"已打开 {expected}")
                self.assertEqual(launch.await_args.args, (expected,))
                self.assertTrue(launch.await_args.kwargs["new_window"])
        self.chat.assert_not_awaited()
        self.capture.assert_not_called()

    async def test_open_then_play_recovers_missing_window_and_hands_off_on_actual_input(self):
        self.chat.side_effect = [
            '{"action":"switch","app":"Puzzle","message":"查找窗口"}',
            '{"action":"web_search","query":"Puzzle","message":"搜索"}',
            '{"action":"key","key":"ArrowLeft","playing":true,"message":"移动一步"}',
            '{"action":"done","message":"已移动"}',
        ]
        with (
            patch("skydive.windows.windows", return_value=[]),
            patch("skydive.applications.resolve", return_value=None),
            patch("skydive.applications.foreground_name", return_value="Edge"),
            patch("skydive.running_apps.browser_frame", return_value=True),
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
        ):
            result = await self.submit("帮我打开Puzzle的窗口，然后开始玩")
        self.assertEqual(result, "已移动")
        self.assertEqual(self.execute.await_count, 2)
        first, second = (call.args[0] for call in self.execute.await_args_list)
        self.assertIn("search?q=Puzzle", first.url)
        self.assertEqual(second.program.source, "press('left')")
        feedback = self.chat.await_args_list[1].args[1]["工作记忆"]
        self.assertTrue(feedback["纠错"])
        self.assertEqual(feedback["本机线索"]["同名窗口数"], 0)
        self.assertIn("目标", self.chat.await_args_list[-1].args[1])

    async def test_account_goal_focus_before_frame_and_continue_until_handoff(self):
        def launched(*args, **kwargs):
            self.capture.assert_not_called()
            self.focus.return_value = 20
            return Mock(handle=20)

        self.chat.side_effect = [
            '{"action":"click","x":65,"y":880,"message":"打开菜单"}',
            '{"action":"click","x":90,"y":730,"message":"退出账号","checkpoint":"已确认菜单"}',
            '{"action":"click","x":410,"y":490,"message":"重新登录"}',
            '{"action":"done","message":"请在手机上确认登录"}',
        ]
        with (
            patch("skydive.narrator.narrate", return_value=""),
            patch("skydive.applications.open_app", side_effect=launched) as launch,
            patch("skydive.applications.foreground_name", return_value="微信"),
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
        ):
            result = await self.submit("帮我退出我的微信然后重新登录")
        self.assertEqual(result, "请在手机上确认登录")
        self.assertEqual(launch.await_args.args, ("微信",))
        self.assertIn("扫码", self.chat.await_args_list[0].args[0])
        self.assertEqual(self.execute.await_count, 3)
        self.assertTrue(all(call.args[2] == 20 for call in self.execute.await_args_list))

    async def test_invalid_group_is_corrected_without_partial_input(self):
        self.chat.side_effect = [
            '{"action":"sequence","commands":[["move_to",120,1010],["click"]],"message":"定位"}',
            '{"action":"sequence","commands":[["press","ctrl+l"]],"message":"聚焦"}',
            '{"action":"type","text":"天气","message":"输入"}',
            '{"action":"sequence","commands":[["press","enter"]],"message":"提交"}',
            '{"action":"done","message":"搜索已提交"}',
        ]
        with patch("skydive.applications.foreground_name", return_value="Edge"):
            result = await self.submit("在浏览器里搜索天气")
        self.assertEqual(result, "搜索已提交")
        self.assertEqual(self.execute.await_count, 3)
        self.assertEqual(self.execute.await_args_list[0].args[0].action, "address_bar")
        self.assertEqual(self.execute.await_args.args[0].program.body[0].args, ("enter",))
        self.assertIn("0~1000", self.chat.await_args_list[1].args[1]["工作记忆"]["上段执行"])

    async def test_failure_is_bounded_and_next_turn_knows_the_attempt(self):
        self.chat.return_value = '{"action":"click","x":9000,"y":0,"message":"点"}'
        self.assertIn("0~1000", await self.submit("点击第三个按钮"))
        self.assertEqual(self.chat.await_count, 3)
        self.execute.assert_not_called()
        self.chat.return_value = '{"action":"done","message":"目标不存在"}'
        await self.submit("再试一次")
        prior = self.chat.await_args.args[1]["已结束的最近对话"][-1]
        self.assertEqual(prior["口述"], "点击第三个按钮")
        self.assertIn("未完成", prior["结果"])

    async def test_exposed_background_window_is_focused_and_reobserved_before_click(self):
        target = Mock(handle=31)
        self.chat.side_effect = [
            '{"action":"click","x":85,"y":60,"message":"定位按钮"}',
            '{"action":"click","x":140,"y":140,"message":"按新画面点击"}',
            '{"action":"done","message":"已点击"}',
        ]

        async def activate(window):
            self.execute.assert_not_awaited()
            self.focus.return_value = window.handle

        with (
            patch("skydive.windows.inactive_window", side_effect=[target, None]),
            patch("skydive.windows.activate", side_effect=activate) as focus,
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
            patch("skydive.narrator.narrate", return_value=""),
        ):
            result = await self.submit("点一下左侧的按钮")
        self.assertEqual(result, "已点击")
        focus.assert_awaited_once_with(target)
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].point, (140, 140))
        self.assertEqual(self.execute.await_args.args[2], 31)

    async def test_compute_has_no_surface_or_screen(self):
        self.chat.return_value = (
            '{"action":"python","message":"求和","code":"print(2)","seconds":1}'
        )
        with patch("skydive.services.run_python", return_value="2") as run:
            self.assertEqual(await self.submit("帮我计算一加一"), "2")
            run.assert_awaited_once()
        self.assertEqual(len(self.chat.await_args.args), 3)
        self.capture.assert_not_called()

    async def test_title_decoy_does_not_replace_named_app_or_receive_a_coordinate_click(self):
        self.chat.side_effect = [
            '{"action":"switch","app":"WeChat","message":"切换"}',
            '{"action":"done","message":"已切到微信"}',
        ]
        with (
            patch("skydive.workflow.windows.find_window") as find,
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
            patch("skydive.applications.open_app", return_value=Mock(handle=20)) as launch,
        ):
            result = await self.submit("请在微信里看看当前画面")
        launch.assert_awaited_once_with(
            "微信", creative=self.session.creative, present=True, reuse_only=True
        )
        find.assert_not_called()
        self.execute.assert_not_called()
        self.assertEqual(result, "已切到微信")
        self.assertEqual(self.capture.call_count, 2)

    async def test_tray_neighbour_prediction_never_clicks_the_wrong_app(self):
        from skydive import shell_apps, taskbar

        self.screen.availableGeometry.return_value = QRect(0, 0, 128, 74)
        self.chat.side_effect = [
            '{"action":"click","x":795,"y":975,"message":"找到微信"}',
            '{"action":"done","message":"已切到微信"}',
        ]
        icons = [
            shell_apps.Item("Steam", (100, 74, 104, 80), "tray"),
            shell_apps.Item("微信", (104, 74, 108, 80), "tray"),
        ]
        with (
            patch.object(taskbar, "sys", platform="win32"),
            patch.object(shell_apps, "items", return_value=icons),
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
            patch("skydive.applications.open_app", return_value=Mock(handle=20)) as launch,
        ):
            # A direct command skips the model. Exercise the visual planner too.
            result = await self.submit("先找一下任务栏上 Steam 旁边的微信图标，再点开它")
        self.assertEqual(result, "已切到微信")
        launch.assert_awaited_once_with(
            "微信", creative=self.session.creative, present=True, reuse_only=True
        )
        memory = self.chat.await_args_list[0].args[1]["工作记忆"]
        self.assertEqual(memory["系统图标中心"], {"微信": [["托盘", 835, 975]]})
        self.execute.assert_not_called()

    async def test_application_switch_inside_one_goal_updates_focus_between_actions(self):
        self.capture.side_effect = [self.frame(c) for c in (40, 40, 90, 90, 140)]
        self.chat.side_effect = [
            '{"action":"click","x":750,"y":980,"message":"打开任务栏图标"}',
            '{"action":"click","x":125,"y":210,"message":"点击面板按钮"}',
            '{"action":"done","message":"完成"}',
        ]

        async def clicked(*args):
            self.assertTrue(self.pointer.pinned)
            self.pointer.hide.assert_not_called()
            self.focus.return_value += 10

        self.execute.side_effect = clicked
        self.assertEqual(await self.submit("点击任务栏图标，再点击新面板里的按钮"), "完成")
        self.assertEqual([c.args[2] for c in self.execute.await_args_list], [10, 20])
        self.assertEqual(self.session.focus, 30)
        self.assertEqual(self.chat.await_count, 3)
        self.assertFalse(self.pointer.pinned)
        self.pointer.hide.assert_called_once()

    async def test_unrequested_export_never_replays_old_frame_and_bounds_corrections(self):
        self.chat.return_value = '{"action":"screenshot","message":"查看当前画面"}'
        frames = [self.frame(40), self.frame(80), self.frame(120)]
        self.capture.side_effect = frames
        with patch("skydive.screenshots.take") as export:
            self.assertIn("当前画面已提供", await self.submit("看看我的桌面上有什么"))
        self.assertEqual(self.island.show_state.call_args.args[1], "error")
        export.assert_not_called()
        self.execute.assert_not_awaited()
        self.assertEqual(self.capture.call_count, 3)
        self.assertEqual(self.chat.await_count, 3)
        for call, frame in zip(self.chat.await_args_list, frames, strict=True):
            self.assertNotIn("screenshot", call.args[0])
            self.assertEqual(call.args[-1], [frame.jpeg()])
        self.assertEqual(self.chat.await_args.args[1]["工作记忆"]["纠错"], 2)

    async def test_recover_from_export_request_by_describing_visible_screen(self):
        self.chat.side_effect = [
            '{"action":"screenshot","message":"查看画面"}',
            '{"action":"done","message":"看到了一个表格"}',
        ]
        with patch("skydive.screenshots.take") as export:
            self.assertEqual(await self.submit("看一下屏幕"), "看到了一个表格")
        export.assert_not_called()
        self.execute.assert_not_awaited()
        self.assertIn("当前画面已提供", self.chat.await_args.args[1]["工作记忆"]["上段执行"])

    async def test_real_move_requires_explicit_request(self):
        self.chat.return_value = '{"action":"move","x":250,"y":850,"message":"移动"}'
        with patch.object(desktop, "move_pointer") as move:
            self.assertEqual(await self.submit("把我的鼠标移动到桌面图标旁边"), "已移动系统鼠标")
        move.assert_awaited_once()
        self.assertEqual(move.await_args.args[2], (250, 850))
        self.assertTrue(move.await_args.kwargs["physical"])
        self.execute.assert_not_awaited()

    async def test_single_move_fresh_frame_then_verify_without_second_call(self):
        self.capture.side_effect = [self.frame(40), self.frame(40), self.frame(90)]
        self.chat.return_value = '{"action":"key","key":"up","message":"上方可达"}'
        result = await self.submit("根据画面玩一步")
        self.assertIn("已更新", result)
        self.chat.assert_awaited_once()
        self.assertEqual(self.chat.await_args.args[-1], [self.frame(40).jpeg()])
        self.assertEqual(self.chat.await_args.args[1]["输入方式"], "桌面前台")
        self.execute.assert_awaited_once()
        proposal, frame, focus = self.execute.await_args.args[:3]
        self.assertEqual(proposal.program.source, "press('up')")
        self.assertIs(frame.screen, self.screen)
        self.assertEqual(focus, 10)
        self.assertEqual(self.capture.call_count, 3)
        self.pointer.show_at.assert_called()
        self.pointer.hide.assert_called()
        self.assertFalse(self.pointer.pinned)

    async def test_background_wording_still_uses_visible_desktop_and_one_input_per_frame(self):
        self.expected_screen = self.second
        # These three fixtures are the decision, pre-input check and next decision.
        # Keep the independent live sampler from consuming a fixture on a slow CI tick.
        self.enterContext(patch("skydive.workflow.Workflow.local_frame", return_value=None))
        self.capture.side_effect = [self.frame(40), self.frame(40), self.frame(90)]
        self.chat.side_effect = [
            json.dumps(
                {
                    "action": "script",
                    "code": "press('up')\npress('left')",
                    "seconds": 5,
                    "message": "上方空位",
                }
            ),
            '{"action":"done","message":"已到达"}',
        ]
        self.assertEqual(await self.submit("请在副屏后台自己玩一局"), "已到达")
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].program.source, "press('up')")
        self.assertIs(self.execute.await_args.args[1].screen, self.second)
        self.assertIs(self.session.origin.screen, self.screen)
        self.assertIs(self.session.screen, self.second)
        calls = self.chat.await_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[1]["输入方式"], "桌面前台")
        self.assertNotEqual(calls[0].args[-1], calls[1].args[-1])
        self.assertIn("已变化", calls[1].args[1]["刚做过"][0]["反馈"])
        self.assertEqual(self.capture.call_count, 3)

    async def test_play_rejects_python_and_only_processes_a_click_on_a_new_request(self):
        self.chat.side_effect = [
            '{"action":"python","code":"print(1)","seconds":20,"message":"试试"}',
            '{"action":"right_click","x":210,"y":31,"message":"可见的地图目标"}',
        ]
        self.assertIn("请根据游戏画面", await self.submit("玩一步"))
        self.assertEqual(self.island.show_state.call_args.args[1], "error")
        self.chat.assert_awaited_once()
        self.capture.assert_called_once()
        self.python.assert_not_called()
        self.execute.assert_not_awaited()
        self.capture.return_value = self.frame(90)
        self.assertIn("暂未变化", await self.submit("玩一步"))
        self.assertEqual(self.chat.await_count, 2)
        self.assertEqual(self.chat.await_args.args[-1], [self.frame(90).jpeg()])
        self.assertNotIn("格式反馈", self.chat.await_args.args[1])
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].point, (210, 31))

    async def test_group_is_one_dispatch_and_one_visual_followup_even_after_a_transient(self):
        self.chat.side_effect = [
            json.dumps(
                {
                    "action": "sequence",
                    "message": "已看到目标",
                    "commands": [["move_to", 260, 320], ["click", "right"], ["press", "a"]],
                }
            ),
            '{"action":"done","message":"已经恢复"}',
        ]
        sampled = asyncio.Event()
        temporary = self.frame(175)
        final = self.frame(40)
        in_progress = False

        def capture(screen):
            if in_progress:
                sampled.set()
                return temporary
            return final

        async def execute(proposal, *_):
            nonlocal in_progress
            self.assertEqual(proposal.action, "sequence")
            self.assertEqual([c.name for c in proposal.program.body], ["move_to", "click", "press"])
            in_progress = True
            await asyncio.wait_for(sampled.wait(), 1.5)
            await asyncio.sleep(0.05)
            self.chat.assert_awaited_once()
            in_progress = False
            return 3, False

        self.capture.side_effect = capture
        self.execute.side_effect = execute
        self.assertEqual(await self.submit("自己玩一局"), "已经恢复")
        self.execute.assert_awaited_once()
        self.assertEqual(self.chat.await_count, 2)
        packet = self.chat.await_args.args
        self.assertEqual(packet[-1], [temporary.jpeg(), final.jpeg()])
        self.assertIn("3 次输入", packet[1]["工作记忆"]["上段执行"])
        self.assertEqual(len(packet[1]["刚做过"]), 1)

    async def test_explicit_one_move_never_expands_into_a_group(self):
        self.chat.side_effect = [
            '{"action":"sequence","message":"前进","commands":[["press","a"],["press","b"]]}',
            '{"action":"key","key":"a","message":"前进"}',
        ]
        self.assertIn("用户只要求一步", await self.submit("只玩一步"))
        self.assertEqual(self.island.show_state.call_args.args[1], "error")
        self.chat.assert_awaited_once()
        self.capture.assert_called_once()
        self.execute.assert_not_awaited()
        self.capture.return_value = self.frame(90)
        self.assertIn("暂未变化", await self.submit("只玩一步"))
        self.assertEqual(self.chat.await_count, 2)
        self.assertEqual(self.chat.await_args.args[-1], [self.frame(90).jpeg()])
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].program.source, "press('a')")
        self.assertNotIn("格式反馈", self.chat.await_args.args[1])

    async def test_flash_while_planning_survives_until_next_decision(self):
        base = self.frame(40)
        flash = self.frame(40)
        flash.image.fill(0xFF282828)
        for y in range(18, 36):
            for x in range(22, 64):
                flash.image.setPixel(x, y, 0xFFFFFFFF)
        sampled = asyncio.Event()
        visible = False

        def capture(screen):
            if visible:
                sampled.set()
                return flash
            return base

        async def model(rule, payload, tokens, images):
            nonlocal visible
            if self.chat.await_count == 1:
                visible = True
                await asyncio.wait_for(sampled.wait(), 1.5)
                visible = False
                self.assertEqual(images, [base.jpeg()])
                return '{"action":"key","key":"a","message":"前进"}'
            self.assertEqual(images, [flash.jpeg(), base.jpeg()])
            before, current = payload["工作记忆"]["各帧相对当前毫秒"]
            self.assertLess(before, 0)
            self.assertEqual(current, 0)
            return '{"action":"done","message":"提示消失"}'

        self.chat.side_effect = model
        self.capture.side_effect = capture
        self.assertEqual(await self.submit("自己玩一局"), "提示消失")
        self.assertEqual(self.chat.await_count, 2)
        self.execute.assert_awaited_once()
        self.assertIsNone(self.session.viewer)
        count = self.capture.call_count
        await asyncio.sleep(0.12)
        self.assertEqual(count, self.capture.call_count)

    async def test_disabled_sampling_during_model_wait(self):
        self.session.configure(Preferences(watch=False))

        async def paused(*args):
            await asyncio.sleep(0.18)
            return '{"action":"done","message":"结束"}'

        self.chat.side_effect = paused
        self.assertEqual(await self.submit("自己玩一局"), "结束")
        self.capture.assert_called_once()

    async def test_scene_change_stops_remaining_inputs_and_reports_partial_result(self):
        self.chat.side_effect = [
            '{"action":"sequence","message":"前进","commands":[["press","a"],["press","b"]]}',
            '{"action":"done","message":"切换场景"}',
        ]
        sent = []

        async def dispatch(proposal, frame, focus, progress, pace, guard):
            guard.before_input("press")
            sent.append("a")
            guard.on_input()
            self.capture.return_value = self.frame(238)
            async with asyncio.timeout(1.5):
                while not self.session.viewer.live.cut:
                    await asyncio.sleep(0.01)
            guard.before_input("press")
            sent.append("b")

        self.execute.side_effect = dispatch
        self.assertEqual(await self.submit("自己玩一局"), "切换场景")
        self.assertEqual(sent, ["a"])
        memory = self.chat.await_args.args[1]["工作记忆"]
        self.assertIn("已发出 1 次", memory["上段执行"])
        self.assertNotIn("反馈", memory)
        self.assertEqual(memory["重试次数"], 1)

    async def test_stale_frame_replans_before_acting(self):
        self.capture.side_effect = [self.frame(30), self.frame(220), self.frame(220)]
        self.chat.side_effect = [
            '{"action":"click","x":100,"y":150,"message":"按钮"}',
            '{"action":"done","message":"界面已变"}',
        ]
        self.assertEqual(await self.submit("自己玩一局"), "界面已变")
        self.assertIn("没有执行", self.chat.await_args.args[1]["工作记忆"]["反馈"])
        self.execute.assert_not_called()

    async def test_focus_change_replaces_stale_decision_and_keeps_original_goal(self):
        async def switched(rule, payload, tokens, frames):
            if self.chat.await_count == 1:
                self.focus.return_value = 20
                self.capture.return_value = self.frame(160)
                return '{"action":"key","key":"w","message":"前进"}'
            self.assertEqual(payload["目标"], "玩一步")
            event = payload["工作记忆"]["焦点事件"]
            self.assertEqual(event["阶段"], "规划中")
            self.assertEqual(event["已发出输入"], 0)
            self.assertEqual(event["类型"], "前台窗口变化")
            self.assertEqual(frames, [self.frame(160).jpeg()])
            return '{"action":"key","key":"left","message":"左移"}'

        self.chat.side_effect = switched
        self.assertIn("左移", await self.submit("玩一步"))
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[2], 20)
        self.assertEqual(self.execute.await_args.args[0].program.source, "press('left')")

    async def test_popup_during_batch_cancels_remaining_keys_and_resumes_from_new_frame(self):
        self.chat.side_effect = [
            '{"action":"sequence","message":"移动","commands":[["press","a"],["press","b"]]}',
            '{"action":"click","message":"关闭遮挡","x":700,"y":600}',
            '{"action":"key","message":"继续","key":"left"}',
            '{"action":"done","message":"完成"}',
        ]
        sent = []

        async def execute(proposal, frame, focus, progress, pace, guard):
            sent.append((proposal.action, focus))
            guard.on_input()
            if proposal.action == "sequence":
                self.focus.return_value = 20
                self.capture.return_value = self.frame(175)
                inputs = desktop.DesktopInput(frame, focus, pace, guard)
                inputs.check_focus()
                self.fail("old sequence continued after focus loss")
            elif proposal.action == "click":
                self.focus.return_value = 10
                self.capture.return_value = self.frame(50)
            else:
                self.capture.return_value = self.frame(110)

        self.execute.side_effect = execute
        with patch("skydive.applications.foreground_name", return_value="Edge"):
            self.assertEqual(await self.submit("自己玩一局"), "完成")
        self.assertEqual(sent, [("sequence", 10), ("click", 20), ("script", 10)])
        popup = self.chat.await_args_list[1].args[1]["工作记忆"]
        self.assertEqual(popup["焦点事件"]["阶段"], "执行中")
        self.assertEqual(popup["焦点事件"]["已发出输入"], 1)
        self.assertEqual(popup["焦点事件"]["当前"], "Edge")
        self.assertNotIn("纠错", popup)
        self.assertNotIn("重试次数", popup)
        self.assertEqual(self.chat.await_args_list[1].args[-1], [self.frame(175).jpeg()])
        after = self.chat.await_args_list[2].args[1]
        self.assertEqual(after["工作记忆"]["焦点事件"]["阶段"], "动作后")
        self.assertEqual([p["action"] for p in after["刚做过"]], ["click"])
        self.assertNotIn("焦点事件", self.chat.await_args.args[1]["工作记忆"])

    async def test_static_scene_reports_evidence_and_keeps_planning(self):
        self.session.configure(Preferences(watch=False))
        self.chat.side_effect = [
            *['{"action":"wait","message":"正在加载"}'] * 7,
            '{"action":"key","key":"up","message":"开始"}',
            '{"action":"done","message":"已完成"}',
        ]
        self.assertEqual(await self.submit("自己玩一局"), "已完成")
        self.assertEqual(self.chat.await_count, 9)
        self.execute.assert_awaited_once()
        payload = self.chat.await_args_list[7].args[1]
        self.assertEqual(payload["工作记忆"]["连续静帧"], 7)
        self.assertIn("画面相似", self.chat.await_args_list[7].args[0])

    async def test_authorized_game_inputs_are_not_stopped_by_five_static_frames(self):
        self.session.configure(Preferences(watch=False))
        self.chat.side_effect = [
            *['{"action":"key","key":"right","message":"前进"}'] * 6,
            '{"action":"done","message":"结束"}',
        ]
        self.assertEqual(await self.submit("自己玩一局"), "结束")
        self.assertEqual(self.execute.await_count, 6)
        memory = self.chat.await_args.args[1]["工作记忆"]
        self.assertEqual(memory["连续静帧"], 6)
        self.assertIn("画面未明显变化的输入", memory)

    async def test_plain_key_has_one_tap_even_on_static_page_and_duplicate_model_output(self):
        requests = [
            ("在2048页面帮我按上", "up", '{"action":"key","key":"up","message":"上移"}'),
            (
                "帮我按回车",
                "enter",
                '{"action":"sequence","message":"确认","commands":[["press","enter"],["press","enter"]]}',
            ),
            (
                "在演示页面按右方向键",
                "right",
                json.dumps(
                    {
                        "action": "script",
                        "message": "翻页",
                        "seconds": 10,
                        "code": "for i in range(8):\n    press('right')",
                    }
                ),
            ),
        ]
        self.execute.side_effect = self.native_execute
        with (
            patch("skydive.narrator.narrate", return_value=""),
            patch("pynput.keyboard.Controller") as keyboard,
        ):
            from pynput.keyboard import Key

            for text, key, raw in requests:
                with self.subTest(text=text):
                    keyboard.reset_mock()
                    self.chat.reset_mock()
                    self.execute.reset_mock()
                    self.chat.return_value = raw
                    self.assertIn("暂未变化", await self.submit(text))
                    self.chat.assert_awaited_once()
                    self.execute.assert_awaited_once()
                    program = self.execute.await_args.args[0].program
                    self.assertEqual(len(program.body), 1)
                    self.assertEqual(program.body[0].args, (key,))
                    keyboard.return_value.tap.assert_called_once_with(getattr(Key, key))

    async def test_key_interrupting_autoplay_gets_a_fresh_one_tap_budget(self):
        entered = asyncio.Event()

        async def plan(rule, payload, *args, **kwargs):
            if not entered.is_set():
                entered.set()
                await asyncio.Future()
            self.assertEqual(payload["工作记忆"]["目标按键"], "up")
            return '{"action":"key","key":"up","message":"向上"}'

        self.chat.side_effect = plan
        with patch("skydive.narrator.narrate", return_value=""):
            self.session.submit_text("自己玩一局")
            job = self.session.task
            await asyncio.wait_for(entered.wait(), 2)
            self.session.submit_text("帮我按上")
            await asyncio.wait_for(job, 3)
        self.execute.assert_awaited_once()
        self.assertEqual(self.execute.await_args.args[0].program.source, "press('up')")

    async def test_focus_loss_inside_dispatch_cannot_replay_a_committed_key(self):
        self.chat.side_effect = [
            '{"action":"key","key":"up","message":"向上"}',
            '{"action":"key","key":"up","message":"再试"}',
        ]

        async def interrupted(proposal, frame, focus, progress, pace, guard):
            guard.on_input()
            self.focus.return_value = 20
            desktop.DesktopInput(frame, focus, pace, guard).check_focus()

        self.execute.side_effect = interrupted
        with patch("skydive.narrator.narrate", return_value=""):
            self.assertIn("未追加操作", await self.submit("在页面上按上"))
        self.execute.assert_awaited_once()
        memory = self.chat.await_args.args[1]["工作记忆"]
        self.assertTrue(memory["本步已输入"])
        self.assertEqual(memory["焦点事件"]["阶段"], "执行中")

    async def test_search_is_shared_by_followups_and_reads_visible_results(self):
        self.chat.side_effect = [
            '{"message":"你想查哪个城市？"}',
            '{"action":"web_search","query":"深圳 今天 天气"}',
            '{"action":"done","message":"查询结果已核对"}',
        ]
        with (
            patch("skydive.narrator.narrate", return_value=""),
            patch("skydive.desktop.open_url") as open_url,
            patch("skydive.applications.foreground_name", return_value="Edge"),
            patch("skydive.running_apps.browser_frame", return_value=True),
            patch("skydive.workflow.viewport.target_screen", return_value=self.screen),
        ):
            self.assertEqual(await self.submit("今天的天气怎么样"), "你想查哪个城市？")
            self.capture.assert_not_called()
            self.assertEqual(await self.submit("深圳"), "查询结果已核对")
        open_url.assert_called_once()
        self.assertIn("search?q=", open_url.call_args.args[0])
        memory = self.chat.await_args.args[1]["工作记忆"]
        self.assertTrue(memory["公开查询"])
        self.assertEqual(self.chat.await_args.args[1]["已执行"][0]["text"], "深圳 今天 天气")
        self.execute.assert_not_called()

    async def test_child_popup_and_preparatory_click_do_not_consume_user_move(self):
        control = Mock(return_value=85101)

        async def plan(rule, payload, tokens, frames):
            if self.chat.await_count == 1:
                control.return_value = 85102
                return '{"action":"done","message":"过期的完成消息"}'
            if self.chat.await_count == 2:
                event = payload["工作记忆"]["焦点事件"]
                self.assertEqual(event["类型"], "控件焦点变化")
                self.assertNotIn("85102", str(payload))
                self.assertIn("prepare:true", rule)
                return '{"action":"click","message":"稍后","prepare":true,"x":600,"y":710}'
            self.assertIn("焦点事件", payload["工作记忆"])
            return '{"action":"key","key":"left","message":"左移"}'

        async def act(proposal, *args):
            if proposal.prepare:
                control.return_value = 85101
                self.capture.return_value = self.frame(195)

        self.chat.side_effect = plan
        self.execute.side_effect = act
        with patch("skydive.window_input.foreground_control", control):
            self.assertIn("左移", await self.submit("玩一步"))
        self.assertEqual(self.chat.await_count, 3)
        self.assertEqual(
            [c.args[0].action for c in self.execute.await_args_list], ["click", "script"]
        )

    async def test_single_input_that_opens_a_window_is_verified_without_a_second_move(self):
        self.chat.side_effect = [
            '{"action":"key","key":"up","message":"上移"}',
            '{"action":"key","key":"down","message":"下移"}',
        ]

        async def sent(proposal, frame, focus, progress, pace, guard):
            guard.on_input()
            self.focus.return_value = 11

        self.execute.side_effect = sent
        self.assertIn("未追加操作", await self.submit("玩一步"))
        self.execute.assert_awaited_once()
        memory = self.chat.await_args.args[1]["工作记忆"]
        self.assertTrue(memory["本步已输入"])
        self.assertEqual(memory["焦点事件"]["已发出输入"], 1)

    async def test_focus_monitor_releases_held_input_before_next_decision(self):
        released = asyncio.Event()

        async def drag(proposal, frame, focus, progress, pace, guard):
            guard.held_focus = focus
            guard.on_input()
            try:
                self.focus.return_value = 13
                await asyncio.Future()
            finally:
                guard.held_focus = None
                released.set()

        async def plan(rule, payload, tokens, frames):
            if self.chat.await_count == 1:
                return '{"action":"click","x":100,"y":110,"message":"操作"}'
            self.assertTrue(released.is_set())
            self.assertEqual(payload["工作记忆"]["焦点事件"]["已发出输入"], 1)
            return '{"action":"done","message":"新窗口已显示"}'

        self.execute.side_effect = drag
        self.chat.side_effect = plan
        self.assertEqual(await self.submit("自己玩一局"), "新窗口已显示")
        self.execute.assert_awaited_once()

    async def test_real_takeover_still_stops_instead_of_replanning(self):
        self.chat.return_value = '{"action":"click","x":140,"y":160,"message":"点击"}'

        async def takeover(proposal, frame, focus, progress, pace, guard):
            self.focus.return_value = 11
            guard.interrupted = True
            guard.check()

        self.execute.side_effect = takeover
        self.assertIn("交还鼠标", await self.submit("自己玩一局"))
        self.chat.assert_awaited_once()
        self.execute.assert_awaited_once()

    async def test_new_direction_cancels_older_model_call_without_resetting_match(self):
        entered = asyncio.Event()
        cancelled = asyncio.Event()

        async def steer(rule, payload, *args):
            if not entered.is_set():
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            if "临时要求" in payload["工作记忆"]:
                self.assertEqual(payload["工作记忆"]["临时要求"], "先买个大帽，然后走下路")
                return '{"action":"done","steering_complete":true,"message":"新目标已完成"}'
            self.assertIn("自己玩一局", payload["目标"])
            return '{"action":"done","message":"终局"}'

        self.chat.side_effect = steer
        self.session.submit_text("自己玩一局")
        job = self.session.task
        await asyncio.wait_for(entered.wait(), 1)
        self.session.submit_text("先买个大帽，然后走下路")
        await asyncio.wait_for(job, 2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.island.show_state.call_args.args[2], "终局")
        self.execute.assert_not_called()

    async def test_desktop_and_2048_mid_task_steering_preserve_history_and_overlay(self):
        acting = asyncio.Event()
        resume_act = asyncio.Event()

        async def during_click(*args):
            acting.set()
            await resume_act.wait()

        async def steer_desktop(rule, payload, *args):
            if "临时要求" in payload.get("工作记忆", {}):
                self.assertEqual(payload["工作记忆"]["临时要求"], "顺便把标题加下划线")
                self.assertEqual(len(payload["已执行"]), 1)
                self.assertEqual(payload["已执行"][0]["action"], "click")
                return '{"action":"done","message":"已完成编辑与加下划线"}'
            return '{"action":"click","x":300,"y":200,"message":"点击正文"}'

        self.execute.side_effect = during_click
        self.chat.side_effect = steer_desktop
        self.session.submit_text("帮我在页面撰写邮件")
        job = self.session.task
        await asyncio.wait_for(acting.wait(), 1)
        self.session.drawing = "ring(500,500,40)"
        self.session.canvas.clear.reset_mock()
        self.session.submit_text("顺便把标题加下划线")
        self.session.canvas.clear.assert_not_called()
        resume_act.set()
        await asyncio.wait_for(job, 2)
        self.assertEqual(self.island.show_state.call_args.args[2], "已完成编辑与加下划线")
        self.execute.side_effect = None

        # Verify 2048 strategy phrase steers continuous play directly without MOBA verbs.
        entered = asyncio.Event()

        async def steer_2048(rule, payload, *args):
            if not entered.is_set():
                entered.set()
                await asyncio.Future()
            self.assertEqual(payload["工作记忆"]["临时要求"], "把大数放左下角")
            return '{"action":"done","message":"按左下角策略完成"}'

        self.chat.side_effect = steer_2048
        self.session.submit_text("自己玩")
        job = self.session.task
        await asyncio.wait_for(entered.wait(), 1)
        self.session.submit_text("把大数放左下角")
        await asyncio.wait_for(job, 2)
        self.assertEqual(self.island.show_state.call_args.args[2], "按左下角策略完成")

    async def test_esc_preempts_pending_plan(self):
        entered = asyncio.Event()

        async def stalled(*args):
            entered.set()
            await asyncio.Future()

        self.chat.side_effect = stalled
        self.session.submit_text("自己玩一局")
        job = self.session.task
        await asyncio.wait_for(entered.wait(), 1)
        self.session.edge("stop", True)
        await asyncio.gather(job, return_exceptions=True)
        self.execute.assert_not_called()
        self.assertIsNone(self.session.task)
