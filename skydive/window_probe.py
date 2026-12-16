"""Exercise the packaged Windows input and capture backends on an offscreen control."""

import asyncio
import ctypes
import os
from ctypes import wintypes as win

from . import desktop, window_target
from .agent import Proposal
from .control import Pace


def _check_automation(hwnd):
    """Ensure the bundled COM bindings resolve an element without taking focus."""
    import comtypes

    from .windows import _uia_element

    comtypes.CoInitializeEx()
    element = None
    try:
        element = _uia_element(hwnd)
        return element.CurrentNativeWindowHandle == hwnd and element.CurrentProcessId == os.getpid()
    finally:
        del element
        comtypes.CoUninitialize()


async def check_window():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.CreateWindowExW.argtypes = (
        win.DWORD,
        win.LPCWSTR,
        win.LPCWSTR,
        win.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        win.HWND,
        win.HMENU,
        win.HINSTANCE,
        win.LPVOID,
    )
    api.CreateWindowExW.restype = win.HWND
    api.GetForegroundWindow.restype = win.HWND
    api.SendMessageW.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
    api.ShowWindow.argtypes = (win.HWND, ctypes.c_int)
    api.UpdateWindow.argtypes = (win.HWND,)
    api.DestroyWindow.argtypes = (win.HWND,)
    # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP. This client is never
    # brought to the desktop, even when running the check beside a live app.
    hwnd = api.CreateWindowExW(
        0x08000080, "Static", "", 0x80000000, -24000, -24000, 360, 180, None, None, None, None
    )
    if not hwnd:
        return False
    target = None
    try:
        checkbox = api.CreateWindowExW(
            0, "Button", "Test", 0x50000003, 20, 20, 200, 60, hwnd, None, None, None
        )
        if not checkbox:
            return False
        api.ShowWindow(hwnd, 4)
        api.UpdateWindow(hwnd)
        if not await asyncio.to_thread(_check_automation, hwnd):
            return False
        target = window_target.bind(hwnd, desktop.PointerState())
        before = await target.capture()
        await target.execute(Proposal("click", "Test", (100, 250)), None, Pace())
        after = await target.capture()
        return (
            before.jpeg() != after.jpeg()
            and api.SendMessageW(checkbox, 0x00F0, 0, 0) == 1
            and api.GetForegroundWindow() != hwnd
        )
    finally:
        if target:
            target.release()
        api.DestroyWindow(hwnd)
