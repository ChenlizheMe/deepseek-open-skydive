"""Deterministic input timing and feedback on synthetic surfaces only."""

import sys
import unittest
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from PySide6.QtCore import QPoint, QRect

from skydive import desktop, motion, window_target
from skydive.agent import UserError
from skydive.browser import Browser
from skydive.control import Pace


class MotionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0.0
        self.enterContext(patch.object(motion, "monotonic", lambda: self.now))
        self.pace = Pace()
        self.pace.delay = self.advance
        self.bounds = QRect(-1000, 100, 1001, 801)

    async def advance(self, duration):
        self.now += duration / self.pace.speed

    async def test_dispatch_cost_is_inside_frame_budget_and_no_duplicate_endpoint(self):
        samples = []
        async for t in motion.motion_steps(self.pace, 0.1):
            samples.append((self.now, t))
            self.now += 0.004
        self.assertEqual(len(samples), 10)
        self.assertAlmostEqual(samples[-1][0], 0.1)
        self.assertEqual(samples[-1][1], 1.0)
        self.assertTrue(all(a[1] < b[1] for a, b in pairwise(samples)))

    async def test_stall_does_not_teleport_and_speed_changes_take_effect_in_flight(self):
        values = []
        async for t in motion.motion_steps(self.pace, 0.30):
            values.append(t)
            if len(values) == 2:
                self.now += 10
                self.pace.speed = 2.0
        self.assertLess(values[2], 0.1)
        self.assertEqual(values[-1], 1.0)
        self.assertGreater(len(values), 10)
        self.assertLess(len(values), 20)

    def desktop_input(self):
        self.cursor = self.enterContext(patch.object(desktop, "QCursor"))
        self.cursor.pos.return_value = QPoint(-953, 205)
        self.cursor.setPos.side_effect = lambda point: setattr(
            self.cursor.pos, "return_value", point
        )
        self.enterContext(patch.object(desktop, "foreground", return_value=77))
        self.overlay = self.enterContext(patch.object(desktop, "Pointer")).return_value
        buttons = SimpleNamespace(left="L", right="R", middle="M")
        fake = SimpleNamespace(mouse=SimpleNamespace(Button=buttons))
        self.enterContext(patch.dict(sys.modules, {"pynput": fake}))
        frame = desktop.Frame(self.bounds, None, None)
        inputs = desktop.DesktopInput(frame, 77, self.pace, desktop.PointerGuard())
        inputs.mouse = Mock()
        return inputs

    async def test_fast_script_still_interpolates_and_reports_only_completed_events(self):
        inputs = self.desktop_input()
        inputs.guard.fast = True
        self.pace.speed = 4
        await inputs.dispatch("move_to", 1000, 1000)
        points = [event.args[0] for event in self.overlay.show_at.call_args_list]
        self.assertGreater(len({p.x() for p in points}), 4)
        self.assertEqual(points[-1], self.bounds.bottomRight())
        self.assertLess(self.now, 0.1)
        self.cursor.setPos.assert_not_called()
        self.overlay.feedback.assert_not_called()

        await inputs.dispatch("double_click", "right")
        await inputs.dispatch("scroll", -1, 2)
        await inputs.dispatch("drag_to", 0, 0, 0.4)
        self.assertEqual(inputs.guard.state.position, self.bounds.topLeft())
        self.assertEqual(
            self.overlay.feedback.call_args_list,
            [
                call("double_click", "right"),
                call("scroll", -1, 2),
                call("mouse_down", "left"),
                call("mouse_up", "left"),
            ],
        )
        self.overlay.feedback.reset_mock()
        inputs.mouse.click.side_effect = OSError("rejected")
        with self.assertRaises(OSError):
            await inputs.dispatch("click", "left")
        inputs.release_all()
        self.overlay.feedback.assert_not_called()

    async def test_browser_overlay_matches_page_and_spares_failed_scroll(self):
        browser = Browser(headless=True)
        browser.page = Mock()
        browser.page.is_closed.return_value = False
        browser.page.viewport_size = {"width": 1001, "height": 801}
        browser.page.mouse = AsyncMock()
        browser.overlay = Mock()
        browser.rect = self.bounds
        browser.pace = self.pace
        await browser.dispatch("move_by", -250, 375)
        self.assertEqual(browser.position, (250, 875))
        browser.page.mouse.move.assert_awaited_with(250, 700)
        browser.overlay.show_at.assert_called_with(QPoint(-750, 800))
        await browser.dispatch("click", "middle")
        await browser.dispatch("scroll", 1, -3)
        browser.page.mouse.wheel.assert_awaited_with(100, 300)
        browser.page.mouse.wheel.side_effect = UserError("closed")
        with self.assertRaises(UserError):
            await browser.dispatch("scroll", 0, 3)
        self.assertEqual(
            browser.overlay.feedback.call_args_list,
            [call("click", "middle"), call("scroll", 1, -3)],
        )

    async def test_window_feedback_requires_visible_successful_target(self):
        self.enterContext(patch.object(window_target.WindowTarget, "refresh_geometry"))
        self.enterContext(patch.object(window_target, "_logical", lambda point: point))
        visible = self.enterContext(
            patch.object(window_target.window_capture, "visible_at", return_value=True)
        )
        inputs = Mock(hwnd=99, pid=42, thread=7, held=set())
        bound = window_target.WindowTarget(inputs, desktop.PointerState())
        bound.native = bound.bounds = self.bounds
        bound.overlay = Mock()
        await bound.dispatch(self.pace, "move_to", 250, 875)
        self.assertGreater(inputs.dispatch.call_count, 4)
        bound.overlay.show_at.assert_called_with(QPoint(-750, 800))
        inputs.dispatch.assert_called_with("move", point=(250, 700))
        await bound.dispatch(self.pace, "click", "left")
        visible.return_value = False
        await bound.dispatch(self.pace, "scroll", 0, 3)
        bound.overlay.hide.assert_called_once()
        visible.return_value = True
        inputs.dispatch.side_effect = UserError("closed")
        with self.assertRaises(UserError):
            await bound.dispatch(self.pace, "double_click", "left")
        bound.overlay.feedback.assert_called_once_with("click", "left")
