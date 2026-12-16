"""Local timings are per dialogue, visible in flight, and contain no request data."""

import asyncio
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from skydive import __main__ as entry
from skydive.agent import DeepSeek
from skydive.latency import Latency
from skydive.session import Session


class LatencyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clock = self.enterContext(patch("skydive.latency.monotonic", return_value=0.0))

    def test_overlapping_and_cancelled_requests_count_elapsed_time_once(self):
        meter = Latency()
        with meter.request():
            self.clock.return_value = 0.25
            with self.assertRaises(asyncio.CancelledError), meter.request(thinking=True):
                self.clock.return_value = 0.5
                self.assertIn("模型 2 次 500ms…（思考 1 次）", meter.summary())
                raise asyncio.CancelledError
            self.clock.return_value = 1.25
        self.assertEqual(meter.summary(), "模型 2 次 1.2s（思考 1 次）")
        self.assertEqual(meter.model.seconds, 1.25)

    async def test_actual_http_attempts_count_only_enabled_chat_requests_as_thinking(self):
        async def post(*args, **kwargs):
            self.clock.return_value += 0.125
            return Mock(status_code=200, json=dict)

        agent = DeepSeek("fixture", Mock(post=post))
        await agent._post("/v1/tools/asr")
        await agent._post("/chat/completions", json={"thinking": {"type": "disabled"}})
        await agent._post("/chat/completions", json={"thinking": {"type": "enabled"}})
        self.assertEqual(agent.latency.summary(), "转写 125ms · 模型 2 次 250ms（思考 1 次）")

    def test_long_windows_tooltip_still_includes_launch_time(self):
        tray = Mock()
        tray.session.shortcut = "Ctrl+Shift+Q"
        tray.session.preferences.all_access = False
        tray.session.warm_mic.status = "麦克风已就绪 · 预录 300 ms"
        latency = tray.session.latency = Latency()
        with latency.request(speech=True), latency.request(thinking=True), latency.launch():
            self.clock.return_value = 0.875
        with patch.object(entry.sys, "platform", "win32"):
            entry.Tray.refresh(tray)
        tooltip = tray.icon.setToolTip.call_args.args[0]
        self.assertLessEqual(len(tooltip), 127)
        self.assertIn("Ctrl+Shift+Q", tooltip)
        self.assertIn("唤起 875ms", tooltip)

    async def test_tray_updates_without_polling_and_next_command_resets_the_counters(self):
        for name in ("Canvas", "Attention"):
            self.enterContext(patch("skydive.session." + name))
        for name in ("QSystemTrayIcon", "QSettings", "QMenu", "LivePython", "tray_icon"):
            self.enterContext(patch.object(entry, name))
        entry.QSettings.return_value.value.side_effect = lambda key, default: default
        screen = self.app.primaryScreen()
        self.enterContext(patch("skydive.desktop.foreground", return_value=1))
        self.enterContext(patch("skydive.desktop.pointed_screen", return_value=screen))
        self.enterContext(patch("skydive.desktop.PointerGuard"))
        self.enterContext(patch("skydive.workflow.viewport.target_screen", return_value=screen))
        self.enterContext(patch("skydive.audio.record", return_value=b"fixture"))

        def latest():
            return tray.icon.setToolTip.call_args.args[0].splitlines()[-1]

        async def post(*args, **kwargs):
            await asyncio.sleep(0)
            self.assertEqual(latest(), "转写 0ms… · 模型 0 次")
            self.clock.return_value = 0.25
            return Mock(status_code=200, json=lambda: {"text": "打开微信"})

        async def launch(*args, **kwargs):
            await asyncio.sleep(0)
            self.assertEqual(latest(), "转写 250ms · 模型 0 次 · 唤起 0ms…")
            self.clock.return_value = 0.75
            return Mock(handle=2)

        self.enterContext(patch("skydive.applications.open_app", side_effect=launch))
        session = Session(Mock(), Mock(post=post), "fixture")
        tray = entry.Tray(self.app, session, asyncio.Event())
        self.assertNotIn("模型", latest())
        session.edge("talk", True)
        session.edge("talk", False)
        await session.task
        self.assertEqual(latest(), "转写 250ms · 模型 0 次 · 唤起 500ms")
        self.assertNotIn("微信", tray.icon.setToolTip.call_args.args[0])
        session.submit_text("你好")
        await session.task
        self.assertEqual(latest(), "模型 0 次")
        tray.icon.setToolTip.reset_mock()
        with session.latency.request(), session.latency.request(thinking=True):
            pass
        await asyncio.sleep(0)
        tray.icon.setToolTip.assert_called_once()
        self.assertEqual(latest(), "模型 2 次 0ms（思考 1 次）")
        session.stop()
