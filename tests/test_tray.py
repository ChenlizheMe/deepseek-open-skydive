"""Exercise tray actions with temporary preferences and hidden Qt widgets."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtWidgets import QApplication, QPushButton

from skydive import __main__ as entry
from skydive.audio_devices import Devices, Endpoint
from skydive.drawing import parse_scene
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.settings import Settings


class HiddenSettings(Settings):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.showMinimized = Mock()


class TrayTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = self.enterContext(patch.object(entry.credentials, "backend")).return_value
        self.ini = self.root / "test.ini"
        self.store = QSettings(str(self.ini), QSettings.Format.IniFormat)
        self.screen = object()
        self.enterContext(patch.object(entry, "QSystemTrayIcon"))
        self.enterContext(patch.object(entry, "QSettings", return_value=self.store))
        self.enterContext(patch.object(entry, "Settings", HiddenSettings))
        self.enterContext(patch.object(entry, "pointed_screen", return_value=self.screen))
        self.enterContext(patch("skydive.settings.DeviceScanner.start"))
        self.measure = self.enterContext(patch("skydive.audio.measure"))
        self.configure_mic = self.enterContext(patch("skydive.warm_mic.WarmMicrophone.configure"))
        self.enterContext(patch("skydive.live_python.data_dir", return_value=self.root))
        self.enterContext(patch("skydive.session.Canvas"))
        self.session = Session(Mock(), None)
        self.tray = entry.Tray(self.app, self.session, asyncio.Event())

    async def asyncTearDown(self):
        if self.tray.dialog:
            self.tray.dialog.reject()
        job = self.tray.developer.job
        self.session.stop()
        if job:
            await asyncio.gather(job, return_exceptions=True)
        self.tray.menu.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.store.sync()

    def open_dialog(self):
        action = next(action for action in self.tray.menu.actions() if action.text() == "设置…")
        action.trigger()
        dialog = self.tray.dialog
        self.assertIsInstance(dialog, HiddenSettings)
        self.assertTrue(dialog.isVisible())
        dialog.update_devices(
            Devices(
                (Endpoint("Test microphone", "Test microphone", True),),
                (Endpoint("Test headphones", "Test headphones", True),),
            )
        )
        self.assertTrue(self.session.paused)
        return dialog

    @staticmethod
    def click_button(dialog, text):
        next(button for button in dialog.findChildren(QPushButton) if button.text() == text).click()

    def test_save_keeps_key_in_system_vault_only(self):
        dialog = self.open_dialog()
        self.assertTrue(dialog.controls["all_access"].isChecked())
        self.assertFalse(dialog.controls["attention"].isChecked())
        self.measure.assert_not_called()
        dialog.devices.setCurrentIndex(1)
        dialog.outputs.setCurrentIndex(1)
        dialog.shortcut.setCurrentText("F8")
        dialog.identity.setPlainText("请用中文回答")
        key = "sk-" + "x" * 32
        dialog.key.setText(key)
        self.click_button(dialog, "保存设置")
        self.assertIsNone(self.tray.dialog)
        self.assertFalse(self.session.paused)
        self.assertEqual(self.session.key, key)
        self.vault.set_password.assert_called_once_with(
            entry.credentials.SERVICE, entry.credentials.ACCOUNT, key
        )
        self.assertIn("F8", self.tray.icon.setToolTip.call_args.args[0])
        self.assertEqual(self.store.value("shortcut"), "F8")
        self.assertEqual(Preferences.load(self.store), self.session.preferences)
        self.assertNotIn(key.encode(), self.ini.read_bytes())
        self.assertNotIn(key, str([self.store.value(k) for k in self.store.allKeys()]))

        reopened = self.open_dialog()
        self.assertEqual(reopened.devices.currentData(), "Test microphone")
        self.assertEqual(reopened.outputs.currentData(), "Test headphones")
        self.assertEqual(reopened.shortcut.currentText(), "F8")
        self.assertEqual(reopened.identity.toPlainText(), "请用中文回答")
        self.assertFalse(reopened.key.text())
        self.click_button(reopened, "保存设置")
        self.assertEqual(self.session.key, key)
        self.vault.set_password.assert_called_once()
        self.vault.get_password.return_value = key
        self.assertEqual(entry.credentials.load(), key)

    def test_vault_write_failure_keeps_dialog_and_previous_key(self):
        self.session.key = "sk-" + "a" * 32
        self.vault.set_password.side_effect = RuntimeError()
        dialog = self.open_dialog()
        dialog.key.setText("sk-" + "b" * 32)
        dialog.apply()
        self.assertTrue(dialog.isVisible())
        self.assertIn("无法保存", dialog.error.text())
        self.assertEqual(self.session.key, "sk-" + "a" * 32)

    def test_minimal_menu_and_cancel(self):
        labels = [
            a.text() for a in self.tray.menu.actions() if a.isVisible() and not a.isSeparator()
        ]
        self.assertEqual(labels, ["设置…", "退出"])
        dialog = self.open_dialog()
        self.assertEqual(dialog.shortcut.currentText(), "Alt+Q")
        dialog.identity.setPlainText("do not save")
        dialog.shortcut.setCurrentText("F8")
        dialog.key.setText("sk-" + "y" * 32)
        self.click_button(dialog, "取消")
        self.assertIsNone(self.tray.dialog)
        self.assertFalse(self.session.paused)
        self.vault.set_password.assert_not_called()
        self.assertFalse(self.store.contains("shortcut"))
        self.assertEqual(self.session.shortcut, "Alt+Q")
        self.assertFalse(self.session.key)
        self.assertEqual(self.session.preferences, Preferences())
        self.assertFalse(self.store.contains("preferences/v2"))

    def test_microphone_warmup_requires_explicit_opt_in(self):
        for value in ("{}", '{"warm_mic": 1}', '{"warm_mic": "true"}'):
            with self.subTest(value=value):
                self.store.setValue("preferences/v2", value)
                self.assertFalse(Preferences.load(self.store).warm_mic)

    def test_microphone_warmup_stays_off_without_a_key(self):
        dialog = self.open_dialog()
        dialog.controls["warm_mic"].click()
        self.configure_mic.reset_mock()
        self.click_button(dialog, "保存设置")
        self.assertTrue(Preferences.load(self.store).warm_mic)
        self.configure_mic.assert_called_once_with(None)

    def test_warmup_uses_default_input_only_during_normal_operation(self):
        self.configure_mic.assert_not_called()
        self.session.key = "sk-" + "x" * 32
        Preferences(warm_mic=True).save(self.store)
        self.session.configure(Preferences.load(self.store))
        self.tray.sync_microphone()
        self.configure_mic.assert_called_with("")

        with patch.object(entry.sys, "argv", ["skydive", "--check"]):
            self.tray.sync_microphone()
            self.configure_mic.assert_called_with(None)
        self.tray.sync_microphone()
        self.configure_mic.assert_called_with("")
        self.tray.quit_event.set()
        self.tray.sync_microphone()
        self.configure_mic.assert_called_with(None)

    def test_microphone_warmup_save_cancel_and_disable(self):
        self.session.key = "sk-" + "x" * 32
        dialog = self.open_dialog()
        dialog.devices.setCurrentIndex(1)
        switch = dialog.controls["warm_mic"]
        self.assertFalse(switch.isChecked())
        self.assertIn("300 毫秒", switch.accessibleDescription())
        self.assertIn("DeepSeek", switch.accessibleDescription())
        self.configure_mic.reset_mock()
        switch.click()
        self.assertFalse(self.session.preferences.warm_mic)
        self.configure_mic.assert_not_called()
        self.click_button(dialog, "保存设置")
        self.assertTrue(self.session.preferences.warm_mic)
        self.assertTrue(Preferences.load(self.store).warm_mic)
        self.configure_mic.assert_called_with("Test microphone")

        reopened = self.open_dialog()
        self.configure_mic.assert_called_with(None)
        self.assertTrue(reopened.controls["warm_mic"].isChecked())
        reopened.controls["warm_mic"].click()
        self.click_button(reopened, "取消")
        self.assertTrue(self.session.preferences.warm_mic)
        self.assertTrue(Preferences.load(self.store).warm_mic)
        self.configure_mic.assert_called_with("Test microphone")

        reopened = self.open_dialog()
        self.assertTrue(reopened.controls["warm_mic"].isChecked())
        reopened.controls["warm_mic"].click()
        self.click_button(reopened, "保存设置")
        self.assertFalse(self.session.preferences.warm_mic)
        self.assertFalse(Preferences.load(self.store).warm_mic)
        self.configure_mic.assert_called_with(None)
        self.measure.assert_not_called()

    async def test_meter_is_opt_in_and_stops_on_page_change(self):
        def measure(device, stop, report):
            report(64)
            stop.wait(2)

        self.measure.side_effect = measure
        dialog = self.open_dialog()
        dialog.devices.setCurrentIndex(1)
        self.measure.assert_not_called()
        dialog.test.click()
        stop = dialog.testing
        async with asyncio.timeout(2):
            while dialog.volume.value() != 64:
                self.app.processEvents()
                await asyncio.sleep(0.01)
        self.assertEqual(self.measure.call_args.args[0], "Test microphone")
        dialog.outputs.setCurrentIndex(1)
        self.assertFalse(stop.is_set())
        dialog.nav.setCurrentRow(1)
        self.assertTrue(stop.is_set())
        self.assertTrue(dialog.volume.isHidden())
        self.assertIsNone(dialog.testing)

    async def test_script_trust_and_stop_actions(self):
        started = asyncio.Event()
        scene = parse_scene("ring(500,500,20)")

        async def run_file(exe, path, content, seconds, present, output):
            present(scene)
            output("ready")
            started.set()
            await asyncio.Event().wait()

        self.enterContext(patch("skydive.live_python.ensure_python", return_value=self.root))
        child = self.enterContext(patch("skydive.live_python.run_file", side_effect=run_file))
        for stop in (self.tray.developer.stop, lambda: self.session.edge("stop", True)):
            started.clear()
            dialog = self.open_dialog()
            self.assertNotIn("script_seconds", dialog.controls)
            panel = dialog.scripts
            self.click_button(panel, "载入示例")
            self.assertTrue(panel.run.isEnabled())
            self.assertTrue(panel.trust.isHidden())
            if stop == self.tray.developer.stop:
                dialog.controls["all_access"].setChecked(False)
                self.assertFalse(panel.run.isEnabled())
                panel.trust.setChecked(True)
            panel.hot.setChecked(True)
            panel.run.click()
            self.assertFalse(panel.trust.isChecked())
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(child.await_args.args[3], 300)
            self.assertTrue(self.tray.developer.hot)
            self.assertEqual(panel.console.toPlainText(), "ready")
            self.session.canvas.display.assert_called_with(
                self.screen, scene, self.session.preferences
            )
            dialog.reject()
            self.assertTrue(self.session.local_running)
            self.assertNotIn("停止本地脚本", [a.text() for a in self.tray.menu.actions()])
            job = self.tray.developer.job
            stop()
            with self.assertRaises(asyncio.CancelledError):
                await job
            self.assertFalse(self.session.local_running)
            self.assertIsNone(self.tray.developer.path)
            self.assertEqual(self.tray.developer.watcher.files(), [])

    async def test_escape_clears_preview_and_timeout(self):
        dialog = self.open_dialog()
        draft = dialog.workshop.draft
        dialog.workshop.show_draft.click()
        self.session.canvas.display.assert_called_once_with(self.screen, draft.scene, draft.prefs)
        timeout = self.session.dismiss
        self.assertIsNotNone(timeout)
        self.session.canvas.clear.reset_mock()
        self.session.edge("stop", True)
        self.session.canvas.clear.assert_called_once()
        self.assertTrue(timeout.cancelled())
        self.assertIsNone(self.session.dismiss)

    def test_continuous_listening_tooltip_and_settings_pause(self):
        tooltip = self.tray.icon.setToolTip.call_args.args[0]
        self.assertIn("Ctrl+Alt+Q", tooltip)
        self.session.key = "sk-" + "z" * 32
        self.configure_mic.reset_mock()
        self.session.edge("listen", True)
        self.assertTrue(self.session.continuous_listening)
        self.configure_mic.assert_called_with("")
        self.tray.refresh()
        self.assertIn("免提聆听中", self.tray.icon.setToolTip.call_args.args[0])

        # Opening Settings stops continuous listening and releases the microphone.
        dialog = self.open_dialog()
        self.assertFalse(self.session.continuous_listening)
        self.configure_mic.assert_called_with(None)
        from PySide6.QtWidgets import QLabel

        texts = [w.text() for w in dialog.findChildren(QLabel)]
        self.assertIn("Ctrl+Alt+Q", texts)

    def test_win32_tooltip_clamps_to_127_utf16_units_under_max_load(self):
        from skydive.latency import Latency

        self.session.key = "sk-" + "z" * 32
        self.session.shortcut = "Ctrl+Shift+Q"
        self.session.preferences = Preferences(all_access=False, warm_mic=True)
        self.session.continuous_listening = True
        self.session.warm_mic._device = ""
        self.session.warm_mic._continuous = True
        self.session.warm_mic._buffer = object()
        latency = self.session.latency = Latency()
        with (
            patch("skydive.latency.monotonic", side_effect=[0.0, 0.0, 0.0, 0.875, 0.875, 0.875]),
            latency.request(speech=True),
            latency.request(thinking=True),
            latency.launch(),
        ):
            pass
        with patch.object(entry.sys, "platform", "win32"):
            self.tray.refresh()
        tooltip = self.tray.icon.setToolTip.call_args.args[0]
        self.assertLessEqual(entry._utf16_units(tooltip), 127)
        self.assertIn("Ctrl+Shift+Q", tooltip)
        self.assertIn("Ctrl+Alt+Q", tooltip)
        self.assertIn("唤起 875ms", tooltip)

        # Surrogate pairs (2 UTF-16 units per emoji) can never split or exceed 127 UTF-16 units.
        clamped = entry._clamp_win32_tooltip("🚀" * 90, 127)
        self.assertLessEqual(entry._utf16_units(clamped), 127)
