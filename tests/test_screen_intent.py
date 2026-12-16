"""Pure text tests with no display enumeration, screenshots or input."""

import unittest

from skydive.screen_intent import select_display, wants_pointer


class ScreenIntentTests(unittest.TestCase):
    def test_explicit_monitor_selectors(self):
        cases = {
            "看主屏": "primary",
            "看副显示器上的任务栏": "secondary",
            "看看左屏": "left",
            "请看最右边的屏幕": "right",
            "鼠标移到右屏桌面的左下角": "right",
            "后台看看副屏": "secondary",
            "当前窗口在左侧那块显示器": "left",
            "看第2块": "2",
            "看第 ２ 块 屏幕": "2",
            "看看第二块屏幕": "2",
            "看看第十二台显示器": "12",
            "看三号屏": "3",
            "看第一块屏幕上的任务栏": "1",
            "打开显示器 3 上的工具栏": "3",
            "Check the PRIMARY display": "primary",
            "inspect the secondary monitor": "secondary",
            "read the left screen": "left",
            "look at the right-hand display": "right",
            "look at the second screen": "2",
            "look at monitor #3": "3",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(select_display(text), expected)

    def test_default_monitor_is_chosen_by_caller_including_background_or_window_requests(self):
        for text in (
            "",
            "看桌面",
            "看看屏幕",
            "任务栏",
            "看一眼全屏",
            "打开腾讯会议",
            "请在后台操作",
            "请看当前窗口",
            "看看屏幕左侧",
            "看看屏幕的右半边",
            "看屏幕右下角的时间",
            "将截图保存到桌面",
            "点桌面图标",
        ):
            with self.subTest(text=text):
                self.assertIsNone(select_display(text))
                self.assertFalse(wants_pointer(text))

    def test_invalid_or_ambiguous_monitor_cannot_select_one_of_the_options(self):
        for text in ("看第 0 块屏幕", "看看屏幕0", "主屏和副屏上的图标", "看看左屏和右屏"):
            with self.subTest(text=text):
                self.assertIsNone(select_display(text))

    def test_explicit_physical_cursor_motion(self):
        for text in (
            "像人一样动鼠标",
            "把我的鼠标移到那个图标",
            "请帮我移动鼠标到右边的关闭按钮",
            "让系统光标停在确定按钮上",
            "移动真实鼠标到搜索框",
            "鼠标挪到右下角，先不要点击",
            "请用系统鼠标点击设置",
            "把鼠标指针对准文件夹",
            "把鼠标悬停在这里",
            "请将鼠标移到当前窗口里的菜单",
            "Move my mouse to the clock",
            "Hover the system cursor over the logo",
        ):
            with self.subTest(text=text):
                self.assertTrue(wants_pointer(text))

    def test_mentions_virtual_pointers_and_negations_do_not_authorize_system_motion(self):
        for text in (
            "我的鼠标在哪",
            "鼠标移动速度怎么调",
            "点击菜单",
            "看看屏幕再点任务栏",
            "不要动我的鼠标",
            "不动鼠标，只画个圈",
            "别移动系统鼠标",
            "我不需要你控制鼠标",
            "把黑色助手指针移到按钮",
            "用黑色鼠标移动到左下角",
            "把虚拟鼠标挪到确定按钮上",
            "将文本光标移动到行尾",
            "把光标移到下一行",
            "不要碰鼠标，只标出位置",
            "Don't move the mouse",
            "Don’t move my cursor",
            "move the assistant pointer there",
            "how do I move the mouse?",
        ):
            with self.subTest(text=text):
                self.assertFalse(wants_pointer(text))
