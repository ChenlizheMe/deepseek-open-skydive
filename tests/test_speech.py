"""Each held shortcut produces one recording. No physical input or network."""

import asyncio
import io
import threading
import unittest
import wave
from array import array
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtWidgets import QApplication

from skydive import audio, audio_devices, desktop
from skydive.agent import DeepSeek, NoSpeech, UserError
from skydive.intent import Decision
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.warm_mic import SECOND, VAD_FRAME_MS, VAD_SILENCE_MS, PreRoll, Take, VadSegmenter

RATE = 16000
BLOCK = RATE // audio.BLOCKS_PER_SECOND
SILENCE = bytes(2 * BLOCK)
SOUND = b"\x80\x05" * BLOCK
QUIET = b"\x01\x00" * BLOCK


class AudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_leading_pauses_and_quiet_tail_preserved_sample_for_sample(self):
        blocks = [SILENCE] * 24 + [SOUND] * 100 + [SILENCE] * 250 + [QUIET] * 9 + [SILENCE] * 30
        released = threading.Event()
        levels = []
        frames = iter(enumerate(blocks))

        def read(count):
            self.assertEqual(count, BLOCK)
            index, pcm = next(frames)
            if index == len(blocks) - 1:
                released.set()
            return pcm, False

        with (
            patch.object(audio_devices, "WINDOWS", False),
            patch.object(audio, "input_format", return_value=(None, RATE)),
            patch("sounddevice.RawInputStream") as device,
        ):
            device.return_value.__enter__.return_value.read.side_effect = read
            wav = await audio.record(released, levels.append, Preferences())

        with wave.open(io.BytesIO(wav)) as reader:
            self.assertEqual(reader.getframerate(), RATE)
            self.assertEqual(reader.readframes(reader.getnframes()), b"".join(blocks))
        self.assertEqual(len(levels), len(blocks))
        self.assertEqual(levels[0], 0)
        self.assertGreater(levels[30], 0)
        self.assertEqual(levels[200], 0)

    @unittest.skipUnless(audio_devices.WINDOWS, "miniaudio is a Windows dependency")
    def test_only_wasapi_metadata_is_read_and_same_name_endpoints_remain_distinct(self):
        import miniaudio as ma

        ffi = ma.ffi
        names = (
            ("device-1", "USB Microphone"),
            ("device-2", "USB Microphone"),
            ("device-3", "Virtual Audio Cable"),
            ("device-3", "Virtual Audio Cable"),
            ("device-4", "@System32\\drivers\\example.sys"),
            ("device-5", "  "),
        )

        def enumerate_rows(rows):
            records = ffi.new("ma_device_info[]", len(rows))
            for index, (identifier, name) in enumerate(rows):
                row = records[index]
                row.name = name.encode()
                row.isDefault = identifier == "device-1"
                raw = (identifier + "\x00").encode("utf-16-le")
                ffi.memmove(ffi.addressof(row.id), raw, len(raw))
            return audio_devices._wasapi_endpoints(ffi, records, len(rows))

        with patch.object(ma, "CaptureDevice") as recorder:
            items = enumerate_rows(names)
            self.assertEqual(items, enumerate_rows(tuple(reversed(names))))
            self.assertEqual(len(items), 3)
            self.assertEqual(
                tuple(audio_devices.display_names(items).values()),
                ("USB Microphone (1)", "USB Microphone (2)", "Virtual Audio Cable"),
            )
            for item in items:
                self.assertNotIn("device-", item.key)
            self.assertTrue(audio_devices.selected_input("", audio_devices.Devices(items)).default)
            recorder.assert_not_called()

    def test_legacy_input_migrates_only_if_unambiguous(self):
        mic = audio_devices.Endpoint("wasapi:one", "USB Mic", True)
        other = audio_devices.Endpoint("wasapi:two", "USB Mic")
        previous = "USB Mic  ·  Windows WASAPI"
        for backend in ("MME", "Windows WASAPI", "Windows DirectSound"):
            self.assertEqual(audio_devices.resolve("USB Mic  ·  " + backend, (mic,)), mic.key)
        self.assertEqual(audio_devices.resolve(previous, (mic, other)), previous)
        with self.assertRaisesRegex(UserError, "未连接"):
            audio_devices.selected_input(previous, audio_devices.Devices((mic, other)))
        with self.assertRaisesRegex(UserError, "未连接"):
            audio_devices.selected_input(other.key, audio_devices.Devices((mic,)))
        self.assertEqual(
            audio_devices.resolve("Microsoft Sound Mapper - Input  ·  MME", (mic,)), ""
        )

    @unittest.skipUnless(audio_devices.WINDOWS, "miniaudio is a Windows dependency")
    def test_wasapi_conversion_and_split_packets_for_explicit_input(self):
        import miniaudio as ma

        # Simulate a high-rate stereo endpoint with miniaudio's own PCM converter.
        samples = array("h", [1000, 3000] * 1920).tobytes()
        pcm = ma.convert_frames(
            ma.SampleFormat.SIGNED16, 2, 48000, samples, ma.SampleFormat.SIGNED16, 1, RATE
        )
        self.assertEqual(len(pcm), 2 * len(SOUND))
        selected = audio_devices.Endpoint("wasapi:selected", "USB", False, object())
        other = audio_devices.Endpoint("wasapi:default", "USB", True, object())
        with (
            patch.object(
                audio_devices,
                "enumerate_devices",
                return_value=audio_devices.Devices((other, selected)),
            ),
            patch.object(ma, "CaptureDevice") as recorder,
        ):

            def produce(callback):
                callback.send(array("h", pcm[:236]))
                callback.send(array("h", pcm[236:976]))
                callback.send(array("h", pcm[976:]))

            recorder.return_value.__enter__.return_value.start.side_effect = produce
            with audio.open_input(selected.key, 50) as (stream, rate):
                self.assertEqual(rate, RATE)
                chunks = [stream.read(BLOCK)[0], stream.read(BLOCK)[0]]
                self.assertEqual(b"".join(chunks), pcm)
            kwargs = recorder.call_args.kwargs
            self.assertIs(kwargs["device_id"], selected.address)
            self.assertEqual(kwargs["backends"], [ma.Backend.WASAPI])
            self.assertEqual((kwargs["sample_rate"], kwargs["nchannels"]), (16000, 1))
            self.assertEqual(kwargs["input_format"], ma.SampleFormat.SIGNED16)
            recorder.return_value.__exit__.assert_called_once()

    def test_disconnected_input_and_callback_overrun_discard_the_take(self):
        stream = audio.CaptureBuffer()
        callback = stream.receive()
        next(callback)
        for _ in range(stream.packets.maxsize + 1):
            callback.send(array("h", SOUND))
        with self.assertRaisesRegex(UserError, "丢失音频"):
            stream.read(BLOCK)
        stream.disconnected.set()
        with self.assertRaisesRegex(UserError, "断开"):
            stream.read(BLOCK)

    def test_no_submission_when_entire_recording_is_silent(self):
        released = threading.Event()
        stream = Mock()

        def read(_):
            released.set()
            return SILENCE, False

        stream.read.side_effect = read
        with self.assertRaisesRegex(NoSpeech, "没有听到声音"):
            audio.capture_pcm(stream, RATE, released, Mock(), 10)

    def test_overflow_or_short_frame_is_never_interpreted(self):
        for data in ((SOUND, True), (SOUND[:-2], False)):
            stream = Mock()
            stream.read.side_effect = [(SOUND, False), data]
            with self.assertRaisesRegex(UserError, "丢失音频"):
                audio.capture_pcm(stream, RATE, threading.Event(), Mock(), 10)

    def test_duration_cap_discards_entire_take(self):
        stream = Mock()
        stream.read.return_value = (SOUND, False)
        with self.assertRaisesRegex(UserError, "1 秒上限"):
            audio.capture_pcm(stream, RATE, threading.Event(), Mock(), 1)
        self.assertEqual(stream.read.call_count, audio.BLOCKS_PER_SECOND)

    def test_size_limit_checks_the_wav_header_too(self):
        stream = Mock()
        stream.read.return_value = (SOUND, False)
        with (
            patch.object(audio, "ASR_BYTES", len(SOUND) + 43),
            self.assertRaisesRegex(UserError, "8 MiB"),
        ):
            audio.capture_pcm(stream, RATE, threading.Event(), Mock(), 2)
        stream.read.assert_called_once()


class SpeechTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("skydive.window_target.bind", return_value=None))
        self.enterContext(patch.object(desktop, "foreground", return_value=42))
        self.pointed = self.enterContext(
            patch.object(desktop, "pointed_screen", return_value=self.app.primaryScreen())
        )
        self.session = Session(Mock(), None, "test")
        self.agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        self.agent.transcribe = AsyncMock(side_effect=bytes.decode)
        self.agent.complete = AsyncMock(side_effect=lambda text: Decision("command", text))
        self.action = self.enterContext(
            patch.object(self.session, "_perform", return_value=("完成", None))
        )

    async def asyncTearDown(self):
        task = self.session.task
        self.session.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    def assert_dismiss_after(self, start, seconds):
        deadline = self.session.dismiss.when()
        self.assertGreaterEqual(deadline, start + seconds)
        self.assertLessEqual(deadline, asyncio.get_running_loop().time() + seconds)

    def two_screens(self):
        primary, secondary = self.app.primaryScreen(), object()
        gui = self.enterContext(patch("skydive.session.QGuiApplication"))
        gui.screens.return_value = [primary, secondary]
        gui.primaryScreen.return_value = primary
        self.enterContext(patch("skydive.screenshots.QGuiApplication", gui))
        return primary, secondary

    async def test_voice_error_stays_on_press_screen_until_next_press(self):
        primary, secondary = self.two_screens()
        island = self.session.island

        async def capture(*args):
            island.mode, island.detail = "record", ""
            self.session.edge("talk", False)
            return b"audio"

        self.enterContext(patch.object(audio, "record", side_effect=capture))
        self.agent.transcribe.side_effect = NoSpeech("没有听清，请按住再说一次")
        self.pointed.return_value = secondary
        self.session.edge("talk", True)
        self.pointed.return_value = primary
        await self.session.task
        self.assertEqual(
            [call.args[:2] for call in island.show_state.call_args_list],
            [(secondary, "record"), (secondary, "transcribe"), (secondary, "error")],
        )
        self.pointed.assert_called_once()

        self.session.edge("talk", True)
        await self.session.task
        self.assertEqual(island.show_state.call_args.args[:2], (primary, "error"))

    async def test_operation_error_follows_explicit_display_selection(self):
        primary, secondary = self.two_screens()
        self.action.side_effect = UserError("操作已取消")
        self.session.submit_text("请在副屏后台自己玩一局")
        await self.session.task
        self.assertIs(self.session.origin.screen, primary)
        self.assertIs(self.action.await_args.args[0], secondary)
        self.assertEqual(
            self.session.island.show_state.call_args.args[:3], (secondary, "error", "操作已取消")
        )

    async def test_voice_control_status_follows_app_on_another_screen(self):
        _, secondary = self.two_screens()

        async def capture(*args):
            self.session.edge("talk", False)
            return "暂停".encode()

        async def execute(*args):
            # A workflow can switch to an app on another monitor.
            self.session.screen = secondary
            self.session.edge("talk", True)
            await self.session.dialogue.listeners[-1]
            return "完成", None

        self.enterContext(patch.object(audio, "record", side_effect=capture))
        self.action.side_effect = execute
        self.session.submit_text("切换到微信")
        await self.session.task
        states = self.session.island.show_state.call_args_list
        self.assertEqual(
            [c.args[:2] for c in states[-2:]], [(secondary, "wait"), (secondary, "done")]
        )

    async def test_missing_key_notice_uses_cursor_screen_or_primary_if_unavailable(self):
        primary, secondary = self.two_screens()
        self.session.key = ""
        self.pointed.return_value = secondary
        self.session.edge("talk", True)
        self.assertIs(self.session.island.show_state.call_args.args[0], secondary)
        self.pointed.side_effect = UserError("找不到鼠标所在的屏幕")
        self.session.edge("talk", True)
        self.assertIs(self.session.island.show_state.call_args.args[0], primary)

    async def test_unavailable_press_screen_discards_armed_recording(self):
        primary, secondary = self.two_screens()
        self.session.screen = secondary
        self.pointed.side_effect = UserError("找不到鼠标所在的屏幕")
        take = Take(0, 120)
        self.session.edge("talk", True, take)
        self.assertTrue(take.discarded)
        self.assertIsNone(self.session.task)
        self.assertEqual(
            self.session.island.show_state.call_args.args[:3],
            (primary, "error", "找不到鼠标所在的屏幕"),
        )

    async def test_empty_transcript_is_brief_and_retry_cancels_the_timer(self):
        agent = DeepSeek("test", None)
        agent._post = AsyncMock(return_value={"text": "  "})
        self.agent.transcribe = agent.transcribe
        self.enterContext(patch.object(audio, "record", return_value=b"audio"))
        start = asyncio.get_running_loop().time()
        self.session.edge("talk", True)
        self.session.edge("talk", False)
        await self.session.task
        self.assertEqual(
            self.session.island.show_state.call_args.args[1:3],
            ("error", "没有听清，请按住再说一次"),
        )
        self.action.assert_not_awaited()
        self.assert_dismiss_after(start, 2)
        timer = self.session.dismiss
        self.session.edge("talk", True)
        self.assertTrue(timer.cancelled())
        self.assertIsNone(self.session.dismiss)
        self.assertFalse(self.session.released.is_set())

    async def test_silence_and_quick_release_are_brief_without_sending_audio(self):
        take = Take(0, 120)
        take.set()
        take.result.set_result((bytearray(SILENCE), RATE))
        with patch.object(audio, "open_input") as device:
            for recording, message in ((take, "没有听到声音"), (None, "请按住快捷键")):
                with self.subTest(message=message):
                    start = asyncio.get_running_loop().time()
                    self.session.edge("talk", True, recording)
                    self.session.edge("talk", False, recording)
                    await self.session.task
                    self.assertIn(message, self.session.island.show_state.call_args.args[2])
                    self.assert_dismiss_after(start, 2)
            device.assert_not_called()
        self.agent.transcribe.assert_not_awaited()
        previous = self.session.dismiss
        start = asyncio.get_running_loop().time()
        self.session.notice("麦克风已断开，请重新连接", error=True)
        self.assertTrue(previous.cancelled())
        self.assert_dismiss_after(start, 8)

    async def test_all_completion_notices_use_two_seconds(self):
        for options in ({}, {"detail": "已保存"}, {"target": (100, 200)}, {"title": "完成" * 20}):
            with self.subTest(options=options):
                start = asyncio.get_running_loop().time()
                self.session.notice(**{"title": "完成", **options})
                self.assert_dismiss_after(start, 2)

    async def test_drawing_outlives_completion_notice_until_overlay_deadline(self):
        self.session.configure(Preferences(overlay_seconds=3))
        self.session.canvas = Mock()
        self.session.drawing = "ring(500,500,50)"
        retired, cleared = asyncio.Event(), asyncio.Event()
        self.session.island.retire.side_effect = retired.set
        self.session.canvas.clear.side_effect = cleared.set
        start = asyncio.get_running_loop().time()
        self.session.notice("已标注")
        self.assert_dismiss_after(start, 2)
        await asyncio.wait_for(retired.wait(), 3)
        self.assertFalse(cleared.is_set())
        self.assertTrue(self.session.drawing)
        self.assertAlmostEqual(self.session.dismiss.when() - start, 3, delta=0.1)
        await asyncio.wait_for(cleared.wait(), 2)
        self.assertFalse(self.session.drawing)
        self.assertIsNone(self.session.dismiss)

    async def test_only_one_transcription_and_goal_after_key_up(self):
        ready = asyncio.Event()
        words = "打开浏览器。等一下，改成只画个圈。"

        async def capture(released, level, preferences):
            for amplitude in (0.9, 0.1, 0.0, 0.0, 1.0):
                level(amplitude)
            ready.set()
            while not released.is_set():
                await asyncio.sleep(0.01)
            return words.encode()

        with patch.object(audio, "record", side_effect=capture):
            self.session.edge("talk", True)
            task = self.session.task
            await asyncio.wait_for(ready.wait(), 1)
            self.assertEqual(self.session.island.level.call_count, 5)
            self.agent.transcribe.assert_not_awaited()
            self.agent.complete.assert_not_awaited()
            self.action.assert_not_awaited()
            self.session.edge("talk", False)
            await asyncio.wait_for(task, 1)
        self.agent.transcribe.assert_awaited_once_with(words.encode())
        self.agent.complete.assert_not_awaited()
        self.action.assert_awaited_once()
        self.assertEqual(self.action.await_args.args[2], words)

    async def test_pending_utterance_preserved_in_full_on_next_press(self):
        first = "请帮我把" + "整理好的文档里的" * 260
        recordings = iter([first, "标题加粗"])

        async def capture(released, level, preferences):
            self.session.edge("talk", False)
            return next(recordings).encode()

        self.agent.complete.side_effect = [
            Decision("hold", tail=first),
        ]
        with patch.object(audio, "record", side_effect=capture):
            self.session.edge("talk", True)
            await self.session.task
            self.assertEqual(self.session.pending, first)
            self.action.assert_not_awaited()
            self.session.edge("talk", True)
            await self.session.task
            self.assertEqual(self.action.await_args.args[2], first + " 标题加粗")
            self.assertFalse(self.session.pending)

    async def _release_with_pending_preview(self, *, continuous=False, tail=b""):
        started = asyncio.Event()
        resume = asyncio.Event()
        goal = "帮我打开2048"
        spoken = bytearray(SOUND * 30)
        complete = audio.encode_wav(bytes(spoken) + tail, RATE)
        take = Take(0, 120, continuous=continuous)
        take.draft.pcm = spoken
        take.draft.rate = RATE

        async def transcribe(wav):
            started.set()
            await resume.wait()
            return goal if wav == complete else "帮我打"

        self.agent.transcribe = AsyncMock(side_effect=transcribe)
        with (
            patch.object(self.session.warm_mic, "configure"),
            patch("skydive.session.PREVIEW_DELAY", 0.005),
        ):
            if continuous:
                self.session.edge("listen", True)
                self.session._on_vad_take(take)
            else:
                self.session.edge("talk", True, take)
            await asyncio.wait_for(started.wait(), 1)
            spoken.extend(tail)
            if not continuous:
                self.session.edge("talk", False, take)
            take.complete(spoken, RATE)
            task = self.session.task
            await asyncio.sleep(0.06)
            self.action.assert_not_awaited()
            resume.set()
            await asyncio.wait_for(task, 2)
        self.action.assert_awaited_once()
        self.assertEqual(self.action.await_args.args[2], goal)
        self.assertEqual(self.agent.transcribe.await_args.args[0], complete)

    async def test_release_during_last_asr_waits_for_its_result(self):
        await self._release_with_pending_preview()
        self.agent.transcribe.assert_awaited_once()

    async def test_vad_completion_during_last_asr_waits_for_its_result(self):
        await self._release_with_pending_preview(continuous=True)
        self.agent.transcribe.assert_awaited_once()

    async def test_release_with_short_soft_final_syllable_requires_full_audio(self):
        await self._release_with_pending_preview(tail=array("h", [210] * BLOCK * 4).tobytes())

    async def test_new_vad_command_supersedes_slow_asr_but_onset_alone_does_not(self):
        started = asyncio.Event()
        resume = asyncio.Event()

        async def transcribe(wav):
            if not started.is_set():
                started.set()
                await resume.wait()
                return "打开浏览器"
            return "搜索海边的照片"

        self.agent.transcribe = AsyncMock(side_effect=transcribe)
        with patch.object(self.session.warm_mic, "configure"):
            self.session.edge("listen", True)
            first = Take(0, 30, continuous=True)
            first.complete(bytearray(SOUND * 15), RATE)
            self.session._on_vad_take(first)
            task = self.session.task
            await asyncio.wait_for(started.wait(), 1)
            second = Take(0, 30, continuous=True)
            self.session._on_vad_take(second)
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.assertFalse(self.session.dialogue.listeners[0].done())
            second.complete(bytearray(SOUND * 20), RATE)
            await asyncio.wait_for(task, 3)
        self.action.assert_awaited_once()
        self.assertEqual(self.action.await_args.args[2], "搜索海边的照片")

    async def test_new_press_replaces_running_action_without_waiting_for_model(self):
        running = asyncio.Event()
        cancelled = asyncio.Event()

        async def perform(screen, focus, goal, agent):
            if goal == "打开飞书":
                running.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            self.assertTrue(cancelled.is_set())
            return "完成", None

        self.action.side_effect = perform
        self.agent.transcribe = AsyncMock(side_effect=["打开飞书", "帮我打开2048"])
        for i in range(2):
            take = Take(0, 30)
            self.session.edge("talk", True, take)
            self.session.edge("talk", False, take)
            take.complete(bytearray(SOUND * 15), RATE)
            if not i:
                await asyncio.wait_for(running.wait(), 2)
        await asyncio.wait_for(self.session.task, 2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.action.await_args.args[2], "帮我打开2048")
        self.agent.complete.assert_not_awaited()
        self.assertEqual(len(self.session.memory.turns), 1)

    async def test_fresh_preview_transcript_reused_without_redundant_full_upload(self):
        spoken = bytearray(SOUND * 30)  # 600 ms of speech
        silent_tail = bytes(SILENCE * 35)  # 700 ms of trailing silence
        full_wav = audio.encode_wav(bytes(spoken) + silent_tail, RATE)
        self.assertFalse(audio.wav_tail_has_speech(full_wav, len(spoken)))
        with_more_speech = audio.encode_wav(bytes(spoken) + SOUND * 8, RATE)
        self.assertTrue(audio.wav_tail_has_speech(with_more_speech, len(spoken)))

        take = Take(0, 120)
        take.draft.pcm = spoken
        take.draft.rate = RATE
        previewed = asyncio.Event()

        async def transcribe_once(wav):
            previewed.set()
            return "帮我打开浏览器"

        self.agent.transcribe = AsyncMock(side_effect=transcribe_once)
        with (
            patch("skydive.session.PREVIEW_DELAY", 0.005),
            patch("skydive.session.PREVIEW_POLL", 0.01),
        ):
            self.session.edge("talk", True, take)
            await asyncio.wait_for(previewed.wait(), 1)
            await asyncio.sleep(0.01)
            self.assertEqual(self.agent.transcribe.await_count, 1)
            spoken.extend(silent_tail)
            take.set()
            take.result.set_result((spoken, RATE))
            await asyncio.wait_for(self.session.task, 2)
        # Finalize reused the preview transcript instead of uploading the full WAV again!
        self.assertEqual(self.agent.transcribe.await_count, 1)
        self.agent.complete.assert_not_awaited()
        self.action.assert_awaited_once()
        self.assertEqual(self.action.await_args.args[2], "帮我打开浏览器")

    async def test_continuous_listening_toggle_vad_turns_steering_and_esc_exit(self):
        self.session.key = ""
        self.session.edge("listen", True)
        self.assertFalse(self.session.continuous_listening)

        self.session.key = "test"
        self.session.canvas = Mock()
        with patch.object(self.session.warm_mic, "configure") as cfg_mic:
            self.session.edge("listen", True)
            self.assertTrue(self.session.continuous_listening)
            self.session.island.set_continuous.assert_called_with(True)
            self.assertEqual(self.session.island.show_state.call_args.args[1], "listen")
            cfg_mic.assert_called_once_with("")

            # Active Canvas drawing + VAD filler/NoSpeech MUST NOT clear Island or wipe Canvas!
            await self.session.paint(self.app.primaryScreen(), "arrow(200,200,400,400)")
            self.assertEqual(self.session.drawing, "arrow(200,200,400,400)")
            self.session.island.clear.reset_mock()
            self.session.canvas.clear.reset_mock()

            filler_take = Take(0, 30, continuous=True)
            filler_take.set()
            filler_take.result.set_result((bytearray(SOUND * 5), RATE))
            self.agent.transcribe = AsyncMock(return_value="嗯…")
            self.session._on_vad_take(filler_take)
            await asyncio.wait_for(self.session.task, 2)
            self.action.assert_not_awaited()
            self.session.island.clear.assert_not_called()
            self.session.canvas.clear.assert_not_called()
            self.assertEqual(self.session.drawing, "arrow(200,200,400,400)")
            self.assertIsNotNone(self.session.dismiss)
            self.assertTrue(self.session.continuous_listening)
            self.assertEqual(self.session.island.show_state.call_args.args[1], "listen")

            nospeech_take = Take(0, 30, continuous=True)
            nospeech_take.set()
            nospeech_take.result.set_result((bytearray(SILENCE * 5), RATE))
            self.session._on_vad_take(nospeech_take)
            await asyncio.wait_for(self.session.task, 2)
            self.session.island.clear.assert_not_called()
            self.session.canvas.clear.assert_not_called()
            self.assertEqual(self.session.drawing, "arrow(200,200,400,400)")

            # Real command turn + live voice steering while task runs + Esc exits everything.
            started = asyncio.Event()
            release_op = asyncio.Event()

            async def long_op(screen, focus, goal, agent):
                started.set()
                await release_op.wait()
                return "完成", None

            self.action.side_effect = long_op
            self.agent.transcribe = AsyncMock(side_effect=["嘿，打开浏览器", "两倍速"])
            cmd_take = Take(0, 30, continuous=True)
            cmd_take.set()
            cmd_take.result.set_result((bytearray(SOUND * 10), RATE))
            self.session._on_vad_take(cmd_take)
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(self.action.await_args.args[2], "打开浏览器")

            steer_take = Take(0, 30, continuous=True)
            steer_take.set()
            steer_take.result.set_result((bytearray(SOUND * 8), RATE))
            self.session._on_vad_take(steer_take)
            await asyncio.wait_for(self.session.dialogue.listeners[-1], 2)
            self.assertEqual(self.session.pace.speed, 2.0)

            # Pressing Esc stops the active task AND exits continuous listening mode.
            job = self.session.task
            self.session.edge("stop", True)
            self.assertFalse(self.session.continuous_listening)
            self.session.island.set_continuous.assert_called_with(False)
            await asyncio.gather(job, return_exceptions=True)

    async def test_sliding_window_preview_trims_hiss_caps_wav_size_and_hands_off_atomically(self):
        # Quiet ADC mic hiss never triggers speech detection; leading silence trims cleanly.
        hiss_plus_speech = bytes(QUIET * 100) + bytes(SOUND * 20)
        self.assertFalse(audio.pcm_has_speech(QUIET * 40, RATE))
        self.assertTrue(audio.pcm_has_speech(hiss_plus_speech, RATE))
        lead_offset = audio.trim_leading_silence(hiss_plus_speech, RATE, keep_lead_ms=200)
        self.assertEqual(lead_offset, (100 - 10) * len(QUIET))

        # Overlap-aware clause stitching never duplicates overlap words or shrinks text.
        locked, stitched = audio.stitch_transcript(
            "",
            "帮我打开谷歌浏览器，然后搜索今天",
            "然后搜索今天的深圳天气",
            exact_boundary=False,
        )
        self.assertEqual(locked, "帮我打开谷歌浏览器，")
        self.assertEqual(stitched, "帮我打开谷歌浏览器，然后搜索今天的深圳天气")

        # Simulate a >4.5 s multi-clause utterance with an internal 400 ms silence valley:
        # Clause 1 (2.4 s) + Valley (0.4 s) + Clause 2 (2.2 s) = 5.0 s total.
        clause_1 = bytearray(SOUND * 120 + SILENCE * 20)  # 2.8 s ending in 400 ms silence valley
        clause_2 = bytes(SOUND * 110)  # +2.2 s -> 5.0 s (> 4.2 s sliding-window cap)

        uploaded_sizes = []
        second_tick = asyncio.Event()
        replies = iter(["帮我打开谷歌浏览器，", "然后搜索今天的深圳天气"])

        async def fake_asr(wav: bytes) -> str:
            uploaded_sizes.append(len(wav))
            if len(uploaded_sizes) == 1:
                # While tick 1 finishes inside the silence valley, user speaks Clause 2.
                clause_1.extend(clause_2)
            else:
                second_tick.set()
            return next(replies)

        class TaskIsland:
            def __init__(self):
                self.mode = ""
                self.detail = ""
                self.title = ""
                self.begun = []
                self.transcribe_calls = 0

            def microphone(self, active):
                pass

            def level(self, val):
                pass

            def live_text(self, text):
                pass

            def clear(self):
                self.mode = ""

            def forget(self):
                pass

            def retire(self):
                self.mode = ""

            def set_request(self, text):
                pass

            def show_state(self, screen, mode, title, detail="", target=None):
                self.mode, self.title, self.detail = mode, title, detail
                if mode == "transcribe":
                    self.transcribe_calls += 1

            def begin_task(self, screen, request, status):
                self.mode, self.title = "wait", status
                self.begun.append((request, status))

        custom_island = TaskIsland()
        self.session.island = custom_island
        take = Take(0, 120)
        take.draft.pcm = clause_1
        take.draft.rate = RATE
        self.agent.transcribe = AsyncMock(side_effect=fake_asr)

        with (
            patch("skydive.session.PREVIEW_DELAY", 0.005),
            patch("skydive.session.PREVIEW_POLL", 0.005),
        ):
            self.session.edge("talk", True, take)
            await asyncio.wait_for(second_tick.wait(), 2)
            await asyncio.sleep(0.01)
            self.assertEqual(custom_island.detail, "帮我打开谷歌浏览器，然后搜索今天的深圳天气")
            # Second preview uploaded ONLY the anchored trailing window (< Clause 1 WAV size!).
            self.assertEqual(len(uploaded_sizes), 2)
            self.assertLess(uploaded_sizes[1], uploaded_sizes[0])

            # Add trailing silence and release: reuses stitched transcript (0 post-release uploads!)
            # and hands off via atomic `begin_task` without redundant `caption()` transcribe calls.
            clause_1.extend(SILENCE * 10)
            self.session.edge("talk", False, take)
            take.result.set_result((clause_1, RATE))
            await asyncio.wait_for(self.session.task, 2)

        self.assertEqual(len(uploaded_sizes), 2)
        self.assertEqual(custom_island.transcribe_calls, 1)  # Only edge("talk", False), no burst!
        self.assertEqual(len(custom_island.begun), 1)
        self.assertEqual(
            custom_island.begun[0][0], "帮我打开谷歌浏览器，然后搜索今天的深圳天气"
        )

    async def test_escape_discards_audio_even_if_recorder_belatedly_returns(self):
        entered = asyncio.Event()

        async def capture(released, level, preferences):
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return b"late"

        with patch.object(audio, "record", side_effect=capture):
            self.session.edge("talk", True)
            task = self.session.task
            await asyncio.wait_for(entered.wait(), 1)
            self.session.edge("stop", True)
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.agent.transcribe.assert_not_awaited()
            self.action.assert_not_awaited()

    async def test_vad_false_onset_manual_alt_q_coexistence_and_midtask_cleanup(self):
        # Odd byte offsets & multi-clause early punctuation safety in `audio.py`.
        self.assertEqual(audio.amplitude(b"\x01"), 0.0)
        quiet_samples = b"\x02\x00" * (BLOCK * 10)
        quiet_wav = audio.encode_wav(quiet_samples, RATE)
        self.assertFalse(audio.pcm_has_speech(quiet_samples, RATE, start=3))
        self.assertFalse(audio.wav_tail_has_speech(quiet_wav, 3))
        locked, stitched = audio.stitch_transcript(
            "",
            "先打开微信，再打开谷歌浏览器",
            "然后搜索深圳天气",
            exact_boundary=False,
        )
        self.assertEqual(locked, "先打开微信，再打开谷歌浏览器")
        self.assertEqual(stitched, "先打开微信，再打开谷歌浏览器然后搜索深圳天气")

        # Enable Ctrl+Alt+Q continuous listening while `warm_mic` preference is False (default).
        self.assertFalse(self.session.preferences.warm_mic)
        ring = PreRoll(RATE)
        vad = VadSegmenter(RATE)
        self.session.warm_mic._buffer = ring
        self.session.warm_mic._vad = vad
        with (
            patch.object(self.session.warm_mic, "configure"),
            patch.object(audio, "record", side_effect=AssertionError("competing cold stream")),
        ):
            self.session.edge("listen", True)
            self.assertTrue(self.session.continuous_listening)

            # A short false onset is discarded after a quiet interval.
            frame_samples = RATE * VAD_FRAME_MS // 1000
            cough = array("h", [1600] * frame_samples).tobytes()
            quiet = array("h", [30] * frame_samples).tobytes()
            ms_ns = SECOND // 1000
            clock = 0
            started = []
            for _ in range(3):
                clock += VAD_FRAME_MS * ms_ns
                takes, _ = vad.feed(cough, clock)
                started.extend(takes)
            self.assertEqual(len(started), 1)
            self.session._on_vad_take(started[0])
            await asyncio.sleep(0)
            self.assertIsNotNone(self.session.task)
            for _ in range(VAD_SILENCE_MS // VAD_FRAME_MS):
                clock += VAD_FRAME_MS * ms_ns
                vad.feed(quiet, clock)
            await asyncio.wait_for(self.session.task, 0.5)
            self.action.assert_not_awaited()
            self.assertEqual(self.session.island.show_state.call_args.args[1], "listen")

            # 2) Manual Alt+Q while continuous_listening=True uses warm_mic.press (never audio.record)!
            manual_take = self.session.arm_voice()
            self.assertIsInstance(manual_take, Take)
            self.assertFalse(manual_take.continuous)
            self.session.edge("talk", True, manual_take)
            # Stray queued VAD take during manual hold is discarded without clobbering manual_take.
            stray_vad = Take(0, 30, continuous=True)
            self.session._on_vad_take(stray_vad)
            self.assertTrue(stray_vad.discarded)
            self.assertIs(self.session.released, manual_take)
            self.agent.transcribe = AsyncMock(return_value="打开记事本")
            self.session.edge("talk", False, manual_take)
            manual_take.complete(bytearray(SOUND * 8), RATE)
            await asyncio.wait_for(self.session.task, 1)
            self.assertEqual(self.action.await_args.args[2], "打开记事本")

            # 3) Mid-task continuous VAD take early exit cleans up microphone(False) & live_text("").
            op_started = asyncio.Event()
            op_finish = asyncio.Event()

            async def running_op(*_args):
                op_started.set()
                await op_finish.wait()
                return "完成", None

            self.action.side_effect = running_op
            self.agent.transcribe = AsyncMock(side_effect=["帮我查资料", "两倍速"])
            first_take = Take(0, 30, continuous=True)
            first_take.complete(bytearray(SOUND * 8), RATE)
            self.session._on_vad_take(first_take)
            await asyncio.wait_for(op_started.wait(), 1)

            self.session.island.microphone.reset_mock()
            self.session.island.live_text.reset_mock()
            mid_take = Take(0, 30, continuous=True)
            self.session._on_vad_take(mid_take)
            self.assertTrue(self.session.pace.speaking)
            self.session._on_vad_level(0.42)
            self.session.island.level.assert_called_with(0.42)
            mid_take.complete(bytearray(SOUND * 6), RATE)
            await asyncio.wait_for(self.session.dialogue.listeners[-1], 1)
            self.assertFalse(self.session.pace.speaking)
            self.assertIn(False, [c.args[0] for c in self.session.island.microphone.call_args_list])
            self.assertEqual(self.session.island.live_text.call_args.args, ("",))

            op_finish.set()
            await asyncio.wait_for(self.session.task, 1)
