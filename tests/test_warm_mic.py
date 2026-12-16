"""Synthetic samples and key edges. Never open a microphone or call remote services."""

import asyncio
import io
import sys
import unittest
import wave
from array import array
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from skydive import audio, audio_devices, desktop, warm_mic
from skydive.agent import NoSpeech, UserError
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.warm_mic import (
    PRE_ROLL_MS,
    SECOND,
    VAD_FRAME_MS,
    VAD_SILENCE_MS,
    PreRoll,
    Take,
    VadSegmenter,
    WarmMicrophone,
)

RATE = 16000
MS = SECOND // 1000


def pcm(start, end):
    return array("h", range(start, end)).tobytes()


def read(wav):
    with wave.open(io.BytesIO(wav)) as recording:
        return recording.getframerate(), recording.readframes(recording.getnframes())


def release(take, when):
    with patch.object(warm_mic, "monotonic_ns", return_value=when):
        take.set()


class BufferTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_edges_inside_variable_packets_with_a_late_consumer(self):
        for rate in (16000, 24000, 44100, 48000):
            with self.subTest(rate=rate):

                def now(frame, rate=rate):
                    return round(frame * SECOND / rate)

                ring = PreRoll(rate)
                down, up = rate // 3 + 53, rate // 2 + 61
                take = Take(now(down), 120)
                # The worker is behind when the key-down arrives.
                ring.takes.append(take)
                left = 0
                for n in range(300):
                    right = left + (118, 370, 152)[n % 3]
                    if right >= up:
                        release(take, now(up))
                        self.assertFalse(take.result.done())
                    ring.feed(pcm(left, right), now(right))
                    self.assertLessEqual(len(ring.history), ring.capacity)
                    left = right
                    if right >= up:
                        break
                wav = await take.recording(Mock())
                self.assertEqual(read(wav), (rate, pcm(down - rate * 3 // 10, up)))
                self.assertEqual(ring.history, pcm(up, right))
                self.assertFalse(take.result.result()[0])

    async def test_two_presses_in_one_packet_do_not_share_previous_words(self):
        ring = PreRoll(1000)
        ring.feed(pcm(0, 500), 500 * MS)
        first, second = Take(505 * MS, 120), Take(514 * MS, 120)
        release(first, 510 * MS)
        release(second, 519 * MS)
        ring.takes.extend([first, second])
        ring.feed(pcm(500, 520), 520 * MS)
        self.assertEqual(read(await first.recording(Mock()))[1], pcm(205, 510))
        self.assertEqual(read(await second.recording(Mock()))[1], pcm(510, 519))
        self.assertEqual(ring.history, pcm(519, 520))

    async def test_never_drop_pause_or_low_level_tail(self):
        ring = PreRoll(RATE)
        ring.feed(bytes(2 * RATE), SECOND)
        take = Take(SECOND, 120)
        ring.takes.append(take)
        value = b"\x01\x00" * 320
        ring.feed(value, SECOND + 20 * MS)
        ring.feed(bytes(4 * RATE), 3 * SECOND + 20 * MS)
        release(take, 3 * SECOND + 40 * MS)
        ring.feed(value, 3 * SECOND + 40 * MS)
        expected = bytes(9600) + value + bytes(4 * RATE) + value
        self.assertEqual(read(await take.recording(Mock())), (RATE, expected))

    async def test_full_length_prioritizes_held_audio_and_rejects_excess(self):
        for length in (850, 1000, 1001):
            ring = PreRoll(1000)
            ring.feed(pcm(0, 500), 500 * MS)
            take = Take(500 * MS, 1)
            release(take, (500 + length) * MS)
            ring.takes.append(take)
            with patch.object(audio, "ASR_SECONDS", 1):
                ring.feed(pcm(500, 1600), 1600 * MS)
            if length > 1000:
                with self.assertRaisesRegex(UserError, "上限"):
                    await take.recording(Mock())
            else:
                self.assertEqual(
                    read(await take.recording(Mock()))[1], pcm(length - 500, length + 500)
                )

    async def test_discarded_or_disconnected_audio_cannot_leak_to_next_command(self):
        ring = PreRoll(1000)
        ring.feed(pcm(0, 500), 500 * MS)
        take = Take(500 * MS, 120)
        ring.takes.append(take)
        ring.feed(pcm(500, 540), 540 * MS)
        with patch.object(warm_mic, "monotonic_ns", return_value=550 * MS):
            take.discard()
        ring.feed(pcm(540, 580), 580 * MS)
        self.assertTrue(take.discarded)
        self.assertTrue(take.result.done())
        with self.assertRaises(NoSpeech):
            await take.recording(Mock())
        self.assertEqual(ring.history, pcm(550, 580))
        next_take = Take(581 * MS, 120)
        ring.takes.append(next_take)
        ring.feed(pcm(580, 620), 620 * MS)
        ring.clear("已断开")
        with self.assertRaisesRegex(UserError, "已断开"):
            await next_take.recording(Mock())
        self.assertFalse(ring.history)
        self.assertIsNone(ring.pcm)

    async def test_silence_and_byte_limit(self):
        for silent in (True, False):
            ring = PreRoll(1000)
            take = Take(0, 120)
            ring.takes.append(take)
            release(take, 20 * MS)
            with patch.object(audio, "ASR_BYTES", 84 if silent else 83):
                ring.feed(bytes(40) if silent else pcm(0, 20), 20 * MS)
            with self.assertRaisesRegex(UserError, "没有听到" if silent else "8 MiB"):
                await take.recording(Mock())


class DeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_stream_default_change_deferred_until_release_and_clean_shutdown(self):
        first = audio.CaptureBuffer("A")
        second = audio.CaptureBuffer("B")
        streams = [first, second]
        opened, closed = [], []

        @contextmanager
        def fake_input(name):
            stream = streams[len(opened)]
            opened.append(name)
            try:
                yield stream, RATE
            finally:
                closed.append(stream.endpoint_key)

        async def ready(key):
            async with asyncio.timeout(2):
                while mic._endpoint != key:
                    await asyncio.sleep(0.005)

        new = audio_devices.Endpoint("B", "Default", True)
        mic = WarmMicrophone()
        with (
            patch.object(audio, "open_packets", side_effect=fake_input),
            patch.object(
                audio_devices, "enumerate_devices", return_value=audio_devices.Devices((new,))
            ),
        ):
            try:
                mic.configure("")
                mic.configure("")
                first.packets.put((pcm(0, 9600), 600 * MS))
                await ready("A")
                with patch.object(warm_mic, "monotonic_ns", return_value=600 * MS):
                    take = mic.press(120)
                await mic.check_default()
                self.assertEqual(opened, [""])
                release(take, 610 * MS)
                first.packets.put((pcm(9600, 9760), 610 * MS))
                self.assertEqual(read(await take.recording(Mock()))[1], pcm(4800, 9760))
                await mic.check_default()
                first.disconnect()
                second.packets.put((pcm(50, 210), SECOND))
                await ready("B")
                self.assertEqual(mic._buffer.history, pcm(50, 210))
                self.assertEqual(opened, ["", ""])
                self.assertEqual(closed, ["A"])
            finally:
                mic.configure(None)
                first.disconnect()
                second.disconnect()
                await mic.close()
        self.assertIsNone(mic._buffer)
        self.assertEqual(closed, ["A", "B"])

    async def test_not_ready_is_explicit_and_never_sends_incomplete_take(self):
        mic = WarmMicrophone()
        with self.assertRaisesRegex(UserError, "尚未就绪"):
            await mic.press(120).recording(Mock())

    async def test_vad_segmenter_preserves_preroll_rejects_clicks_and_segments_turns(self):
        vad = VadSegmenter(RATE)
        frame_samples = RATE * VAD_FRAME_MS // 1000
        quiet = array("h", [35] * frame_samples).tobytes()
        loud = array("h", [1400] * frame_samples).tobytes()
        click = array("h", [2500] * frame_samples).tobytes()
        clock = 0

        def push(chunk, count=1):
            nonlocal clock
            takes = []
            for _ in range(count):
                clock += VAD_FRAME_MS * MS
                started, _ = vad.feed(chunk, clock)
                takes.extend(started)
            return takes

        # 400 ms ambient silence + single 20 ms click transient -> NO false utterance!
        self.assertEqual(push(quiet, 20), [])
        self.assertEqual(push(click, 1), [])
        self.assertEqual(push(quiet, 20), [])
        self.assertIsNone(vad.take)

        # Distinct lead-in marker right inside the 300 ms pre-roll window before speech onset.
        lead_marker = array("h", [42] * frame_samples).tobytes()
        push(lead_marker, PRE_ROLL_MS // VAD_FRAME_MS)

        # 240 ms of speech triggers one continuous Take with full 300 ms pre-roll intact.
        started = push(loud, 12)
        self.assertEqual(len(started), 1)
        first = started[0]
        self.assertTrue(first.continuous)
        self.assertFalse(first.is_set())

        # Brief 120 ms mid-sentence pause does NOT prematurely cut the utterance.
        self.assertEqual(push(quiet, 6), [])
        self.assertFalse(first.is_set())
        self.assertEqual(push(loud, 8), [])

        # A thinking pause followed by quieter speech stays in the same take.
        self.assertEqual(push(quiet, 42), [])
        soft = array("h", [88] * frame_samples).tobytes()
        self.assertEqual(push(soft, 60), [])
        self.assertFalse(first.is_set())
        self.assertEqual(first.last_voice_byte, len(first.draft.pcm))
        self.assertEqual(push(loud, 10), [])

        # Only a full trailing silence finalizes the utterance.
        self.assertEqual(push(quiet, VAD_SILENCE_MS // VAD_FRAME_MS), [])
        self.assertTrue(first.is_set())
        wav_rate, raw_pcm = read(await first.recording(Mock()))
        self.assertEqual(wav_rate, RATE)
        self.assertTrue(raw_pcm.startswith(lead_marker * (PRE_ROLL_MS // VAD_FRAME_MS)))

        # Immediate second utterance segments cleanly on the same stream.
        second_started = push(loud, 10)
        self.assertEqual(len(second_started), 1)
        push(quiet, VAD_SILENCE_MS // VAD_FRAME_MS)
        self.assertTrue(second_started[0].is_set())

    async def test_vad_sub_100ms_false_onset_discards_without_hanging_and_bounds_onset_buf(self):
        vad = VadSegmenter(RATE)
        frame_samples = RATE * VAD_FRAME_MS // 1000
        quiet = array("h", [35] * frame_samples).tobytes()
        hum = array("h", [175] * frame_samples).tobytes()
        cough = array("h", [1600] * frame_samples).tobytes()
        clock = 0

        def push(chunk, count=1):
            nonlocal clock
            takes = []
            for _ in range(count):
                clock += VAD_FRAME_MS * MS
                started, _ = vad.feed(chunk, clock)
                takes.extend(started)
            return takes

        # 1 spike + sustained low hum must never grow `onset_buf` unboundedly.
        push(quiet, 10)
        self.assertEqual(push(cough, 1), [])
        self.assertEqual(push(hum, 80), [])
        self.assertLessEqual(len(vad.onset_buf), vad.frame_bytes * warm_mic.VAD_ONSET_FRAMES)

        # A 60 ms cough triggers onset but never qualifies as speech.
        # an already-parked `take.recording()` MUST unblock immediately with `NoSpeech` (0 ms)!
        started = push(cough, 3)
        self.assertEqual(len(started), 1)
        transient_take = started[0]
        waiter = asyncio.create_task(transient_take.recording(Mock()))
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        push(quiet, VAD_SILENCE_MS // VAD_FRAME_MS)
        with self.assertRaises(NoSpeech):
            await asyncio.wait_for(waiter, 0.2)
        self.assertTrue(transient_take.discarded)


class KeyToWavTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch.object(desktop, "pointed_screen", return_value=Mock()))
        self.enterContext(patch.object(desktop, "foreground", return_value=42))
        self.enterContext(patch("skydive.session.QGuiApplication"))
        self.cold = self.enterContext(patch.object(audio, "record"))
        self.agent = self.enterContext(patch("skydive.session.DeepSeek")).return_value
        self.agent.transcribe = AsyncMock(return_value="你好")
        self.session = Session(Mock(), None, "test")
        self.session.configure(Preferences(warm_mic=True))
        self.perform = self.enterContext(
            patch.object(self.session, "_perform", return_value=("完成", None))
        )
        self.ring = PreRoll(1000)
        self.session.warm_mic._buffer = self.ring
        listener = Mock()
        keyboard = SimpleNamespace(Key=Mock(), Listener=listener)
        self.enterContext(patch.dict(sys.modules, {"pynput.keyboard": keyboard}))
        self.held_vks = set()
        if hasattr(desktop, "_win32_held_modifiers"):
            self.enterContext(
                patch.object(
                    desktop,
                    "_win32_held_modifiers",
                    side_effect=lambda: {
                        name
                        for vk, name in (
                            (0xA0, "Shift"),
                            (0xA1, "Shift"),
                            (0xA2, "Ctrl"),
                            (0xA3, "Ctrl"),
                            (0xA4, "Alt"),
                            (0xA5, "Alt"),
                        )
                        if vk in self.held_vks
                    },
                )
            )
        self.keys = desktop.Keys(self.session)
        self.keys.edge.connect(self.session.edge, Qt.ConnectionType.QueuedConnection)
        self.keyboard = listener.call_args.kwargs["win32_event_filter"]

    def send(self, vk, down):
        if down:
            self.held_vks.add(vk)
        else:
            self.held_vks.discard(vk)
        self.keyboard(0x100 if down else 0x101, SimpleNamespace(vkCode=vk, flags=0))

    async def asyncTearDown(self):
        self.cold.assert_not_awaited()
        task = self.session.task
        self.session.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def test_native_edges_before_qt_and_asr_waits_for_last_packet(self):
        self.ring.feed(pcm(0, 501), 501 * MS)
        with patch.object(warm_mic, "monotonic_ns", return_value=505 * MS):
            self.send(0xA4, True)
            self.send(0x51, True)
            self.send(0x51, True)
        self.assertEqual(len(self.ring.takes), 1)
        take = self.ring.takes[0]
        self.ring.feed(pcm(501, 610), 610 * MS)
        with patch.object(warm_mic, "monotonic_ns", return_value=616 * MS):
            self.send(0xA4, False)
            self.send(0x51, False)
        self.assertEqual(take.up, 616 * MS)
        self.assertIsNone(self.session.task)
        self.app.processEvents()
        task = self.session.task
        self.assertIs(self.session.released, take)
        await asyncio.sleep(0.02)
        self.agent.transcribe.assert_not_awaited()
        self.assertNotIn(True, [c.args[0] for c in self.session.island.microphone.call_args_list])
        self.ring.feed(pcm(610, 630), 630 * MS)
        await asyncio.wait_for(task, 1)
        self.agent.transcribe.assert_awaited_once()
        self.assertEqual(read(self.agent.transcribe.await_args.args[0]), (1000, pcm(205, 616)))
        self.perform.assert_awaited_once()

    async def test_escape_before_gui_dispatch_sends_nothing(self):
        self.ring.feed(pcm(0, 500), 500 * MS)
        with patch.object(warm_mic, "monotonic_ns", return_value=501 * MS):
            self.send(0xA4, True)
            self.send(0x51, True)
            self.send(0x1B, True)
            self.send(0x51, False)
        self.assertTrue(self.ring.takes[0].discarded)
        self.ring.feed(pcm(500, 550), 550 * MS)
        self.app.processEvents()
        await asyncio.sleep(0.02)
        self.agent.transcribe.assert_not_awaited()
        self.perform.assert_not_awaited()
