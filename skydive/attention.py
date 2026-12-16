"""Optional, non-interactive indication of the one screen being observed."""

import asyncio
from contextlib import asynccontextmanager

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QRect, QRectF, QVariantAnimation
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPolygonF

from .island import Glass
from .skins import RESONANCE

DEPTH = 20


def edge_rects(bounds):
    """Qt screen geometry is in logical pixels, including negative monitor origins."""
    x, y, width, height = bounds.getRect()
    d = min(DEPTH, width // 3, height // 3)
    return (
        QRect(x, y, width, d),
        QRect(x + width - d, y + d, d, height - 2 * d),
        QRect(x, y + height - d, width, d),
        QRect(x, y + d, d, height - 2 * d),
    )


def _wash(painter, length, depth):
    # A single hairline over a graphite shadow remains visible on a light desktop.
    shade = QColor(RESONANCE.island)
    for width, alpha in ((12, 6), (7, 10), (4, 16), (2, 26)):
        shade.setAlpha(alpha)
        painter.fillRect(QRectF(0, 0, length, min(width, depth)), shade)
    light = QColor(RESONANCE.signal3)
    light.setAlpha(52)
    painter.fillRect(QRectF(0, 0, length, 1), light)


def _corner(painter, length, depth):
    """Short mint filaments with a soft glow restricted to the corners."""
    painter.save()
    painter.rotate(90)
    painter.scale(1, -1)
    _wash(painter, depth, depth)
    painter.restore()
    reach = min(78, length * 0.2)
    fold = QPolygonF(
        [
            QPointF(2.5, depth),
            QPointF(2.5, 12.5),
            QPointF(12.5, 2.5),
            QPointF(reach * 0.44, 2.5),
            QPointF(reach * 0.44 + 4, 6.5),
            QPointF(reach * 0.79, 6.5),
        ]
    )
    for color, alpha, width in ((RESONANCE.island, 91, 2.5), (RESONANCE.signal3, 175, 1)):
        ink = QColor(color)
        ink.setAlpha(alpha)
        painter.setPen(QPen(ink, width))
        painter.drawPolyline(fold)
    accent = QColor(RESONANCE.accent)
    for width, alpha in ((8, 13), (4, 36), (1.5, 226)):
        accent.setAlpha(alpha)
        painter.setPen(QPen(accent, width))
        painter.drawLine(QPointF(reach * 0.55, 2.5), QPointF(reach, 2.5))


class _Edge(Glass):
    """Four strips avoid a desktop-sized backing store, especially on HiDPI displays."""

    def __init__(self, index):
        super().__init__()
        self.index = index

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        length, depth = (h, w) if self.index % 2 else (w, h)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            origin = ((0, 0), (w, 0), (w, h), (0, h))[self.index]
            painter.translate(*origin)
            painter.rotate(90 * self.index)
            _wash(painter, length, depth)
            if self.index % 2:
                return
            _corner(painter, length, depth)
            painter.translate(length, 0)
            painter.scale(-1, 1)
            _corner(painter, length, depth)


class Attention(QObject):
    """Only allocate surfaces on first use, and stop animating after each transition."""

    def __init__(self):
        super().__init__()
        self.edges = ()
        self.screen = None
        self._geometry = None
        self._removed_conn = None
        self._suspensions = 0
        self._motion = True
        self._closing = False
        self._opacity = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(self._set_opacity)
        self._fade.finished.connect(self._settled)

    def _removed(self, screen):
        if self.screen is screen:
            self.clear(immediate=True)

    def _set_opacity(self, value):
        self._opacity = value
        for edge in self.edges:
            edge.setWindowOpacity(value)

    def _transition(self, goal):
        self._fade.stop()
        if not self._motion or self._opacity == goal:
            self._set_opacity(goal)
            self._settled()
            return
        self._fade.setStartValue(self._opacity)
        self._fade.setEndValue(goal)
        self._fade.setDuration(155 if goal else 195)
        self._fade.start()

    def _settled(self):
        if self._closing:
            self.clear(immediate=True)

    def _position(self):
        if self.screen is None:
            return
        for edge, box in zip(self.edges, edge_rects(self.screen.geometry())):
            edge.setScreen(self.screen)
            edge.setGeometry(box)

    def _show(self):
        if self._suspensions:
            return
        for edge in self.edges:
            edge.show()

    def show_on(self, screen, *, motion=True):
        if screen not in QGuiApplication.screens():
            self.clear(immediate=True)
            return
        if self.screen is screen and not self._closing:
            return
        if self.screen is not screen:
            self.clear(immediate=True)
            self.screen = screen
            app = QGuiApplication.instance()
            if app is not None and self._removed_conn is None:
                self._removed_conn = app.screenRemoved.connect(self._removed)
            self._geometry = screen.geometryChanged.connect(self._position)
            if not self.edges:
                self.edges = tuple(_Edge(index) for index in range(4))
            self._position()
            self._set_opacity(0.0)
            self._show()
        self._closing = False
        self._motion = motion
        self._transition(1.0)

    def clear(self, immediate=False):
        if self.screen is None:
            return
        if not immediate and self._motion and not self._suspensions:
            if not self._closing:
                self._closing = True
                self._transition(0.0)
            return
        self._fade.stop()
        self._closing = False
        self.screen = None
        if self._geometry is not None:
            QObject.disconnect(self._geometry)
            self._geometry = None
        if self._removed_conn is not None:
            QObject.disconnect(self._removed_conn)
            self._removed_conn = None
        for edge in self.edges:
            edge.hide()

    @asynccontextmanager
    async def suspended(self):
        """Keep screenshots clean when private filtering is unavailable."""
        if self.screen is None:
            yield
            return
        self._suspensions += 1
        try:
            if self._suspensions == 1:
                for edge in self.edges:
                    edge.hide()
            # Allow the compositor to present a clean frame before the grab.
            await asyncio.sleep(0.034)
            yield
        finally:
            self._suspensions -= 1
            if not self._suspensions and self.screen is not None and not self._closing:
                self._show()
