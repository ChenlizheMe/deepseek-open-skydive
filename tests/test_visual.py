"""Render the application widgets, without touching system settings or recording."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QMenu

from skydive import audio_devices
from skydive.appearance import FRAME, PANEL, SELECTION
from skydive.audio import input_format
from skydive.audio_devices import Devices, Endpoint
from skydive.canvas import Canvas, render_image
from skydive.drawing import EXAMPLE, GUIDE, SYNTAX, DrawingError, parse_scene
from skydive.live_python import LivePython
from skydive.preferences import Preferences
from skydive.settings import Settings
from skydive.skins import PRESETS, Skin, skin_for


class SurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.scan = self.enterContext(patch("skydive.settings.DeviceScanner.start"))

    def test_guide_covers_every_instruction(self):
        lines = [line for line in GUIDE.splitlines() if line.split("(")[0] in SYNTAX]
        scene = parse_scene("\n".join(lines))
        self.assertEqual({item.name for item in scene}, SYNTAX.keys())
        for skin in PRESETS:
            prefs = Preferences(skin=skin.export())
            image = render_image(scene, 960, 540, prefs)
            self.assertFalse(image.isNull())
            self.assertTrue(image.hasAlphaChannel())
            self.assertEqual(skin_for(prefs.skin), skin)

    def test_custom_theme_and_color_override(self):
        prefs = Preferences(skin='{"accent":"#553399"}')
        image = render_image(parse_scene("line(0,500,1000,500)"), 101, 101, prefs)
        self.assertEqual(image.pixelColor(40, 50).name(), "#553399")
        image = render_image(parse_scene("disk(300,300,30,'#AB9876')"), 101, 101, prefs)
        self.assertEqual(image.pixelColor(30, 30).name(), "#ab9876")

    def test_reject_unsafe_or_invalid_artwork(self):
        for source in (
            "pass",
            "line(1,2,3,4000)",
            "label(1,2,str(123))",
            "import os",
            "ring(10,10,12,'url()')",
            "bars(0,0,'x',['A'],[1,2])",
            "trend(1,2,'x',[5])",
            "polygon([(1,1),(5,5)])",
            "checklist(3,4,['A'],2)",
            "line(0,1,2,3)\n" * 37,
        ):
            with self.subTest(source=source), self.assertRaises(DrawingError):
                parse_scene(source)

    def test_reject_bad_skin(self):
        for value in (
            {"url": "x"},
            {"accent": "not a color"},
            {"radius": True},
            {"stroke": 42},
            {"wave": "?"},
            {"name": "a\nb"},
            {"family": "sk-" + "x" * 35},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Skin.parse(json.dumps(value))

    def test_preferences_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            store = QSettings(str(Path(folder) / "test.ini"), QSettings.Format.IniFormat)
            prefs = Preferences(
                identity="设计师",
                device="USB 麦克风",
                output_device="耳机",
                skin=PRESETS[1].export(),
                all_access=False,
                speed=1.5,
            )
            prefs.save(store)
            self.assertEqual(Preferences.load(store), prefs)
            with self.assertRaises(ValueError):
                Preferences(identity="sk-" + "x" * 35).save(store)
            with self.assertRaises(ValueError):
                Preferences(output_device="sk-" + "x" * 35).save(store)
            store.setValue("preferences/v2", '{"frames":900,"memory":true,"watch":false}')
            self.assertEqual(Preferences.load(store), Preferences(watch=False))
            store.setValue("preferences/v2", '{"early":true,"hold_seconds":30,"device":"USB"}')
            self.assertEqual(Preferences.load(store), Preferences(device="USB", hold_seconds=120))

    def test_settings_ignore_system_accent_but_keep_custom_skin(self):
        previous = self.app.palette()
        self.addCleanup(self.app.setPalette, previous)
        system = QPalette(previous)
        for role in (
            QPalette.ColorRole.Window,
            QPalette.ColorRole.Accent,
            QPalette.ColorRole.Highlight,
        ):
            system.setColor(role, QColor("#7042EC"))
        self.app.setPalette(system)
        prefs = Preferences(skin='{"accent":"#6533BB"}')
        dialog = Settings(prefs, "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        for index in range(dialog.nav.count()):
            dialog.nav.setCurrentRow(index)
            self.app.processEvents()
            image = dialog.grab().toImage()
            scale = image.devicePixelRatio()
            self.assertEqual(image.pixelColor(round(8 * scale), round(8 * scale)), QColor(FRAME))
            self.assertEqual(image.pixelColor(round(215 * scale), round(8 * scale)), QColor(PANEL))

        controls = [dialog.identity, dialog.key, dialog.workshop.source]
        controls.extend(dialog.findChildren(QMenu))
        controls.extend(box.view() for box in dialog.findChildren(QComboBox))
        for widget in controls:
            with self.subTest(control=type(widget).__name__):
                for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                    color = widget.palette().color(group, QPalette.ColorRole.Highlight)
                    self.assertEqual(color, QColor(SELECTION))
        self.assertEqual(dialog.editor.skin.accent.upper(), "#6533BB")

    def test_settings_draft_and_apply(self):
        developer = LivePython(self.fail)
        dialog = Settings(Preferences(), "Alt+Q", developer)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        dialog.update_devices(
            Devices((Endpoint("Headset", "Headset"),), (Endpoint("line-out", "Speakers"),))
        )
        try:
            for index in range(dialog.nav.count()):
                dialog.nav.setCurrentRow(index)
                self.app.processEvents()
                self.assertFalse(dialog.grab().isNull())
            results = []
            dialog.saved.connect(lambda *args: results.append(args))
            dialog.devices.setCurrentIndex(1)
            dialog.outputs.setCurrentIndex(1)
            dialog.editor.select(1)
            dialog.controls["all_access"].click()
            dialog.identity.setPlainText("回答简短")
            dialog.shortcut.setCurrentText("F8")
            dialog.workshop.source.setPlainText("import os")
            self.assertFalse(dialog.workshop.show_draft.isEnabled())
            dialog.workshop.source.setPlainText(EXAMPLE)
            self.assertTrue(dialog.workshop.show_draft.isEnabled())
            self.assertFalse(dialog.scripts.run.isEnabled())
            dialog.key.setText("bad")
            dialog.apply()
            self.assertFalse(results)
            dialog.key.setText("sk-" + "x" * 35)
            dialog.apply()
            prefs, shortcut, key = results[0]
            self.assertEqual(
                (prefs.identity, prefs.device, shortcut), ("回答简短", "Headset", "F8")
            )
            self.assertEqual(prefs.output_device, "line-out")
            self.assertFalse(prefs.all_access)
            self.assertEqual(skin_for(prefs.skin), PRESETS[1])
            self.assertNotIn(key, repr(prefs))
            self.assertFalse(dialog.key.text())
        finally:
            dialog.reject()

    def test_settings_scroll_only_vertically_and_preserve_long_device_name(self):
        device = "External USB microphone " * 8 + "Input 2"
        prefs = Preferences(device=device)
        dialog = Settings(prefs, "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        dialog.update_devices(Devices((Endpoint(device, device),)))
        for width, height in ((884, 676), (660, 450)):
            dialog.resize(width, height)
            for index in range(dialog.nav.count()):
                with self.subTest(size=(width, height), page=index):
                    dialog.nav.setCurrentRow(index)
                    page = dialog.pages.currentWidget()
                    self.app.processEvents()
                    self.assertEqual(page.horizontalScrollBar().maximum(), 0)
                    if height == 450:
                        self.assertGreater(page.verticalScrollBar().maximum(), 0)
                        page.verticalScrollBar().setValue(page.verticalScrollBar().maximum())
                    if index == 1:
                        dialog.editor.customize.click()
                        self.app.processEvents()
                        self.assertFalse(dialog.editor.panel.isHidden())
                        self.assertEqual(page.horizontalScrollBar().maximum(), 0)
                        dialog.editor.customize.click()
        self.assertEqual(dialog.devices.toolTip(), device)
        self.assertEqual(dialog.draft_preferences().device, device)

    def test_custom_skin_and_optional_tools_keep_their_state(self):
        dialog = Settings(Preferences(all_access=False), "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        dialog.nav.setCurrentRow(1)
        self.assertEqual([skin.name for skin in PRESETS], ["共振", "月岩"])
        dialog.controls["attention"].click()
        dialog.controls["bottom"].click()
        editor = dialog.editor
        self.assertTrue(editor.transfer.isHidden())
        editor.customize.click()
        self.assertTrue(editor.transfer.isVisible())
        editor.fields["stroke"].setValue(4)
        editor.customize.click()
        self.assertTrue(dialog.controls["attention"].isVisible())
        draft = dialog.draft_preferences()
        self.assertTrue(draft.attention)
        self.assertFalse(draft.bottom)
        self.assertEqual(skin_for(draft.skin).stroke, 4)
        self.assertEqual(dialog.workshop.draft.prefs.skin, draft.skin)
        dialog.nav.setCurrentRow(2)
        self.assertTrue(dialog.workshop.guide.isHidden())
        dialog.workshop.syntax.click()
        self.assertTrue(dialog.workshop.guide.isVisible())
        dialog.nav.setCurrentRow(3)
        self.assertTrue(dialog.scripts.trust.isVisible())
        self.assertTrue(dialog.scripts.stop.isHidden())
        self.assertTrue(dialog.scripts.location.isHidden())
        dialog.scripts.environment.click()
        self.assertTrue(dialog.scripts.location.isVisible())
        self.assertTrue(dialog.scripts.location.isReadOnly())
        self.assertTrue(dialog.scripts.location.text())

    def test_hotplug_preserves_selection_and_only_stops_meter_on_input_loss(self):
        mic = Endpoint("wasapi:mic", "USB microphone", True)
        headphones = Endpoint("wasapi:out", "Headphones", True)
        prefs = Preferences(device="USB microphone  ·  MME", output_device=headphones.key)
        dialog = Settings(prefs, "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        self.scan.assert_called_once()
        self.assertTrue(dialog.device_timer.isActive())
        dialog.refresh_devices()
        self.scan.assert_called_once()
        dialog.update_devices(Devices((mic,), (headphones,)))
        self.assertEqual(dialog.devices.currentData(), mic.key)
        self.assertEqual(dialog.outputs.currentData(), headphones.key)
        self.assertTrue(dialog.test.isEnabled())

        stop = threading.Event()
        dialog.testing = stop
        dialog.update_devices(Devices((mic,), ()))
        self.assertFalse(stop.is_set())
        self.assertEqual(dialog.outputs.currentData(), headphones.key)
        self.assertIn("未连接", dialog.outputs.currentText())
        dialog.update_devices(Devices())
        self.assertTrue(stop.is_set())
        self.assertFalse(dialog.test.isEnabled())
        self.assertIn("未连接", dialog.devices.currentText())
        self.assertEqual(dialog.draft_preferences().device, mic.key)
        self.assertEqual(dialog.draft_preferences().output_device, headphones.key)

        dialog.update_devices(Devices((mic,), (headphones,)))
        self.assertEqual(dialog.devices.currentText(), mic.name)
        self.assertEqual(dialog.outputs.currentText(), headphones.name)
        self.assertTrue(dialog.test.isEnabled())
        dialog.devices.setCurrentIndex(0)
        dialog.outputs.setCurrentIndex(0)
        dialog.update_devices(Devices((Endpoint("second", "Headset", True),)))
        self.assertEqual(dialog.devices.currentData(), "")
        self.assertEqual(dialog.outputs.currentData(), "")
        self.assertEqual(dialog.devices.toolTip(), "Headset")
        dialog.nav.setCurrentRow(1)
        self.assertFalse(dialog.device_timer.isActive())
        dialog.nav.setCurrentRow(0)
        self.assertTrue(dialog.device_timer.isActive())
        dialog.reject()
        self.assertFalse(dialog.device_timer.isActive())

    def test_driver_failure_retains_saved_device_and_recovers(self):
        prefs = Preferences(device="wasapi:stable")
        dialog = Settings(prefs, "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        dialog.update_devices(None)
        self.assertIn("重试", dialog.error.text())
        self.assertEqual(dialog.draft_preferences().device, prefs.device)
        dialog.update_devices(Devices((Endpoint(prefs.device, "USB"),)))
        self.assertFalse(dialog.error.text())
        self.assertEqual(dialog.devices.currentText(), "USB")
        dialog.error.setText("已有提示")
        dialog.update_devices(None)
        self.assertEqual(dialog.error.text(), "已有提示")

    def test_input_device_uses_host_name_after_reordering(self):
        device = {"max_input_channels": 1, "hostapi": 0, "name": "USB"}
        with (
            patch.object(audio_devices, "WINDOWS", False),
            patch("sounddevice.query_hostapis", return_value=[{"name": "CoreAudio"}]),
            patch(
                "sounddevice.query_devices",
                return_value=[{"max_input_channels": 0}, device, device],
            ),
            patch("sounddevice.check_input_settings"),
        ):
            names = [item.key for item in audio_devices.enumerate_devices().inputs]
            self.assertEqual(len(names), 2)
            self.assertEqual(input_format(names[1]), (2, 16000))

    def test_canvas_participates_in_private_filter(self):
        overlay = Canvas()
        self.addCleanup(overlay.clear)
        overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        overlay.display(self.app.primaryScreen(), (), Preferences())
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay.property("skydiveOverlay"))
        overlay.clear()
        self.assertTrue(overlay.isHidden())

    def test_skin_editor_preview_renders_unclipped_crowned_cube_in_normal_and_expanded_modes(self):
        dialog = Settings(Preferences(), "Alt+Q", LivePython(self.fail))
        self.addCleanup(dialog.reject)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        dialog.nav.setCurrentRow(1)
        self.app.processEvents()
        editor = dialog.editor
        for expanded in (False, True):
            if expanded:
                editor.customize.click()
                self.app.processEvents()
            with self.subTest(expanded=expanded):
                shot = editor.preview.grab().toImage()
                self.assertFalse(shot.isNull())
                w, h = shot.width(), shot.height()
                cx = w // 2
                # Floating 3D Cube white cursor sits in the upper half of the preview box, unclipped.
                upper_white = [
                    shot.pixelColor(x, y)
                    for y in range(6, h // 2 + 8)
                    for x in range(cx - 30, cx + 30)
                    if min(
                        shot.pixelColor(x, y).red(),
                        shot.pixelColor(x, y).green(),
                        shot.pixelColor(x, y).blue(),
                    )
                    > 220
                ]
                self.assertGreater(len(upper_white), 12)
                # Top & bottom inner rows inside the 1px border stay clear (no cube/pill cutoff).
                top_blue = max(shot.pixelColor(x, 3).blue() for x in range(cx - 40, cx + 40))
                bot_blue = max(shot.pixelColor(x, h - 4).blue() for x in range(cx - 40, cx + 40))
                self.assertLess(top_blue, 35)
                self.assertLess(bot_blue, 35)


class DeviceScanTests(unittest.TestCase):
    def test_slow_scan_runs_off_the_ui_thread_and_coalesces_requests(self):
        app = QApplication.instance() or QApplication([])
        called = threading.Event()
        ready = threading.Event()
        threads = []

        def driver():
            threads.append(threading.current_thread())
            called.set()
            ready.wait(2)
            return Devices((Endpoint("unit", "USB"),))

        with patch.object(audio_devices, "enumerate_devices", side_effect=driver):
            dialog = Settings(Preferences(), "Alt+Q", LivePython(self.fail))
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            self.addCleanup(dialog.reject)
            dialog.show()
            try:
                self.assertTrue(called.wait(1))
                self.assertIsNot(threads[0], threading.current_thread())
                dialog.refresh_devices()
                self.assertTrue(dialog.scanning)
                self.assertIsNone(dialog.snapshot)
            finally:
                ready.set()
            deadline = time.monotonic() + 2
            while dialog.scanning and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.002)
            self.assertIsNotNone(dialog.snapshot)
            self.assertEqual(dialog.devices.count(), 2)
            self.assertEqual(len(threads), 1)
