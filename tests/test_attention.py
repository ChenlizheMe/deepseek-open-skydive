"""Exercise the edge indicator without showing overlays on the user's desktop."""

import asyncio
import unittest
from unittest.mock import patch

from PySide6.QtCore import QAbstractAnimation, QRect, Qt
from PySide6.QtWidgets import QApplication

from skydive import attention


class AttentionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.screen = self.app.primaryScreen()
        self.effect = attention.Attention()
        self.addCleanup(self.effect.clear, immediate=True)
        edge_type = attention._Edge

        def hidden(index):
            edge = edge_type(index)
            edge.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            return edge

        self.enterContext(patch.object(attention, "_Edge", side_effect=hidden))

    def test_negative_origins_and_odd_dimensions(self):
        bounds = QRect(-1707, -35, 1707, 961)
        edges = attention.edge_rects(bounds)
        area = 0
        for index, rect in enumerate(edges):
            self.assertTrue(bounds.contains(rect))
            self.assertFalse(rect.contains(bounds.center()))
            self.assertFalse(any(rect.intersects(previous) for previous in edges[:index]))
            area += rect.width() * rect.height()
        self.assertLess(area, bounds.width() * bounds.height() / 12)

    def test_lazy_creation_and_input_transparency(self):
        self.assertFalse(self.effect.edges)
        self.effect.show_on(self.screen, motion=False)
        geometry = attention.edge_rects(self.screen.geometry())
        for edge, rect in zip(self.effect.edges, geometry):
            self.assertTrue(edge.isVisible())
            self.assertEqual(edge.geometry(), rect)
            self.assertTrue(edge.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(edge.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertEqual(edge.focusPolicy(), Qt.FocusPolicy.NoFocus)
        top = self.effect.edges[0].grab().toImage()
        x = top.width() // 2
        self.assertGreater(
            top.pixelColor(x, 0).alpha(), top.pixelColor(x, top.height() - 1).alpha()
        )
        self.effect.clear()
        self.assertTrue(all(edge.isHidden() for edge in self.effect.edges))

    def test_mint_hairline_with_green_glow_confined_to_the_corners(self):
        self.effect.show_on(self.screen, motion=False)
        strip = self.effect.edges[0].grab().toImage()
        center = strip.width() // 2
        self.assertEqual(strip.pixelColor(center, strip.height() - 1).alpha(), 0)
        border = strip.pixelColor(center, 0)
        self.assertGreater(border.green(), border.red())
        self.assertLess(border.alpha(), 100)
        width = round(82 * strip.devicePixelRatio())
        for offset in (0, strip.width() - width):
            colors = [
                strip.pixelColor(x, y)
                for x in range(offset, offset + width)
                for y in range(strip.height())
            ]
            green = [c for c in colors if c.alpha() > 100 and c.green() > c.red() + 95]
            self.assertTrue(green)
            self.assertLess(len(green), len(colors) / 12)

    def test_fade_is_finite_and_can_be_interrupted(self):
        self.effect.show_on(self.screen)
        animation = self.effect._fade
        animation.setCurrentTime(animation.duration())
        self.assertEqual(animation.state(), QAbstractAnimation.State.Stopped)
        self.effect.clear()
        animation.setCurrentTime(75)
        self.assertGreater(self.effect._opacity, 0)
        self.assertLess(self.effect._opacity, 1)
        self.effect.show_on(self.screen)
        animation.setCurrentTime(animation.duration())
        self.assertIs(self.screen, self.effect.screen)
        self.assertEqual(self.effect._opacity, 1)
        self.effect._removed(self.screen)
        self.assertIsNone(self.effect.screen)
        self.assertTrue(all(edge.isHidden() for edge in self.effect.edges))

    def test_edges_participate_in_private_filter(self):
        self.effect.show_on(self.screen, motion=False)
        self.assertEqual(len(self.effect.edges), 4)
        self.assertTrue(all(edge.property("skydiveOverlay") for edge in self.effect.edges))

    async def test_nested_capture_restores_only_on_outer_exit(self):
        self.effect.show_on(self.screen, motion=False)
        async with self.effect.suspended():
            async with self.effect.suspended():
                self.assertTrue(all(edge.isHidden() for edge in self.effect.edges))
            self.assertTrue(all(edge.isHidden() for edge in self.effect.edges))
        self.assertTrue(all(edge.isVisible() for edge in self.effect.edges))

    async def test_cancel_during_capture_does_not_resurrect_indicator(self):
        self.effect.show_on(self.screen, motion=False)

        async def capture():
            async with self.effect.suspended():
                self.fail("capture was cancelled")

        job = asyncio.create_task(capture())
        await asyncio.sleep(0)
        self.effect.clear(immediate=True)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.assertIsNone(self.effect.screen)
        self.assertTrue(all(edge.isHidden() for edge in self.effect.edges))
