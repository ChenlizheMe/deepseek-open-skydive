"""Compare plain and gridded synthetic desktops with python -m tools.target_eval.

The default run only measures JPEG overhead. --live sends one generated image
per plan to DeepSeek, never captures the desktop and never performs the action.
"""

import argparse
import asyncio
import json
import os
from contextlib import nullcontext
from math import hypot
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import httpx

# Initialise Windows ICU before importing Qt or OpenCV.
from skydive import agent, credentials, desktop, targeting
from skydive.preferences import KEY_PATTERN

# isort: split
from PySide6.QtWidgets import QApplication

from .target_cases import cases


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


def prepare(rounds, save, selected=None):
    directory = Path("artifacts/targets")
    if save:
        directory.mkdir(parents=True, exist_ok=True)
    samples = []
    costs = []
    extra_bytes = 0
    for name, request, image, target in cases():
        if selected and name not in selected:
            continue
        bounds = image.rect()
        jpeg = desktop.Frame(bounds, None, image).jpeg()
        times = []
        for _ in range(rounds):
            start = perf_counter()
            grid = targeting.grid_frame(jpeg)
            times.append((perf_counter() - start) * 1000)
        if grid is jpeg:
            raise SystemExit(f"Grid unavailable for {name}")
        if save:
            (directory / f"{name}.jpg").write_bytes(grid)
        costs.extend(times)
        extra_bytes += len(grid) - len(jpeg)
        report(
            case=name,
            grid_ms=round(median(times), 2),
            plain_bytes=len(jpeg),
            grid_bytes=len(grid),
        )
        samples.append((name, request, jpeg, bounds, target))
    if not samples:
        raise SystemExit("No matching target cases selected.")
    report(
        summary="local",
        cases=len(samples),
        rounds=rounds,
        median_grid_ms=round(median(costs), 2),
        mean_extra_bytes=round(extra_bytes / len(samples)),
    )
    return samples


def click_point(proposal):
    """Read a direct click or the first absolute left click in a validated command group."""
    if proposal.action == "click":
        return proposal.point
    point = None
    if proposal.program:
        for step in proposal.program.body:
            name = getattr(step, "name", None)
            if name == "move_to":
                point = step.args
            elif name in ("click", "double_click") and step.args == ("left",):
                return point
            elif name != "sleep":
                break
    return None


async def measure(key, client, sample, mode):
    name, request, jpeg, bounds, target = sample
    planner = agent.DeepSeek(key, client)
    # The planner uses object identity to decide whether to add the ruler instructions.
    override = patch.object(targeting, "grid_frame", lambda frame: frame)
    start = perf_counter()
    action = point = error = None
    aligned = None
    status = "no_click"
    try:
        with (
            override if mode == "plain" else nullcontext(),
            patch.object(targeting, "button_center", wraps=targeting.button_center) as center,
        ):
            proposal = await planner.plan(request, jpeg, [])
        if center.called:
            aligned = center.call_args.args[1]
        action = proposal.action
        point = click_point(proposal)
        if point is not None:
            pixel = desktop.locate(bounds, point)
            dx = pixel.x() - (target.left() + target.right()) / 2
            dy = pixel.y() - (target.top() + target.bottom()) / 2
            error = round(hypot(dx, dy), 2)
            status = "hit" if target.contains(pixel) else "miss"
    except agent.UserError as exc:
        status = "timeout" if "超时" in str(exc) else "error"
    usage = planner.last_plan_usage
    return {
        "case": name,
        "mode": mode,
        "action": action,
        "point_1000": point,
        "before_centering": aligned,
        "error_px": error,
        "status": status,
        "ms": round((perf_counter() - start) * 1000, 2),
        "requests": planner.latency.model.count,
        "tokens": usage.total_tokens if usage.reported else None,
    }


async def compare(samples, rounds):
    if agent.API != "https://api.deepseek.com":
        raise SystemExit("The live test requires the official DeepSeek endpoint.")
    try:
        key = os.environ.get("DEEPSEEK_API_KEY", "").strip() or credentials.load()
    except credentials.VaultError:
        raise SystemExit("Unable to read the local DeepSeek credential.") from None
    if not key or not KEY_PATTERN.fullmatch(key):
        raise SystemExit("Configure a DeepSeek API key before using --live.")
    results = {"plain": [], "grid": []}
    async with httpx.AsyncClient(trust_env=False) as client:
        for n in range(rounds):
            for i, sample in enumerate(samples):
                # Alternate the first arm and keep the process-wide baseline patch serial.
                order = ("plain", "grid") if (n + i) % 2 == 0 else ("grid", "plain")
                for mode in order:
                    row = await measure(key, client, sample, mode)
                    results[mode].append(row)
                    report(round=n + 1, **row)
    for mode, rows in results.items():
        errors = [r["error_px"] for r in rows if r["error_px"] is not None]
        report(
            summary=mode,
            trials=len(rows),
            hits=sum(r["status"] == "hit" for r in rows),
            clicks=len(errors),
            timeouts=sum(r["status"] == "timeout" for r in rows),
            median_error_px=round(median(errors), 2) if errors else None,
            mean_error_px=round(sum(errors) / len(errors), 2) if errors else None,
            adjusted=sum(
                r["before_centering"] is not None and r["point_1000"] != r["before_centering"]
                for r in rows
            ),
            median_ms=round(median(r["ms"] for r in rows), 2),
            requests=sum(r["requests"] for r in rows),
            reported_tokens=sum(r["tokens"] or 0 for r in rows),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Save grid JPEGs to artifacts/targets")
    parser.add_argument("--rounds", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--live", action="store_true", help="Use paid DeepSeek requests")
    parser.add_argument("--cases", help="Optional comma-separated subset of case names")
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    selected = {c.strip() for c in args.cases.split(",") if c.strip()} if args.cases else None
    samples = prepare(args.rounds, args.save, selected)
    if args.live:
        asyncio.run(compare(samples, args.rounds))


if __name__ == "__main__":
    main()
