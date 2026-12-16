"""Generate short local clips with known ball positions and distracting graphics."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event

import cv2
import numpy as np

from skydive.drawing import parse_scene
from skydive.trajectory import (
    BallTracker,
    export_points,
    render_trajectory,
    track_ball,
    trajectory_drawing,
)
from skydive.video import open_clip
from tests.test_video import clip_file


def court(index, *, visible=True, cut=False):
    frame = np.full((192, 320, 3), (147, 49, 12) if cut else (42, 151, 37), np.uint8)
    cv2.line(frame, (25, 186), (65, 9), (235, 235, 235), 2)
    cv2.circle(frame, (155, 32), 7, (0, 237, 234), -1)
    cv2.rectangle(frame, (5 + index, 3), (15 + index, 11), (0, 239, 240), -1)
    if visible:
        position = (28 + 5 * index, round(121 + 34 * np.cos(index * 0.16)))
        cv2.circle(frame, position, 5, (11, 255, 24) if cut else (12, 249, 233), -1, cv2.LINE_AA)
    return frame


class BallTrackingTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_missing_samples_are_omitted_and_scene_cuts_begin_new_segments(self):
        hidden = range(10, 15)
        frames = [court(i, visible=i not in hidden, cut=i >= 30) for i in range(50)]
        source = clip_file(self.base, frames)
        points = track_ball(source)
        self.assertEqual(
            [point.frame for point in points], [i for i in range(50) if i not in hidden]
        )
        for point in points:
            self.assertEqual(point.segment, int(point.frame >= 30))
            self.assertAlmostEqual(point.x, 28 + 5 * point.frame, delta=2)
            self.assertAlmostEqual(point.y, 121 + 34 * np.cos(point.frame * 0.16), delta=2)
            self.assertAlmostEqual(point.time, point.frame / 20)
            self.assertGreater(point.confidence, 0)
            self.assertLessEqual(point.confidence, 1)
            self.assertEqual((point.width, point.height), (320, 192))
        paths = parse_scene(trajectory_drawing(points))
        self.assertEqual([shape.name for shape in paths], ["path", "ring"])
        self.assertEqual(len(paths[0].args[0]), 25)
        self.assertEqual(paths[0].args[0][-1], paths[1].args[:2])

    def test_rejects_static_balls_moving_score_graphics_and_isolated_flashes(self):
        source = clip_file(self.base, [court(i, visible=i in (6, 22, 23)) for i in range(32)])
        self.assertEqual(track_ball(source), [])
        self.assertEqual(trajectory_drawing([]), "")
        output = self.base / "empty.png"
        with self.assertRaisesRegex(ValueError, "没有检测"):
            render_trajectory(source, [], output)
        self.assertFalse(output.exists())

    def test_tracking_coordinates_stay_in_source_pixels_after_downscaling(self):
        tracker = BallTracker(30)
        points = []
        for i in range(8):
            frame = cv2.resize(court(i), (1600, 960), interpolation=cv2.INTER_LINEAR)
            points.extend(tracker.push(frame, i))
        self.assertEqual(len(points), 8)
        self.assertAlmostEqual(points[-1].x, 5 * (28 + 5 * 7), delta=4)
        self.assertEqual(points[-1].width, 1600)

    def test_export_absolute_times_drawn_still_and_playable_movie(self):
        source = clip_file(self.base, [court(i) for i in range(24)])
        points = track_ball(source, start=0.25, end=1)
        self.assertEqual([point.frame for point in points], list(range(5, 20)))
        data = export_points(points, self.base / "points.csv")
        with data.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertAlmostEqual(float(rows[0]["time"]), 0.25)
        self.assertEqual(len(rows), 15)
        payload = export_points(points, self.base / "points.json")
        self.assertEqual(json.loads(payload.read_text())[0]["frame"], 5)
        still = render_trajectory(source, points, self.base / "result.png")
        image = cv2.imdecode(np.frombuffer(still.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape, (192, 320, 3))
        x, y = round(points[0].x), round(points[0].y)
        self.assertGreater(int(image[y, x, 1]), 195)
        movie = render_trajectory(source, points, self.base / "result.avi", start=0.25, end=1)
        with open_clip(movie) as encoded:
            self.assertEqual(encoded.fps, 20)
            self.assertEqual(len(list(encoded.frames())), 15)
        with self.assertRaises(FileExistsError):
            export_points(points, data)
        with self.assertRaises(FileExistsError):
            render_trajectory(source, points, movie)

    def test_cancel_before_decoding_releases_input_and_creates_no_movie(self):
        source = clip_file(self.base, [court(i) for i in range(7)])
        points = track_ball(source)
        cancel = Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            track_ball(source, cancel=cancel)
        target = self.base / "cancelled.mp4"
        with self.assertRaises(InterruptedError):
            render_trajectory(source, points, target, cancel=cancel)
        self.assertFalse(target.exists())
        source.unlink()
