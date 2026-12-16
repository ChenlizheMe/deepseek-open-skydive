"""A task stays bound to its original window even when the user changes focus."""

import sys

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QGuiApplication

from . import desktop, viewport, window_capture
from .agent import UserError
from .motion import surface_path
from .pointer import Pointer
from .window_input import WindowInput


def bind(hwnd, state):
    if sys.platform == "win32":
        return WindowTarget(WindowInput(hwnd), state)
    return None


def _logical(point):
    return viewport.to_logical(point, QGuiApplication.screens())


class WindowTarget:
    def __init__(self, inputs, state):
        self.inputs = inputs
        self.hwnd = inputs.hwnd
        self.state = state
        self.identity = inputs.hwnd, inputs.pid, inputs.thread
        self.position = state.window_points.get(self.identity, (500, 500))
        self.overlay = None
        self.pointer_active = False
        self.observed_size = None
        self.native = None
        self.bounds = None
        self.screen = None
        self.refresh_geometry()

    def check(self):
        self.inputs.check()

    def refresh_geometry(self, *, stable=False):
        self.check()
        native = window_capture.client_bounds(self.hwnd)
        if stable and self.observed_size and native.size() != self.observed_size:
            raise UserError("目标窗口尺寸已变化，请重新下达指令")
        self.native = native
        self.screen = (
            QGuiApplication.screenAt(_logical(native.center())) or QGuiApplication.primaryScreen()
        )
        # Use a single scale for the surface, even when a window spans screens.
        origin = _logical(native.topLeft())
        self.bounds = QRect(origin, native.size() / self.screen.devicePixelRatio())

    def pixel(self, position):
        return desktop.locate(QRect(QPoint(), self.native.size()), position)

    def validate_foreground(self, point):
        before = self.bounds
        self.refresh_geometry(stable=True)
        if before != self.bounds or not self.bounds.contains(point):
            raise UserError("窗口已移动，未继续操作")
        offset = (point - self.bounds.topLeft()) * self.screen.devicePixelRatio()
        if not window_capture.visible_at(self.hwnd, self.native.topLeft() + offset):
            raise UserError("目标被遮挡，未继续操作")

    def marker(self, position):
        point = self.native.topLeft() + self.pixel(position)
        if window_capture.visible_at(self.hwnd, point):
            return _logical(point)
        return None

    def refresh_pointer(self):
        point = self.native.topLeft() + self.pixel(self.position)
        self.state.position = _logical(point)
        self.state.bounds = self.bounds
        if not window_capture.visible_at(self.hwnd, point):
            self.hide()
            return False
        if self.overlay is None:
            self.overlay = Pointer()
        if not self.overlay.isVisible() or self.overlay.hotspot != self.state.position:
            self.overlay.show_at(self.state.position)
        return True

    def hide(self):
        if self.overlay is not None:
            self.overlay.hide()

    def release(self):
        self.pointer_active = False
        try:
            self.inputs.release_all()
        finally:
            self.state.held.clear()
            self.hide()

    async def capture(self):
        self.refresh_geometry()
        self.observed_size = self.native.size()
        image = await window_capture.capture(self.inputs, self.observed_size)
        self.refresh_geometry(stable=True)
        return desktop.Frame(self.bounds, self.screen, image)

    def send(self, name, *args):
        self.refresh_geometry(stable=True)
        pixel = self.pixel(self.position)
        self.inputs.dispatch(name, *args, point=(pixel.x(), pixel.y()))
        self.state.held = self.inputs.held.copy()
        if name not in ("press", "type"):
            self.pointer_active = True
            if self.refresh_pointer() and name != "move":
                self.overlay.feedback(name, *args)

    def remember(self):
        points = self.state.window_points
        points[self.identity] = self.position
        if len(points) > 64:
            del points[next(iter(points))]

    async def glide(self, target, pace, duration=None):
        if not all(0 <= v <= 1000 for v in target):
            raise UserError("移动超出目标窗口")
        size = self.bounds.width(), self.bounds.height()
        async for point in surface_path(self.position, target, size, pace, duration):
            self.position = point
            self.send("move")
            self.remember()

    async def dispatch(self, pace, name, *args):
        await pace.checkpoint()
        if name == "move_to":
            await self.glide(args[:2], pace)
        elif name == "move_by":
            await self.glide((self.position[0] + args[0], self.position[1] + args[1]), pace)
        elif name == "drag_to":
            self.send("mouse_down", "left")
            try:
                await self.glide(args[:2], pace, args[2])
            finally:
                self.send("mouse_up", "left")
        else:
            self.send(name, *args)
        self.state.last_action = name
        if name == "scroll":
            self.state.last_scroll = args
        elif name == "drag_to":
            self.state.last_button = "left"
        elif name in ("click", "double_click", "mouse_up", "mouse_down"):
            self.state.last_button = args[0]

    async def execute(self, proposal, progress, pace):
        async def dispatch(name, *args):
            await self.dispatch(pace, name, *args)

        try:
            if proposal.program:
                return await proposal.program.run(dispatch, progress, pace)
            if proposal.action == "type":
                await dispatch("type", proposal.text)
            elif proposal.action in ("click", "scroll") and proposal.point:
                await dispatch("move_to", *proposal.point)
                if proposal.action == "click":
                    await dispatch("click", "left")
                else:
                    await dispatch("scroll", 0, proposal.steps)
            elif proposal.url:
                # Opening a new system application may activate it. Never
                # launch one after the user has moved to a different app.
                if desktop.foreground() != self.hwnd:
                    raise UserError("打开网页可能切换前台，已保留你当前的窗口")
                desktop.open_url(proposal.url)
            else:
                raise UserError("不支持该窗口操作")
        finally:
            try:
                self.inputs.release_all()
            finally:
                self.state.held.clear()
