"""Render the mark and its live pose on transparent images, without showing a widget."""

import unittest
from math import ceil, floor

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from skydive import logo


def render(size, phase=0, *, scale=1, pad=0, accent=logo.ACCENT):
    center = QPointF(size / 2 + pad, size / 2 + pad)
    pixels = ceil((size + 2 * pad) * scale)
    image = QImage(pixels, pixels, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        logo.draw_logo(painter, center, size, phase, accent=accent)
    return image


def white(image):
    return sum(
        1
        for y in range(image.height())
        for x in range(image.width())
        if (c := image.pixelColor(x, y)).alpha() > 240 and min(c.red(), c.green(), c.blue()) > 235
    )


class LogoMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_icon_sizes_are_exact_and_reproducible(self):
        for size in logo.ICON_SIZES:
            with self.subTest(size=size):
                image = logo.render_icon(size)
                self.assertEqual((image.width(), image.height()), (size, size))
                self.assertIs(logo.render_icon(size), image)
                static = logo.tray_icon().pixmap(QSize(size, size), 1.0).toImage()
                self.assertEqual(static.size(), QSize(size, size))
        retina = logo.render_icon(32, 2.0)
        self.assertEqual((retina.width(), retina.height()), (64, 64))
        self.assertEqual(retina.devicePixelRatio(), 2.0)

    def test_each_pose_stays_inside_its_square_and_keeps_a_white_cursor(self):
        for size, scale in ((20, 1), (24, 1.25), (26, 1.5), (26, 2)):
            pad = 6
            first, last = floor(pad * scale), ceil((pad + size) * scale)
            for i in range(12):
                image = render(size, i / 12, pad=pad, scale=scale)
                n = image.width()
                margins = (
                    image.copy(0, 0, max(1, first - 2), n),
                    image.copy(last + 2, 0, n - last - 2, n),
                    image.copy(0, 0, n, max(1, first - 2)),
                    image.copy(0, last + 2, n, n - last - 2),
                )
                for strip in margins:
                    self.assertLess(max(bytes(strip.constBits())[3::4], default=0), 24,
                                    (size, scale, i))
                self.assertGreater(white(image), (size * scale) ** 2 * 0.03, (size, scale, i))

    def test_cube_turns_a_quarter_per_cycle_and_loops_without_a_jump(self):
        rest = render(100)
        self.assertEqual(rest, render(100, 1))
        self.assertEqual(render(100, 0.25), render(100, 1.25))
        self.assertNotEqual(render(100, 0.25), render(100, 0.6))
        # The cursor does not move while the cube turns.
        def cursor(image):
            return [image.pixelColor(x, 50).lightness() > 240 for x in range(30, 70)]

        self.assertEqual(cursor(render(100, 0.0)), cursor(render(100, 0.37)))

    def test_skin_tint_changes_only_the_wireframe(self):
        original = render(40)
        changed = render(40, accent="#4187f9")
        self.assertNotEqual(changed, original)
        self.assertEqual(render(40), original)
        blue = [
            c for y in range(40) for x in range(40)
            if (c := changed.pixelColor(x, y)).alpha() > 100 and c.blue() > c.green() + 30
        ]
        self.assertTrue(blue)
        self.assertEqual(white(changed), white(original))

    def test_logo_preserves_the_parent_painter(self):
        image = QImage(100, 100, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.translate(4, 7)
            painter.setOpacity(0.66)
            painter.setClipRect(QRectF(5, 5, 55, 50))
            expected = painter.transform(), painter.renderHints(), painter.clipBoundingRect()
            logo.draw_logo(painter, QPointF(28, 22), 21, 0.2, accent=logo.ACCENT)
            self.assertEqual(
                expected, (painter.transform(), painter.renderHints(), painter.clipBoundingRect())
            )
            self.assertAlmostEqual(painter.opacity(), 0.66)
        self.assertTrue(any(image.constBits()))

    def test_floating_emblem_rotates_with_cached_multi_layer_green_bloom(self):
        logo._emblem_halo.cache_clear()
        self.addCleanup(logo._emblem_halo.cache_clear)
        frames = []
        # Outer green halo reaches well outside the 66px cube body while 1px perimeter is strictly 0.
        for step in (0, 8, 16, 24):
            halo = logo._emblem_halo(66.0, step, 1.0, logo.ACCENT)
            hw, hh = halo.width(), halo.height()
            edge = [halo.pixelColor(x, 0).alpha() for x in range(hw)]
            edge += [halo.pixelColor(x, hh - 1).alpha() for x in range(hw)]
            edge += [halo.pixelColor(0, y).alpha() for y in range(hh)]
            edge += [halo.pixelColor(hw - 1, y).alpha() for y in range(hh)]
            self.assertEqual(max(edge), 0, step)
        for phase in (0.0, 0.25, 1.0):
            canvas = QImage(190, 190, QImage.Format.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.GlobalColor.transparent)
            with QPainter(canvas) as painter:
                logo.draw_emblem(painter, QPointF(95, 95), 66.0, phase, energy=0.8)
            frames.append(canvas)
        self.assertEqual(frames[0], frames[2])
        self.assertNotEqual(frames[0], frames[1])
        self.assertGreater(white(frames[0]), 60)
        mint = frames[0].pixelColor(64, 90)
        blue = frames[0].pixelColor(126, 90)
        self.assertGreater(mint.alpha(), 8)
        self.assertGreater(blue.alpha(), 8)
        self.assertGreater(blue.blue(), blue.green())
        self.assertGreater(mint.green(), mint.blue())
        self.assertEqual(frames[0].pixelColor(0, 0).alpha(), 0)
        hits_before = logo._emblem_halo.cache_info().hits
        with QPainter(frames[2]) as painter:
            logo.draw_emblem(painter, QPointF(95, 95), 66.0, 0.0, energy=0.8)
        self.assertGreater(logo._emblem_halo.cache_info().hits, hits_before)
