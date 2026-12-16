"""Windows processes and restorable main windows in the interactive user's session."""

import ctypes
import os
from pathlib import Path

from . import applications
from .agent import UserError
from .windows import Window


def _session_processes():
    import win32ts

    session = win32ts.ProcessIdToSessionId(os.getpid())
    for sid, pid, name, _ in win32ts.WTSEnumerateProcesses():
        if sid == session and name:
            yield pid, name


def running_image(app: str, executable: Path | None) -> Path | None:
    """Check for a running installation even if it owns no visible windows."""
    if app == "资源管理器" or (executable and executable.stem.casefold() == "explorer"):
        return None
    stems = set(applications._all_stems(app))
    if executable:
        stems.add(executable.stem)
    names = {f"{stem}.exe".casefold() for stem in stems if stem}
    alternatives = set()
    patterns = applications._all_installed_patterns(app)
    for pid, filename in _session_processes():
        if filename.casefold() not in names:
            continue
        owner = applications._win_image(pid)
        if not owner:
            continue
        path = owner[1]
        if executable and applications._same_install(path, executable):
            return executable
        # A running version may differ from the default install (e.g. a
        # side-by-side installation). Never trust a matching caption or stem alone.
        for root in applications._windows_roots():
            if not path.is_relative_to(root):
                continue
            relative = path.relative_to(root)
            for raw_pattern in patterns:
                for pattern in applications._root_patterns(root, raw_pattern):
                    if len(relative.parts) == len(Path(pattern).parts) and relative.match(pattern):
                        alternatives.add(path)
    if len(alternatives) > 1:
        raise UserError("有多个版本正在运行，请指定要切换的窗口")
    return next(iter(alternatives), None)


def visible_apps() -> list[tuple[Path, str]]:
    """Return `(executable_path, window_brand)` for currently visible top-level desktop apps."""
    import win32gui

    found: list[tuple[Path, str]] = []
    shell_hwnd = applications._win_api()[0].GetShellWindow()
    for hwnd in applications._main_handles(win32gui):
        if hwnd == shell_hwnd:
            continue
        try:
            cls = win32gui.GetClassName(hwnd)
        except win32gui.error:
            continue
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            continue
        owner = applications.identity(hwnd)
        if not owner:
            continue
        exe = owner[1]
        if exe.suffix.casefold() != ".exe" or applications._BLOCKED.search(exe.stem):
            continue
        if exe.stem.casefold() == "explorer" and cls not in ("CabinetWClass", "ExploreWClass"):
            continue
        try:
            caption = win32gui.GetWindowText(hwnd) or ""
        except win32gui.error:
            caption = ""
        found.append((exe, caption))
    return found


def _restorable(gui, handle, *, minimized=False):
    """Exclude tooltips, tray message sinks, owned dialogs and splash surfaces."""
    if not gui.IsWindowEnabled(handle) or gui.GetWindow(handle, 4):
        return False
    extended = gui.GetWindowLong(handle, -20)
    if extended & (0x80 | 0x08000000):  # WS_EX_TOOLWINDOW / WS_EX_NOACTIVATE
        return False
    style = gui.GetWindowLong(handle, -16)
    if style & 0x40000000:  # WS_CHILD
        return False
    # Require an application frame. In particular, a Qt tray message window
    # can have WS_EX_APPWINDOW and a large rectangle but lacks a caption.
    if style & 0x00C00000 != 0x00C00000 or not style & 0x00020000:  # WS_MINIMIZEBOX
        return False
    if minimized:
        # Windows reports the minimized icon's size rather than the document area.
        return True
    left, top, right, bottom = gui.GetWindowRect(handle)
    return right - left >= 120 and bottom - top >= 80


def browser_frame(handle):
    """Ignore temporary Chromium widgets and windows on inactive virtual desktops."""
    from ctypes import wintypes

    import win32gui

    try:
        if not win32gui.IsWindowVisible(handle) or not _restorable(
            win32gui, handle, minimized=win32gui.IsIconic(handle)
        ):
            return False
        cloaked = wintypes.DWORD()
        # DWMWA_CLOAKED can be true even when IsWindowVisible reports true.
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(handle), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return result != 0 or not cloaked.value
    except win32gui.error:
        return False


def preferred_main(app, executable, visible=None):
    """Prefer the main frame over a secondary dialog, including a minimized-to-tray frame."""
    import win32gui

    if visible:
        try:
            if win32gui.GetWindowLong(visible[0].handle, -16) & 0x00020000:
                return visible
        except win32gui.error:
            return visible  # The caller revalidates ownership before presenting it.
    candidates = []

    def visit(handle, _):
        try:
            if not _restorable(win32gui, handle):
                return True
            owner = applications.identity(handle)
            if not owner or not applications._same_install(owner[1], executable):
                return True
            if not win32gui.IsWindowVisible(handle):
                # Only inspect the title of an already verified frame. Never
                # unhide a private document, splash, or unnamed helper.
                title = win32gui.GetWindowText(handle)
                if (applications.known_name(title) or applications._key(title)) not in (
                    app,
                    applications._key(app),
                ):
                    return True
            candidates.append((Window(handle, app), owner))
        except win32gui.error:
            pass
        return True

    win32gui.EnumWindows(visit, None)
    # Multiple candidates don't justify unhiding an arbitrary window.
    return candidates[0] if len(candidates) == 1 else visible
