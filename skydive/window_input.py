"""Bound Win32 input. No system cursor motion, global keystrokes or foreground changes.

Standard controls expose useful operations without requiring keyboard focus.
Generic events are queued on a specific HWND. A successful enqueue is not proof
that a custom toolkit handled the event. The planner must observe the result.
"""

import contextlib
import ctypes
import queue
import sys
import threading
from ctypes import wintypes as win
from dataclasses import dataclass

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication, QScreen

from . import applications, viewport
from .agent import UserError
from .preferences import KEY_PATTERN
from .scripts import ALPHANUMERIC_KEYS

# Each button supplies its held-state flag, down, up, and double-click messages.
BUTTONS = {
    "left": (0x0001, 0x0201, 0x0202, 0x0203),
    "right": (0x0002, 0x0204, 0x0205, 0x0206),
    "middle": (0x0010, 0x0207, 0x0208, 0x0209),
}
KEYS = {
    "tab": 0x09,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    # The VK_A…VK_Z and VK_0…VK_9 codes use uppercase ASCII values.
    **{key: ord(key.upper()) for key in ALPHANUMERIC_KEYS},
}

WM_COMMAND = 0x0111
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x0200, 0x020A, 0x020E
BM_GETCHECK, BM_SETCHECK = 0x00F0, 0x00F1
EM_CHARFROMPOS, EM_SETSEL = 0x00D7, 0x00B1
LB_ITEMFROMPOINT, LB_SETCURSEL, LB_GETCURSEL = 0x01A9, 0x0186, 0x0188
INVALID = "已绑定窗口不可用或已更换，操作停止"
UNSUPPORTED = "此控件不支持该后台操作，未使用系统鼠标或键盘"


class _ThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", win.DWORD),
        ("flags", win.DWORD),
        ("active", win.HWND),
        ("focus", win.HWND),
        ("capture", win.HWND),
        ("menu", win.HWND),
        ("move", win.HWND),
        ("caret", win.HWND),
        ("rect", win.RECT),
    ]


def foreground_control(window):
    """Return a local comparison token, never the text of the focused control."""
    if sys.platform != "win32" or not window:
        return None
    info = _ThreadInfo()
    info.size = ctypes.sizeof(info)
    if ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info)) and info.active == window:
        return info.focus
    return None


@dataclass(frozen=True)
class FocusSnapshot:
    app: str = ""
    shell: bool = False
    focus_box: tuple[int, int, int, int] | None = None
    input_focused: bool | None = None
    edit_box: tuple[int, int, int, int] | None = None
    control_hwnd: int = 0
    control_class: str = ""


_SHELL_WINDOW_CLASSES = frozenset(
    {
        "progman",
        "workerw",
        "shell_traywnd",
        "shell_secondarytraywnd",
        "dv2controlhost",
    }
)
_EDITABLE_WIN32_CLASSES = frozenset(
    {
        "edit",
        "scintilla",
        " richEdit".strip().casefold(),
        "richedit20a",
        "richedit20w",
        "richedit50w",
        "richeditd2dpt",
    }
)
_NON_EDITABLE_WIN32_CLASSES = frozenset(
    {
        "button",
        "listbox",
        "syslistview32",
        "systreeview32",
        "scrollbar",
        "static",
        "msctls_trackbar32",
        "msctls_updown32",
        "systabcontrol32",
        "toolbarwindow32",
        "rebarwindow32",
        "mstasklistwclass",
        "mstaskswclass",
        "shelldll_defview",
        "traynotifywnd",
    }
)
_STEM_NAMES = {
    "explorer": "资源管理器",
    "code": "VS Code",
    "feishu": "飞书",
    "lark": "飞书",
    "dingtalk": "钉钉",
    "qq": "QQ",
    "weixin": "微信",
    "wechat": "微信",
    "cloudmusic": "网易云音乐",
    "qqmusic": "QQ音乐",
    "msedge": "Edge",
    "chrome": "Chrome",
    "firefox": "Firefox",
    "notepad": "记事本",
    "bilibili": "哔哩哔哩",
    "wps": "WPS",
    "winword": "Word",
    "excel": "Excel",
    "powerpnt": "PowerPoint",
}


def normalize_screen_rect(screen, native_rect) -> tuple[int, int, int, int] | None:
    """Map a physical Win32/UIA pixel rectangle (left, top, right, bottom) into 0..1000."""
    if screen is None or not isinstance(native_rect, tuple) or len(native_rect) != 4:
        return None
    left, top, right, bottom = native_rect
    if right - left < 4 or bottom - top < 4:
        return None
    geom = screen.geometry()
    scale = screen.devicePixelRatio() or 1.0
    if not isinstance(scale, (int, float)) or scale <= 0:
        return None
    if isinstance(geom, QRect):
        screens = QGuiApplication.screens() if isinstance(screen, QScreen) else ()
        layout = tuple((s.geometry(), s.devicePixelRatio()) for s in screens) if screens else ()
        phys = viewport.physical_bounds(geom, scale, layout)
        if not phys.isValid() or phys.width() < 8 or phys.height() < 8:
            return None
        il = max(phys.left(), round(left))
        it = max(phys.top(), round(top))
        ir = min(phys.left() + phys.width(), round(right))
        ib = min(phys.top() + phys.height(), round(bottom))
        if ir - il < 4 or ib - it < 4:
            return None
        return viewport.normalize_native_rect((il, it, ir, ib), screen, screens)
    native_w = round(geom.width() * scale)
    native_h = round(geom.height() * scale)
    if native_w < 8 or native_h < 8:
        return None
    cl = max(0, min(native_w, round(left - geom.x())))
    ct = max(0, min(native_h, round(top - geom.y())))
    cr = max(0, min(native_w, round(right - geom.x())))
    cb = max(0, min(native_h, round(bottom - geom.y())))
    if cr - cl < 4 or cb - ct < 4:
        return None
    x1 = max(0, min(1000, round(cl * 1000 / max(1, native_w - 1))))
    y1 = max(0, min(1000, round(ct * 1000 / max(1, native_h - 1))))
    x2 = max(0, min(1000, round(cr * 1000 / max(1, native_w - 1))))
    y2 = max(0, min(1000, round(cb * 1000 / max(1, native_h - 1))))
    return (x1, y1, x2, y2) if x1 < x2 and y1 < y2 else None


def gui_focus_token(hwnd: int):
    """Return a fast Win32 focus/caret snapshot tuple for post-click focus settlement."""
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return None
    user = ctypes.windll.user32
    handle = win.HWND(hwnd)
    if not user.IsWindow(handle):
        return None
    fg = user.GetForegroundWindow()
    pid = win.DWORD()
    thread = user.GetWindowThreadProcessId(win.HWND(fg or hwnd), ctypes.byref(pid))
    info = _ThreadInfo()
    info.size = ctypes.sizeof(info)
    if thread and user.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return (int(fg or 0), int(info.focus or 0), int(info.caret or 0), bool(info.flags & 1))
    return (int(fg or 0), 0, 0, False)


class _UIAFocusProbe:
    """Single warm STA background worker for hang-proof (<35ms) UIA focus queries."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue(maxsize=1)
        self._thread: threading.Thread | None = None
        self._warmed = False
        self._busy = False

    def _ensure_started(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop, name="skydive-uia-focus", daemon=True
                )
                self._thread.start()

    def _loop(self):
        import comtypes
        from comtypes import client

        comtypes.CoInitializeEx()
        automation = None
        cache_req = None
        try:
            core = client.GetModule("UIAutomationCore.dll")
            automation = client.CreateObject(core.CUIAutomation, interface=core.IUIAutomation)
            cache_req = automation.CreateCacheRequest()
            # BoundingRectangle, ProcessId, ControlType, IsKeyboardFocusable, IsEnabled,
            # IsValuePatternAvailable, ValueIsReadOnly
            for prop_id in (30001, 30002, 30003, 30009, 30010, 30043, 30046):
                cache_req.AddProperty(prop_id)
            self._warmed = True
            while True:
                target_pid, holder, done = self._jobs.get()
                try:
                    if not done.is_set():
                        with contextlib.suppress(Exception):
                            elem = automation.GetFocusedElementBuildCache(cache_req)
                            if elem:
                                epid = elem.CachedProcessId
                                if not target_pid or epid == target_pid:
                                    ctype = elem.CachedControlType
                                    enabled = bool(elem.GetCachedPropertyValue(30010))
                                    has_val = bool(elem.GetCachedPropertyValue(30043))
                                    readonly = bool(elem.GetCachedPropertyValue(30046))
                                    rect_val = elem.GetCachedPropertyValue(30001)
                                    editable = False
                                    if enabled:
                                        if ctype == 50004:  # UIA_EditControlTypeId
                                            editable = not readonly
                                        elif ctype in (50003, 50030):  # ComboBox / Document
                                            editable = has_val and not readonly
                                    rect = None
                                    if (
                                        isinstance(rect_val, (tuple, list))
                                        and len(rect_val) == 4
                                        and all(isinstance(v, (int, float)) for v in rect_val)
                                        and rect_val[2] >= 4
                                        and rect_val[3] >= 4
                                    ):
                                        l, t, w, h = rect_val
                                        rect = (round(l), round(t), round(l + w), round(t + h))
                                    holder.append((editable, rect, int(ctype or 0)))
                finally:
                    with self._lock:
                        self._busy = False
                    done.set()
        except Exception:  # noqa: BLE001
            return
        finally:
            with self._lock:
                self._busy = False
            comtypes.CoUninitialize()

    def query(self, target_pid: int) -> tuple[bool, tuple[int, int, int, int] | None, int] | None:
        self._ensure_started()
        with self._lock:
            if self._busy:
                return None
            self._busy = True
        holder = []
        done = threading.Event()
        timeout = 0.035 if self._warmed else 0.085
        try:
            self._jobs.put_nowait((target_pid, holder, done))
        except queue.Full:
            with self._lock:
                self._busy = False
            return None
        if done.wait(timeout) and holder:
            return holder[0]
        done.set()
        return None


_UIA_PROBE = _UIAFocusProbe()


def _window_frame_rect(user, hwnd: int) -> tuple[int, int, int, int] | None:
    rect = win.RECT()
    with contextlib.suppress(Exception):
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            win.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if res == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return (rect.left, rect.top, rect.right, rect.bottom)
    if user.GetWindowRect(win.HWND(hwnd), ctypes.byref(rect)) and rect.right > rect.left:
        return (rect.left, rect.top, rect.right, rect.bottom)
    return None


def inspect_focus(screen, focus_hwnd: int, *, allow_uia: bool = True) -> FocusSnapshot:
    """Inspect OS foreground window bounds and editable input/caret focus in <5ms."""
    if sys.platform != "win32" or not isinstance(focus_hwnd, int) or focus_hwnd <= 0:
        return FocusSnapshot()
    user = ctypes.windll.user32
    handle = win.HWND(focus_hwnd)
    if not user.IsWindow(handle):
        return FocusSnapshot()

    buf = ctypes.create_unicode_buffer(128)
    user.GetClassNameW(handle, buf, len(buf))
    top_class = buf.value.strip().casefold()
    is_shell = top_class in _SHELL_WINDOW_CLASSES

    app = applications.foreground_name(focus_hwnd)
    pid_dword = win.DWORD()
    thread_id = user.GetWindowThreadProcessId(handle, ctypes.byref(pid_dword))
    target_pid = int(pid_dword.value or 0)
    if not app:
        if is_shell:
            app = "系统任务栏" if "tray" in top_class else "桌面"
        else:
            owner = applications.identity(focus_hwnd)
            if owner and owner[1]:
                stem = owner[1].stem
                app = _STEM_NAMES.get(stem.casefold(), "")
                if not app and stem.isprintable() and not KEY_PATTERN.search(stem):
                    app = stem[:32]

    win_rect = None if is_shell else _window_frame_rect(user, focus_hwnd)
    focus_box = normalize_screen_rect(screen, win_rect) if win_rect else None

    info = _ThreadInfo()
    info.size = ctypes.sizeof(info)
    ctrl_hwnd = focus_hwnd
    ctrl_class = top_class
    input_focused: bool | None = False if is_shell else None
    edit_box = None

    if thread_id and user.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
        if info.focus:
            ctrl_hwnd = int(info.focus)
            cbuf = ctypes.create_unicode_buffer(128)
            if user.GetClassNameW(win.HWND(ctrl_hwnd), cbuf, len(cbuf)):
                ctrl_class = cbuf.value.strip().casefold()

        # 1. Native Win32 Edit / RichEdit / Scintilla control
        if ctrl_class in _EDITABLE_WIN32_CLASSES or ctrl_class.startswith("richedit"):
            style = user.GetWindowLongW(win.HWND(ctrl_hwnd), -16)
            input_focused = not bool(style & 0x0800)  # ES_READONLY
            if input_focused:
                crect = win.RECT()
                if user.GetWindowRect(win.HWND(ctrl_hwnd), ctypes.byref(crect)):
                    edit_box = normalize_screen_rect(
                        screen, (crect.left, crect.top, crect.right, crect.bottom)
                    )
        # 2. Active Win32 caret (GUI_CARETBLINKING or hwndCaret with non-empty rect)
        elif info.caret or (info.flags & 1):
            caret_host = win.HWND(info.caret or ctrl_hwnd)
            tl = win.POINT(info.rect.left, info.rect.top)
            br = win.POINT(max(info.rect.left + 4, info.rect.right), max(info.rect.top + 12, info.rect.bottom))
            if user.ClientToScreen(caret_host, ctypes.byref(tl)) and user.ClientToScreen(
                caret_host, ctypes.byref(br)
            ):
                input_focused = True
                edit_box = normalize_screen_rect(
                    screen, (tl.x - 16, tl.y - 8, br.x + 48, br.y + 8)
                )
        # 3. Definitively non-editable standard Win32 controls & shell views
        elif is_shell or ctrl_class in _NON_EDITABLE_WIN32_CLASSES:
            input_focused = False

    is_hung = bool(getattr(user, "IsHungAppWindow", lambda _: False)(handle))

    # 4. Bounded off-thread UIA query for Chromium / Electron / Qt / WinUI / WPF controls
    if allow_uia and input_focused is None and not is_hung:
        uia = _UIA_PROBE.query(target_pid)
        if uia is not None:
            editable, uia_rect, _ = uia
            input_focused = editable
            if editable and uia_rect:
                edit_box = normalize_screen_rect(screen, uia_rect)

    return FocusSnapshot(
        app=app,
        shell=is_shell and not bool(input_focused),
        focus_box=focus_box,
        input_focused=input_focused,
        edit_box=edit_box,
        control_hwnd=ctrl_hwnd,
        control_class=ctrl_class,
    )


def _user32():
    if sys.platform != "win32":
        raise UserError("此模式仅支持 Windows")
    api = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = win.HWND
    message = (hwnd, win.UINT, win.WPARAM, win.LPARAM)
    api.GetWindowThreadProcessId.argtypes = (hwnd, ctypes.POINTER(win.DWORD))
    api.GetWindowThreadProcessId.restype = win.DWORD
    api.GetClientRect.argtypes = (hwnd, ctypes.POINTER(win.RECT))
    api.GetGUIThreadInfo.argtypes = (win.DWORD, ctypes.POINTER(_ThreadInfo))
    api.GetClassNameW.argtypes = (hwnd, win.LPWSTR, ctypes.c_int)
    api.GetWindowLongW.argtypes = (hwnd, ctypes.c_int)
    api.GetDlgCtrlID.argtypes = (hwnd,)
    api.GetParent.argtypes = (hwnd,)
    api.GetParent.restype = hwnd
    api.IsChild.argtypes = (hwnd, hwnd)
    for method in (api.IsWindowVisible, api.IsWindowEnabled, api.IsIconic):
        method.argtypes = (hwnd,)
    for method in (api.ScreenToClient, api.ClientToScreen):
        method.argtypes = (hwnd, ctypes.POINTER(win.POINT))
    api.ChildWindowFromPointEx.argtypes = (hwnd, win.POINT, win.UINT)
    api.ChildWindowFromPointEx.restype = hwnd
    api.PostMessageW.argtypes = message
    api.SendMessageTimeoutW.argtypes = (
        *message,
        win.UINT,
        win.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    )
    api.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    return api


def _pack(point):
    x, y = point
    if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
        raise UserError("坐标超出 Windows 消息范围")
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


class WindowInput:
    def __init__(self, hwnd: int):
        if type(hwnd) is not int or hwnd <= 0 or hwnd >= 1 << (8 * ctypes.sizeof(win.HWND)):
            raise UserError(INVALID)
        self.api = _user32()
        self.hwnd = hwnd
        self.pid, self.thread = self._owner(hwnd)
        self.held = set()
        self._capture = None
        self._last_local = 0
        self._keyboard = None
        self.check()

    def _owner(self, hwnd):
        pid = win.DWORD()
        thread = self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not thread or not pid.value:
            raise UserError(INVALID)
        return pid.value, thread

    def check(self):
        if self._owner(self.hwnd) != (self.pid, self.thread):
            raise UserError(INVALID)
        if not self.api.IsWindowVisible(self.hwnd) or not self.api.IsWindowEnabled(self.hwnd):
            raise UserError(INVALID)
        if self.api.IsIconic(self.hwnd):
            raise UserError("绑定窗口已最小化，请先恢复窗口")

    def _validate(self, target):
        self.check()
        if target == self.hwnd:
            return
        if not self.api.IsChild(self.hwnd, target) or self._owner(target)[0] != self.pid:
            raise UserError(INVALID)
        if not self.api.IsWindowVisible(target) or not self.api.IsWindowEnabled(target):
            raise UserError(INVALID)

    def _screen_point(self, point):
        if (
            not isinstance(point, tuple)
            or len(point) != 2
            or any(type(n) is not int for n in point)
        ):
            raise UserError("需要窗口客户区像素坐标")
        rect = win.RECT()
        if not self.api.GetClientRect(self.hwnd, ctypes.byref(rect)):
            raise UserError(INVALID)
        x, y = point
        if not (0 <= x < rect.right and 0 <= y < rect.bottom):
            raise UserError("鼠标位置超出绑定窗口客户区")
        pt = win.POINT(x, y)
        if not self.api.ClientToScreen(self.hwnd, ctypes.byref(pt)):
            raise UserError(INVALID)
        return pt.x, pt.y

    def _hit(self, screen, hover=False):
        """Stay in the bound window's subtree even if another app covers it."""
        target = self._capture or self.hwnd
        for _ in range(24):
            self._validate(target)
            local = win.POINT(*screen)
            if not self.api.ScreenToClient(target, ctypes.byref(local)):
                raise UserError(INVALID)
            if self._capture:
                return target, _pack((local.x, local.y))
            # Skip hidden and transparent children. Disabled controls must reject
            # the action rather than accidentally sending it to their parent.
            child = self.api.ChildWindowFromPointEx(target, local, 0x0001 | 0x0004)
            if child == target:
                return target, _pack((local.x, local.y))
            if hover and (not child or not self.api.IsWindowEnabled(child)):
                # Movement may cross child borders and disabled labels. Do not
                # retarget a click or start input in those areas.
                return None, 0
            if not child:
                raise UserError("目标位置不在可用控件客户区")
            target = child
        raise UserError(INVALID)

    def _kind(self, target):
        name = ctypes.create_unicode_buffer(256)
        if not self.api.GetClassNameW(target, name, len(name)):
            raise UserError(INVALID)
        return name.value.casefold()

    def _post(self, target, message, wparam, lparam):
        self._validate(target)
        if not self.api.PostMessageW(target, message, wparam, lparam):
            raise UserError("绑定窗口拒绝接收输入，操作停止")

    def _send(self, target, message, wparam=0, lparam=0):
        self._validate(target)
        result = ctypes.c_size_t()
        # SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT. Never retry a timed-out event.
        ok = self.api.SendMessageTimeoutW(
            target, message, wparam, lparam, 0x0022, 80, ctypes.byref(result)
        )
        if not ok:
            raise UserError("目标控件未响应，已停止且未重放操作")
        return ctypes.c_ssize_t(result.value).value

    def _keys_target(self, hit, typing=False):
        if self._keyboard:
            self._validate(self._keyboard)
            return self._keyboard
        info = _ThreadInfo()
        info.size = ctypes.sizeof(info)
        if (
            self.api.GetGUIThreadInfo(self.thread, ctypes.byref(info))
            and info.focus
            and (info.focus == self.hwnd or self.api.IsChild(self.hwnd, info.focus))
        ):
            self._validate(info.focus)
            return info.focus
        return hit if typing else self.hwnd

    def _check_text_target(self, target):
        kind = self._kind(target)
        if kind == "edit" or kind.startswith("richedit"):
            style = self.api.GetWindowLongW(target, -16)
            if style & (0x0020 | 0x0800):  # ES_PASSWORD | ES_READONLY
                raise UserError("不可向密码框或只读控件输入文字")
        elif kind in {"static", "listbox", "button", "scrollbar", "#32770"}:
            raise UserError(UNSUPPORTED)

    def _type(self, target, text):
        if (
            not isinstance(text, str)
            or not 1 <= len(text) <= 64
            or not text.isprintable()
            or KEY_PATTERN.search(text)
        ):
            raise UserError("输入内容超出支持范围")
        self._check_text_target(target)
        # WM_CHAR accepts UTF-16 code units, including surrogate pairs.
        encoded = text.encode("utf-16-le")
        for offset in range(0, len(encoded), 2):
            unit = int.from_bytes(encoded[offset : offset + 2], "little")
            self._post(target, WM_CHAR, unit, 1)

    def _press(self, target, key):
        if not isinstance(key, str) or key not in KEYS:
            raise UserError("不支持的按键")
        if key in ALPHANUMERIC_KEYS:
            # A target can translate WM_KEYDOWN into WM_CHAR in its message loop.
            self._check_text_target(target)
        vk = KEYS[key]
        scan = self.api.MapVirtualKeyW(vk, 0)
        flags = 1 | ((scan & 0xFF) << 16)
        if 0x21 <= vk <= 0x28:
            flags |= 1 << 24
        self._post(target, WM_KEYDOWN, vk, flags)
        self._post(target, WM_KEYUP, vk, flags | (3 << 30))

    def _select_row(self, target, local, style, double):
        if style & (0x0008 | 0x0800 | 0x4000):
            raise UserError(UNSUPPORTED)
        hit = self._send(target, LB_ITEMFROMPOINT, 0, local)
        if hit < 0 or hit >> 16:
            raise UserError("这里没有可选列表项")
        if self._send(target, LB_SETCURSEL, hit) != hit or self._send(target, LB_GETCURSEL) != hit:
            raise UserError("列表选择未生效")
        if style & 1:  # LBS_NOTIFY
            parent = self.api.GetParent(target)
            if not parent:
                raise UserError(INVALID)
            control_id = self.api.GetDlgCtrlID(target) & 0xFFFF
            self._post(parent, WM_COMMAND, (1 << 16) | control_id, target)
            if double:
                self._post(parent, WM_COMMAND, (2 << 16) | control_id, target)

    def _button(self, target, kind, double):
        # BM_CLICK may activate or raise a covered window. Preserve its z-order
        # by updating auto-check state and posting the parent notification.
        if kind not in {0, 1, 2, 3, 4, 5, 6}:
            raise UserError(UNSUPPORTED)
        parent = self.api.GetParent(target)
        if not parent:
            raise UserError(INVALID)
        self._validate(parent)
        control_id = self.api.GetDlgCtrlID(target) & 0xFFFF
        for _ in range(2 if double else 1):
            if kind in (3, 6):
                state = self._send(target, BM_GETCHECK)
                next_state = (state + 1) % (3 if kind == 6 else 2)
                self._send(target, BM_SETCHECK, next_state)
            self._post(parent, WM_COMMAND, control_id, target)

    def _native_click(self, target, local, double):
        kind = self._kind(target)
        style = self.api.GetWindowLongW(target, -16)
        if kind == "button":
            self._button(target, style & 15, double)
        elif kind == "listbox":
            self._select_row(target, local, style, double)
        elif kind == "edit" and not double:
            index = self._send(target, EM_CHARFROMPOS, 0, local) & 0xFFFF
            if index == 0xFFFF:
                raise UserError(UNSUPPORTED)
            self._send(target, EM_SETSEL, index, index)
        elif kind in {"static", "#32770"}:
            raise UserError(UNSUPPORTED)
        else:
            return False
        return True

    def _mask(self):
        return sum(BUTTONS[button][0] for button in self.held)

    def _down(self, target, local, button, double=False):
        flag, down, _, twice = BUTTONS[button]
        self._post(target, twice if double else down, self._mask() | flag, local)
        self.held.add(button)
        self._capture = target
        self._last_local = local

    def _up(self, button, local):
        flag, _, up, _ = BUTTONS[button]
        self._post(self._capture, up, self._mask() & ~flag, local)
        self.held.remove(button)
        if not self.held:
            self._capture = None

    def release_all(self):
        """Never redirect a release to a replacement window after a close."""
        for button in list(self.held):
            try:
                self._up(button, self._last_local)
            except UserError:
                self.held.discard(button)
        self._capture = None

    def dispatch(self, name, *args, point: tuple[int, int]):
        self.check()
        screen = self._screen_point(point)
        target, local = self._hit(screen, hover=name == "move")
        if name == "move" and not args:
            if target is None:
                return
            self._post(target, WM_MOUSEMOVE, self._mask(), local)
            self._last_local = local
            return
        if name == "scroll" and len(args) == 2:
            if any(type(value) is not int or abs(value) > 10 for value in args):
                raise UserError("滚动幅度超出支持范围")
            for message, amount in zip((WM_MOUSEHWHEEL, WM_MOUSEWHEEL), args):
                if amount:
                    delta = (120 * amount & 0xFFFF) << 16
                    self._post(target, message, delta | self._mask(), _pack(screen))
            return
        if name == "press" and len(args) == 1:
            self._press(self._keys_target(target), args[0])
            return
        if name == "type" and len(args) == 1:
            self._type(self._keys_target(target, typing=True), args[0])
            return
        if name not in ("click", "double_click", "mouse_down", "mouse_up"):
            raise UserError(UNSUPPORTED)
        button = args[0] if args else "left"
        if len(args) > 1 or not isinstance(button, str) or button not in BUTTONS:
            raise UserError("不支持的鼠标按键")
        if name == "mouse_up":
            if button not in self.held:
                raise UserError("未按下该鼠标按键")
            self._up(button, local)
            return
        if button in self.held:
            raise UserError("鼠标按键已按下")
        if name == "mouse_down":
            self._down(target, local, button)
        else:
            double = name == "double_click"
            handled = (
                button == "left" and not self.held and self._native_click(target, local, double)
            )
            if not handled:
                self._down(target, local, button)
                self._up(button, local)
                if double:
                    self._down(target, local, button, double=True)
                    self._up(button, local)
        self._keyboard = target
