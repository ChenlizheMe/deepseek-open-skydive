"""Offline continuous-vision benchmark. Run python -m tools.continuous_eval.

The planner reads the latest supplied JPEG and waits 350 ms. The uncorrected
baseline scores its original point at the same instant as the simulated click.
This isolates position correction. No model quality or network timing is measured.
"""

import argparse
import asyncio
import json
import sys
from contextlib import nullcontext
from math import hypot
from statistics import fmean
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from skydive import desktop, harness, workflow
from skydive.agent import Proposal
from skydive.control import Memory, Pace
from skydive.preferences import Preferences

# isort: split
# Load skydive's Win32 ICU setup before importing PySide.
import cv2
import numpy as np
from PySide6.QtCore import QCoreApplication, QPoint, QRect
from PySide6.QtGui import QImage

WIDTH, HEIGHT = 640, 360
BOUNDS = QRect(0, 0, WIDTH, HEIGHT)
SIDE = 32
SPEED = 52
LATENCY = 0.350


def locate_target(jpeg):
    """The simulated planner only sees the JPEG, never the renderer's clock."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    mask = cv2.inRange(image, (130, 125, 0), (255, 255, 105))
    x, y, width, height = cv2.boundingRect(mask)
    if not width or not height:
        return None

    def normalized(a, b):
        return round(1000 * a / WIDTH), round(1000 * b / HEIGHT)

    box = (*normalized(x, y), *normalized(x + width, y + height))
    point = normalized(x + width / 2, y + height / 2)
    return Proposal("click", "Select the visible marker", point=point, attention=box)


class Scene:
    def __init__(self, side):
        self.side = side
        self.screen = SimpleNamespace(geometry=lambda: BOUNDS, availableGeometry=lambda: BOUNDS)
        self.started = monotonic()
        self.occlusion = (0.0, 0.0)
        self.captures = self.obscured = 0
        self.clicks = []
        self.original = None
        self.cursor = QPoint(8, 8)

    def target(self, now):
        travel = WIDTH - self.side - 128
        phase = round((now - self.started) * SPEED) % (2 * travel)
        x = 64 + min(phase, 2 * travel - phase)
        hidden = self.occlusion[0] <= now < self.occlusion[1]
        return QRect(x, 144, self.side, self.side), hidden

    def capture(self, screen):
        if screen is not self.screen:
            raise AssertionError("Unknown synthetic display")
        box, hidden = self.target(monotonic())
        self.captures += 1
        self.obscured += int(hidden)
        pixels = np.full((HEIGHT, WIDTH, 3), 26, np.uint8)
        if not hidden:
            x, y = box.x(), box.y()
            pixels[y : y + self.side, x : x + self.side] = (244, 206, 22)
            pixels[y + 4 : y + 22, x + 6 : x + 17] = (28, 48, 230)
        image = QImage(pixels.data, WIDTH, HEIGHT, QImage.Format.Format_BGR888)
        return desktop.Frame(BOUNDS, screen, image.copy())

    def set_position(self, point):
        self.cursor = QPoint(point)

    def click(self, button, count):
        """Fake pynput controller. Score the exact borrowed virtual coordinate."""
        if button != "left" or count != 1:
            raise AssertionError("Unexpected input")
        box, hidden = self.target(monotonic())

        def error(point):
            center_x = (box.left() + box.right()) / 2
            center_y = (box.top() + box.bottom()) / 2
            return hypot(point.x() - center_x, point.y() - center_y)

        self.clicks.append(
            {
                "before_px": round(error(self.original), 2),
                "after_px": round(error(self.cursor), 2),
                "before_hit": not hidden and box.contains(self.original),
                "hit": not hidden and box.contains(self.cursor),
                "hidden": hidden,
                "corrected": self.cursor != self.original,
            }
        )


class Planner:
    def __init__(self, scene, count):
        self.scene = scene
        self.count = count
        self.calls = self.images = self.retries = 0
        self.longest_static = 0

    async def plan(self, goal, images, history):
        self.calls += 1
        self.retries += int(bool(self.progress.get("重试次数")))
        self.longest_static = max(self.longest_static, self.progress.get("连续静帧", 0))
        batch = images if isinstance(images, list) else [images]
        self.images += len(batch)
        if self.calls == max(1, self.count // 2):
            # Obscure the target once through verification. The next planner
            # should wait if the first fresh image is also obscured.
            now = monotonic()
            self.scene.occlusion = now + 0.07, now + LATENCY + 0.15
        proposal = locate_target(batch[-1])
        await asyncio.sleep(LATENCY)
        if len(self.scene.clicks) >= self.count:
            return Proposal("done", "Complete")
        if proposal is None:
            return Proposal("wait", "No visible marker")
        self.scene.original = desktop.locate(BOUNDS, proposal.point)
        return proposal


async def evaluate(count=12, *, side=SIDE, details=False):
    scene = Scene(side)
    planner = Planner(scene, count)
    island = Mock()
    island.isVisible.return_value = False
    session = SimpleNamespace(
        preferences=Preferences(all_access=True, watch=True, frames=3),
        route=harness.Task("play", continuous=True),
        pointer=desktop.PointerState(),
        pace=Pace(),
        island=island,
        attention=SimpleNamespace(suspended=nullcontext, clear=lambda: None),
        memory=Memory(),
        scope=lambda: "synthetic",
        browser=None,
        composing=False,
        composer=None,
        monitoring=False,
        approval=None,
    )
    cursor = SimpleNamespace(pos=lambda: scene.cursor, setPos=scene.set_position)
    gui = SimpleNamespace(screens=lambda: [scene.screen])
    mouse = SimpleNamespace(Controller=lambda: scene, Button=SimpleNamespace(left="left"))
    execute = desktop.execute

    async def simulate(proposal, frame, *args, **kwargs):
        if (
            proposal.action != "click"
            or proposal.program
            or proposal.url
            or frame.screen is not scene.screen
        ):
            raise AssertionError("Only simulated single clicks are allowed")
        # Keep actual easing, focus checks, before_input revalidation and pacing.
        # Both Qt cursor functions and the complete input backend are synthetic.
        return await execute(proposal, frame, *args, **kwargs)

    blocked = AssertionError("The benchmark cannot use the network")
    with (
        patch("socket.socket.connect", side_effect=blocked),
        patch("socket.getaddrinfo", side_effect=blocked),
        patch.dict(sys.modules, {"pynput": SimpleNamespace(mouse=mouse)}),
        patch.object(desktop, "QGuiApplication", gui),
        patch.object(workflow, "QGuiApplication", gui),
        patch.object(desktop, "QCursor", cursor),
        patch.object(desktop, "Pointer"),
        patch.object(desktop, "foreground", return_value=7),
        patch.object(desktop, "capture", scene.capture),
        patch.object(desktop, "execute", simulate),
    ):
        flow = workflow.Workflow(session, scene.screen, 7, "Follow the moving marker", planner)
        scene.started = monotonic()
        async with asyncio.timeout(count * 2 + 8):
            result, _ = await flow.run()
        seconds = monotonic() - scene.started

    def total(field):
        return sum(row[field] for row in scene.clicks)

    def mean(field):
        return round(fmean(row[field] for row in scene.clicks), 2) if scene.clicks else None

    report = {
        "result": result,
        "requested": count,
        "planner_delay_ms": round(LATENCY * 1000),
        "speed_px_s": SPEED,
        "target_side_px": side,
        "clicks": len(scene.clicks),
        "corrected": total("corrected"),
        "uncorrected_hits": total("before_hit"),
        "hits": total("hit"),
        "mean_error_before_px": mean("before_px"),
        "mean_error_after_px": mean("after_px"),
        "stale_replans": planner.retries,
        "max_static_streak": max(planner.longest_static, flow.state.unchanged),
        "occluded_captures": scene.obscured,
        "occluded_clicks": total("hidden"),
        "captures": scene.captures,
        "planner_calls": planner.calls,
        "images_to_mock_planner": planner.images,
        "seconds": round(seconds, 3),
    }
    if details:
        report["events"] = scene.clicks
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clicks", type=int, default=12)
    parser.add_argument("--side", type=int, default=SIDE, help="Marker width and height in pixels")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    if not 2 <= args.clicks <= 500:
        parser.error("--clicks must be between 2 and 500")
    if not 24 <= args.side <= 96:
        parser.error("--side must be between 24 and 96")
    _app = QCoreApplication.instance() or QCoreApplication([])
    report = asyncio.run(evaluate(args.clicks, side=args.side, details=args.details))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["clicks"] != args.clicks or report["occluded_clicks"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
