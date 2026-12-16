"""Synthetic Windows monitor layouts and a mock CSS mouse. No screen capture."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from PySide6.QtCore import QPoint, QRect

from skydive import browser, viewport
from skydive.desktop import locate


def display(bounds, scale):
    screen = Mock()
    screen.geometry.return_value = bounds
    screen.devicePixelRatio.return_value = scale
    return screen


class ViewportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.left = display(QRect(-3840, -400, 1920, 1080), 2.0)
        self.right = display(QRect(0, 0, 1920, 1080), 1.0)
        self.screens = [self.left, self.right]
        self.gui = self.enterContext(patch.object(browser, "QGuiApplication"))
        self.gui.screens.return_value = self.screens
        self.gui.screenAt.side_effect = lambda p: next(
            (s for s in self.screens if s.geometry().contains(p)), None
        )
        self.native = self.enterContext(patch.object(viewport, "windows_viewport"))
        self.browser = browser.Browser()
        self.browser.pid = 77
        self.browser.page = Mock()
        self.browser.page.viewport_size = {"width": 1120, "height": 800}
        self.browser.page.mouse = AsyncMock()
        self.browser.overlay = Mock()

    def test_last_pixel_does_not_round_into_the_logical_gap(self):
        self.assertEqual(
            viewport.to_logical(QPoint(-1, 1759), self.screens), self.left.geometry().bottomRight()
        )
        self.assertEqual(viewport.to_logical(QPoint(0, 0), self.screens), QPoint(0, 0))
        self.assertEqual(viewport.to_logical(QPoint(2200, 10), self.screens), QPoint(2200, 10))

    def test_fractional_scale_does_not_claim_the_neighbours_first_pixel(self):
        # 2560 / 1.5 rounds to 1707 logical pixels. Multiplication yields 2561.
        left = display(QRect(-2560, 0, 1707, 960), 1.5)
        for arrangement in ([left, self.right], [self.right, left]):
            self.assertEqual(viewport.to_logical(QPoint(0, 40), arrangement), QPoint(0, 40))
            self.assertEqual(viewport.to_logical(QPoint(-1, 40), arrangement), QPoint(-854, 27))

    async def test_each_browser_pointer_position_uses_its_own_display_scale(self):
        self.native.return_value = QRect(-240, 200, 1120, 800)
        self.assertIs(await self.browser.update_viewport(), self.right)
        for logical, css, desktop in (
            ((0, 0), (0, 0), QPoint(-2040, -100)),
            ((500, 500), (560, 400), QPoint(320, 600)),
            ((1000, 1000), (1119, 799), QPoint(879, 999)),
        ):
            with self.subTest(logical=logical):
                await self.browser.point_at(logical)
                self.browser.page.mouse.move.assert_awaited_with(*css)
                self.browser.overlay.show_at.assert_called_with(desktop)

    async def test_fallback_resets_native_units_without_scaling_css_twice(self):
        self.native.return_value = QRect(-3600, 0, 2240, 1600)
        self.assertIs(await self.browser.update_viewport(), self.left)
        self.native.return_value = None
        self.browser.page.evaluate = AsyncMock(return_value=[-3720, -200, 1120, 800])
        self.assertIs(await self.browser.update_viewport(), self.left)
        await self.browser.point_at((500, 500))
        self.browser.overlay.show_at.assert_called_once_with(QPoint(-3160, 200))
        self.browser.page.mouse.move.assert_awaited_once_with(560, 400)

    def test_mixed_fractional_dpi_100_125_150_175_200_and_neighbor_order_invariance(self):
        # 2560x1440 @ 150% (logical 1707x960) touching 1920x1080 @ 175% (logical 1097x617)
        primary_150 = display(QRect(0, 0, 1707, 960), 1.5)
        right_175 = display(QRect(2560, 0, 1097, 617), 1.75)
        # Bottom-left physical pixel (2560, 1079) of right_175 must stay on right_175
        # regardless of screen list ordering, never stolen by 1707 * 1.5 -> 2561.
        for screens in ([primary_150, right_175], [right_175, primary_150]):
            self.assertEqual(viewport.to_logical(QPoint(2560, 1079), screens), QPoint(2560, 616))
            self.assertEqual(viewport.to_logical(QPoint(2559, 1439), screens), QPoint(1706, 959))
        # 2256x1504 @ 175% (logical 1289x859, where 859 * 1.75 = 1503.25) keeps last row y=1503.
        surface_175 = display(QRect(-2256, -300, 1289, 859), 1.75)
        self.assertEqual(
            viewport.to_logical(QPoint(-1, 1203), [surface_175, self.right]),
            surface_175.geometry().bottomRight(),
        )
        # 1920x1080 @ 125% at negative origin (-1920, -216) -> logical 1536x864
        left_125 = display(QRect(-1920, -216, 1536, 864), 1.25)
        self.assertEqual(
            viewport.to_logical(QPoint(-1, 863), [left_125, self.right]),
            left_125.geometry().bottomRight(),
        )

    def test_normalize_native_rect_eliminates_dpi_drift_across_all_scales(self):
        cases = (
            (QRect(0, 0, 1920, 1080), 1.0, (240, 180, 960, 540)),
            (QRect(-1920, -200, 1536, 864), 1.25, (-1600, -100, -800, 340)),
            (QRect(-2560, 0, 1707, 960), 1.5, (-2100, 150, -900, 810)),
            (QRect(2560, -120, 1097, 617), 1.75, (2800, 40, 3900, 620)),
            (QRect(-3840, -400, 1920, 1080), 2.0, (-3200, -100, -1200, 980)),
        )
        for geom, scale, rect in cases:
            scr = display(geom, scale)
            box = viewport.normalize_native_rect(rect, scr, [scr])
            self.assertIsNotNone(box)
            x1, y1, x2, y2 = box
            p1 = locate(geom, (x1, y1))
            p2 = locate(geom, (x2, y2))
            nat1 = geom.topLeft() + (p1 - geom.topLeft()) * scale
            nat2 = geom.topLeft() + (p2 - geom.topLeft()) * scale
            # Round-trip through thousandths -> logical -> Win32 physical stays within ~1.5*scale px
            tol = round(2 * scale)
            self.assertLessEqual(abs(nat1.x() - rect[0]), tol)
            self.assertLessEqual(abs(nat1.y() - rect[1]), tol)
            self.assertLessEqual(abs(nat2.x() - (rect[2] - 1)), tol)
            self.assertLessEqual(abs(nat2.y() - (rect[3] - 1)), tol)
        self.assertIsNone(viewport.normalize_native_rect((5000, 5000, 5200, 5200), self.right))

    def test_target_screen_falls_back_to_max_physical_overlap_when_center_is_in_gap(self):
        # Window mostly on self.left (-3840..-1, -400..1759), protruding right at y=-200
        # so its geometric center (-50, -200) sits above self.right (y >= 0) in an offscreen gap.
        with (
            patch.object(viewport, "sys") as mock_sys,
            patch.object(viewport, "_native_window_rect", return_value=QRect(-900, -350, 1700, 300)),
            patch.object(viewport, "QGuiApplication", self.gui),
        ):
            mock_sys.platform = "win32"
            self.assertIs(viewport.target_screen(12345), self.left)

    def test_empty_screens_minimized_iconic_windows_and_portrait_landscape_mix(self):
        # 1. Empty screen list never crashes.
        self.assertEqual(viewport.to_logical(QPoint(100, 200), []), QPoint(100, 200))
        self.assertIsNone(viewport.map_native_point(QPoint(100, 200), ()))
        self.assertIsNone(viewport.normalize_native_rect((0, 0, 100, 100), None, []))
        bad_screen = display(QRect(0, 0, 1920, 1080), 0.0)
        self.assertIsNone(viewport.normalize_native_rect((0, 0, 100, 100), bad_screen, []))

        # 2. Minimized Win32 iconic coords (-32000, -32000) and invalid handles return None.
        self.assertIsNone(
            viewport.normalize_native_rect((-32000, -32000, -31840, -31972), self.left, self.screens)
        )
        with (
            patch.object(viewport, "sys") as mock_sys,
            patch.object(viewport, "QGuiApplication", self.gui),
        ):
            mock_sys.platform = "win32"
            for bad_hwnd in (None, 0, -5, True):
                self.assertIsNone(viewport.target_screen(bad_hwnd))
            self.gui.screens.return_value = []
            with patch.object(viewport, "_native_window_rect", return_value=QRect(10, 10, 400, 300)):
                self.assertIsNone(viewport.target_screen(12345))

        # 3. Portrait (1440x2560 @ 150% at (-1440, -680) -> logical 960x1707) touching
        # Landscape (2560x1440 @ 125% at (0, 0) -> logical 2048x1152) and bottom monitor at y=1880.
        portrait_150 = display(QRect(-1440, -680, 960, 1707), 1.5)
        landscape_125 = display(QRect(0, 0, 2048, 1152), 1.25)
        below_portrait = display(QRect(-1440, 1880, 1440, 900), 1.0)
        for order in (
            [portrait_150, landscape_125, below_portrait],
            [below_portrait, landscape_125, portrait_150],
        ):
            # Bottom-most physical pixel y=1879 of portrait_150 stays on portrait_150;
            # y=1880 belongs to below_portrait (not stolen by 1707 * 1.5 -> 2561!).
            self.assertEqual(
                viewport.to_logical(QPoint(-720, 1879), order),
                QPoint(-960, portrait_150.geometry().bottom()),
            )
            self.assertEqual(viewport.to_logical(QPoint(-720, 1880), order), QPoint(-720, 1880))
            self.assertEqual(viewport.to_logical(QPoint(0, 0), order), QPoint(0, 0))
