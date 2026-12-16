"""Focus an already open application. Only the matched name is shown to the user."""

import asyncio
import ctypes
import sys
import threading
from dataclasses import dataclass
from unicodedata import normalize

from .agent import AppLookupError, FocusChanged, UserError
from .desktop import foreground
from .preferences import KEY_PATTERN


@dataclass(frozen=True)
class Window:
    handle: int
    title: str


class WindowMissing(UserError):
    """No such window exists. A planner may choose another route to the goal."""


_SHELL_CLASSES = frozenset(
    {
        "progman",
        "workerw",
        "shell_traywnd",
        "shell_secondarytraywnd",
        "#32768",
        "tooltips_class32",
        "sysshadow",
        "tasklistthumbnailwnd",
        "ime",
        "msctfime ui",
    }
)
_APP_FRAME_STYLES = 0x00C00000 | 0x00080000 | 0x00040000 | 0x00020000 | 0x00010000
_APP_EX_STYLES = 0x00040000
_SKIP_EX_STYLES = 0x00000080 | 0x08000000 | 0x00000020


def _is_cloaked(handle) -> bool:
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        cloaked = wintypes.DWORD()
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(handle), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return result == 0 and bool(cloaked.value)
    except Exception:  # noqa: BLE001
        return False


def window_at_point(point, screen):
    if sys.platform != "win32" or point is None or screen is None:
        return None
    import win32gui

    try:
        scale = screen.devicePixelRatio()
        if not isinstance(scale, (int, float)) or scale <= 0:
            return None
        origin = screen.geometry().topLeft()
        native = origin + (point - origin) * scale
        child = win32gui.WindowFromPoint((native.x(), native.y()))
        return win32gui.GetAncestor(child, 2) if child else None  # GA_ROOT
    except win32gui.error:
        return None


def window_rect(handle) -> tuple[int, int, int, int] | None:
    if sys.platform != "win32" or not isinstance(handle, int) or handle <= 0:
        return None
    import win32gui

    try:
        if not win32gui.IsWindow(handle):
            return None
        rect = win32gui.GetWindowRect(handle)
        if (
            isinstance(rect, tuple)
            and len(rect) == 4
            and all(isinstance(v, int) for v in rect)
            and rect[2] > rect[0]
            and rect[3] > rect[1]
        ):
            return rect
    except win32gui.error:
        return None
    return None


def inactive_window(point, screen, current):
    """Only focus a visible desktop application window under the intended click."""
    if sys.platform != "win32" or not current:
        return None
    import win32gui

    try:
        if not win32gui.IsWindow(current) or not screen.availableGeometry().contains(point):
            return None
        handle = window_at_point(point, screen)
        if not handle or handle == current:
            return None
        if not win32gui.IsWindowEnabled(handle) or not win32gui.IsWindowVisible(handle):
            return None
        # Leave menus, tool windows, the desktop, overlays and shell UI to normal clicks.
        style = win32gui.GetWindowLong(handle, -16)
        extended = win32gui.GetWindowLong(handle, -20)
        if style & (0x40000000 | 0x20000000) or extended & _SKIP_EX_STYLES:
            return None
        class_name = (win32gui.GetClassName(handle) or "").strip().casefold()
        if class_name in _SHELL_CLASSES:
            return None
        owner = win32gui.GetWindow(handle, 4)
        if owner == current:
            return None
        has_app_frame = bool(style & _APP_FRAME_STYLES or extended & _APP_EX_STYLES)
        if not has_app_frame and owner:
            return None
        if _is_cloaked(handle):
            return None
        rect = win32gui.GetWindowRect(handle)
        if (
            isinstance(rect, tuple)
            and len(rect) == 4
            and (rect[2] - rect[0] < 120 or rect[3] - rect[1] < 80)
        ):
            return None
        title = win32gui.GetWindowText(handle)
        if title.strip() and title.isprintable() and not KEY_PATTERN.search(title):
            return Window(handle, title)
    except win32gui.error:
        return None
    return None


def windows():
    if sys.platform == "win32":
        from ctypes import wintypes

        api = ctypes.windll.user32
        result = []
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback
        def collect(hwnd, unused):
            handle = wintypes.HWND(hwnd)
            if api.IsWindowVisible(handle) and not _is_cloaked(hwnd):
                buffer = ctypes.create_unicode_buffer(512)
                count = api.GetWindowTextW(handle, buffer, len(buffer))
                if count < len(buffer) - 1 and buffer.value.strip():
                    result.append(Window(hwnd, buffer.value))
            return True

        api.EnumWindows(collect, 0)
        return result
    if sys.platform == "darwin":
        from AppKit import NSWorkspace

        return [
            Window(app.processIdentifier(), str(app.localizedName()))
            for app in NSWorkspace.sharedWorkspace().runningApplications()
            if app.activationPolicy() == 0
        ]
    from Xlib.display import Display

    display = Display()
    try:
        root = display.screen().root
        handles = root.get_full_property(display.intern_atom("_NET_CLIENT_LIST"), 0)
        result = []
        for handle in handles.value if handles else ():
            window = display.create_resource_object("window", int(handle))
            title = window.get_full_property(display.intern_atom("_NET_WM_NAME"), 0)
            name = title.value.decode("utf-8", "replace") if title else window.get_wm_name()
            if name:
                result.append(Window(int(handle), name))
        return result
    finally:
        display.close()


def _normalized(title):
    return " ".join(normalize("NFKC", title).casefold().split())


def find_window(name):
    query = _normalized(name)
    if not query:
        raise UserError("请指定目标窗口")
    names = [(window, _normalized(window.title)) for window in windows()]
    exact = [window for window, title in names if title == query]
    matches = exact or [window for window, title in names if query in title]
    if not matches:
        raise WindowMissing("未找到已打开的目标窗口")
    if len(matches) != 1:
        raise AppLookupError("匹配到多个窗口，请指定更完整的标题或从画面定位")
    title = matches[0].title
    if not title.isprintable() or KEY_PATTERN.search(title):
        raise UserError("无法安全预览目标窗口，请手动切换")
    return matches[0]


def _retry_foreground(user, handle, current):
    """Briefly share focus with the foreground queue on this interactive desktop.

    Never keep the queues joined across an await. A hung app, another desktop
    or a changed foreground window must leave the current user input alone.
    """
    if (
        not current
        or current == handle
        or user.IsHungAppWindow(current)
        or user.IsHungAppWindow(handle)
    ):
        return
    thread = user.GetWindowThreadProcessId(current, None)
    caller = ctypes.windll.kernel32.GetCurrentThreadId()
    if not thread or thread == caller or not user.AttachThreadInput(caller, thread, True):
        return
    try:
        if user.GetForegroundWindow() == current:
            user.SetForegroundWindow(handle)
    finally:
        user.AttachThreadInput(caller, thread, False)


def _focus_control(control, handle, owner, current, cancel):
    """Recheck identity and foreground after the potentially slow COM lookup."""
    from .applications import identity

    if (
        control
        and control.CurrentNativeWindowHandle == handle
        and control.CurrentProcessId == owner[0]
        and identity(handle) == owner
        and foreground() == current
        and not cancel.is_set()
    ):
        control.SetFocus()


def _uia_element(handle):
    from comtypes import client

    # Do not reuse a process-wide UIA client created on a different Qt pool thread.
    core = client.GetModule("UIAutomationCore.dll")
    automation = client.CreateObject(core.CUIAutomation, interface=core.IUIAutomation)
    return automation.ElementFromHandle(handle)


def _uia_worker(handle, owner, current, cancel):
    import comtypes

    comtypes.CoInitializeEx()
    try:
        for delay in (0, 0.12):
            if cancel.wait(delay) or foreground() != current:
                return
            try:
                _focus_control(_uia_element(handle), handle, owner, current, cancel)
                return
            except comtypes.COMError:
                # A just-created frame may register its provider after becoming visible.
                continue
    finally:
        comtypes.CoUninitialize()


async def _request_focus(handle, current, user):
    """Ask the Windows accessibility provider to focus one verified top-level window."""
    from .applications import identity

    if sys.platform != "win32" or not current or current == handle or user.IsHungAppWindow(handle):
        return
    owner = identity(handle)
    if not owner:
        return
    cancel = threading.Event()
    try:
        async with asyncio.timeout(1.2):
            await asyncio.to_thread(_uia_worker, handle, owner, current, cancel)
    except Exception:  # noqa: BLE001 - unavailable or disconnected UIA providers are optional
        return
    finally:
        cancel.set()


async def present_window(handle, check, user):
    """Only the observed foreground counts. A provider may acknowledge before activation."""

    async def settled():
        for delay in (0.025, 0.05, 0.1):
            if check() == handle:
                return True
            await asyncio.sleep(delay)
        return check() == handle

    if check() == handle:
        return True
    user.SetForegroundWindow(handle)
    if await settled():
        return True
    await _request_focus(handle, check(), user)
    if await settled():
        return True
    _retry_foreground(user, handle, check())
    return await settled()


async def activate(target):
    if target not in windows():
        raise UserError("目标窗口已经改变")
    if sys.platform == "win32":
        from .applications import _win_api, identity

        user, _ = _win_api()
        handle = target.handle
        owner = identity(handle)
        original = foreground()

        def check():
            if not owner or identity(handle) != owner:
                raise UserError("目标窗口已经改变")
            current = foreground()
            if current and current not in (original, handle):
                raise FocusChanged(original, current, "前台已切换，已停止切换窗口")
            return current

        check()
        if user.IsIconic(handle):
            user.ShowWindowAsync(handle, 9)  # SW_RESTORE
        if not await present_window(handle, check, user) or user.IsIconic(handle):
            raise UserError("未能将目标窗口切到前台")
        return
    elif sys.platform == "darwin":
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(target.handle)
        if app is None:
            raise UserError("目标应用已关闭")
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
    else:
        from Xlib import X, protocol
        from Xlib.display import Display

        display = Display()
        try:
            event = protocol.event.ClientMessage(
                window=target.handle,
                client_type=display.intern_atom("_NET_ACTIVE_WINDOW"),
                data=(32, [1, 0, 0, 0, 0]),
            )
            display.screen().root.send_event(
                event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask
            )
            display.flush()
        finally:
            display.close()
    await asyncio.sleep(0.35)
    if foreground() != target.handle:
        raise UserError("未能激活目标，请手动切换后继续")
