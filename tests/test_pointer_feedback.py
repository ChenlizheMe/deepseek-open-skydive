"""Render feedback in a hidden, click-through overlay without sending native input."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from skydive import pointer, pointer_effects


class PointerFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clock = self.enterContext(patch.object(pointer, "monotonic", return_value=0.0))
        self.cursor = self.enterContext(patch.object(pointer, "QCursor"))
        self.cursor.pos.return_value = QPoint(800, 420)
        self.enterContext(patch.object(pointer, "QGuiApplication")).screenAt.return_value = None
        self.tip = QPoint(-640, 120)
        self.overlay = pointer.Pointer()
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.overlay.show_at(self.tip)
        self.addCleanup(self.overlay.hide)

    def tearDown(self):
        self.cursor.setPos.assert_not_called()

    def frame(self, age):
        self.clock.return_value = age
        self.overlay.tick()
        return self.overlay.grab().toImage()

    def lit(self, image, point):
        color = image.pixelColor(point * image.devicePixelRatio())
        return color.alpha() > 60 and color.green() > color.red() + 30

    def test_clicks_light_a_ring_where_the_action_occurred(self):
        for button in ("left", "right", "middle"):
            with self.subTest(button=button):
                self.clock.return_value = 0.0
                self.overlay.show_at(self.tip)
                self.overlay.feedback("click", button)
                destination = self.tip + QPoint(140, 75)
                self.overlay.show_at(destination)
                image = self.frame(0.12)
                origin = self.tip - self.overlay.pos()
                radius = round(6 + 20 * pointer_effects.theme.ease_out(0.12 / 0.46))
                ring = [origin + QPoint(dx, dy) for dx, dy in
                        ((-radius, 0), (0, -radius), (0, radius))]
                self.assertTrue(any(self.lit(image, point) for point in ring), button)
                self.assertEqual(self.overlay.hotspot, destination)
                self.assertEqual(self.overlay.timer.interval(), 16)
                self.frame(0.7)
                self.assertEqual(self.overlay.pos() + pointer.HOTSPOT, destination)
                self.assertEqual(self.overlay.size(), pointer.SIZE)
                self.assertEqual(self.overlay.timer.interval(), 60)

    def test_right_click_adds_lock_on_brackets(self):
        def frame_for(button):
            self.overlay.pulses.clear()
            self.clock.return_value = 0.0
            self.overlay.feedback("click", button)
            return self.frame(0.1)

        self.assertNotEqual(frame_for("left"), frame_for("right"))

    def test_double_click_is_two_staggered_waves_whose_light_is_reused(self):
        pointer_effects._light.cache_clear()
        self.addCleanup(pointer_effects._light.cache_clear)
        self.overlay.feedback("double_click", "right")
        self.assertEqual(len(self.overlay.pulses), 2)
        self.assertLess(self.overlay.pulses[0].start, self.overlay.pulses[1].start)
        first = self.frame(0.07)
        misses = pointer_effects._light.cache_info().misses
        self.assertNotEqual(first, self.frame(0.21))
        self.frame(0.5)
        self.assertEqual(len(self.overlay.pulses), 1)
        self.assertEqual(pointer_effects._light.cache_info().misses, misses)
        self.frame(0.7)
        self.assertFalse(self.overlay.pulses)

    def test_press_and_release_track_the_drag_and_clear_after_hide(self):
        original = self.frame(0)
        self.overlay.feedback("mouse_down", "middle")
        target = self.tip + QPoint(81, 0)
        self.overlay.show_at(target)
        self.assertNotEqual(self.frame(0.4), original)
        self.assertEqual(self.overlay.held, {"middle"})
        self.overlay.feedback("mouse_up", "middle")
        self.assertFalse(self.overlay.held)
        self.assertEqual(self.overlay.pulses[-1].point, target)
        self.assertEqual(self.frame(1.0), original)
        self.overlay.feedback("mouse_down", "right")
        self.overlay.hide()
        self.overlay.feedback("click", "left")
        self.assertFalse(self.overlay.held)
        self.assertFalse(self.overlay.pulses)
        self.assertFalse(self.overlay.timer.isActive())

    def test_scroll_is_directional_in_both_axes_and_keeps_clear_margins(self):
        for dx, dy, expected in (
            (1, 0, [90]),
            (-2, 0, [-90]),
            (0, 3, [0]),
            (0, -1, [180]),
            (-1, 2, [0, -90]),
            (0, 0, []),
        ):
            self.clock.return_value = 0
            self.overlay.feedback("scroll", dx, dy)
            self.assertEqual([p.scroll_angle for p in self.overlay.pulses], expected)
            for age in (0.0, 0.12, 0.28, 0.4):
                image = self.frame(age)
                alpha = bytes(image.constBits())[3::4]
                w = image.width()
                edges = alpha[:w] + alpha[-w:] + alpha[::w] + alpha[w - 1 :: w]
                self.assertLessEqual(max(edges), 1)
            self.frame(1.0)

    def test_busy_input_and_long_jumps_have_bounded_cost(self):
        for _ in range(40):
            self.overlay.feedback("double_click", "left")
        self.assertEqual(len(self.overlay.pulses), pointer.MAX_PULSES)
        self.overlay.show_at(QPoint(1630, 1024))
        self.assertFalse(self.overlay.pulses)
        self.assertEqual(self.overlay.size(), pointer.SIZE)
