import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from PySide6.QtWidgets import QApplication

from skydive.agent import Proposal, UserError, parse_proposal, public_url
from skydive.browser import Browser
from skydive.desktop import HOTKEYS, Chord
from skydive.scripts import Program, ScriptError
from skydive.session import Session
from skydive.workflow import Workflow


class ControlTests(unittest.TestCase):
    def test_repeat_and_release_order(self):
        self.assertEqual(HOTKEYS[0], "Alt+Q")
        for released in ("Alt", "Q"):
            output = []
            chord = Chord()
            for key, down in [
                ("Alt", True),
                ("Q", True),
                ("Q", True),
                (released, False),
                ("Q", False),
                ("Alt", False),
            ]:
                chord.accept(
                    key,
                    down,
                    HOTKEYS[0],
                    True,
                    False,
                    False,
                    lambda *edge, out=output: out.append(edge),
                )
            self.assertEqual(output, [("talk", True), ("talk", False)])

    def test_paused_and_changed_chord(self):
        output = Mock()
        chord = Chord()
        chord.accept("F8", True, "F8", False, False, False, output)
        chord.accept("Q", True, "Ctrl+Space", True, False, False, output)
        output.assert_not_called()
        for key in ("Ctrl", "Space"):
            chord.accept(key, True, "Ctrl+Space", True, False, False, output)
        output.assert_called_once_with("talk", True)

    def test_excess_capability_rejected_before_execution(self):
        for source in [
            "import os",
            "click('left')\nunknown()",
            "open('test')",
            "sleep(0)",
            "while True:\n    pass",
            "press('enter')",
            "scroll(9999,0)",
            "click.__call__('left')",
            "move_to(-1, 3)",
            "for x in range(5000):\n    press('up')",
            "for i in range(2):\n    print(i)",
            "mouse_down('other')",
        ]:
            with self.subTest(source=source), self.assertRaises(ScriptError):
                Program.parse(source, 10)
        for seconds in (-1, 0, True, 301):
            with self.assertRaises(UserError):
                parse_proposal(
                    json.dumps(
                        {
                            "action": "script",
                            "seconds": seconds,
                            "code": "press('up')",
                            "message": "导航",
                        }
                    )
                )

    def test_url_and_script_approval(self):
        for url in [
            "file:///x",
            "https://127.0.0.1",
            "https://host.local",
            "http://example.org",
            "https://user@domain.test",
            "https://example.org/?arg=1",
        ]:
            self.assertFalse(public_url(url))
        self.assertTrue(public_url("https://example.org/docs/index.html"))
        self.assertFalse(Program.parse("press('space')", 2).navigation_only)
        self.assertFalse(Program.parse("while True:\n    click('right')", 3).navigation_only)
        self.assertTrue(Program.parse("for i in range(3):\n    press('pageup')", 3).navigation_only)


class ProgramTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_loop(self):
        program = Program.parse("for i in range(2):\n    press('down')\n    sleep(0.04)", 3)
        dispatch = AsyncMock()
        count, expired = await program.run(dispatch, Mock())
        self.assertEqual(count, 2)
        self.assertFalse(expired)
        self.assertEqual(dispatch.await_count, 2)
        dispatch.assert_called_with("press", "down")

    async def test_time_limit(self):
        program = Program.parse("while True:\n    sleep(10)", 1)
        self.assertEqual(await asyncio.wait_for(program.run(AsyncMock(), Mock()), 1.8), (0, True))

    async def test_interrupt_releases_held_button(self):
        browser = Browser(headless=True)
        browser.page = Mock()
        browser.page.is_closed.return_value = False
        browser.page.viewport_size = {"width": 1120, "height": 800}
        browser.page.mouse = AsyncMock()
        source = "mouse_down('left')\nsleep(5)\nmouse_up('left')"
        proposal = Proposal("script", "拖动", program=Program.parse(source, 8))
        job = asyncio.create_task(browser.execute(proposal, Mock()))
        await asyncio.sleep(0.1)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        browser.page.mouse.up.assert_awaited_once_with(button="left")
        self.assertFalse(browser.held)

    async def test_browser_observation_loop(self):
        browser = Browser(headless=True)
        app = QApplication.instance() or QApplication([])
        browser.page = Mock(url="https://example.org")
        browser.page.is_closed.return_value = False
        browser.open = AsyncMock()
        browser.capture = AsyncMock(side_effect=[b"before", b"after"])
        browser.execute = AsyncMock()
        agent = Mock()
        agent.plan = AsyncMock(
            side_effect=[
                Proposal(
                    "script", "翻页", program=Program.parse("press('pagedown')", 1), observe=True
                ),
                Proposal("done", "完成"),
            ]
        )
        review = AsyncMock()
        session = Session(Mock(), None)
        session.browser = browser
        session._approve = review
        result, _ = await Workflow(session, app.primaryScreen(), None, "翻页", agent).steps()
        self.assertEqual(result, "完成")
        self.assertEqual(agent.plan.await_args.args[1], b"after")
        review.assert_not_awaited()
        self.assertEqual(browser.execute.await_count, 1)
