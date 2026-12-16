"""Exercise sharp overlay transitions using in-memory images and hidden Qt widgets."""

import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from skydive import reveal, theme
from skydive.composer import Composer
from skydive.preferences import Preferences


def snapshot(scale=1):
    image = theme.blank(173, 87, scale)
    with QPainter(image) as p:
        p.fillRect(17, 17, 139, 53, Qt.GlobalColor.black)
    return image


def render(source, t, closing=False):
    frame = QImage(source.size(), theme.FORMAT)
    frame.setDevicePixelRatio(source.devicePixelRatio())
    frame.fill(Qt.GlobalColor.transparent)
    with QPainter(frame) as p:
        reveal.draw_reveal(p, source, t, closing=closing)
    return frame


def pixels(image):
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    return np.frombuffer(bytes(rgba.constBits()), np.uint8).reshape(rgba.height(), rgba.width(), 4)


class NeonRevealTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_entry_and_exit_shift_whole_rows_without_seams_at_fractional_dpi(self):
        for scale in (1, 1.25, 1.5, 1.75, 2):
            image = snapshot(scale)
            original = pixels(image)[:, :, 3]
            y, x = np.indices(original.shape)
            for source in (image, QPixmap.fromImage(image)):
                for t, closing in ((0.18, False), (0.5, True)):
                    with self.subTest(scale=scale, kind=type(source).__name__, closing=closing):
                        alpha = pixels(render(source, t, closing))[:, :, 3]
                        shift = alpha.argmax(axis=1) - original.argmax(axis=1)
                        self.assertLess(shift.min(), -2 * scale)
                        self.assertGreater(shift.max(), 2 * scale)
                        self.assertLessEqual(abs(shift).max(), round(8 * scale))
                        expected = original[y, (x - shift[:, None]) % image.width()]
                        np.testing.assert_array_equal(alpha, expected)

    def test_highlights_flicker_locally_and_reuse_only_the_light_sprite(self):
        image = snapshot()
        reveal._streak.cache_clear()
        self.addCleanup(reveal._streak.cache_clear)
        with patch.object(theme, "bloom", wraps=theme.bloom) as bloom:
            flash = pixels(render(image, 0.18))
            dip = pixels(render(image, 0.29))
            echo = pixels(render(image, 0.40))
            render(image, 0.50, closing=True)
        bloom.assert_called_once()
        self.assertLess(bloom.call_args.args[0].height(), image.height() / 2)
        green = flash[:, :, 1]
        self.assertGreater(green.max(), 230)
        # Exclude faint bloom tails when measuring the area of the flash.
        self.assertLess(np.count_nonzero(green > 32), green.size / 12)
        self.assertLess(dip[:, :, 1].max(), echo[:, :, 1].max())
        self.assertLess(echo[:, :, 1].max(), green.max())
        np.testing.assert_array_equal(pixels(render(image, 0.18)), flash)
        self.assertEqual(render(image, 1.0), image)
        self.assertEqual(render(image, 1.0, closing=True), image)

    def test_logical_offset_and_caller_opacity_apply_to_light_and_content(self):
        image = snapshot(2)
        canvas = theme.blank(200, 110, 2)
        with QPainter(canvas) as p:
            p.setOpacity(0.5)
            reveal.draw_reveal(p, image, 0.18, offset=QPointF(3.5, 6))
            self.assertEqual(p.opacity(), 0.5)
            self.assertTrue(p.transform().isIdentity())
        alpha = pixels(canvas)[:, :, 3]
        self.assertIn(alpha.max(), (127, 128))
        expected = pixels(render(image, 0.18))[:, :, 3]
        placed = alpha[12 : 12 + image.height(), 7 : 7 + image.width()]
        np.testing.assert_array_equal(placed > 0, expected > 0)

    def test_composer_disables_effect_at_rest_and_after_interrupted_exit(self):
        widget = Composer()
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(widget.close)
        screen = self.app.primaryScreen()
        widget.open_on(screen, Preferences(motion=True))
        widget.editor.setText("帮我整理会议摘要")
        geometry = widget.geometry()
        for closing in (False, True):
            if closing:
                widget.dismiss(None)
            self.assertTrue(widget.reveal.isEnabled())
            widget.animation.setCurrentTime(widget.animation.duration() // 5)
            first = widget.grab().toImage()
            widget.animation.setCurrentTime(widget.animation.duration() // 2)
            self.assertNotEqual(widget.grab().toImage(), first)
            self.assertEqual(widget.geometry(), geometry)
            if closing:
                widget.open_on(screen, Preferences(motion=False))
            else:
                widget.animation.setCurrentTime(widget.animation.duration())
            self.assertFalse(widget.reveal.isEnabled())
            self.assertTrue(widget.isVisible())
        self.assertFalse(widget.editor.text())
        self.assertFalse(widget.editor.isReadOnly())
        widget.dismiss(None)
        self.assertTrue(widget.isHidden())
        self.assertFalse(widget.reveal.isEnabled())
