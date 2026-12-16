"""Browser discovery, native shortcuts and bounded retries, without desktop access."""

import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

from skydive import applications, desktop, harness, navigation, targeting
from skydive.agent import InvalidCommand, parse_proposal
from skydive.scripts import ScriptError, desktop_key, key_parts


class DesktopNavigation(unittest.TestCase):
    def test_generic_browser_and_named_browser_are_distinct(self):
        for request in ("打开浏览器", "打开默认浏览器", "打开系统默认浏览器", "Open browser"):
            self.assertEqual(harness.choose(request).subject, "浏览器")
        self.assertTrue(navigation.default_browser_request("打开浏览器查看网页", "Chrome"))
        self.assertFalse(navigation.default_browser_request("在Edge浏览器打开网页", "Chrome"))
        self.assertEqual(harness.choose("帮我打开edge浏览器").subject, "Edge")
        self.assertTrue(applications.switch_requested("切换到Edge浏览器"))
        self.assertIsNone(applications.local_request("不要打开浏览器"))
        for browser in (
            "Chrome",
            "Edge",
            "Firefox",
            "Brave",
            "Arc",
            "Vivaldi",
            "Opera",
            "Waterfox",
            "Zen",
            "夸克",
            "夸克浏览器",
            "QQ浏览器",
            "360极速浏览器",
            "Google Chrome Canary",
            "Firefox Developer Edition",
        ):
            self.assertTrue(navigation.is_browser(browser), browser)
        for non_browser in (None, "", "微信", "资源管理器", "File Explorer", "图片浏览器"):
            self.assertFalse(navigation.is_browser(non_browser), repr(non_browser))
        self.assertFalse(navigation.default_browser_request("在夸克浏览器打开网页", "Chrome"))

    def test_discovery_only_exposes_the_requested_app(self):
        with (
            patch("skydive.applications.resolve", return_value="/private/org/Product"),
            patch("skydive.windows.windows", return_value=[SimpleNamespace(title="private tab")]),
        ):
            info = applications.availability("打开Product的窗口，然后查看菜单")
        self.assertEqual(info["目标"], "Product")
        self.assertNotIn("private", repr(info))
        self.assertEqual(info["同名窗口数"], 0)
        self.assertIn("launch", info["安装记录"])

    def test_only_a_play_request_includes_the_handoff(self):
        self.assertTrue(harness.choose("帮我打开2048的窗口，然后开始玩").prepare_play)
        self.assertTrue(harness.choose("打开棋盘网站，然后帮我玩一下").single)
        for text in ("帮我打开浏览器，然后开一个2048的游戏", "帮我在浏览器打开2048网站"):
            task = harness.choose(text, hint="play")
            self.assertEqual(task.kind, "desktop")
            self.assertFalse(task.prepare_play)

    def test_search_uses_only_quoted_subject_and_public_modifiers(self):
        url = navigation.search_url("2048游戏官网", "请在浏览器打开2048网站")
        self.assertEqual(parse_qs(urlsplit(url).query), {"q": ["2048游戏官网"]})
        weather = navigation.search_url("今天 深圳 天气预报", "嘿，今天深圳的天气怎么样")
        self.assertEqual(parse_qs(urlsplit(weather).query), {"q": ["今天 深圳 天气预报"]})
        typo = navigation.search_url("深圳 天气", "今天深证的天气怎么样")
        self.assertEqual(parse_qs(urlsplit(typo).query), {"q": ["深圳 天气"]})
        csharp = navigation.search_url("C# 异步 教程", "帮我搜一下 C# 异步教程")
        self.assertEqual(parse_qs(urlsplit(csharp).query), {"q": ["C# 异步 教程"]})
        for query in ("未提及的内容", "x&payload=z", "https://example.com/", "  "):
            with self.assertRaises(ValueError):
                navigation.search_url(query, "帮我打开示例网站")

    def test_desktop_key_protocol_and_shortcuts(self):
        for value, normalized in (
            ("Enter", "enter"),
            ("Control+L", "ctrl+l"),
            ("Win+Shift+S", "cmd+shift+s"),
            ("ArrowDown", "down"),
            ("Ctrl++", "ctrl++"),
            ("Backspace", "backspace"),
            ("F24", "f24"),
            ("Numpad2", "numpad2"),
            ("vk_182", "vk_182"),
        ):
            action = parse_proposal(
                json.dumps({"action": "key", "key": value, "message": "键盘测试"}),
                desktop_keys=True,
            )
            self.assertEqual(action.program.body[0].args, (normalized,))
        self.assertEqual(key_parts("ctrl++"), (["ctrl"], "+"))
        for value in (None, "", "ctrl+ctrl+q", "ctrl+badkey", "vk_255", "f25"):
            with self.assertRaises(ScriptError):
                desktop_key(value)

    def test_group_preflight_and_expansion(self):
        def parse(commands):
            return parse_proposal(
                json.dumps({"action": "sequence", "commands": commands, "message": "输入"}),
                desktop_keys=True,
            )

        group = parse([["click", 40, 50], ["hotkey", "ctrl", "a"], ["press", "Enter"]])
        self.assertEqual(
            [op.name for op in group.program.body], ["move_to", "click", "shortcut", "shortcut"]
        )
        with self.assertRaisesRegex(InvalidCommand, "0~1000"):
            parse([["press", "a"], ["click", -10, 2]])
        with self.assertRaisesRegex(InvalidCommand, "8"):
            parse([["click", 40, 50]] * 5)

    def test_retry_detail_keeps_original_pixels_and_is_small(self):
        raw = np.zeros((1080, 1920, 3), np.uint8)
        for pt in ((0, 0), (634, 43), (1000, 1000)):
            jpeg = cv2.imencode(".jpg", raw)[1].tobytes()
            detail = targeting.retry_detail(jpeg, pt)
            image = cv2.imdecode(np.frombuffer(detail, np.uint8), cv2.IMREAD_COLOR)
            self.assertLess(max(image.shape), 530)
            self.assertTrue(np.any(image[:, :, 2] > 150))
        self.assertIsNone(targeting.retry_detail(b"bad jpeg", (0, 0)))

    def test_multi_turn_search_uses_terms_from_user_questions_only(self):
        questions = ["今天的天气怎么样", "深圳"]
        query, url = navigation.question_search("深圳今天天气 模型补充", questions)
        self.assertEqual(query, "深圳今天天气")
        self.assertEqual(parse_qs(urlsplit(url).query), {"q": [query]})
        query, _ = navigation.question_search("博物馆 开放时间", ["博物馆", "查询开放时间"])
        self.assertEqual(query, "博物馆 开放时间")
        query, _ = navigation.question_search(
            "今天 深圳 天气预报", ["嘿，今天深圳的天气怎么样"]
        )
        self.assertEqual(query, "今天 深圳 天气预报")
        query, _ = navigation.question_search("深圳 天气", ["今天深证的天气怎么样"])
        self.assertEqual(query, "深圳 天气")
        for query in ("窗口标题", "深圳&token=123", "https://example.org", "深天圳气", " "):
            with self.subTest(query=query), self.assertRaises(ValueError):
                navigation.question_search(query, questions)

    @unittest.skipUnless(sys.platform == "win32", "Windows Unicode input")
    def test_unicode_batch_is_one_call_in_utf16_order(self):
        sent = Mock()
        sent.side_effect = lambda size, *_: size
        with patch("pynput._util.win32.SendInput", sent):
            desktop.unicode_text("a:1微信🎾")
        sent.assert_called_once()
        count, batch, _ = sent.call_args.args
        self.assertEqual(count, 14)
        units = [batch[i].value.ki.wScan for i in range(0, count, 2)]
        self.assertEqual(units, [97, 58, 49, ord("微"), ord("信"), 0xD83C, 0xDFBE])
