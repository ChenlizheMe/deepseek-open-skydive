"""All-mode execution and user-controlled review, using only synthetic input."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from skydive import live_python
from skydive.agent import Proposal, UserError, parse_proposal
from skydive.browser import Browser
from skydive.computation import run_python
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.workflow import Workflow


def computation(source, seconds=5):
    return parse_proposal(
        json.dumps({"action": "python", "code": source, "seconds": seconds, "message": "计算"})
    )


class AccessTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = Mock()
        self.screen.geometry.return_value = QRect(0, 0, 1280, 800)
        gui = self.enterContext(patch("skydive.workflow.QGuiApplication"))
        gui.screens.return_value = [self.screen]
        self.enterContext(patch("skydive.desktop.Pointer"))
        self.session = Session(Mock(), None)
        self.session._approve = AsyncMock()
        self.enterContext(patch("skydive.desktop.foreground", return_value=33))
        self.flow = Workflow(self.session, self.screen, 33, "求和", Mock())
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(live_python, "data_dir", return_value=root))
        self.python = self.enterContext(
            patch.object(live_python, "ensure_python", return_value=Path(sys.executable))
        )

    async def test_model_python_uses_a_real_child_with_no_prompts(self):
        # Exercise the duration clamp independently of the installation default.
        self.session.configure(Preferences(script_seconds=60))
        flow = Workflow(self.session, self.screen, 33, "求和", Mock())
        proposal = flow.restrict(computation("import math\nprint(math.factorial(10))", 300))
        self.assertEqual(proposal.seconds, 60)
        self.assertNotIn("factorial", str(proposal.record()))
        outcome = await flow.perform(proposal, None)
        self.assertEqual(outcome, "3628800")
        self.assertTrue(self.session.local_result)
        self.session._approve.assert_not_awaited()
        self.python.assert_awaited_once()

    async def test_disabled_permission_blocks_code_even_outside_the_workflow(self):
        self.session.configure(Preferences(all_access=False))
        flow = Workflow(self.session, self.screen, 33, "求和", Mock())
        proposal = computation("print(2 + 3)")
        with self.assertRaises(UserError):
            flow.restrict(proposal)
        with self.assertRaises(UserError):
            await run_python(proposal, self.session, self.screen)
        self.python.assert_not_awaited()
        await flow.review(Proposal("click", "点击", (30, 40)), None)
        self.session._approve.assert_awaited_once()

    async def test_invalid_or_expired_model_program(self):
        for src, limit in (
            ("", 1),
            ("!broken", 1),
            ("pass", True),
            ("pass", 350),
            ("x" * 6001, 10),
        ):
            with self.subTest(limit=limit), self.assertRaises(UserError):
                computation(src, limit)
        with self.assertRaisesRegex(UserError, "超时"):
            await self.flow.perform(computation("import time\ntime.sleep(15)", 1), None)

    async def test_attention_only_during_viewing(self):
        self.session.attention = Mock()
        self.flow.viewing(self.screen)
        self.session.attention.show_on.assert_not_called()
        self.session.configure(Preferences(attention=True))
        flow = Workflow(self.session, self.screen, 33, "看画面", Mock())

        async def view():
            flow.viewing(self.screen)
            self.session.attention.show_on.assert_called_once_with(self.screen, motion=True)
            self.session.attention.clear.assert_not_called()
            raise UserError("interrupted")

        flow.steps = view
        with self.assertRaisesRegex(UserError, "interrupted"):
            await flow.run()
        self.session.attention.clear.assert_called_once()


class BrowserPointerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        browser = self.browser = Browser(headless=True)
        browser.page = Mock()
        browser.page.is_closed.return_value = False
        browser.page.viewport_size = {"width": 1001, "height": 801}
        browser.page.mouse = AsyncMock()
        browser.rect = QRect(-1001, 60, 1001, 801)
        browser.overlay = Mock()

    async def test_overlay_and_page_event_share_a_target_across_moves(self):
        browser = self.browser
        await browser.dispatch("move_to", 800, 250)
        self.assertGreater(browser.page.mouse.move.await_count, 3)
        await browser.dispatch("move_by", -100, 250)
        await browser.dispatch("click", "left")
        self.assertEqual(browser.position, (700, 500))
        browser.page.mouse.move.assert_awaited_with(700, 400)
        browser.page.mouse.down.assert_awaited_once_with(button="left", click_count=1)
        browser.overlay.show_at.assert_called_with(QPoint(-301, 460))
        self.assertFalse(browser.held)
        self.assertEqual(browser.last_button, "left")
        with patch("skydive.desktop.QCursor.setPos") as warp:
            await browser.dispatch("scroll", 1, -2)
            self.assertEqual(browser.last_scroll, (1, -2))
            warp.assert_not_called()

    async def test_drag_cancel_releases_at_last_visible_position(self):
        browser = self.browser
        job = asyncio.create_task(browser.dispatch("drag_to", 800, 250, 1))
        await asyncio.sleep(0.12)
        self.assertIn("left", browser.held)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.assertFalse(browser.held)
        self.assertNotEqual(browser.position, (800, 250))
        x, y = browser.position
        browser.page.mouse.move.assert_awaited_with(x, round(y * 0.8))
        browser.page.mouse.up.assert_awaited_once_with(button="left")
