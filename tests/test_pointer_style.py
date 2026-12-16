"""Examine cursor bitmaps only. Never install a cursor or touch a real desktop."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from skydive import pointer, pointer_effects


class PointerStyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        pointer._sprite.cache_clear()
        self.addCleanup(pointer._sprite.cache_clear)
        self.enterContext(patch.object(pointer, "QCursor"))

    def test_white_outline_black_fill_and_mint_exterior_glow(self):
        image = pointer.cursor_image()
        tip = pointer.HOTSPOT
        self.assertGreater(image.pixelColor(tip + QPoint(0, 3)).lightness(), 230)
        self.assertEqual(image.pixelColor(tip + QPoint(4, 12)).getRgb(), (0, 0, 0, 255))
        # The slim outline still covers the left edge next to the tip.
        for dx in (-1, 0):
            edge = image.pixelColor(tip + QPoint(dx, 12))
            self.assertGreater(min(edge.red(), edge.green(), edge.blue()), 200, dx)
        halo = image.pixelColor(tip + QPoint(-5, 12))
        self.assertGreater(halo.alpha(), 40)
        self.assertGreater(halo.green(), halo.blue())
        self.assertGreater(halo.green(), halo.red() + 40)
        falloff = [image.pixelColor(x, tip.y() + 12).alpha() for x in (0, 40, 48, 53, 56)]
        self.assertEqual(falloff[0], 0)
        self.assertEqual(falloff, sorted(falloff))

    def test_mac_style_silhouette_is_slightly_larger_than_the_system_arrow(self):
        for scale in (1, 1.25, 1.5, 2, 3):
            image = pointer._sprite(scale, lit=False)
            alpha = bytes(image.constBits())[3::4]
            self.assertTrue(any(0 < a < 255 for a in alpha))
            coords = [divmod(i, image.width()) for i, a in enumerate(alpha) if a > 110]
            ys, xs = zip(*coords, strict=True)
            width = (max(xs) - min(xs) + 1) / scale
            height = (max(ys) - min(ys) + 1) / scale
            expected = min(40, max(16, pointer_effects.system_arrow_height() * 1.2))
            self.assertAlmostEqual(height, expected, delta=1)
            self.assertGreater(width / height, 0.57)
            self.assertLess(width / height, 0.75)
            self.assertAlmostEqual(min(xs) / scale, pointer.HOTSPOT.x(), delta=1.0)
            self.assertAlmostEqual(min(ys) / scale, pointer.HOTSPOT.y(), delta=1.0)

    def test_sprites_are_cached_per_pixel_ratio(self):
        for scale in (1, 1.25, 1.5, 2):
            image = pointer._sprite(scale)
            self.assertEqual(image.devicePixelRatio(), scale)
            self.assertEqual(image.size(), pointer.SIZE * scale)
            self.assertIs(pointer._sprite(scale), image)
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)

    def test_exported_image_detaches_without_changing_shared_pointer(self):
        initial = pointer.cursor_image()
        exported = pointer.cursor_image()
        self.assertEqual(initial, exported)
        exported.fill(Qt.GlobalColor.transparent)
        self.assertNotEqual(initial, exported)
        self.assertEqual(pointer.cursor_image(), initial)

    def test_pointer_is_registered_for_private_filtering(self):
        overlay = pointer.Pointer()
        self.addCleanup(overlay.close)
        self.assertTrue(overlay.property("skydiveOverlay"))
        self.assertTrue(overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput)

    def test_motion_starts_and_ends_gently_with_a_short_duration(self):
        self.assertEqual(pointer.motion_duration(0), 0)
        self.assertLessEqual(pointer.motion_duration(1700), 0.17)
        fast = pointer.motion_duration(500, fast=True)
        self.assertGreaterEqual(fast, 0.055)
        self.assertLess(fast, pointer.motion_duration(500))
        samples = [pointer.ease_motion(i / 10) for i in range(11)]
        self.assertEqual(samples, sorted(samples))
        self.assertEqual(samples[0], 0)
        self.assertEqual(samples[-1], 1)
        self.assertAlmostEqual(samples[5], 0.5)

    def test_glow_is_clear_of_all_four_canvas_edges(self):
        for scale in (1, 1.25, 1.5, 2):
            image = pointer._sprite(scale)
            w, h = image.width(), image.height()
            for x in range(w):
                self.assertEqual(image.pixelColor(x, 0).alpha(), 0)
                self.assertEqual(image.pixelColor(x, h - 1).alpha(), 0)
            for y in range(h):
                self.assertEqual(image.pixelColor(0, y).alpha(), 0)
                self.assertEqual(image.pixelColor(w - 1, y).alpha(), 0)

    def test_effects_have_no_dark_outlines(self):
        image = pointer_effects._blank(2)
        from PySide6.QtGui import QPainter

        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for kind in ("left", "right", "middle"):
                pointer_effects.Pulse(pointer.HOTSPOT, 0.0, kind).paint(p, 0.15)
            pointer_effects.Pulse(pointer.HOTSPOT, 0.0, scroll_angle=0).paint(p, 0.15)
        visible = [
            image.pixelColor(x, y)
            for y in range(image.height())
            for x in range(image.width())
            if image.pixelColor(x, y).alpha() > 60
        ]
        self.assertTrue(visible)
        # Every visible pixel is Black-Ice cyan-blue light: no black or graphite strokes underneath.
        self.assertFalse(any(c.blue() < 90 for c in visible))
