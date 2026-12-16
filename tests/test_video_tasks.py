"""Exercise media requests with temporary clips and fake network/capture endpoints."""

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from skydive import video_tasks
from skydive.agent import UserError
from skydive.video import Sample, open_clip
from tests.test_trajectory import court
from tests.test_video import clip_file, jpeg, still


class IntentTests(unittest.TestCase):
    def test_only_explicit_analysis_or_tracking_enters_video_mode(self):
        for text in (
            "分析正在播放的视频",
            "看一下这段录像讲了什么",
            "网球轨迹",
            "导出视频中球的运动轨迹",
            "选择视频文件并总结",
            "track the tennis ball",
            "summarize the video",
            r'分析 "D:\some files\test.mp4"',
        ):
            with self.subTest(text=text):
                self.assertTrue(video_tasks.requested(text))
        for text in (
            "点击视频的播放按钮",
            "点击视频分析按钮",
            "播放网球视频",
            "跟踪网球比赛的比分",
            "什么是网球轨迹",
            "如何总结视频",
            "不要分析这个视频",
            "停止追踪网球",
            "打开这个视频文件",
            "选择一个视频",
            "分析鼠标轨迹",
            "画一条卫星运动轨迹",
            "play video",
            "don't summarize this video",
            "track football",
            r"D:\test.mp4",
        ):
            with self.subTest(text=text):
                self.assertFalse(video_tasks.requested(text))

    def test_live_duration_is_bounded(self):
        self.assertEqual(video_tasks._seconds("当前窗口中的视频"), 15)
        self.assertEqual(video_tasks._seconds("追踪十五秒"), 15)
        self.assertEqual(video_tasks._seconds("2 分钟"), 60)
        self.assertEqual(video_tasks._seconds("0.1秒"), 1)
        self.assertEqual(video_tasks._seconds("track for 8 seconds"), 8)

    def test_repeated_live_frame_preserves_timestamp_order(self):
        first, second = jpeg(still(45)), jpeg(still(90))
        batch = [Sample(0, first), Sample(1, second), Sample(2, first)]
        self.assertEqual(video_tasks._representatives(batch, 3), batch[1:])


class VideoTasksTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.agent = SimpleNamespace(_chat=AsyncMock(return_value='{"summary":"摘要"}'))
        self.stop = asyncio.Event()
        self.capture = AsyncMock(side_effect=AssertionError("unexpected capture"))
        self.progress = []
        self.output = self.base / "output"
        self.folder = self.enterContext(
            patch("skydive.video_tasks._folder", return_value=self.output)
        )

    async def analyze(self, text):
        return await video_tasks.run_video(
            self.agent, text, progress=self.progress.append, capture=self.capture, stop=self.stop
        )

    async def test_file_summary_is_batched_with_timestamps_without_local_path(self):
        source = clip_file(self.base, [still(21 + 8 * i) for i in range(25)])
        self.assertEqual(await self.analyze(f'总结视频 "{source}"'), "摘要")
        self.assertEqual(self.agent._chat.await_count, 3)
        times = []
        for i, call in enumerate(self.agent._chat.await_args_list):
            rule, payload, _, frames = call.args
            self.assertIn("没有音轨", rule)
            self.assertNotIn("fixture", str(payload))
            self.assertNotIn(str(self.base), str(payload))
            self.assertEqual(len(frames), len(payload["时间秒"]))
            self.assertLessEqual(len(frames), 4)
            self.assertTrue(all(frame.startswith(b"\xff\xd8") for frame in frames))
            self.assertEqual(payload["此前摘要"], "摘要" if i else "")
            self.assertEqual(payload["最后一段"], i == 2)
            times.extend(payload["时间秒"])
        self.assertEqual(times, sorted(set(times)))
        self.capture.assert_not_awaited()
        self.folder.assert_not_called()

    async def test_explicit_picker_uses_selected_file_or_cancels(self):
        source = clip_file(self.base, [still()] * 4)
        with patch(
            "skydive.video_tasks._choose_file", new=AsyncMock(side_effect=[str(source), ""])
        ) as pick:
            self.assertEqual(await self.analyze("选择本地视频文件分析内容"), "摘要")
            self.assertIn("取消", await self.analyze("选择视频并总结"))
            self.assertEqual(pick.await_count, 2)
        self.capture.assert_not_awaited()
        self.assertEqual(self.agent._chat.await_count, 1)

    async def test_bad_paths_and_urls_never_fall_back_to_capture(self):
        for text in (
            f"分析视频 {self.base / 'missing.avi'}",
            "分析视频 https://example.com/example.mp4",
            r"分析视频 \\share\video.mp4",
            r"分析视频 Z:\demo\bad.abc",
            "分析视频 sample.avi",
        ):
            with self.subTest(text=text), self.assertRaises(UserError):
                await self.analyze(text)
        self.capture.assert_not_awaited()
        self.agent._chat.assert_not_awaited()

    async def test_file_tracking_stays_local_and_only_renders_video_when_requested(self):
        source = clip_file(self.base, [court(i) for i in range(20)])
        self.output.mkdir()
        result = await self.analyze(f'保存这个视频里的网球轨迹图 "{source}"')
        self.assertIn(str(self.output), result)
        self.assertEqual(sorted(path.suffix for path in self.output.iterdir()), [".csv", ".png"])
        folder = self.base / "movie"
        folder.mkdir()
        self.folder.return_value = folder
        result = await self.analyze(f'追踪网球并导出带轨迹的视频 "{source}"')
        self.assertIn("无声", result)
        with open_clip(folder / "trajectory.mp4") as clip:
            self.assertEqual(clip.stop, 20)
        self.agent._chat.assert_not_awaited()
        self.capture.assert_not_awaited()

    async def test_no_ball_creates_no_files_or_model_request(self):
        source = clip_file(self.base, [court(i, visible=False) for i in range(9)])
        self.assertIn("没有检测", await self.analyze(f"追踪网球 {source}"))
        self.folder.assert_not_called()
        self.agent._chat.assert_not_awaited()

    async def test_live_trajectory_outputs_still_and_csv_without_saving_recording(self):
        self.output.mkdir()
        self.capture.side_effect = [jpeg(court(i)) for i in range(20)]
        with patch("skydive.video_tasks.LIVE_SECONDS", 0.5):
            result = await self.analyze("追踪当前视频的网球轨迹，导出轨迹视频")
        self.assertIn(str(self.output), result)
        self.assertIn("实时追踪不录屏", result)
        self.assertEqual(sorted(path.suffix for path in self.output.iterdir()), [".csv", ".png"])
        self.agent._chat.assert_not_awaited()

    async def test_live_analysis_deduplicates_unchanged_frames_and_saves_nothing(self):
        self.capture = AsyncMock(return_value=jpeg(still(80)))
        with patch("skydive.video_tasks.LIVE_SECONDS", 0.45):
            self.assertEqual(await self.analyze("总结当前视频"), "摘要")
        self.assertGreater(self.capture.await_count, 1)
        self.assertEqual(self.agent._chat.await_count, 1)
        self.assertEqual(len(self.agent._chat.await_args.args[3]), 1)
        self.folder.assert_not_called()

    async def test_capture_cannot_outlive_the_requested_deadline(self):
        released = asyncio.Event()

        async def capture():
            try:
                await asyncio.Future()
            finally:
                released.set()

        self.capture.side_effect = capture
        with patch("skydive.video_tasks.LIVE_SECONDS", 0.05), self.assertRaises(UserError):
            await asyncio.wait_for(self.analyze("分析视频"), 2)
        self.assertTrue(released.is_set())
        self.agent._chat.assert_not_awaited()

    async def test_stop_cancels_pending_capture_and_leaves_no_orphan(self):
        started, released = asyncio.Event(), asyncio.Event()

        async def capture():
            started.set()
            try:
                await asyncio.Future()
            finally:
                released.set()

        self.capture.side_effect = capture
        task = asyncio.create_task(self.analyze("分析当前窗口的视频"))
        await asyncio.wait_for(started.wait(), 2)
        self.stop.set()
        self.assertIn("取消", await asyncio.wait_for(task, 2))
        self.assertTrue(released.is_set())
        self.agent._chat.assert_not_awaited()

    async def test_stop_joins_worker_and_removes_partial_exports(self):
        self.output.mkdir()
        source = clip_file(self.base, [court(i) for i in range(8)])
        started, released = threading.Event(), threading.Event()

        def blocking_render(path, points, target, *, cancel):
            target.touch()
            started.set()
            if cancel.wait(3):
                released.set()
                raise InterruptedError

        with patch("skydive.trajectory.render_trajectory", blocking_render):
            task = asyncio.create_task(self.analyze(f"追踪网球 {source}"))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.stop.set()
            self.assertIn("取消", await asyncio.wait_for(task, 2))
        self.assertTrue(released.is_set())
        self.assertFalse(self.output.exists())
