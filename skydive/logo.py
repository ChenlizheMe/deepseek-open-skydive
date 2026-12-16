"""The Skydive mark: a white agent cursor inside a luminous 3D wireframe/faceted cube.

Stark and flat at tray sizes: an ink-black tile, thin signal-green geometry and
one white shape. Atop the Dynamic Island, the enlarged floating emblem renders
as a rotating 3D obsidian-emerald crystal cube with lit facets, multi-layered
signal-green bloom and glare, and the luminous white agent cursor suspended inside.
Everything is vector, painted at the destination pixel ratio; glows are rendered
once through the shared float bloom and cached.
"""

from functools import lru_cache
from itertools import product
from math import ceil, cos, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)

from . import bloom, theme

ACCENT = theme.SIGNAL
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
YAW, PITCH = 38.0, -24.0
EMBLEM_SIZE = 54.0
_EMBLEM_STEPS = 48

VERTICES = tuple(product((-1, 1), repeat=3))
EDGES = tuple(
    (a, b) for a in range(8) for b in range(a + 1, 8) if (a ^ b).bit_count() == 1
)
# Six quad faces (vertex indices + outward 3D unit normal).
FACES = (
    ((0, 1, 3, 2), (-1.0, 0.0, 0.0)),
    ((4, 6, 7, 5), (1.0, 0.0, 0.0)),
    ((0, 4, 5, 1), (0.0, -1.0, 0.0)),
    ((2, 3, 7, 6), (0.0, 1.0, 0.0)),
    ((0, 2, 6, 4), (0.0, 0.0, -1.0)),
    ((1, 5, 7, 3), (0.0, 0.0, 1.0)),
)


def project(center: QPointF, size: float, yaw=YAW, pitch=PITCH):
    """Project the unit cube with mild perspective. Returns points and depths."""
    yaw, pitch = radians(yaw), radians(pitch)
    cy, sy_rot = cos(yaw), sin(yaw)
    cp, sp_rot = cos(pitch), sin(pitch)
    raw = []
    for x, y, z in VERTICES:
        sx = x * cy - z * sy_rot
        sz = x * sy_rot + z * cy
        sy = y * cp - sz * sp_rot
        depth = y * sp_rot + sz * cp
        k = 6.0 / (6.0 - depth)
        raw.append((sx * k, sy * k, depth))
    # Fit the silhouette of the resting pose so turning never changes scale.
    unit = size / 2 / 1.86
    return [QPointF(center.x() + x * unit, center.y() + y * unit) for x, y, _ in raw], [
        d for _, _, d in raw
    ]


def _rotated_faces(yaw=YAW, pitch=PITCH):
    """Classify and light the 6 faces in camera space (camera at z = +6)."""
    yaw_r, pitch_r = radians(yaw), radians(pitch)
    cy, sy_rot = cos(yaw_r), sin(yaw_r)
    cp, sp_rot = cos(pitch_r), sin(pitch_r)
    front, back = [], []
    for indices, (nx, ny, nz) in FACES:
        rnx = nx * cy - nz * sy_rot
        rnz = nx * sy_rot + nz * cy
        rny = ny * cp - rnz * sp_rot
        rdepth = ny * sp_rot + rnz * cp
        lit = max(0.0, min(1.0, -0.38 * rnx - 0.68 * rny + 0.62 * rdepth))
        if 6.0 * rdepth - 1.0 > 0.0:
            front.append((rdepth, indices, lit))
        else:
            back.append((rdepth, indices, lit))
    front.sort(key=lambda item: item[0])
    back.sort(key=lambda item: item[0])
    return front, back


def _cube(p: QPainter, center: QPointF, size: float, yaw, accent, width, *, faces=True):
    points, depth = project(center, size, yaw)
    near, far = max(depth), min(depth)
    if faces:
        # The three faces nearest the viewer carry a faint ink-green film.
        hull = QPolygonF()
        for index in _silhouette(points):
            hull.append(points[index])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.tint(accent, 16))
        p.drawPolygon(hull)
    for a, b in sorted(EDGES, key=lambda e: depth[e[0]] + depth[e[1]]):
        t = ((depth[a] + depth[b]) / 2 - far) / max(1e-6, near - far)
        color = theme.mix(theme.tint(accent, 70), theme.mix(accent, theme.HOT, 0.25), t)
        p.setPen(
            QPen(
                color,
                width * (0.75 + 0.25 * t),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        p.drawLine(points[a], points[b])


def _faceted_cube(
    p: QPainter,
    center: QPointF,
    size: float,
    yaw: float,
    accent: str,
    width: float,
    *,
    energy: float = 0.55,
):
    """3D obsidian-emerald crystal cube with lit facets and specular front edges."""
    points, depth = project(center, size, yaw)
    near, far = max(depth), min(depth)
    sky = theme.secondary(accent)
    front, _back = _rotated_faces(yaw)

    # 1. Deep obsidian crystal backing inside the silhouette so the glowing cube
    #    and white cursor remain vivid over both dark and bright white windows.
    hull = QPolygonF([points[i] for i in _silhouette(points)])
    p.setPen(Qt.PenStyle.NoPen)
    core_grad = QLinearGradient(
        center.x() - size * 0.35,
        center.y() - size * 0.42,
        center.x() + size * 0.35,
        center.y() + size * 0.44,
    )
    core_grad.setColorAt(0.0, theme.tint(theme.mix("#031B1A", accent, 0.13), 238))
    core_grad.setColorAt(0.55, theme.tint("#04101D", 238))
    core_grad.setColorAt(1.0, theme.tint("#020810", 244))
    p.setBrush(core_grad)
    p.drawPolygon(hull)

    # 2. Subtle x-ray rear wireframe edges seen through the dark glacier crystal.
    front_edges = set()
    for _, indices, _ in front:
        for idx in range(4):
            u, v = indices[idx], indices[(idx + 1) % 4]
            front_edges.add((min(u, v), max(u, v)))

    for a, b in sorted(EDGES, key=lambda e: depth[e[0]] + depth[e[1]]):
        if (a, b) not in front_edges:
            t = ((depth[a] + depth[b]) / 2 - far) / max(1e-6, near - far)
            p.setPen(
                QPen(
                    theme.tint(accent, 48 + 46 * t),
                    width * 0.78,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            p.drawLine(points[a], points[b])

    # 3. Directional 3D facet shading on the three visible front faces (cobalt-ice refraction).
    for _, indices, lit in front:
        quad = QPolygonF([points[i] for i in indices])
        p0, p2 = points[indices[0]], points[indices[2]]
        face_grad = QLinearGradient(p0, p2)
        sheen = (0.12 + 0.28 * lit) * (0.84 + 0.26 * energy)
        light = sky if quad.boundingRect().center().x() > center.x() else accent
        face_grad.setColorAt(0.0, theme.tint(theme.mix("#041921", light, sheen), 132 + 64 * lit))
        face_grad.setColorAt(1.0, theme.tint(theme.mix("#030D12", light, sheen * 0.22), 124))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(face_grad)
        p.drawPolygon(quad)

    # 4. Luminous front wireframe edges + hot ice-mint specular glints on near ridges.
    hot = QColor("#FFFFFF")
    spectrum = _edge_gradient(center, size, accent)
    for a, b in sorted(front_edges, key=lambda e: depth[e[0]] + depth[e[1]]):
        t = ((depth[a] + depth[b]) / 2 - far) / max(1e-6, near - far)
        edge_color = QBrush(spectrum) if t < 0.74 else QBrush(theme.tint(hot, 226))
        p.setPen(
            QPen(
                edge_color,
                width * (1.02 + 0.40 * t),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        p.drawLine(points[a], points[b])

    # 5. Subtle specular vertex spark on the closest 3D corner.
    nearest = max(range(len(points)), key=lambda i: depth[i])
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(theme.tint(hot, round(155 + 75 * energy)))
    p.drawEllipse(points[nearest], width * 0.95, width * 0.95)


def _silhouette(points):
    """Convex hull indices in drawing order (gift wrapping over eight points)."""
    start = min(range(len(points)), key=lambda i: (points[i].x(), points[i].y()))
    hull, current = [], start
    while True:
        hull.append(current)
        candidate = (current + 1) % len(points)
        for index in range(len(points)):
            a, b, c = points[current], points[candidate], points[index]
            cross = (b.x() - a.x()) * (c.y() - a.y()) - (b.y() - a.y()) * (c.x() - a.x())
            if cross < 0:
                candidate = index
        current = candidate
        if current == start or len(hull) > 8:
            return hull


@lru_cache(maxsize=32)
def _cursor_path(size: float) -> QPainterPath:
    """A rounded, solid arrow centred optically on the rotating cube."""
    # Keep the short stem legible when the entire glyph is only seven pixels tall.
    small = max(0.0, min(1.0, (32 - size) / 16))
    stem = 10 + 2.1 * small
    path = QPainterPath(QPointF(-3.6, 7.4))
    path.cubicTo(-1.8, 3.6, 1.8, 3.6, 3.6, 7.4)
    path.lineTo(35, 72)
    path.cubicTo(37.4, 77, 34.8, 79.8, 29.7, 77.6)
    path.lineTo(stem + 3, 70.2)
    path.quadTo(stem, 68.9, stem, 72.3)
    path.lineTo(stem, 95)
    path.quadTo(stem, 100, stem - 5, 100)
    path.lineTo(5 - stem, 100)
    path.quadTo(-stem, 100, -stem, 95)
    path.lineTo(-stem, 72.3)
    path.quadTo(-stem, 68.9, -stem - 3, 70.2)
    path.lineTo(-29.7, 77.6)
    path.cubicTo(-34.8, 79.8, -37.4, 77, -35, 72)
    path.closeSubpath()

    unit = size * 0.525 / 100
    transform = QTransform()
    transform.translate(-size * 0.014, -size * 0.024)
    transform.rotate(-35)
    transform.scale(unit, unit)
    transform.translate(0, -54)
    return transform.map(path)


def _emission(size, scale, center, extent, yaw, accent, width):
    image = theme.blank(size, size, scale)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _cube(p, center, extent, yaw, accent, width * 1.3, faces=False)
    return image


def _edge_gradient(center, size, accent):
    span = QPointF(size * 0.28, size * 0.08)
    beam = QLinearGradient(center - span, center + span)
    beam.setColorAt(0, QColor(accent))
    beam.setColorAt(0.5, theme.mix(accent, "#FFFFFF", 0.78))
    beam.setColorAt(1, QColor(theme.secondary(accent)))
    return beam


@lru_cache(maxsize=96)
def _emblem_halo(size_q: float, step: int, scale_q: float, accent: str):
    """Scatter only the exposed ridges. Dark faces emit no light."""
    span = size_q + 2 * ceil(size_q * 0.68)
    center = QPointF(span / 2, span / 2)
    yaw = YAW + 90.0 * (step / _EMBLEM_STEPS)
    emission = theme.blank(span, span, scale_q)
    points, _ = project(center, size_q, yaw)
    rim = QPolygonF([points[i] for i in _silhouette(points)])
    with QPainter(emission) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(_edge_gradient(center, size_q, accent), max(1.8, size_q * 0.054))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolygon(rim)
    halo = bloom.postprocess(emission, 1.0, halo_only=True)
    if halo is None:
        halo = theme.bloom(emission, radii=(1.1, 3.1, 7.5), weights=(0.9, 0.65, 0.48))
    return halo


def _frame(p: QPainter, rect: QRectF, accent, size):
    """Control-room registration marks and a solid label tab."""
    inset = rect.adjusted(size * 0.085, size * 0.085, -size * 0.085, -size * 0.085)
    tick = size * 0.075
    p.setPen(QPen(theme.tint(accent, 120), max(1.0, size / 96)))
    for corner, dx, dy in (
        (inset.topLeft(), 1, 1),
        (inset.topRight(), -1, 1),
        (inset.bottomLeft(), 1, -1),
        (inset.bottomRight(), -1, -1),
    ):
        p.drawLine(corner, corner + QPointF(tick * dx, 0))
        p.drawLine(corner, corner + QPointF(0, tick * dy))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(accent))
    p.drawRect(
        QRectF(inset.left() + tick * 1.5, inset.top() - size * 0.012, size * 0.14, size * 0.024)
    )


@lru_cache(maxsize=48)
def render_icon(size: int, scale: float = 1.0, accent: str = ACCENT):
    """Return the complete mark as a premultiplied image at `scale`."""
    small = size <= 24
    rect = QRectF(0, 0, size, size)
    inset = size * (0.0 if small else 0.04)
    tile = rect.adjusted(inset, inset, -inset, -inset)
    center = tile.center() + QPointF(0, size * 0.01)
    extent = tile.width() * (0.86 if small else 0.74)
    width = 1.0 if small else max(1.0, size / 88)
    glow = theme.bloom(
        _emission(size, scale, center, extent, YAW, accent, width),
        radii=tuple(r * size / 64 for r in (1.2, 3.2, 7.5)),
        weights=(0.72, 0.58, 0.45),
        gain=0.82 if small else 1.05,
    )
    image = theme.blank(size, size, scale)
    radius = tile.width() * (0.22 if small else 0.20)
    with QPainter(image) as p:
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.INK))
        p.drawRoundedRect(tile, radius, radius)
        p.save()
        p.setClipPath(theme.rounded(tile, radius))
        p.drawImage(QPointF(), glow)
        p.restore()
        _cube(p, center, extent, YAW, accent, width, faces=not small)
        _white_cursor(p, center, extent, accent)
        if not small:
            p.setPen(QPen(theme.tint(accent, 46), max(1.0, size / 128)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            half = max(1.0, size / 128) / 2
            p.drawRoundedRect(tile.adjusted(half, half, -half, -half), radius, radius)
    return image


@lru_cache(maxsize=32)
def _cursor_glow(size, scale, accent):
    """Blur the actual white silhouette. Keep the crisp fill out of the blur."""
    radius = ceil(size * 0.62 * scale) / scale
    side = radius * 2
    source = theme.blank(side, side, scale)
    with QPainter(source) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(radius, radius)
        p.fillPath(_cursor_path(size), Qt.GlobalColor.white)

    # Reduce spill at tray sizes so the notches do not fill with light.
    strength = min(1.0, max(0.0, (size * scale - 26) / 42))
    outer = theme.bloom(
        source, radii=(max(1.25, size * 0.097),), weights=(1.0,), gain=0.47 + 0.15 * strength
    )
    inner = theme.bloom(
        source, radii=(max(0.65, size * 0.028),), weights=(1.0,), gain=0.36 + 0.32 * strength
    )
    with QPainter(outer) as p:
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillRect(QRectF(0, 0, side, side), theme.mix(accent, "#FFFFFF", 0.65))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.drawImage(QPointF(), inner)
    return outer


def _white_cursor(p: QPainter, center: QPointF, size: float, accent: str):
    scale = p.device().devicePixelRatioF() if p.device() else 1.0
    glow = _cursor_glow(round(size * 4) / 4, round(scale * 100) / 100, QColor(accent).name())
    radius = glow.width() / (2 * glow.devicePixelRatioF())
    p.drawImage(center - QPointF(radius, radius), glow)
    p.fillPath(_cursor_path(round(size * 4) / 4).translated(center), Qt.GlobalColor.white)


def draw_logo(painter: QPainter, center: QPointF, size: float, phase: float = 0.0, *, accent: str):
    """The compact mark: a turning wire cube around a white cursor within `size x size`.

    The cube has 90-degree symmetry, so a quarter turn per cycle loops seamlessly.
    """
    if size <= 0:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    _cube(painter, center, size, YAW + 90 * (phase % 1.0), accent, 1.0, faces=True)
    _white_cursor(painter, center, size, accent)
    painter.restore()


def warm_up(scale):
    """Cache rotating ridge textures before the animation clock starts."""
    scale = round(scale * 100) / 100
    accent = ACCENT.lower()
    _cursor_glow(round(EMBLEM_SIZE * 0.88 * 4) / 4, scale, accent)
    for step in range(_EMBLEM_STEPS):
        _emblem_halo(EMBLEM_SIZE, step, scale, accent)


def draw_emblem(
    painter: QPainter,
    center: QPointF,
    size: float,
    phase: float = 0.0,
    *,
    accent: str = ACCENT,
    energy: float = 0.55,
    glow: bool = True,
):
    """Enlarged floating 3D faceted/wireframe Cube emblem centered atop the Dynamic Island."""
    if size <= 0:
        return
    painter.save()
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
    )
    base_opacity = painter.opacity()
    scale = painter.device().devicePixelRatioF() if painter.device() else 1.0
    scale_q = round(scale * 100) / 100
    size_q = round(size * 2) / 2
    accent_hex = QColor(accent).name()
    cycle = phase % 1.0
    yaw = YAW + 90.0 * cycle

    if glow:
        step = round(cycle * _EMBLEM_STEPS) % _EMBLEM_STEPS
        halo = _emblem_halo(size_q, step, scale_q, accent_hex)
        half_w = halo.width() / (2 * halo.devicePixelRatioF())
        half_h = halo.height() / (2 * halo.devicePixelRatioF())
        painter.setOpacity(base_opacity * min(1.0, 0.78 + 0.28 * energy))
        painter.drawImage(center - QPointF(half_w, half_h), halo)
        painter.setOpacity(base_opacity)

    stroke = max(1.05, size / 46.0)
    _faceted_cube(painter, center, size, yaw, accent_hex, stroke, energy=energy)
    _white_cursor(painter, center, size * 0.88, accent_hex)
    painter.restore()


@lru_cache(maxsize=1)
def tray_icon():
    icon = QIcon()
    # Physical sizes only: 24 px and smaller artwork drops the frame and echo.
    for size in ICON_SIZES:
        icon.addPixmap(QPixmap.fromImage(render_icon(size, 1.0)))
    return icon


def brand_pixmap(size: int, scale: float) -> QPixmap:
    pixmap = QPixmap.fromImage(render_icon(size, scale))
    pixmap.setDevicePixelRatio(scale)
    return pixmap
