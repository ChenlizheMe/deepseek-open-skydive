"""The input island keeps native text and a separate, borderless send target."""

import unittest
from itertools import pairwise
from unittest.mock import patch

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QInputMethodEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from skydive import composer as composer_mod
from skydive import composer_light, theme
from skydive.composer import Composer
from skydive.preferences import Preferences


class ComposerLightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open_editor(self, motion=False):
        widget = Composer()
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(widget.close)
        widget.open_on(self.app.primaryScreen(), Preferences(motion=motion))
        return widget

    def test_arrow_has_a_soft_falloff_without_a_button_ring(self):
        for hover in (False, True):
            with self.subTest(hover=hover):
                image = theme.blank(48, 48, 2)
                with QPainter(image) as p:
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    composer_light.draw_send(
                        p, QPointF(24, 24), theme.SIGNAL, 0, ready=True, hover=hover, pressed=False
                    )
                self.assertGreater(image.pixelColor(48, 48).red(), 240)
                # From just outside the arrow wings through the old circle at 14.5 px.
                spill = [image.pixelColor(48 + 2 * x, 48).alpha() for x in range(9, 20)]
                self.assertGreater(spill[0], 30)
                self.assertLess(spill[-1], 35)
                for a, b in pairwise(spill):
                    self.assertLessEqual(b, a + 2)

    def test_both_lights_move_and_click_area_stays_put(self):
        with patch("skydive.composer.monotonic", return_value=0) as clock:
            widget = self.open_editor(motion=True)
            widget.animation.setCurrentTime(widget.animation.duration())
            widget.editor.setText("发送")
            box = widget.send.geometry()
            first = widget.grab().toImage()
            clock.return_value = 0.6
            second = widget.grab().toImage()
            width = round(67 * first.devicePixelRatio())
            for x in (0, first.width() - width):
                area = x, 0, width, first.height()
                self.assertNotEqual(first.copy(*area), second.copy(*area))
            self.assertEqual(widget.send.geometry(), box)
            sent = []
            widget.submitted.connect(sent.append)
            QTest.mouseClick(
                widget.send, Qt.MouseButton.LeftButton, pos=box.center() - box.topLeft()
            )
            self.assertEqual(sent, ["发送"])
            widget.dismiss(None)
            widget.animation.setCurrentTime(widget.animation.duration())
            self.assertFalse(widget.timer.isActive())

    def test_placeholder_and_text_get_subtle_spill_behind_the_original_strokes(self):
        widget = self.open_editor()
        widget.editor.clearFocus()
        bounds = widget.editor.geometry()
        for text in ("", "帮我把这场会议的摘要和截图保存到桌面。"):
            with self.subTest(text=text):
                widget.editor.setText(text)
                effect = widget.editor.graphicsEffect()
                effect.setEnabled(False)
                plain = widget.grab(bounds).toImage()
                effect.setEnabled(True)
                lit = widget.grab(bounds).toImage()
                changes = [
                    lit.pixelColor(x, y).blue() - plain.pixelColor(x, y).blue()
                    for x in range(plain.width())
                    for y in range(plain.height())
                    if plain.pixelColor(x, y).blue() < 35
                ]
                self.assertGreater(max(changes), 1)
                self.assertLess(max(changes), 55)
                self.assertEqual(widget.editor.text(), text)

    def test_text_remains_visible_during_reveal_and_long_input_scrolls(self):
        widget = self.open_editor(motion=True)
        widget.animation.setCurrentTime(widget.animation.duration() // 2)
        widget.editor.setText("文字输入" * 60)
        before = widget.grab().toImage()
        widget.editor.end(False)
        widget.editor.insert(" 12345")
        after = widget.grab().toImage()
        self.assertNotEqual(before, after)
        self.assertTrue(widget.editor.text().endswith(" 12345"))

    def test_ime_preedit_enables_send_and_64bit_hwnd_focus_restores_only_live_windows(self):
        widget = self.open_editor(motion=False)
        self.assertFalse(widget.send.isEnabled())
        QApplication.sendEvent(widget.editor, QInputMethodEvent("shenzhen", []))
        self.assertTrue(widget.send.isEnabled())
        QApplication.sendEvent(widget.editor, QInputMethodEvent("", []))
        self.assertFalse(widget.send.isEnabled())

        # Verify 64-bit unsigned HWND (> 2**31) comparison & IsWindow guard on Win32 dismiss.
        fake_user = unittest.mock.Mock()
        fake_wintypes = unittest.mock.Mock()
        fake_wintypes.HWND.side_effect = lambda h: h
        own = int(widget.winId())
        high_hwnd = 0x80120456
        fake_user.GetForegroundWindow.return_value = own
        fake_user.IsWindow.return_value = False
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
        try:
            with (
                patch.object(composer_mod.sys, "platform", "win32"),
                patch.object(composer_mod, "_win32_user32", return_value=(fake_user, fake_wintypes)),
            ):
                # Closed target window: IsWindow == False -> must NOT call SetForegroundWindow.
                widget.dismiss(high_hwnd)
                fake_user.SetForegroundWindow.assert_not_called()

                # Live high-bit 64-bit HWND: IsWindow == True -> restores focus cleanly.
                widget.closing = False
                fake_user.IsWindow.return_value = True
                widget.dismiss(high_hwnd)
                fake_user.SetForegroundWindow.assert_called_once_with(high_hwnd)
        finally:
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
