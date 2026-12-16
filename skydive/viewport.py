"""Locate an isolated Chromium viewport and map mixed-DPI Windows coordinates."""

import ctypes
import sys
from contextlib import suppress
from math import ceil, floor

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QGuiApplication

_FOCUS_FRAME_ATTR = 9  # DWMWA_EXTENDED_FRAME_BOUNDS
_ICONIC_COORD = -30000


def _qround(value: float) -> int:
    return floor(value + 0.5) if value >= 0 else ceil(value - 0.5)


def physical_bounds(rect: QRect, scale: float, layout=()) -> QRect:
    """Infer a monitor's physical pixel bounds, clipping fractional rounding at neighbors."""
    if not rect.isValid() or scale <= 0:
        return rect
    if scale == 1.0:
        return QRect(rect)
    x0, y0 = rect.left(), rect.top()
    w, h = rect.width(), rect.height()
    # Logical extent W = round(PW / scale): ceil(W * scale) avoids -1 px underflow on
    # fractional scales like 175% (e.g. 2256x1504 -> 859 logical -> 859*1.75 = 1503.25 -> 1504),
    # while clipping against adjacent monitor origins prevents +1 px neighbor overlap.
    pw = max(1, ceil(w * scale - 1e-9))
    ph = max(1, ceil(h * scale - 1e-9))
    min_x1 = x0 + max(1, floor((w - 0.5) * scale))
    max_x1 = x0 + ceil((w + 0.5) * scale)
    min_y1 = y0 + max(1, floor((h - 0.5) * scale))
    max_y1 = y0 + ceil((h + 0.5) * scale)
    x1, y1 = x0 + pw, y0 + ph
    for other_rect, other_scale in layout:
        if not other_rect.isValid() or other_scale <= 0:
            continue
        if other_rect == rect and other_scale == scale:
            continue
        ox0, oy0 = other_rect.left(), other_rect.top()
        ow = max(1, ceil(other_rect.width() * other_scale - 1e-9))
        oh = max(1, ceil(other_rect.height() * other_scale - 1e-9))
        if min_x1 <= ox0 <= max_x1 and y0 < oy0 + oh and oy0 < y1:
            x1 = min(x1, ox0)
        if min_y1 <= oy0 <= max_y1 and x0 < ox0 + ow and ox0 < x1:
            y1 = min(y1, oy0)
    return QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def to_logical(point, screens):
    layout = tuple((s.geometry(), s.devicePixelRatio()) for s in screens)
    mapped = map_native_point(point, layout)
    return point if mapped is None else mapped


def map_native_point(point, layout):
    """Return a logical point, or None in a gap between physical displays."""
    entries = tuple(layout)
    edge = None
    for rect, scale in entries:
        if scale <= 0 or not rect.isValid():
            continue
        phys = physical_bounds(rect, scale, entries)
        if phys.contains(point):
            dx = point.x() - rect.left()
            dy = point.y() - rect.top()
            logical = QPoint(
                rect.left() + _qround(dx / scale),
                rect.top() + _qround(dy / scale),
            )
            if rect.contains(logical):
                return logical
            # A 200% or 175% panel's last physical pixel can round 1 logical unit outward;
            # clamp inside this monitor's own logical bounds.
            clamped = QPoint(
                max(rect.left(), min(logical.x(), rect.right())),
                max(rect.top(), min(logical.y(), rect.bottom())),
            )
            if edge is None:
                edge = clamped
    return edge


def normalize_native_rect(
    native_rect, screen, screens=()
) -> tuple[int, int, int, int] | None:
    """Project a Win32/UIA physical rect onto `screen` in 0..1000 planner coordinates."""
    if screen is None or native_rect is None:
        return None
    if isinstance(native_rect, QRect):
        if not native_rect.isValid():
            return None
        left, top = native_rect.left(), native_rect.top()
        right, bottom = left + native_rect.width(), top + native_rect.height()
    else:
        try:
            left, top, right, bottom = (int(v) for v in native_rect)
        except (TypeError, ValueError):
            return None
    if right <= left or bottom <= top or left <= _ICONIC_COORD or top <= _ICONIC_COORD:
        return None
    geom = screen.geometry()
    scale = screen.devicePixelRatio()
    if not geom.isValid() or not isinstance(scale, (int, float)) or scale <= 0:
        return None
    layout = tuple((s.geometry(), s.devicePixelRatio()) for s in screens) if screens else ()
    phys = physical_bounds(geom, scale, layout)
    pw, ph = phys.width(), phys.height()
    if pw <= 1 or ph <= 1:
        return None
    sx0, sy0 = phys.left(), phys.top()
    il, it = max(sx0, left), max(sy0, top)
    ir, ib = min(sx0 + pw, right), min(sy0 + ph, bottom)
    if ir <= il or ib <= it:
        return None
    x1 = round((il - sx0) * 1000 / (pw - 1))
    y1 = round((it - sy0) * 1000 / (ph - 1))
    x2 = round((ir - 1 - sx0) * 1000 / (pw - 1))
    y2 = round((ib - 1 - sy0) * 1000 / (ph - 1))
    x1, y1 = max(0, min(1000, x1)), max(0, min(1000, y1))
    x2, y2 = max(0, min(1000, x2)), max(0, min(1000, y2))
    if x2 <= x1:
        if x2 < 1000:
            x2 = x1 + 1
        else:
            x1 = x2 - 1
    if y2 <= y1:
        if y2 < 1000:
            y2 = y1 + 1
        else:
            y1 = y2 - 1
    return x1, y1, x2, y2


def windows_viewport(pid):
    """Keep the renderer in native pixels until we know which monitor owns each point."""
    from ctypes import wintypes

    api = ctypes.WinDLL("user32")
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    candidates = []
    handle = wintypes.HWND

    @callback
    def collect_child(hwnd, _):
        name = ctypes.create_unicode_buffer(100)
        if not api.IsWindowVisible(handle(hwnd)):
            return True
        api.GetClassNameW(handle(hwnd), name, len(name))
        if name.value == "Chrome_RenderWidgetHostHWND":
            box = wintypes.RECT()
            if api.GetWindowRect(handle(hwnd), ctypes.byref(box)):
                candidates.append(
                    QRect(box.left, box.top, box.right - box.left, box.bottom - box.top)
                )
        return True

    @callback
    def collect(hwnd, _):
        owner = wintypes.DWORD()
        api.GetWindowThreadProcessId(handle(hwnd), ctypes.byref(owner))
        if (
            owner.value == pid
            and api.IsWindowVisible(handle(hwnd))
            and not api.IsIconic(handle(hwnd))
        ):
            api.EnumChildWindows(handle(hwnd), collect_child, 0)
        return True

    api.EnumWindows(collect, 0)
    return max(candidates, key=lambda box: box.width() * box.height(), default=None)


async def browser_pid(browser):
    if sys.platform != "win32":
        return None
    cdp = await browser.new_browser_cdp_session()
    try:
        processes = await cdp.send("SystemInfo.getProcessInfo")
        return next((p["id"] for p in processes["processInfo"] if p["type"] == "browser"), None)
    finally:
        await cdp.detach()


async def content_rect(page):
    """Fallback viewport from the browser, already in logical coordinates."""
    # Chrome's outer window includes the toolbar and two equal frame borders.
    values = await page.evaluate("""() => {
        const edge = Math.max(0, (outerWidth - innerWidth) / 2)
        return [screenX + edge, screenY + outerHeight - innerHeight - edge,
                innerWidth, innerHeight]
    }""")
    if (
        not isinstance(values, list)
        or len(values) != 4
        or not all(type(value) in (float, int) and abs(value) < 100000 for value in values)
    ):
        return None
    return QRect(*(round(value) for value in values))


def _native_window_rect(window) -> QRect | None:
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        return None
    from ctypes import wintypes

    rect = wintypes.RECT()
    hwnd = wintypes.HWND(window)
    with suppress(OSError, AttributeError, ValueError):
        if ctypes.windll.user32.IsIconic(hwnd):
            return None
    with suppress(OSError, AttributeError, ValueError):
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, _FOCUS_FRAME_ATTR, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if (
            hr == 0
            and rect.right > rect.left > _ICONIC_COORD
            and rect.bottom > rect.top > _ICONIC_COORD
        ):
            return QRect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    if (
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        and rect.right > rect.left > _ICONIC_COORD
        and rect.bottom > rect.top > _ICONIC_COORD
    ):
        return QRect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    return None


def target_screen(window):
    if sys.platform != "win32":
        return None
    box = _native_window_rect(window)
    if box is None:
        return None
    screens = QGuiApplication.screens()
    if not screens:
        return None
    center = QPoint(box.left() + box.width() // 2, box.top() + box.height() // 2)
    direct = QGuiApplication.screenAt(to_logical(center, screens))
    if direct is not None:
        return direct
    layout = tuple((s.geometry(), s.devicePixelRatio()) for s in screens)
    best_screen = None
    best_area = 0
    for screen, (rect, scale) in zip(screens, layout):
        overlap = physical_bounds(rect, scale, layout).intersected(box)
        area = max(0, overlap.width()) * max(0, overlap.height())
        if area > best_area:
            best_area = area
            best_screen = screen
    return best_screen
