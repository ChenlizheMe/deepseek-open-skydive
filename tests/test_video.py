"""The fixtures are generated in temporary folders. No device or network access."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from skydive.video import open_clip, select_batch, select_frames


def clip_file(folder, frames, fps=20):
    path = Path(folder) / "fixture.avi"
    first = frames[0]
    size = first.shape[1], first.shape[0]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, size)
    if not writer.isOpened():
        raise RuntimeError("MJPEG encoder unavailable")
    try:
        for frame in frames:
            writer.write(frame)
    finally:
        writer.release()
    return path


def jpeg(frame):
    return cv2.imencode(".jpg", frame)[1].tobytes()


def still(value=30):
    return np.full((192, 320, 3), value, np.uint8)


class FrameSelectionTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())

    def test_static_repeats_and_live_latest_view(self):
        path = clip_file(self.folder, [still()] * 32)
        samples = select_frames(path, 5)
        self.assertEqual(len(samples), 1)
        self.assertTrue(samples[0].jpeg.startswith(b"\xff\xd8"))
        idle = jpeg(still())
        transient = still()
        cv2.circle(transient, (107, 109), 4, (0, 255, 255), -1)
        spike = jpeg(transient)
        batch = [idle] * 8 + [spike] + [idle] * 5
        self.assertEqual(select_batch(batch, 2), (spike, idle))
        self.assertEqual(select_batch(batch, 1), (idle,))
        self.assertEqual(select_batch([], 3), ())

    def test_visually_identical_frames_encoded_differently_are_deduplicated(self):
        frame = still(53)
        variants = [
            cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, q])[1].tobytes()
            for q in (72, 83, 90, 95)
        ]
        self.assertGreater(len(set(variants)), 1)
        self.assertEqual(select_batch(variants, 4), (variants[-1],))

    def test_single_frame_event_text_change_and_scene_cut(self):
        frames = [still(39 if i < 57 else 135) for i in range(90)]
        cv2.circle(frames[12], (256, 76), 3, (40, 210, 255), -1)
        for index in range(32, 36):
            cv2.putText(
                frames[index], "WARN", (45, 108), cv2.FONT_HERSHEY_SIMPLEX, 1, (255,) * 3, 2
            )
        samples = select_frames(clip_file(self.folder, frames), 5)
        indices = [round(p.time * 20) for p in samples]
        self.assertEqual(indices, sorted(set(indices)))
        self.assertLessEqual(len(indices), 5)
        self.assertIn(12, indices)
        self.assertTrue(any(32 <= i < 36 for i in indices))
        self.assertTrue(any(i >= 57 for i in indices))

    def test_range_is_absolute_and_end_is_exclusive(self):
        frames = [still(25 + i * 4) for i in range(50)]
        path = clip_file(self.folder, frames)
        samples = select_frames(path, budget=4, start=0.51, end=1.6)
        self.assertEqual(len(samples), 4)
        for sample in samples:
            self.assertGreaterEqual(sample.time, 0.51)
            self.assertLess(sample.time, 1.6)
            frame = cv2.imdecode(np.frombuffer(sample.jpeg, np.uint8), cv2.IMREAD_COLOR)
            self.assertAlmostEqual(frame.mean(), 25 + round(sample.time * 20) * 4, delta=3)
        for start, end in ((-1, None), (2, 1), (10, None), (float("nan"), 1)):
            with self.assertRaises(ValueError):
                select_frames(path, start=start, end=end)

    def test_sharp_structure_beats_a_blurred_copy(self):
        frame = still()
        cv2.putText(frame, "SAMPLE", (31, 112), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255,) * 3, 2)
        blurred = cv2.GaussianBlur(frame, (17, 17), 4)
        path = clip_file(self.folder, [blurred] * 7 + [frame] * 8)
        self.assertGreaterEqual(select_frames(path, 1)[0].time, 7 / 20)

    def test_bounded_probe_count_still_covers_full_clip(self):
        frames = [still(20 + i * 2) for i in range(96)]
        with patch("skydive.video.MAX_PROBES", 12):
            samples = select_frames(clip_file(self.folder, frames), 4)
        self.assertLess(samples[0].time, 1.25)
        self.assertGreater(samples[-1].time, 3.5)

    def test_webm_timebase_is_checked_against_decoded_timestamps(self):
        path = Path(self.folder) / "probe.webm"
        path.touch()
        with patch("skydive.video.cv2.VideoCapture") as video:
            reader = video.return_value
            stamps = iter(i * 1001 / 30 for i in range(31))
            reader.get.side_effect = lambda key: (
                next(stamps)
                if key == cv2.CAP_PROP_POS_MSEC
                else {cv2.CAP_PROP_FPS: 30000, cv2.CAP_PROP_FRAME_COUNT: 210270}[key]
            )
            with open_clip(path) as clip:
                self.assertAlmostEqual(clip.fps, 30000 / 1001, places=5)
                self.assertEqual(clip.stop, 210)
            reader.release.assert_called_once()
