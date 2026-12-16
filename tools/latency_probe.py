"""Win32 capture-to-plan timings. Run with python -m tools.latency_probe [--live].

The opt-in network path accepts only the exact pixels of a generated board.
There is no desktop fallback, captured user data, or action execution.
"""

import argparse
import asyncio
import ctypes
import json
import math
import os
import sys
from contextlib import contextmanager
from ctypes import wintypes as win
from statistics import median
from time import perf_counter

import httpx

from skydive import agent, credentials, desktop, window_target
from skydive.preferences import KEY_PATTERN

# isort: split
# The package initialises Windows ICU before Qt loads.
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

WIDTH, HEIGHT = 1280, 864
GOAL = "根据当前局面玩一步"
# Independent snapshots. No preferred move or board state transition is encoded.
BOARDS = (
    ((2, 2, 8, 4), (4, 0, 2, 16), (8, 4, 0, 2), (0, 8, 2, 4)),
    ((8, 16, 4, 2), (4, 8, 16, 2), (2, 4, 8, 16), (16, 8, 4, 0)),
    ((0, 8, 16, 2), (2, 32, 32, 4), (8, 2, 16, 0), (4, 16, 8, 2)),
    ((0, 2, 16, 4), (8, 4, 8, 2), (8, 16, 32, 4), (4, 8, 2, 0)),
    ((2, 8, 4, 16), (8, 4, 16, 32), (2, 16, 4, 8), (4, 8, 64, 64)),
    ((32, 4, 16, 2), (16, 8, 4, 8), (16, 2, 8, 4), (0, 4, 16, 2)),
    ((2, 4, 8, 16), (8, 2, 4, 8), (32, 32, 8, 2), (4, 8, 2, 4)),
    ((2, 8, 32, 4), (8, 16, 32, 2), (4, 8, 2, 16), (2, 4, 8, 0)),
)


def _board(rows):
    image = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
    image.fill(QColor("#131b31"))
    brush = QPainter(image)
    try:
        brush.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont("Segoe UI")
        font.setPixelSize(42)
        font.setBold(True)
        brush.setFont(font)
        brush.setPen(QColor("#d8fff4"))
        center = Qt.AlignmentFlag.AlignCenter
        brush.drawText(QRect(0, 32, WIDTH, 64), center, "NUMBER MERGE")
        font.setPixelSize(26)
        font.setBold(False)
        brush.setFont(font)
        brush.drawText(QRect(0, 762, WIDTH, 60), center, "Arrow keys   /   Match equal tiles")
        font.setPixelSize(68)
        font.setBold(True)
        brush.setFont(font)
        for row, values in enumerate(rows):
            for col, number in enumerate(values):
                rect = QRect(325 + col * 160, 116 + row * 160, 150, 150)
                brush.setPen(Qt.PenStyle.NoPen)
                brush.setBrush(QColor("#294575" if number else "#1b273f"))
                brush.drawRoundedRect(rect, 22, 22)
                if number:
                    brush.setPen(QColor("#f6fbff"))
                    brush.drawText(rect, center, str(number))
    finally:
        brush.end()
    return image


@contextmanager
def _window(image):
    api = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32")
    api.CreateWindowExW.argtypes = (
        win.DWORD,
        win.LPCWSTR,
        win.LPCWSTR,
        win.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        win.HWND,
        win.HMENU,
        win.HINSTANCE,
        win.LPVOID,
    )
    api.CreateWindowExW.restype = win.HWND
    api.ShowWindow.argtypes = (win.HWND, ctypes.c_int)
    api.UpdateWindow.argtypes = (win.HWND,)
    api.SendMessageW.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
    api.SendMessageW.restype = ctypes.c_ssize_t
    api.DestroyWindow.argtypes = (win.HWND,)
    api.GetForegroundWindow.restype = win.HWND
    gdi.DeleteObject.argtypes = (win.HGDIOBJ,)
    # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP | SS_BITMAP.
    x = min(-24000, api.GetSystemMetrics(76) - WIDTH - 100)
    y = min(-24000, api.GetSystemMetrics(77) - HEIGHT - 100)
    hwnd = api.CreateWindowExW(
        0x08000080, "Static", "", 0x8000000E, x, y, WIDTH, HEIGHT, None, None, None, None
    )
    if not hwnd:
        raise agent.UserError("未能创建独立测试窗口")
    bitmap = None
    try:
        bitmap = image.toHBITMAP()
        if not bitmap:
            raise agent.UserError("无法创建合成位图")
        api.SendMessageW(hwnd, 0x0172, 0, bitmap)  # STM_SETIMAGE, IMAGE_BITMAP
        api.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        api.UpdateWindow(hwnd)
        target = window_target.bind(hwnd, desktop.PointerState())
        if (
            not target
            or target.hwnd != hwnd
            or target.inputs.pid != os.getpid()
            or target.native.topLeft().x() != x
            or target.native.topLeft().y() != y
            or api.GetForegroundWindow() == hwnd
        ):
            raise agent.UserError("离屏窗口归属或位置校验失败")
        yield target
    finally:
        previous = api.SendMessageW(hwnd, 0x0172, 0, 0)
        api.DestroyWindow(hwnd)
        for handle in {previous, bitmap}:
            if handle:
                gdi.DeleteObject(handle)


def _rgb(image):
    pixels = image.convertToFormat(QImage.Format.Format_RGB888)
    return bytes(pixels.constBits())


class _Client(httpx.AsyncClient):
    """Measure the complete HTTP call including connection setup and inference."""

    def reset(self):
        self.network = self.parse = 0.0
        self.calls = 0
        self.returned = None
        self.bodies = []

    async def post(self, url, **kwargs):
        if url != "https://api.deepseek.com/chat/completions":
            raise agent.UserError("拒绝非预期服务地址")
        start = perf_counter()
        if self.returned is not None:
            self.parse += start - self.returned
        self.calls += 1
        try:
            response = await super().post(url, **kwargs)
            self.bodies.append(response.content)
            return response
        finally:
            self.returned = perf_counter()
            self.network += self.returned - start


def _schema(body):
    """Diagnose a rejected fast action after timing, without dumping raw responses."""
    try:
        content = json.loads(body)["choices"][0]["message"]["content"]
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        return {"invalid_json": exc.msg, "offset": exc.pos, "characters": len(exc.doc)}
    except (KeyError, TypeError, IndexError, ValueError):
        return {"error": "invalid response envelope"}
    if not isinstance(data, dict):
        return {"error": "not an object"}
    fields = {KEY_PATTERN.sub("[redacted]", k)[:30]: type(v).__name__ for k, v in data.items()}
    summary = {"fields": fields}
    for key in ("action", "key", "direction", "button"):
        if isinstance(data.get(key), str):
            summary[key] = KEY_PATTERN.sub("[redacted]", data[key])[:24]
    message = data.get("message")
    if isinstance(message, str):
        summary["printable"] = message.isprintable()
        summary["characters"] = len(message.strip())
    return summary


def _summary(proposal):
    action = proposal.action
    if proposal.program:
        action = KEY_PATTERN.sub("[redacted]", proposal.program.source)
    elif proposal.point:
        action += str(proposal.point)
    message = KEY_PATTERN.sub("[redacted]", proposal.message)
    return {"action": action, "reason": message[:80]}


async def _measure(rows, client, planner):
    image = _board(rows)
    reference = _rgb(image)
    with _window(image) as target:
        start = perf_counter()
        frame = await target.capture()
        captured = perf_counter()
        target.check()
        if target.inputs.pid != os.getpid() or frame.image.size() != image.size():
            raise agent.UserError("捕获窗口已改变，未上传")
        if _rgb(frame.image) != reference:
            raise agent.UserError("捕获像素不等于合成画面，未上传")
        verified = perf_counter()
        jpeg = await asyncio.to_thread(frame.jpeg, 960)
        encoded = perf_counter()
        result = {"bytes": len(jpeg)}
        client.reset()
        if planner is not None:
            try:
                proposal = await planner.plan(GOAL, jpeg, [])
            except agent.UserError as exc:
                if not client.returned or "DeepSeek" in str(exc):
                    raise
                proposal = None
                result.update(action="rejected", reason=KEY_PATTERN.sub("[redacted]", str(exc)))
            end = perf_counter()
            client.parse += end - client.returned
            if proposal is not None:
                result.update(_summary(proposal))
            if client.calls > 1 or proposal is None:
                result["responses"] = [_schema(body) for body in client.bodies]
        else:
            end = encoded
        times = {
            "capture": captured - start,
            "verify": verified - captured,
            "encode": encoded - verified,
            "request": end - encoded - client.network - client.parse,
            "http": client.network,
            "parse": client.parse,
            "total": end - start,
        }
        result["calls"] = client.calls
        result["ms"] = {name: round(value * 1000, 3) for name, value in times.items()}
        return result


async def probe(live, cases):
    key = credentials.load() if live else None
    if live and not key:
        raise agent.UserError("系统凭据中缺少 DeepSeek 密钥")
    results = []
    async with _Client(trust_env=False) as client:
        planner = agent.DeepSeek(key, client) if live else None
        if planner:
            planner.fast = True
        for index in cases:
            result = await _measure(BOARDS[index - 1], client, planner)
            results.append(result)
            print(json.dumps({"round": index, **result}, ensure_ascii=False), flush=True)
    summary = {}
    for stage in results[0]["ms"]:
        values = sorted(item["ms"][stage] for item in results)
        summary[stage] = {
            "p50": round(median(values), 3),
            "p95": values[math.ceil(0.95 * len(values)) - 1],
        }
    rejected = sum(item.get("action") == "rejected" for item in results)
    print(json.dumps({"rounds": len(results), "live": live, "rejected": rejected, "ms": summary}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--cases", type=int, nargs="+", choices=range(1, 9))
    group.add_argument("--rounds", type=int, choices=range(5, 9), default=6)
    parser.add_argument(
        "--live", action="store_true", help="Send only the verified synthetic boards"
    )
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Requires Win32 PrintWindow")
    cases = args.cases or list(range(1, args.rounds + 1))
    if len(cases) != len(set(cases)):
        parser.error("Select each synthetic board only once")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with QEventLoop(app) as loop:
        try:
            loop.run_until_complete(probe(args.live, cases))
        except agent.UserError as exc:
            parser.error(str(exc))
        except credentials.VaultError:
            parser.error("无法读取系统凭据")


if __name__ == "__main__":
    main()
