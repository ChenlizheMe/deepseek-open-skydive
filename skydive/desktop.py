"""Native input and capture, with Qt logical coordinates at the UI boundary."""

import asyncio
import ctypes
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import hypot

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QImage, QScreen
from PySide6.QtWidgets import QApplication

from . import applications, navigation, targeting, viewport
from .agent import FocusChanged, Proposal, UserError
from .control import Pace
from .motion import motion_duration, motion_steps
from .pointer import Pointer
from .scripts import KEYS, key_parts


def locate(bounds: QRect, point: tuple[int, int]) -> QPoint:
    x, y = point
    return QPoint(
        bounds.x() + targeting.position(x, bounds.width()),
        bounds.y() + targeting.position(y, bounds.height()),
    )


def _shift(pixel, size, delta):
    last = size - 1
    target = pixel + delta * last / 1000
    # Starting from a rounded midpoint can put an exact edge half a pixel out.
    # Keep larger overshoots intact so glide() still rejects them.
    return last if abs(target - last) <= 0.5 else round(target)


@dataclass
class Frame:
    bounds: QRect
    screen: QScreen
    image: QImage

    def jpeg(self, limit=1920) -> bytes:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        picture = self.image
        if max(picture.width(), picture.height()) > limit:
            picture = picture.scaled(
                limit,
                limit,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        if not picture.save(buffer, "JPEG", 88):
            raise UserError("屏幕图像编码失败")
        return bytes(buffer.data())

    def signature(self):
        sample = self.image.scaled(48, 27).convertToFormat(QImage.Format.Format_RGB888)
        return bytes(sample.constBits())

    def changed(
        self, other: "Frame", point: tuple[int, int] | None, *, moving=False, local=True
    ) -> bool:
        """`local=False` skips the 80 px target check, e.g. for blinking taskbar icons."""
        if (
            self.screen != other.screen
            or self.bounds != other.bounds
            or self.image.size() != other.image.size()
        ):
            return True

        def pixels(image: QImage, size: int) -> bytes:
            tiny = image.scaled(
                size,
                size,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            return bytes(tiny.convertToFormat(QImage.Format.Format_RGB888).constBits())

        def difference(left: QImage, right: QImage, size: int) -> float:
            l, r = pixels(left, size), pixels(right, size)
            return sum(abs(a - b) > 18 for a, b in zip(l, r)) / len(l)

        global_limit = 0.72 if moving else 0.45 if point is not None else 0.018
        if difference(self.image, other.image, 112) > global_limit:
            return True
        if point and local:
            center = locate(self.image.rect(), point)
            area = QRect(center.x() - 40, center.y() - 40, 80, 80).intersected(self.image.rect())
            return difference(self.image.copy(area), other.image.copy(area), 32) > (
                0.48 if moving else 0.06
            )
        return False


def pointed_screen() -> QScreen:
    screen = QGuiApplication.screenAt(QCursor.pos())
    if not screen:
        raise UserError("找不到鼠标所在的屏幕")
    return screen


def capture(screen: QScreen) -> Frame:
    if screen not in QGuiApplication.screens():
        raise UserError("显示器已断开")
    pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        raise UserError("无法截屏，请检查系统录屏权限")
    image = pixmap.toImage()
    image.setDevicePixelRatio(1)
    return Frame(screen.geometry(), screen, image)


async def filtered_frame(screen: QScreen) -> Frame | None:
    """Hide overlays only inside our own desktop feed, never at display level."""
    if sys.platform != "win32" or not isinstance(screen, QScreen):
        return None
    from . import windows_capture

    handles = tuple(
        int(widget.winId())
        for widget in QApplication.topLevelWidgets()
        if widget.isVisible()
        and widget.property("skydiveOverlay")
        and not widget.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    )
    if not handles:
        return None
    screens = QGuiApplication.screens()
    if screen not in screens:
        raise UserError("显示器已断开")
    bounds = screen.geometry()
    layout = [(s.geometry(), s.devicePixelRatio()) for s in screens]
    pixels = viewport.physical_bounds(bounds, screen.devicePixelRatio(), layout)
    image = await windows_capture.grab(pixels.getRect(), handles)
    if screen not in QGuiApplication.screens():
        raise UserError("显示器已断开")
    if image is None or bounds != screen.geometry():
        return None
    return Frame(bounds, screen, image)


def foreground():
    if sys.platform == "win32":
        return ctypes.windll.user32.GetForegroundWindow()
    if sys.platform == "darwin":
        from AppKit import NSWorkspace

        return NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
    from Xlib.display import Display

    display = Display()
    try:
        focus = display.get_input_focus().focus
        return getattr(focus, "id", focus)
    finally:
        display.close()


HOTKEYS = ("Alt+Q", "Alt+A", "Alt+Space", "Ctrl+Space", "Ctrl+Shift+Q", "F8")


class Chord:
    def __init__(self):
        self.modifiers = set()
        self.pressed = None
        self.suppressed = set()

    def reconcile(self, held_modifiers, emit):
        """Prune stale modifiers whose key-up was blocked by Win32 UIPI or lock-screen."""
        for mod in tuple(self.modifiers - set(held_modifiers)):
            self.modifiers.discard(mod)
            if self.pressed and mod in self.pressed.split("+"):
                emit("talk", False)
                self.pressed = None
        if not self.modifiers and self.pressed is None:
            self.suppressed.clear()

    def accept(self, key, down, shortcut, active, confirm, cancel, emit):
        if key in ("Ctrl", "Shift", "Alt"):
            if down:
                self.modifiers.add(key)
            else:
                self.modifiers.discard(key)
                if self.pressed and key in self.pressed.split("+"):
                    emit("talk", False)
                    self.pressed = None
            return False
        if key in self.suppressed:
            if not down:
                self.suppressed.remove(key)
                if self.pressed and key == self.pressed.split("+")[-1]:
                    emit("talk", False)
                    self.pressed = None
            return True
        if not down:
            return False
        *modifiers, trigger = shortcut.split("+")
        if active and key == "Q" and self.modifiers == {"Ctrl", "Alt"}:
            emit("listen", True)
        elif active and key == "W" and self.modifiers == {"Alt"}:
            emit("compose", True)
        elif active and key == trigger and self.modifiers == set(modifiers):
            self.pressed = shortcut
            emit("talk", True)
        elif key == "F9" and confirm:
            emit("confirm", True)
        elif key == "Esc" and cancel:
            emit("stop", True)
        else:
            return False
        self.suppressed.add(key)
        return True


def _win32_held_modifiers() -> set[str]:
    """Query live physical modifier state so UIPI/UAC/Win+L lost key-ups self-heal."""
    if sys.platform != "win32":
        return set()
    get_state = ctypes.windll.user32.GetAsyncKeyState
    held = set()
    if get_state(0x10) & 0x8000 or get_state(0xA0) & 0x8000 or get_state(0xA1) & 0x8000:
        held.add("Shift")
    if get_state(0x11) & 0x8000 or get_state(0xA2) & 0x8000 or get_state(0xA3) & 0x8000:
        held.add("Ctrl")
    if get_state(0x12) & 0x8000 or get_state(0xA4) & 0x8000 or get_state(0xA5) & 0x8000:
        held.add("Alt")
    return held


class Keys(QObject):
    edge = Signal(str, bool, object)

    def __init__(self, session):
        super().__init__()
        from pynput.keyboard import Key, Listener

        chord = Chord()
        take = None

        def emit(action, down):
            # Capture physical key edges before queueing GUI work. Never open
            # a device or run Qt painting code inside the native key hook.
            nonlocal take
            if action == "talk":
                if down:
                    take = session.arm_voice()
                elif take is not None:
                    take.set()
                self.edge.emit(action, down, take)
                if not down:
                    take = None
            else:
                if action == "stop" and take is not None and not session.composing:
                    take.discard()
                self.edge.emit(action, down, None)

        def report(name, down):
            return chord.accept(
                name,
                down,
                session.shortcut,
                not session.paused,
                session.approval is not None,
                session.task is not None
                or session.dismiss is not None
                or bool(session.pending)
                or session.composing
                or session.local_running
                or bool(getattr(session, "continuous_listening", False))
                or chord.pressed is not None,
                emit,
            )

        win = {
            0xA0: "Shift",
            0xA1: "Shift",
            0xA2: "Ctrl",
            0xA3: "Ctrl",
            0xA4: "Alt",
            0xA5: "Alt",
            0x77: "F8",
            0x78: "F9",
            0x1B: "Esc",
            0x20: "Space",
            0x51: "Q",
            0x57: "W",
            0x41: "A",
        }

        def windows_filter(message, data):
            if data.flags & 0x10:
                return False
            down = message in (0x100, 0x104)
            name = win.get(data.vkCode)
            if down and name not in ("Ctrl", "Shift", "Alt") and chord.modifiers:
                chord.reconcile(_win32_held_modifiers(), emit)
            if name and report(name, down):
                self.listener.suppress_event()
            return False

        special = {
            Key.alt_l: "Alt",
            Key.alt_r: "Alt",
            Key.ctrl_l: "Ctrl",
            Key.ctrl_r: "Ctrl",
            Key.shift_l: "Shift",
            Key.shift_r: "Shift",
            Key.f8: "F8",
            Key.f9: "F9",
            Key.esc: "Esc",
            Key.space: "Space",
        }

        def other(key, down):
            name = special.get(key)
            if not name and sys.platform == "darwin":
                name = {12: "Q", 13: "W", 0: "A"}.get(getattr(key, "vk", None))
            elif not name:
                name = {0x41: "A", 0x51: "Q", 0x57: "W"}.get(getattr(key, "vk", None))
            if not name:
                name = {"a": "A", "q": "Q", "w": "W", "\x11": "Q", "\x17": "W", "\x01": "A"}.get(
                    (getattr(key, "char", None) or "").lower()
                )
            if name:
                report(name, down)

        self.listener = Listener(
            win32_event_filter=windows_filter,
            on_press=lambda key, *_: other(key, True),
            on_release=lambda key, *_: other(key, False),
        )


@dataclass
class PointerState:
    """Independent virtual coordinates survive captures, commands, and idle time."""

    position: QPoint | None = None
    bounds: QRect | None = None
    held: set[str] = field(default_factory=set)
    last_action: str = ""
    last_button: str = ""
    last_scroll: tuple[int, int] = (0, 0)
    window_points: dict[tuple[int, int, int], tuple[int, int]] = field(default_factory=dict)
    positions: dict[tuple[int, int, int, int], QPoint] = field(default_factory=dict)

    def select_display(self, bounds, physical):
        if self.bounds == bounds and self.position is not None:
            return
        if self.bounds is not None and self.position is not None:
            self.positions[self.bounds.getRect()] = self.position
        self.bounds = QRect(bounds)
        self.position = self.positions.get(bounds.getRect())
        if self.position is None:
            self.position = bounds.center()
            delta = self.position - physical
            if hypot(delta.x(), delta.y()) < 104:
                # Begin clear of the user's pointer, even on a centered desktop.
                direction = 1 if delta.x() >= 0 else -1
                self.position += QPoint(direction * min(150, bounds.width() // 4), 0)


class PointerGuard:
    """Temporarily borrow the foreground cursor and yield to physical input."""

    def __init__(self, state=None):
        self.state = state or PointerState()
        self.expected = None
        self.original = None
        self.resting = None
        self.overlay = None
        self.held_focus = None
        self.watched_focus = None
        self.interrupted = False
        self.validate_point = None
        self.before_input = None
        self.on_input = None
        self.fast = False
        self.active = False

    def begin(self, screen: QScreen) -> Pointer:
        """Show the shared arrow immediately and pin it for the entire task."""
        if not self.active:
            self.show(screen.geometry())
            self.overlay.pinned = True
            self.active = True
        return self.overlay

    def end(self):
        """Release the task's visibility pin without discarding virtual coordinates."""
        if self.active:
            self.active = False
            self.overlay.pinned = False
            self.overlay.hide()

    def check(self):
        actual = QCursor.pos()
        if self.original is not None and actual != self.expected:
            self.original = None
            self.resting = None
            self.interrupted = True
        elif self.resting is not None and actual != self.resting:
            self.resting = None
            self.interrupted = True
        if self.interrupted:
            raise UserError("已交还鼠标控制权")
        return actual

    def watch_physical(self):
        """Detect physical mouse takeover during pointer travel before borrow() warps."""
        self.resting = self.check()

    def show(self, bounds):
        actual = self.check()
        self.state.select_display(bounds, actual)
        if self.overlay is None:
            self.overlay = Pointer()
        if not self.overlay.isVisible() or self.overlay.hotspot != self.state.position:
            self.overlay.show_at(self.state.position)
        return self.state.position

    def hide(self):
        if not self.active and self.overlay is not None:
            self.overlay.hide()

    def _warp(self, target):
        QCursor.setPos(target)
        self.expected = QCursor.pos()
        if (self.expected - target).manhattanLength() > 1:
            self.original = None
            raise UserError("鼠标未到达目标，已停止")

    def borrow(self):
        current = self.check()
        if self.validate_point:
            self.validate_point(self.state.position)
        self.resting = None
        if self.original is None:
            self.original = current
            self._warp(self.state.position)

    @contextmanager
    def direct_motion(self):
        """Track takeover during an explicit move, with no return trip on exit."""
        self.hide()
        start = self.check()
        self.original = self.expected = start
        try:
            yield start
        finally:
            # A cancelled move stops where it is. A manual move belongs to the user.
            self.original = self.expected = None

    def restore(self):
        self.resting = None
        original, self.original = self.original, None
        if original is not None:
            if QCursor.pos() == self.expected:
                QCursor.setPos(original)
            else:
                # A user gesture during a synchronous click must also prevent
                # the next script command from borrowing the cursor again.
                self.interrupted = True
        self.expected = None

    def park(self):
        """Leave the physical cursor at the hovered target without triggering false takeover."""
        self.resting = None
        if self.original is not None:
            if QCursor.pos() != self.expected:
                self.interrupted = True
            self.original = None
        self.expected = None

    def move(self, target):
        if self.original is not None:
            self.check()
            self._warp(target)
        self.state.position = target
        if self.overlay is not None:
            self.overlay.show_at(target)

    async def watch(self):
        try:
            while True:
                if self.original is not None or self.resting is not None or self.interrupted:
                    self.check()
                expected = self.held_focus or self.watched_focus
                if expected is not None:
                    current = foreground()
                    if current != expected and not _owned_popup(expected, current):
                        raise FocusChanged(expected, current)
                await asyncio.sleep(0.016)
        finally:
            self.hide()


def _owned_popup(expected, current) -> bool:
    """Allow an active Win32 popup/menu owned by the target window during an input sequence."""
    if sys.platform != "win32" or not expected or not current or hasattr(foreground, "_mock_name"):
        return False
    try:
        import win32gui
        import win32process

        if not win32gui.IsWindow(current):
            return False
        if win32gui.GetClassName(current) == "#32768":
            return True
        if win32gui.GetWindow(current, 4) == expected:
            _, exp_pid = win32process.GetWindowThreadProcessId(expected)
            _, cur_pid = win32process.GetWindowThreadProcessId(current)
            style = win32gui.GetWindowLong(current, -16)
            return bool(exp_pid and exp_pid == cur_pid and style & 0x80000000)
    except Exception:  # noqa: BLE001
        return False
    return False


def _nudge_os_hover(controller=None):
    """Send a zero-delta hardware MOUSEEVENTF_MOVE so modern toolkits update hover/hit-testing."""
    if sys.platform != "win32":
        return
    if hasattr(QCursor, "_mock_name") or hasattr(QCursor.setPos, "_mock_name"):
        return
    if controller is not None and not type(controller).__module__.startswith("pynput"):
        return
    try:
        from pynput._util.win32 import INPUT, MOUSEINPUT, INPUT_union, SendInput

        event = INPUT(INPUT.MOUSE, INPUT_union(mi=MOUSEINPUT(dx=0, dy=0, dwFlags=MOUSEINPUT.MOVE)))
        SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
    except Exception:  # noqa: BLE001
        return


def keyboard_button(keyboard, key):
    if len(key) == 1:
        return key
    alias = {"pageup": "page_up", "pagedown": "page_down"}.get(key, key)
    button = getattr(keyboard.Key, alias, None)
    if button is not None:
        return button
    if sys.platform == "win32":
        if key.startswith("vk_"):
            return keyboard.KeyCode.from_vk(int(key[3:]))
        if key.startswith("numpad"):
            return keyboard.KeyCode.from_vk(0x60 + int(key[-1]))
        if key.startswith("f") and key[1:].isdigit():
            return keyboard.KeyCode.from_vk(0x70 + int(key[1:]) - 1)
    raise UserError("当前系统不支持这个按键")


class DesktopInput:
    """One input stream for direct actions and the validated script interpreter."""

    def __init__(self, frame, focus, pace, guard):
        self.bounds = frame.bounds
        self.screen = frame.screen
        self.focus = focus
        self.pace = pace
        self.guard = guard
        self.held = {}
        self.mouse = None
        self.keys = None
        self.batch_borrowed = False
        self.parked = False
        self.sent_count = 0
        self._click_focus_token = None

    def check_focus(self):
        self.guard.check()
        current = foreground()
        if not self.focus or current != self.focus:
            if self.sent_count > 0 and _owned_popup(self.focus, current):
                return
            raise FocusChanged(self.focus, current)

    def sent(self):
        self.sent_count += 1
        if self.guard.on_input:
            self.guard.on_input()

    async def glide(self, target, duration=None):
        if not self.bounds.contains(target):
            raise UserError("移动超出目标屏幕")
        start = self.guard.show(self.bounds)
        delta = target - start
        if duration is None:
            duration = motion_duration(hypot(delta.x(), delta.y()), fast=self.guard.fast)
        async for eased in motion_steps(self.pace, duration):
            self.check_focus()
            point = start + delta * eased
            if point != self.guard.state.position:
                self.guard.move(point)
        if self.guard.state.position != target:
            raise UserError("鼠标未到达目标，已停止")

    async def move_system(self, target):
        if self.guard.validate_point:
            self.guard.validate_point(target)
        with self.guard.direct_motion() as start:
            route = _system_route(start, target, self.screen)
            delta = target - start
            if delta.isNull():
                return
            duration = min(0.24, 0.063 + hypot(delta.x(), delta.y()) * 0.00013)
            async for eased in motion_steps(self.pace, duration, minimum=0.1):
                self.check_focus()
                point = route(eased)
                if point is None or point == self.guard.expected:
                    continue
                if self.guard.validate_point and point == target:
                    self.guard.validate_point(target)
                # The monitor may receive a real gesture during the delay or validation.
                self.guard.check()
                self.guard._warp(point)
            self.check_focus()
            if (self.guard.expected - target).manhattanLength() > 1:
                raise UserError("鼠标未到达目标，已停止")
            _nudge_os_hover(self.mouse)

    def button(self, name, code):
        from pynput import mouse

        button = getattr(mouse.Button, code)
        if name == "mouse_down" and code not in self.held:
            self.held[code] = button
            self.guard.held_focus = self.focus
            self.mouse.press(button)
            self.guard.state.held.add(code)
        elif name == "mouse_up" and code in self.held:
            self.mouse.release(button)
            del self.held[code]
            self.guard.state.held.discard(code)
            if not self.held:
                self.guard.held_focus = None
        elif name in ("click", "double_click") and code not in self.held:
            # Keep the native double-click count on platforms that require it.
            self.held[code] = button
            self.mouse.click(button, 2 if name == "double_click" else 1)
            del self.held[code]
        else:
            raise UserError("无效的鼠标操作")

    async def native(self, name, *args):
        if self.guard.before_input and name != "mouse_up":
            self.guard.before_input(name)
        if self.mouse is None:
            from pynput import mouse

            self.mouse = mouse.Controller()
        settle = name in ("click", "double_click", "scroll")
        before_token = _focus_token(self.focus) if name in ("click", "double_click") else None
        try:
            self.guard.borrow()
            if self.guard.expected != self.guard.state.position:
                self.guard._warp(self.guard.state.position)
            _nudge_os_hover(self.mouse)
            if settle:
                await self.pace.delay(0.025)
            self.check_focus()
            if name == "scroll":
                self.mouse.scroll(*args)
            else:
                self.button(name, args[0])
            if name in ("click", "double_click"):
                self._click_focus_token = before_token
            self.sent()
            if self.guard.overlay is not None:
                self.guard.overlay.feedback(name, *args)
            if settle:
                await self.pace.delay(0.02)
        finally:
            if not self.held and not self.batch_borrowed:
                self.guard.restore()

    async def hover(self, target):
        if self.guard.before_input:
            self.guard.before_input("hover")
        if self.mouse is None:
            from pynput import mouse

            self.mouse = mouse.Controller()
        self.guard.borrow()
        await self.glide(target)
        if self.guard.expected != target:
            self.guard._warp(target)
        _nudge_os_hover(self.mouse)
        self.sent()
        await self.pace.delay(0.045)
        self.parked = True

    async def dispatch(self, name, *args):
        await self.pace.checkpoint()
        self.check_focus()
        if name in ("type", "press", "shortcut") and self._click_focus_token is not None:
            token, self._click_focus_token = self._click_focus_token, None
            await _settle_focus_after_click(self, token)
        if name == "type":
            if len(args) != 1 or not isinstance(args[0], str) or not args[0]:
                raise UserError("无效的文本输入")
            await type_text(self, args[0])
            self.guard.state.last_action = name
            return
        if name in ("press", "shortcut"):
            from pynput import keyboard

            if (
                len(args) != 1
                or not isinstance(args[0], str)
                or (name == "press" and args[0] not in KEYS)
            ):
                raise UserError("不支持这个按键")
            modifiers, key = key_parts(args[0])
            if self.keys is None:
                self.keys = keyboard.Controller()
            if self.guard.before_input:
                self.guard.before_input(name)
            button = keyboard_button(keyboard, key)
            if modifiers:
                with self.keys.pressed(*(keyboard_button(keyboard, mod) for mod in modifiers)):
                    self.check_focus()
                    self.keys.tap(button)
            else:
                self.keys.tap(button)
            self.sent()
            return

        start = self.guard.show(self.bounds)
        if name == "move_by":
            local = start - self.bounds.topLeft()
            target = QPoint(
                _shift(local.x(), self.bounds.width(), args[0]),
                _shift(local.y(), self.bounds.height(), args[1]),
            )
            await self.glide(self.bounds.topLeft() + target)
        elif name == "move_to":
            await self.glide(locate(self.bounds, args[:2]))
        elif name == "hover":
            await self.hover(locate(self.bounds, args[:2]))
        elif name == "drag_to":
            self.parked = False
            await self.native("mouse_down", "left")
            await self.glide(locate(self.bounds, args[:2]), args[2])
            await self.native("mouse_up", "left")
        else:
            self.parked = False
            await self.native(name, *args)
        state = self.guard.state
        state.last_action = name
        if name == "scroll":
            state.last_scroll = args
        elif name == "drag_to":
            state.last_button = "left"
        elif name in ("click", "double_click", "mouse_up", "mouse_down"):
            state.last_button = args[0]

    def release_all(self):
        # No awaits here: cancellation and focus loss must always release buttons.
        self.guard.held_focus = None
        try:
            failure = None
            for code, button in self.held.items():
                try:
                    self.mouse.release(button)
                    if code in self.guard.state.held and self.guard.overlay is not None:
                        self.guard.overlay.feedback("mouse_up", code)
                except OSError as exc:
                    failure = exc
            if failure:
                raise UserError("无法释放鼠标按键，请检查系统输入权限") from failure
        finally:
            self.guard.state.held.difference_update(self.held)
            self.held.clear()
            self.batch_borrowed = False
            if self.parked:
                self.parked = False
                self.guard.park()
            else:
                self.guard.restore()


def _system_route(start, target, screen):
    """Interpolate across Windows displays in native space, then map each step to Qt."""
    delta = target - start
    if sys.platform != "win32" or screen is None:
        return lambda t: start + delta * t

    # Windows preserves screen origins while Qt scales each monitor's extent.
    # A straight line in logical coordinates can cross a gap between adjacent displays.
    screens = QGuiApplication.screens()
    if screen not in screens:
        raise UserError("目标显示器已断开")
    layout = [(s.geometry(), s.devicePixelRatio()) for s in screens]

    def native(point):
        for bounds, scale in layout:
            if bounds.contains(point):
                origin = bounds.topLeft()
                return origin + (point - origin) * scale
        raise UserError("指针位置不在可用显示器内")

    first = native(start)
    distance = native(target) - first

    def route(t):
        if screens != QGuiApplication.screens() or any(
            s.geometry() != bounds or s.devicePixelRatio() != scale
            for s, (bounds, scale) in zip(screens, layout)
        ):
            raise UserError("显示器布局已改变，已停止移动")
        if t >= 1:
            return target
        return viewport.map_native_point(first + distance * t, layout)

    return route


async def move_pointer(frame, focus, point, pace, guard, *, physical=False):
    """Move the independent indicator, or explicitly place the system cursor and leave it."""
    if type(physical) is not bool:
        raise TypeError("需要明确指定指针类型")
    if (
        not isinstance(point, (tuple, list))
        or len(point) != 2
        or not all(type(value) is int and 0 <= value <= 1000 for value in point)
        or not frame.bounds.isValid()
    ):
        raise UserError("移动超出目标屏幕")
    if guard.original is not None or guard.held_focus is not None or guard.state.held:
        raise UserError("还有未结束的鼠标操作")
    inputs = DesktopInput(frame, focus, pace, guard)
    target = locate(frame.bounds, point)
    previous = pace.desktop
    try:
        if physical:
            pace.desktop = True
        await pace.checkpoint()
        inputs.check_focus()
        if physical:
            await inputs.move_system(target)
        else:
            await inputs.glide(target)
            guard.state.last_action = "move_to"
        return target
    finally:
        pace.desktop = previous


def open_url(url):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    if not QDesktopServices.openUrl(QUrl(url)):
        raise UserError("无法打开默认浏览器")


def unicode_text(text):
    """Submit one ordered UTF-16 batch without clipboard or keyboard layout translation."""
    from pynput._util.win32 import INPUT, KEYBDINPUT, INPUT_union, SendInput

    encoded = text.encode("utf-16-le")
    events = (INPUT * len(encoded))()
    flags = KEYBDINPUT.UNICODE
    for index in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[index : index + 2], "little")
        for offset, state in enumerate((flags, flags | KEYBDINPUT.KEYUP)):
            key = KEYBDINPUT(wScan=unit, dwFlags=state)
            events[index + offset] = INPUT(INPUT.KEYBOARD, INPUT_union(ki=key))
    sent = SendInput(len(events), events, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise UserError("系统未完整接收文字，请检查目标输入框及进程权限")


def _focus_token(hwnd):
    if sys.platform != "win32" or not hwnd or hasattr(foreground, "_mock_name"):
        return None
    try:
        from . import window_input

        return window_input.gui_focus_token(hwnd)
    except Exception:  # noqa: BLE001
        return None


async def _settle_focus_after_click(inputs, before_token):
    """Poll GetForegroundWindow + GetGUIThreadInfo in 15ms steps (<=120ms) until focus/caret settles."""
    if before_token is None:
        await inputs.pace.delay(0.03)
        return
    prev_ctrl = before_token[1]
    for step in range(8):
        await inputs.pace.delay(0.015)
        token = _focus_token(inputs.focus)
        if token is None:
            return
        fg_hwnd, focus_ctrl, caret_hwnd, blinking = token
        if fg_hwnd and fg_hwnd != inputs.focus and not _owned_popup(inputs.focus, fg_hwnd):
            return
        if caret_hwnd or blinking:
            return
        if step >= 1 and focus_ctrl and focus_ctrl != before_token[1] and focus_ctrl == prev_ctrl:
            return
        prev_ctrl = focus_ctrl


async def type_text(inputs, text):
    await inputs.pace.checkpoint()
    if inputs.guard.before_input:
        inputs.guard.before_input("type")
    inputs.check_focus()
    if sys.platform == "win32" and "\n" not in text and "\r" not in text and "\t" not in text:
        unicode_text(text)
        inputs.sent()
        return
    from pynput import keyboard

    controller = inputs.keys or keyboard.Controller()
    inputs.keys = controller
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for line_index, line in enumerate(lines):
        parts = line.split("\t")
        for part_index, part in enumerate(parts):
            if part:
                await inputs.pace.checkpoint()
                inputs.check_focus()
                if sys.platform == "win32":
                    unicode_text(part)
                    inputs.sent()
                else:
                    for char in part:
                        await inputs.pace.checkpoint()
                        inputs.check_focus()
                        controller.type(char)
                        inputs.sent()
                        await inputs.pace.delay(0.018)
            if part_index < len(parts) - 1:
                await inputs.pace.checkpoint()
                inputs.check_focus()
                controller.tap(keyboard.Key.tab)
                inputs.sent()
                await inputs.pace.delay(0.015)
        if line_index < len(lines) - 1:
            await inputs.pace.checkpoint()
            inputs.check_focus()
            with controller.pressed(keyboard.Key.shift):
                controller.tap(keyboard.Key.enter)
            inputs.sent()
            await inputs.pace.delay(0.02)


def _is_browser_app(name: str) -> bool:
    if not name:
        return False
    checker = getattr(navigation, "is_browser", None)
    return bool(checker(name)) if callable(checker) else name in navigation.BROWSERS


async def browser_input(inputs, proposal):
    """Recheck the receiving browser before each stage of address entry."""
    from pynput import keyboard

    inputs.check_focus()
    if not _is_browser_app(applications.foreground_name(inputs.focus)):
        raise UserError("浏览器不在前台，已停止浏览器输入")
    controller = keyboard.Controller()
    if proposal.action == "submit_search":
        controller.tap(keyboard.Key.enter)
        inputs.sent()
        return
    command = keyboard.Key.cmd if sys.platform == "darwin" else keyboard.Key.ctrl
    with controller.pressed(command):
        controller.tap("t" if proposal.url else "l")
    inputs.sent()
    if proposal.url:
        await inputs.pace.delay(0.18)
        inputs.check_focus()
        await type_text(inputs, proposal.url)
        await inputs.pace.checkpoint()
        inputs.check_focus()
        controller.tap(keyboard.Key.enter)
        inputs.sent()


def _uses_mouse(proposal: Proposal) -> bool:
    if proposal.action in ("click", "scroll", "hover"):
        return True
    if proposal.action == "type" and proposal.point is not None:
        return True
    if not proposal.program:
        return False

    def has_mouse(nodes):
        return any(
            has_mouse(getattr(node, "body", ()))
            if hasattr(node, "body")
            else getattr(node, "name", "")
            in ("click", "double_click", "scroll", "drag_to", "mouse_down", "hover")
            for node in nodes
        )

    return has_mouse(proposal.program.body)


async def execute(proposal: Proposal, frame: Frame, focus, progress=None, pace=None, guard=None):
    """Dispatch against the visible desktop with the focus observed before this action."""
    pace = pace or Pace()
    inputs = DesktopInput(frame, focus, pace, guard or PointerGuard())
    completed = False
    try:
        inputs.check_focus()
        if _uses_mouse(proposal):
            inputs.guard.watch_physical()
        if proposal.program:
            inputs.batch_borrowed = len(proposal.program.body) > 1
            result = await proposal.program.run(inputs.dispatch, progress, pace)
            completed = True
            return result
        if proposal.action in ("address_bar", "submit_search") or (proposal.url and proposal.app):
            await browser_input(inputs, proposal)
        elif proposal.url:
            open_url(proposal.url)
        elif proposal.action == "type":
            if proposal.point is not None:
                inputs.batch_borrowed = True
                await inputs.dispatch("move_to", *proposal.point)
                await inputs.dispatch("click", "left")
                token, inputs._click_focus_token = inputs._click_focus_token, None
                await _settle_focus_after_click(inputs, token)
            await type_text(inputs, proposal.text)
            if getattr(proposal, "submit", False):
                await pace.delay(0.03)
                await inputs.dispatch("shortcut", "enter")
        elif proposal.action == "hover" and proposal.point is not None:
            await inputs.dispatch("hover", *proposal.point)
        elif proposal.action in ("click", "scroll") and proposal.point is not None:
            await inputs.dispatch("move_to", *proposal.point)
            if proposal.action == "click":
                await inputs.dispatch("click", "left")
            else:
                await inputs.dispatch("scroll", 0, proposal.steps)
        else:
            raise UserError("未授权的操作类型")
        completed = True
    finally:
        if not completed:
            inputs.parked = False
        try:
            inputs.release_all()
        finally:
            if guard is None:
                inputs.guard.hide()
