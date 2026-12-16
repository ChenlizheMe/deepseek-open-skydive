"""Packet boundaries, timestamps and device changes using simulated drivers only."""

import sys
import threading
import unittest
from array import array
from concurrent.futures import ThreadPoolExecutor
from queue import Empty
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from skydive import audio, audio_devices
from skydive.agent import UserError
from skydive.audio_devices import Devices, Endpoint


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.ma = MagicMock()
        self.sd = MagicMock(PortAudioError=RuntimeError)
        self.enterContext(patch.dict(sys.modules, {"miniaudio": self.ma, "sounddevice": self.sd}))
        self.enterContext(patch.object(audio_devices, "WINDOWS", False))
        self.first = Endpoint("mic-A", "Synthetic", True, 3)
        self.second = Endpoint("mic-B", "Synthetic", False, 7)
        self.scan = self.enterContext(
            patch.object(
                audio_devices, "enumerate_devices", return_value=Devices((self.first, self.second))
            )
        )
        self.now = self.enterContext(patch.object(audio, "monotonic_ns"))
        self.ok = SimpleNamespace(input_overflow=False)

    def test_wasapi_actual_lengths_default_key_and_arrival_timestamps(self):
        audio_devices.WINDOWS = True
        self.now.side_effect = [2_000_000_000, 2_022_000_000, 2_031_000_000]
        driver = self.ma.CaptureDevice.return_value.__enter__.return_value
        with audio.open_packets("") as (packets, rate):
            self.assertEqual((rate, packets.endpoint_key), (16000, "mic-A"))
            self.assertEqual(self.ma.CaptureDevice.call_args.kwargs["device_id"], 3)
            receiver = driver.start.call_args.args[0]
            for count in (118, 370, 152):
                receiver.send(array("h", [count] * count))
            for count, timestamp in (
                (118, 2_000_000_000),
                (370, 2_022_000_000),
                (152, 2_031_000_000),
            ):
                self.assertEqual(
                    packets.read_packet(), (array("h", [count] * count).tobytes(), timestamp)
                )
            driver.stop_callback()
            with self.assertRaisesRegex(UserError, "断开"):
                packets.read_packet()
        self.scan.assert_called_once()
        self.ma.CaptureDevice.return_value.__exit__.assert_called_once()
        self.sd.RawInputStream.assert_not_called()

    def test_portaudio_default_uses_opened_endpoint_and_stream_relative_adc_times(self):
        self.sd.RawInputStream.return_value.__enter__.return_value.device = 7
        self.sd.check_input_settings.side_effect = [RuntimeError(), None]
        self.now.return_value = 8_000_000_000
        with audio.open_packets("") as (packets, rate):
            self.assertEqual((packets.endpoint_key, rate), ("mic-B", 24000))
            config = self.sd.RawInputStream.call_args.kwargs
            self.assertEqual(config["blocksize"], 0)
            self.assertEqual((config["channels"], config["dtype"]), (1, "int16"))
            original = b"\x01\x02" * 240
            buffer = bytearray(original)
            timing = SimpleNamespace(currentTime=4512.050, inputBufferAdcTime=4512.030)
            config["callback"](buffer, 240, timing, self.ok)
            buffer[:] = bytes(len(buffer))
            # First frame was captured 20 ms ago, this ten-ms packet ended 10 ms ago.
            self.assertEqual(packets.read_packet(), (original, 7_990_000_000))
            config["finished_callback"]()
            with self.assertRaisesRegex(UserError, "断开"):
                packets.read_packet()
        self.sd.RawInputStream.return_value.__exit__.assert_called_once()
        self.ma.CaptureDevice.assert_not_called()

    def test_portaudio_unavailable_or_implausible_adc_does_not_shift_monotonic_origin(self):
        self.scan.side_effect = RuntimeError("metadata unavailable")
        self.now.side_effect = [10_000_000_000, 10_020_000_000, 10_040_000_000, 10_060_000_000]
        with audio.open_packets("") as (packets, _):
            self.assertEqual(packets.endpoint_key, "")
            deliver = self.sd.RawInputStream.call_args.kwargs["callback"]
            for i, adc in enumerate((0, float("nan"), 200, 3)):
                timing = SimpleNamespace(currentTime=100, inputBufferAdcTime=adc)
                data = b"\x03\x00" * (90 + i)
                deliver(data, len(data) // 2, timing, self.ok)
                self.assertEqual(packets.read_packet(), (data, 10_000_000_000 + 20_000_000 * i))

    def test_input_overflow_and_malformed_pcm_invalidate_queued_audio(self):
        for overflow, size in ((True, 40), (False, 39)):
            with self.subTest(overflow=overflow, size=size):
                self.now.return_value = 10_000_000
                with audio.open_packets("mic-B") as (packets, _):
                    self.assertEqual(packets.endpoint_key, "mic-B")
                    config = self.sd.RawInputStream.call_args.kwargs
                    self.assertEqual(config["device"], 7)
                    config["callback"](bytes(40), 20, None, self.ok)
                    status = SimpleNamespace(input_overflow=overflow)
                    config["callback"](bytes(size), 20, None, status)
                    with self.assertRaisesRegex(UserError, "丢失音频"):
                        packets.read_packet()

    def test_inactive_capture_times_out_and_never_blocks_the_driver_on_queue_overflow(self):
        packets = audio.CaptureBuffer()
        with patch.object(packets.packets, "get", side_effect=Empty) as get:
            with self.assertRaisesRegex(UserError, "未返回音频"):
                packets.read_packet()
            get.assert_called_once_with(timeout=1)
        receiver = packets.receive()
        next(receiver)
        for _ in range(packets.packets.maxsize + 1):
            receiver.send(array("h", [1]))
        with self.assertRaisesRegex(UserError, "丢失音频"):
            packets.read_packet()

    def test_disconnect_wakes_waiting_reader_without_waiting_for_packet_timeout(self):
        packets = audio.CaptureBuffer()
        waiting = threading.Event()
        get = packets.packets.get

        def wait_for_packet(timeout):
            waiting.set()
            return get(timeout=timeout)

        with (
            patch.object(packets.packets, "get", side_effect=wait_for_packet),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            result = worker.submit(packets.read_packet)
            self.assertTrue(waiting.wait(1))
            packets.disconnect()
            with self.assertRaisesRegex(UserError, "断开"):
                result.result(timeout=0.5)

    def test_adc_clock_regression_cannot_move_packets_backwards(self):
        packets = audio.CaptureBuffer()
        self.now.side_effect = [1_000_000_000, 1_010_000_000]
        for adc in (0.98, 0.80):
            timing = SimpleNamespace(currentTime=1.0, inputBufferAdcTime=adc)
            packets.portaudio(bytes(320), 160, timing, self.ok)
        self.assertEqual(packets.read_packet()[1], 990_000_000)
        self.assertEqual(packets.read_packet()[1], 1_000_000_000)

    def test_stale_disconnect_cannot_poison_reopened_device(self):
        audio_devices.WINDOWS = True
        driver = self.ma.CaptureDevice.return_value.__enter__.return_value
        with audio.open_packets("") as (old, _):
            stale_stop = driver.stop_callback
        self.scan.return_value = Devices((Endpoint("mic-C", "Synthetic", True, 9),))
        self.now.return_value = 1234
        with audio.open_packets("") as (new, _):
            stale_stop()
            self.assertEqual((old.endpoint_key, new.endpoint_key), ("mic-A", "mic-C"))
            receiver = driver.start.call_args.args[0]
            receiver.send(array("h", [44]))
            self.assertEqual(new.read_packet(), (array("h", [44]).tobytes(), 1234))
        with self.assertRaisesRegex(UserError, "未连接"), audio.open_packets("mic-A"):
            self.fail("a disconnected explicit input must not fall back")
        self.assertEqual(self.ma.CaptureDevice.call_count, 2)
