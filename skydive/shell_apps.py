"""Reveal a named application using Explorer's accessibility tree, never screen coordinates."""

import asyncio
import os
import re
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import PureWindowsPath
from time import monotonic
from unicodedata import normalize

from . import applications

_BARS = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
_POPUPS = ("NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland")
_TASK_BUTTONS = {"Taskbar.TaskListButtonAutomationPeer", "Taskbar.TaskListButton"}

_EXPAND = {"显示隐藏的图标", "显示隐藏图标", "show hidden icons"}
_WINDOW_SUFFIX = re.compile(
    r"(?:,| -) *(?:1 *(?:个)?(?:正在运行的|运行中的|运行|打开的)?窗口|1 (?:running |open )?window)$"
)
_BUSY = threading.Lock()
_INDICATOR = ContextVar("shell_indicator", default=None)


@contextmanager
def indicating(callback, activated=None):
    """Pass native button centers back to the caller's GUI loop for this launch only."""
    token = _INDICATOR.set((asyncio.get_running_loop(), callback, activated))
    try:
        yield
    finally:
        _INDICATOR.reset(token)


def _indicate(node, cancel):
    # asyncio.to_thread propagates context. UIA objects stay on the COM worker.
    indicator = _INDICATOR.get()
    if indicator is None:
        return True
    loop, callback, _ = indicator
    box = node.BoundingRectangle
    if box.left >= box.right or box.top >= box.bottom or cancel.is_set():
        return False
    x, y = (box.left + box.right) // 2, (box.top + box.bottom) // 2
    future = asyncio.run_coroutine_threadsafe(callback(x, y), loop)
    try:
        return future.result(timeout=2.5)
    except TimeoutError:
        # The arrow is cosmetic. A paused or slow GUI loop must not veto the click.
        return not cancel.is_set()
    finally:
        future.cancel()


def _label(value):
    return " ".join(normalize("NFKC", value).casefold().split())


# Explorer builds implicit taskbar AppIDs for unpackaged executables from a
# known-folder GUID, e.g. "{6D809377-...}\Tencent\Weixin\Weixin.exe". Expand
# only the Program Files roots so the exact-executable check still applies.
_KNOWN_FOLDERS = {
    "{6d809377-6af0-444b-8957-a3773f02200e}": ("ProgramW6432", "ProgramFiles"),
    "{7c5a40ef-a0fb-4bfc-874a-c0f2e0b9fa8e}": ("ProgramFiles(x86)",),
    "{905e63b6-c1bf-494e-b29c-65b732d3d21a}": ("ProgramFiles",),
}


def _known_folder_path(appid):
    head, sep, rest = appid.partition("\\")
    if sep and head in _KNOWN_FOLDERS:
        for variable in _KNOWN_FOLDERS[head]:
            if base := os.environ.get(variable):
                return PureWindowsPath(base, rest)
    return PureWindowsPath(appid)


def _aliases(name, exe):
    names = {name, *applications._NAMES.get(name, ()), *applications._STEMS.get(name, ())}
    if exe:
        names.add(exe.stem)
    return {_label(alias) for alias in names}


def _app_id(identifier, task, exe):
    """Return a taskbar AppUserModelID's application component, never a partial title."""
    identifier = _label(identifier)
    if not identifier or identifier in {"tasklistbutton", "taskbar.tasklistbutton"}:
        return None
    if not task and not identifier.startswith("appid:"):
        return None  # Notification icons have unrelated numeric or layout IDs.
    appid = identifier.removeprefix("appid:").strip()
    if "/" in appid or "\\" in appid:
        path = _known_folder_path(appid)
        if path.suffix != ".exe" or (exe and path != exe):
            return ""
        return path.stem
    # Packaged apps have publisher.product_<publisher id>!entrypoint identifiers.
    appid = re.sub(r"_[a-z0-9]{13}![\w.-]+$", "", appid)
    return appid.removesuffix(".exe").rsplit(".", 1)[-1]


def _application(node, task, name, exe):
    text = normalize("NFKC", node.Name).strip()
    if task:
        text = _WINDOW_SUFFIX.sub("", text)
    try:
        display = applications._name(text)
    except (TypeError, ValueError):
        return None
    appid = _app_id(node.AutomationId, task, exe)
    if not name:
        # Expose known aliases, or an exact application name corroborated by
        # a shell identifier. A window caption alone is not safe to publish.
        name = applications.known_name(text)
        if not name and appid != _label(text):
            return None
        name = name or display
    aliases = _aliases(name, exe)
    if _label(text) not in aliases or (appid is not None and appid not in aliases):
        return None
    return name


@dataclass(frozen=True)
class Item:
    name: str
    rect: tuple[int, int, int, int]
    kind: str


@dataclass(frozen=True)
class _Candidate:
    handle: int
    root_class: str
    node: object
    region: str
    role: str
    name: str
    runtime_id: tuple


class _Shell:
    def __init__(self, name, exe, cancel, owner, gui, auto):
        self.name = name
        self.exe = exe
        self.cancel = cancel
        self.owner = owner
        self.gui = gui
        self.auto = auto

    def _trusted(self, handle, kind):
        return (
            self.gui.IsWindowVisible(handle)
            and self.gui.GetClassName(handle) == kind
            and applications.identity(handle) == self.owner
        )

    def _roots(self, classes):
        for kind in classes:
            handle = 0
            for _ in range(16):
                handle = self.gui.FindWindowEx(0, handle, kind, None)
                if not handle:
                    break
                if not self._trusted(handle, kind):
                    continue
                root = self.auto.ControlFromHandle(handle)
                if root and root.NativeWindowHandle == handle and root.ProcessId == self.owner[0]:
                    yield handle, kind, root
            else:
                raise ValueError("Unexpected shell window count")

    def _role(self, node, region):
        kind = node.ControlTypeName
        if kind not in ("ButtonControl", "ListItemControl"):
            return None
        cls = node.ClassName
        legacy = cls in ("", "Button", "ToolbarWindow32")
        # The WinUI notification area uses several class names across Windows builds.
        # Require both its component namespace and an actionable UIA control type.
        modern_tray = cls.startswith("SystemTray.")
        if (
            kind == "ButtonControl"
            and (modern_tray or (legacy and region == "tray"))
            and _label(node.Name) in _EXPAND
        ):
            return "expand"
        task = cls in _TASK_BUTTONS or (legacy and region == "task")
        tray = modern_tray or (legacy and region in ("tray", "overflow"))
        if task or tray:
            return "taskbar" if task else "tray"
        return None

    def _candidates(self, root):
        hwnd, kind, node = root
        stack = [(node, "overflow" if kind in _POPUPS else "")]
        limit = 512
        while stack:
            current, region = stack.pop()
            limit -= 1
            if self.cancel.is_set() or limit < 0:
                raise ValueError("Incomplete shell scan")
            if current.ProcessId != self.owner[0] or current.IsOffscreen:
                continue
            if current.ClassName in ("MSTaskListWClass", "MSTaskSwWClass"):
                region = "task"
            elif current.ClassName == "TrayNotifyWnd":
                region = "tray"
            role = self._role(current, region)
            if role:
                name = (
                    ""
                    if role == "expand"
                    else _application(current, role == "taskbar", self.name, self.exe)
                )
                if name is not None:
                    yield _Candidate(
                        hwnd, kind, current, region, role, name, tuple(current.GetRuntimeId())
                    )
            if current.ControlTypeName not in (
                "ButtonControl",
                "ListItemControl",
                "EditControl",
                "DocumentControl",
            ):
                stack.extend((child, region) for child in current.GetChildren())

    @staticmethod
    def _action(node):
        pattern = node.GetInvokePattern()
        if pattern:
            return pattern.Invoke
        legacy = node.GetLegacyIAccessiblePattern()
        return legacy.DoDefaultAction if legacy else None

    @staticmethod
    def _running(node):
        caption = normalize("NFKC", node.Name).strip()
        return _WINDOW_SUFFIX.search(caption) is not None

    def _invoke(self, candidate, *, running_only=False):
        node = candidate.node
        action = self._action(node)
        # Explorer may recycle a button while we enumerate another monitor.
        if (
            not action
            or not candidate.runtime_id
            or not _indicate(node, self.cancel)
            or not self._trusted(candidate.handle, candidate.root_class)
            or node.ProcessId != self.owner[0]
            or not node.IsEnabled
            or node.IsOffscreen
            or tuple(node.GetRuntimeId()) != candidate.runtime_id
            or self._role(node, candidate.region) != candidate.role
            or (running_only and candidate.role == "taskbar" and not self._running(node))
            or (
                candidate.name
                and _application(node, candidate.role == "taskbar", self.name, self.exe)
                != candidate.name
            )
            or self.cancel.is_set()
        ):
            return False
        success = bool(action(waitTime=0))
        indicator = _INDICATOR.get()
        if success and indicator and not self.cancel.is_set():
            loop, _, activated = indicator
            if activated:
                loop.call_soon_threadsafe(activated)
        return success

    def items(self):
        result = []
        for root in self._roots(_BARS + _POPUPS):
            for entry in self._candidates(root):
                if not entry.name or not entry.node.IsEnabled or not self._action(entry.node):
                    continue
                box = entry.node.BoundingRectangle
                if box.left < box.right and box.top < box.bottom:
                    rect = (box.left, box.top, box.right, box.bottom)
                    result.append(Item(entry.name, rect, entry.role))
        return result

    def reveal(self, *, running_only=False):
        if self.cancel.is_set():
            return False
        bars = list(self._roots(_BARS))
        popups = list(self._roots(_POPUPS))
        visible = [item for root in bars + popups for item in self._candidates(root)]
        targets = [item for item in visible if item.name]
        if running_only:
            # A pinned button can start a new process. A tray icon belongs to
            # the running instance even if a second instance has a login dialog.
            tray = [item for item in targets if item.role == "tray"]
            if tray:
                return len(tray) == 1 and self._invoke(tray[0])
            buttons = [item for item in targets if self._running(item.node)]
            if len(buttons) == 1:
                return self._invoke(buttons[0], running_only=True)
        elif targets:
            # A running app usually has a taskbar button and a tray icon.
            # Prefer exactly one taskbar button; duplicates stay ambiguous.
            chosen = [item for item in targets if item.role == "taskbar"] or targets
            return len(chosen) == 1 and self._invoke(chosen[0])
        expanders = [item for item in visible if item.role == "expand"]
        if popups or len(expanders) != 1 or not self._invoke(expanders[0]):
            return False
        # Inspect only the newly visible Explorer overflow, never the active window.
        deadline = monotonic() + 0.8
        while monotonic() < deadline and not self.cancel.wait(0.05):
            popups = list(self._roots(_POPUPS))
            targets = [item for root in popups for item in self._candidates(root) if item.name]
            if targets:
                return len(targets) == 1 and self._invoke(targets[0])
        return False


def _worker(name, exe, cancel, running_only=False):
    import ctypes
    from ctypes import wintypes

    import uiautomation as auto
    import win32api
    import win32gui

    if not _BUSY.acquire(blocking=False):
        return False
    try:
        shell = ctypes.WinDLL("user32").GetShellWindow
        shell.argtypes = ()
        shell.restype = wintypes.HWND
        owner = applications.identity(shell())
        explorer = PureWindowsPath(win32api.GetWindowsDirectory()) / "explorer.exe"
        if not owner or owner[1] != explorer or cancel.is_set():
            return False
        with auto.UIAutomationInitializerInThread():
            client = _Shell(name, exe, cancel, owner, win32gui, auto)
            return client.reveal(running_only=running_only) if name else client.items()
    finally:
        _BUSY.release()


def items() -> list[Item]:
    """Read visible Explorer app buttons on a worker thread, without expanding anything."""
    if sys.platform != "win32":
        return []
    try:
        return _worker(None, None, threading.Event()) or []
    except Exception:  # noqa: BLE001 - a disappearing shell must not interrupt the desktop task
        return []


async def reveal(name, exe, *, running_only=False) -> bool:
    """True means one verified shell item was invoked. The caller checks the resulting app."""
    if sys.platform != "win32":
        return False
    try:
        name = applications._name(name)
        stems = applications._STEMS.get(name)
        if exe is None:
            if not stems:
                return False
        else:
            exe = PureWindowsPath(exe)
            if (
                not exe.is_absolute()
                or exe.drive.startswith("\\\\")
                or exe.suffix.casefold() != ".exe"
                or (stems and _label(exe.stem) not in {_label(stem) for stem in stems})
            ):
                return False
    except (TypeError, ValueError):
        return False
    cancel = threading.Event()
    try:
        async with asyncio.timeout(4):
            if running_only:
                return await asyncio.to_thread(_worker, name, exe, cancel, True)
            return await asyncio.to_thread(_worker, name, exe, cancel)
    except Exception:  # noqa: BLE001 - native UIA failures must fall back to a verified executable
        return False
    finally:
        cancel.set()
