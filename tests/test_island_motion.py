"""Check the island's spring pose, velocity preservation, zero-alloc glitch, and stable HWND."""

import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from skydive import island, reveal, theme
from skydive.skins import _JADE, RESONANCE, skin_for


class IslandMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = self.app.primaryScreen()
        self.bar = island.Island()
        self.addCleanup(self.bar.clear)
        for widget in (self.bar, self.bar.marker):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.fx = self.enterContext(
            patch.object(island, "paint_glitched", wraps=reveal.paint_glitched)
        )

    def at(self, fraction):
        timeline = self.bar.animation
        timeline.setCurrentTime(round(timeline.duration() * fraction))
        return self.bar.grab().toImage()

    def test_continuous_resize_preserves_velocity_opacity_and_native_window_without_replaying_flash(
        self,
    ):
        self.bar.show_state(self.screen, "record", "", "请打开")
        # Prime cached streak + emblem bloom once, then verify active glitch frame allocates 0 QImages.
        self.at(0.2)
        self.assertTrue(self.fx.called)
        with patch.object(theme, "blank", wraps=theme.blank) as alloc:
            self.bar.grab()
            alloc.assert_not_called()
        self.at(1)
        frame = self.bar.geometry()
        self.fx.reset_mock()
        old = self.bar._pose().rect
        self.bar.show_state(self.screen, "record", "", "请打开任务栏上的微信")
        self.assertEqual(self.bar._pose().rect, old)
        for t in (0.08, 0.25, 0.5):
            self.at(t)
            current = self.bar._pose()
            self.assertGreater(current.rect.width(), old.width())
            self.assertLess(current.rect.width(), self.bar.body_width)
            self.assertAlmostEqual(current.rect.center().x(), old.center().x(), delta=0.5)
            self.assertEqual(current.presence, 1.0)
            self.assertEqual(self.bar.geometry(), frame)
            old = current.rect
        # Velocity must remain strictly positive across a mid-flight widening retarget.
        vel_before = self.bar.animation.vel[2]
        self.assertGreater(vel_before, 20.0)
        self.bar.show_state(self.screen, "record", "", "请打开任务栏上的微信，看看文件")
        self.assertEqual(self.bar._pose().rect, old)
        self.assertAlmostEqual(self.bar.animation.vel[2], vel_before, places=4)
        self.at(0.25)
        pos = self.bar.animation.currentTime()
        self.bar.show_state(self.screen, "record", "", "请打开任务栏上的微信，看看消息")
        self.assertEqual(self.bar.animation.currentTime(), pos)
        self.at(1)
        self.assertEqual(self.bar._pose().rect.width(), self.bar.body_width)
        self.assertEqual(frame, self.bar.geometry())
        self.fx.assert_not_called()
        self.bar.retire()
        self.at(0.4)
        self.assertTrue(self.fx.call_args.kwargs["closing"])
        self.at(1)
        self.assertTrue(self.bar.isHidden())

    def test_capture_and_status_changes_do_not_restart_startup_effect_while_major_switch_glitches(
        self,
    ):
        self.bar.show_state(self.screen, "wait", "查看桌面")
        self.at(1)
        self.fx.reset_mock()
        self.bar.conceal()
        self.bar.show_state(self.screen, "wait", "寻找任务栏中的微信")
        self.at(0.18)
        self.bar.show_state(self.screen, "done", "已切到微信")
        self.at(0.18)
        # Returning from record/done to ambient continuous listen morphs smoothly without glitching.
        self.bar.show_state(self.screen, "listen", "持续聆听")
        self.at(0.25)
        self.fx.assert_not_called()
        # Major switch into error or confirm plays fast mode-switch glitch art without resizing HWND.
        self.bar.show_state(self.screen, "error", "目标窗口未响应")
        self.at(0.30)
        self.assertTrue(self.fx.called)
        self.assertEqual(self.fx.call_args.kwargs["kind"], "switch")

    def test_recover_same_named_screen_after_reenumeration(self):
        secondary = Mock()
        secondary.name.return_value = "Secondary"
        expired = Mock()
        expired.name.side_effect = RuntimeError("stale screen")
        self.bar._last_screen = expired
        self.bar._screen_name = "Secondary"
        with patch("skydive.island.QGuiApplication") as gui:
            gui.screens.return_value = [self.screen, secondary]
            self.assertIs(self.bar._resolve_screen(expired), secondary)
            gui.primaryScreen.return_value = self.screen
            gui.screens.return_value = [self.screen]
            self.assertIs(self.bar._resolve_screen(expired), self.screen)

    def test_previous_default_migrates_but_user_palette_is_preserved(self):
        self.assertIs(skin_for(_JADE.export()), RESONANCE)
        custom = replace(_JADE, accent="#62BCFF")
        self.assertEqual(skin_for(custom.export()), custom)
