"""Explicit meeting recording only. Capture the selected render endpoint, never the mic."""

import asyncio
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from queue import Empty, Full, Queue
from time import monotonic

from . import audio_devices
from .agent import UserError
from .audio import encode_wav

RATE = 16000
SEGMENT_SECONDS = 45
BYTES_PER_SECOND = 2 * RATE
DISCONNECTED = "会议输出设备已断开或更改，已停止采集"
BACKLOG = "会议音频处理跟不上录制速度，已停止采集"


@dataclass(frozen=True)
class AudioSegment:
    at: int
    wav: bytes


def output_for(key, devices):
    for item in devices.outputs:
        if item.key == key or (not key and item.default):
            return item
    raise UserError("会议输出设备不可用，请检查耳机或扬声器")


class Packets:
    """The WASAPI thread only copies bounded PCM chunks. It never waits for ASR."""

    def __init__(self, ffi):
        self.ffi = ffi
        self.queue = Queue(maxsize=100)
        self.dropped = threading.Event()
        self.closed = threading.Event()

    def receive(self, device, output, samples, count):
        if not samples or not count:
            return
        if count > RATE:
            self.dropped.set()
            return
        try:
            self.queue.put_nowait(bytes(self.ffi.buffer(samples, count * 2)))
        except Full:
            self.dropped.set()

    def stopped(self, device):
        self.closed.set()


@contextmanager
def _loopback(ma, endpoint):
    # The Python CaptureDevice wrapper opens a microphone. Use miniaudio's
    # loopback configuration and an explicit render ID on the capture side.
    ffi, lib = ma.ffi, ma.lib
    context = ffi.new("ma_context *")
    device = ffi.new("ma_device *")
    packets = Packets(ffi)
    config = lib.ma_device_config_init(lib.ma_device_type_loopback)
    config.capture.pDeviceID = endpoint.address
    config.capture.format = ma.SampleFormat.SIGNED16.value
    config.capture.channels = 1
    config.sampleRate = RATE
    config.periodSizeInMilliseconds = 100
    # Keep both CFFI callback objects alive through ma_device_uninit.
    receive = ffi.callback(ffi.typeof(config.dataCallback), packets.receive)
    stopped = ffi.callback(ffi.typeof(config.stopCallback), packets.stopped)
    config.dataCallback = receive
    config.stopCallback = stopped
    backends = ffi.new("ma_backend[]", [ma.Backend.WASAPI.value])
    if lib.ma_context_init(backends, 1, ffi.NULL, context) != lib.MA_SUCCESS:
        raise UserError("无法连接 Windows 音频服务")
    try:
        if lib.ma_device_init(context, ffi.addressof(config), device) != lib.MA_SUCCESS:
            raise UserError("无法绑定会议输出设备")
        try:
            if lib.ma_device_start(device) != lib.MA_SUCCESS:
                raise UserError("会议系统声音采集未能启动")
            yield packets
        finally:
            lib.ma_device_uninit(device)
    finally:
        lib.ma_context_uninit(context)


def _publish(pending, start, pcm):
    if not pcm or pcm.count(0) == len(pcm):
        return
    try:
        pending.put_nowait(AudioSegment(int(start), encode_wav(pcm, RATE)))
    except Full:
        raise UserError(BACKLOG) from None


def _capture(key, stop, pending):
    if not audio_devices.WINDOWS:
        raise UserError("会议系统声音录制目前仅支持 Windows")
    import miniaudio as ma

    started = monotonic()
    endpoint = output_for(key, audio_devices.enumerate_devices())
    if stop.is_set():
        return
    maximum = SEGMENT_SECONDS * BYTES_PER_SECOND
    pcm = bytearray()
    offset = 0.0
    check_at = started + 5
    try:
        with _loopback(ma, endpoint) as packets:
            while not stop.is_set():
                if packets.closed.is_set():
                    raise UserError(DISCONNECTED)
                if packets.dropped.is_set():
                    raise UserError(BACKLOG)
                now = monotonic()
                if now >= check_at:
                    current = output_for(key, audio_devices.enumerate_devices())
                    if current.key != endpoint.key:
                        raise UserError(DISCONNECTED)
                    check_at = now + 5
                try:
                    chunk = packets.queue.get(timeout=0.1)
                except Empty:
                    # Idle WASAPI render streams can have no packets for minutes.
                    if pcm and now - started - offset >= SEGMENT_SECONDS:
                        _publish(pending, offset, pcm)
                        pcm.clear()
                    continue
                if not pcm:
                    offset = max(0, monotonic() - started - len(chunk) / BYTES_PER_SECOND)
                pcm.extend(chunk)
                if len(pcm) >= maximum:
                    segment = pcm[:maximum]
                    del pcm[:maximum]
                    _publish(pending, offset, segment)
                    offset += SEGMENT_SECONDS
    finally:
        _publish(pending, offset, pcm)


async def loopback_segments(key, stop):
    """Yield complete WAVs, closing the device even if the consumer is awaiting a model."""
    pending = Queue(maxsize=4)
    closing = threading.Event()

    async def relay_stop():
        await stop.wait()
        closing.set()

    if stop.is_set():
        return
    relay = asyncio.create_task(relay_stop())
    worker = asyncio.create_task(asyncio.to_thread(_capture, key, closing, pending))
    try:
        while not worker.done() or not pending.empty():
            try:
                segment = pending.get_nowait()
            except Empty:
                await asyncio.sleep(0.05)
            else:
                yield segment
        await worker
    finally:
        closing.set()
        relay.cancel()
        await asyncio.gather(relay, worker, return_exceptions=True)
