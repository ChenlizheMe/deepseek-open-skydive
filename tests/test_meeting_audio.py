"""Exercise the actual loopback configuration with fake Win32 endpoints and synthetic PCM."""

import asyncio
import io
import threading
import unittest
import wave
from contextlib import contextmanager
from queue import Queue
from unittest.mock import Mock, patch

from skydive import audio_devices, meeting_audio
from skydive.agent import UserError
from skydive.audio_devices import Devices, Endpoint


@unittest.skipUnless(audio_devices.WINDOWS, "Windows miniaudio bindings")
class LoopbackTests(unittest.TestCase):
    def test_loopback_configuration_never_opens_a_microphone(self):
        import miniaudio as ma

        endpoint = Endpoint("out", "Synthetic", True, ma.ffi.new("ma_device_id *"))
        api = Mock()
        api.MA_SUCCESS = ma.lib.MA_SUCCESS
        api.ma_device_type_loopback = ma.lib.ma_device_type_loopback
        api.ma_device_config_init = ma.lib.ma_device_config_init
        api.ma_context_init.return_value = api.MA_SUCCESS
        api.ma_device_init.return_value = api.MA_SUCCESS
        api.ma_device_start.return_value = api.MA_SUCCESS
        backend = Mock(lib=api, ffi=ma.ffi, SampleFormat=ma.SampleFormat, Backend=ma.Backend)
        with meeting_audio._loopback(backend, endpoint) as packets:
            cfg = api.ma_device_init.call_args.args[1]
            self.assertEqual(cfg.deviceType, ma.lib.ma_device_type_loopback)
            self.assertEqual(cfg.sampleRate, 16000)
            self.assertEqual(cfg.capture.channels, 1)
            self.assertEqual(cfg.capture.pDeviceID, endpoint.address)
            self.assertEqual(cfg.capture.format, ma.SampleFormat.SIGNED16.value)
            self.assertEqual(api.ma_context_init.call_args.args[0][0], ma.Backend.WASAPI.value)
            pcm = ma.ffi.new("char[]", b"\x01\x00" * 80)
            cfg.dataCallback(ma.ffi.NULL, ma.ffi.NULL, pcm, 80)
            self.assertEqual(packets.queue.get_nowait(), b"\x01\x00" * 80)
            cfg.stopCallback(ma.ffi.NULL)
            self.assertTrue(packets.closed.is_set())
        api.ma_device_uninit.assert_called_once()
        api.ma_context_uninit.assert_called_once()

    def test_long_audio_preserves_exact_samples_and_final_tail(self):
        out = Endpoint("out", "Test", True)
        count = 2 * meeting_audio.SEGMENT_SECONDS * 10 + 3
        pcm = b"\x03\x00" * 1600
        stop = threading.Event()
        packet = Mock()
        packet.closed.is_set.return_value = False
        packet.dropped.is_set.return_value = False

        def read(timeout):
            if packet.queue.get.call_count == count:
                stop.set()
            return pcm

        packet.queue.get.side_effect = read

        @contextmanager
        def fake_loopback(ma, endpoint):
            self.assertIs(endpoint, out)
            yield packet

        pending = Queue()
        with (
            patch.object(audio_devices, "enumerate_devices", return_value=Devices(outputs=(out,))),
            patch.object(meeting_audio, "_loopback", side_effect=fake_loopback),
        ):
            meeting_audio._capture("", stop, pending)
        self.assertEqual(pending.qsize(), 3)
        chunks = []
        while not pending.empty():
            with wave.open(io.BytesIO(pending.get_nowait().wav)) as stream:
                self.assertEqual(stream.getframerate(), 16000)
                self.assertEqual(stream.getnchannels(), 1)
                self.assertLessEqual(stream.getnframes(), 16000 * 45)
                chunks.append(stream.readframes(stream.getnframes()))
        self.assertEqual(b"".join(chunks), pcm * count)


class StopTests(unittest.IsolatedAsyncioTestCase):
    def test_absent_output_never_falls_back_to_a_mic_or_another_device(self):
        mic = Endpoint("mic", "Mic", True)
        other = Endpoint("speaker", "Output", True)
        devices = Devices((mic,), (other,))
        self.assertIs(meeting_audio.output_for("", devices), other)
        with self.assertRaises(UserError):
            meeting_audio.output_for("mic", devices)
        with self.assertRaises(UserError):
            meeting_audio.output_for("missing", devices)

    async def test_stopping_while_waiting_for_asr_releases_the_worker(self):
        ended = asyncio.Event()
        confirmed = threading.Event()

        def capture(key, stop, pending):
            pending.put_nowait(meeting_audio.AudioSegment(0, b"test"))
            if stop.wait(2):
                confirmed.set()

        with patch.object(meeting_audio, "_capture", side_effect=capture):
            stream = meeting_audio.loopback_segments("", ended)
            self.assertEqual((await anext(stream)).wav, b"test")
            ended.set()
            self.assertTrue(await asyncio.to_thread(confirmed.wait, 1))
            await stream.aclose()
