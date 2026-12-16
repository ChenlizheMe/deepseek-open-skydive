"""Synthetic JPEG, PCM, model responses and windows only. Never touch a live source."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage

from skydive.agent import DeepSeek, UserError
from skydive.audio import encode_wav
from skydive.meeting import record_meeting, recover_meeting
from skydive.meeting_audio import AudioSegment
from skydive.meeting_report import (
    MAX_FIGURES,
    Digest,
    Journal,
    Note,
    Report,
    allocation,
    verified_digest,
)
from skydive.preferences import Preferences


def frame(color):
    image = QImage(96, 54, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    buffer = QByteArray()
    output = QBuffer(buffer)
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(output, "JPEG")
    return bytes(buffer)


class MeetingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.jpeg = frame("#499c95")
        self.wav = encode_wav(b"\x00\x10" * 3200, 16000)
        self.agent = Mock(preferences=Preferences(output_device="test-only"))
        self.agent.transcribe = AsyncMock(return_value="交付文档已经完成。")
        self.stopped = asyncio.Event()

    async def source(self, output_device, stop):
        self.assertEqual(output_device, "test-only")
        try:
            yield AudioSegment(0, self.wav)
            await stop.wait()
            yield AudioSegment(45, self.wav)
        finally:
            self.stopped.set()

    async def run_meeting(self, **kwargs):
        options = {
            "directory": self.folder,
            "source": self.source,
            "capture": AsyncMock(return_value=self.jpeg),
            "inspect_frame": AsyncMock(return_value={"caption": "会议议程", "key": True}),
            "summarize": AsyncMock(return_value={"summary": "交付进度"}),
            "interval": 0.005,
        }
        options.update(kwargs)
        return await asyncio.wait_for(
            record_meeting(self.agent, "本次会议请全程记录并整理图文纪要", **options), 3
        )

    async def test_mock_transport_asr_keyframes_and_verified_action_items(self):
        decisions = iter(
            [
                {"caption": "进度 <script>alert(1)</script>", "key": True},
                {"ended": True, "evidence": "会议已结束"},
                {"caption": "会议继续", "ended": False},
                {"ended": True, "evidence": "会议已结束"},
                {"ended": True, "evidence": "会议已结束"},
            ]
        )
        captions = iter(["交付文档已经完成。", "明天需要提交排期。"])
        actions = []

        def service(request):
            if request.url.path.endswith("asr"):
                self.assertIn(b"RIFF", request.content)
                actions.append("asr")
                return httpx.Response(200, json={"text": next(captions)})
            payload = json.loads(request.content)
            context = payload["messages"][-1]["content"]
            if isinstance(context, list):
                self.assertTrue(
                    context[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
                )
                actions.append("screen")
                result = next(decisions)
            else:
                actions.append("digest")
                self.assertIn("明天需要提交排期", context)
                result = {
                    "summary": "交付完成；排期待提交。<script>bad()</script>",
                    "done": [
                        {"at": 0, "quote": "交付文档已经完成"},
                        {"at": 5, "quote": "缺乏来源的额外事项"},
                    ],
                    "todo": [{"at": 45, "quote": "明天需要提交排期"}],
                }
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(result)}}]}
            )

        capture = AsyncMock(
            side_effect=[frame(color) for color in ("red", "black", "blue", "black", "black")]
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as client:
            self.agent = DeepSeek("unit-test", client)
            self.agent.preferences = Preferences(output_device="test-only")
            result = await self.run_meeting(capture=capture, inspect_frame=None, summarize=None)
        self.assertTrue(result.complete)
        self.assertTrue(self.stopped.is_set())
        self.assertEqual(actions.count("screen"), 5)
        self.assertEqual(actions.count("asr"), 2)
        self.assertEqual(actions[-1], "digest")
        self.assertIn("连续两次", result.reason)
        self.assertEqual(result.path.suffix, ".html")
        self.assertEqual(list(self.folder.iterdir()), [result.path])
        content = result.path.read_text(encoding="utf-8")
        self.assertIn("data:image/jpeg;base64,", content)
        self.assertIn("已完成", content)
        self.assertIn("待处理", content)
        self.assertNotIn("缺乏来源", content)
        self.assertNotIn("<script>", content)
        self.assertIn("&lt;script&gt;", content)
        self.assertNotIn("RIFF", content)

    async def test_window_closure_flushes_last_chunk_even_while_vision_is_waiting(self):
        never = asyncio.Event()

        async def visual(image):
            await never.wait()

        result = await self.run_meeting(
            is_open=Mock(side_effect=[True, True, False]), inspect_frame=visual
        )
        self.assertTrue(result.complete)
        self.assertIn("窗口已关闭", result.reason)
        self.assertEqual(self.agent.transcribe.await_count, 2)

    async def test_manual_finish_and_no_false_end_from_static_or_unconfirmed_frame(self):
        finish = asyncio.Event()
        reviews = AsyncMock(return_value={"caption": "暂停", "ended": True, "evidence": ""})
        calls = 0

        async def sample():
            nonlocal calls
            calls += 1
            if calls > 3:
                finish.set()
            return self.jpeg

        result = await self.run_meeting(stop=finish, capture=sample, inspect_frame=reviews)
        self.assertEqual(result.reason, "手动结束")
        self.assertEqual(reviews.await_count, 1)
        self.assertGreater(calls, 3)
        self.assertTrue(result.complete)

    async def test_disconnect_is_partial_and_retains_checkpoint(self):
        async def failed_source(key, stop):
            yield AudioSegment(2, self.wav)
            raise UserError("输出设备断开")

        result = await self.run_meeting(source=failed_source)
        self.assertFalse(result.complete)
        self.assertIn("断开", result.reason)
        self.assertTrue(result.path.with_suffix(".jsonl").is_file())
        self.assertIn("部分记录", result.path.read_text(encoding="utf-8"))

    async def test_cancellation_keeps_only_recoverable_notes_and_never_calls_summary(self):
        ready = asyncio.Event()
        summary = AsyncMock()

        async def waiting_source(key, stop):
            try:
                yield AudioSegment(1, self.wav)
                ready.set()
                await stop.wait()
            finally:
                self.stopped.set()

        job = asyncio.create_task(self.run_meeting(source=waiting_source, summarize=summary))
        await asyncio.wait_for(ready.wait(), 1)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.assertTrue(self.stopped.is_set())
        self.assertFalse(list(self.folder.glob("*.html")))
        summary.assert_not_called()
        (checkpoint,) = self.folder.glob("*.jsonl")
        self.assertNotIn(b"RIFF", checkpoint.read_bytes())
        with checkpoint.open("a", encoding="utf-8") as stream:
            stream.write('{"truncated"')
        recovered = await recover_meeting(
            self.agent, checkpoint, summarize=AsyncMock(return_value={"summary": "已恢复"})
        )
        self.assertFalse(recovered.complete)
        self.assertIn("已恢复", recovered.path.read_text(encoding="utf-8"))
        self.assertTrue(checkpoint.exists())

    async def test_invalid_recording_preconditions_do_not_start_the_audio_source(self):
        source = Mock()
        with self.assertRaises(UserError):
            await self.run_meeting(source=source, is_open=lambda: False)
        stop = asyncio.Event()
        stop.set()
        with self.assertRaises(UserError):
            await self.run_meeting(source=source, stop=stop)
        source.assert_not_called()
        self.assertFalse(list(self.folder.iterdir()))

    async def test_long_checkpoint_uses_bounded_batches_and_retains_early_and_late_frames(self):
        journal = Journal(allocation(self.folder))
        for i in range(50):
            await journal.append(90 * i, "screen", f"画面 {i}", self.jpeg)
            await journal.append(90 * i, "speech", "讨论安排" * 80)
        report = Report()
        calls = 0

        async def digest(notes, previous):
            nonlocal calls
            self.assertLessEqual(sum(len(note.text) for note in notes), 12000)
            if calls:
                self.assertEqual(previous.summary, "前序重点")
            calls += 1
            return {"summary": "前序重点"}

        await report.summarize(journal.path, digest)
        self.assertGreater(calls, 1)
        self.assertLessEqual(len(report.timeline), 30)
        self.assertLessEqual(len(report.figures), MAX_FIGURES)
        self.assertEqual((report.figures[0][0], report.figures[-1][0]), (0, 49 * 90))

    def test_only_exact_speech_quotes_with_real_timestamps_survive(self):
        note = Note(56, "speech", "今天完成了审核。")
        raw = {
            "summary": "审核完成",
            "done": [
                {"at": True, "quote": "今天完成了审核"},
                {"at": 55, "quote": "今天完成了审核"},
                {"at": 56, "quote": "今天修改了审核"},
                {"at": 56, "quote": "今天完成了审核"},
            ],
            "todo": [{"at": 56, "quote": "今天完成了审核"}],
        }
        outcome = verified_digest(raw, [note], Digest())
        self.assertEqual(outcome.done, (Note(56, "speech", "今天完成了审核"),))
        self.assertFalse(outcome.todo)
        self.assertFalse(verified_digest(raw, [Note(56, "screen", note.text)], Digest()).done)
