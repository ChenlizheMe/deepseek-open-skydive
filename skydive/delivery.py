"""Deliver a finished local report to WeChat's built-in File Transfer only.

The caller owns explicit user consent. No recipient, text or input gesture
can be supplied to this interface. Missing accessibility evidence is fatal.
"""

import asyncio
import sys
import threading
from pathlib import Path
from time import monotonic

from . import applications
from .agent import UserError

_TITLES = ("文件传输助手", "File Transfer", "File Transfer Assistant")
_RECIPIENT = "微信未能唯一确认文件传输助手，已保留本地报告"
_UNCONFIRMED = "微信未确认新附件，请检查文件传输助手，未自动重发"
_STOP = "微信前台或操作目标已改变，已停止操作，请核对本地报告"
_BUSY = threading.Lock()


def _file_id(path):
    if (
        not path.is_absolute()
        or path.suffix.lower() != ".html"
        or not path.name.isprintable()
        or path.is_symlink()
        or not path.is_file()
        or path.resolve() != path
    ):
        raise UserError("需要已生成的本地 HTML 报告")
    stat = path.stat()
    if not stat.st_size:
        raise UserError("报告尚未生成完毕")
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _id(node):
    return node.AutomationId.rsplit(".", 1)[-1]


def _one(items, reason=_RECIPIENT):
    matches = list(items)
    if len(matches) != 1:
        raise UserError(reason)
    return matches[0]


def _walk(root, *, limit=600):
    """Inspect controls, without descending into conversation or message contents."""
    stack = [root]
    while stack:
        node = stack.pop()
        limit -= 1
        if limit < 0:
            raise UserError("微信界面层级不受支持，已保留本地报告")
        if node.IsOffscreen:
            continue
        yield node
        if node.ControlTypeName not in ("ListControl", "ListItemControl", "EditControl"):
            stack.extend(node.GetChildren())


def _invoke(node):
    pattern = node.GetInvokePattern()
    if not node.IsEnabled or not pattern or not pattern.Invoke(waitTime=0):
        raise UserError("无法通过微信原生控件交付报告，请手动检查")


class _Transfer:
    def __init__(self, hwnd, owner, path, file_id, cancel, auto, gui):
        self.hwnd = hwnd
        self.owner = owner
        self.path = path
        self.file_id = file_id
        self.cancel = cancel
        self.auto = auto
        self.gui = gui
        self.root = auto.ControlFromHandle(hwnd)
        if (
            not self.root
            or self.root.ClassName not in ("mmui::MainWindow", "WeChatMainWndForPC")
            or self.root.ProcessId != owner[0]
        ):
            raise UserError(_RECIPIENT)

    def check(self, handle):
        if (
            self.cancel.is_set()
            or self.gui.GetForegroundWindow() != handle
            or applications.identity(self.hwnd) != self.owner
            or _file_id(self.path) != self.file_id
        ):
            raise UserError(_STOP)
        if handle != self.hwnd and (
            self.gui.GetWindow(handle, 4) != self.hwnd
            or applications.identity(handle) != self.owner
        ):
            raise UserError(_STOP)

    def recipient(self, *, select=False):
        controls = list(_walk(self.root))
        sessions = _one(c for c in controls if _id(c) == "session_list")
        # Display names can be chosen by ordinary contacts. Require the reserved
        # identifier and a distinct, localised conversation heading as well.
        item = _one(
            c
            for c in sessions.GetChildren()
            if _id(c) == "session_item_filehelper" and c.ClassName == "mmui::ChatSessionCell"
        )
        selection = item.GetSelectionItemPattern()
        if not selection or item.ProcessId != self.owner[0]:
            raise UserError(_RECIPIENT)
        if not selection.IsSelected:
            if not select:
                raise UserError(_RECIPIENT)
            self.check(self.hwnd)
            if not selection.Select(waitTime=0.15):
                raise UserError(_RECIPIENT)
            return self.recipient()
        for other in sessions.GetChildren():
            if other.ClassName != "mmui::ChatSessionCell" or _id(other) == _id(item):
                continue
            status = other.GetSelectionItemPattern()
            if not status or status.IsSelected:
                raise UserError(_RECIPIENT)
        _one(c for c in controls if c.ControlTypeName == "TextControl" and c.Name in _TITLES)
        return controls

    def _history(self, controls):
        listing = _one(c for c in controls if _id(c) in ("message_list", "msg_list"))
        return listing.GetChildren()

    def _file_picker(self):
        end = monotonic() + 4
        while monotonic() < end and not self.cancel.wait(0.1):
            dialog = self.gui.GetForegroundWindow()
            if dialog == self.hwnd:
                continue
            self.check(dialog)
            if self.gui.GetClassName(dialog) != "#32770":
                raise UserError(_STOP)
            return dialog
        raise UserError("微信未打开文件选择器，已保留本地报告")

    def _attach(self, handle):
        dialog = self.auto.ControlFromHandle(handle)
        controls = list(_walk(dialog))
        field = _one(
            c for c in controls if c.ControlTypeName == "EditControl" and _id(c) in ("1148", "1001")
        )
        button = _one(
            c
            for c in controls
            if c.ControlTypeName == "ButtonControl"
            and _id(c) == "1"
            and c.Name.replace("&", "") in ("打开(O)", "打开", "Open")
        )
        value = field.GetValuePattern()
        self.check(handle)
        if not value or not value.SetValue(str(self.path), waitTime=0.05):
            raise UserError("微信文件选择器不支持指定报告")
        # Some clients submit as soon as the native Open button is invoked.
        self.recipient()
        if value.Value != str(self.path):
            raise UserError(_STOP)
        self.check(handle)
        _invoke(button)

    def _confirm(self, dialog):
        self.check(dialog)
        root = self.auto.ControlFromHandle(dialog)
        if root.Name not in ("发送文件", "发送给", "Send File", "Send to"):
            raise UserError(_UNCONFIRMED)
        controls = list(_walk(root))
        text = [n.Name for n in controls if n.ControlTypeName == "TextControl"]
        if (
            len(text) != 2
            or sum(name in _TITLES for name in text) != 1
            or text.count(self.path.name) != 1
            or any(c.ControlTypeName == "ListControl" for c in controls)
        ):
            raise UserError(_UNCONFIRMED)
        button = _one(
            c
            for c in controls
            if c.ControlTypeName == "ButtonControl" and c.Name in ("发送", "Send")
        )
        self.recipient()
        self.check(dialog)
        _invoke(button)

    def run(self):
        self.check(self.hwnd)
        controls = self.recipient(select=True)
        draft = _one(c for c in controls if _id(c) == "chat_input_field")
        value = draft.GetValuePattern()
        if not value or value.Value or draft.GetChildren():
            raise UserError("微信输入区有草稿或无法核验，请保留本地报告")
        prior = {tuple(c.GetRuntimeId()) for c in self._history(controls)}
        upload = _one(
            c
            for c in controls
            if c.ControlTypeName == "ButtonControl" and c.Name in ("发送文件", "Send File")
        )
        self.check(self.hwnd)
        _invoke(upload)
        picker = self._file_picker()
        self._attach(picker)
        confirmed = False
        end = monotonic() + 6
        while monotonic() < end and not self.cancel.wait(0.15):
            handle = self.gui.GetForegroundWindow()
            self.check(handle)
            if handle == picker:
                continue
            if handle != self.hwnd:
                if not confirmed:
                    self._confirm(handle)
                    confirmed = True
                continue
            history = self._history(self.recipient())
            if history and tuple(history[-1].GetRuntimeId()) not in prior:
                newest = history[-1]
                lines = newest.Name.splitlines()
                if (
                    self.path.name in lines
                    and ("file" in newest.ClassName.casefold() or lines[0] in ("文件", "File"))
                    and not any(
                        status in newest.Name for status in ("失败", "发送中", "Failed", "Sending")
                    )
                ):
                    return "微信文件传输助手中已出现新附件"
        raise UserError(_UNCONFIRMED)


def _deliver(hwnd, owner, path, stamp, cancel):
    import uiautomation as auto
    import win32gui
    from comtypes import COMError

    if not _BUSY.acquire(blocking=False):
        raise UserError("已有微信交付正在进行")
    try:
        with auto.UIAutomationInitializerInThread():
            return _Transfer(hwnd, owner, path, stamp, cancel, auto, win32gui).run()
    except (COMError, LookupError, AttributeError, RuntimeError):
        raise UserError(_UNCONFIRMED) from None
    finally:
        _BUSY.release()


async def send_to_helper(path) -> str:
    """Send once, only to the verified helper and only via a native attachment."""
    if sys.platform != "win32":
        raise UserError("微信文件交付目前仅支持 Windows，报告已保留")
    cancel = threading.Event()
    try:
        path = Path(path)
        stamp = _file_id(path)
        exe = await asyncio.to_thread(applications.resolve, "微信")
        window = await applications.open_app("微信")
        owner = applications.identity(window.handle)
        if not owner or owner[1] != exe or exe.stem.lower() not in ("weixin", "wechat"):
            raise UserError(_RECIPIENT)
        async with asyncio.timeout(20):
            return await asyncio.to_thread(_deliver, window.handle, owner, path, stamp, cancel)
    except (TimeoutError, OSError, ImportError, ValueError):
        raise UserError(_UNCONFIRMED) from None
    finally:
        cancel.set()
