"""Focusable text island. The status island remains a separate click-through surface."""

import sys
from time import monotonic

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QScreen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLineEdit, QWidget

from . import equalizer, radiance, theme
from .capsule import FRAME_MS, INPUT_HEIGHT, OUTER, input_rect, outline, pulse, surface
from .composer_light import TextBloom, draw_send
from .island import font
from .logo import tray_icon
from .reveal import Reveal
from .skins import skin_for

BUTTON = 34
BUTTON_MARGIN = (INPUT_HEIGHT - BUTTON) // 2
SIGNAL_SPACE = 50


class SendButton(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(BUTTON, BUTTON)
        self.setAccessibleName("发送指令")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event):
        # The parent paints the button with the capsule. This widget handles
        # hit testing, focus and accessibility only.
        pass

    def enterEvent(self, event):
        super().enterEvent(event)
        self.parent().update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.parent().update()

    def emit_light(self, p, center, accent, phase):
        draw_send(
            p,
            center,
            accent,
            phase,
            ready=self.isEnabled(),
            hover=self.underMouse() and self.isEnabled(),
            pressed=self.isDown(),
        )


def _win32_user32():
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.argtypes = ()
    user.GetForegroundWindow.restype = wintypes.HWND
    user.IsWindow.argtypes = (wintypes.HWND,)
    user.IsWindow.restype = wintypes.BOOL
    user.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user.SetForegroundWindow.restype = wintypes.BOOL
    return user, wintypes


class Composer(QWidget):
    submitted = Signal(str)
    dismissed = Signal()

    def __init__(self):
        flags = Qt.WindowType
        super().__init__(
            None,
            flags.Tool
            | flags.FramelessWindowHint
            | flags.WindowStaysOnTopHint
            | flags.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setProperty("skydiveOverlay", True)
        self.setWindowTitle("Skydive · 输入指令")
        self.setWindowIcon(tray_icon())
        row = QHBoxLayout(self)
        row.setContentsMargins(OUTER + SIGNAL_SPACE, OUTER, OUTER + BUTTON_MARGIN, OUTER)
        row.setSpacing(10)
        self.editor = QLineEdit(self)
        self.editor.setFrame(False)
        self.editor.setMaxLength(2048)
        self.editor.setPlaceholderText("输入指令，按 Enter 发送")
        self.editor.setAccessibleName("输入指令")
        self.editor.setStyleSheet("QLineEdit { background: transparent; border: none; }")
        self.editor.setGraphicsEffect(TextBloom(self.editor))
        self.editor.installEventFilter(self)
        row.addWidget(self.editor, 1)
        self.send = SendButton(self)
        self.send.setEnabled(False)
        row.addWidget(self.send)
        self.editor.textChanged.connect(self._changed)
        self.editor.returnPressed.connect(self.submit)
        self.send.clicked.connect(self.submit)
        self.send.pressed.connect(self.update)
        self.send.released.connect(self.update)
        self.closing = False
        self.motion = True
        self.edited = None
        self._preedit = ""
        self._screen_conn = None
        self._active_screen = None
        self.started = monotonic()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._animate_lights)
        self.reveal = Reveal(self)
        self.animation = self.reveal.timeline
        self.animation.finished.connect(self.finish_dismissal)

    def _animate_lights(self):
        # Leave the editor out of the idle repaint, including its text bloom.
        # Include the transparent margins, otherwise floating specks leave trails.
        self.update(0, 0, OUTER + SIGNAL_SPACE, self.height())
        self.update(self.width() - OUTER - INPUT_HEIGHT, 0, OUTER + INPUT_HEIGHT, self.height())

    def eventFilter(self, watched, event):
        if watched is self.editor and event.type() == QEvent.Type.InputMethod:
            self._preedit = event.preeditString() or ""
            self.send.setEnabled(bool(self.editor.text().strip() or self._preedit.strip()))
            self.edited = monotonic()
            self.update()
        return super().eventFilter(watched, event)

    def _changed(self, words):
        self.send.setEnabled(bool(words.strip() or self._preedit.strip()))
        self.edited = monotonic()
        self.update()

    def _disconnect_screen(self):
        if self._screen_conn is not None:
            QObject.disconnect(self._screen_conn)
            self._screen_conn = None
        self._active_screen = None

    def _reposition_on_screen(self):
        screen = self._active_screen
        if screen is None or not self.isVisible() or self.closing:
            return
        try:
            dest = input_rect(screen.availableGeometry())
        except RuntimeError:
            return
        self.setFixedSize(dest.size())
        self.move(dest.topLeft())
        self.update()

    def hideEvent(self, event):
        self.timer.stop()
        self._disconnect_screen()
        super().hideEvent(event)

    def open_on(self, screen, prefs):
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        try:
            bounds = screen.availableGeometry()
        except RuntimeError:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            bounds = screen.availableGeometry()
        self._disconnect_screen()
        if isinstance(screen, QScreen):
            self._active_screen = screen
            self._screen_conn = screen.availableGeometryChanged.connect(
                lambda _geom: self._reposition_on_screen()
            )
        self.skin = skin_for(prefs.skin)
        self.editor.setFont(font(prefs.font_size, family=self.skin.family))
        palette = self.editor.palette()
        palette.setColor(QPalette.ColorRole.Text, QColor(self.skin.voice))
        palette.setColor(QPalette.ColorRole.PlaceholderText, theme.tint(self.skin.muted, 210))
        palette.setColor(QPalette.ColorRole.Highlight, theme.tint(self.skin.accent, 110))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(self.skin.voice))
        self.editor.setPalette(palette)
        dest = input_rect(bounds)
        self.reveal.cancel()
        if self.closing:
            self.finish_dismissal()
        self.motion = prefs.motion
        self.opacity = prefs.opacity
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.editor.setReadOnly(False)
        self.setFixedSize(dest.size())
        self.radius = min(INPUT_HEIGHT / 2, self.skin.radius * 1.6)
        self.started = monotonic()
        self.edited = None
        self._preedit = ""
        self.move(dest.topLeft())
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32" and not self.testAttribute(
            Qt.WidgetAttribute.WA_DontShowOnScreen
        ):
            user, wintypes = _win32_user32()
            user.SetForegroundWindow(wintypes.HWND(int(self.winId())))
        self.editor.setFocus(Qt.FocusReason.ShortcutFocusReason)
        if prefs.motion:
            self.reveal.play(accent=self.skin.accent)
            self.timer.start(FRAME_MS)
        else:
            self.timer.stop()

    @property
    def capsule(self):
        """The surface used for the current frame (kept for diagnostics)."""
        return surface(self.radius, self.skin, self.opacity, self.devicePixelRatioF())

    def paintEvent(self, event):
        now = monotonic()
        age = now - self.started if self.motion else None
        since_edit = now - self.edited if self.edited is not None else None
        phase, energy = pulse(age, since_edit=since_edit)
        rect = QRectF(self.rect()).adjusted(OUTER, OUTER, -OUTER, -OUTER)
        with QPainter(self) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
            )
            self.capsule.draw(p, rect, energy, rim=True)
            if self.skin.shadow and age is not None:
                radiance.dust(p, rect, self.skin.accent, age, energy)
            p.setClipPath(outline(rect, self.radius))
            if event.rect().left() < OUTER + SIGNAL_SPACE:
                center = QPointF(rect.left() + 27, rect.center().y())
                equalizer.signal(p, center, self.skin, phase, energy)
            if event.rect().right() >= self.width() - OUTER - INPUT_HEIGHT:
                center = QPointF(rect.right() - BUTTON_MARGIN - BUTTON / 2, rect.center().y())
                self.send.emit_light(p, center, theme.secondary(self.skin.accent), phase)

    def submit(self):
        if self._preedit:
            im = QGuiApplication.inputMethod()
            if im is not None:
                im.commit()
            self._preedit = ""
        words = self.editor.text().strip()
        if words and not self.closing:
            self.submitted.emit(words)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.dismissed.emit()
        event.accept()

    def dismiss(self, focus):
        self.reveal.cancel()
        self.closing = True
        self.editor.setReadOnly(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # A user who switched apps while typing keeps that new foreground window.
        if focus and not self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            if sys.platform == "win32":
                user, wintypes = _win32_user32()
                own_hwnd = int(self.winId())
                target_hwnd = int(focus)
                fg = int(user.GetForegroundWindow() or 0)
                if (self.isActiveWindow() or fg == own_hwnd) and target_hwnd != own_hwnd:
                    hwnd = wintypes.HWND(target_hwnd)
                    if user.IsWindow(hwnd):
                        user.SetForegroundWindow(hwnd)
            elif sys.platform == "darwin" and self.isActiveWindow():
                from AppKit import NSRunningApplication

                app = NSRunningApplication.runningApplicationWithProcessIdentifier_(focus)
                if app:
                    app.activateWithOptions_(0)
        if self.motion and self.isVisible():
            self.reveal.play(closing=True, accent=self.skin.accent)
        else:
            self.finish_dismissal()

    def finish_dismissal(self):
        if self.closing:
            self.reveal.cancel()
            self.closing = False
            self._preedit = ""
            self.hide()
            self.editor.clear()
