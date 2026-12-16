"""Optional isolated browser. The model receives viewport pixels, never site-specific data."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright
from PySide6.QtGui import QGuiApplication

from . import targeting, viewport
from .agent import UserError
from .control import Pace
from .desktop import locate
from .motion import surface_path
from .pointer import Pointer
from .scripts import KEYS


def browser_path():
    candidates = []
    if sys.platform == "win32":
        for root in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            if os.getenv(root):
                candidates.extend(
                    Path(os.environ[root]) / exe
                    for exe in (
                        "Microsoft/Edge/Application/msedge.exe",
                        "Google/Chrome/Application/chrome.exe",
                    )
                )
    elif sys.platform == "darwin":
        for name in ("Google Chrome", "Microsoft Edge", "Chromium"):
            candidates.append(Path(f"/Applications/{name}.app/Contents/MacOS/{name}"))
    for path in candidates:
        if path.is_file():
            return str(path)
    return next(
        (
            shutil.which(b)
            for b in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge")
            if shutil.which(b)
        ),
        None,
    )


SPECIAL = {
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "tab": "Tab",
    "space": "Space",
}


class Browser:
    def __init__(self, headless=False):
        self.driver = self.browser = self.page = None
        self.headless = headless
        self.position = (500, 500)
        self.held = set()
        self.last_button = ""
        self.last_scroll = (0, 0)
        self.overlay = None
        self.rect = None
        self._native_rect = False
        self.pid = None
        self.marker = None
        self.pace = Pace()
        self.layer = None

    @property
    def active(self):
        return self.page is not None and not self.page.is_closed()

    async def open(self):
        await self.clear_marker()
        if not self.driver:
            self.driver = await async_playwright().start()
        if not self.browser or not self.browser.is_connected():
            self.browser = await self.driver.chromium.launch(
                executable_path=browser_path(),
                headless=self.headless,
                env={k: v for k, v in os.environ.items() if k.upper() != "DEEPSEEK_API_KEY"},
            )
            if not self.headless:
                self.pid = await viewport.browser_pid(self.browser)
        if not self.active:
            self.page = await self.browser.new_page(
                viewport={"width": 1120, "height": 800}, accept_downloads=False
            )
            self.page.set_default_timeout(10000)
            self.position = (500, 500)
            self.held.clear()
        await self.update_viewport()

    async def update_viewport(self):
        if not self.headless:
            native = viewport.windows_viewport(self.pid) if self.pid else None
            self._native_rect = native is not None
            self.rect = native if self._native_rect else await viewport.content_rect(self.page)
        if self.rect and not self.rect.isEmpty():
            return QGuiApplication.screenAt(self._logical(self.rect.center()))
        return None

    def _logical(self, point):
        if self._native_rect:
            return viewport.to_logical(point, QGuiApplication.screens())
        return point

    def hide_pointer(self):
        if self.overlay:
            self.overlay.hide()

    async def point_at(self, position):
        viewport_size = self.page.viewport_size
        x = targeting.position(position[0], viewport_size["width"])
        y = targeting.position(position[1], viewport_size["height"])
        await self.page.mouse.move(x, y)
        self.position = position
        if self.rect and not self.rect.isEmpty():
            if self.overlay is None:
                self.overlay = Pointer()
            self.overlay.show_at(self._logical(locate(self.rect, self.position)))

    async def glide(self, target, duration=None):
        viewport_size = self.page.viewport_size
        size = viewport_size["width"], viewport_size["height"]
        async for point in surface_path(self.position, target, size, self.pace, duration):
            await self.point_at(point)

    async def capture(self, include_art=False):
        return await self.page.screenshot(
            type="jpeg",
            quality=88,
            scale="css",
            style="" if include_art else "[data-skydive-artwork] { visibility:hidden !important }",
        )

    async def display(self, scene, prefs):
        from .canvas import png_base64, render_image

        viewport = self.page.viewport_size
        image = render_image(scene, viewport["width"], viewport["height"], prefs)
        encoded = await asyncio.to_thread(png_base64, image)
        await self.clear_layer()
        self.layer = await self.page.evaluate_handle(
            """async (image) => {
                const layer = document.createElement("canvas");
                layer.setAttribute("data-skydive-artwork", "");
                layer.style.cssText="position:fixed;inset:0;width:100%;height:100%;z-index:2147483646;pointer-events:none";
                const bitmap = new Image();
                bitmap.src = "data:image/png;base64," + image;
                await bitmap.decode();
                layer.width = bitmap.width;
                layer.height = bitmap.height;
                layer.getContext('2d').drawImage(bitmap,0,0);
                document.documentElement.appendChild(layer);
                return layer;
            }""",
            encoded,
        )

    async def clear_layer(self):
        layer, self.layer = self.layer, None
        if layer is not None:
            try:
                await layer.evaluate("element => element.remove()")
                await layer.dispose()
            except BrowserError:
                pass

    async def mark(self, point):
        # Paint in viewport space, independent of browser toolbar and DPI. No page data is read.
        self.marker = await self.page.evaluate_handle(
            """([x, y]) => {
            const ring = document.createElement("div");
            ring.style.cssText = 'position:fixed;z-index:2147483647;pointer-events:none;' +
                'box-sizing:border-box;width:30px;height:30px;border-radius:50%;' +
                'border:2px solid #f4f4f0;box-shadow:0 0 0 1px #11162099,inset 0 0 0 1px #11162099;' +
                'background:radial-gradient(circle,#f4674d 2.5px,#111620aa 3px,transparent 4px);' +
                'transform:translate(-50%,-50%);left:' + x/10 + '%;top:' + y/10 + '%';
            document.documentElement.appendChild(ring);
            window.setTimeout(() => ring.remove(), 5000);
            return ring;
        }""",
            list(point),
        )

    async def clear_marker(self):
        marker, self.marker = self.marker, None
        if marker is not None:
            try:
                await marker.evaluate("element => element.remove()")
                await marker.dispose()
            except BrowserError:
                pass  # The old document may already have been replaced.

    async def dispatch(self, name, *args):
        if not self.active:
            raise UserError("浏览器已关闭")
        if name == "press":
            if len(args) != 1 or not isinstance(args[0], str) or args[0] not in KEYS:
                raise UserError("不支持的按键")
            key = args[0]
            await self.page.keyboard.press(SPECIAL.get(key, key))
            return
        mouse = self.page.mouse
        if name in ("move_to", "move_by", "drag_to"):
            x, y = args[:2]
            if name == "move_by":
                x += self.position[0]
                y += self.position[1]
            target = max(0, min(x, 1000)), max(0, min(y, 1000))
            if name == "drag_to":
                await self.dispatch("mouse_down", "left")
                try:
                    await self.glide(target, args[2])
                finally:
                    await self.dispatch("mouse_up", "left")
            else:
                await self.glide(target)
            return

        # Re-anchor to our virtual coordinates even if the user moved their
        # mouse across the same browser window between commands.
        if name != "mouse_up":
            await self.point_at(self.position)
        if name == "scroll":
            await mouse.wheel(args[0] * 100, -args[1] * 100)
            self.last_scroll = args
        elif name in ("click", "double_click"):
            self.last_button = args[0]
            for count in range(1, 3 if name == "double_click" else 2):
                self.held.add(args[0])
                try:
                    await mouse.down(button=args[0], click_count=count)
                finally:
                    await mouse.up(button=args[0], click_count=count)
                    self.held.discard(args[0])
        elif name == "mouse_down":
            self.last_button = args[0]
            self.held.add(args[0])
            await mouse.down(button=args[0])
        elif name == "mouse_up" and args[0] in self.held:
            await mouse.up(button=args[0])
            self.held.discard(args[0])
        else:
            raise UserError("不支持此操作")
        if self.overlay is not None and self.rect and not self.rect.isEmpty():
            self.overlay.feedback(name, *args)

    async def execute(self, proposal, progress):
        if proposal.url:
            await self.page.goto(proposal.url, wait_until="domcontentloaded", timeout=25000)
            await asyncio.sleep(0.9)
            return "已打开网站"
        if not self.headless and self.rect is not None:
            await self.update_viewport()
        if proposal.program:
            try:
                count, expired = await proposal.program.run(self.dispatch, progress, self.pace)
                return f"{'时间到' if expired else '执行结束'} · {count} 次操作"
            finally:
                for button in list(self.held):
                    try:
                        await self.dispatch("mouse_up", button)
                    except (BrowserError, UserError):
                        self.held.discard(button)
        if proposal.action == "type":
            await self.page.keyboard.insert_text(proposal.text)
        elif proposal.point:
            await self.dispatch("move_to", *proposal.point)
            if proposal.action == "click":
                await self.dispatch("click", "left")
            elif proposal.action == "scroll":
                await self.dispatch("scroll", 0, proposal.steps)
        else:
            raise UserError("不支持该浏览器操作")
        return "已执行"

    async def close(self):
        self.hide_pointer()
        self.rect = None
        await self.clear_layer()
        try:
            if self.browser:
                await self.browser.close()
        finally:
            if self.driver:
                await self.driver.stop()
            self.page = self.driver = self.browser = None
