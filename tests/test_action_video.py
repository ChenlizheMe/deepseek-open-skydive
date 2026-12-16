"""Synthetic action sequences. Nothing here captures a desktop or contacts a model."""

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np

from skydive import action_video, video
from skydive.action_video import ActionVideo


def jpeg(value=30, *, dot=False, quality=88):
    image = np.full((192, 320, 3), value, np.uint8)
    if dot:
        cv2.circle(image, (107, 109), 4, (0, 255, 255), -1)
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


class ActionVideoTests(unittest.IsolatedAsyncioTestCase):
    async def record(self, *images):
        """Drive the actual sampling task with a virtual clock and a finite JPEG feed."""
        sample = AsyncMock(side_effect=images)
        finished = asyncio.Event()
        delays = []

        async def advance(seconds):
            delays.append(seconds)
            if sample.await_count == len(images):
                finished.set()
                await asyncio.Future()

        with (
            patch.object(action_video, "monotonic", side_effect=lambda: sum(delays)),
            patch.object(action_video, "asyncio", wraps=asyncio, sleep=advance),
        ):
            async with ActionVideo(sample) as camera:
                await asyncio.wait_for(finished.wait(), 3)
        self.assertEqual(sample.await_count, len(images))
        return camera, delays

    async def test_short_action_does_not_sample_or_decode(self):
        sample = AsyncMock()
        latest = jpeg()
        with patch.object(action_video, "_thumbnail") as decode:
            async with ActionVideo(sample) as camera:
                await asyncio.sleep(0)
            self.assertEqual(await camera.select(latest, 4), [latest])
            sample.assert_not_awaited()
            decode.assert_not_called()

    async def test_visual_changes_speed_up_sampling_and_keep_a_brief_event(self):
        idle, event, final = jpeg(), jpeg(dot=True), jpeg(104)
        camera, delays = await self.record(idle, idle, jpeg(quality=73), event, idle)
        self.assertAlmostEqual(delays[0], 0.12)
        self.assertLess(delays[1], delays[2])
        self.assertLess(delays[2], delays[3])
        self.assertLess(delays[4], delays[3])
        self.assertEqual(await camera.select(final, 2), [event, final])
        self.assertEqual(await camera.select(idle, 3), [event, idle])
        self.assertEqual(await camera.select(final, 1), [final])
        self.assertEqual(await camera.select(final, 0), [])

    async def test_static_text_at_different_resolutions_keeps_only_the_fresh_image(self):
        scene = np.full((1080, 1920, 3), 45, np.uint8)
        for y in range(16, 1024, 20):
            cv2.putText(scene, "Check progress", (60, y), 0, 0.5, (255,) * 3, 1)
        smaller = cv2.resize(scene, (1120, 630), interpolation=cv2.INTER_AREA)
        preview = cv2.imencode(".jpg", smaller)[1].tobytes()
        latest = cv2.imencode(".jpg", scene)[1].tobytes()
        camera, _ = await self.record(preview, preview, preview)
        chosen = await camera.select(latest, 4)
        self.assertEqual(chosen, [latest])
        self.assertIs(chosen[-1], latest)

    async def test_history_is_bounded_and_selection_is_chronological(self):
        images = [jpeg(i) for i in range(15, 225, 7)]
        byte_limit = 5 * len(images[0])
        with (
            patch.object(action_video, "MAX_FRAMES", 7),
            patch.object(action_video, "MAX_BYTES", byte_limit),
        ):
            camera, _ = await self.record(*images[:-1])
            self.assertLessEqual(len(camera._frames), 7)
            self.assertLessEqual(sum(len(frame[0]) for frame in camera._frames), byte_limit)
            result = await camera.select(images[-1], 3)
        self.assertIn(len(result), (2, 3))
        self.assertIs(result[-1], images[-1])
        indices = [images.index(frame) for frame in result]
        self.assertEqual(indices, sorted(set(indices)))

    async def test_early_alert_survives_multiple_history_windows(self):
        flash = jpeg(dot=True)
        sequence = [jpeg(), flash, jpeg(), *(jpeg(i) for i in range(34, 232, 4))]
        camera, _ = await self.record(*sequence)
        self.assertLessEqual(len(camera._frames), action_video.MAX_FRAMES)
        self.assertEqual(await camera.select(sequence[-1], 2), [flash, sequence[-1]])

    async def test_decoding_and_video_scoring_are_off_the_event_loop(self):
        decode, choose = action_video._thumbnail, video.select_batch
        workers = []

        def tracked(method):
            def run(*args):
                workers.append(threading.get_ident())
                return method(*args)

            return run

        with (
            patch.object(action_video, "_thumbnail", side_effect=tracked(decode)),
            patch.object(video, "select_batch", side_effect=tracked(choose)) as scorer,
        ):
            camera, _ = await self.record(jpeg(), jpeg(dot=True), jpeg())
            await camera.select(jpeg(160), 2)
            scorer.assert_called_once()
        self.assertNotIn(threading.get_ident(), workers)

    async def test_sample_errors_do_not_fail_the_action_or_lose_the_latest_frame(self):
        spike, latest = jpeg(dot=True), jpeg()
        camera, _ = await self.record(RuntimeError("capture"), b"", b"corrupt", spike)
        self.assertEqual(await camera.select(latest, 2), [spike, latest])
        with patch.object(action_video, "_choose", side_effect=RuntimeError("decode")):
            self.assertEqual(await camera.select(latest, 2), [latest])
        self.assertEqual(await camera.select(b"opaque", 2), [b"opaque"])

    async def test_capture_deadline_limits_repeated_failures(self):
        attempts = []

        async def stalled():
            attempts.append("started")
            try:
                await asyncio.Future()
            finally:
                attempts.append("stopped")

        with (
            patch.object(action_video, "FIRST_DELAY", 0),
            patch.object(action_video, "monotonic", side_effect=(0, 0.01, 301)),
            patch.object(action_video, "asyncio", wraps=asyncio) as clock,
        ):
            clock.timeout.side_effect = lambda _: asyncio.timeout(0.01)
            async with ActionVideo(stalled) as camera:
                await asyncio.wait_for(camera._task, 1)
        self.assertEqual(attempts, ["started", "stopped"])
        self.assertEqual(await camera.select(jpeg(), 2), [jpeg()])

    async def test_action_failure_is_propagated_and_discards_its_frames(self):
        started = asyncio.Event()

        async def sample():
            started.set()
            return jpeg(dot=True)

        camera = ActionVideo(sample)
        with self.assertRaisesRegex(ValueError, "execution failed"):
            async with camera:
                await asyncio.wait_for(started.wait(), 2)
                raise ValueError("execution failed")
        self.assertEqual(await camera.select(jpeg(), 3), [jpeg()])

    async def test_finish_while_last_frame_is_being_processed(self):
        ready = asyncio.Event()
        spike, latest = jpeg(dot=True), jpeg()

        async def sample():
            ready.set()
            return spike

        async with ActionVideo(sample) as camera:
            await asyncio.wait_for(ready.wait(), 2)
        self.assertEqual(await camera.select(latest, 2), [spike, latest])

    async def test_cancelling_the_action_stops_inflight_capture(self):
        ready, stopped = asyncio.Event(), asyncio.Event()

        async def blocked():
            ready.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        async def execute():
            async with ActionVideo(blocked):
                await asyncio.Future()

        job = asyncio.create_task(execute())
        await asyncio.wait_for(ready.wait(), 2)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(job, 1)
        self.assertTrue(stopped.is_set())
