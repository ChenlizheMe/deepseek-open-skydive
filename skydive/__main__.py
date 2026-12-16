import asyncio
import os
import sys

import httpx
from PySide6.QtCore import QLockFile, QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from qasync import QEventLoop

from . import bloom, credentials
from .appearance import STYLE, chrome_palette
from .capsule import warm_up
from .desktop import HOTKEYS, Keys, pointed_screen
from .island import Island, tray_icon
from .live_python import LivePython
from .preferences import Preferences
from .session import Session
from .settings import Settings

CHECK_FLAGS = {
    "--check", "--check-window", "--check-gl", "--check-python", "--check-vault", "--check-filter"
}


def checking():
    return bool(CHECK_FLAGS.intersection(sys.argv))


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _clamp_win32_tooltip(tooltip: str, limit: int = 127) -> str:
    """Clamp to Win32 `szTip[128]` (<= 127 UTF-16 units) while keeping shortcuts and timings."""
    if _utf16_units(tooltip) <= limit:
        return tooltip
    tooltip = tooltip.replace(" · ", "·").removeprefix("DeepSeek ")
    for full, short in (
        ("Open Skydive", "Skydive"),
        ("·免提语音", ""),
        ("按住 ", ""),
        (" 说话", ""),
        (" 输入", ""),
        (" 停止", ""),
        ("·预录 300 ms", ""),
        ("（思考 ", "（思"),
    ):
        if _utf16_units(tooltip) <= limit:
            return tooltip
        tooltip = tooltip.replace(full, short)
    if _utf16_units(tooltip) <= limit:
        return tooltip
    lines = tooltip.splitlines()
    if len(lines) >= 4:
        candidate = "\n".join((*lines[:2], lines[-1]))
        tooltip = candidate
        if _utf16_units(tooltip) <= limit:
            return tooltip
    units = 0
    kept = []
    budget = max(0, limit - 1)
    for ch in tooltip:
        cost = 2 if ord(ch) > 0xFFFF else 1
        if units + cost > budget:
            break
        kept.append(ch)
        units += cost
    return "".join(kept) + ("…" if limit > 0 else "")


class Tray:
    def __init__(self, app, session, quit_event):
        self.session = session
        self.quit_event = quit_event
        self.settings = QSettings("OpenSkydive", "DeepSeekOpenSkydive")
        session.configure(Preferences.load(self.settings))
        self.dialog = None
        self.developer = LivePython(self.draw_live)
        session.local_stop = self.developer.stop
        self.refresh_pending = False
        session.latency_changed = self.refresh_latency
        session.listening_changed = self.refresh
        self.developer.status.connect(self.live_status)
        self.developer.stopped.connect(self.live_stopped)
        saved = self.settings.value("shortcut", HOTKEYS[0])
        session.shortcut = saved if saved in HOTKEYS else HOTKEYS[0]
        self.icon = QSystemTrayIcon(tray_icon(), app)
        self.menu = QMenu()
        self.menu.setPalette(chrome_palette())
        self.menu.setStyleSheet(STYLE)
        self.menu.addAction("设置…", self.open_settings)
        self.menu.addSeparator()
        self.menu.addAction("退出", quit_event.set)
        self.icon.setContextMenu(self.menu)
        # Only the context (right-click) gesture opens the menu. A left click,
        # double click or middle click on the tray icon intentionally does nothing.
        self.refresh()
        self.icon.show()

    def sync_microphone(self):
        session = self.session
        enabled = (
            (
                session.preferences.warm_mic
                or getattr(session, "continuous_listening", False) is True
            )
            and session.key
            and not session.paused
            and not checking()
            and not self.quit_event.is_set()
        )
        session.warm_mic.configure(session.preferences.device if enabled else None)

    def open_settings(self):
        if self.dialog and self.dialog.isVisible():
            self.dialog.showNormal()
            self.dialog.activateWindow()
            return
        self.session.close_composer()
        if not self.session.local_running:
            self.session.stop()
        elif getattr(self.session, "continuous_listening", False) is True:
            self.session.set_continuous_listening(False, retire=False)
        self.session.paused = True
        self.sync_microphone()
        self.refresh()
        dialog = Settings(
            self.session.preferences, self.session.shortcut, self.developer, bool(self.session.key)
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.saved.connect(self.save_settings)
        dialog.save_key = credentials.save
        dialog.finished.connect(self.close_settings)
        dialog.play.connect(self.launch)
        dialog.preview.connect(self.show_preview)
        self.dialog = dialog
        dialog.show()

    def close_settings(self):
        self.dialog = None
        if not self.session.local_running:
            self.session.stop()
        self.session.paused = False
        self.sync_microphone()
        self.refresh()

    def save_settings(self, prefs, shortcut, key):
        prefs.save(self.settings)
        self.settings.setValue("shortcut", shortcut)
        self.settings.sync()
        self.session.configure(prefs)
        self.session.shortcut = shortcut
        if key:
            self.session.key = key
        self.refresh()

    def show_preview(self, payload):
        scene, prefs = payload
        self.session.stop()
        screen = pointed_screen()
        self.session.canvas.display(screen, scene, prefs)
        self.session.dismiss = asyncio.get_event_loop().call_later(8, self.session.stop)

    def launch(self, path, seconds, hot):
        self.session.stop()
        self.script_screen = pointed_screen()
        self.session.local_running = True
        try:
            self.developer.start(path, seconds, hot)
        except (OSError, ValueError):
            self.live_stopped()
            self.dialog.error.setText("无法打开脚本")

    def draw_live(self, scene):
        if self.session.local_running:
            self.session.canvas.display(self.script_screen, scene, self.session.preferences)

    def live_status(self, message):
        if self.session.local_running:
            self.session.island.show_state(self.script_screen, "done", message)

    def live_stopped(self):
        self.session.local_running = False
        self.session.island.clear()
        self.session.canvas.clear()

    def refresh_latency(self):
        # A completed request and the next request can share a single tray update.
        if not self.refresh_pending:
            self.refresh_pending = True
            asyncio.get_running_loop().call_soon(self.refresh)

    def refresh(self):
        self.refresh_pending = False
        state = "All" if self.session.preferences.all_access else "F9 逐步确认"
        if not self.session.key:
            state = "待配置"
        if getattr(self.session, "continuous_listening", False) is True:
            state += " · 免提聆听中"
        mic = self.session.warm_mic.status
        tooltip = (
            f"DeepSeek Open Skydive · {state}\n"
            f"按住 {self.session.shortcut} 说话 · Ctrl+Alt+Q 免提 · Alt+W 输入 · Esc 停止"
        )
        if mic:
            tooltip += f"\n{mic}"
        latency = getattr(self.session, "latency", None)
        if latency is not None:
            tooltip += f"\n{latency.summary()}"
        # Windows reserves 128 UTF-16 units including the terminating NUL.
        if sys.platform == "win32":
            tooltip = _clamp_win32_tooltip(tooltip, 127)
        if self.icon.toolTip() != tooltip:
            self.icon.setToolTip(tooltip)


async def run(app):
    quit_event = asyncio.Event()
    limits = httpx.Limits(keepalive_expiry=60.0)
    async with httpx.AsyncClient(trust_env=False, limits=limits) as client:
        key = os.environ.pop("DEEPSEEK_API_KEY", "").strip()
        vault_error = ""
        if not checking() and not key:
            try:
                key = credentials.load()
            except credentials.VaultError as exc:
                vault_error = str(exc)
        session = Session(Island(), client, key)
        session.paused = checking()
        tray = Tray(app, session, quit_event)
        if "--settings" not in sys.argv:
            tray.sync_microphone()
            tray.refresh()
        # Build the island surfaces before the first hotkey so the first
        # transition is not spent rendering glows.
        warm_up()
        keys = Keys(session)
        keys.edge.connect(session.edge, Qt.ConnectionType.QueuedConnection)
        app.screenRemoved.connect(lambda *_: session.close_composer())
        app.screenRemoved.connect(lambda *_: session.stop())
        keys.listener.start()
        watchdog = QTimer()
        watchdog.setInterval(3000)

        def check_listener():
            if not keys.listener.is_alive():
                watchdog.stop()
                if getattr(session, "continuous_listening", False) is True:
                    session.set_continuous_listening(False, retire=False)
                session.warm_mic.configure(None)
                session.notice("快捷键不可用，请检查输入权限并重启", error=True)
            elif (
                session.preferences.warm_mic
                or getattr(session, "continuous_listening", False) is True
            ):
                asyncio.create_task(session.warm_mic.check_default())
                tray.refresh()

        watchdog.timeout.connect(check_listener)
        watchdog.start()
        try:
            if checking():
                from pynput import mouse

                if sys.platform == "win32":
                    from miniaudio import CaptureDevice as recorder

                    from . import audio_devices

                    await asyncio.to_thread(audio_devices.enumerate_devices)
                else:
                    from sounddevice import RawInputStream as recorder
                await asyncio.sleep(0.4)
                if not (
                    tray.icon.isVisible()
                    and keys.listener.is_alive()
                    and mouse.Controller
                    and recorder
                ):
                    raise SystemExit(2)
                dialog = Settings(session.preferences, session.shortcut, tray.developer)
                dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                dialog.show()
                dialog.nav.setCurrentRow(1)
                if dialog.grab().isNull() or not dialog.workshop.draft.scene:
                    raise SystemExit(4)
                if "--check-gl" in sys.argv:
                    caption = dialog.editor.preview.caption
                    if caption.grab().isNull() or bloom.postprocess(
                        caption.grab().toImage(), 0.5, halo_only=True
                    ) is None:
                        raise SystemExit(7)
                dialog.reject()
                from .composer import Composer

                editor = Composer()
                editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                editor.open_on(app.primaryScreen(), session.preferences)
                editor.editor.setText("输入测试")
                if editor.grab().isNull() or not editor.send.isEnabled():
                    raise SystemExit(10)
                editor.dismiss(None)
                if "--check-filter" in sys.argv and sys.platform == "win32":
                    from . import windows_capture

                    sample = await windows_capture.grab((0, 0, 32, 32), (int(editor.winId()),))
                    if sample is None or sample.width() != 32 or sample.height() != 32:
                        raise SystemExit(12)
                if "--check-vault" in sys.argv:
                    from uuid import uuid4

                    vault = credentials.backend()
                    service = f"Skydive probe {uuid4()}"
                    value = uuid4().hex
                    vault.set_password(service, "probe", value)
                    try:
                        if vault.get_password(service, "probe") != value:
                            raise SystemExit(8)
                    finally:
                        vault.delete_password(service, "probe")
                if "--check-python" in sys.argv:
                    from .live_python import ensure_python, run_file

                    root = tray.developer.root
                    exe = await ensure_python(root)
                    seen = []
                    probe = b"from skydive_draw import frame\nframe('ring(500,500,40)')"
                    code = await run_file(
                        exe, root / "probe.py", probe, 8, seen.append, lambda _: None
                    )
                    if code or len(seen) != 1:
                        raise SystemExit(5)
                if "--check-window" in sys.argv and sys.platform == "win32":
                    import cv2
                    import numpy as np
                    import uiautomation
                    import win32com.client

                    from .video import select_batch
                    from .window_probe import check_window

                    ok, sample = cv2.imencode(".jpg", np.full((90, 160, 3), 128, dtype=np.uint8))
                    if not ok or not select_batch([sample.tobytes()] * 3, 2):
                        raise SystemExit(10)
                    if not win32com.client.Dispatch or not uiautomation.Control:
                        raise SystemExit(11)

                    if not await check_window():
                        raise SystemExit(9)
                return
            if vault_error:
                session.notice(vault_error, error=True)
            if "--settings" in sys.argv or not key:
                tray.open_settings()
            await quit_event.wait()
        finally:
            watchdog.stop()
            quit_event.set()
            keys.listener.stop()
            tasks = [job for job in (session.task, tray.developer.job) if job]
            if tray.dialog:
                tray.dialog.reject()
            session.close_composer()
            session.stop()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await session.warm_mic.close()
            session.creative.close()
            if sys.platform == "win32":
                from . import windows_capture

                windows_capture.shutdown()
            tray.icon.hide()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("DeepSeek Open Skydive")
    app.setQuitOnLastWindowClosed(False)
    if sys.platform == "darwin":
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )
    lock = QLockFile(
        os.path.join(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.TempLocation),
            "deepseek-open-skydive-check.lock" if checking() else "deepseek-open-skydive.lock",
        )
    )
    if not lock.tryLock(0):
        if any(arg.startswith("--check") for arg in sys.argv):
            raise SystemExit(6)
        return
    if app.platformName().startswith("wayland") or os.getenv("XDG_SESSION_TYPE") == "wayland":
        raise SystemExit("当前版本需要 X11 会话，暂不支持 Wayland。")
    if not QSystemTrayIcon.isSystemTrayAvailable():
        raise SystemExit("系统托盘不可用，请启用系统托盘。")
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    with loop:
        loop.run_until_complete(run(app))


if __name__ == "__main__":
    main()
