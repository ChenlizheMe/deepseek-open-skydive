"""Geometry and cached, pixel-aligned optical layers for both islands."""

from functools import lru_cache
from math import ceil, cos, exp, tau

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from . import bloom, theme

OUTER = 20
LISTEN_HEIGHT = 30
STATUS_HEIGHT = 36
INPUT_HEIGHT = 38
INPUT_WIDTH = 540
BOTTOM_MARGIN = 41
FRAME_MS = 16


def warm_up():
    """Prepare the default typeface and surfaces before the first hotkey."""
    from . import composer_light, logo, radiance
    from .skins import RESONANCE

    screen = QGuiApplication.primaryScreen()
    scale = screen.devicePixelRatio() if screen else 1.0
    QFontMetricsF(theme.font(15, family=RESONANCE.family)).horizontalAdvance("00:00 正在处理")
    for radius in (LISTEN_HEIGHT / 2, STATUS_HEIGHT / 2, INPUT_HEIGHT / 2, RESONANCE.radius):
        surface(radius, RESONANCE, 96, scale)
    logo.warm_up(scale)
    radiance.warm_up(RESONANCE.accent)
    composer_light.warm_up(RESONANCE.accent)


def input_rect(bounds):
    width = min(INPUT_WIDTH + 2 * OUTER, bounds.width() - 24)
    dest = QRect(0, 0, width, INPUT_HEIGHT + 2 * OUTER)
    dest.moveLeft(bounds.left() + (bounds.width() - dest.width()) // 2)
    dest.moveBottom(bounds.bottom() - BOTTOM_MARGIN)
    return dest


def status_rect(bounds, width, height, bottom, target=None):
    """Reserve the input row even while hidden. Longer messages grow away from the edge."""
    dest = QRect(0, 0, round(width) + 2 * OUTER, round(height) + 2 * OUTER)
    dest.moveLeft(bounds.left() + (bounds.width() - dest.width()) // 2)
    top = bounds.top() + 4
    lower = max(top, input_rect(bounds).top() - dest.height())
    dest.moveTop(lower if bottom else top)
    if target is not None and dest.adjusted(-24, -24, 24, 24).contains(target):
        dest.moveTop(top if bottom else lower)
    return dest


def pulse(age, *, since_edit=None):
    """A calm, slow rise and fall in bloom intensity, with a gentle response to typing."""
    if age is None:
        return 0.0, 0.58
    phase = (age / 2.6) % 1.0
    energy = 0.54 - 0.30 * cos(tau * phase)
    if since_edit is not None:
        energy += 0.44 * exp(-max(0, since_edit) / 0.22)
    return phase, min(1.0, energy)


def outline(rect, radius):
    """The clipping mask and the nine-slice body share one continuous curve."""
    r = min(radius, rect.width() / 2, rect.height() / 2)
    edge = QPainterPath()
    edge.addRoundedRect(rect, r, r)
    return edge


class Surface:
    """Nine-slice optical layers. Only a single neutral pixel stretches along each rail."""

    def __init__(self, radius, skin, opacity, scale):
        self.radius = radius
        self.scale = scale
        self.skin = skin
        # Extra horizontal space lets the corner light die out before the stretch.
        self.x_edge = ceil((OUTER + 48) * scale)
        self.y_edge = ceil((OUTER + max(radius, LISTEN_HEIGHT / 2)) * scale)
        width, height = (2 * self.x_edge + 1) / scale, (2 * self.y_edge + 1) / scale
        self.base = theme.blank(width, height, scale)
        self.light = theme.blank(width, height, scale)
        rect = QRectF(OUTER, OUTER, width - 2 * OUTER, height - 2 * OUTER)
        self._paint_base(rect, opacity)
        self._paint_light(rect)

    def _paint_base(self, rect, opacity):
        path = outline(rect, self.radius)
        if self.skin.shadow:
            shade = theme.blank(*self._size(), self.scale)
            with QPainter(shade) as p:
                p.fillPath(path.translated(0, 2), QColor("#000000"))
            self.base = theme.bloom(shade, radii=(3, 7), weights=(0.23, 0.22))
        skin = self.skin
        with QPainter(self.base) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            body = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            alpha = round(opacity * 2.55)
            body.setColorAt(0, theme.tint(theme.mix(skin.island, skin.voice, 0.065), alpha))
            body.setColorAt(0.42, theme.tint(skin.island, alpha))
            body.setColorAt(1, theme.tint(theme.mix(skin.island, "#01050A", 0.34), alpha))
            p.fillPath(path, body)
            reflection = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            reflection.setColorAt(0, theme.tint(skin.voice, 62))
            reflection.setColorAt(0.48, theme.tint(skin.accent, 22))
            reflection.setColorAt(1, theme.tint(skin.accent, 46))
            p.strokePath(
                outline(rect.adjusted(0.5, 0.5, -0.5, -0.5), self.radius), QPen(reflection, 0.85)
            )

    def _size(self):
        return self.base.width() / self.scale, self.base.height() / self.scale

    def _rails(self, p, rect, *, emitting):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for leading in (True, False):
            accent = self.skin.accent if leading else theme.secondary(self.skin.accent)
            p.save()
            p.translate(rect.bottomLeft() if leading else rect.topRight())
            if not leading:
                p.scale(-1, -1)
                p.setOpacity(0.86)
            r = min(self.radius, rect.height() / 2)
            # The brightest strip hugs the glass, with its white caustic
            # confined to a short section on the bend.
            path = QPainterPath(QPointF(r, -rect.height()))
            if r:
                path.arcTo(0, -rect.height(), 2 * r, 2 * r, 90, 90)
            path.lineTo(0, -r)
            if r:
                path.arcTo(0, -2 * r, 2 * r, 2 * r, 180, 90)
            path.lineTo(40, 0)
            beam = QLinearGradient(0, -rect.height(), 10, 0)
            stops = (
                (0.16, 0, 0.0), (0.35, 160, 0.03), (0.58, 255, 0.62),
                (0.7, 255, 1.0), (0.83, 220, 0.25), (1.0, 0, 0.0),
            )
            for pos, alpha, hot in stops:
                color = theme.mix(accent, "#FFFFFF", hot * (0.12 if emitting else 1.0))
                beam.setColorAt(pos, theme.tint(color, alpha))
            p.strokePath(path, QPen(beam, 2.65 if emitting else 1.25))
            p.restore()

    def _paint_light(self, rect):
        inner = rect.adjusted(0.75, 0.75, -0.75, -0.75)
        if self.skin.shadow:
            emission = theme.blank(*self._size(), self.scale)
            with QPainter(emission) as p:
                self._rails(p, inner, emitting=True)
            spill = bloom.postprocess(emission, 1.0, halo_only=True)
            if spill is None:
                spill = theme.bloom(emission, radii=(2, 5, 9), weights=(1, 0.84, 0.64))
            with QPainter(self.light) as p:
                p.drawImage(QPointF(), spill)
        with QPainter(self.light) as p:
            self._rails(p, inner, emitting=False)

    def _axis(self, start, length, edge):
        scale = self.scale
        origin = round((start - OUTER) * scale)
        span = round((length + 2 * OUTER) * scale)
        cap = min(edge, span // 2)
        yield origin / scale, cap / scale, 0, cap
        if span > 2 * cap:
            yield (origin + cap) / scale, (span - 2 * cap) / scale, edge, 1
        yield (origin + span - cap) / scale, cap / scale, 2 * edge + 1 - cap, cap

    def _slices(self, rect: QRectF):
        xs = self._axis(rect.left(), rect.width(), self.x_edge)
        ys = tuple(self._axis(rect.top(), rect.height(), self.y_edge))
        for x, w, sx, sw in xs:
            for y, h, sy, sh in ys:
                yield QRectF(x, y, w, h), QRectF(sx, sy, sw, sh)

    def draw(self, p: QPainter, rect: QRectF, energy=0.5, presence=1.0, *, rim=True):
        """Draw the capsule whose body occupies `rect` in logical coordinates."""
        p.save()
        # Partial repaints at fractional DPI can start on half a physical pixel.
        matrix = p.deviceTransform()
        p.translate(
            (round(matrix.dx()) - matrix.dx()) / self.scale,
            (round(matrix.dy()) - matrix.dy()) / self.scale,
        )
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.setOpacity(p.opacity() * presence)
        slices = tuple(self._slices(rect))
        for target, source in slices:
            p.drawImage(target, self.base, source)
        if rim:
            p.setOpacity(p.opacity() * (0.72 + 0.28 * energy))
            for target, source in slices:
                p.drawImage(target, self.light, source)
        p.restore()


@lru_cache(maxsize=16)
def _surface(radius, skin, opacity, scale):
    return Surface(radius, skin, opacity, scale)


def surface(radius, skin, opacity, scale):
    return _surface(round(radius * 4) / 4, skin, opacity, round(scale * 100) / 100)
