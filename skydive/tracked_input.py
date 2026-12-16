"""Pure click correction for the caller's authorized, live tracking session."""

from __future__ import annotations

from dataclasses import replace
from math import hypot
from typing import TYPE_CHECKING

from .scripts import BUTTONS, Call, Program

if TYPE_CHECKING:
    from .agent import Proposal
    from .tracking import Track


MAX_AGE = 0.250
MIN_CONFIDENCE = 0.75
MAX_SHIFT = 60  # thousandths of the frame


def _valid_box(box):
    if box is None or len(box) != 4 or any(type(v) is not int for v in box):
        return False
    left, top, right, bottom = box
    return 0 <= left < right <= 1000 and 0 <= top < bottom <= 1000


def _contains(box, point):
    if point is None or len(point) != 2 or any(type(v) is not int for v in point):
        return False
    if not _valid_box(box):
        return False
    left, top, right, bottom = box
    x, y = point
    return left <= x <= right and top <= y <= bottom


def _simple_click(proposal: Proposal) -> bool:
    if not _contains(proposal.attention, proposal.point):
        return False
    if proposal.program is None:
        return proposal.action in ("click", "right_click")
    if proposal.action not in ("script", "sequence") or len(proposal.program.body) != 2:
        return False
    move, click = proposal.program.body
    return (
        isinstance(move, Call)
        and move.name == "move_to"
        and move.args == proposal.point
        and isinstance(click, Call)
        and click.name == "click"
        and len(click.args) == 1
        and click.args[0] in BUTTONS
    )


def _translation(proposal: Proposal, track: Track, now: float):
    if (
        track.lost
        or track.scene_changed
        or not 0 <= now - track.timestamp <= MAX_AGE
        or not MIN_CONFIDENCE <= track.confidence <= 1
        or not _valid_box(track.roi)
    ):
        return None
    left, top, right, bottom = track.roi
    x1, y1, x2, y2 = proposal.attention
    dx, dy = left - x1, top - y1
    if (right - x2, bottom - y2) != (dx, dy) or hypot(dx, dy) > MAX_SHIFT:
        return None
    return dx, dy


def adjust_click(proposal: Proposal, track: Track | None, now: float) -> Proposal | None:
    """Return the original, a translated copy, or None to request another view.

    A hint by itself cannot create an action. The caller decides whether live
    mode and the user's permissions allow position correction.
    """
    if track is None or not _simple_click(proposal):
        return proposal
    if track.lost or track.scene_changed:
        return None
    if track.roi == proposal.attention:
        return proposal
    shift = _translation(proposal, track, now)
    if shift is None:
        return None

    x, y = proposal.point
    point = x + shift[0], y + shift[1]
    program = proposal.program
    if program is not None:
        button = program.body[1].args[0]
        source = f"move_to({point[0]}, {point[1]})\nclick({button!r})"
        program = Program.parse(source, program.seconds)
    return replace(proposal, point=point, attention=track.roi, program=program)


def within_target(proposal: Proposal, track: Track | None, now: float) -> bool:
    """Recheck the fixed, corrected point immediately before sending the click."""
    return (
        track is not None
        and _simple_click(proposal)
        and _translation(proposal, track, now) is not None
        and _contains(track.roi, proposal.point)
    )
