"""One decision per observation. Local tracking and exports keep the original pixels."""

import base64
import json
import unittest
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygon

from skydive import targeting
from skydive.agent import DeepSeek, UserError
from skydive.desktop import Frame, locate


def solid(width, height, color="white"):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return Frame(image.rect(), None, image)


def buttons():
    frame = solid(1001, 1001)
    with QPainter(frame.image) as painter:
        for y in (300, 340):
            painter.fillRect(QRect(500, y, 48, 28), QColor("#34619c"))
        painter.fillRect(QRect(500, 400, 200, 34), QColor("#342069"))
    return frame.jpeg()


class GridTests(unittest.TestCase):
    def test_grid_lines_match_native_projection_on_odd_and_even_frames(self):
        for size in ((1001, 801), (960, 540), (1600, 670), (480, 800)):
            frame = solid(*size)
            original = frame.signature()
            grid = QImage.fromData(targeting.grid_frame(frame.jpeg()))
            self.assertEqual(grid.rect(), frame.bounds)
            self.assertEqual(original, frame.signature())
            self.assertEqual(frame.image.pixelColor(1, 1), QColor("white"))
            for value in range(100, 1000, 100):
                # The second, dark stroke follows the axis by one pixel.
                x, y = locate(frame.bounds, (value, value)).toTuple()
                sample_x, sample_y = locate(frame.bounds, (355, 355)).toTuple()
                self.assertLess(grid.pixelColor(x + 1, sample_y).lightness(), 216)
                self.assertLess(grid.pixelColor(sample_x, y + 1).lightness(), 216)
                self.assertGreater(grid.pixelColor(x + 6, sample_y).lightness(), 235)
                self.assertGreater(grid.pixelColor(sample_x, y + 6).lightness(), 235)

    def test_endpoints_negative_origins_and_dpi_rescaling(self):
        desktop = QRect(-2560, -279, 2560, 1440)
        for value in (0, 1, 10, 100, 499, 500, 900, 999, 1000):
            point = locate(desktop, (value, value))
            self.assertTrue(desktop.contains(point))
            self.assertEqual(point.x(), desktop.x() + targeting.position(value, desktop.width()))
            self.assertEqual(point.y(), desktop.y() + targeting.position(value, desktop.height()))
            for limit in (960, 1920):
                sample = targeting.position(value, limit)
                projected = desktop.left() + round(sample * (desktop.width() - 1) / (limit - 1))
                self.assertLessEqual(abs(projected - point.x()), 2)

    def test_ruler_avoids_covering_menu_text(self):
        pixels = np.zeros((800, 1000, 3), dtype=np.uint8)
        pixels[:20, ::2] = 255
        before = pixels.copy()
        targeting._label(pixels, 300, 300, False, False, 0.48, (180, 255, 230))
        self.assertTrue(np.array_equal(pixels[:20], before[:20]))
        self.assertTrue(pixels[20:80, 280:320].any())

    def test_small_button_may_center_only_within_its_own_contour(self):
        jpeg = buttons()
        for y in (300, 340):
            x_center, y_center = targeting.button_center(jpeg, (532, y + 6))
            self.assertAlmostEqual(x_center, 524, delta=1)
            self.assertAlmostEqual(y_center, y + 14, delta=1)
        for point in ((520, 334), (501, 315), (518, 401), (0, 0), (1000, 1000)):
            self.assertEqual(targeting.button_center(jpeg, point), point)
        self.assertEqual(targeting.button_center(b"invalid", (10, 0)), (10, 0))

    def test_tiny_or_unreadable_inputs_pass_through(self):
        for image in (b"", b"other", b"\xff\xd8bad", solid(96, 54).jpeg()):
            self.assertIs(targeting.grid_frame(image), image)

    def test_two_tier_midlines_and_adaptive_interior_anchors(self):
        frame = solid(1200, 800)
        # Put high-contrast UI content in all 4 quadrants around (200, 200),
        # while leaving (400, 400) clean white so only clean intersections get micro-labels.
        ix, iy = targeting.position(200, 1200), targeting.position(200, 800)
        with QPainter(frame.image) as p:
            for x in range(ix - 50, ix + 50, 4):
                p.fillRect(QRect(x, iy - 30, 2, 60), QColor("#102030"))
        grid = QImage.fromData(targeting.grid_frame(frame.jpeg()))
        # 50-unit midline at x=250 is dashed: some rows are tinted, gap rows remain white.
        mid_x = targeting.position(250, 1200)
        lights = [grid.pixelColor(mid_x, y).lightness() for y in range(100, 164)]
        self.assertLess(min(lights), 242)
        self.assertGreater(max(lights), 250)
        # Clean intersection (400, 400) receives an interior coordinate micro-label nearby.
        ax, ay = targeting.position(400, 1200), targeting.position(400, 800)
        patch = [
            grid.pixelColor(ax + dx, ay + dy).lightness()
            for dx in range(6, 36)
            for dy in range(5, 14)
        ]
        self.assertLess(min(patch), 180)

    def test_grid_qimage_single_pass_handles_odd_strides_downscale_and_null(self):
        self.assertEqual(targeting.grid_qimage(QImage()), b"")
        odd = solid(1001, 801)
        sig_before = odd.signature()
        encoded = targeting.grid_qimage(odd.image)
        decoded = QImage.fromData(encoded)
        self.assertEqual((decoded.width(), decoded.height()), (1001, 801))
        self.assertEqual(odd.signature(), sig_before)
        wide = solid(3440, 1440)
        scaled = QImage.fromData(targeting.grid_qimage(wide.image, limit=1920))
        self.assertEqual(scaled.width(), 1920)
        self.assertLess(scaled.height(), 900)
        tiny = QImage.fromData(targeting.grid_qimage(solid(96, 54).image))
        self.assertEqual((tiny.width(), tiny.height()), (96, 54))
        self.assertGreater(tiny.pixelColor(48, 27).lightness(), 250)

    def test_modern_controls_center_accurately_without_false_snapping(self):
        # 1. Borderless low-contrast dark-mode pills with a narrow 6 px gap between them.
        dark = solid(1001, 1001, "#171A21")
        with QPainter(dark.image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#242A37"))
            p.drawRoundedRect(QRect(400, 500, 46, 22), 5, 5)
            p.drawRoundedRect(QRect(452, 500, 46, 22), 5, 5)
        dark_jpg = dark.jpeg()
        self.assertAlmostEqual(targeting.button_center(dark_jpg, (430, 505))[0], 423, delta=1)
        self.assertAlmostEqual(targeting.button_center(dark_jpg, (430, 505))[1], 511, delta=1)
        self.assertAlmostEqual(targeting.button_center(dark_jpg, (466, 516))[0], 475, delta=1)
        # Gap between the two dark pills must never jump onto either pill.
        self.assertEqual(targeting.button_center(dark_jpg, (449, 511)), (449, 511))

        # 2. Compact toggle switch (28x15 px) with white thumb touching border on white card,
        # plus borderless × close icon and borderless 4-corner fullscreen icon inside wide bars.
        light = solid(1001, 1001, "#FFFFFF")
        with QPainter(light.image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            # Toggle switch at (700, 300, 28, 15) -> center (713.5, 307)
            p.setBrush(QColor("#94A3B8"))
            p.drawRoundedRect(QRect(700, 300, 28, 15), 7, 7)
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(QRect(702, 302, 11, 11), 5, 5)
            # Wide omnibox pill (600x34) with a borderless × icon centered at (620, 80)
            p.setBrush(QColor("#EFF2F7"))
            p.drawRoundedRect(QRect(100, 63, 600, 34), 17, 17)
            p.setPen(QPen(QColor("#4D596E"), 1.8))
            p.drawLine(616, 76, 624, 84)
            p.drawLine(616, 84, 624, 76)
            # Dark player bar with 4-corner fullscreen brackets centered at (920, 950)
            p.fillRect(QRect(0, 920, 1001, 81), QColor("#14141D"))
            p.setPen(QPen(QColor("#FFFFFF"), 2.2))
            for dx in (-1, 1):
                for dy in (-1, 1):
                    c = QPoint(920 + 9 * dx, 950 + 9 * dy)
                    p.drawLine(c, c - QPoint(6 * dx, 0))
                    p.drawLine(c, c - QPoint(0, 6 * dy))
            # Hollow star centered at (560, 80) inside omnibox
            pts = [
                QPoint(560, 72),
                QPoint(562, 77),
                QPoint(568, 77),
                QPoint(563, 81),
                QPoint(565, 86),
                QPoint(560, 83),
                QPoint(555, 86),
                QPoint(557, 81),
                QPoint(552, 77),
                QPoint(558, 77),
            ]
            p.setPen(QPen(QColor("#4B586E"), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(QPolygon(pts))
        light_jpg = light.jpeg()
        # Switch centers accurately
        sx, sy = targeting.button_center(light_jpg, (720, 303))
        self.assertAlmostEqual(sx, 714, delta=1)
        self.assertAlmostEqual(sy, 307, delta=1)
        # Borderless × centers on (620, 80), NOT on the 600px omnibox pill
        cx, cy = targeting.button_center(light_jpg, (625, 76))
        self.assertAlmostEqual(cx, 620, delta=1)
        self.assertAlmostEqual(cy, 80, delta=1)
        # Empty omnibox interior does not snap to anything
        self.assertEqual(targeting.button_center(light_jpg, (350, 80)), (350, 80))
        # 4-corner fullscreen icon centers on (920, 950)
        fx, fy = targeting.button_center(light_jpg, (926, 945))
        self.assertAlmostEqual(fx, 920, delta=1)
        self.assertAlmostEqual(fy, 950, delta=1)
        # Hollow star centers on ~(560, 79)
        bx, by = targeting.button_center(light_jpg, (565, 83))
        self.assertAlmostEqual(bx, 560, delta=1)
        self.assertAlmostEqual(by, 79, delta=2)

    def test_retry_detail_renders_fine_grid_and_preserves_center_pixel(self):
        frame = solid(1200, 800, "#F8FAFC")
        detail_bytes = targeting.retry_detail(frame.jpeg(), (500, 500))
        self.assertIsNotNone(detail_bytes)
        detail = cv2.imdecode(np.frombuffer(detail_bytes, np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(max(detail.shape), 530)
        # High-contrast crimson crosshair ring is present while center remains uncovered.
        self.assertTrue(np.any((detail[:, :, 2] > 200) & (detail[:, :, 0] < 90)))

    def test_focus_box_dimming_and_non_occluding_edit_brackets(self):
        frame = solid(1000, 600, "#F0F4F8")
        # Non-maximized focus_box dims exterior by ~20% while keeping interior full brightness.
        focused = QImage.fromData(
            targeting.grid_qimage(
                frame.image,
                focus_box=(300, 200, 800, 800),
                edit_box=(420, 320, 620, 370),
            )
        )
        outside = focused.pixelColor(125, 95).lightness()
        inside = focused.pixelColor(520, 310).lightness()
        self.assertLess(outside, 205)
        self.assertGreater(inside, 235)
        # Interior of edit_box remains completely unoccluded while outer corner has green bracket.
        edit_interior = focused.pixelColor(520, 207)
        self.assertGreater(edit_interior.lightness(), 235)
        bx1 = max(1, targeting.position(420, 1000) - 3)
        by1 = max(1, targeting.position(320, 600) - 3)
        corner = focused.pixelColor(bx1 + 3, by1)
        self.assertGreater(corner.green() - corner.red(), 60)
        # Maximized focus_box (>= 92% area) does not dim exterior; narrow caret edit_box expands.
        full = QImage.fromData(
            targeting.grid_frame(
                frame.jpeg(),
                focus_box=(0, 0, 1000, 960),
                edit_box=(500, 500, 501, 530),
            )
        )
        self.assertGreater(full.pixelColor(125, 95).lightness(), 235)

    def test_hidpi_inter_area_micro_sharpen_keeps_strokes_crisp_and_flats_clean(self):
        hi = solid(2560, 1440, "#FFFFFF")
        with QPainter(hi.image) as p:
            p.fillRect(QRect(800, 400, 2, 80), QColor("#1E293B"))
        out = QImage.fromData(targeting.grid_qimage(hi.image, limit=1920))
        self.assertEqual((out.width(), out.height()), (1920, 1080))
        # Flat ungridded background stays near pure white (no sharpening grain).
        self.assertGreater(out.pixelColor(125, 95).lightness(), 250)
        # Thin vertical stroke at x = 800 * 0.75 = 600 retains high dark contrast after downscale.
        stroke_min = min(out.pixelColor(x, 330).lightness() for x in range(598, 603))
        self.assertLess(stroke_min, 140)

    def test_odd_width_1365x767_rgb888_and_custom_subbuffer_strides(self):
        # 1. Odd-width 1365x767 in RGB32 and RGB888 (where 1365*3 = 4095 != bytesPerLine 4096).
        for fmt in (QImage.Format.Format_RGB32, QImage.Format.Format_RGB888):
            img = QImage(1365, 767, fmt)
            img.fill(QColor("#F8FAFC"))
            with QPainter(img) as p:
                p.fillRect(QRect(700, 0, 12, 767), QColor("#0F172A"))
            decoded = QImage.fromData(targeting.grid_qimage(img, limit=1920))
            self.assertEqual((decoded.width(), decoded.height()), (1365, 767))
            # Verify zero row-stride skew between top row y=20 and bottom row y=745.
            self.assertLess(decoded.pixelColor(706, 20).lightness(), 55)
            self.assertLess(decoded.pixelColor(706, 745).lightness(), 55)
            self.assertGreater(decoded.pixelColor(660, 745).lightness(), 230)

        # 2. Custom non-contiguous sub-buffer QImage (bytesPerLine = 4800 > 641 * 4 = 2564),
        # trimmed to exact last-row length without trailing padding.
        bpl, sub_w, sub_h = 4800, 641, 359
        raw = bytearray(b"\xf0" * ((sub_h - 1) * bpl + sub_w * 4))
        for row in range(sub_h):
            off = row * bpl + 270 * 4
            raw[off : off + 32] = b"\x10\x10\x10\xff" * 8
        sub = QImage(raw, sub_w, sub_h, bpl, QImage.Format_RGB32)
        sub_out = QImage.fromData(targeting.grid_qimage(sub))
        self.assertEqual((sub_out.width(), sub_out.height()), (sub_w, sub_h))
        self.assertLess(sub_out.pixelColor(274, 20).lightness(), 35)
        self.assertLess(sub_out.pixelColor(274, 330).lightness(), 35)
        self.assertGreater(sub_out.pixelColor(230, 330).lightness(), 220)

    def test_corner_1x1_boxes_extreme_aspects_and_malformed_inputs(self):
        for w, h in ((3440, 1440), (1080, 1920), (480, 240), (320, 200)):
            frame = solid(w, h, "#EEF2F6")
            for box in (
                (0, 0, 1, 1),
                (999, 999, 1000, 1000),
                (0, 999, 1, 1000),
                (999, 0, 1000, 1),
                (float("nan"), 0, 500, 500),
                (0, 0, float("inf"), 500),
                (True, 0, 500, 500),
            ):
                res = targeting.grid_qimage(frame.image, focus_box=box, edit_box=box)
                self.assertTrue(res.startswith(b"\xff\xd8"))
            jpg = frame.jpeg()
            for corner in ((0, 0), (1000, 1000), (0, 1000), (1000, 0)):
                self.assertEqual(targeting.button_center(jpg, corner), corner)
                det = targeting.retry_detail(jpg, corner)
                if w >= 480 and h >= 240:
                    self.assertTrue(det.startswith(b"\xff\xd8"))
                else:
                    self.assertIsNone(det)
        valid_jpg = solid(640, 360).jpeg()
        for bad_pt in ((-5, 500), (500, 1005), (float("nan"), 10), (True, 10), (10,)):
            self.assertEqual(targeting.button_center(valid_jpg, bad_pt), bad_pt)
        self.assertIsNone(targeting.retry_detail(None, (500, 500)))
        self.assertIsNone(targeting.retry_detail(valid_jpg, (float("nan"), 10)))
        self.assertIsNone(targeting.grid_frame(None))


class TargetingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agent = DeepSeek("test", None)
        self.jpeg = solid(960, 540, "black").jpeg()
        self.recent = [{"action": "click", "point": [650, 20]}]

    def reply(self, **fields):
        content = json.dumps({"message": "选择目标", **fields})
        self.agent._post = AsyncMock(return_value={"choices": [{"message": {"content": content}}]})

    def request(self):
        self.agent._post.assert_awaited_once()
        return self.agent._post.await_args.kwargs["json"]["messages"]

    async def test_only_latest_is_gridded_without_duplicating_or_overwriting_images(self):
        old = solid(960, 540).jpeg()
        frames = [old, self.jpeg]
        self.reply(action="click", x=655, y=21)
        result = await self.agent.plan("点击", frames, self.recent)
        self.assertEqual(result.point, (655, 21))
        self.assertEqual(frames, [old, self.jpeg])
        self.assertEqual(self.agent.last_plan_usage.requests, 1)
        system, user = self.request()
        self.assertIn(targeting.GRID_RULE, system["content"])
        _, earlier, latest = user["content"]
        self.assertEqual(earlier["image_url"]["detail"], "low")
        self.assertNotIn("detail", latest["image_url"])
        for part, expected in ((earlier, old), (latest, targeting.grid_frame(self.jpeg))):
            encoded = part["image_url"]["url"].split(",", 1)[1]
            self.assertEqual(base64.b64decode(encoded), expected)

    async def test_fast_group_keeps_subcell_coordinates_and_drag_endpoints(self):
        self.agent.fast = True
        self.reply(action="sequence", commands=[["move_to", 9, 0], ["drag_to", 999, 1000, 0.3]])
        result = await self.agent.plan("拖动", self.jpeg, [])
        self.assertEqual(result.point, (9, 0))
        self.assertEqual(result.program.body[1].args, (999, 1000, 0.3))
        self.assertIn(targeting.GRID_RULE, self.request()[0]["content"])

    async def test_static_click_retry_adds_local_detail_only_within_one_request(self):
        self.agent.progress = {"连续静帧": 1, "当前步": 3}
        self.reply(action="click", x=520, y=255)
        recent = [{"action": "click", "point": (532, 260)}]
        await self.agent.plan("点击图标", self.jpeg, recent)
        self.assertEqual(self.agent.last_plan_usage.requests, 1)
        self.assertEqual(self.agent.last_plan_effort, "low")
        system, user = self.request()
        self.assertIn("局部放大", system["content"])
        _, detail, full = user["content"]
        self.assertEqual(detail["image_url"]["detail"], "low")
        self.assertEqual(
            base64.b64decode(full["image_url"]["url"].split(",", 1)[1]),
            targeting.grid_frame(self.jpeg),
        )

    async def test_no_grid_guidance_on_small_images_or_nonplanning_observations(self):
        tiny = solid(96, 54).jpeg()
        self.reply(action="done")
        await self.agent.plan("查看", tiny, [])
        self.assertNotIn(targeting.GRID_RULE, self.request()[0]["content"])
        self.reply(action="done")
        await self.agent._chat("独立观察", {}, 100, [self.jpeg])
        system, user = self.request()
        self.assertEqual(system["content"], "独立观察")
        url = user["content"][1]["image_url"]["url"]
        self.assertEqual(base64.b64decode(url.split(",", 1)[1]), self.jpeg)

    async def test_centering_uses_clean_frame_in_same_decision(self):
        jpeg = buttons()
        self.reply(action="click", x=532, y=306, center=True)
        with patch.object(targeting, "button_center", wraps=targeting.button_center) as refine:
            result = await self.agent.plan("点击小按钮", jpeg, [])
        refine.assert_called_once_with(jpeg, (532, 306))
        self.assertAlmostEqual(result.point[0], 524, delta=1)
        self.assertAlmostEqual(result.point[1], 314, delta=1)
        self.assertEqual(result.record()["point"], result.point)
        self.assertIn(targeting.BUTTON_RULE, self.request()[0]["content"])

    async def test_centering_is_opt_in_for_static_direct_clicks_only(self):
        for fast, action, extra in (
            (False, "click", {}),
            (False, "click", {"center": 1}),
            (False, "click", {"center": True, "attention": [500, 300, 548, 328]}),
            (False, "right_click", {"center": True}),
            (False, "move", {"center": True}),
            (True, "click", {"center": True}),
        ):
            self.agent.fast = fast
            self.reply(action=action, x=532, y=306, **extra)
            with patch.object(targeting, "button_center") as refine:
                result = await self.agent.plan("点击", self.jpeg, [])
            self.assertEqual(result.point, (532, 306))
            refine.assert_not_called()
            if fast:
                self.assertNotIn(targeting.BUTTON_RULE, self.request()[0]["content"])

    async def test_invalid_points_never_get_clamped_or_replayed(self):
        for x in (False, -1, 5.5, "10", 1001):
            self.reply(action="click", x=x, y=21)
            with self.assertRaises(UserError):
                await self.agent.plan("点击", self.jpeg, self.recent)
            self.agent._post.assert_awaited_once()
