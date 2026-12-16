"""GL bloom, the float bloom used for cached glows, and the nine-slice capsule."""

import unittest
from dataclasses import replace

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from skydive import bloom, capsule, theme
from skydive.capsule import OUTER, input_rect, status_rect, surface
from skydive.composer import Composer
from skydive.island import Island
from skydive.preferences import Preferences
from skydive.skins import RESONANCE


class BloomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def light(self, width=420):
        image = QImage(width, 132, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as painter:
            painter.fillRect(42, 30, 6, 16, QColor("#ed6efb"))
        image.setDevicePixelRatio(2)
        return image

    def test_glow_spreads_beyond_source_and_preserves_alpha(self):
        light = self.light()
        bright = bloom.postprocess(light, 0.95)
        if bright is None:
            self.skipTest(bloom.renderer() or "OpenGL unavailable")
        dim = bloom.postprocess(light, 0.15)
        self.assertEqual(bright.size(), light.size())
        self.assertEqual(bright.devicePixelRatio(), 2.0)
        self.assertEqual(bright.pixelColor(44, 36), light.pixelColor(44, 36))
        self.assertEqual(bright.pixelColor(0, 36).alpha(), 0)
        self.assertEqual(bright.pixelColor(44, 96).alpha(), 0)
        self.assertGreater(bright.pixelColor(36, 36).alpha(), dim.pixelColor(36, 36).alpha())
        self.assertGreater(bright.pixelColor(44, 25).alpha(), 0)
        self.assertGreater(bright.pixelColor(36, 36).alpha(), bright.pixelColor(29, 36).alpha())

    def test_bright_emitters_roll_off_to_white_with_colored_spill(self):
        for color in (theme.SIGNAL, theme.SKY):
            source = theme.blank(100, 80, 1)
            with QPainter(source) as p:
                p.fillRect(44, 34, 12, 12, QColor(color))
            glow = bloom.postprocess(source, 1.0, halo_only=True)
            if glow is None:
                self.skipTest(bloom.renderer() or "OpenGL unavailable")
            hot = glow.pixelColor(50, 40)
            self.assertGreater(min(hot.red(), hot.green(), hot.blue()), 245)
            self.assertGreater(hot.alpha(), 150)
            edge = glow.pixelColor(63, 40)
            self.assertGreater(edge.alpha(), 4)
            self.assertGreater(max(edge.blue(), edge.green()), edge.red() + 70)

    def test_resizing_then_clearing_leaves_no_ghost(self):
        if bloom.postprocess(self.light(), 1.0) is None:
            self.skipTest(bloom.renderer() or "OpenGL unavailable")
        other = self.light(240)
        result = bloom.postprocess(other, 1.0)
        self.assertEqual(result.size(), other.size())
        other.fill(0)
        empty = bloom.postprocess(other, 1.0)
        self.assertFalse(any(bytes(empty.constBits())))

    def test_float_bloom_keeps_tint_ratio_and_monotonic_falloff(self):
        source = theme.blank(80, 40, 1.5)
        with QPainter(source) as p:
            p.fillRect(QRectF(38, 18, 4, 4), QColor(theme.SIGNAL))
        glow = theme.bloom(source)
        self.assertEqual(glow.size(), source.size())
        self.assertEqual(glow.devicePixelRatio(), 1.5)
        row = [glow.pixelColor(x, 30).alpha() for x in range(60, 115, 6)]
        self.assertEqual(row, sorted(row, reverse=True))
        spill = glow.pixelColor(75, 30)
        self.assertGreater(spill.green(), spill.blue())
        self.assertGreater(spill.green(), spill.red())
        self.assertEqual(glow.pixelColor(0, 0).alpha(), 0)

    def test_capsule_slices_are_cached_and_cover_any_size_without_seams(self):
        for scale in (1.0, 1.25, 1.5, 2.0):
            with self.subTest(scale=scale):
                for width, height in (
                    (142, capsule.LISTEN_HEIGHT),
                    (196, capsule.STATUS_HEIGHT),
                    (capsule.INPUT_WIDTH, capsule.INPUT_HEIGHT),
                    (112, 40),
                    (377, 40),
                    (480, 97),
                ):
                    radius = min(20, height / 2)
                    shell = surface(radius, RESONANCE, 96, scale)
                    self.assertIs(shell, surface(radius, RESONANCE, 96, scale))
                    image = theme.blank(width + 2 * OUTER, height + 2 * OUTER, scale)
                    with QPainter(image) as p:
                        shell.draw(p, QRectF(OUTER, OUTER, width, height))
                    middle = round((OUTER + height / 2) * scale)
                    body = [
                        image.pixelColor(x, middle).alpha()
                        for x in range(round((OUTER + 3) * scale), round((OUTER + width - 3) * scale))
                    ]
                    self.assertGreater(min(body), 200)
                    for x, y in ((0, middle), (image.width() - 1, middle), (image.width() // 2, 0)):
                        self.assertLess(image.pixelColor(x, y).alpha(), 8)
                    # The leading end is lit, the trailing end stays quieter.
                    lead = image.pixelColor(round((OUTER - 3) * scale), middle).alpha()
                    tail = image.pixelColor(round((OUTER + width + 3) * scale), middle).alpha()
                    self.assertGreater(lead, tail)

    def test_no_shadow_skin_has_no_outer_light(self):
        flat = replace(RESONANCE, shadow=False)
        shell = surface(20, flat, 96, 1.0)
        image = theme.blank(200, 76, 1.0)
        with QPainter(image) as p:
            shell.draw(p, QRectF(OUTER, OUTER, 164, 40))
        self.assertEqual(image.pixelColor(OUTER - 6, 38).alpha(), 0)

    def test_send_button_lights_only_when_ready(self):
        composer = Composer()
        composer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(composer.close)
        composer.open_on(self.app.primaryScreen(), Preferences(motion=False))
        self.assertFalse(composer.timer.isActive())
        idle = composer.grab().toImage()
        composer.editor.setText("先看这里")
        ready = composer.grab().toImage()
        scale = ready.devicePixelRatio()
        self.assertTrue(composer.property("skydiveOverlay"))
        button = composer.send.geometry()
        x = round((button.x() + button.width() / 2) * scale)
        y = ready.height() // 2 - round(9 * scale)
        self.assertGreater(ready.pixelColor(x, y).blue(), idle.pixelColor(x, y).blue() + 40)
        composer.dismiss(None)

    def test_waiting_island_animates_its_mark_and_stops_when_cleared(self):
        status = Island()
        status.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(status.close)
        status.show_state(self.app.primaryScreen(), "wait", "正在查看屏幕")
        status.animation.setCurrentTime(status.animation.duration())
        self.assertTrue(status.timer.isActive())
        self.assertEqual(status.timer.interval(), capsule.FRAME_MS)
        status.clear()
        self.assertFalse(status.timer.isActive())

    def test_bottom_pair_matches_work_area_and_avoids_review_target(self):
        for origin in (QPoint(0, 0), QPoint(-2560, -357)):
            area = QRect(origin.x(), origin.y(), 2560, 1392)
            editor = input_rect(area)
            status = status_rect(area, 270, 40, True)
            self.assertEqual(editor.width() - 2 * OUTER, capsule.INPUT_WIDTH)
            self.assertEqual(editor.height() - 2 * OUTER, capsule.INPUT_HEIGHT)
            self.assertEqual(status.center().x(), editor.center().x())
            self.assertLess(status.bottom(), editor.top())
            self.assertEqual(status.bottom(), status_rect(area, 520, 114, True).bottom())
            self.assertEqual(
                status_rect(area, 270, 40, True, status.center()), status_rect(area, 270, 40, False)
            )
