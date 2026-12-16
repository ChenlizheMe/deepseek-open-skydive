"""Only synthetic monitors, cursor state, and input controllers."""

import asyncio
import json
import sys
import unittest
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage

from skydive import desktop
from skydive.agent import Proposal, UserError, parse_proposal
from skydive.control import Pace


def _display(bounds, ratio=1.0):
    screen = Mock()
    screen.geometry.return_value = bounds
    screen.devicePixelRatio.return_value = ratio
    return screen


class ScreenInputTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.position = QPoint(20, 120)
        self.moves = []
        cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.enterContext(patch("skydive.pointer.QCursor", cursor))
        cursor.pos.side_effect = lambda: QPoint(self.position)
        cursor.setPos.side_effect = self.record_motion
        self.cursor = cursor
        self.overlay = self.enterContext(patch.object(desktop, "Pointer")).return_value
        self.focus = self.enterContext(patch.object(desktop, "foreground", return_value=7))
        self.gui = self.enterContext(patch.object(desktop, "QGuiApplication"))
        self.enterContext(patch.object(desktop.sys, "platform", "win32"))
        self.bounds = QRect(0, 0, 1200, 800)
        self.screen = _display(self.bounds, ratio=1.5)
        self.gui.screens.return_value = [self.screen]
        self.frame = desktop.Frame(self.bounds, self.screen, None)
        self.pace = Pace()
        self.pace.delay = self.delay
        self.guard = desktop.PointerGuard()
        self.mouse = Mock()
        native = SimpleNamespace(
            mouse=SimpleNamespace(Controller=lambda: self.mouse, Button=SimpleNamespace(left="L")),
            keyboard=Mock(),
        )
        self.enterContext(patch.dict(sys.modules, {"pynput": native}))

    def record_motion(self, point):
        self.position = QPoint(point)
        self.moves.append(self.position)

    async def delay(self, duration):
        await asyncio.sleep(0)

    async def place(self, point, physical=True):
        return await desktop.move_pointer(
            self.frame, 7, point, self.pace, self.guard, physical=physical
        )

    async def test_default_is_only_virtual_and_keeps_position(self):
        async def user_gesture(_):
            self.position = QPoint(117, 39)

        self.pace.delay = user_gesture
        result = await desktop.move_pointer(self.frame, 7, (800, 600), self.pace, self.guard)
        self.assertEqual(result, QPoint(959, 479))
        self.assertEqual(self.guard.state.position, result)
        self.assertEqual(self.guard.state.last_action, "move_to")
        self.assertEqual(self.position, QPoint(117, 39))
        self.overlay.show_at.assert_called_with(result)
        self.assertFalse(self.moves)
        self.guard.hide()
        next_guard = desktop.PointerGuard(self.guard.state)
        self.assertEqual(next_guard.show(self.bounds), result)

    async def test_explicit_system_move_stays_at_target_and_is_smooth(self):
        initial = QPoint(self.position)
        virtual = await self.place((0, 1000), physical=False)
        self.guard.fast = True
        result = await self.place((1000, 1000))
        self.assertEqual(self.position, self.bounds.bottomRight())
        self.assertEqual(self.position, result)
        self.assertEqual(self.guard.state.position, virtual)
        self.assertIsNone(self.guard.original)
        self.assertIsNone(self.guard.expected)
        self.assertFalse(self.pace.desktop)
        self.assertFalse(self.mouse.mock_calls)
        self.assertGreater(len(self.moves), 10)
        positions = [initial, *self.moves]
        steps = [(b - a).manhattanLength() for a, b in pairwise(positions)]
        self.assertLess(steps[0], max(steps))
        self.assertLess(steps[-1], max(steps))
        self.assertEqual([p.x() for p in positions], sorted(p.x() for p in positions))
        self.guard.restore()
        self.assertEqual(self.position, result)

    async def test_click_after_explicit_placement_returns_to_new_origin(self):
        result = await self.place((350, 600))
        self.moves.clear()
        await desktop.execute(
            Proposal("click", "test", point=(1000, 0)),
            self.frame,
            7,
            None,
            self.pace,
            self.guard,
        )
        self.mouse.click.assert_called_once_with("L", 1)
        self.assertEqual(self.moves, [self.bounds.topRight(), result])
        self.assertEqual(self.position, result)

    async def test_relative_moves_span_first_to_last_pixel_on_a_negative_origin_screen(self):
        bounds = QRect(-3840, -400, 1920, 1080)
        frame = desktop.Frame(bounds, _display(bounds, 2), None)
        inputs = desktop.DesktopInput(frame, 7, self.pace, self.guard)
        await inputs.dispatch("move_to", 0, 0)
        await inputs.dispatch("move_by", 1000, 1000)
        self.assertEqual(self.guard.state.position, bounds.bottomRight())
        await inputs.dispatch("click", "left")
        self.assertEqual(self.moves, [bounds.bottomRight(), QPoint(20, 120)])
        await inputs.dispatch("move_by", -1000, -1000)
        self.assertEqual(self.guard.state.position, bounds.topLeft())
        with self.assertRaisesRegex(UserError, "超出目标屏幕"):
            await inputs.dispatch("move_by", -50, 0)
        await inputs.dispatch("move_to", 500, 500)
        await inputs.dispatch("move_by", 500, 500)
        self.assertEqual(self.guard.state.position, bounds.bottomRight())

    async def test_successful_click_may_change_focus_but_next_input_rechecks_it(self):
        self.mouse.click.side_effect = lambda *_: setattr(self.focus, "return_value", 8)
        original = self.position
        proposal = Proposal("click", "test", point=(500, 500))
        await desktop.execute(proposal, self.frame, 7, None, self.pace, self.guard)
        self.mouse.click.assert_called_once()
        self.assertEqual(self.position, original)
        with self.assertRaisesRegex(UserError, "焦点"):
            await desktop.execute(proposal, self.frame, 7, None, self.pace, self.guard)
        self.mouse.click.assert_called_once()

    def test_unrelated_desktop_refresh_allows_only_an_unchanged_local_target(self):
        base = QImage(512, 256, QImage.Format.Format_RGB32)
        base.fill(0xFFFFFFFF)
        frame = desktop.Frame(base.rect(), self.screen, base)
        refreshed = base.copy()
        for x in range(120):
            for y in range(256):
                refreshed.setPixel(x, y, 0xFF000000)
        other = desktop.Frame(base.rect(), self.screen, refreshed)
        self.assertFalse(frame.changed(other, (850, 500)))
        self.assertTrue(frame.changed(other, (100, 500)))
        self.assertTrue(frame.changed(other, None))
        refreshed.fill(0xFF000000)
        self.assertTrue(frame.changed(other, (850, 500)))

    async def test_intervention_keeps_user_position_and_prevents_another_warp(self):
        manual = QPoint(651, 218)

        async def user_gesture(_):
            if len(self.moves) == 3:
                self.position = QPoint(manual)

        self.pace.delay = user_gesture
        with self.assertRaisesRegex(UserError, "交还鼠标"):
            await self.place((960, 800))
        self.guard.restore()
        self.assertTrue(self.guard.interrupted)
        self.assertEqual(len(self.moves), 3)
        self.assertEqual(self.position, manual)
        self.assertIsNone(self.guard.original)
        self.assertIsNone(self.guard.expected)
        self.assertFalse(self.pace.desktop)

    async def test_focus_change_stops_at_last_valid_position(self):
        async def change_focus(_):
            if self.moves:
                self.focus.return_value = 88

        self.pace.delay = change_focus
        with self.assertRaisesRegex(UserError, "焦点"):
            await self.place((700, 200))
        self.assertEqual(len(self.moves), 1)
        self.assertEqual(self.position, self.moves[-1])
        self.assertIsNone(self.guard.original)

    async def test_cancel_does_not_jump_or_leave_guard_active(self):
        ready = asyncio.Event()

        async def pause(_):
            if self.moves:
                ready.set()
                await asyncio.Event().wait()

        self.pace.delay = pause
        task = asyncio.create_task(self.place((800, 500)))
        await asyncio.wait_for(ready.wait(), 1)
        self.assertTrue(self.pace.desktop)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(self.moves), 1)
        self.assertEqual(self.position, self.moves[-1])
        self.assertIsNone(self.guard.original)
        self.assertIsNone(self.guard.expected)
        self.assertFalse(self.pace.desktop)

    async def test_invalid_clipped_busy_or_disconnected_target_cannot_move_cursor(self):
        with self.assertRaises(TypeError):
            await self.place((800, 400), physical="false")
        for point in ((-1, 0), (1001, 0), (False, 10), (100,), ("5", 0), None):
            with self.subTest(point), self.assertRaises(UserError):
                await self.place(point)
        self.guard.state.held.add("left")
        with self.assertRaises(UserError):
            await self.place((300, 500), physical=False)
        self.guard.state.held.clear()
        self.guard.validate_point = Mock(side_effect=UserError("blocked"))
        with self.assertRaisesRegex(UserError, "blocked"):
            await self.place((300, 500))
        self.guard.validate_point.assert_called_once_with(desktop.locate(self.bounds, (300, 500)))
        self.guard.validate_point = None
        self.gui.screens.return_value = []
        with self.assertRaisesRegex(UserError, "断开"):
            await self.place((300, 500))
        self.assertFalse(self.moves)
        self.assertFalse(self.mouse.mock_calls)

    async def test_display_change_during_motion_stops_before_warp(self):
        async def unplug(_):
            if self.moves:
                self.gui.screens.return_value = []

        self.pace.delay = unplug
        with self.assertRaisesRegex(UserError, "布局"):
            await self.place((1000, 1000))
        self.assertEqual(len(self.moves), 1)
        self.assertEqual(self.position, self.moves[-1])
        self.assertIsNone(self.guard.original)

    async def test_even_max_speed_uses_multiple_frames(self):
        self.pace.speed = 8
        self.pace.desktop = True
        await self.place((180, 120))
        self.assertGreater(len(self.moves), 4)
        self.assertTrue(self.pace.desktop)

    async def test_mixed_dpi_crossing_skips_logical_gap_and_preserves_native_pixels(self):
        # On Windows a 200% screen left of the primary ends at logical -901,
        # while its last native pixel is -1. Qt has no screen at -900..-1.
        bounds = QRect(-1800, -100, 900, 600)
        left = _display(bounds, 2)
        self.gui.screens.return_value = [self.screen, left]
        image = QImage(1800, 1200, QImage.Format.Format_RGB32)
        image.fill(0xFF111122)
        image.setDevicePixelRatio(2)
        pixmap = left.grabWindow.return_value
        pixmap.isNull.return_value = False
        pixmap.toImage.return_value = image
        self.frame = desktop.capture(left)
        left.grabWindow.assert_called_once_with(0)
        self.assertEqual(self.frame.image.width(), 1800)
        self.assertEqual(self.frame.image.devicePixelRatio(), 1)
        self.assertEqual(self.frame.bounds, bounds)
        self.position = QPoint(550, 80)
        result = await self.place((250, 600))
        self.assertEqual(result, QPoint(-1575, 259))
        self.assertEqual(self.position, result)
        self.assertTrue(all(p.x() >= 0 or bounds.contains(p) for p in self.moves))
        self.assertTrue(any(p.x() >= 0 for p in self.moves))
        self.assertFalse(self.mouse.mock_calls)

    async def test_physical_takeover_during_click_glide_aborts_before_borrowing(self):
        manual = QPoint(412, 318)

        async def user_moves_during_glide(_):
            self.position = QPoint(manual)

        self.pace.delay = user_moves_during_glide
        with self.assertRaisesRegex(UserError, "交还鼠标"):
            await desktop.execute(
                Proposal("click", "test", point=(800, 600)),
                self.frame,
                7,
                None,
                self.pace,
                self.guard,
            )
        self.assertTrue(self.guard.interrupted)
        self.assertFalse(self.moves)
        self.mouse.click.assert_not_called()
        self.assertEqual(self.position, manual)

    async def test_hover_parks_cursor_at_target_for_subsequent_capture(self):
        await desktop.execute(
            Proposal("hover", "展开菜单", point=(500, 250)),
            self.frame,
            7,
            None,
            self.pace,
            self.guard,
        )
        expected = desktop.locate(self.bounds, (500, 250))
        self.assertEqual(self.position, expected)
        self.assertIsNone(self.guard.original)
        self.assertIsNone(self.guard.expected)
        self.assertFalse(self.guard.interrupted)

    async def test_unified_type_clicks_focus_types_multiline_and_submits_enter(self):
        events = []
        self.mouse.click.side_effect = lambda btn, count: events.append(("click", btn, count))
        kb = MagicMock()
        sys.modules["pynput"].keyboard = kb
        kb.Key = SimpleNamespace(enter="ENTER", shift="SHIFT", tab="TAB")
        controller = kb.Controller.return_value
        controller.tap.side_effect = lambda key: events.append(("tap", key))
        with patch.object(
            desktop, "unicode_text", side_effect=lambda s: events.append(("text", s))
        ):
            await desktop.execute(
                Proposal(
                    "type",
                    "搜索",
                    point=(500, 100),
                    text="第一行\n第二行",
                    submit=True,
                ),
                self.frame,
                7,
                None,
                self.pace,
                self.guard,
            )
        self.assertEqual(
            events,
            [
                ("click", "L", 1),
                ("text", "第一行"),
                ("tap", "ENTER"),
                ("text", "第二行"),
                ("tap", "ENTER"),
            ],
        )
        self.assertEqual(self.position, QPoint(20, 120))

    async def test_post_click_focus_settlement_exits_early_once_caret_appears(self):
        tokens = iter(
            [
                (7, 100, 0, False),  # before click
                (7, 100, 0, False),  # poll 1 (15ms): not settled yet
                (7, 205, 205, True),  # poll 2 (30ms): caret active -> exit immediately!
            ]
        )
        delays = []

        async def record_delay(d):
            delays.append(round(d, 3))

        self.pace.delay = record_delay
        inputs = desktop.DesktopInput(self.frame, 7, self.pace, self.guard)
        with patch.object(desktop, "_focus_token", side_effect=lambda _: next(tokens)):
            before = desktop._focus_token(7)
            await desktop._settle_focus_after_click(inputs, before)
        self.assertEqual(delays, [0.015, 0.015])

    async def test_cancel_mid_drag_releases_held_button_and_restores_cursor(self):
        events = []
        mouse = Mock()
        mouse.Button = SimpleNamespace(left="L", right="R", middle="M")
        controller = mouse.Controller.return_value
        controller.press.side_effect = lambda b: events.append(("down", b))
        controller.release.side_effect = lambda b: events.append(("up", b))

        async def cancel_during_drag(duration):
            if self.guard.state.held:
                raise asyncio.CancelledError

        self.pace.delay = cancel_during_drag
        drag_prog = parse_proposal(
            json.dumps(
                {
                    "action": "drag",
                    "x": 200,
                    "y": 200,
                    "to_x": 800,
                    "to_y": 600,
                    "message": "拖拽日程",
                }
            ),
            desktop_keys=True,
        )
        with (
            patch.dict(sys.modules, {"pynput": SimpleNamespace(mouse=mouse)}),
            patch.object(desktop, "foreground", return_value=7),
            self.assertRaises(asyncio.CancelledError),
        ):
            await desktop.execute(drag_prog, self.frame, 7, None, self.pace, self.guard)
        self.assertEqual(events, [("down", "L"), ("up", "L")])
        self.assertEqual(self.guard.state.held, set())
        self.assertIsNone(self.guard.held_focus)
        self.assertIsNone(self.guard.original)
        self.assertEqual(self.position, QPoint(20, 120))

    def test_dynamic_browser_helper_and_custom_pace_speed_steps(self):
        with patch.object(
            desktop.navigation, "is_browser", lambda name: name == "Brave", create=True
        ):
            self.assertTrue(desktop._is_browser_app("Brave"))
            self.assertFalse(desktop._is_browser_app("记事本"))
        pace = Pace(speed=1.8)
        self.assertIn("×", pace.change("faster"))
        self.assertIn("×", pace.change("slower"))
