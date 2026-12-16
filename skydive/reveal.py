"""Short, pixel-aligned neon glitch transitions for the two desktop islands.

`paint_glitched` renders razor-sharp horizontal slice displacements and a subtle
signal-green / electric-cyan chromatic edge glint directly inside `paintEvent`
using hardware painter clips — zero per-frame `QImage` surface allocations and
zero Python pixel loops, keeping 60 FPS locked during arrivals, exits, and major
mode switches.
"""

from functools import lru_cache

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QGraphicsEffect

from . import theme

OPEN_MS = 260
CLOSE_MS = 170
SWITCH_MS = 155

# End time (fraction of the transition), horizontal throw in points, light.
# A strong pulse, a dropout and a smaller echo on the opposite edge. Using
# elapsed time keeps the sequence consistent even when Qt coalesces updates.
_ENTER = (
    (0.12, -4, 0.52),
    (0.25, 8, 1.00),
    (0.34, 1, 0.13),
    (0.46, -4, 0.70),
    (0.55, -1, 0.28),
)
_EXIT = (
    (0.10, 0, 0.00),
    (0.27, -3, 0.60),
    (0.39, 1, 0.16),
    (0.61, 7, 0.94),
    (0.81, -5, 0.58),
)
_SWITCH = (
    (0.24, -4, 0.78),
    (0.48, 6, 0.96),
    (0.66, -2, 0.42),
    (0.82, 1, 0.18),
)


@lru_cache(maxsize=16)
def _streak(accent, scale):
    """A broken line with an ice-white tip. Only this small sprite gets blurred."""
    emission = theme.blank(84, 20, scale)
    hot = theme.mix(accent, "#FFFFFF", 0.87)
    beam = QLinearGradient(8, 0, 62, 0)
    beam.setColorAt(0, theme.tint(accent, 0))
    beam.setColorAt(0.64, theme.tint(accent, 235))
    beam.setColorAt(1, hot)
    with QPainter(emission) as p:
        p.fillRect(8, 10, 54, 1, beam)
        p.fillRect(65, 10, 7, 1, hot)
        p.fillRect(75, 10, 2, 1, theme.tint(accent, 210))
        p.fillRect(38, 7, 12, 1, theme.tint(accent, 145))
    glow = theme.bloom(emission, radii=(1.25, 3.4), weights=(1.6, 1.2))
    with QPainter(glow) as p:
        p.drawImage(QPoint(), emission)
    # Composition below uses physical pixels for both strips and highlights.
    glow.setDevicePixelRatio(1.0)
    return glow


@lru_cache(maxsize=16)
def _streak_logical(accent: str, scale_q: float):
    """Cached neon glitch streak tagged at `scale_q` for direct zero-alloc painter blits."""
    sprite = QImage(_streak(accent, scale_q))
    sprite.setDevicePixelRatio(scale_q)
    return sprite


def glitch_pulse(progress: float, *, closing: bool = False, kind: str = "enter"):
    """Return `(shift_pts, light_gain)` for the active glitch keyframe."""
    if progress >= 1.0:
        return 0.0, 0.0
    table = _EXIT if (closing or kind == "exit") else (_SWITCH if kind == "switch" else _ENTER)
    for end, shift, light in table:
        if progress < end:
            return float(shift), float(light)
    return 0.0, 0.0


def paint_glitched(
    painter: QPainter,
    capsule_rect: QRectF,
    paint_bounds: QRectF,
    paint_fn,
    progress: float,
    *,
    closing: bool = False,
    kind: str = "enter",
    accent: str = theme.SIGNAL,
    dpr: float = 1.0,
):
    """Render glitch slice offsets + signal-green/cyan chromatic glint with zero allocations."""
    shift, light = glitch_pulse(progress, closing=closing, kind=kind)
    if not shift:
        paint_fn(painter)
        return

    def snap(v):
        return round(v * dpr) / dpr
    left = paint_bounds.left()
    width = paint_bounds.width()
    top_edge = snap(paint_bounds.top())
    bot_edge = snap(paint_bounds.bottom())
    c_top = capsule_rect.top()
    c_height = max(24.0, capsule_rect.height())

    # Four razor-sharp horizontal slices anchored to the capsule's vertical body:
    # two primary slices (+dx_pos) and two counter-sheared slices (dx_neg).
    dx_pos = snap(shift * 0.92)
    dx_neg = snap(-shift * 0.72)
    raw_bands = (
        (c_top + c_height * 0.24, 3.5, True),
        (c_top + c_height * 0.42, 2.0, False),
        (c_top + c_height * 0.57, 4.5, False),
        (c_top + c_height * 0.73, 2.0, True),
    )

    pos_path = QPainterPath()
    neg_path = QPainterPath()
    rest_path = QPainterPath()
    cursor_y = top_edge
    seams = []
    for y_raw, thick, positive in raw_bands:
        y0 = max(cursor_y, min(bot_edge, snap(y_raw)))
        y1 = max(y0, min(bot_edge, snap(y0 + thick)))
        if y0 > cursor_y:
            rest_path.addRect(QRectF(left, cursor_y, width, y0 - cursor_y))
        if y1 > y0:
            band_rect = QRectF(left, y0, width, y1 - y0)
            if positive:
                pos_path.addRect(band_rect)
                seams.append((y0, y1 - y0, dx_pos))
            else:
                neg_path.addRect(band_rect)
                seams.append((y0, y1 - y0, dx_neg))
        cursor_y = y1
    if bot_edge > cursor_y:
        rest_path.addRect(QRectF(left, cursor_y, width, bot_edge - cursor_y))

    # Pass 1: undisturbed horizontal regions.
    if not rest_path.isEmpty():
        painter.save()
        painter.setClipPath(rest_path, Qt.ClipOperation.IntersectClip)
        paint_fn(painter)
        painter.restore()

    # Pass 2 & 3: displaced horizontal glitch slices (no QImage buffer allocated).
    for clip_path, dx in ((pos_path, dx_pos), (neg_path, dx_neg)):
        if not clip_path.isEmpty():
            painter.save()
            painter.setClipPath(clip_path.translated(dx, 0.0), Qt.ClipOperation.IntersectClip)
            painter.translate(dx, 0.0)
            paint_fn(painter)
            painter.restore()

    # Pass 4: subtle signal-green + electric-cyan chromatic edge glints & cached neon streak.
    if light <= 0.0 or capsule_rect.width() < 24:
        return
    accent_hex = QColor(accent).name()
    cyan = theme.mix(accent_hex, "#28A8FF", 0.65)
    mint_hot = theme.mix(accent_hex, "#FFFFFF", 0.78)
    base_op = painter.opacity()
    painter.save()
    inner_left = capsule_rect.left() + 10.0
    inner_w = max(8.0, capsule_rect.width() - 20.0)
    for y0, bh, dx in seams:
        # Chromatic edge split at each displaced slice shoulder.
        edge_w = min(22.0, inner_w * 0.28)
        lead_x = (capsule_rect.right() - 10.0 - edge_w + dx) if dx > 0 else (inner_left + dx)
        trail_x = (inner_left + dx) if dx > 0 else (capsule_rect.right() - 10.0 - edge_w + dx)
        painter.setOpacity(base_op * light * 0.72)
        painter.fillRect(QRectF(lead_x, y0, edge_w, min(1.4, bh)), mint_hot)
        painter.setOpacity(base_op * light * 0.52)
        painter.fillRect(QRectF(trail_x, y0 + max(0.0, bh - 1.2), edge_w * 0.75, 1.1), cyan)

    scale_q = round(dpr * 100) / 100
    streak = _streak_logical(accent_hex, scale_q)
    sw = streak.width() / scale_q
    sh = streak.height() / scale_q
    inset = min(capsule_rect.width() * 0.5, max(capsule_rect.width() * 0.22, 46.0))
    for side, frac, gain in ((1, 0.28, 0.95), (-1, 0.66, 0.74)):
        right = shift * side > 0
        sx = (capsule_rect.right() - inset) if right else (capsule_rect.left() + inset)
        sy = c_top + c_height * frac
        painter.save()
        painter.setOpacity(base_op * light * gain)
        painter.translate(sx, sy)
        painter.scale(1.0 if right else -1.0, 1.0)
        painter.drawImage(QPointF(-sw / 2, -sh / 2), streak)
        painter.restore()
    painter.restore()


def _displace(source, shift, light, accent):
    scale = source.devicePixelRatio()
    width, height = source.width(), source.height()
    frame = QImage(source.size(), theme.FORMAT)
    frame.fill(Qt.GlobalColor.transparent)
    with QPainter(frame) as p:
        # Use identical physical source and target widths. Every row is copied
        # exactly once, even at 125 % scaling and on fractional-width screens.
        draw = p.drawPixmap if isinstance(source, QPixmap) else p.drawImage
        top = 0
        bands = ((0.32, 3, 1), (0.43, 1, -0.42), (0.58, 4, -0.78), (0.68, 1, 0.56))
        for position, thickness, factor in bands:
            y = max(top, round(height * position))
            end = min(height, y + round(scale * thickness))
            rest = QRect(0, top, width, y - top)
            draw(rest, source, rest)
            strip = QRect(0, y, width, end - y)
            draw(strip.translated(round(shift * factor * scale), 0), source, strip)
            top = end
        rest = QRect(0, top, width, height - top)
        draw(rest, source, rest)

        # The light inherits the moving silhouette and its current fade. The
        # corners, padding and desktop underneath never receive a flash.
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        streak = _streak(QColor(accent).name(), scale)
        # Keep the bright tip inside the rounded ends of a short status island.
        inset = min(width // 2, max(round(width * 0.22), round(72 * scale)))
        for side, position, gain in ((1, 0.32, 1.0), (-1, 0.68, 0.78)):
            right = shift * side > 0
            x = width - inset if right else inset
            y = round(height * position)
            p.save()
            p.setOpacity(light * gain)
            p.translate(x, y)
            p.scale(1 if right else -1, 1)
            p.drawImage(-streak.width() // 2, -streak.height() // 2, streak)
            p.restore()
    frame.setDevicePixelRatio(scale)
    return frame


def draw_reveal(painter, source, progress, *, closing=False, accent=theme.SIGNAL, offset=None):
    """Draw a QImage or QPixmap at a logical offset. The caller controls opacity.

    Progress runs from zero to one on both entry and exit. After the final
    pulse, draw directly from the original snapshot with no intermediate image.
    """
    if source.isNull():
        return
    for end, shift, light in _EXIT if closing else _ENTER:
        if progress < end:
            if shift:
                source = _displace(source, shift, light, accent)
            break
    draw = painter.drawPixmap if isinstance(source, QPixmap) else painter.drawImage
    draw(QPointF() if offset is None else offset, source)


class Reveal(QGraphicsEffect):
    """Composite the entire editor, including its native caret and child widgets."""

    def __init__(self, widget):
        super().__init__(widget)
        self.closing = False
        self.accent = theme.SIGNAL
        self.timeline = QVariantAnimation(self)
        self.timeline.setStartValue(0.0)
        self.timeline.setEndValue(1.0)
        self.timeline.valueChanged.connect(self.update)
        self.timeline.finished.connect(self._finish)
        self.setEnabled(False)
        widget.setGraphicsEffect(self)

    def cancel(self):
        self.timeline.stop()
        self.setEnabled(False)

    def play(self, *, closing=False, accent=theme.SIGNAL):
        self.timeline.stop()
        self.closing = closing
        self.accent = accent
        self.timeline.setDuration(CLOSE_MS if closing else OPEN_MS)
        self.setEnabled(True)
        self.timeline.start()

    def _finish(self):
        self.setEnabled(False)

    def draw(self, painter):
        t = float(self.timeline.currentValue() or 0.0)
        presence = 1 - theme.ease_in_out(t) if self.closing else theme.spring(t, damping=0.9)
        if presence <= 0:
            return
        origin = QPoint()
        pixmap = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, origin)
        if pixmap.isNull():
            return
        scale = pixmap.devicePixelRatio()
        lift = round(6 * (1 - presence) * scale) / scale
        painter.save()
        painter.setOpacity(painter.opacity() * min(1, presence))
        draw_reveal(
            painter,
            pixmap,
            t,
            closing=self.closing,
            accent=self.accent,
            offset=QPointF(origin) + QPointF(0, lift),
        )
        painter.restore()
