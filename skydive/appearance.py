"""Shared painted controls for the settings window."""

import sys
from string import Template

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStylePainter,
)

from . import theme
from .logo import brand_pixmap

FRAME = theme.VOID
PANEL = theme.DEEP
FIELD = theme.FIELD
LINE = theme.LINE
BORDER = theme.EDGE
HOVER = theme.RAISED
SELECTED = "#0B2942"
SELECTION = "#103D63"
TEXT = theme.TEXT
SECONDARY = theme.MUTED
ACCENT = theme.SIGNAL
MINT = theme.HOT


def chrome_palette():
    """Style Qt surfaces that don't use the widget stylesheet, including popups."""
    palette = QPalette()
    role = QPalette.ColorRole
    for kind, value in (
        (role.Window, PANEL),
        (role.WindowText, TEXT),
        (role.Base, FIELD),
        (role.AlternateBase, HOVER),
        (role.Text, TEXT),
        (role.PlaceholderText, SECONDARY),
        (role.Button, FIELD),
        (role.ButtonText, TEXT),
        (role.ToolTipBase, FIELD),
        (role.ToolTipText, TEXT),
        (role.Accent, ACCENT),
        (role.Highlight, SELECTION),
        (role.HighlightedText, TEXT),
        (role.Link, ACCENT),
        (role.LinkVisited, MINT),
        (role.Light, BORDER),
        (role.Midlight, LINE),
        (role.Mid, LINE),
        (role.Dark, FRAME),
        (role.Shadow, FRAME),
    ):
        palette.setColor(kind, QColor(value))
    for kind in (role.Text, role.WindowText, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, kind, QColor("#55748C"))
    return palette


def style_native_frame(window):
    """Use the same graphite for the Windows 11 non-client area and the sidebar."""
    if sys.platform != "win32" or sys.getwindowsversion().build < 22000:
        return
    import ctypes
    from ctypes import wintypes

    set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
    hwnd = wintypes.HWND(int(window.winId()))
    # DWMWA_BORDER_COLOR, DWMWA_CAPTION_COLOR and DWMWA_TEXT_COLOR use COLORREF.
    for attribute, color in ((34, LINE), (35, FRAME), (36, TEXT)):
        rgb = QColor(color)
        value = wintypes.DWORD(rgb.red() | rgb.green() << 8 | rgb.blue() << 16)
        set_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))


STYLE = Template("""
QWidget {
    font-family:$fonts,sans-serif;
    font-size:14px;
    color:$ink;
    selection-color:$ink;
    selection-background-color:$selection;
}
QDialog, QWidget#page, QScrollArea {background:$panel; border:none;}
QWidget#sidebar {background:$frame; border-right:1px solid $line;}
QListWidget {background:transparent; border:none; outline:none;}
QLabel#h1 {font-size:26px; font-weight:600; color:$ink;}
QLabel#eyebrow {
    font-family:"Cascadia Mono","JetBrains Mono","Consolas","Menlo",monospace;
    font-size:11px; letter-spacing:2px; color:$accent;
}
QLabel#brand {font-size:19px; font-weight:600; color:$ink; letter-spacing:1px;}
QLabel#brandsub {
    font-family:"Cascadia Mono","JetBrains Mono","Consolas","Menlo",monospace;
    font-size:10px; letter-spacing:1px; color:#5D839E;
}
QLabel#keycap {
    font-family:"Cascadia Mono","JetBrains Mono","Consolas","Menlo",monospace;
    font-size:11px; color:$mint; background:$surface; border:1px solid $border;
    border-radius:5px; padding:2px 6px;
}
QLabel#swatch, QLabel#aside {font-size:12px; color:$muted;}
QLabel#sub {color:$muted; font-size:13px;}
QLabel#error {color:$mint; font-size:13px;}
QFrame#rule {background:$line; border:none;}
QScrollBar:vertical {width:6px; background:transparent; margin:4px 0;}
QScrollBar::handle:vertical {background:#1E3F5C; border-radius:3px; min-height:24px;}
QScrollBar::handle:vertical:hover {background:#2C5B82;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
QComboBox, QLineEdit, QSpinBox, QPlainTextEdit {
    background:$surface;
    color:$ink;
    border:1px solid $border;
    border-radius:6px;
    padding:8px 12px;
    min-height:20px;
    placeholder-text-color:#6289A6;
}
QPlainTextEdit {padding:10px 12px;}
QPlainTextEdit#code {
    font-family:"Cascadia Mono","JetBrains Mono","Consolas","Menlo","DejaVu Sans Mono",monospace;
    font-size:13px;
    background:$frame;
}
QComboBox {padding-right:28px; combobox-popup:0;}
QComboBox::drop-down {border:none; width:26px;}
QComboBox::down-arrow {image:none;}
QSpinBox::up-button, QSpinBox::down-button {width:28px; background:transparent; border:none;}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QPlainTextEdit:hover {border-color:#2E658F;}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus {background:#0B2236; border-color:$accent;}
QComboBox QAbstractItemView, QMenu {
    background:$surface;
    color:$ink;
    selection-background-color:$selection;
    selection-color:$ink;
    border:1px solid $border;
    outline:none;
    padding:5px;
}
QMenu {min-width:132px; border-radius:6px;}
QMenu::item {
    padding:8px 14px;
    min-height:20px;
    border-radius:6px;
}
QMenu::item:selected {background:$selected; color:$mint;}
QMenu::separator {height:1px; background:$line; margin:5px 8px;}
QPushButton {
    color:$ink;
    background:$hover;
    border:1px solid $border;
    padding:8px 16px;
    border-radius:6px;
    min-height:20px;
}
QPushButton:hover {background:#153450; border-color:#2E658F;}
QPushButton:pressed {background:$surface;}
QPushButton#link {color:#AFC9DC; background:transparent; border-color:transparent; padding:6px 10px;}
QPushButton#link:hover {color:$ink; background:$hover;}
QPushButton#action:enabled {background:$selected; color:$mint; border-color:#286B9C;}
QPushButton#action:enabled:hover {background:$selection; border-color:$accent;}
QPushButton#action:enabled:pressed {background:$surface;}
QPushButton#primary {background:$accent; color:$frame; font-weight:600; padding:8px 24px; border-radius:6px; border-color:transparent;}
QPushButton#primary:hover {background:#7EE0FF;}
QPushButton#primary:pressed {background:#1DAEE8;}
QPushButton:focus, QPushButton#link:focus, QPushButton#primary:focus, QPushButton#action:enabled:focus {border-color:$mint;}
QPushButton:disabled {color:#587A94; background:$surface; border-color:$line;}
QProgressBar {background:$line; border:none; border-radius:2px;}
QProgressBar::chunk {background:$accent; border-radius:2px;}
QToolTip {background:$surface; color:$ink; border:1px solid $border; padding:6px; border-radius:6px;}
""").substitute(
    fonts=",".join(f'"{name}"' for name in theme.UI_FAMILIES),
    frame=FRAME,
    panel=PANEL,
    surface=FIELD,
    line=LINE,
    border=BORDER,
    selection=SELECTION,
    selected=SELECTED,
    hover=HOVER,
    ink=TEXT,
    muted=SECONDARY,
    accent=ACCENT,
    mint=MINT,
)


def brand_mark(scale=2.0):
    """The sidebar emblem, rendered directly at the window's pixel ratio."""
    return brand_pixmap(40, scale)


def rule():
    divider = QFrame()
    divider.setObjectName("rule")
    divider.setFixedHeight(1)
    return divider


def backdrop(p, rect, contours=False):
    """A quiet registration grid behind the live island sample."""
    p.save()
    box = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    path = theme.rounded(box, 6)
    p.setClipPath(path)
    p.fillPath(path, QColor(FRAME))
    if contours:
        p.setPen(QPen(QColor("#0C1B2A"), 0.7))
        for x in range(0, rect.width(), 24):
            p.drawLine(x, 0, x, rect.height())
        for y in range(0, rect.height(), 24):
            p.drawLine(0, y, rect.width(), y)
        p.setPen(QPen(QColor("#2C5270"), 1))
        for x in (24, rect.width() - 24):
            for y in (24, rect.height() - 24):
                p.drawLine(x - 4, y, x + 4, y)
                p.drawLine(x, y - 4, x, y + 4)
    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(BORDER), 1))
    p.drawPath(path)
    p.restore()


class Switch(QCheckBox):
    def __init__(self, title):
        super().__init__(title)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.position = 0.0
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(165)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.valueChanged.connect(self.set_position)
        self.toggled.connect(self.animate)

    def animate(self, checked):
        self.slide.stop()
        if not self.isVisible():
            self.set_position(float(checked))
            return
        self.slide.setStartValue(self.position)
        self.slide.setEndValue(float(checked))
        self.slide.start()

    def set_position(self, value):
        self.position = value
        self.update()

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            title = p.fontMetrics().elidedText(
                self.text(), Qt.TextElideMode.ElideRight, self.width() - 56
            )
            p.setPen(QColor(TEXT if self.isEnabled() else SECONDARY))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter, title)
            x, y = self.width() - 40, (self.height() - 22) / 2
            track = QRectF(x, y, 38, 22)
            hover = self.underMouse()
            p.setPen(QPen(QColor("#2E658F" if hover else BORDER), 1))
            p.setBrush(QColor(FIELD))
            p.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 10.5, 10.5)
            p.setOpacity(self.position)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#7EE0FF" if hover else ACCENT))
            p.drawRoundedRect(track, 11, 11)
            p.setOpacity(1)
            knob = QPointF(x + 11 + self.position * 16, y + 11)
            if self.position > 0.02:
                p.save()
                p.setOpacity(0.5 * self.position)
                glow = theme.glow_dot(ACCENT, 16, self.devicePixelRatioF())
                p.drawImage(knob - QPointF(16, 16), glow)
                p.restore()
            p.setBrush(QColor(FRAME if self.position >= 0.5 else SECONDARY))
            p.drawEllipse(knob, 7.5, 7.5)
            if self.hasFocus():
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(MINT), 1))
                p.drawRoundedRect(track, 10.5, 10.5)


class Navigation(QStyledItemDelegate):
    """Separate everyday preferences from the two workspaces without extra controls."""

    def sizeHint(self, option, index):
        return QSize(152, 45 + (33 if index.row() == 2 else 0))

    def paint(self, p, option, index):
        selected = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(0, 2, 0, -2)
        if index.row() == 2:
            center = rect.top() + 14.5
            p.setPen(QPen(QColor(LINE), 1))
            p.drawLine(QPointF(rect.left() + 13, center), QPointF(rect.right() - 13, center))
            rect.adjust(0, 33, 0, 0)
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(SELECTED if selected else HOVER))
            p.drawRoundedRect(rect, 5, 5)
            if selected:
                glow = theme.glow_dot(ACCENT, 21, p.device().devicePixelRatioF())
                p.setOpacity(0.21)
                p.drawImage(QPointF(rect.left() + 3, rect.center().y() - 21), glow)
                p.setOpacity(1.0)
                p.setBrush(QColor(ACCENT))
                p.drawRect(QRectF(rect.left(), rect.center().y() - 9, 2, 18))
        text_font = QFont(option.font)
        text_font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        p.setFont(text_font)
        p.setPen(QColor(MINT if selected else "#AFC9DC"))
        p.drawText(rect.adjusted(46, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter, index.data())
        p.translate(rect.left() + 14, rect.center().y() - 10)
        p.setBrush(Qt.BrushStyle.NoBrush)
        color = QColor(ACCENT if selected else SECONDARY)
        p.setPen(
            QPen(
                color,
                1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        self.icon(p, index.row())
        p.restore()

    @staticmethod
    def icon(p, index):
        if index == 0:
            p.drawRoundedRect(QRectF(7, 1.5, 6, 11), 3, 3)
            p.drawArc(QRectF(3.5, 3, 13, 13), 180 * 16, 180 * 16)
            p.drawLine(10, 16, 10, 19)
        elif index == 1:
            p.drawRoundedRect(QRectF(1, 8, 18, 9), 4.5, 4.5)
            p.drawPolygon(
                [QPointF(10, 2.2), QPointF(13.4, 5.2), QPointF(10, 8.2), QPointF(6.6, 5.2)]
            )
            p.drawEllipse(QPointF(15, 12.5), 1.1, 1.1)
        elif index == 2:
            p.rotate(-1)
            p.drawLine(3, 17, 7, 16)
            p.drawLine(3, 17, 4, 13)
            p.drawLine(4, 13, 15, 2)
            p.drawLine(7, 16, 18, 5)
            p.drawLine(15, 2, 18, 5)
            p.drawLine(12, 5, 15, 8)
        else:
            p.drawRoundedRect(QRectF(1, 3, 18, 14), 3, 3)
            p.drawLine(5, 7, 8, 10)
            p.drawLine(5, 13, 8, 10)
            p.drawLine(11, 13, 15, 13)


class _Choice(QStyledItemDelegate):
    """Keep popup text, selection and hover consistent across native Qt palettes."""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        width = min(max(1, self.parent().width() - 10), size.width() + 38)
        return QSize(width, max(34, size.height() + 10))

    def paint(self, painter, option, index):
        current = index.row() == self.parent().currentIndex()
        highlighted = option.state & (
            QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver
        )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(1, 1, -1, -1)
        if highlighted:
            painter.setBrush(QColor(SELECTION))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 4, 4)
        if current:
            painter.setPen(QPen(QColor(ACCENT), 1.6))
            center = QPointF(rect.left() + 14, rect.center().y())
            painter.drawLine(center + QPointF(-4, 0), center + QPointF(-1, 3))
            painter.drawLine(center + QPointF(-1, 3), center + QPointF(5, -3))
        painter.setPen(QColor(MINT if current else TEXT))
        painter.setFont(option.font)
        field = rect.adjusted(28, 0, -10, 0)
        title = option.fontMetrics.elidedText(
            index.data(), Qt.TextElideMode.ElideMiddle, int(field.width())
        )
        painter.drawText(field, Qt.AlignmentFlag.AlignVCenter, title)
        painter.restore()


class Selector(QComboBox):
    opening = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setItemDelegate(_Choice(self))
        self.view().setPalette(chrome_palette())
        self.view().setMouseTracking(True)

    def wheelEvent(self, event):
        # Let the settings page scroll past a field without changing its value.
        event.ignore()

    def showPopup(self):
        self.opening.emit()
        super().showPopup()

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        control = QStyle.ComplexControl.CC_ComboBox
        field = QStyle.SubControl.SC_ComboBoxEditField
        box = self.style().subControlRect(control, option, field, self)
        option.currentText = self.fontMetrics().elidedText(
            option.currentText, Qt.TextElideMode.ElideMiddle, max(0, box.width() - 6)
        )
        with QStylePainter(self) as painter:
            painter.drawComplexControl(control, option)
            painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#A6CBE3"), 1.4))
            center = QPointF(self.width() - 17, self.height() / 2)
            for sign in (-1, 1):
                painter.drawLine(center + QPointF(sign * 4, -2), center + QPointF(0, 2))


class Stepper(QSpinBox):
    """Draw steppers explicitly, including on Windows with a custom palette."""

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            for direction in (-1, 1):
                center = QPointF(self.width() - 17, self.height() / 2 + direction * 5)
                tip = center + QPointF(0, direction * 1.4)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor("#A6CBE3"), 1.3))
                for x in (-3, 3):
                    painter.drawLine(center + QPointF(x, -direction * 1.4), tip)


def label(text, style=""):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(style in ("error", "sub"))
    if style == "h1":
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    return widget


def button(text, callback, primary=False, *, quiet=False):
    widget = QPushButton(text)
    widget.setAutoDefault(False)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        widget.setObjectName("primary")
    elif quiet:
        widget.setObjectName("link")
    widget.clicked.connect(callback)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def combo(items):
    box = Selector()
    for title, value in items:
        box.addItem(title, value)
    return box
