"""Verify streaming speech-to-text, two-row task hierarchy, parallel narrator, and uncapped steps."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from skydive import desktop, matrix, narrator, theme
from skydive import island as island_mod
from skydive.agent import Proposal
from skydive.capsule import FRAME_MS
from skydive.harness import Task
from skydive.island import Island
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.workflow import Workflow


class StreamingUiTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_speech_scrambler_streams_continuously_and_accelerates_on_finalize(self):
        scrambler = matrix.SpeechScrambler()
        scrambler.update("帮我把", 10.0, listening=True)
        self.assertEqual(scrambler.settled_count(10.0), 0)
        # Graphemes pace out smoothly one by one (~42ms/grapheme) instead of dumping in one burst.
        self.assertEqual(scrambler.settled_count(10.05), 1)
        self.assertEqual(scrambler.settled_count(10.09), 2)
        self.assertEqual(scrambler.settled_count(10.14), 3)

        # Next interim chunk queues seamlessly behind settled prefix without blanking settled chars!
        scrambler.update("帮我把任务栏里的", 10.20, listening=True)
        self.assertEqual(scrambler.locked, 3)
        self.assertEqual(scrambler.settled_count(10.20), 3)
        self.assertEqual(scrambler.settled_count(10.25), 4)
        self.assertEqual(scrambler.settled_count(10.34), 6)

        # Releasing the hotkey (`finalize`) accelerates remaining queued chars to <=10ms/char.
        scrambler.finalize(10.35)
        self.assertEqual(scrambler.settled_count(10.38), 8)

        # A shorter glitchy interim chunk while still listening is ignored.
        scrambler.update("帮我", 10.55, listening=True)
        self.assertEqual(scrambler.text, "帮我把任务栏里的")

    def test_timer_wakes_and_ticks_until_streaming_caption_reveal_finishes(self):
        screen = self.app.primaryScreen()
        bar = Island()
        for widget in (bar, bar.marker):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(bar.clear)

        now = 20.0
        with patch.object(island_mod, "monotonic", side_effect=lambda: now):
            bar.set_request("帮我打开任务栏里的微信并查看今天的消息")
            bar.show_state(screen, "done", "已打开微信主窗口")
            bar.animation.setCurrentTime(bar.animation.duration())
            self.assertEqual(bar.animation.state(), bar.animation.State.Stopped)
            self.assertFalse(bar.listening)
            self.assertFalse(bar.timer.isActive())

            # First live_text expands row height (1 -> 2 lines) and wakes 60fps timer.
            now = 20.10
            bar.live_text("顺便回复")
            bar.animation.setCurrentTime(bar.animation.duration())
            now = 20.30
            bar._tick()
            self.assertEqual(bar.animation.state(), bar.animation.State.Stopped)
            self.assertEqual(bar.speech.settled_count(now), len(bar.speech.text))
            self.assertFalse(bar.timer.isActive())

            # Appending words with identical pill width/height (spring Stopped, listening False)
            # MUST still wake the 60fps timer and keep ticking until every grapheme settles!
            now = 20.40
            bar.live_text("顺便回复收到消息")
            self.assertEqual(bar.animation.state(), bar.animation.State.Stopped)
            self.assertLess(bar.speech.settled_count(now), len(bar.speech.text))
            self.assertTrue(bar.timer.isActive())
            self.assertEqual(bar.timer.interval(), FRAME_MS)
            mid_img = bar.grab().toImage()

            # Halfway through reveal: timer MUST remain active!
            now = 20.44
            bar._tick()
            self.assertLess(bar.speech.settled_count(now), len(bar.speech.text))
            self.assertTrue(bar.timer.isActive())

            # Once all graphemes settle: timer stops cleanly (0% idle CPU) after scheduling final paint.
            now = 20.65
            bar._tick()
            self.assertEqual(bar.speech.settled_count(now), len(bar.speech.text))
            self.assertFalse(bar.timer.isActive())
            final_img = bar.grab().toImage()
            self.assertNotEqual(mid_img, final_img)

    def test_utf16_surrogate_emoji_zwj_and_left_elision_align_exact_slots(self):
        face = theme.font(16)
        scrambler = matrix.SpeechScrambler()
        prefix = "前面是一段很长的口述内容🚀🔥补充平面𠀀👨‍💻e\u0301然后继续说"
        scrambler.update(prefix, 1.0, listening=True)
        # Settle prefix at t = 3.0, then append new suffix with emoji + CJK.
        scrambler.update(prefix + "打开🎉微信", 3.0, listening=True)
        self.assertEqual(scrambler.settled_count(3.0), len(prefix))

        for width in (0, 14, 68, 120, 180, 420):
            canvas = theme.blank(max(1, width or 16), 36, 1.5)
            with QPainter(canvas) as painter:
                matrix.draw_cyber_speech(
                    painter,
                    QRectF(0, 0, width, 36),
                    scrambler,
                    face,
                    "#EAF7FF",
                    "#38C8FF",
                    3.05,
                    listening=True,
                )
            if width >= 120:
                line = scrambler._line
                self.assertIsNotNone(line)
                # Every mapped cell either belongs to the elision ellipsis (-1, due=0) or exact slot!
                for slot, glyph, *_rest, start_t, due, _c0, _c1 in line.cells:
                    if slot == -1:
                        self.assertEqual((start_t, due), (0.0, 0.0))
                    else:
                        self.assertGreaterEqual(slot, 0)
                        self.assertLess(slot, len(scrambler.text))
                        if slot < len(prefix):
                            self.assertLess(due, 3.0, (glyph, slot))
                        else:
                            self.assertGreater(due, 3.0, (glyph, slot))

    def test_open_island_never_fades_content_alpha_to_zero_on_streaming_updates(self):
        screen = self.app.primaryScreen()
        island = Island()
        for widget in (island, island.marker):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(island.clear)

        island.show_state(screen, "record", "", "帮我")
        island.animation.setCurrentTime(island.animation.duration())
        self.assertEqual(island._content_alpha(), 1.0)

        # Subsequent streaming updates keep content_alpha at 1.0 from the very first frame.
        for chunk in ("帮我把任务栏", "帮我把任务栏里的微信", "帮我把任务栏里的微信打开"):
            island.show_state(screen, "record", "", chunk)
            self.assertEqual(island._content_alpha(), 1.0)

    def test_task_island_uses_smaller_top_command_and_larger_bottom_summary(self):
        screen = self.app.primaryScreen()
        island = Island()
        for widget in (island, island.marker):
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(island.clear)

        island.set_request("帮我把任务栏里的微信打开")
        island.show_state(screen, "wait", "在任务栏定位微信图标")
        island.animation.setCurrentTime(island.animation.duration())
        header, rule, row = island.blocks
        self.assertEqual((header.kind, rule.kind, row.kind), ("header", "rule", "row"))
        self.assertLess(header.size, row.size)
        self.assertEqual(header.lines, ("帮我把任务栏里的微信打开",))
        self.assertEqual(row.lines[0], "在任务栏定位微信图标")

    async def test_parallel_narrator_updates_status_without_blocking_planner(self):
        shown = []
        nar = narrator.Narrator(shown.append)
        release_narration = asyncio.Event()

        class FakeAgent:
            async def narrate(self, goal, jpeg, recent):
                await release_narration.wait()
                return "在底部任务栏寻找微信图标。"

        agent = FakeAgent()
        nar.ask(agent, "帮我把任务栏的微信打开", b"jpeg", [])
        await asyncio.sleep(0)
        self.assertEqual(shown, [])
        release_narration.set()
        await asyncio.sleep(0.02)
        self.assertEqual(shown, ["在底部任务栏寻找微信图标"])
        self.assertEqual(narrator.accept("正在查看桌面"), "")
        await nar.close()

    async def test_multi_step_command_runs_past_old_eight_step_cap(self):
        image = QImage(96, 54, QImage.Format.Format_RGB32)
        image.fill(QColor("#10201C"))
        screen = Mock()
        screen.name.return_value = "Synthetic display"
        screen.geometry.return_value = screen.availableGeometry.return_value = image.rect()
        screen.devicePixelRatio.return_value = 1
        frame = desktop.Frame(image.rect(), screen, image)
        # The simulated ten clicks all belong to one synthetic, connected desktop.
        # Never resolve their coordinates against applications on the test machine.
        for module in ("skydive.workflow", "skydive.desktop", "skydive.session"):
            gui = self.enterContext(patch(f"{module}.QGuiApplication"))
            gui.screens.return_value = [screen]
            gui.primaryScreen.return_value = screen
        self.enterContext(patch("skydive.windows.inactive_window", return_value=None))
        with (
            patch.object(desktop, "capture", return_value=frame),
            patch.object(desktop, "foreground", return_value=12),
            patch.object(desktop.QCursor, "pos", return_value=QPoint(10, 20)),
            patch.object(desktop, "Pointer"),
            patch.object(desktop, "execute", return_value=None) as execute,
        ):
            session = Session(Mock(mode="wait", title=""), None)
            session.configure(Preferences(all_access=True, watch=False, motion=False, steps=3))
            session.route = Task("desktop")
            steps = [Proposal("click", f"点击步骤 {i}", (200, 200)) for i in range(10)]
            steps.append(Proposal("done", "全部十步已完成"))
            agent = Mock()
            agent.plan = AsyncMock(side_effect=steps)
            flow = Workflow(session, screen, 12, "依次点击十个条目", agent)
            flow.settle = AsyncMock()
            result = await asyncio.wait_for(flow.run(), 3)
        self.assertEqual(result, ("全部十步已完成", None))
        self.assertEqual(execute.await_count, 10)
        session.stop()
