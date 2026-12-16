"""Image-only regressions for stationary changes and transient visual events."""

import unittest
from unittest.mock import patch

import cv2
import numpy as np

from skydive import visual_events
from skydive.action_video import EventBuffer


def screen(*, popup=0, progress=0, quality=88):
    frame = np.full((192, 320, 3), 30, np.uint8)
    if progress:
        cv2.circle(frame, (10 + (progress * 11) % 295, 153), 7, (22, 236, 235), -1)
    if popup:
        x = 18 + 95 * (popup - 1)
        cv2.rectangle(frame, (x, 35), (x + 70, 80), (45, 200, 230), -1)
        cv2.putText(frame, "OK", (x + 14, 66), 0, 0.8, (0, 0, 0), 2)
    return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


class EventBufferTests(unittest.TestCase):
    def setUp(self):
        self.camera = EventBuffer()
        self.idle = screen()
        self.left = screen(popup=1)
        self.right = screen(popup=3)

    def test_no_replay_of_baseline_or_new_stable_state(self):
        self.camera.push(self.idle, 10)
        self.assertFalse(self.camera.push(screen(quality=64), 10.1))
        self.assertTrue(self.camera.push(self.left, 10.2, action=True))
        self.assertFalse(self.camera.push(self.left, 10.3))
        selected = self.camera.select(self.left, 10.4, 3)
        self.assertEqual(selected, [self.left])
        self.assertEqual(self.camera.timestamps, (10.4,))
        self.camera.clear()
        self.assertEqual(self.camera.timestamps, ())
        self.camera.push(self.left, 10.4)
        self.camera.push(self.idle, 10.5)
        self.camera.push(self.left, 10.6)
        self.assertEqual(self.camera.select(self.left, 10.7, 3), [self.idle, self.left])

    def test_latest_can_close_a_single_frame_event(self):
        self.camera.push(self.idle, 1)
        self.camera.push(self.right, 1.1)
        latest = screen(quality=72)
        self.assertEqual(self.camera.select(latest, 1.2, 2), [self.right, latest])
        self.assertEqual(self.camera.timestamps, (1.1, 1.2))
        self.assertEqual(self.camera.select(latest, 1.2, 1), [latest])
        self.assertEqual(self.camera.timestamps, (1.2,))
        self.assertEqual(self.camera.select(latest, 1.2, 0), [])
        self.assertFalse(self.camera.timestamps)

    def test_intermediate_screen_requires_a_settled_appearance(self):
        def solid(value):
            image = np.full((192, 320, 3), value, np.uint8)
            return cv2.imencode(".jpg", image)[1].tobytes()

        middle, final = solid(220), solid(85)
        self.camera.push(self.idle, 0)
        self.camera.push(middle, 0.1)
        self.assertEqual(self.camera.select(final, 0.2, 3), [final])
        self.camera.push(middle, 0.3)
        self.assertEqual(self.camera.select(final, 0.4, 3), [middle, final])
        self.assertEqual(self.camera.timestamps, (0.3, 0.4))

    def test_revisited_baseline_is_already_known_to_the_observer(self):
        for i, frame in enumerate((self.idle, self.left, self.idle, self.idle)):
            self.camera.push(frame, i * 0.3, action=True)
        self.assertEqual(self.camera.select(self.left, 1.2, 3), [self.left])

    def test_action_pairs_keep_their_temporal_order_and_budget(self):
        sequence = [self.idle, self.left, self.idle, self.idle, self.right, self.idle]
        for index, image in enumerate(sequence):
            self.camera.push(image, index / 10, action=index in (1, 4))
        chosen = self.camera.select(self.idle, 0.6, 6)
        self.assertEqual(chosen, [self.left, self.right, self.idle])
        self.assertEqual(self.camera.timestamps, (0.1, 0.4, 0.6))
        self.assertEqual(self.camera.select(self.idle, 0.6, 2), [self.right, self.idle])

    def test_roi_prioritizes_the_local_event_without_adding_motion_frames(self):
        for region, expected in (
            (None, self.right),
            ((0, 100, 300, 540), self.left),
            ((500, 100, 1000, 540), self.right),
        ):
            with self.subTest(region=region):
                self.camera.clear()
                for i, frame in enumerate((self.idle, self.left, self.idle, self.right, self.idle)):
                    self.camera.push(frame, i / 10, roi=region)
                self.assertEqual(self.camera.select(self.idle, 0.5, 6), [expected, self.idle])

    def test_long_motion_does_not_displace_a_one_frame_popup(self):
        for flash in (False, True):
            with self.subTest(flash=flash):
                self.camera.clear()
                shots = [screen(progress=i, popup=int(flash and i == 14)) for i in range(1, 101)]
                for index, image in enumerate(shots[:-1], 1):
                    self.camera.push(image, index / 12)
                selected = self.camera.select(shots[-1], 100 / 12, 3)
                expected = [shots[13], shots[-1]] if flash else [shots[-1]]
                self.assertEqual(selected, expected)
                if flash:
                    self.assertEqual(self.camera.timestamps, (14 / 12, 100 / 12))

    def test_invalid_or_stale_samples_cannot_displace_the_current_observation(self):
        self.camera.push(self.idle, 4)
        self.assertFalse(self.camera.push(self.left, 3))
        self.assertFalse(self.camera.push(b"corrupt", 5))
        self.assertFalse(self.camera.push(self.left, float("nan")))
        self.assertEqual(self.camera.select(self.idle, 6, 3), [self.idle])
        self.assertEqual(self.camera.select(b"opaque", 7, 2), [b"opaque"])
        self.assertEqual(self.camera.timestamps, (7,))

    def test_candidate_storage_has_independent_frame_and_byte_limits(self):
        cap = max(len(self.left), len(self.right)) + 1
        with patch.object(visual_events, "MAX_BYTES", cap):
            frames = [self.idle, self.left, self.idle, self.right] * 8
            for index, image in enumerate(frames):
                self.camera.push(image, index / 8, action=True)
            self.assertLessEqual(len(self.camera._onsets), visual_events.MAX_ONSETS)
            self.assertLessEqual(sum(len(e.frame.image) for e in self.camera._events), cap)
            self.assertEqual(len(self.camera._events), 1)
        self.camera.clear()
        self.assertEqual(self.camera.select(self.idle, 6, 3), [self.idle])
