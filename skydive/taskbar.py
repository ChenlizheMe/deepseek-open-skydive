"""Route named Windows shell icons by identity before dispatching any mouse input."""

import asyncio
import re
import sys
from unicodedata import normalize

from PySide6.QtCore import QRect

from . import applications, desktop, shell_apps
from .agent import Proposal, UserError

_SHELL = re.compile(r"任务栏|托盘|通知区|右下角|taskbar|system tray", re.IGNORECASE)
_NEIGHBOR = re.compile(
    rf"{applications._ICON_RELATION.pattern}|(?:next to|beside)\s*", re.IGNORECASE
)


def icon_goal(text):
    """If an app is a landmark, only the name after the relation is a target."""
    words = normalize("NFKC", text)
    if applications._DECLINE.search(words):
        return None
    if direct := applications.launch_target(words):
        return direct
    first = applications._FOLLOWUP.split(words, maxsplit=1)[0]
    parts = _NEIGHBOR.split(first)
    subject = parts[-1]
    if len(parts) > 1 and re.search(r"[a-zA-Z]\s+of\s+|next to|beside", first, re.IGNORECASE):
        subject = parts[0]
    found = [name for name in applications._NAMES if applications.mentioned(subject, name)]
    if len(found) == 1:
        return found[0]
    return None


def icon_centers(items, frame, app):
    """UIA uses native pixels. A Qt screen keeps its native origin even at 150% DPI."""
    width, height = frame.image.width(), frame.image.height()
    if width < 2 or height < 2:
        return []
    centers = []
    for item in items:
        if item.name != app:
            continue
        left, top, right, bottom = item.rect
        x = (left + right) // 2 - frame.bounds.x()
        y = (top + bottom) // 2 - frame.bounds.y()
        if 0 <= x < width and 0 <= y < height:
            centers.append(
                [
                    "托盘" if item.kind == "tray" else "任务栏",
                    round(x * 1000 / (width - 1)),
                    round(y * 1000 / (height - 1)),
                ]
            )
    return centers


async def annotate(progress, goal, frame):
    """Include only the requested app's anchors, never other applications or captions."""
    if sys.platform != "win32" or not (_SHELL.search(goal) or "图标" in goal):
        return
    app = icon_goal(goal)
    if not app or frame is None:
        return
    try:
        async with asyncio.timeout(0.35):
            items = await asyncio.to_thread(shell_apps.items)
    except TimeoutError:
        return
    centers = icon_centers(items, frame, app)
    if centers:
        progress["系统图标中心"] = {app: centers[:4]}


def _left_click(proposal):
    if proposal.action == "click":
        return True
    if not proposal.program or not proposal.point:
        return False
    for call in proposal.program.body[1:]:
        name = getattr(call, "name", "")
        if name != "sleep":
            return name in ("click", "double_click") and call.args == ("left",)
    return False


def resolve_click(proposal, goal, frame, recent):
    """A named taskbar action gets fresh native verification, never a nearby grid hit."""
    if sys.platform != "win32":
        return proposal
    if proposal.action in ("launch", "switch") and not recent:
        if _SHELL.search(goal) and _NEIGHBOR.search(goal):
            app = icon_goal(goal)
            if not app:
                raise UserError("未能确认相邻图标，请指定应用名称")
            if applications.known_name(proposal.app) != app:
                return Proposal("switch", f"切换到 {app}", app=app)
        return proposal
    if not proposal.point or not _left_click(proposal):
        return proposal
    if not frame or not frame.screen:
        return proposal
    work = frame.screen.availableGeometry()
    if not isinstance(work, QRect) or work.isEmpty():
        return proposal
    point = desktop.locate(frame.bounds, proposal.point)
    if work.contains(point):
        return proposal
    task = icon_goal(goal)
    if task:
        # The app's main window must be verified before the next screenshot.
        # Truncate a group here so a menu change never replays the remaining clicks.
        return Proposal("switch", f"切换到 {task}", app=task)
    if _SHELL.search(goal) and _NEIGHBOR.search(goal):
        raise UserError("未能确认相邻图标，请指定应用名称")
    return proposal
