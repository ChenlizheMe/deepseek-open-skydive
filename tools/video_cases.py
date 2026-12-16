"""Build the public, deterministic visual regression reel. No desktop or microphone access."""

import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path("artifacts/evaluation")
FPS = 12
SECONDS = 6
WIDTH, HEIGHT = 480, 270
# Each item is a time-local question. The reader only receives its question and
# choices. Intervals and answers are used by the independent scoring step.
CASES = [
    ("Which window replaces the launcher?", ["Meeting", "Studio", "Mail"], 0, [(2.5, 6)]),
    ("Which toggle becomes enabled?", ["Camera", "Audio", "Share"], 1, [(2, 6)]),
    (
        "Which date was shown BETWEEN the first and last slides?",
        ["May 12", "May 18", "May 24"],
        2,
        [(1.8, 3.6)],
    ),
    ("Which person briefly raises a hand?", ["Leo", "Mei", "Ana"], 1, [(2.75, 3.5)]),
    ("How many rectangular walls are visible before the roof?", ["3", "4", "2"], 1, [(1.5, 4)]),
    ("What roof is added?", ["Green gable", "Blue flat", "Yellow dome"], 0, [(4, 6)]),
    (
        "Which exposure value appears immediately before the final change?",
        ["+0.3", "+0.5", "+0.8"],
        0,
        [(2.8, 4.4)],
    ),
    (
        "Which adjustment is selected at the end?",
        ["Highlights", "Exposure", "Contrast"],
        2,
        [(4.5, 6)],
    ),
    (
        "Which side of the court does the ball start on?",
        ["Right", "Left", "No ball"],
        1,
        [(0, 1.5)],
    ),
    (
        "At the highest point of the arc, is the ball left, center, or right of the court?",
        ["Right", "Left", "Center"],
        2,
        [(2.25, 3.75)],
    ),
    ("Which item becomes outlined?", ["Hat", "Boot", "Ring"], 0, [(1.5, 6)]),
    ("Which lane does the marker end up on?", ["Middle", "Bottom", "Top"], 1, [(4, 6)]),
    ("Which error code flashed?", ["403", "429", "504"], 2, [(2.25, 2.75)]),
    ("How many columns does the chart finish with?", ["5", "4", "6"], 2, [(4.5, 6)]),
    ("What is the final state of the job?", ["Waiting", "Done", "Paused"], 1, [(5.5, 6)]),
    ("Where was the message delivered?", ["Local", "Remote", "Neither"], 0, [(3, 6)]),
]
INK = (235, 243, 234)
GREEN = (119, 227, 50)
GRAY = (130, 143, 139)
BLACK = (18, 19, 16)


def draw(case, t):
    img = np.full((HEIGHT, WIDTH, 3), BLACK, np.uint8)

    def rect(x, y, w, h, fill, width=-1):
        cv2.rectangle(img, (x, y), (x + w, y + h), fill, width, cv2.LINE_AA)

    def label(words, x, y, size=0.65, color=INK):
        cv2.putText(
            img,
            words,
            (x, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            size,
            color,
            1 if size < 0.9 else 2,
            cv2.LINE_AA,
        )

    def line(a, b, color=GRAY, width=2):
        cv2.line(img, a, b, color, width, cv2.LINE_AA)

    def dot(x, y, r, color):
        cv2.circle(img, (x, y), r, color, -1, cv2.LINE_AA)

    if case in (0, 1):
        label("Launcher" if case == 0 and t < 2.5 else "Meeting", 25, 46, 1)
        for i, word in enumerate(("Camera", "Audio", "Share")):
            y = 72 + 57 * i
            rect(25, y, 420, 42, (39, 46, 41))
            label(word, 47, y + 29)
            active = case == 1 and t >= 2 and i == 1
            rect(354, y + 9, 66, 24, GREEN if active else GRAY)
            dot(407 if active else 367, y + 21, 9, BLACK)
        if case == 0 and t < 2.5:
            rect(20, 63, 450, 198, BLACK)
            for i, word in enumerate(("Mail", "Studio", "Meeting")):
                label(word, 36 + 144 * i, 141, 0.85)
            dot(60 + int(120 * t), 174, 6, GREEN)
    elif case == 2:
        rect(18, 16, 444, 238, INK)
        label("Product review", 55, 73, 0.8, BLACK)
        label("Decision date", 55, 116, 0.6, BLACK)
        date = "May 12" if t < 1.8 else "May 24" if t < 3.6 else "May 18"
        label(date, 55, 197, 1.8, BLACK)
        rect(55, 218, round(350 * t / 6), 4, (93, 130, 41))
    elif case == 3:
        for i, word in enumerate(("Leo", "Mei", "Ana")):
            x = 20 + i * 154
            rect(x, 48, 130, 167, (44, 53, 48))
            dot(x + 65, 112, 32, (91, 124, 97))
            label(word, x + 38, 184)
        if 2.75 <= t < 3.5:
            rect(186, 58, 106, 30, GREEN)
            label("HAND UP", 194, 81, 0.56, BLACK)
    elif case in (4, 5):
        label("Model / Viewport", 20, 31)
        corners = [(90, 179), (218, 222), (369, 162), (232, 128)]
        lid = [(x, y - 78) for x, y in corners]
        for i in range(min(4, int(2 * t) + 1)):
            j = (i + 1) % 4
            pts = np.array([corners[i], corners[j], lid[j], lid[i]])
            cv2.polylines(img, [pts], True, GREEN if i % 2 else INK, 2, cv2.LINE_AA)
            a, b = lid[i], lid[j]
            label(str(i + 1), (a[0] + b[0]) // 2, (a[1] + b[1]) // 2 + 42)
        if case == 5 and t >= 4:
            peaks = [(161, 37), (294, 25)]
            for poly, col in (
                ([lid[0], peaks[0], peaks[1], lid[3]], (82, 139, 54)),
                ([lid[1], peaks[0], peaks[1], lid[2]], (68, 189, 40)),
                ([lid[0], peaks[0], lid[1]], GREEN),
            ):
                cv2.fillConvexPoly(img, np.array(poly), col)
    elif case in (6, 7):
        level = [0, 8, 3, 5][int(t >= 1.2) + int(t >= 2.8) + int(t >= 4.4)]
        for y in range(20, 240):
            rect(18, y, 216, 1, tuple([min(255, round(0.7 * y + level * 12))] * 3))
        for i, name in enumerate(("Exposure", "Contrast", "Highlights")):
            y = 63 + i * 74
            if i == int(case == 7 and t >= 4.5):
                rect(245, y - 32, 221, 63, (38, 86, 46))
            label(name, 252, y)
            label(f"+0.{level}" if not i else "0", 397, y, 0.68)
            line((256, y + 17), (453, y + 17))
            dot(330 + level * 10 if not i else 330, y + 17, 6, GREEN)
    elif case in (8, 9):
        rect(0, 0, 479, 269, (129, 84, 34))
        rect(30, 30, 420, 210, INK, 2)
        line((240, 30), (240, 240), INK)
        line((30, 135), (450, 135), INK)
        f = t / 6
        x = round(48 + 382 * f)
        y = round(214 - 173 * 4 * f * (1 - f))
        dot(x, y, 7, (22, 249, 232))
    elif case == 10:
        label("Inventory", 30, 48, 1)
        for i, item in enumerate(("Ring", "Boot", "Hat")):
            x = 32 + 143 * i
            rect(x, 85, 124, 114, GREEN if i == 2 and t >= 1.5 else GRAY, 3)
            label(item, x + 31, 154, 0.82)
    elif case == 11:
        for i, name in enumerate(("Top", "Middle", "Bottom")):
            y = 55 + 78 * i
            label(name, 18, y)
            line((138, y - 6), (435, y - 6), GRAY, 4)
        f = min(1, t / 4)
        dot(round(138 + 282 * f), round(49 + 156 * f), 11, GREEN)
    elif case == 12:
        label("Syncing files...", 51, 112, 0.85)
        rect(54, 147, round(360 * t / 6), 6, GREEN)
        if 2.25 <= t < 2.75:
            rect(104, 71, 271, 102, INK)
            label("Error 504", 145, 132, 1.1, BLACK)
    elif case == 13:
        label("Quarterly sales", 26, 40, 0.84)
        for i in range(min(6, int(t / 0.9) + 1)):
            h = 39 + (i * 77) % 118
            rect(35 + i * 70, 230 - h, 45, h, GREEN)
    elif case == 14:
        label("Render queue", 28, 44, 0.92)
        rect(32, 183, int(t / 6 * 394), 8, GREEN)
        label("Waiting" if t < 2 else "Processing" if t < 5.5 else "Done", 32, 144, 1.28)
    else:
        label("Delivery", 32, 46, 1)
        label("Local", 45, 120, 0.8)
        label("Remote", 45, 186, 0.8)
        label("Delivered" if t >= 3 else "Pending", 265, 120, 0.85, GREEN)
        label("Pending", 265, 186, 0.85, GRAY)
    return img


def build():
    ROOT.mkdir(parents=True, exist_ok=True)
    reel = cv2.VideoWriter(
        str(ROOT / "reel.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT)
    )
    if not reel.isOpened():
        raise RuntimeError("No video encoder")
    try:
        for index in range(len(CASES)):
            for i in range(SECONDS * FPS):
                reel.write(draw(index, i / FPS))
    finally:
        reel.release()
    (ROOT / "cases.json").write_text(json.dumps(CASES, indent=2), encoding="utf-8")


if __name__ == "__main__":
    build()
