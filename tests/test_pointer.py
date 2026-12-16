"""The visible overlay is rendered off-screen. Input APIs are replaced before use."""

import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication

from skydive import desktop
from skydive.agent import Proposal, UserError
from skydive.control import Pace
from skydive.pointer import (
    HOTSPOT,
    MIN_OPACITY,
    SIZE,
    Pointer,
    cursor_image,
    opacity_for_distance,
)
from skydive.scripts import Program


class PointerTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # Load the cursor's raster fallback before patch.dict restores sys.modules.
        # NumPy's native extension can only be initialized once per process.
        cursor_image()

    def setUp(self):
        self.position = QPoint(-940, 100)
        self.moves = []
        self.events = []
        self.screen = QRect(-1000, 0, 1000, 800)
        self.frame = desktop.Frame(self.screen, None, None)
        self.cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.enterContext(patch("skydive.pointer.QCursor", self.cursor))
        self.cursor.pos.side_effect = lambda: QPoint(self.position)
        self.cursor.setPos.side_effect = self.move
        self.focus = self.enterContext(patch.object(desktop, "foreground", return_value=22))
        self.overlay = self.enterContext(patch.object(desktop, "Pointer")).return_value
        self.guard = desktop.PointerGuard()
        self.mouse = Mock()
        for event in ("click", "scroll", "press", "release"):
            getattr(self.mouse, event).side_effect = self.record(event)
        fake_input = SimpleNamespace(
            mouse=SimpleNamespace(
                Controller=lambda: self.mouse,
                Button=SimpleNamespace(left="left", middle="middle", right="right"),
            ),
            keyboard=Mock(),
        )
        self.enterContext(patch.dict(sys.modules, {"pynput": fake_input}))
        self.pace = Pace()
        self.pace.delay = self.skip_delay

    async def skip_delay(self, duration):
        await asyncio.sleep(0)

    def move(self, point):
        self.position = QPoint(point)
        self.moves.append(self.position)

    def record(self, name):
        def sink(*args):
            self.events.append((name, args, self.position))
            self.overlay.show_at.assert_called_with(self.guard.state.position)

        return sink

    async def execute(self, proposal):
        return await desktop.execute(proposal, self.frame, 22, Mock(), self.pace, self.guard)

    async def script(self, source):
        proposal = Proposal("script", "test", program=Program.parse(source, 5))
        return await self.execute(proposal)

    def test_transparent_arrow_tracks_its_hotspot_without_focus_or_input(self):
        image = cursor_image()
        self.assertEqual(image.size(), SIZE)
        self.assertEqual(image.devicePixelRatio(), 1)
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.assertGreater(image.pixelColor(HOTSPOT).lightness(), 220)
        self.assertEqual(image.pixelColor(HOTSPOT + QPoint(4, 10)).lightness(), 0)
        pointer = Pointer()
        pointer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(pointer.hide)
        pointer.show_at(QPoint(230, 149))
        self.assertEqual(pointer.pos() + HOTSPOT, QPoint(230, 149))
        for flag in (
            Qt.WindowType.WindowDoesNotAcceptFocus,
            Qt.WindowType.WindowTransparentForInput,
            Qt.WindowType.WindowStaysOnTopHint,
        ):
            self.assertTrue(pointer.windowFlags() & flag)
        self.assertFalse(pointer.grab().isNull())

    def test_proximity_keeps_the_arrow_distinguishable_then_returns_and_stops(self):
        self.assertEqual(opacity_for_distance(12), MIN_OPACITY)
        self.assertAlmostEqual(opacity_for_distance(58), (1 + MIN_OPACITY) / 2)
        self.assertEqual(opacity_for_distance(104), 1)
        pointer = Pointer()
        pointer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(pointer.hide)
        with patch("skydive.pointer.monotonic", return_value=0) as clock:
            pointer.show_at(QPoint(230, 149))
            self.assertTrue(pointer.timer.isActive())
            self.assertEqual(pointer.opacity, 1)
            self.position = QPoint(230, 149)
            clock.return_value = 0.08
            pointer.tick()
            self.assertTrue(MIN_OPACITY < pointer.opacity < 1)
            clock.return_value = 1
            pointer.tick()
            self.assertEqual(pointer.opacity, MIN_OPACITY)
            image = pointer.grab().toImage()
            ink = (HOTSPOT + QPoint(4, 10)) * image.devicePixelRatio()
            self.assertGreater(image.pixelColor(ink).alpha(), 128)
            self.position = QPoint(500, 800)
            clock.return_value = 1.07
            pointer.tick()
            self.assertTrue(MIN_OPACITY < pointer.opacity < 1)
            clock.return_value = 2
            pointer.tick()
            self.assertEqual(pointer.opacity, 1)
            pointer.hide()
            self.assertFalse(pointer.timer.isActive())
        self.assertFalse(self.moves)

    def test_overlay_stays_visible_for_task_then_stops_its_timer(self):
        overlay = Pointer()
        overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.guard.overlay = overlay
        self.addCleanup(self.guard.end)
        screen = Mock()
        screen.geometry.return_value = self.screen
        self.assertIs(self.guard.begin(screen), overlay)
        self.assertTrue(self.guard.active)
        self.assertTrue(overlay.isVisible())
        initial = self.guard.state.position
        self.assertIs(self.guard.begin(screen), overlay)
        self.guard.hide()
        overlay.hide()
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay.timer.isActive())
        self.guard.end()
        self.guard.end()
        self.assertFalse(overlay.isVisible())
        self.assertFalse(overlay.timer.isActive())
        self.assertFalse(self.guard.active)
        self.assertEqual(self.guard.state.position, initial)
        self.assertFalse(self.moves)

    def test_independent_display_positions_and_center_avoidance(self):
        self.position = self.screen.center()
        initial = self.guard.show(self.screen)
        self.assertNotEqual(initial, self.position)
        self.assertTrue(self.screen.contains(initial))
        saved = QPoint(-120, 240)
        self.guard.move(saved)
        other = QRect(100, 100, 600, 400)
        self.assertEqual(self.guard.show(other), other.center())
        self.assertEqual(self.guard.show(self.screen), saved)
        self.assertFalse(self.moves)

    async def test_direct_click_and_scroll_use_real_target_on_negative_display(self):
        await self.execute(Proposal("click", "test", point=(800, 600)))
        self.assertEqual(self.events, [("click", ("left", 1), QPoint(-201, 479))])
        self.assertEqual(self.moves, [QPoint(-201, 479), QPoint(-940, 100)])
        animated = [call.args[0].x() for call in self.overlay.show_at.call_args_list]
        self.assertGreater(len(animated), 4)
        self.assertEqual(animated, sorted(animated))
        await self.execute(Proposal("scroll", "test", point=(1000, 1000), steps=-3))
        self.assertEqual(self.events[-1], ("scroll", (0, -3), self.screen.bottomRight()))
        self.assertEqual(self.position, QPoint(-940, 100))
        self.assertEqual(self.guard.state.last_scroll, (0, -3))
        self.guard.hide()
        self.overlay.hide.assert_called_once()

    async def test_virtual_position_survives_user_motion_and_separate_workflows(self):
        await self.script("move_to(500,500)")
        self.guard.hide()
        self.guard = desktop.PointerGuard(self.guard.state)
        self.position = QPoint(75, 200)
        await self.script("move_by(100,50)")
        self.assertFalse(self.moves)
        self.assertEqual(self.guard.state.position, QPoint(-400, 440))
        await self.script("click('left')")
        self.assertEqual(self.events, [("click", ("left", 1), QPoint(-400, 440))])
        self.assertEqual(self.position, QPoint(75, 200))
        self.assertEqual(self.guard.state.last_button, "left")

    async def test_windows_desktop_allows_visible_target_and_skips_obsolete_focus(self):
        with patch.object(sys, "platform", "win32"):
            await self.execute(Proposal("click", "target", point=(500, 500)))
            self.assertEqual(self.events, [("click", ("left", 1), QPoint(-500, 400))])
            self.focus.return_value = 24
            with self.assertRaises(UserError):
                await self.execute(Proposal("click", "old", point=(100, 100)))
            self.assertEqual(len(self.events), 1)

    async def test_script_mouse_buttons_relative_movement_and_drag(self):
        result = await self.script(
            "move_to(500,500)\nmove_by(100,-50)\ndouble_click('right')\n"
            "mouse_down('middle')\nmouse_up('middle')\nscroll(2,-1)\ndrag_to(0,0,0.2)"
        )
        self.assertEqual(result, (7, False))
        point = QPoint(-400, 360)
        self.assertEqual(
            self.events,
            [
                ("click", ("right", 2), point),
                ("press", ("middle",), point),
                ("release", ("middle",), point),
                ("scroll", (2, -1), point),
                ("press", ("left",), point),
                ("release", ("left",), self.screen.topLeft()),
            ],
        )
        self.assertIsNone(self.guard.held_focus)
        self.assertEqual(self.position, QPoint(-940, 100))
        self.assertFalse(self.guard.state.held)

    async def test_takeover_during_borrow_never_warps_back_or_clicks(self):
        async def takeover(_):
            if self.moves:
                self.position = QPoint(-220, 230)

        self.pace.delay = takeover
        with self.assertRaisesRegex(UserError, "交还鼠标"):
            await self.script("drag_to(500,500,1)")
        self.assertEqual(len(self.moves), 1)
        self.assertEqual(self.position, QPoint(-220, 230))
        self.assertEqual([event[0] for event in self.events], ["press", "release"])
        self.assertFalse(self.guard.state.held)

    async def test_click_failure_restores_pointer_and_releases_button(self):
        self.mouse.click.side_effect = RuntimeError("failed")
        with self.assertRaisesRegex(RuntimeError, "failed"):
            await self.execute(Proposal("click", "test", point=(500, 500)))
        self.assertEqual(self.position, QPoint(-940, 100))
        self.mouse.release.assert_called_once_with("left")

    async def test_user_motion_during_click_blocks_the_next_borrow(self):
        def manual_move(*args):
            self.position = QPoint(-812, 702)

        self.mouse.click.side_effect = manual_move
        with self.assertRaisesRegex(UserError, "交还鼠标"):
            await self.script("move_to(500,500)\nclick('left')\nclick('left')")
        self.assertEqual(self.mouse.click.call_count, 1)
        self.assertEqual(self.position, QPoint(-812, 702))

    async def test_focus_loss_during_drag_releases_button_immediately(self):
        async def switch(_):
            self.focus.return_value = 99

        self.pace.delay = switch
        with self.assertRaisesRegex(UserError, "焦点已改变"):
            await self.script("drag_to(500,500,2)")
        self.assertEqual([event[0] for event in self.events], ["press", "release"])
        self.assertEqual(self.position, QPoint(-940, 100))
        self.assertIsNone(self.guard.held_focus)

    async def test_escape_releases_held_button_even_during_drag(self):
        started = asyncio.Event()

        async def pause(_):
            started.set()
            await asyncio.Event().wait()

        self.pace.delay = pause
        task = asyncio.create_task(self.script("drag_to(500,500,2)"))
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(self.guard.state.held, {"left"})
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.mouse.release.assert_called_once_with("left")
        self.assertIsNone(self.guard.held_focus)
        self.assertEqual(self.position, QPoint(-940, 100))
        self.assertFalse(self.guard.state.held)

    async def test_clamped_cursor_cannot_click_at_the_wrong_location(self):
        self.cursor.setPos.side_effect = None
        with self.assertRaises(UserError):
            await self.execute(Proposal("click", "test", point=(800, 600)))
        self.assertFalse(self.events)

    async def test_relative_move_cannot_leave_selected_screen(self):
        with self.assertRaisesRegex(UserError, "超出目标屏幕"):
            await self.script("move_by(-900,0)")
        self.assertFalse(self.events)
        self.assertFalse(self.moves)
