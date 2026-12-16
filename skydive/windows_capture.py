"""Filter Skydive windows from our own frames without affecting other recorders."""

import asyncio
import ctypes as ct
from concurrent.futures import Future
from ctypes import wintypes as win
from math import ceil

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtGui import QImage, QPainter


def _tiles(length, limit):
    """Equal-sized spans keep the control reusable. Overlap only at the far edge."""
    count = ceil(length / limit)
    size = ceil(length / count)
    return size, [min(i * size, length - size) for i in range(count)]


class _Header(ct.Structure):
    """MAGIMAGEHEADER, passed by value to the magnifier callback."""

    _fields_ = [
        ("width", win.UINT),
        ("height", win.UINT),
        ("format", ct.c_byte * 16),
        ("stride", win.UINT),
        ("offset", win.UINT),
        ("size", ct.c_size_t),
    ]


class _Magnifier:
    """A never-shown, 1:1 magnifier. All HWND operations run on one worker."""

    def __init__(self):
        self.user = ct.WinDLL("user32")
        self.mag = ct.WinDLL("Magnification")
        callback = ct.WINFUNCTYPE(
            win.BOOL,
            win.HWND,
            win.LPVOID,
            _Header,
            win.LPVOID,
            _Header,
            win.RECT,
            win.RECT,
            win.HRGN,
        )
        self.callback = callback(self._receive)
        self.user.CreateWindowExW.argtypes = (
            win.DWORD,
            win.LPCWSTR,
            win.LPCWSTR,
            win.DWORD,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            win.HWND,
            win.HMENU,
            win.HINSTANCE,
            win.LPVOID,
        )
        self.user.CreateWindowExW.restype = win.HWND
        self.user.DestroyWindow.argtypes = (win.HWND,)
        self.mag.MagSetImageScalingCallback.argtypes = (win.HWND, callback)
        self.mag.MagSetWindowFilterList.argtypes = (
            win.HWND,
            win.DWORD,
            ct.c_int,
            ct.POINTER(win.HWND),
        )
        self.mag.MagSetWindowSource.argtypes = (win.HWND, win.RECT)
        self.host = self.child = self.size = self.frame = None
        if not self.mag.MagInitialize():
            raise OSError("Windows magnification unavailable")

    def _receive(self, _hwnd, src, header, *_):
        # The callback owns the memory only until it returns. Reject partial
        # or unexpectedly formatted frames instead of using a stale image.
        if not self.size:
            return False
        width, height = self.size
        length = width * height * 4
        if (
            not src
            or (header.width, header.height) != (width, height)
            or header.stride != width * 4
            or header.offset + length > header.size
        ):
            return False
        image = QImage(width, height, QImage.Format.Format_RGB32)
        if image.isNull():
            return False
        data = ct.c_char.from_buffer(image.bits())
        ct.memmove(ct.addressof(data), src + header.offset, length)
        self.frame = image
        return True

    def _destroy(self):
        if self.host:
            self.user.DestroyWindow(self.host)
        self.host = self.child = self.size = self.frame = None

    def close(self):
        self._destroy()
        self.mag.MagUninitialize()
        self.callback = None

    def _create(self, width, height):
        self._destroy()
        # The control must fit on the primary display even when its source
        # lives at negative desktop coordinates on a larger monitor.
        # WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP
        self.host = self.user.CreateWindowExW(
            0x08080080,
            "Static",
            None,
            0x80000000,
            0,
            0,
            width,
            height,
            None,
            None,
            None,
            None,
        )
        if not self.host:
            return False
        # WS_CHILD | WS_VISIBLE. The parent stays hidden and never takes focus.
        self.child = self.user.CreateWindowExW(
            0,
            "Magnifier",
            None,
            0x50000000,
            0,
            0,
            width,
            height,
            self.host,
            None,
            None,
            None,
        )
        if not self.child or not self.mag.MagSetImageScalingCallback(self.child, self.callback):
            self._destroy()
            return False
        self.size = width, height
        return True

    def read(self, bounds, handles):
        x, y, width, height = bounds
        max_w = self.user.GetSystemMetrics(0)
        max_h = self.user.GetSystemMetrics(1)
        if min(width, height, max_w, max_h) < 1:
            return None
        w, columns = _tiles(width, max_w)
        h, rows = _tiles(height, max_h)
        if (w, h) != self.size and not self._create(w, h):
            return None
        windows = (win.HWND * len(handles))(*handles)
        if not self.mag.MagSetWindowFilterList(self.child, 0, len(handles), windows):
            return None
        if self.size == (width, height):
            return self._grab(x, y)
        image = QImage(width, height, QImage.Format.Format_RGB32)
        if image.isNull():
            return None
        with QPainter(image) as painter:
            for top in rows:
                for left in columns:
                    tile = self._grab(x + left, y + top)
                    if tile is None:
                        return None
                    painter.drawImage(left, top, tile)
        return image

    def _grab(self, x, y):
        width, height = self.size
        source = win.RECT(x, y, x + width, y + height)
        self.frame = None
        try:
            if self.mag.MagSetWindowSource(self.child, source):
                return self.frame
        finally:
            self.frame = None


class _Worker(QObject):
    """Keep the native message pump responsive even between capture requests."""

    requested = Signal(object, object, object)

    def __init__(self, thread):
        super().__init__()
        self.camera = None
        self.moveToThread(thread)
        self.requested.connect(self.read)
        thread.finished.connect(self.close)
        thread.finished.connect(self.deleteLater)

    @Slot(object, object, object)
    def read(self, bounds, handles, result):
        if not result.set_running_or_notify_cancel():
            return
        try:
            if self.camera is None:
                self.camera = _Magnifier()
            result.set_result(self.camera.read(bounds, handles))
        except (AttributeError, OSError):
            # Windows configurations without image callbacks use Qt capture.
            result.set_result(None)
        except Exception as exc:  # noqa: BLE001 - forward worker errors to the awaiting coroutine
            result.set_exception(exc)

    @Slot()
    def close(self):
        if self.camera is not None:
            self.camera.close()
            self.camera = None


_worker = _thread = None


async def grab(bounds, handles):
    global _worker, _thread
    if _worker is None:
        _thread = QThread()
        _worker = _Worker(_thread)
        _thread.start()
    result = Future()
    _worker.requested.emit(bounds, handles, result)
    return await asyncio.wrap_future(result)


def shutdown():
    global _worker, _thread
    if _thread is not None:
        _thread.quit()
        _thread.wait()
        _worker = _thread = None
