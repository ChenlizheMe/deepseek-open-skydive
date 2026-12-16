"""Regression tests for live speech timing, native glyph placement and neon spill."""

import unittest
from unittest.mock import patch

import skydive  # isort: skip  # noqa: F401 - initialize Windows ICU before Qt
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtWidgets import QApplication

from skydive import matrix, theme


class SpeechVisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.font = theme.font(16)

    def setUp(self):
        self.speech = matrix.SpeechScrambler()

    def render(self, now, *, listening=False, glow=True, scale=1):
        image = theme.blank(300, 36, scale)
        with QPainter(image) as painter:
            matrix.draw_cyber_speech(
                painter,
                QRectF(0, 0, 300, 36),
                self.speech,
                self.font,
                "#FFFFFF",
                "#26FFCD",
                now,
                listening=listening,
                glow=glow,
            )
        return image

    def test_overlapping_updates_preserve_pending_reveal_times(self):
        self.speech.update("打开微信", 1.0, listening=True)
        control = matrix.SpeechScrambler()
        control.update("打开微信", 1.0, listening=True)
        self.speech.update("打开微信窗口", 1.03, listening=True)
        for now in (1.03, 1.045, 1.060, 1.075, 1.085):
            self.assertEqual(self.speech.settled_count(now), control.settled_count(now))
        self.assertFalse(self.speech.active(1.3, listening=False))

    def test_shorter_corrections_and_confirmed_truncations_replace_stale_words(self):
        self.speech.update("打开桌面上的文件夹", 1.0, listening=True)
        self.speech.update("打开桌面文件", 2.0, listening=True)
        self.assertEqual(self.speech.text, "打开桌面文件")
        self.speech.update("打开桌面", 2.1, listening=True)
        self.assertEqual(self.speech.text, "打开桌面文件")
        self.speech.update("打开桌面", 2.2, listening=True, final=True)
        self.assertEqual(self.speech.text, "打开桌面")
        self.assertEqual(self.speech.settled_count(2.2), 4)
        self.speech.update("打开", 2.3)
        self.assertEqual(self.speech.text, "打开")

    def test_appending_does_not_change_settled_pixels_or_bloom(self):
        self.speech.update("帮我打开微信", 1.0, listening=True)
        before = self.render(1.5, listening=True, scale=1.5)
        self.speech.update("帮我打开微信聊天", 1.6, listening=True)
        during = self.render(1.6, listening=True, scale=1.5)
        self.assertEqual(before.copy(0, 0, 110, 54), during.copy(0, 0, 110, 54))
        self.assertNotEqual(before, during)

    def test_only_corrected_cells_decode_and_suffix_keeps_its_position(self):
        self.speech.update("打开微信查看消息", 1.0)
        self.speech.update("打开WiFi查看消息", 2.0)
        before = self.render(2.0, glow=False)
        during = self.render(2.06, glow=False)
        after = self.render(2.5, glow=False)
        suffix = round(QFontMetricsF(self.font).horizontalAdvance("打开WiFi")) + 2
        for frame in (before, during):
            self.assertEqual(frame.copy(0, 0, 30, 36), after.copy(0, 0, 30, 36))
            self.assertEqual(frame.copy(suffix, 0, 120, 36), after.copy(suffix, 0, 120, 36))
            self.assertNotEqual(frame, after)
        self.assertNotEqual(before, during)

    def test_consecutive_latin_slots_never_show_real_strokes_beneath_noise(self):
        self.speech.update("WeChat", 1.0)
        image = self.render(1.0, glow=False)
        colors = [image.pixelColor(x, y) for x in range(120) for y in range(36)]
        visible = [c for c in colors if c.alpha() > 40]
        self.assertTrue(visible)
        self.assertTrue(all(c.red() < c.green() for c in visible))

    def test_static_frame_matches_settled_text_and_suppresses_listening_tail(self):
        self.speech.update("打开 e\u0301 \U0001f600", 1.0)
        self.assertEqual(self.render(None, listening=True), self.render(1.5))
        self.assertNotEqual(self.render(1.5, listening=True), self.render(1.5))
        self.speech.reset()
        self.assertEqual(self.render(None, listening=True), theme.blank(300, 36, 1))
        self.assertNotEqual(self.render(1.5, listening=True), theme.blank(300, 36, 1))

    def test_bloom_spills_beyond_the_ink_and_reuses_cached_filters(self):
        self.speech.update("任务栏", 1.0)
        matrix._halo.cache_clear()
        self.addCleanup(matrix._halo.cache_clear)
        with patch.object(theme, "bloom", wraps=theme.bloom) as blur:
            bright = self.render(2.0, listening=True)
            count = blur.call_count
            self.assertGreater(count, 0)
            self.assertEqual(bright, self.render(2.0, listening=True))
            self.assertEqual(blur.call_count, count)
        flat = self.render(2.0, listening=True, glow=False)
        for start in (0, 48):
            self.assertTrue(
                any(
                    not flat.pixelColor(x, y).alpha() and bright.pixelColor(x, y).alpha() > 3
                    for x in range(start, start + 32)
                    for y in range(36)
                )
            )
