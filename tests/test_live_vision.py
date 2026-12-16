"""Bounded local sampling, using synthetic JPEGs only."""

import asyncio
import unittest
from time import monotonic
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np

from skydive.live_vision import MAX_HISTORY, MAX_HISTORY_BYTES, LiveVision, _Analysis


def picture(x, scale=1):
    view = np.full((120, 240, 3), 35, np.uint8)
    cv2.circle(view, (x, 60), 8, (0, 245, 180), -1)
    cv2.line(view, (x, 55), (x + 5, 60), (250, 90, 40), 2)
    if scale != 1:
        view = cv2.resize(view, (240 * scale, 120 * scale))
    return cv2.imencode(".jpg", view)[1].tobytes()


class LocalFrames(unittest.TestCase):
    def test_late_attention_replays_motion_and_exports_only_one_frame(self):
        stream = _Analysis()
        stream.select(picture(40, 2), picture(40), 0.0, 3)
        for i in range(1, 12):
            stream.push(picture(40 + 5 * i), i / 20, False, False)
        # The target has travelled further than the local search radius.
        track = stream.watch((125, 417, 208, 583))
        self.assertFalse(track.lost)
        self.assertGreater(track.confidence, 0.75)
        latest = picture(100, 2)
        packet = stream.select(latest, picture(100), 0.6, 3)
        self.assertEqual(packet.images, [latest])
        self.assertTrue(packet.target_moved)
        progress = {}
        packet.annotate(progress)
        self.assertGreater(progress["上次关注区"]["速度千分比每秒"][0], 0)
        self.assertNotIn("各帧相对当前毫秒", progress)
        self.assertFalse(stream.history)
        self.assertIsNone(stream.track)
        self.assertFalse(stream.select(latest, picture(100), 0.7, 3).target_moved)

    def test_local_history_has_both_limits_and_collapses_duplicates(self):
        stream = _Analysis()
        for i in range(120):
            stream._remember(picture(40 + i), i)
        self.assertEqual(len(stream.history), MAX_HISTORY)
        stream._remember(picture(159), 121)
        self.assertEqual(stream.history[-1][1], 121)
        self.assertEqual(stream.history[-2][1], 118)
        stream._remember(bytes(MAX_HISTORY_BYTES), 122)
        self.assertEqual(len(stream.history), 1)
        self.assertEqual(stream.size, MAX_HISTORY_BYTES)

    def test_frame_budget_one_keeps_newest_and_drops_event(self):
        stream = _Analysis()
        base = picture(40)
        stream.select(base, base, 0.0, 3)
        stream.push(picture(120), 0.1, True, False)
        self.assertEqual(stream.select(base, base, 0.2, 1).images, [base])
        self.assertEqual(stream.select(base, base, 0.3, 3).images, [base])

    def test_rate_tracks_local_activity_without_new_requests(self):
        with patch("skydive.live_vision.monotonic", return_value=10) as clock:
            live = LiveVision(AsyncMock(), fast=True)
            idle = live.interval
            live.acted()
            busy = live.interval
            clock.return_value = 11
            self.assertLess(busy, live.interval)
            self.assertLess(live.interval, idle)
            clock.return_value = 13
            self.assertEqual(live.interval, idle)


class CameraLifetime(unittest.IsolatedAsyncioTestCase):
    async def test_flicker_cannot_exhaust_the_live_image_budget(self):
        base, flash = picture(40), picture(120)
        live = LiveVision(AsyncMock(), fast=True)
        self.addAsyncCleanup(live.close)
        await live.begin(base, base, 0, 6)
        live.active = False
        count = 0
        for step in range(1, 13):
            live._analysis.push(flash, step - 0.5, True, False)
            packet = await live.begin(base, base, step, 6)
            live.active = False
            self.assertEqual(packet.images[-1], base)
            count += len(packet.images) - 1
        self.assertGreaterEqual(count, 4)
        self.assertLessEqual(count, 6)

    async def test_cancellation_releases_blocked_capture_and_keeps_no_images(self):
        start = asyncio.Event()
        stopped = asyncio.Event()

        async def sample():
            start.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        live = LiveVision(sample, fast=True)
        base = picture(40)
        await live.begin(base, base, monotonic(), 3)
        await asyncio.wait_for(start.wait(), 1)
        await live.close()
        self.assertTrue(stopped.is_set())
        self.assertIsNone(live._analysis.anchor)
        self.assertIsNone(live._task)
        self.assertFalse(live.active)

    async def test_transient_grab_failure_recovers_and_never_builds_a_queue(self):
        base = picture(40)
        capture = AsyncMock(side_effect=[RuntimeError("unavailable"), picture(55)])
        live = LiveVision(capture, fast=True)
        self.addAsyncCleanup(live.close)
        await live.begin(base, base, monotonic(), 3)
        self.assertTrue(await live.wait_for_change(2))
        live.active = False
        self.assertEqual(live.errors, 1)
        self.assertEqual(live.samples, 1)
        self.assertEqual(capture.await_count, 2)
        live.acted()
        self.assertFalse(await live.wait_for_change(0.01))
