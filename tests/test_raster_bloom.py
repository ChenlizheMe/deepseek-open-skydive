"""Synthetic emissive pixels and actual Qt composition. No desktop capture."""

import unittest

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from skydive import bloom
from skydive.raster_bloom import halo

FORMAT = QImage.Format.Format_ARGB32_Premultiplied


def light(color="#ff2080", x=48):
    source = QImage(192, 108, FORMAT)
    source.fill(0)
    with QPainter(source) as painter:
        painter.fillRect(x, 32, 8, 12, QColor(color))
    source.setDevicePixelRatio(2)
    return source


class RasterBloomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_halo_only_composites_under_the_original_source(self):
        source = light()
        original = source.copy()
        result = halo(source, 1.0)
        self.assertEqual(source, original)
        self.assertEqual(result.size(), source.size())
        self.assertEqual(result.format(), source.format())
        self.assertEqual(result.devicePixelRatio(), 2)
        self.assertLess(result.pixelColor(52, 38).alpha(), 192)
        spill = result.pixelColor(44, 38)
        self.assertGreater(spill.alpha(), result.pixelColor(32, 38).alpha())
        self.assertGreater(result.pixelColor(32, 38).alpha(), 0)
        self.assertGreater(spill.red(), spill.blue())
        self.assertGreater(spill.blue(), spill.green())
        with QPainter(result) as painter:
            painter.drawImage(QPointF(), source)
        self.assertEqual(result.pixelColor(52, 38), original.pixelColor(52, 38))
        self.assertEqual(result.pixelColor(44, 38), spill)

    def test_light_tracks_pixels_with_no_residual_image(self):
        first = halo(light(), 0.7)
        second = halo(light("#00ff30", x=132), 0.7)
        self.assertEqual(first.pixelColor(128, 38).alpha(), 0)
        self.assertEqual(second.pixelColor(44, 38).alpha(), 0)
        self.assertGreater(second.pixelColor(128, 38).green(), 200)
        self.assertGreater(second.pixelColor(136, 28).alpha(), 0)
        self.assertEqual(second.pixelColor(136, 100).alpha(), 0)

    def test_only_premultiplied_brightness_above_the_threshold_glows(self):
        self.assertTrue(halo(QImage(), 1).isNull())
        for color in ("black", "#060606", QColor(255, 255, 255, 6), "transparent"):
            with self.subTest(color=color):
                result = halo(light(color), 1.0)
                self.assertFalse(any(bytes(result.constBits())))
        faint = halo(light(QColor(255, 32, 128, 38)), 1.0)
        self.assertGreater(faint.pixelColor(44, 38).alpha(), 0)
        self.assertLess(faint.pixelColor(44, 38).alpha(), 20)

    def test_pulse_changes_intensity_over_the_full_shader_range(self):
        source = light()
        low = halo(source, 0.0).pixelColor(44, 38).alpha()
        high = halo(source, 1.0).pixelColor(44, 38).alpha()
        self.assertGreater(high, 2 * low)
        self.assertGreater(low, 0)

    def test_fade_reaches_zero_on_every_outer_edge(self):
        for width, height in ((1, 1), (57, 41), (384, 156)):
            with self.subTest(size=(width, height)):
                source = QImage(width, height, FORMAT)
                source.fill(QColor("white"))
                result = halo(source, 1.0)
                for x in (0, width - 1):
                    self.assertEqual(result.pixelColor(x, height // 2).alpha(), 0)
                for y in (0, height - 1):
                    self.assertEqual(result.pixelColor(width // 2, y).alpha(), 0)
                if width > 1:
                    self.assertLess(
                        result.pixelColor(3, 16).alpha(), result.pixelColor(12, 16).alpha()
                    )

    def test_against_gl_when_available(self):
        source = light()
        for energy in (0.0, 0.5, 1.0):
            reference = bloom.postprocess(source, energy, halo_only=True)
            if reference is None:
                self.skipTest(bloom.renderer() or "OpenGL unavailable")
            reference = reference.convertToFormat(FORMAT)
            result = halo(source, energy)
            # Half-resolution sampling and float16 intermediates round per driver.
            differences = (
                abs(a - b) for a, b in zip(bytes(reference.constBits()), bytes(result.constBits()))
            )
            self.assertLessEqual(max(differences), 8)
