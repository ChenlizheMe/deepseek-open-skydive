"""One renderer for the desktop, browser and preferences preview."""

from math import atan2, cos, sin, tau

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPolygonF

from .drawing import PALETTE
from .island import CENTER, Glass, font, line
from .skins import skin_for


def pen(color, width):
    return QPen(
        QColor(color),
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


class Renderer:
    def __init__(self, painter, width, height, preferences):
        self.painter = painter
        self.width = width
        self.height = height
        self.size = preferences.font_size
        self.skin = skin_for(preferences.skin)
        self.accent = self.skin.accent
        self.painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )

    def line(self, *args, **kwargs):
        line(*args, family=self.skin.family, **kwargs)

    def tone(self, name, default):
        return PALETTE.get(name, name or default)

    def point(self, x, y):
        return QPointF((self.width - 1) * x / 1000, (self.height - 1) * y / 1000)

    def panel(self, anchor, width, height):
        width = min(width, self.width - 16)
        left = max(8, min(anchor.x(), self.width - width - 8))
        top = max(8, min(anchor.y(), self.height - height - 8))
        rect = QRectF(left, top, width, height)
        self.painter.setPen(Qt.PenStyle.NoPen)
        radius = 0 if self.skin.style == "直角" else self.skin.corners
        for i in range(10 if self.skin.shadow else 0, 0, -1):
            self.painter.setBrush(QColor(5, 11, 18, 10 - i))
            self.painter.drawRoundedRect(rect.adjusted(-i, 4 - i, i, 4 + i), radius + i, radius + i)
        surface = QColor(self.skin.surface)
        surface.setAlphaF(self.skin.alpha / 100)
        self.painter.setBrush(surface)
        if self.skin.style == "细线":
            self.painter.setPen(pen(self.accent, 1))
        self.painter.drawRoundedRect(rect, radius, radius)
        self.painter.translate(left, top)
        return width

    def paint(self, scene):
        for item in scene:
            self.painter.save()
            try:
                color = self.tone(item.color, self.accent)
                if item.name in ("text", "label", "checklist", "sheet", "disk", "ticks"):
                    self.primitive(item.name, item.args, item.color)
                elif item.name in (
                    "ring",
                    "arrow",
                    "line",
                    "path",
                    "curve",
                    "ellipse",
                    "highlight",
                    "polygon",
                    "rect",
                ):
                    self.stroke(item.name, item.args, color)
                else:
                    self.readout(item.name, item.args, color)
            finally:
                self.painter.restore()

    def primitive(self, name, args, tone):
        p = self.painter
        anchor = self.point(*args[:2])
        color = self.tone(tone, self.skin.surface if name == "sheet" else self.skin.text)
        if name == "sheet":
            size = self.point(*args[2:])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(anchor, anchor + size), 3, 3)
        elif name in ("disk", "ticks"):
            radius = min(self.width, self.height) * args[2] / 1000
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            if name == "disk":
                p.drawEllipse(anchor, radius, radius)
            else:
                count = args[3]
                for index in range(count):
                    major = index % max(1, count // 4) == 0
                    delta = QPointF(sin(index * tau / count), -cos(index * tau / count))
                    p.setPen(pen(color, 3.0 if major else 1.25))
                    p.drawLine(
                        anchor + delta * radius * 0.95,
                        anchor + delta * radius * (0.78 if major else 0.87),
                    )
        elif name == "checklist":
            for index, entry in enumerate(args[2]):
                center = anchor + QPointF(8, 12 + index * (self.size + 12))
                p.setPen(pen(color, 1.2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, 6.8, 6.8)
                if index < args[3]:
                    p.setPen(pen(color, 1.7))
                    p.drawPolyline(
                        QPolygonF(
                            [
                                center + QPointF(-3, 0),
                                center + QPointF(-1, 2),
                                center + QPointF(3, -3),
                            ]
                        )
                    )
                self.caption(center + QPointF(15, -self.size * 0.8), entry, self.size, color)
        else:
            size = args[2] if name == "text" else self.size
            self.caption(anchor, args[-1], size, color)

    def caption(self, anchor, text, size, color):
        metrics = QFontMetrics(font(size, family=self.skin.family))
        width = min(self.width - 12, metrics.horizontalAdvance(text) + 5)
        box = QRectF(
            min(anchor.x(), self.width - width - 5),
            min(anchor.y(), self.height - size * 1.65),
            width,
            size * 1.65,
        )
        if color == PALETTE["white"]:
            self.line(self.painter, box.translated(0, 1), text, size, "#64050C14")
        self.line(self.painter, box, text, size, color)

    def stroke(self, name, args, color):
        p = self.painter
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen(color, self.skin.stroke))
        if name == "ring":
            center = self.point(*args[:2])
            radius = min(self.width, self.height) * args[2] / 1000
            p.drawEllipse(center, radius, radius)
            return
        if name in ("ellipse", "rect", "highlight"):
            corner = self.point(*args[:2])
            box = QRectF(corner, corner + self.point(*args[2:]))
            if name == "ellipse":
                p.drawEllipse(box)
            elif name == "highlight":
                tint = QColor(color)
                tint.setAlphaF(0.30)
                p.fillRect(box, tint)
            else:
                p.drawRoundedRect(box, self.skin.corners, self.skin.corners)
            return
        if name == "curve":
            path = QPainterPath(self.point(*args[:2]))
            path.cubicTo(self.point(*args[2:4]), self.point(*args[4:6]), self.point(*args[6:]))
            p.drawPath(path)
            return
        points = args[0] if name in ("path", "polygon") else (args[:2], args[2:])
        path = [self.point(*point) for point in points]
        if name == "polygon":
            p.setBrush(QColor(color))
            p.drawPolygon(QPolygonF(path))
            return
        if name == "arrow":
            a, b = path
            angle = atan2(b.y() - a.y(), b.x() - a.x())
            for delta in (-0.49, 0.49):
                tip = b - QPointF(cos(angle + delta) * 13, sin(angle + delta) * 13)
                path.extend([tip, b])
        p.drawPolyline(QPolygonF(path))

    def readout(self, name, args, color):
        p = self.painter
        x, y, title, *data = args
        anchor = self.point(x, y)
        size = self.size
        row = size + 14
        measure = QFontMetrics(font(size, family=self.skin.family)).horizontalAdvance
        if name == "score":
            a, other, b = data
            side = max(72, measure(title) + 12, measure(other) + 12)
            width = self.panel(anchor, min(520, 2 * side + 124), row + 22)
            middle = width / 2
            self.line(
                p, QRectF(10, 0, middle - 68, row + 22), title, size, self.skin.ink, align=CENTER
            )
            self.line(
                p,
                QRectF(middle - 58, 0, 116, row + 22),
                f"{a} : {b}",
                size + 3,
                color,
                mono=True,
                align=CENTER,
            )
            self.line(
                p,
                QRectF(middle + 58, 0, middle - 68, row + 22),
                other,
                size,
                self.skin.ink,
                align=CENTER,
            )
            return
        if name == "card":
            rows = data[0]
            width = min(480, max(214, measure(title) + 52, max(map(measure, rows)) + 52))
            height = row * (len(rows) + 1) + 20
        elif name == "bars":
            rows, values = data
            width = max(280, size * 18)
            height = row * (len(rows) + 1) + 20
        else:
            width = max(260, size * 17)
            height = row + 106
        width = self.panel(anchor, width, height)
        p.setFont(font(size, family=self.skin.family))
        self.line(p, QRectF(18, 12, width - 36, row), title, size, self.skin.ink)
        if name == "trend":
            self.trend(data[0], color, row, width)
            return
        for index, text in enumerate(rows):
            top = 12 + (index + 1) * row
            if name == "card":
                self.line(p, QRectF(18, top, width - 36, row), text, size - 1, self.skin.muted)
                continue
            axis = int(width * 0.3)
            self.line(p, QRectF(18, top, axis - 23, row), text, size - 2, self.skin.muted)
            bar = QRectF(axis, top + row / 2 - 2, width - axis - 80, 4)
            p.setPen(Qt.PenStyle.NoPen)
            rail = QColor(self.skin.muted)
            rail.setAlpha(62)
            p.setBrush(rail)
            p.drawRoundedRect(bar, 2, 2)
            bar.setWidth(bar.width() * values[index] / (max(values) or 1))
            p.setBrush(QColor(color))
            p.drawRoundedRect(bar, 2, 2)
            self.line(
                p,
                QRectF(width - 72, top, 60, row),
                f"{values[index]:g}",
                size - 3,
                self.skin.ink,
                mono=True,
                align=CENTER,
            )

    def trend(self, values, color, row, width):
        p = self.painter
        low, high = min(values), max(values)
        points = QPolygonF()
        for i, value in enumerate(values):
            x = 18 + (width - 36) * i / (len(values) - 1)
            ratio = (value - low) / (high - low) if high != low else 0.5
            points.append(QPointF(x, row + 68 - ratio * 42))
        p.setPen(pen(color, self.skin.stroke))
        p.drawPolyline(points)
        self.line(
            p,
            QRectF(18, row + 70, width - 36, 30),
            f"{low:g}  —  {high:g}",
            13,
            self.skin.muted,
            mono=True,
        )


def render_image(scene, width, height, preferences):
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        Renderer(painter, width, height, preferences).paint(scene)
    return image


def png_base64(image):
    payload = QByteArray()
    buffer = QBuffer(payload)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(payload.toBase64()).decode("ascii")


class Canvas(Glass):
    def __init__(self):
        super().__init__()
        self.scene = ()

    def display(self, screen, scene, preferences, bounds=None):
        self.scene = scene
        self.preferences = preferences
        self.setScreen(screen)
        self.setGeometry(bounds if bounds is not None else screen.geometry())
        self.show()
        self.update()

    def clear(self):
        self.hide()
        self.scene = ()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            Renderer(painter, self.width(), self.height(), self.preferences).paint(self.scene)
