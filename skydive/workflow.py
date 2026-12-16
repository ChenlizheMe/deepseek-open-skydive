"""One execution path for the desktop and isolated page, including review and monitoring."""

import asyncio
import hashlib
import re
import sys
from dataclasses import replace
from itertools import count
from math import ceil
from time import monotonic

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication

from . import (
    applications,
    desktop,
    harness,
    navigation,
    running_apps,
    screen_intent,
    screenshots,
    services,
    shell_apps,
    taskbar,
    viewport,
    window_input,
    windows,
)
from .advisor import Advisor, can_consult
from .agent import AppLookupError, FocusChanged, InvalidCommand, Proposal, UserError
from .computation import run_python
from .latency import Latency
from .live_vision import LiveVision, Packet
from .motion import motion_duration, motion_steps
from .narrator import Narrator, initial_brief, local_brief
from .observation import Observation, observe, supervise
from .scripts import Loop, Program, key_call
from .tracked_input import adjust_click, within_target


class StaleObservation(Exception):
    """Request another frame instead of acting on an expired observation."""


_GUI_ACTIONS = frozenset(
    {
        "click",
        "hover",
        "type",
        "scroll",
        "script",
        "sequence",
        "open_url",
        "address_bar",
        "submit_search",
        "switch",
        "launch",
        "python",
        "creative",
    }
)
_CLEAR_ONLY_RE = re.compile(
    r"清除|清空|擦掉|去掉|关掉|移除|取消标注|\bclear\b",
    re.IGNORECASE,
)
_RESTYLE_DRAW_RE = re.compile(
    r"改|换|调|移|画|标|圈|框|色|放大|缩小",
    re.IGNORECASE,
)
_FOLLOWUP_ACTION_RE = re.compile(
    r"暂停|播放|按(?:下|一下|空格|回车|[a-z0-9])|点击|点一下|点开|单击|双击|右键|"
    r"拖动|拖拽|悬停|输入|填写|切换|启动|打开|关闭|保存|发送|选择.*(?:工具|菜单|项|按钮)|选中|"
    r"\b(?:pause|press|click|tap|type|drag|select|open|close|submit)\b",
    re.IGNORECASE,
)


def _is_browser_app(name: str) -> bool:
    if not name:
        return False
    checker = getattr(navigation, "is_browser", None)
    return bool(checker(name)) if callable(checker) else name in navigation.BROWSERS


class Workflow:
    def __init__(self, session, screen, focus, transcript, agent):
        self.session = session
        self.prefs = session.preferences
        self.island = session.island
        self.screen = screen
        self.focus = focus
        self.agent = agent
        self.transcript = transcript
        self.browser = session.browser
        self.pace = session.pace
        self.route = session.route
        self.guard = desktop.PointerGuard(session.pointer)
        self.guard.fast = self.route.fast
        self.state = harness.RunState(self.route)
        self.frame = None
        self.url = ""
        self.last_tick = None
        self.steering = ""
        self.revision = 0
        self.action_revision = 0
        self.planning = None
        self.advisor = Advisor()
        self.narrator = Narrator(self.narrated)
        self.live = None
        self.captured_at = 0.0
        self.corrected = None
        self.bound_click = None
        self.live_source = None
        self.command_result = ""
        self.web_task = navigation.web_request(transcript) or self.route.prepare_play
        self.typed_in = None
        self.turns = count()
        self.focus_stage = "任务开始"
        self.sent_inputs = 0
        self.control = None
        self.single_sent = False
        self.availability = None
        self.focus_info = window_input.FocusSnapshot()
        self._last_status = ""
        self.preferred_browser = None

    def _find_browser(self):
        return next(
            (app for app in sorted(navigation.BROWSERS) if applications.mentioned(self.transcript, app)),
            "",
        )

    def viewing(self, screen):
        if screen is not None and screen in QGuiApplication.screens():
            self.session.screen = self.screen = screen
        if self.prefs.attention:
            self.session.attention.show_on(self.screen, motion=self.prefs.motion)

    async def desktop_frame(self):
        # The editor may steal focus while the user is typing a follow-up.
        while self.session.composing is True:
            await asyncio.sleep(0.03)
        if self.session.composer:
            self.session.composer.finish_dismissal()
        frame = await desktop.filtered_frame(self.screen)
        if frame is not None:
            self.check()
            return frame
        visible = self.island.isVisible() is True
        if visible:
            self.island.conceal()
        async with self.session.attention.suspended():
            if visible:
                await asyncio.sleep(0.016)
            self.check()
            return desktop.capture(self.screen)

    def status(self, message):
        if not message:
            return
        if (
            self.island.mode == "wait"
            and message == self._last_status
            and self.island.title == message
            and self.island.isVisible() is not False
        ):
            return
        self._last_status = message
        self.island.show_state(self.screen, "wait", message)

    def status_line(self):
        """Show or restore a calm, concrete summary without clobbering active step captions."""
        if (
            self.island.mode == "wait"
            and self._last_status
            and self.island.title == self._last_status
            and self.island.isVisible() is not False
        ):
            return
        summary = self._last_status or local_brief(
            self.steering or self.transcript,
            () if self.steering else self.state.recent,
            browser=bool(self.browser),
        )
        self.status(summary)

    def narrated(self, text):
        if self.session.approval is None and self.island.mode not in ("confirm", "done", "error"):
            self.status(text)

    def progress(self, count, left):
        if self.revision != self.action_revision:
            raise StaleObservation
        if self.live and self.live.active:
            if self.live.cut:
                raise StaleObservation
            return
        if left != self.last_tick:
            self.last_tick = left
            prefix = "观察中 · " if self.session.monitoring else ""
            self.status(f"{prefix}已执行 {count} 次 · 剩余 {left} 秒 · {self.pace.speed:g}×")

    def check(self):
        if self.screen not in QGuiApplication.screens():
            raise UserError("目标屏幕已断开")
        if self.browser and (not self.browser.active or self.browser.page.url != self.url):
            raise UserError("页面已切换，操作已停止")

    async def capture(self):
        self.check()
        if self.browser:
            self.viewing(await self.browser.update_viewport())
            jpeg = await self.browser.capture()
            self.captured_at = monotonic()
            return jpeg
        self.check_foreground()
        self.viewing(self.screen)
        self.frame = await self.desktop_frame()
        self.check_foreground()
        self.captured_at = monotonic()
        return await asyncio.to_thread(self.frame.jpeg, 960 if self.route.fast else 1920)

    def check_foreground(self):
        if self.browser:
            return
        current = desktop.foreground()
        if current != self.focus:
            if self.sent_inputs > 0 and desktop._owned_popup(self.focus, current):
                return
            raise FocusChanged(self.focus, current)
        control = window_input.foreground_control(current)
        if control and self.control and control != self.control:
            if self.sent_inputs > 0:
                self.control = control
                return
            raise FocusChanged(current, current)
        if control:
            self.control = control

    async def recover_focus(self, event):
        """Discard only the interrupted action, preserving the goal, history and deadline."""
        self.guard.check()
        self.advisor.discard()
        self.narrator.hold()
        await self.close_live()
        self.typed_in = None
        self.corrected = self.bound_click = None
        # Menus often leave a brief gap with no foreground HWND. Let the popup
        # finish showing before sampling and keep only the latest observation.
        for delay in (0.04, 0.08, 0.16):
            await asyncio.sleep(delay)
            current = desktop.foreground()
            if current:
                break
        control_changed = bool(current and event.previous == event.current == current)
        self.state.focus_changed(
            event.previous, current, self.focus_stage, self.sent_inputs, control=control_changed
        )
        self.control = None
        self.command_result = "焦点已变化，已丢弃旧画面的待执行动作，按新图继续"
        self.session.focus = self.focus = current
        if current and self.prefs.handoff and not control_changed:
            self.viewing(viewport.target_screen(current))
            if self.guard.active:
                self.guard.show(self.screen.geometry())
        self.status("正在核对新画面")

    def input_sent(self):
        self.sent_inputs += 1
        if self.live:
            self.live.acted()

    def key_sent(self):
        # Commit at native dispatch. Focus can change before execute() returns.
        self.single_sent = True
        self.input_sent()

    async def local_frame(self):
        # Never change the planning frame or its focus while inference is running.
        if (
            self.pace.paused
            or self.pace.speaking
            or self.session.composing is True
            or self.session.approval is not None
            or self.session.monitoring is True
        ):
            return None
        self.check()
        if self.browser:
            return await self.browser.capture()
        if desktop.foreground() != self.focus:
            return None
        frame = await desktop.filtered_frame(self.screen)
        if frame is not None:
            self.check()
            return frame if desktop.foreground() == self.focus else None
        if self.island.isVisible() is True:
            self.island.conceal()
            return None
        return desktop.capture(self.screen)

    async def close_live(self):
        if self.live:
            camera, self.live = self.live, None
            await camera.close()

    def before_input(self, name):
        self.check_foreground()
        if self.revision != self.action_revision or (self.live and self.live.cut):
            raise StaleObservation
        if (
            name == "click"
            and self.live
            and self.bound_click
            and not within_target(self.bound_click, self.live.track, monotonic())
        ):
            raise StaleObservation

    async def sample(self):
        self.check()
        if self.browser:
            self.viewing(await self.browser.update_viewport())
            return await self.browser.capture()
        frame = await self.desktop_frame()
        return await asyncio.to_thread(frame.jpeg, 1120)

    async def monitor(self, goal, seconds):
        deadline = monotonic() + seconds

        async def present(message, code):
            self.check()
            if code:
                await self.session.paint(self.screen, code)
            left = max(0, ceil(deadline - monotonic()))
            self.status(f"观察中 · {left} 秒 · {message}")

        self.status(f"正在观察 · {seconds} 秒 · Esc 停止")
        self.session.monitoring = True
        try:
            return await observe(self.agent, goal, self.sample, present, seconds, self.pace)
        finally:
            self.session.monitoring = False

    def restrict(self, proposal):
        if (proposal.action == "watch" or proposal.monitor) and not self.prefs.watch:
            raise UserError("连续观察已在设置中关闭")
        if proposal.action == "watch":
            return replace(proposal, seconds=min(proposal.seconds, self.prefs.watch_seconds))
        if proposal.action == "python":
            if not self.prefs.all_access:
                raise UserError("已禁用模型 Python，可在「通用」开启 All")
            return replace(proposal, seconds=min(proposal.seconds, self.prefs.script_seconds))
        if proposal.program:
            cap = self.prefs.script_seconds
            if proposal.monitor:
                cap = min(cap, self.prefs.watch_seconds)
            program = replace(proposal.program, seconds=min(proposal.program.seconds, cap))
            return replace(proposal, program=program)
        return proposal

    async def review(self, proposal, target):
        if not self.prefs.all_access:
            await self.session._approve(self.screen, proposal, target)
        await self.pace.checkpoint()
        self.check()
        if proposal.action in ("switch", "launch"):
            self.check_foreground()

    async def indicate_button(self, x, y):
        """Show the actual Explorer button without borrowing the physical cursor."""
        if not self.guard.active:
            return False
        point = viewport.to_logical(QPoint(x, y), QGuiApplication.screens())
        screen = QGuiApplication.screenAt(point)
        if screen is None:
            return False
        start = self.guard.show(screen.geometry())
        delta = point - start
        duration = motion_duration(delta.manhattanLength())
        async for fraction in motion_steps(self.pace, duration):
            if not self.guard.active:
                return False
            position = start + delta * fraction
            if position != self.guard.state.position:
                self.guard.move(position)
        return self.guard.state.position == point

    def follow_app(self, target):
        self.control = None
        if self.focus != target.handle:
            self.state.focus_changed(self.focus, target.handle, "已切换窗口", self.sent_inputs)
            self.typed_in = None
        self.session.focus = self.focus = target.handle
        self.viewing(viewport.target_screen(target.handle))
        self.guard.show(self.screen.geometry())

    def needs_launch(self):
        return navigation.opening(self.transcript) or any(
            verb in self.transcript for verb in ("登录", "登陆", "重启")
        )

    async def follow_browser(self):
        """A URL can open on a different monitor, even if the caller had focus."""
        original = self.focus
        for delay in (0.08, 0.12, 0.2, 0.3, 0.5, 0.6):
            await self.pace.delay(delay)
            handle = desktop.foreground()
            if _is_browser_app(applications.foreground_name(handle)):
                if sys.platform == "win32" and not running_apps.browser_frame(handle):
                    continue
                self.follow_app(windows.Window(handle, "浏览器"))
                return True
            if handle and handle != original:
                return False
        if self.prefs.handoff and desktop.foreground() == original:
            handler = await asyncio.to_thread(applications.default_browser)
            if handler:
                target = await applications.present_browser(handler, original)
                self.follow_app(target)
                return True
        return False

    async def launch(self, name, *, reuse_only=False):
        reuse_only = reuse_only or applications.switch_requested(self.transcript)
        self.status(f"正在切换到 {name}" if reuse_only else f"正在打开 {name}")
        if name == "浏览器" and not await asyncio.to_thread(applications.default_browser):
            if reuse_only:
                raise UserError("未能识别默认浏览器，请指定浏览器名称")
            desktop.open_url(navigation.HOME)
            if not await self.follow_browser():
                raise UserError("已请求打开默认浏览器，尚未确认前台窗口")
            self.state.milestones.append("已切到默认浏览器，继续完成后续目标")
            return

        def activated():
            if self.guard.active:
                self.guard.overlay.feedback("click", "left")

        with (
            Latency.of(self.session).launch(),
            shell_apps.indicating(self.indicate_button, activated),
        ):
            creative = self.session.creative
            if name in ("Blender", "Photoshop") and (self.route.kind != "creative" or reuse_only):
                creative = None
            options = {"reuse_only": True} if reuse_only else {}
            if not reuse_only and self.route.kind == "launch" and navigation.browser_alias(name):
                options["new_window"] = True
            target = await applications.open_app(name, creative=creative, present=True, **options)
        self.follow_app(target)
        self.state.milestones.append(f"已打开并核实 {name}，接着完成后续步骤")

    async def switch(self, proposal):
        if self.browser or not self.prefs.handoff:
            raise UserError("当前模式不允许切换应用")
        name = applications.known_name(proposal.app)
        if name or proposal.action == "launch":
            name = name or proposal.app
            if not applications.mentioned(self.transcript, name):
                raise InvalidCommand("应用名与用户目标不符，请核实应用或网页入口")
            await self.review(replace(proposal, app=name), None)
            await self.launch(name, reuse_only=proposal.action == "switch")
        else:
            target = windows.find_window(proposal.app)
            await self.review(replace(proposal, app=target.title), None)
            await windows.activate(target)
            self.follow_app(target)
        self.check()

    async def focus_at_point(self, proposal, target, current):
        if target is None or self.route.fast or not self.prefs.handoff:
            return current
        if proposal.action not in ("click", "type", "hover") and not (
            proposal.program
            and any(
                getattr(step, "name", "")
                in ("click", "double_click", "drag_to", "mouse_down", "hover")
                for step in proposal.program.body
            )
        ):
            return current
        other = windows.inactive_window(target, self.screen, self.focus)
        if other is None:
            return current
        before_rect = windows.window_rect(other.handle)
        self.verify_input()
        await windows.activate(other)
        self.follow_app(other)
        if before_rect is not None and proposal.point is not None:
            after = await self.desktop_frame()
            if (
                desktop.foreground() == other.handle
                and windows.window_rect(other.handle) == before_rect
                and windows.window_at_point(target, self.screen) == other.handle
                and not current.changed(after, proposal.point, local=True)
            ):
                self.state.focus_event = None
                self.frame = after
                return after
        # Activation can reveal a modal, move the target or rearrange the desktop.
        # Never replay the click using positions from an unverified observation.
        self.command_result = "已将点击位置的窗口切至前台，尚未点击，请按新图重新定位"
        raise StaleObservation

    def verify_input(self):
        self.check()
        self.guard.check()
        if self.revision != self.action_revision:
            raise StaleObservation
        self.check_foreground()

    async def _browser_type(self, text: str, message: str):
        if "\n" not in text and "\r" not in text and "\t" not in text:
            await self.browser.execute(Proposal("type", message, text=text), self.progress)
            return
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for line_idx, line in enumerate(lines):
            parts = line.split("\t")
            for part_idx, part in enumerate(parts):
                if part:
                    await self.browser.execute(Proposal("type", message, text=part), self.progress)
                if part_idx < len(parts) - 1:
                    await self.browser.page.keyboard.press("Tab")
            if line_idx < len(lines) - 1:
                await self.browser.page.keyboard.press("Shift+Enter")

    async def _browser_act(self, proposal):
        if self.live:
            self.live.active = True
        if proposal.action == "hover":
            if proposal.point is None:
                raise UserError("不支持该浏览器操作")
            await self.browser.dispatch("move_to", *proposal.point)
            await self.pace.delay(0.04)
            return "已执行"
        if proposal.action == "type" and (
            proposal.point is not None
            or proposal.submit
            or "\n" in proposal.text
            or "\t" in proposal.text
        ):
            if proposal.point is not None:
                await self.browser.execute(
                    Proposal("click", proposal.message, point=proposal.point), self.progress
                )
                await self.pace.delay(0.03)
            await self._browser_type(proposal.text, proposal.message)
            if proposal.submit:
                await self.pace.delay(0.02)
                await self.browser.page.keyboard.press("Enter")
            return "已执行"
        if proposal.program:
            extended = {"hover", "type", "shortcut"}

            def uses_extended(nodes):
                return any(
                    uses_extended(n.body) if isinstance(n, Loop) else n.name in extended
                    for n in nodes
                )

            if uses_extended(proposal.program.body):
                mod_map = {"ctrl": "Control", "alt": "Alt", "shift": "Shift", "cmd": "Meta"}
                key_map = {
                    "enter": "Enter",
                    "esc": "Escape",
                    "backspace": "Backspace",
                    "delete": "Delete",
                    "tab": "Tab",
                    "space": "Space",
                    "up": "ArrowUp",
                    "down": "ArrowDown",
                    "left": "ArrowLeft",
                    "right": "ArrowRight",
                    "home": "Home",
                    "end": "End",
                    "pageup": "PageUp",
                    "pagedown": "PageDown",
                }

                async def browser_dispatch(name, *args):
                    if name == "hover":
                        await self.browser.dispatch("move_to", *args)
                    elif name == "type":
                        await self._browser_type(args[0], proposal.message)
                    elif name == "shortcut":
                        parts = args[0].split("+")
                        mods = [mod_map.get(m, m.capitalize()) for m in parts[:-1]]
                        chord = "+".join([*mods, key_map.get(parts[-1], parts[-1])])
                        await self.browser.page.keyboard.press(chord)
                    else:
                        await self.browser.dispatch(name, *args)

                count, expired = await proposal.program.run(
                    browser_dispatch, self.progress, self.pace
                )
                return f"{'时间到' if expired else '执行结束'} · {count} 次操作"
        return await self.browser.execute(proposal, self.progress)

    async def act(self, proposal):
        await self.pace.checkpoint()
        self.check()
        if self.revision != self.action_revision:
            raise StaleObservation
        if self.browser:
            return await self._browser_act(proposal)
        if self.pace.speaking:
            self.status("松开说话快捷键以执行")
        self.pace.desktop = True
        try:
            await self.pace.checkpoint()
            self.verify_input()
            current = await self.desktop_frame()
            self.verify_input()
            if self.live and not proposal.monitor:
                await self.live.verify(current)
                self.verify_input()
                if self.route.fast and self.prefs.all_access and proposal.attention:
                    adjusted = adjust_click(proposal, self.live.track, monotonic())
                    if adjusted is None:
                        raise StaleObservation
                    if adjusted is not proposal:
                        self.corrected = adjusted
                    if self.corrected or within_target(adjusted, self.live.track, monotonic()):
                        self.bound_click = adjusted
            self.guard.before_input = self.before_input
            self.guard.on_input = (
                self.key_sent if self.route.key and proposal.program else self.input_sent
            )
            # Taskbar and tray buttons flash for unread messages. Outside the
            # work area only the whole-frame comparison decides staleness.
            target = desktop.locate(current.bounds, proposal.point) if proposal.point else None
            local = target is None or self.screen.availableGeometry().contains(target)
            if self.frame.changed(
                current, proposal.point, moving=self.route.fast, local=local and not self.corrected
            ):
                raise StaleObservation
            current = await self.focus_at_point(proposal, target, current)
            if (
                (proposal.program and len(proposal.program.body) > 1)
                or (proposal.action == "type" and proposal.point is not None)
            ) and sys.platform == "win32":
                self.guard.watched_focus = self.focus
            if proposal.action == "move":
                physical = screen_intent.wants_pointer(self.transcript)
                await desktop.move_pointer(
                    current, self.focus, proposal.point, self.pace, self.guard, physical=physical
                )
                if not physical:
                    await self.pace.delay(0.18)
                return "已移动系统鼠标" if physical else "已移动 Skydive 指针"
            outcome = await desktop.execute(
                self.corrected or proposal,
                current,
                self.focus,
                self.progress,
                self.pace,
                self.guard,
            )
            if (
                not self.route.fast
                and not proposal.prepare
                and self.sent_inputs > 0
                and desktop.foreground() == self.focus
            ):
                control = window_input.foreground_control(self.focus)
                if control:
                    self.control = control
            return outcome
        finally:
            self.guard.watched_focus = None
            self.guard.before_input = self.guard.on_input = None
            self.pace.desktop = False

    async def export_capture(self, proposal):
        request = proposal.screenshot
        self.session.exported_capture = True
        if not self.prefs.all_access:
            await self.session._approve(self.screen, proposal)
        await self.pace.checkpoint()
        if self.guard.overlay:
            self.guard.end()
        self.session.attention.clear(immediate=True)
        self.session.canvas.clear()
        origin = self.session.origin
        original = origin and not self.frame
        screen = origin.screen if original else self.screen
        if self.session.composer and request.target == "screen":
            self.session.composer.finish_dismissal()
        editor = self.session.composer if self.session.composing else None
        if editor and request.target == "screen":
            editor.setWindowOpacity(0)
        try:
            return await screenshots.take(
                request,
                screen=screen,
                focus=origin.focus if original else self.focus,
                hide=self.island.clear,
            )
        finally:
            if editor:
                editor.setWindowOpacity(1)

    async def run_group(self, proposal):
        result = await self.act(proposal)
        if isinstance(result, tuple):
            count, expired = result
            status = "已到时限，可能只执行了部分指令" if expired else "已执行完毕"
            self.command_result = f"{status}，共 {count} 次输入，请核对画面"
        elif isinstance(result, str):
            self.command_result = result
        return result

    def _needs_followup_after(self, proposal) -> bool:
        if proposal.follow_up:
            return True
        if self.route.single or proposal.action not in ("watch", "draw", "clear"):
            return False
        if any(r.get("action") in _GUI_ACTIONS for r in self.state.recent):
            return False
        if any(r.get("action") == proposal.action for r in self.state.recent):
            return False
        goal = self.steering or self.transcript
        if proposal.action == "clear":
            if any(r.get("action") == "draw" for r in self.state.recent):
                return False
            if _CLEAR_ONLY_RE.search(goal):
                return False
            return bool(_FOLLOWUP_ACTION_RE.search(goal) or _RESTYLE_DRAW_RE.search(goal))
        return bool(_FOLLOWUP_ACTION_RE.search(goal))

    async def perform(self, proposal, target):
        if proposal.screenshot:
            if not screenshots.requests_capture(self.transcript):
                raise InvalidCommand("用户没有要求导出截图，请直接使用当前画面")
            return await self.export_capture(proposal)
        marker = self.browser and proposal.point and not self.prefs.all_access
        if marker:
            await self.browser.mark(proposal.point)
        try:
            await self.review(proposal, target)
        finally:
            if marker:
                await self.browser.clear_marker()
        if proposal.drawing and proposal.action != "draw":
            await self.session.paint(self.screen, proposal.drawing)

        if proposal.action == "wait":
            self.status(proposal.summary)
            if self.live:
                self.live.active = True
                await self.live.wait_for_change(min(1.2, 0.24 * (1 + self.state.unchanged)))
            else:
                await self.pace.delay(0.16)
            return None
        if proposal.action == "python":
            self.status(f"正在运行 Python · 最多 {proposal.seconds} 秒 · Esc 停止")
            return await run_python(proposal, self.session, self.screen)
        self.status(proposal.summary)
        if proposal.action == "watch":
            result = await self.monitor(proposal.goal, proposal.seconds)
        elif proposal.monitor:
            result = await supervise(
                self.act(proposal), self.monitor(self.transcript, proposal.program.seconds)
            )
        elif proposal.program and proposal.observe and len(proposal.program.body) > 1:
            result = await self.run_group(proposal)
        else:
            result = await self.act(proposal)
        if isinstance(result, Observation):
            # A stop condition or observation timeout ends even an observe=true
            # script. Never let final image encoding delay input cancellation.
            self.check()
            if result.drawing:
                await self.session.paint(self.screen, result.drawing)
            if proposal.action == "watch" and (
                proposal.follow_up or (result.finished and self._needs_followup_after(proposal))
            ):
                if result.finished:
                    self.command_result = (
                        f"已观察到目标：{result.message}，请核对当前画面执行后续动作"
                    )
                else:
                    self.command_result = (
                        f"观察超时未发现目标：{result.message}，请核对当前画面决定是否继续或结束"
                    )
                return None
            return result.message
        if proposal.action == "move":
            return result
        if proposal.program and not proposal.observe:
            if isinstance(result, tuple):
                return f"脚本结束 · {result[0]} 次操作"
            return result
        if not self.browser:
            self.typed_in = (
                self.focus if proposal.action == "type" and not proposal.submit else None
            )
            if proposal.url:
                self.web_task = True
                if not await self.follow_browser():
                    self.command_result = "网址已交给系统，尚未确认浏览器前台，先核实再输入"
        return None

    async def run(self):
        self.session.viewer = self
        try:
            if not (self.browser and self.browser.headless):
                overlay = self.guard.begin(self.screen)
                if self.browser and not self.browser.headless:
                    self.browser.hide_pointer()
                    self.browser.overlay = overlay
            request = screenshots.local_request(self.transcript)
            if request:
                # A complete native request never needs a planner frame.
                proposal = Proposal("screenshot", request.preview, screenshot=request)
                return await self.export_capture(proposal), None
            try:
                message = await services.dispatch(self)
            except FocusChanged as event:
                if not self.session.key or self.route.kind not in (
                    "desktop",
                    "launch",
                    "play",
                    "chat",
                ):
                    raise
                await self.recover_focus(event)
                message = None
            except AppLookupError as exc:
                if not self.session.key or self.route.kind not in ("desktop", "launch"):
                    raise
                await self.repair(exc)
                message = None
            if message is not None:
                return message, None
            if self.route.continuous:
                limit = self.route.duration or 5400
                timer = asyncio.timeout(limit)
                try:
                    async with timer:
                        return await self.supervised()
                except TimeoutError:
                    if timer.expired():
                        return f"本次操作已到 {limit} 秒 · 已执行 {self.state.turns} 步", None
                    raise
            return await self.supervised()
        finally:
            self.guard.end()
            await self.close_live()
            if self.session.viewer is self:
                self.session.viewer = None
                self.session.attention.clear()
                if self.browser:
                    self.browser.hide_pointer()

    async def supervised(self):
        if self.browser:
            return await self.steps()
        while True:
            try:
                return await supervise(self.steps(), self.guard.watch())
            except FocusChanged as event:
                # supervise has cancelled and joined the old command, including
                # its button/modifier cleanup, before the next capture.
                await self.recover_focus(event)

    def pointer_info(self):
        if self.browser:
            return {"位置": self.browser.position, "按下": sorted(self.browser.held)}
        state = self.guard.state
        if state.position is None or state.bounds != self.frame.bounds:
            return None
        relative = state.position - state.bounds.topLeft()
        return {
            "位置": [
                round(1000 * relative.x() / max(1, state.bounds.width() - 1)),
                round(1000 * relative.y() / max(1, state.bounds.height() - 1)),
            ],
            "按下": sorted(state.held),
            "最近操作": state.last_action,
        }

    def steer(self, text):
        """Replace the immediate goal while keeping the task clock and verified history."""
        self.steering = text
        self.revision += 1
        self.advisor.discard()
        if self.live:
            self.live.active = False
        self.state.unchanged = 0
        if self.planning:
            self.planning.cancel()
        self._last_status = ""
        self.status(initial_brief(text, browser=bool(self.browser)))

    async def decide(self, jpeg):
        latest = jpeg[-1] if isinstance(jpeg, list) and jpeg else jpeg
        has_image = not self.browser and self.frame is not None and isinstance(latest, bytes)
        self.agent.latest_image = (latest, self.frame.image) if has_image else None
        self.agent.focus_box = self.focus_info.focus_box if has_image else None
        self.agent.edit_box = self.focus_info.edit_box if has_image else None
        plan = self.agent.plan(self.transcript, jpeg, list(self.state.recent))
        revision = self.revision
        self.planning = asyncio.create_task(plan)
        try:
            return await self.planning
        except asyncio.CancelledError:
            if revision != self.revision and not asyncio.current_task().cancelling():
                return None
            raise
        finally:
            self.planning = None
            self.agent.latest_image = None
            self.agent.focus_box = None
            self.agent.edit_box = None

    def _has_prior_input_focus(self) -> bool:
        if self.state.focus_event:
            return False
        if self.typed_in is not None and self.typed_in == self.focus:
            return True
        passive = {"draw", "clear", "wait", "watch", "mark", "move"}
        for entry in reversed(self.state.recent):
            action = entry.get("action")
            if action in passive:
                continue
            return action in ("click", "type", "address_bar", "sequence", "script")
        return False

    def desktop_proposal(self, proposal, foreground):
        if self.route.key and not self.single_sent:
            key = self.route.key
            aliases = {"address_bar": "ctrl+l", "submit_search": "enter"}
            if proposal.action in aliases:
                first = key_call(aliases[proposal.action])
            elif proposal.program:
                first = proposal.program.body[0]
                while isinstance(first, Loop):
                    first = first.body[0]
            elif proposal.action in ("switch", "launch", "click", "wait", "done"):
                return proposal
            else:
                raise InvalidCommand(f"只需按一次 {key}，请先核实焦点")
            # The model may batch duplicate taps or emit a repetition loop. Only
            # a verified, requested first key can consume the single press.
            if first != key_call(key):
                raise InvalidCommand(f"只需按一次 {key}，需要聚焦时先单独点击或切换")
            return replace(
                proposal,
                action="script",
                program=Program(f"press({key!r})", 1, (first,)),
                point=None,
                message=f"按一次 {key}",
                monitor=False,
                observe=True,
            )
        if self.browser or self.route.fast:
            return proposal
        if proposal.action in ("launch", "switch"):
            if navigation.default_browser_request(self.transcript, proposal.app):
                return replace(proposal, action="launch", app="浏览器")
            if (
                proposal.action == "launch"
                and self.web_task
                and not applications.mentioned(self.transcript, proposal.app)
            ):
                raise InvalidCommand("未指定这个应用，请用 open_url 或 web_search 打开网页")
        if proposal.url and self.preferred_browser:
            if foreground != self.preferred_browser:
                return Proposal("launch", "切换到指定浏览器", app=self.preferred_browser)
            return replace(proposal, app=foreground)
        submitting = (
            proposal.action == "submit_search"
            or (proposal.action == "type" and proposal.submit and proposal.point is None)
            or (
                proposal.program
                and any(getattr(call, "args", ()) == ("enter",) for call in proposal.program.body)
            )
        )
        if submitting and self.typed_in is not None and self.typed_in != self.focus:
            raise InvalidCommand("输入文字后前台窗口已改变，请重新核实目标")
        if (
            self.web_task
            and proposal.action == "type"
            and proposal.point is None
            and not _is_browser_app(foreground)
            and navigation.opening(self.transcript)
        ):
            raise InvalidCommand("浏览器尚未在前台，网页请直接用 open_url 或 web_search")
        bare_type = (proposal.action == "type" and proposal.point is None) or (
            proposal.program
            and proposal.point is None
            and proposal.program.body
            and getattr(proposal.program.body[0], "name", "") == "type"
        )
        if bare_type and (
            self.focus_info.shell
            or (self.focus_info.input_focused is False and not self._has_prior_input_focus())
        ):
            raise InvalidCommand(
                "当前未聚焦输入框，请给 type 提供输入框坐标 x,y 或先 click 聚焦"
            )
        return proposal

    def first_play_input(self, proposal):
        """Validate the handoff before the first visually grounded play input."""
        if not self.route.prepare_play or not proposal.playing:
            return proposal
        if proposal.action not in ("click", "hover", "sequence", "script", "scroll"):
            raise InvalidCommand("playing 需要已确认目标画面上的第一步输入")
        if proposal.action == "script":
            from .agent import _one_input

            proposal = _one_input(proposal)
        if self.route.single and proposal.action == "sequence":
            raise InvalidCommand("只做一步，请只给一次输入")
        return proposal

    async def begin_play(self):
        # Never change profiles until the input actually succeeded on the intended frame.
        await self.close_live()
        self.session.route = self.state.task = self.route = replace(
            self.route, kind="play", prepare_play=False
        )
        self.state.milestones.append("完成条件是实际进行游戏并看图核实，打开页面或关闭提示仅是准备")
        self.agent.fast = self.guard.fast = True

    def signature(self, jpeg):
        if self.frame:
            return self.frame.signature()
        return hashlib.blake2s(jpeg, digest_size=24).digest()

    async def evidence(self, jpeg):
        if not self.prefs.watch or self.route.single:
            await self.close_live()
            return Packet([jpeg])
        source = (self.screen, self.url, self.revision)
        if self.frame:
            source += (self.frame.bounds, self.frame.image.size())
        if self.live_source != source:
            await self.close_live()
            self.live_source = source
        if not self.live:
            self.live = LiveVision(self.local_frame, fast=self.route.fast)
        return await self.live.begin(jpeg, self.frame or jpeg, self.captured_at, self.prefs.frames)

    async def settle(self, proposal):
        deadline = 0.04 if self.route.fast else 0.09
        if self.live and self.live.active and self.live.inputs:
            # Overlap the settling delay with the action's trailing animation.
            # Never send a partial group to the planner.
            await self.live.wait_for_change(deadline / self.pace.speed)
        elif proposal.action != "wait" or not self.live:
            if self.live:
                self.live.active = False
            await self.pace.delay(deadline)

    async def steps(self):
        try:
            return await self._steps()
        finally:
            await self.narrator.close()
            await self.advisor.close()

    async def repair(self, error):
        self.narrator.hold()
        if not self.state.repair(str(error)):
            raise error
        self.advisor.discard()
        await self.close_live()
        self.command_result = f"上次未执行，{error}。请依据新画面修正或换一种方式"
        self.status("正在核对画面，调整操作")

    async def _steps(self):
        if self.browser:
            self.status(initial_brief(self.transcript, browser=True))
            self.browser.pace = self.pace
            await self.browser.open()
        state = self.state
        self.agent.fast = self.route.fast
        self.agent.input_mode = "页面" if self.browser else "桌面前台"
        self.agent.surface = (
            "当前网页" if self.browser else "完整显示器，包括可见应用、桌面与任务栏"
        )
        stale = 0
        need_availability = (
            not self.browser
            and not self.route.fast
            and not self.route.subject
            and not self.state.focus_event
        )
        for turn in self.turns:
            if self.route.continuous and turn >= 7200:
                return f"连续任务已执行 {turn} 步，已自动停止", None
            await self.pace.checkpoint()
            if self.browser:
                self.url = self.browser.page.url
            if self.live:
                self.live.active = False
            self.corrected = None
            self.bound_click = None
            self.sent_inputs = 0
            revision = self.revision
            started = monotonic()
            self.status_line()
            if turn == 0 and need_availability:
                jpeg, self.availability = await asyncio.gather(
                    self.capture(),
                    asyncio.to_thread(applications.availability, self.transcript),
                )
            else:
                jpeg = await self.capture()
            taskbar_notes = {}
            use_os_focus = not self.browser and (
                not hasattr(desktop.foreground, "_mock_name")
                or hasattr(window_input.inspect_focus, "_mock_name")
            )
            focus_future = (
                asyncio.to_thread(window_input.inspect_focus, self.screen, self.focus)
                if use_os_focus
                else None
            )
            if turn == 0 and not self.browser and not self.route.fast:
                if focus_future is not None:
                    packet, _, self.focus_info = await asyncio.gather(
                        self.evidence(jpeg),
                        taskbar.annotate(taskbar_notes, self.transcript, self.frame),
                        focus_future,
                    )
                else:
                    self.focus_info = window_input.FocusSnapshot()
                    packet, _ = await asyncio.gather(
                        self.evidence(jpeg),
                        taskbar.annotate(taskbar_notes, self.transcript, self.frame),
                    )
            elif focus_future is not None:
                packet, self.focus_info = await asyncio.gather(self.evidence(jpeg), focus_future)
            else:
                self.focus_info = window_input.FocusSnapshot()
                packet = await self.evidence(jpeg)
            if revision != self.revision:
                await self.close_live()
                continue
            state.view(
                self.signature(jpeg), transient=len(packet.images) > 1 or packet.target_moved
            )
            self.status_line()
            self.agent.context = self.session.memory.context(self.session.scope(), self.prefs)
            self.agent.pointer = self.pointer_info()
            self.agent.progress = state.packet()
            if self.route.kind == "chat" and self.web_task:
                self.agent.progress["公开查询"] = True
            if self.single_sent:
                self.agent.progress["本步已输入"] = True
            if self.availability and not self.route.fast and state.turns < 2:
                self.agent.progress["本机线索"] = self.availability
            foreground = ""
            if not self.browser and not self.route.fast:
                foreground = self.focus_info.app or applications.foreground_name(self.focus)
                if foreground:
                    self.agent.progress["前台应用"] = foreground
                if self.focus_info.focus_box is not None:
                    self.agent.progress["前台窗口区域"] = list(self.focus_info.focus_box)
                if self.focus_info.shell or self.focus_info.input_focused is False:
                    self.agent.progress["输入焦点"] = (
                        "未聚焦输入框（输入文字必须给 type 传 x,y 或先 click 目标框）"
                    )
                elif self.focus_info.input_focused is True:
                    if self.focus_info.edit_box is not None:
                        self.agent.progress["输入焦点"] = (
                            f"输入框已聚焦 {list(self.focus_info.edit_box)}"
                            "（若目标在其他输入框，必须给 type 传目标 x,y）"
                        )
                    else:
                        self.agent.progress["输入焦点"] = (
                            "当前控件可输入文字（若目标在其他输入框，必须给 type 传目标 x,y）"
                        )
                if self.web_task and _is_browser_app(foreground):
                    self.agent.progress["浏览器输入"] = True
            if self.route.prepare_play:
                self.agent.progress["准备游戏"] = True
                self.agent.progress.pop("只做一步", None)
            packet.annotate(self.agent.progress)
            if taskbar_notes:
                self.agent.progress.update(taskbar_notes)
            scope = (self.screen, self.focus, self.url, revision, self.steering)
            self.advisor.update(self.agent.progress, turn, scope)
            if stale:
                self.agent.progress["重试次数"] = stale
                if not self.command_result:
                    self.agent.progress["反馈"] = "画面变化过大，上个动作没有执行，请重新定位"
            if self.command_result:
                self.agent.progress["上段执行"] = self.command_result
                self.command_result = ""
            if self.steering:
                self.agent.progress["临时要求"] = self.steering
            self.check_foreground()
            self.focus_stage = "规划中"
            self.sent_inputs = 0
            self.state.focus_event = None
            try:
                if not self.browser and sys.platform == "win32":
                    self.guard.watched_focus = self.focus
                proposal = await self.decide(packet.images if len(packet.images) > 1 else jpeg)
                self.check_foreground()
                if proposal is not None and revision == self.revision:
                    if proposal.url and self.preferred_browser is None:
                        self.preferred_browser = await asyncio.to_thread(self._find_browser)
                    proposal = self.desktop_proposal(proposal, foreground)
                    proposal = self.first_play_input(proposal)
            except InvalidCommand as exc:
                await self.repair(exc)
                continue
            finally:
                self.guard.watched_focus = None
                self.narrator.hold()
                del packet
                if self.live:
                    self.live.active = False
            if proposal is None or revision != self.revision:
                await self.close_live()
                continue
            if self.single_sent and proposal.action != "done":
                return "已发出一步输入，焦点变化后未追加操作", None
            proposal = self.restrict(proposal)
            if not self.browser and not self.route.fast:
                proposal = taskbar.resolve_click(
                    proposal, self.steering or self.transcript, self.frame, state.recent
                )
            self.action_revision = revision
            if self.steering and proposal.steering_complete:
                self.steering = ""
                self.advisor.discard()
                if proposal.action == "done" and not self.route.single:
                    state.remember(proposal)
                    continue
            state.last_latency = monotonic() - started
            if self.route.fast and proposal.program:
                proposal = replace(proposal, observe=True)
            await self.pace.checkpoint()
            self.check()
            self.check_foreground()
            if revision != self.revision:
                continue
            target = None
            if proposal.point and not self.browser:
                target = desktop.locate(self.frame.bounds, proposal.point)
            if not proposal.executable:
                if proposal.drawing:
                    await self.session.paint(self.screen, proposal.drawing)
                elif proposal.action == "clear":
                    await self.session.clear_art()
                elif self.browser and proposal.point:
                    await self.browser.mark(proposal.point)
                if (proposal.follow_up and proposal.action in ("draw", "clear")) or (
                    proposal.action in ("draw", "clear") and self._needs_followup_after(proposal)
                ):
                    self.status(proposal.summary)
                    state.remember(proposal)
                    continue
                return proposal.message, target
            self.focus_stage = "执行中"
            if proposal.action in ("switch", "launch"):
                self.advisor.discard()
                await self.close_live()
                try:
                    await self.switch(proposal)
                except (windows.WindowMissing, AppLookupError, InvalidCommand) as exc:
                    await self.repair(exc)
                    continue
            else:
                if not self.route.single and can_consult(proposal):
                    goal = self.steering or self.transcript
                    self.advisor.ask(self.agent, goal, proposal.think, jpeg, turn, scope)
                del jpeg
                if (
                    proposal.action in ("watch", "python", "open_url", "screenshot")
                    or proposal.monitor
                ):
                    await self.close_live()
                if self.live and proposal.attention:
                    await self.live.watch(proposal.attention)
                try:
                    result = await self.perform(proposal, target)
                except InvalidCommand as exc:
                    await self.repair(exc)
                    continue
                except StaleObservation:
                    self.advisor.discard()
                    if self.live and self.live.inputs:
                        self.command_result = (
                            f"已发出 {self.live.inputs} 次输入后场景改变，其余已停止，核实后再继续"
                        )
                    await self.close_live()
                    if self.revision != revision:
                        self.command_result = "指令已更新，未继续执行上一段的剩余输入"
                        continue
                    stale += 1
                    if stale > 1:
                        await self.pace.delay(min(0.4, 0.06 * stale))
                    continue
                if result is not None:
                    if proposal.program or proposal.action == "move":
                        self.check_foreground()
                    return result, None
            stale = 0
            state.remember(self.corrected or proposal)
            self.focus_stage = "动作后"
            if self.route.prepare_play and proposal.playing:
                await self.begin_play()
            await self.settle(proposal)
            if (
                self.route.single
                and not self.route.prepare_play
                and not proposal.prepare
                and proposal.action != "wait"
                and (not self.route.key or proposal.program)
            ):
                self.single_sent = True
                checked = await self.capture()
                state.view(self.signature(checked))
                feedback = "画面暂未变化" if state.unchanged else "画面已更新"
                return f"{proposal.message} · {feedback}", None
