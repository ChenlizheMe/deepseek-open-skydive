"""Single-key dispatch is tested with synthetic targets only."""

import json
import sys
import unittest
from string import ascii_lowercase, digits
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from skydive import desktop, window_input
from skydive.agent import UserError, parse_proposal
from skydive.browser import Browser
from skydive.control import Pace
from skydive.scripts import ALPHANUMERIC_KEYS, KEYS, Program, ScriptError
from tests.test_window_input import Windows

INVALID = (
    "",
    "A",
    "１",
    "ß",
    "!",
    " ",
    "\r",
    "ctrl",
    "shift",
    "alt",
    "ctrl+i",
    "enter",
    "cmd",
    "f1",
    1,
)


def proposal(key):
    return parse_proposal(json.dumps({"action": "key", "key": key, "message": "按键"}))


class ScriptKeyTests(unittest.TestCase):
    def test_ascii_letters_and_digits_are_non_navigation_actions(self):
        self.assertEqual(ALPHANUMERIC_KEYS, set(ascii_lowercase + digits))
        self.assertEqual(KEYS, set(window_input.KEYS))
        for key in ascii_lowercase + digits:
            with self.subTest(key=key):
                action = proposal(key)
                self.assertEqual(action.program.body[0].args, (key,))
                self.assertTrue(action.observe)
                self.assertFalse(action.program.navigation_only)
        program = Program.parse("for n in range(3):\n    press('left')\n    press('1')", 2)
        self.assertFalse(program.navigation_only)
        self.assertTrue(Program.parse("press('home')\nsleep(0.1)", 2).navigation_only)

    def test_invalid_keys_fail_validation_before_any_action(self):
        for key in INVALID:
            with self.subTest(key=key):
                with self.assertRaises(UserError):
                    proposal(key)
                with self.assertRaises(ScriptError):
                    Program.parse(f"click('left')\npress({key!r})", 2)
        for source in ("press('ctrl','a')", "press('a' + 'b')", "press('a', shift=True)"):
            with self.assertRaises(ScriptError):
                Program.parse(source, 2)


class BackgroundKeyTests(unittest.TestCase):
    def setUp(self):
        self.api = Windows()
        self.api.focus = 12
        self.enterContext(patch.object(window_input, "_user32", return_value=self.api))
        self.bound = window_input.WindowInput(10)

    def test_letter_and_digit_use_targeted_virtual_keys_without_extra_char_events(self):
        for key in ("i", "3"):
            self.bound.dispatch("press", key, point=(5, 5))
        flags = 1 | (7 << 16)
        self.assertEqual(
            self.api.messages,
            [
                (12, window_input.WM_KEYDOWN, ord("I"), flags),
                (12, window_input.WM_KEYUP, ord("I"), flags | (3 << 30)),
                (12, window_input.WM_KEYDOWN, ord("3"), flags),
                (12, window_input.WM_KEYUP, ord("3"), flags | (3 << 30)),
            ],
        )

    def test_password_readonly_and_foreign_controls_reject_alphanumeric_events(self):
        for kind in ("Edit", "RichEdit20W"):
            self.api.kind = kind
            for style in (0x20, 0x800):
                self.api.GetWindowLongW = Mock(return_value=style)
                for action in ("type", "press"):
                    with (
                        self.subTest(kind=kind, style=style, action=action),
                        self.assertRaises(UserError),
                    ):
                        self.bound.dispatch(action, "i", point=(5, 5))
        self.api.kind = "Canvas"
        self.api.pid[12] = 999
        with self.assertRaises(UserError):
            self.bound.dispatch("press", "1", point=(5, 5))
        self.assertEqual(self.api.messages, [])

    def test_direct_dispatch_rejects_unlisted_keys(self):
        for key in INVALID:
            with self.subTest(key=key), self.assertRaises(UserError):
                self.bound.dispatch("press", key, point=(5, 5))
        self.assertEqual(self.api.messages, [])


class ForegroundKeyTests(unittest.IsolatedAsyncioTestCase):
    async def test_browser_keeps_arrow_names_and_dispatches_literal_keys(self):
        browser = Browser(headless=True)
        keyboard = AsyncMock()
        browser.page = SimpleNamespace(is_closed=lambda: False, keyboard=keyboard)
        for key in ("up", "i", "8"):
            await browser.dispatch("press", key)
        self.assertEqual(keyboard.press.await_args_list, [call("ArrowUp"), call("i"), call("8")])
        keyboard.reset_mock()
        for key in INVALID:
            with self.subTest(key=key), self.assertRaises(UserError):
                await browser.dispatch("press", key)
        with self.assertRaises(UserError):
            await browser.dispatch("press", "i", "shift")
        keyboard.press.assert_not_awaited()
        keyboard.insert_text.assert_not_awaited()

    async def test_desktop_taps_only_the_validated_key_while_focus_matches(self):
        keyboard = Mock()
        fake = SimpleNamespace(keyboard=keyboard)
        target = desktop.DesktopInput(Mock(), 15, Pace(), Mock())
        with (
            patch.dict(sys.modules, {"pynput": fake}),
            patch.object(desktop, "foreground", return_value=15) as focus,
        ):
            await target.dispatch("press", "i")
            await target.dispatch("press", "0")
            await target.dispatch("press", "pageup")
            focus.return_value = 17
            with self.assertRaises(UserError):
                await target.dispatch("press", "b")
        self.assertEqual(
            keyboard.Controller.return_value.tap.call_args_list,
            [call("i"), call("0"), call(keyboard.Key.page_up)],
        )


class NativeHotkeyTests(unittest.TestCase):
    def test_ctrl_alt_q_emits_listen_without_triggering_alt_q_talk(self):
        events = []
        chord = desktop.Chord()
        emit = lambda action, down: events.append((action, down))
        for key, down in (
            ("Ctrl", True),
            ("Alt", True),
            ("Q", True),
            ("Q", True),
            ("Q", False),
            ("Alt", False),
            ("Ctrl", False),
        ):
            chord.accept(key, down, "Alt+Q", True, False, False, emit)
        self.assertEqual(events, [("listen", True)])
        self.assertIsNone(chord.pressed)

        events.clear()
        for key, down in (("Alt", True), ("Q", True), ("Q", False), ("Alt", False)):
            chord.accept(key, down, "Alt+Q", True, False, False, emit)
        self.assertEqual(events, [("talk", True), ("talk", False)])

    def test_esc_cancels_when_continuous_listening_is_active(self):
        captured = {}

        class FakeListener:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def suppress_event(self):
                captured["suppressed"] = True

        fake_kb = SimpleNamespace(
            Key=SimpleNamespace(
                alt_l="alt_l",
                alt_r="alt_r",
                ctrl_l="ctrl_l",
                ctrl_r="ctrl_r",
                shift_l="shift_l",
                shift_r="shift_r",
                f8="f8",
                f9="f9",
                esc="esc",
                space="space",
            ),
            Listener=FakeListener,
        )
        session = SimpleNamespace(
            shortcut="Alt+Q",
            paused=False,
            approval=None,
            task=None,
            dismiss=None,
            pending="",
            composing=False,
            local_running=False,
            continuous_listening=True,
            arm_voice=Mock(),
        )
        edges = []
        with patch.dict(sys.modules, {"pynput.keyboard": fake_kb}):
            keys = desktop.Keys(session)
        keys.edge.connect(lambda action, down, take: edges.append((action, down, take)))
        captured["on_press"]("esc")
        captured["on_release"]("esc")
        self.assertEqual(edges, [("stop", True, None)])

    def test_win32_uipi_stuck_modifiers_and_altgr_reconcile_cleanly(self):
        captured = {}

        class FakeListener:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def suppress_event(self):
                captured["suppressed"] = captured.get("suppressed", 0) + 1

        fake_kb = SimpleNamespace(
            Key=SimpleNamespace(
                alt_l="alt_l",
                alt_r="alt_r",
                ctrl_l="ctrl_l",
                ctrl_r="ctrl_r",
                shift_l="shift_l",
                shift_r="shift_r",
                f8="f8",
                f9="f9",
                esc="esc",
                space="space",
            ),
            Listener=FakeListener,
        )
        take = Mock()
        session = SimpleNamespace(
            shortcut="Alt+Q",
            paused=False,
            approval=None,
            task=None,
            dismiss=None,
            pending="",
            composing=False,
            local_running=False,
            continuous_listening=False,
            arm_voice=Mock(return_value=take),
        )
        edges = []
        with patch.dict(sys.modules, {"pynput.keyboard": fake_kb}):
            keys = desktop.Keys(session)
        keys.edge.connect(lambda action, down, t: edges.append((action, down)))
        wf = captured["win32_event_filter"]
        ev = lambda vk, flags=0: SimpleNamespace(vkCode=vk, flags=flags)

        # 1. Ctrl gets stuck across UIPI (WM_KEYUP lost); user later holds Alt and presses Q.
        wf(0x100, ev(0xA2))  # LCtrl down (stuck!)
        wf(0x104, ev(0xA4))  # LAlt down
        with patch.object(desktop, "_win32_held_modifiers", return_value={"Alt"}):
            wf(0x104, ev(0x51))  # Q down -> stale Ctrl pruned -> triggers Alt+Q talk!
        self.assertEqual(edges, [("talk", True)])

        # 2. Both Alt and Q key-ups are lost across Win+L; user returns and types plain Q.
        edges.clear()
        captured["suppressed"] = 0
        with patch.object(desktop, "_win32_held_modifiers", return_value=set()):
            wf(0x100, ev(0x51))  # plain Q down -> closes orphaned talk & is NOT suppressed!
        self.assertEqual(edges, [("talk", False)])
        self.assertEqual(captured["suppressed"], 0)

        # 3. AltGr (injected LCtrl + physical RAlt) never gains synthetic Ctrl.
        edges.clear()
        wf(0x100, ev(0xA2, flags=0x10))  # Injected LCtrl ignored
        wf(0x104, ev(0xA5))  # Physical RAlt down
        with patch.object(desktop, "_win32_held_modifiers", return_value={"Ctrl", "Alt"}):
            wf(0x104, ev(0x51))  # Q down -> stays Alt+Q, not Ctrl+Alt+Q!
            wf(0x105, ev(0x51))
            wf(0x101, ev(0xA5))
        self.assertEqual(edges, [("talk", True), ("talk", False)])
