"""Replay the synthetic reel through streaming selectors. No network, model or desktop access."""

import argparse
from collections import Counter

import cv2

from skydive.action_video import MAX_BYTES, MAX_FRAMES, EventBuffer, _choose
from skydive.visual_events import _same, _thumbnail
from tools.video_cases import CASES, FPS, ROOT, SECONDS


def legacy(samples, budget):
    """Reproduce the previous ActionVideo policy of repeatedly halving its history."""
    frames = []
    times = {id(image): time for time, image in samples}
    for _, jpeg in samples[:-1]:
        view = _thumbnail(jpeg)
        if frames and _same(view, frames[-1][1]):
            continue
        frames.append((jpeg, view))
        if len(frames) > MAX_FRAMES or sum(len(data) for data, _ in frames) > MAX_BYTES:
            frames = _choose(frames, max(1, len(frames) // 2))
            while sum(len(data) for data, _ in frames) > MAX_BYTES:
                frames.pop(0)
    latest = samples[-1][1]
    frames.append((latest, _thumbnail(latest)))
    return tuple(times[id(image)] for image, _ in _choose(frames, budget))


def events(samples, budget):
    camera = EventBuffer()
    for time, jpeg in samples[:-1]:
        camera.push(jpeg, time)
    time, latest = samples[-1]
    chosen = camera.select(latest, time, budget)
    assert chosen[-1] is latest and len(chosen) <= budget
    assert len(chosen) == len(camera.timestamps)
    return camera.timestamps


def segment(reader, stride):
    samples = []
    count = FPS * SECONDS
    for index in range(count):
        ok, frame = reader.read()
        if not ok:
            raise ValueError("Incomplete synthetic reel")
        if index % stride and index != count - 1:
            continue
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise ValueError("JPEG encoding failed")
        samples.append((index / FPS, encoded.tobytes()))
    return samples


def evaluate(*, stride=1, budget=3):
    """Score the supplied time intervals only after each independent selection."""
    reader = cv2.VideoCapture(str(ROOT / "reel.mp4"))
    totals = Counter()
    hits = Counter()
    try:
        if not reader.isOpened() or abs(reader.get(cv2.CAP_PROP_FPS) - FPS) > 0.01:
            raise ValueError("Generate the local reel first with python -m tools.video_cases")
        print(f"Every {stride} source frame(s) at {FPS} fps, final frame retained, budget {budget}")
        print("case    latest-only    previous ActionVideo    EventBuffer    (* missed interval)")
        for index in range(len(CASES)):
            samples = segment(reader, stride)
            selections = {
                "latest": (samples[-1][0],),
                "legacy": legacy(samples, budget),
                "events": events(samples, budget),
            }
            intervals = CASES[index][3]
            columns = []
            for key, times in selections.items():
                covered = all(any(start <= t < end for t in times) for start, end in intervals)
                hits[key] += int(covered)
                totals[key] += len(times)
                columns.append(" ".join(f"{t:.3f}" for t in times) + ("" if covered else " *"))
            print(f"{index + 1:>4}    {columns[0]:<15}{columns[1]:<24}{columns[2]}")
    finally:
        reader.release()
    for key in totals:
        print(f"{key}: {hits[key]}/{len(CASES)} intervals covered, {totals[key]} images")
    print("This measures time coverage, not answer accuracy or live sampling latency.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stride", type=int, default=1, choices=range(1, FPS + 1))
    parser.add_argument("--budget", type=int, default=3, choices=range(1, 7))
    args = parser.parse_args()
    evaluate(stride=args.stride, budget=args.budget)
