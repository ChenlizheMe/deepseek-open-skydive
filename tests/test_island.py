"""Exercise the real Qt widget without placing a window over the user's desktop."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtWidgets import QApplication

from skydive import island as island_mod
from skydive import matrix
from skydive.capsule import FRAME_MS
from skydive.island import HEIGHT, MAX_WIDTH, Island, tray_icon, wrap
from skydive.preferences import Preferences
from skydive.skins import (
    _BLACK_ICE,
    _EMERALD_MOONSTONE,
    _EMERALD_RESONANCE,
    PRESETS,
    Skin,
    skin_for,
)
from skydive.theme import font


class IslandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = self.app.primaryScreen()
        self.island = Island()
        for widget in (self.island, self.island.marker):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(self.island.clear)

    def settle(self):
        animation = self.island.animation
        animation.setCurrentTime(animation.duration())

    def display(self, mode, title="", detail="", target=None):
        self.island.show_state(self.screen, mode, title, detail, target=target)
        self.settle()
        self.assertFalse(self.island.grab().isNull())

    def kinds(self):
        return [block.kind for block in self.island.blocks]

    def test_only_unmodified_legacy_defaults_migrate(self):
        saved = """{
            "name":"脉冲","island":"#020203","voice":"#FBFBFD","surface":"#202025",
            "ink":"#FAFAFF","muted":"#CDCDD6","accent":"#98A8FF","text":"#FFFFFF",
            "signal1":"#65DEFF","signal2":"#8995FF","signal3":"#D78FFF","signal4":"#FF7EB1",
            "corners":14,"radius":20,"stroke":2,"alpha":96,"style":"圆角","wave":"光谱",
            "family":"","shadow":true
        }"""
        self.assertEqual([skin.name for skin in PRESETS], ["共振", "月岩"])
        self.assertIs(skin_for(saved), PRESETS[0])
        self.assertIs(skin_for(""), PRESETS[0])
        mint = replace(PRESETS[0], island="#080E10", voice="#EAF5F0", surface="#192321",
                       ink="#EAF5F0", muted="#A0B5AD", accent="#45E59A", text="#EAF5F0",
                       signal1="#25C781", signal2="#54EFA6", signal3="#AEFFDA",
                       signal4="#45E59A")
        self.assertIs(skin_for(mint.export()), PRESETS[0])
        self.assertIs(skin_for(_EMERALD_RESONANCE.export()), PRESETS[0])
        self.assertIs(skin_for(_EMERALD_MOONSTONE.export()), PRESETS[1])
        self.assertIs(skin_for(_BLACK_ICE.export()), PRESETS[0])
        self.assertEqual(PRESETS[0].accent, "#32F6B1")
        custom = replace(Skin.parse(saved), accent="#CB803D")
        self.assertEqual(skin_for(custom.export()), custom)

    def test_recording_stays_one_line_and_next_utterance_can_shrink(self):
        self.display("record")
        initial = self.island.body_width
        self.assertLessEqual(initial, 150)
        self.display("record", detail="请帮我看一下" * 30)
        self.assertEqual(self.island.body_height, HEIGHT)
        self.assertLessEqual(self.island.body_width, MAX_WIDTH)
        self.assertGreater(self.island.body_width, initial)
        self.display("wait", "正在查看屏幕")
        self.display("record", detail="下一页")
        self.assertLess(self.island.body_width, 220)

    def test_request_stays_on_top_and_status_runs_underneath(self):
        self.island.set_request("帮我把任务栏的微信打开")
        self.display("transcribe", "正在理解指令", "帮我把任务栏的微信打开")
        self.assertEqual(self.kinds(), ["header", "rule", "row"])
        self.assertEqual(self.island._row(), ("正在理解指令", ""))
        self.island.set_request("帮我把任务栏的微信打开。", refined=True)
        self.settle()
        self.assertEqual(self.island.blocks[0].lines, ("帮我把任务栏的微信打开。",))
        for status in ("正在查看屏幕", "单击任务栏中的微信图标"):
            self.display("wait", status)
            self.assertEqual(self.kinds(), ["header", "rule", "row"])
            self.assertEqual(self.island.blocks[-1].lines[0], status)
        # Hiding for a screenshot keeps the request; ending the task drops it.
        self.island.clear()
        self.display("done", "已打开微信")
        self.assertEqual(self.island.blocks[0].lines, ("帮我把任务栏的微信打开。",))
        self.island.forget()
        self.display("done", "已打开微信")
        self.assertEqual(self.kinds(), ["row"])

    def test_long_request_wraps_and_elides_after_three_lines(self):
        lines = wrap("打开设置然后" * 60, font(15), 300, 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))
        self.island.set_request("把这份报告里所有的表格整理出来" * 8)
        self.display("wait", "正在查看屏幕")
        self.assertEqual(len(self.island.blocks[0].lines), 3)
        self.assertLessEqual(self.island.body_width, MAX_WIDTH)

    def test_pending_sentence_is_static(self):
        self.display("resume", "按住 Alt+Q 继续说", "帮我打开")
        self.assertFalse(self.island.timer.isActive())
        self.assertEqual(self.island._content(), ("帮我打开", "按住 Alt+Q 继续说"))

    def test_size_changes_morph_and_settle_on_exact_geometry(self):
        self.display("wait", "正在查看屏幕")
        settled_pose = self.island._pose().rect
        stage_window = self.island.geometry()
        with patch.object(self.island, "setGeometry", wraps=self.island.setGeometry) as resize_hwnd:
            self.island.show_state(self.screen, "wait", "单击任务栏中的微信图标，然后等待窗口出现")
            self.assertTrue(self.island.animation.state() == self.island.animation.State.Running)
            self.island.animation.setCurrentTime(self.island.animation.duration() // 3)
            midway = self.island._pose().rect.width()
            self.settle()
            final = self.island._pose().rect
            resize_hwnd.assert_not_called()
        self.assertLess(settled_pose.width(), midway)
        self.assertLess(midway, final.width())
        self.assertEqual(final.width(), self.island.body_width)
        self.assertEqual(final.height(), self.island.body_height)
        self.assertEqual(self.island.geometry(), stage_window)
        self.assertEqual(self.island._content_alpha(), 1.0)

    def test_continuous_listening_state_and_no_random_character_scrambling(self):
        for removed in ("_fake_char", "_COMMON_CJK", "_COMMON_ASCII", "_FRONTIER"):
            self.assertFalse(hasattr(matrix, removed), removed)
        self.assertFalse(self.island.continuous)
        self.island.set_continuous(True)
        self.assertTrue(self.island.continuous)
        self.display("listen", "持续聆听 · 随时开口说话")
        self.island.level(0.72)
        self.assertTrue(self.island.timer.isActive())
        self.assertEqual(self.island.timer.interval(), FRAME_MS)
        self.assertTrue(self.island.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        self.assertFalse(self.island.grab().isNull())
        self.island.set_continuous(False)
        self.display("done", "已完成")
        self.assertFalse(self.island.timer.isActive())

    def test_reduced_motion_never_animates(self):
        self.island.preferences = Preferences(motion=False)
        self.island.show_state(self.screen, "wait", "正在理解语音")
        self.assertFalse(self.island.animation.state() == self.island.animation.State.Running)
        self.assertFalse(self.island.timer.isActive())
        self.island.retire()
        self.assertTrue(self.island.isHidden())

    def test_edges_of_the_window_stay_transparent(self):
        self.display("done", "已完成")
        image = self.island.grab().toImage()
        w, h = image.width(), image.height()
        border_alphas = [image.pixelColor(x, 0).alpha() for x in range(w)]
        border_alphas += [image.pixelColor(x, h - 1).alpha() for x in range(w)]
        border_alphas += [image.pixelColor(0, y).alpha() for y in range(h)]
        border_alphas += [image.pixelColor(w - 1, y).alpha() for y in range(h)]
        self.assertEqual(max(border_alphas), 0)

    def test_tray_mark_is_a_white_cursor_in_a_mint_wire_cube(self):
        icon = tray_icon()
        for size in (16, 24, 32, 48, 256):
            with self.subTest(size=size):
                image = icon.pixmap(QSize(size, size), 1.0).toImage()
                self.assertEqual((image.width(), image.height()), (size, size))
                pixels = [image.pixelColor(x, y) for x in range(size) for y in range(size)]
                white = [c for c in pixels if c.alpha() > 200 and min(c.red(), c.green(), c.blue()) > 225]
                mint = [
                    c
                    for c in pixels
                    if c.alpha() > 150 and c.green() > c.blue() and c.green() > c.red() + 60
                ]
                dark = [c for c in pixels if c.alpha() > 200 and c.value() < 40]
                self.assertGreater(len(white), len(pixels) // 60)
                self.assertGreater(len(mint), len(pixels) // 60)
                self.assertGreater(len(dark), len(pixels) // 4)
                self.assertFalse(any(c.red() > c.blue() + 32 for c in pixels if c.alpha() > 60))

    def test_begin_task_no_duplicate_row_and_wait_dwell_coalescing(self):
        # 1. Calling set_request while mode=='transcribe' with matching title never duplicates words.
        cmd = "帮我把任务栏里的微信打开"
        self.display("transcribe", cmd, cmd)
        self.island.set_request(cmd)
        primary, secondary = self.island._row()
        self.assertNotEqual(primary, cmd)
        self.assertNotEqual(secondary, cmd)

        # 2. Atomic begin_task sets top request + bottom concrete summary in one clean pass.
        self.island.clear()
        self.island.forget()
        now = 50.0
        with patch.object(island_mod, "monotonic", side_effect=lambda: now):
            self.island.begin_task(self.screen, cmd, "正在定位任务栏中的微信图标")
            self.assertEqual(self.kinds(), ["header", "rule", "row"])
            self.assertEqual(self.island.blocks[0].lines, (cmd,))
            self.assertEqual(self.island.blocks[-1].lines[0], "正在定位任务栏中的微信图标")

            # 3. Rapid <450ms `wait` bursts coalesce instead of flickering intermediate titles.
            now = 50.08
            self.island.show_state(self.screen, "wait", "中间闪烁草稿一")
            self.assertEqual(self.island.title, "正在定位任务栏中的微信图标")
            self.assertTrue(self.island._dwell_timer.isActive())

            now = 50.19
            self.island.show_state(self.screen, "wait", "点击微信图标并等待主窗口置顶")
            self.assertEqual(self.island.title, "正在定位任务栏中的微信图标")

            now = 50.50
            self.island._dwell_timer.stop()
            self.island._flush_pending_wait()
            self.assertEqual(self.island.title, "点击微信图标并等待主窗口置顶")

            # 4. Slight <=14px shrink between consecutive `wait` captions holds steady width.
            wide_w = self.island.body_width
            now = 51.10
            self.island.show_state(self.screen, "wait", "点击微信图标并等待窗口置顶")
            self.assertEqual(self.island.body_width, wide_w)

            # 5. Terminal `done` cancels any pending `wait` immediately (0ms delay).
            now = 51.20
            self.island.show_state(self.screen, "wait", "不会被显示的排队摘要")
            self.assertIsNotNone(self.island._pending_wait)
            self.island.show_state(self.screen, "done", "已打开微信主窗口")
            self.assertIsNone(self.island._pending_wait)
            self.assertFalse(self.island._dwell_timer.isActive())
            self.assertEqual(self.island.mode, "done")
            self.assertEqual(self.island.title, "已打开微信主窗口")

    def test_live_text_keeps_review_content_and_target_in_place(self):
        self.island.microphone(True)
        bounds = self.screen.availableGeometry()
        top = QPoint(bounds.center().x(), bounds.top() + 28)
        code = "for i in range(3):\n    press('down')"
        self.display("confirm", "最多 8 秒\n" + code, target=top)
        position = self.island.geometry()
        self.assertFalse(position.contains(top))
        self.assertTrue(self.island.marker.isVisible())
        self.island.live_text("然后帮我确认下一步" * 10)
        self.settle()
        self.assertEqual(position, self.island.geometry())
        self.assertEqual(self.island.code, code)
        self.assertEqual(self.island.title, "最多 8 秒")
        self.assertIn("keys", self.kinds())

    def test_action_review_wraps_and_preserves_full_address(self):
        url = "打开 https://example.org/" + "abc" * 35
        self.display("confirm", "单击标记处")
        short = self.island.body_height
        self.display("confirm", url)
        self.assertGreater(self.island.body_height, short)
        self.assertEqual(self.island.title, url)

    def test_retire_can_be_interrupted_by_next_recording(self):
        self.display("done", "已完成")
        self.island.retire()
        self.display("record")
        self.assertTrue(self.island.isVisible())
        self.island.microphone(False)
        self.display("done", "已完成")
        self.island.retire()
        self.settle()
        self.assertTrue(self.island.isHidden())
        self.assertFalse(self.island.timer.isActive())

    def test_compact_body_with_floating_cube(self):
        self.island.set_continuous(True)
        self.display("listen", "持续聆听中")
        self.assertEqual(self.island.body_height, 30)
        rect = self.island._local_pose().rect
        image = self.island.grab().toImage()
        scale = image.devicePixelRatio()
        cx = round(rect.center().x() * scale)
        cy = round((rect.top() - island_mod.EMBLEM_LIFT) * scale)
        radius = round(island_mod.EMBLEM_SIZE / 2 * scale)
        self.assertGreater(cy - radius, 0)
        self.assertLess(cy + radius, rect.top() * scale)
        bright = [
            x
            for x in range(cx - radius, cx + radius)
            for y in range(cy - radius, cy + radius)
            if image.pixelColor(x, y).alpha() > 200
        ]
        self.assertGreater(max(bright) - min(bright), 28 * scale)
        self.island.set_continuous(False)
        self.display("done", "已完成")
        self.assertEqual(self.island.body_height, 36)

    def test_unfiltered_capture_can_hide_and_restore_status(self):
        self.display("wait", "正在查看屏幕")
        self.assertTrue(self.island.property("skydiveOverlay"))
        self.island.conceal()
        self.assertTrue(self.island.isHidden())
        self.assertEqual(self.island.mode, "wait")
        self.display("wait", "正在查看屏幕")
        self.assertTrue(self.island.isVisible())
