"""Read a Win32 client surface without sampling the visible desktop."""

import asyncio
import ctypes
import threading
from ctypes import wintypes as win
from functools import lru_cache

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage

from .agent import UserError

_FAILURE = "此窗口无法在后台读取，未截取其他窗口"
# Unresponsive applications can block PrintWindow. Bound outstanding calls,
# including calls that outlive cancellation of the requesting coroutine.
_PENDING = threading.BoundedSemaphore(2)


class _BitmapHeader(ctypes.Structure):
    _fields_ = [
        ("size", win.DWORD),
        ("width", win.LONG),
        ("height", win.LONG),
        ("planes", win.WORD),
        ("bits", win.WORD),
        ("compression", win.DWORD),
        ("image_size", win.DWORD),
        ("x_resolution", win.LONG),
        ("y_resolution", win.LONG),
        ("colors", win.DWORD),
        ("important", win.DWORD),
    ]


@lru_cache(maxsize=1)
def _apis():
    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    user.GetClientRect.argtypes = (win.HWND, ctypes.POINTER(win.RECT))
    user.ClientToScreen.argtypes = (win.HWND, ctypes.POINTER(win.POINT))
    user.PrintWindow.argtypes = (win.HWND, win.HDC, win.UINT)
    user.IsHungAppWindow.argtypes = (win.HWND,)
    user.WindowFromPoint.argtypes = (win.POINT,)
    user.WindowFromPoint.restype = win.HWND
    user.GetAncestor.argtypes = (win.HWND, win.UINT)
    user.GetAncestor.restype = win.HWND
    gdi.CreateCompatibleDC.argtypes = (win.HDC,)
    gdi.CreateCompatibleDC.restype = win.HDC
    gdi.CreateDIBSection.argtypes = (
        win.HDC,
        ctypes.POINTER(_BitmapHeader),
        win.UINT,
        ctypes.POINTER(win.LPVOID),
        win.HANDLE,
        win.DWORD,
    )
    gdi.CreateDIBSection.restype = win.HBITMAP
    gdi.SelectObject.argtypes = (win.HDC, win.HANDLE)
    gdi.SelectObject.restype = win.HANDLE
    gdi.DeleteObject.argtypes = (win.HANDLE,)
    gdi.DeleteDC.argtypes = (win.HDC,)
    return user, gdi


def client_bounds(hwnd):
    user, _ = _apis()
    rect = win.RECT()
    origin = win.POINT()
    if not user.GetClientRect(hwnd, ctypes.byref(rect)) or not user.ClientToScreen(
        hwnd, ctypes.byref(origin)
    ):
        raise UserError(_FAILURE)
    if rect.right <= 0 or rect.bottom <= 0 or rect.right * rect.bottom > 33_554_432:
        raise UserError("目标窗口尺寸不可用")
    return QRect(origin.x, origin.y, rect.right, rect.bottom)


def visible_at(hwnd, point: QPoint):
    user, _ = _apis()
    top = user.WindowFromPoint(win.POINT(point.x(), point.y()))
    return bool(top and user.GetAncestor(top, 2) == hwnd)


def _print(window, size):
    window.check()
    user, gdi = _apis()
    if user.IsHungAppWindow(window.hwnd):
        raise UserError("目标窗口无响应")
    width, height = size.width(), size.height()
    header = _BitmapHeader(ctypes.sizeof(_BitmapHeader), width, -height, 1, 32)
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise UserError(_FAILURE)
    previous = bitmap = None
    try:
        pixels = win.LPVOID()
        bitmap = gdi.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(pixels), None, 0)
        if not bitmap or not pixels.value:
            raise UserError(_FAILURE)
        previous = gdi.SelectObject(dc, bitmap)
        if not previous:
            raise UserError(_FAILURE)
        # DWM composition can be black for an off-screen window. Fall back
        # to the app's own client painting, never to the desktop DC.
        for flags in (3, 1):  # PW_CLIENTONLY, first with PW_RENDERFULLCONTENT
            window.check()
            if not user.PrintWindow(window.hwnd, dc, flags):
                continue
            gdi.GdiFlush()
            data = ctypes.string_at(pixels, width * height * 4)
            image = QImage(data, width, height, width * 4, QImage.Format.Format_RGB32)
            if image.isNull():
                continue
            sample = image.scaled(
                32,
                32,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            if any(sample.pixel(x, y) & 0xFFFFFF for y in range(32) for x in range(32)):
                window.check()
                return image.copy()
        raise UserError(_FAILURE)
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


async def capture(window, size):
    if not _PENDING.acquire(blocking=False):
        raise UserError("上次窗口读取尚未结束，请稍后重试")
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def deliver(image, error):
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(image)

    def worker():
        image = error = None
        try:
            image = _print(window, size)
        except UserError as exc:
            error = exc
        except (ValueError, OSError, MemoryError):
            error = UserError(_FAILURE)
        finally:
            _PENDING.release()
        try:
            loop.call_soon_threadsafe(deliver, image, error)
        except RuntimeError:
            pass  # Shutdown can precede a blocked application returning.

    try:
        threading.Thread(target=worker, name="skydive-window", daemon=True).start()
    except RuntimeError:
        _PENDING.release()
        raise UserError(_FAILURE) from None
    try:
        return await asyncio.wait_for(future, 2.5)
    except TimeoutError:
        raise UserError("窗口读取超时，已停止") from None
