"""Synthetic JPEG sequences only, no desktop, files or external models."""

import unittest
from dataclasses import FrozenInstanceError

import cv2
import numpy as np

from skydive.tracking import Tracker

ROI = (200, 200, 250, 300)


def frame(*points, background=28, textured=True, neighbor=False, size=(360, 640)):
    image = np.full((*size, 3), background, np.uint8)
    for x, y in points:
        image[y : y + 36, x : x + 32] = (232, 74, 106)
        if textured:
            image[y + 5 : y + 23, x + 4 : x + 16] = (40, 215, 242)
    if neighbor:
        image[72:108, 163:176] = (240, 172, 66)
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = Tracker()
        self.initial = frame((128, 72))
        self.tracker.start(self.initial, 0.0, ROI)

    def test_velocity_acceleration_and_stop_use_frame_units(self):
        first = self.tracker.update(frame((144, 81)), 0.25)
        self.assertFalse(first.lost)
        self.assertFalse(first.stationary)
        self.assertGreater(first.confidence, 0.85)
        self.assertLessEqual(first.confidence, 1)
        self.assertEqual(first.roi, (225, 225, 275, 325))
        self.assertEqual(first.velocity, (100, 100))
        self.assertEqual(first.acceleration, (0, 0))
        second = self.tracker.update(frame((176, 99)), 0.5)
        self.assertEqual(second.velocity, (200, 200))
        self.assertEqual(second.acceleration, (400, 400))
        stopped = self.tracker.update(frame((176, 99)), 0.75)
        self.assertTrue(stopped.stationary)
        self.assertEqual(stopped.velocity, (0, 0))
        self.assertEqual(stopped.acceleration, (-800, -800))
        self.assertEqual(stopped.neighborhood_change, 0.0)
        with self.assertRaises(FrozenInstanceError):
            first.roi = stopped.roi

    def test_uneven_sampling_uses_the_midpoint_of_each_velocity_interval(self):
        first = self.tracker.update(frame((144, 72)), 0.25)
        second = self.tracker.update(frame((192, 72)), 0.75)
        self.assertEqual(first.velocity[0], 100)
        self.assertEqual(second.velocity[0], 150)
        self.assertAlmostEqual(second.acceleration[0], 50 / 0.375)

    def test_prediction_expands_search_but_cannot_substitute_for_evidence(self):
        self.tracker.update(frame((192, 72)), 0.1)
        fast = self.tracker.update(frame((304, 72)), 0.2)
        self.assertFalse(fast.lost)
        self.assertEqual(fast.roi[0], 475)
        hidden = self.tracker.update(frame(), 0.3)
        self.assertTrue(hidden.lost)
        self.assertFalse(hidden.stationary)
        self.assertEqual(hidden.roi, fast.roi)
        self.assertEqual(hidden.velocity, (0, 0))
        self.assertEqual(hidden.confidence, 0)
        self.assertGreater(hidden.neighborhood_change, 0.1)
        found = self.tracker.update(frame((320, 72)), 0.4)
        self.assertFalse(found.lost)
        self.assertEqual(found.roi[0], 500)
        self.assertEqual(found.velocity, (0, 0))
        self.assertEqual(found.acceleration, (0, 0))

    def test_nearby_change_does_not_imply_target_motion(self):
        still = self.tracker.update(self.initial, 0.1)
        nearby = self.tracker.update(frame((128, 72), neighbor=True), 0.2)
        self.assertTrue(still.stationary)
        self.assertEqual(still.neighborhood_change, 0)
        self.assertTrue(nearby.stationary)
        self.assertFalse(nearby.scene_changed)
        self.assertEqual(nearby.roi, ROI)
        self.assertGreater(nearby.neighborhood_change, 0.05)

    def test_uniform_button_uses_outline_and_untextured_region_stays_uncertain(self):
        self.tracker.start(frame((128, 72), textured=False), 0, ROI)
        button = self.tracker.update(frame((144, 72), textured=False), 0.2)
        self.assertEqual(button.roi[0], 225)
        self.assertGreater(button.confidence, 0.8)
        self.tracker.start(frame(), 1, ROI)
        blank = self.tracker.update(frame(), 1.1)
        self.assertTrue(blank.stationary)
        self.assertFalse(blank.lost)
        self.assertLess(blank.confidence, 0.5)
        self.assertTrue(self.tracker.update(self.initial, 1.2).lost)

    def test_similar_instances_and_out_of_range_jump_are_not_guesses(self):
        ambiguous = self.tracker.update(frame((128, 72), (192, 72)), 0.1)
        self.assertTrue(ambiguous.lost)
        jump = self.tracker.update(frame((512, 288)), 0.2)
        self.assertTrue(jump.lost)
        self.assertEqual(jump.roi, ROI)
        self.assertTrue(self.tracker.update(b"invalid", 0.3).lost)
        self.assertTrue(self.tracker.update(self.initial, 0.4).lost)

    def test_scene_cut_and_size_change_require_a_new_selection(self):
        for changed in (frame((128, 72), background=200), frame(size=(360, 600))):
            self.tracker.start(self.initial, 0, ROI)
            cut = self.tracker.update(changed, 0.1)
            self.assertTrue(cut.scene_changed)
            self.assertTrue(cut.lost)
            self.assertTrue(self.tracker.update(self.initial, 0.2).lost)
            self.tracker.start(self.initial, 0.3, ROI)
            self.assertFalse(self.tracker.update(self.initial, 0.4).lost)

    def test_frame_edges_preserve_valid_bounds(self):
        self.tracker.start(frame((592, 315)), 0, (925, 875, 975, 975))
        edge = self.tracker.update(frame((608, 324)), 0.1)
        self.assertFalse(edge.lost)
        self.assertEqual(edge.roi, (950, 900, 1000, 1000))
        self.tracker.start(frame((16, 9)), 1, (25, 25, 75, 125))
        corner = self.tracker.update(frame((0, 0)), 1.1)
        self.assertFalse(corner.lost)
        self.assertEqual(corner.roi, (0, 0, 50, 100))

    def test_bad_timestamps_frames_and_regions_cannot_arm_a_stale_track(self):
        for stamp in (0, -1, float("nan"), float("inf")):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                self.tracker.update(self.initial, stamp)
        with self.assertRaises(ValueError):
            self.tracker.start(b"bad", 1.0, ROI)
        for roi in ((1, 1, 1, 2), (0, 0, 1001, 1), (-1, 0, 1, 1), (0, 0, 2.5, 2)):
            with self.subTest(roi=roi), self.assertRaises(ValueError):
                self.tracker.start(self.initial, 1.0, roi)
            with self.assertRaises(RuntimeError):
                self.tracker.update(self.initial, 2.0)
