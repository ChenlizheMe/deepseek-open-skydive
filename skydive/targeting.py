"""Render a coordinate grid on the planner's private copy of the newest frame."""

import sys
from math import hypot, isfinite

import cv2
import numpy as np

GRID_RULE = (
    "末帧青色竖线标 x、橙色横线标 y：实线每100，虚线每50，边刻每10，交点微标 x,y；亮框为前台窗，绿角标聚焦输入框。"
    "按邻近刻度插值到目标可点击区中心，给千分坐标，勿吸格线或点标尺。"
)

BUTTON_RULE = (
    '单击静止小按钮、图标或开关时在 click 加 "center":true，允许本地微调到控件中心。指定精确位置时省略。'
)

_X_COLOR = (255, 240, 95)
_Y_COLOR = (72, 199, 255)
_FOCUS_COLOR = (155, 255, 110)
_EDIT_COLOR = (115, 255, 95)
_SHADOW = (20, 22, 22)
_CROSSHAIR = (55, 60, 255)
_MIN_WIDTH, _MIN_HEIGHT = 480, 240
_MAX_CENTER_SHIFT = 14.0


def _norm_box(box) -> tuple[int, int, int, int] | None:
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        return None
    vals = []
    for v in box:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v):
            return None
        vals.append(max(0, min(1000, round(v))))
    x1, y1, x2, y2 = vals
    return (x1, y1, x2, y2) if x1 < x2 and y1 < y2 else None


def _norm_point(point, *, clamp: bool = False) -> tuple[int, int] | None:
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        return None
    coords = []
    for v in point:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v):
            return None
        if not clamp and not 0 <= v <= 1000:
            return None
        coords.append(max(0, min(1000, round(v))))
    return coords[0], coords[1]


def position(value: int, extent: int) -> int:
    """Map 0 and 1000 to the first and last pixels, including both endpoints."""
    return round(value * (extent - 1) / 1000)


def _to_thousandth(cx: float, cy: float, width: int, height: int) -> tuple[int, int]:
    return round(cx * 1000 / (width - 1)), round(cy * 1000 / (height - 1))


def _label(image, value, pos, vertical, far_edge, scale, color):
    """Slide along the line (never across it) to avoid covering edge controls."""
    height, width = image.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    text = str(value)
    (w, h), _ = cv2.getTextSize(text, font, scale, 1)
    size = width if vertical else height
    spacing = (w if vertical else h) + 6
    limit = min(max(size // 7, spacing * 3), spacing * 5)
    for inset in range(spacing // 2 + 1, limit, spacing):
        center = size - 1 - inset if far_edge else inset
        x, y = (center, pos) if vertical else (pos, center)
        left, top = x - w // 2, y - h // 2
        if top < 4 or left < 4 or top + h + 5 > height or left + w + 5 > width:
            continue
        region = image[top - 4 : top + h + 5, left - 4 : left + w + 5]
        _, deviations = cv2.meanStdDev(region)
        if deviations.max() > 11 or int(region.max()) - int(region.min()) > 32:
            continue
        origin = (left, top + h)
        cv2.putText(image, text, origin, font, scale, _SHADOW, 3, cv2.LINE_AA)
        cv2.putText(image, text, origin, font, scale, color, 1, cv2.LINE_AA)
        return


def _dashed_midline(image, pos: int, vertical: bool, dash_mask, light_tint, dark_tint):
    """8-px DCT-block-aligned adaptive 50-unit dashes: low JPEG overhead, clear on light & dark."""
    line = image[pos, :] if vertical else image[:, pos]
    seg = line[dash_mask].astype(np.uint16)
    bright = seg[:, 1] > 155
    tint = np.where(bright[:, None], dark_tint, light_tint)
    line[dash_mask] = ((seg * 196 + tint * 60) >> 8).astype(np.uint8)


def _edge_tick(image, pos: int, length: int, vertical: bool, color):
    """Dual-tone edge tick so 10- and 50-unit ruler marks stay crisp on white and dark bars."""
    height, width = image.shape[:2]
    if vertical:
        image[pos, :length] = image[pos, -length:] = color
        if pos + 1 < height:
            s = max(2, length - 1)
            image[pos + 1, :s] = (image[pos + 1, :s].astype(np.uint16) + _SHADOW) >> 1
            image[pos + 1, -s:] = (image[pos + 1, -s:].astype(np.uint16) + _SHADOW) >> 1
    else:
        image[:length, pos] = image[-length:, pos] = color
        if pos + 1 < width:
            s = max(2, length - 1)
            image[:s, pos + 1] = (image[:s, pos + 1].astype(np.uint16) + _SHADOW) >> 1
            image[-s:, pos + 1] = (image[-s:, pos + 1].astype(np.uint16) + _SHADOW) >> 1


def _ruler(image, vertical):
    # Two adjacent, translucent strokes keep major lines visible on dark and light UIs,
    # while 50-unit dashed mid-lines halve the interpolation span inside every cell.
    height, width = image.shape[:2]
    extent = height if vertical else width
    color = _Y_COLOR if vertical else _X_COLOR
    scale = min(0.54, max(0.36, min(width, height) / 1650))
    pair = np.array([color, _SHADOW], dtype=np.uint8)
    length = width if vertical else height
    dash_mask = (np.arange(length) & 8) == 0
    light_tint = np.asarray(color, dtype=np.uint16)
    dark_tint = (np.asarray(color, dtype=np.uint16) + np.asarray(_SHADOW, dtype=np.uint16) * 2) // 3
    if vertical:
        ink = np.repeat(pair[:, None], width, axis=1)
    else:
        ink = np.repeat(pair[None, :], height, axis=0)
    for value in range(10, 1000, 10):
        pos = position(value, extent)
        if value % 100:
            if value % 50 == 0:
                _dashed_midline(image, pos, vertical, dash_mask, light_tint, dark_tint)
                _edge_tick(image, pos, 9, vertical, color)
            else:
                _edge_tick(image, pos, 4, vertical, color)
            continue
        for far_edge in (False, True):
            _label(image, value, pos, vertical, far_edge, scale, color)
        stripe = image[pos : pos + 2] if vertical else image[:, pos : pos + 2]
        if stripe.shape == ink.shape:
            cv2.addWeighted(stripe, 0.62, ink, 0.38, 0, dst=stripe)


def _plan_interior_anchors(image: np.ndarray):
    """Select clean low-variance quadrants at 200-unit intersections before lines are drawn."""
    height, width = image.shape[:2]
    if width < 640 or height < 360:
        return (), 0.3
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = min(0.34, max(0.28, min(width, height) / 3200))
    anchors = (200, 400, 600, 800) if width >= 800 and height >= 480 else (300, 700)
    (wc, _), _ = cv2.getTextSize(",", font, scale, 1)
    placements = []
    for vx in anchors:
        px = position(vx, width)
        tx = str(vx)
        (wx, hx), _ = cv2.getTextSize(tx, font, scale, 1)
        for vy in anchors:
            py = position(vy, height)
            ty = str(vy)
            (wy, hy), _ = cv2.getTextSize(ty, font, scale, 1)
            tw = wx + wc + wy + 2
            th = max(hx, hy)
            best = None
            for ox, oy in (
                (px + 5, py + 5),
                (px + 5, py - th - 5),
                (px - tw - 4, py + 5),
                (px - tw - 4, py - th - 5),
            ):
                if ox < 8 or oy < 8 or ox + tw + 4 > width or oy + th + 4 > height:
                    continue
                patch = image[oy - 2 : oy + th + 3, ox - 2 : ox + tw + 3]
                _, dev = cv2.meanStdDev(patch)
                score = float(dev.max())
                if score <= 15.0 and (best is None or score < best[0]):
                    best = (score, ox, oy)
            if best is not None:
                placements.append((tx, ty, best[1], best[2], tw, th))
    return placements, scale


def _draw_interior_anchors(image: np.ndarray, placements, scale: float) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    for tx, ty, ox, oy, tw, th in placements:
        roi = image[oy - 2 : oy + th + 3, ox - 2 : ox + tw + 3]
        overlay = roi.copy()
        base_y = th + 2
        x_cur = 2
        for part, col in ((tx, _X_COLOR), (",", (215, 220, 225)), (ty, _Y_COLOR)):
            cv2.putText(overlay, part, (x_cur, base_y), font, scale, _SHADOW, 3, cv2.LINE_AA)
            cv2.putText(overlay, part, (x_cur, base_y), font, scale, col, 1, cv2.LINE_AA)
            (pw, _), _ = cv2.getTextSize(part, font, scale, 1)
            x_cur += pw + 1
        cv2.addWeighted(roi, 0.28, overlay, 0.72, 0, dst=roi)


def _dim_unfocused_exterior(image: np.ndarray, focus: tuple[int, int, int, int]) -> None:
    """Dim exterior outside a non-maximized foreground window by 20% in four zero-copy strips."""
    x1, y1, x2, y2 = focus
    if (x2 - x1) * (y2 - y1) >= 920_000:
        return
    height, width = image.shape[:2]
    fx1, fy1 = position(x1, width), position(y1, height)
    fx2, fy2 = position(x2, width), position(y2, height)
    for strip in (
        image[:fy1, :],
        image[fy2 + 1 :, :],
        image[fy1 : fy2 + 1, :fx1],
        image[fy1 : fy2 + 1, fx2 + 1 :],
    ):
        if strip.size:
            cv2.convertScaleAbs(strip, dst=strip, alpha=0.80, beta=0)


def _draw_focus_frame(image: np.ndarray, focus: tuple[int, int, int, int]) -> None:
    """Draw a crisp border + corner highlights around a non-maximized foreground window."""
    x1, y1, x2, y2 = focus
    if (x2 - x1) * (y2 - y1) >= 920_000:
        return
    height, width = image.shape[:2]
    fx1, fy1 = max(1, position(x1, width)), max(1, position(y1, height))
    fx2, fy2 = min(width - 2, position(x2, width)), min(height - 2, position(y2, height))
    if fx2 - fx1 < 12 or fy2 - fy1 < 12:
        return
    fc = np.asarray(_FOCUS_COLOR, dtype=np.uint16)
    for edge in (
        image[fy1, fx1 : fx2 + 1],
        image[fy2, fx1 : fx2 + 1],
        image[fy1 + 1 : fy2, fx1],
        image[fy1 + 1 : fy2, fx2],
    ):
        if edge.size:
            edge[:] = ((edge.astype(np.uint16) * 140 + fc * 116) >> 8).astype(np.uint8)
    arm = max(12, min(26, min(fx2 - fx1, fy2 - fy1) // 8))
    for cx, cy, dx, dy in (
        (fx1, fy1, 1, 1),
        (fx2, fy1, -1, 1),
        (fx1, fy2, 1, -1),
        (fx2, fy2, -1, -1),
    ):
        cv2.line(image, (cx, cy), (cx + dx * arm, cy), _SHADOW, 3, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx, cy + dy * arm), _SHADOW, 3, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx + dx * arm, cy), _FOCUS_COLOR, 2, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx, cy + dy * arm), _FOCUS_COLOR, 2, cv2.LINE_AA)


def _draw_edit_brackets(image: np.ndarray, edit: tuple[int, int, int, int]) -> None:
    """Draw outward corner brackets around a focused input/caret without occluding inner text."""
    height, width = image.shape[:2]
    ex1, ey1 = position(edit[0], width), position(edit[1], height)
    ex2, ey2 = position(edit[2], width), position(edit[3], height)
    if ex2 - ex1 < 14:
        mid_x = (ex1 + ex2) // 2
        ex1, ex2 = mid_x - 7, mid_x + 7
    if ey2 - ey1 < 14:
        mid_y = (ey1 + ey2) // 2
        ey1, ey2 = mid_y - 7, mid_y + 7
    bx1, by1 = max(1, ex1 - 3), max(1, ey1 - 3)
    bx2, by2 = min(width - 2, ex2 + 3), min(height - 2, ey2 + 3)
    if bx2 - bx1 < 14:
        bx1 = max(1, bx2 - 14)
        bx2 = min(width - 2, bx1 + 14)
    if by2 - by1 < 14:
        by1 = max(1, by2 - 14)
        by2 = min(height - 2, by1 + 14)
    if bx2 - bx1 < 8 or by2 - by1 < 8:
        return
    arm = max(5, min(14, min(bx2 - bx1, by2 - by1) // 3))
    for cx, cy, dx, dy in (
        (bx1, by1, 1, 1),
        (bx2, by1, -1, 1),
        (bx1, by2, 1, -1),
        (bx2, by2, -1, -1),
    ):
        cv2.line(image, (cx, cy), (cx + dx * arm, cy), _SHADOW, 3, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx, cy + dy * arm), _SHADOW, 3, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx + dx * arm, cy), _EDIT_COLOR, 2, cv2.LINE_AA)
        cv2.line(image, (cx, cy), (cx, cy + dy * arm), _EDIT_COLOR, 2, cv2.LINE_AA)


def _micro_sharpen(bgr: np.ndarray) -> np.ndarray:
    """Restore crisp glyph/icon edges after high-DPI downscaling in <1.5 ms without flat noise."""
    blur = cv2.GaussianBlur(bgr, (0, 0), 0.85)
    sharp = cv2.addWeighted(bgr, 1.35, blur, -0.35, 0)
    mask = cv2.compare(cv2.absdiff(bgr, blur), 3, cv2.CMP_GT)
    out = bgr.copy()
    cv2.copyTo(sharp, mask, dst=out)
    return out


def _apply_grid(image: np.ndarray, *, focus_box=None, edit_box=None) -> None:
    focus = _norm_box(focus_box)
    edit = _norm_box(edit_box)
    placements, scale = _plan_interior_anchors(image)
    if focus is not None:
        _dim_unfocused_exterior(image, focus)
    _ruler(image, vertical=False)
    _ruler(image, vertical=True)
    _draw_interior_anchors(image, placements, scale)
    if focus is not None:
        _draw_focus_frame(image, focus)
    if edit is not None:
        _draw_edit_brackets(image, edit)


def grid_frame(jpeg: bytes, *, focus_box=None, edit_box=None) -> bytes:
    """Return the original object when no guide fits, otherwise a same-size JPEG."""
    if not isinstance(jpeg, (bytes, bytearray)) or not bytes(jpeg[:2]).startswith(b"\xff\xd8"):
        return jpeg
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[0] < _MIN_HEIGHT or image.shape[1] < _MIN_WIDTH:
        return jpeg
    _apply_grid(image, focus_box=focus_box, edit_box=edit_box)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return encoded.tobytes() if ok else jpeg


def _qimage_to_bgr(image) -> np.ndarray | None:
    """Copy a QImage into a contiguous BGR array, respecting custom/odd bytesPerLine strides."""
    from PySide6.QtGui import QImage

    width, height = image.width(), image.height()
    if width <= 0 or height <= 0:
        return None
    if sys.byteorder == "little" and image.format() in (
        QImage.Format.Format_RGB32,
        QImage.Format.Format_ARGB32,
        QImage.Format.Format_ARGB32_Premultiplied,
    ):
        stride = image.bytesPerLine()
        row_bytes = width * 4
        if stride >= row_bytes:
            raw = np.frombuffer(image.constBits(), dtype=np.uint8)
            if raw.size >= height * stride:
                return (
                    raw[: height * stride]
                    .reshape((height, stride))[:, :row_bytes]
                    .reshape((height, width, 4))[:, :, :3]
                    .copy()
                )
            if raw.size >= (height - 1) * stride + row_bytes:
                view = np.lib.stride_tricks.as_strided(
                    raw, shape=(height, width, 4), strides=(stride, 4, 1)
                )
                return view[:, :, :3].copy()
    bgr_img = image.convertToFormat(QImage.Format.Format_BGR888)
    stride = bgr_img.bytesPerLine()
    row_bytes = width * 3
    if stride < row_bytes:
        bgr_img = image.copy().convertToFormat(QImage.Format.Format_BGR888)
        stride = bgr_img.bytesPerLine()
    raw = np.frombuffer(bgr_img.constBits(), dtype=np.uint8)
    if raw.size >= height * stride:
        return (
            raw[: height * stride]
            .reshape((height, stride))[:, :row_bytes]
            .reshape((height, width, 3))
            .copy()
        )
    if raw.size >= (height - 1) * stride + row_bytes:
        view = np.lib.stride_tricks.as_strided(
            raw, shape=(height, width, 3), strides=(stride, 3, 1)
        )
        return view.copy()
    return None


def grid_qimage(
    image, limit: int = 1920, quality: int = 90, *, focus_box=None, edit_box=None
) -> bytes:
    """Downscale with INTER_AREA + micro-sharpen, overlay grid/focus, and JPEG-encode once."""
    if image is None or image.isNull():
        return b""
    bgr = _qimage_to_bgr(image)
    if bgr is None:
        return b""
    height, width = bgr.shape[:2]
    if limit and limit > 0 and max(width, height) > limit:
        ratio = limit / max(width, height)
        new_w = max(1, round(width * ratio))
        new_h = max(1, round(height * ratio))
        bgr = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
        if ratio < 0.85:
            bgr = _micro_sharpen(bgr)
        width, height = new_w, new_h
    if width >= _MIN_WIDTH and height >= _MIN_HEIGHT:
        _apply_grid(bgr, focus_box=focus_box, edit_box=edit_box)
    q = max(1, min(100, int(quality)))
    ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, q])
    return encoded.tobytes() if ok else b""


def retry_detail(jpeg, point):
    """Magnify the latest pixels near an ineffective click, keeping full-frame coordinates."""
    if not isinstance(jpeg, (bytes, bytearray)) or not bytes(jpeg[:2]).startswith(b"\xff\xd8"):
        return None
    norm_pt = _norm_point(point, clamp=True)
    if norm_pt is None:
        return None
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    height, width = image.shape[:2]
    if width < _MIN_WIDTH or height < _MIN_HEIGHT:
        return None
    # Use a 120×120 region in normalized units. Shift inside the monitor at edges.
    x0, y0 = (max(0, min(880, round(p / 10) * 10 - 60)) for p in norm_pt)
    left, right = position(x0, width), position(x0 + 120, width)
    top, bottom = position(y0, height), position(y0 + 120, height)
    factor = 446 / max(right - left, bottom - top)
    w, h = round((right - left) * factor), round((bottom - top) * factor)
    interior = cv2.resize(
        image[top : bottom + 1, left : right + 1], (w + 1, h + 1), interpolation=cv2.INTER_LANCZOS4
    )
    pad_t, pad_b, pad_l, pad_r = 24, 22, 34, 34
    detail = cv2.copyMakeBorder(
        interior, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_CONSTANT, value=_SHADOW
    )
    fine = detail.copy()
    major = detail.copy()
    for i in range(0, 121, 5):
        x = round(w * i / 120) + pad_l
        y = round(h * i / 120) + pad_t
        if i % 10 != 0:
            # Fine 5-unit border ticks for sub-10-unit precision without interior clutter.
            cv2.line(detail, (x, pad_t - 3), (x, pad_t - 1), _X_COLOR, 1)
            cv2.line(detail, (x, pad_t + h + 1), (x, pad_t + h + 3), _X_COLOR, 1)
            cv2.line(detail, (pad_l - 3, y), (pad_l - 1, y), _Y_COLOR, 1)
            cv2.line(detail, (pad_l + w + 1, y), (pad_l + w + 3, y), _Y_COLOR, 1)
            continue
        target_layer = major if i % 20 == 0 else fine
        if x + 1 < detail.shape[1]:
            cv2.line(target_layer, (x + 1, pad_t), (x + 1, pad_t + h), _SHADOW, 1)
        if y + 1 < detail.shape[0]:
            cv2.line(target_layer, (pad_l, y + 1), (pad_l + w, y + 1), _SHADOW, 1)
        cv2.line(target_layer, (x, pad_t - 5), (x, pad_t + h + 5), _X_COLOR, 1)
        cv2.line(target_layer, (pad_l - 5, y), (pad_l + w + 5, y), _Y_COLOR, 1)
    # Blend fine 10-unit lines gently and 20-unit major lines crisply before drawing border labels.
    cv2.addWeighted(detail, 0.80, fine, 0.20, 0, dst=detail)
    cv2.addWeighted(detail, 0.72, major, 0.28, 0, dst=detail)
    for i in range(0, 121, 20):
        x = round(w * i / 120) + pad_l
        y = round(h * i / 120) + pad_t
        for label, at, color in (
            (x0 + i, (x - 11, 16), _X_COLOR),
            (x0 + i, (x - 11, pad_t + h + 17), _X_COLOR),
            (y0 + i, (2, y + 4), _Y_COLOR),
            (y0 + i, (pad_l + w + 6, y + 4), _Y_COLOR),
        ):
            cv2.putText(
                detail, str(label), at, cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1, cv2.LINE_AA
            )
    px = round(w * (norm_pt[0] - x0) / 120) + pad_l
    py = round(h * (norm_pt[1] - y0) / 120) + pad_t
    # High-contrast gapped crosshair + ring leaves the exact clicked pixel uncovered at center.
    cv2.circle(detail, (px, py), 9, _SHADOW, 3, cv2.LINE_AA)
    cv2.circle(detail, (px, py), 9, _CROSSHAIR, 2, cv2.LINE_AA)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        p1 = (px + dx * 4, py + dy * 4)
        p2 = (px + dx * 14, py + dy * 14)
        cv2.line(detail, p1, p2, _SHADOW, 3, cv2.LINE_AA)
        cv2.line(detail, p1, p2, _CROSSHAIR, 1, cv2.LINE_AA)
    ok, encoded = cv2.imencode(".jpg", detail, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return encoded.tobytes() if ok else None


def _valid_button_box(w: int, h: int) -> bool:
    return 12 <= w <= 96 and 12 <= h <= 60 and 0.5 <= w / h <= 4.5


def _contour_center(crop: np.ndarray, qx: int, qy: int) -> tuple[float, float] | None:
    """Detect closed button/pill/badge contours across high- and dark-mode contrast."""
    ch, cw = crop.shape[:2]
    blurred = cv2.GaussianBlur(crop, (3, 3), 0)
    gray = cv2.cvtColor(blurred, cv2.COLOR_BGR2GRAY)
    grad_b = cv2.Canny(blurred[:, :, 0], 8, 22)
    grad_g = cv2.Canny(blurred[:, :, 1], 8, 22)
    grad_r = cv2.Canny(blurred[:, :, 2], 8, 22)
    color_edges = cv2.bitwise_or(cv2.bitwise_or(grad_b, grad_g), grad_r)
    closed_color = cv2.morphologyEx(
        color_edges, cv2.MORPH_CLOSE, np.ones((2, 2), dtype=np.uint8)
    )
    for edges in (
        cv2.Canny(gray, 14, 32),
        color_edges,
        closed_color,
    ):
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        candidate = None
        ambiguous = False
        for contour in contours:
            if cv2.pointPolygonTest(contour, (qx, qy), True) < -1.0:
                continue
            u, v, w, h = cv2.boundingRect(contour)
            if not _valid_button_box(w, h):
                continue
            if u <= 1 or v <= 1 or u + w >= cw - 1 or v + h >= ch - 1:
                continue
            area = cv2.contourArea(contour)
            if area < 0.70 * w * h:
                continue
            hull_area = cv2.contourArea(cv2.convexHull(contour))
            if hull_area <= 0 or area < 0.86 * hull_area:
                continue
            cx, cy = u + (w - 1) / 2.0, v + (h - 1) / 2.0
            if hypot(cx - qx, cy - qy) > _MAX_CENTER_SHIFT:
                return None
            if candidate is not None and hypot(cx - candidate[0], cy - candidate[1]) > 2.5:
                ambiguous = True
                break
            candidate = (cx, cy)
        if ambiguous:
            return None
        if candidate is not None:
            return candidate
    return None


def _dominant_background(patch: np.ndarray) -> tuple[np.ndarray, float] | None:
    """Estimate a coherent flat panel/bar background color, rejecting busy gradients/photos."""
    quantized = (patch // 8).astype(np.int32)
    keys = (quantized[:, :, 0] << 10) | (quantized[:, :, 1] << 5) | quantized[:, :, 2]
    vals, counts = np.unique(keys.ravel(), return_counts=True)
    top_idx = int(np.argmax(counts))
    if counts[top_idx] < 0.38 * keys.size:
        return None
    dominant_mask = keys == vals[top_idx]
    bg = np.median(patch[dominant_mask], axis=0).astype(np.int16)
    bg_diffs = np.max(np.abs(patch[dominant_mask].astype(np.int16) - bg), axis=1)
    noise = float(np.percentile(bg_diffs, 90)) if bg_diffs.size else 4.0
    return bg, noise


def _filled_control_center(crop: np.ndarray, qx: int, qy: int) -> tuple[float, float] | None:
    """Center borderless dark/light pills and toggle switches with internal thumbs."""
    ch, cw = crop.shape[:2]
    bg_info = _dominant_background(crop)
    if bg_info is None:
        return None
    bg, noise = bg_info
    threshold = max(10.0, noise * 2.4 + 4.0)
    diff = np.max(np.abs(crop.astype(np.int16) - bg), axis=2)
    fg = (diff >= threshold).astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((2, 2), dtype=np.uint8))

    # Flood-fill exterior background from all four borders so enclosed switch thumbs become solid.
    exterior = fg.copy()
    flood_mask = np.zeros((ch + 2, cw + 2), dtype=np.uint8)
    for bx in range(cw):
        if exterior[0, bx] == 0:
            cv2.floodFill(exterior, flood_mask, (bx, 0), 128)
        if exterior[ch - 1, bx] == 0:
            cv2.floodFill(exterior, flood_mask, (bx, ch - 1), 128)
    for by in range(ch):
        if exterior[by, 0] == 0:
            cv2.floodFill(exterior, flood_mask, (0, by), 128)
        if exterior[by, cw - 1] == 0:
            cv2.floodFill(exterior, flood_mask, (cw - 1, by), 128)
    solid = np.where(exterior == 128, 0, 255).astype(np.uint8)
    if solid[qy, qx] == 0:
        return None

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    label = int(labels[qy, qx])
    if label <= 0 or label >= num_labels:
        return None
    u, v, w, h, area = (int(stats[label, k]) for k in range(5))
    if not _valid_button_box(w, h):
        return None
    if u <= 2 or v <= 2 or u + w >= cw - 2 or v + h >= ch - 2:
        return None
    if area < 0.70 * w * h:
        return None
    comp_mask = (labels == label).astype(np.uint8) * 255
    contours, _ = cv2.findContours(comp_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    hull_area = cv2.contourArea(cv2.convexHull(contours[0]))
    if hull_area <= 0 or area < 0.85 * hull_area:
        return None
    # Verify a quiet background moat outside the pill/button so internal sub-blocks don't match.
    x0, y0 = max(0, u - 4), max(0, v - 4)
    x1, y1 = min(cw, u + w + 4), min(ch, v + h + 4)
    moat = np.ones((y1 - y0, x1 - x0), dtype=bool)
    moat[max(0, v - 1 - y0) : min(y1 - y0, v + h + 1 - y0), max(0, u - 1 - x0) : min(x1 - x0, u + w + 1 - x0)] = False
    moat_bg = (diff[y0:y1, x0:x1][moat] < threshold).mean() if moat.any() else 0.0
    if moat_bg < 0.82:
        return None
    cx, cy = u + (w - 1) / 2.0, v + (h - 1) / 2.0
    return (cx, cy) if hypot(cx - qx, cy - qy) <= _MAX_CENTER_SHIFT else None


def _icon_cluster_center(crop: np.ndarray, qx: int, qy: int) -> tuple[float, float] | None:
    """Center isolated borderless glyphs/icons (×, ☆, fullscreen brackets, toolbar symbols)."""
    ch, cw = crop.shape[:2]
    r_win, r_bg = 28, 16
    wx0, wy0 = max(0, qx - r_win), max(0, qy - r_win)
    wx1, wy1 = min(cw, qx + r_win + 1), min(ch, qy + r_win + 1)
    win = crop[wy0:wy1, wx0:wx1]
    if win.shape[0] < 20 or win.shape[1] < 20:
        return None
    bx0, by0 = max(0, qx - r_bg), max(0, qy - r_bg)
    bx1, by1 = min(cw, qx + r_bg + 1), min(ch, qy + r_bg + 1)
    bg_info = _dominant_background(crop[by0:by1, bx0:bx1])
    if bg_info is None:
        return None
    bg, noise = bg_info
    threshold = max(18.0, noise * 2.8 + 6.0)
    diff = np.max(np.abs(win.astype(np.int16) - bg), axis=2)
    fg = (diff >= threshold).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    grouped = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel)

    lx, ly = qx - wx0, qy - wy0
    wh, ww = win.shape[:2]
    num_labels, labels, _, _ = cv2.connectedComponentsWithStats(grouped, connectivity=8)
    candidate = None
    for label in range(1, num_labels):
        ys, xs = np.where((labels == label) & (fg > 0))
        if xs.size < 8:
            continue
        u, v = int(xs.min()), int(ys.min())
        w, h = int(xs.max()) - u + 1, int(ys.max()) - v + 1
        if not (6 <= w <= 34 and 6 <= h <= 34 and 0.55 <= w / h <= 1.85):
            continue
        if u < 4 or v < 4 or u + w > ww - 4 or v + h > wh - 4:
            continue
        # Only center an icon whose clickable hit area already contains the proposed point.
        pad = 4
        if not (u - pad <= lx <= u + w - 1 + pad and v - pad <= ly <= v + h - 1 + pad):
            continue
        # Require a 4-sided clean background moat so text substrings or borders never match.
        mx0, my0, mx1, my1 = u - 4, v - 4, u + w + 4, v + h + 4
        moat = np.ones((my1 - my0, mx1 - mx0), dtype=bool)
        moat[2 : my1 - my0 - 2, 2 : mx1 - mx0 - 2] = False
        moat_quiet = (fg[my0:my1, mx0:mx1][moat] == 0).mean()
        if moat_quiet < 0.92:
            continue
        cx = wx0 + u + (w - 1) / 2.0
        cy = wy0 + v + (h - 1) / 2.0
        if hypot(cx - qx, cy - qy) > _MAX_CENTER_SHIFT:
            return None
        if candidate is not None:
            return None
        candidate = (cx, cy)
    return candidate


def button_center(jpeg: bytes, point: tuple[int, int]) -> tuple[int, int]:
    """Center only an unambiguous small control already under the proposed point."""
    if not isinstance(jpeg, (bytes, bytearray)) or not bytes(jpeg[:2]).startswith(b"\xff\xd8"):
        return point
    norm_pt = _norm_point(point, clamp=False)
    if norm_pt is None:
        return point
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return point
    height, width = image.shape[:2]
    if width < _MIN_WIDTH or height < _MIN_HEIGHT:
        return point

    x, y = position(norm_pt[0], width), position(norm_pt[1], height)
    left, top = max(0, x - 72), max(0, y - 72)
    crop = image[top : min(height, y + 73), left : min(width, x + 73)]
    qx, qy = x - left, y - top

    for detector in (_contour_center, _filled_control_center, _icon_cluster_center):
        found = detector(crop, qx, qy)
        if found is not None:
            return _to_thousandth(left + found[0], top + found[1], width, height)
    return point
