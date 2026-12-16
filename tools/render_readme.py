"""Render localized README animations with the real, hidden Qt components.

Run with python -m tools.render_readme after installing the docs extra.
The sample timeline supplies captions and events. No microphone, desktop
capture, actual input, credentials or model connection are involved.
"""

import os
from math import cos, pi, sin, tau
from pathlib import Path
from unittest.mock import patch

# isort: split
import skydive  # noqa: F401 - select ICU before importing Qt

# isort: split
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication

from skydive import bloom, composer, island, logo, pointer, theme
from skydive.canvas import Renderer
from skydive.capsule import warm_up
from skydive.drawing import parse_scene
from skydive.motion import ease_motion
from skydive.preferences import Preferences

ROOT = Path(__file__).resolve().parents[1]
WIDTH = 600
FPS = 25
SCALE = 1.5


def hidden(widget):
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    return widget


def stage(height):
    """A quiet, opaque backdrop with alignment marks for the transparent widgets."""
    image = QImage(round(WIDTH * SCALE), round(height * SCALE), QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(SCALE)
    image.fill(QColor("#0d151c"))
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#35555d"), 0.8))
        for x in (16, WIDTH - 16):
            for y in (16, height - 16):
                p.drawLine(x - 3, y, x + 3, y)
                p.drawLine(x, y - 3, x, y + 3)
    return image


def rgb(frame):
    data = frame.convertToFormat(QImage.Format.Format_RGB888)
    return Image.frombytes(
        "RGB",
        (data.width(), data.height()),
        bytes(data.constBits()),
        "raw",
        "RGB",
        data.bytesPerLine(),
    )


def encode(path, frames):
    # A single palette prevents shimmer in the stationary background and
    # supports GIF's changed-rectangle compression. Sample every scene state.
    width, height = frames[0].size
    samples = frames[::8]
    sample = Image.new("RGB", (width, height * len(samples)))
    for i, frame in enumerate(samples):
        sample.paste(frame, (0, i * height))
    palette = sample.quantize(256, method=Image.Quantize.MEDIANCUT)
    indexed = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    indexed[0].save(
        path,
        save_all=True,
        append_images=indexed[1:],
        loop=0,
        duration=1000 // FPS,
        disposal=1,
        optimize=True,
    )
    print(path.name, len(frames), path.stat().st_size, flush=True)


def draw_widget(painter, widget, bottom):
    if widget.isVisible():
        image = widget.grab().toImage()
        painter.drawImage(QPointF((WIDTH - widget.width()) / 2, bottom - widget.height()), image)


def render_logo():
    """Rotate only the tray icon's cube. Keep the white cursor and alpha edges crisp."""
    frames = []
    start = logo.YAW
    # A quarter turn closes the loop. Bypass the tray cache since the angle
    # varies here and is otherwise constant for the life of the application.
    for index in range(72):
        with patch.object(logo, "YAW", start + 90 * index / 72):
            icon = logo.render_icon.__wrapped__(52, 2)
        rgba = icon.convertToFormat(QImage.Format.Format_RGBA8888)
        frame = Image.frombytes("RGBA", (rgba.width(), rgba.height()), bytes(rgba.constBits()))
        frames.append(frame)
    frames[0].save(
        ROOT / "docs/logo.png",
        save_all=True,
        append_images=frames[1:],
        loop=0,
        duration=50,
    )


def sample_voice(screen, chinese):
    hud = hidden(island.Island())
    hidden(hud.marker)
    text = "把这个窗口复制到剪贴板" if chinese else "Copy this window to the clipboard"
    work = "正在截取当前窗口" if chinese else "Capturing the active window"
    done = "截图已复制到剪贴板" if chinese else "Screenshot copied"
    base = stage(202)
    try:
        for n, seconds in timeline(6.4):
            if n == 0:
                hud.show_state(screen, "record", "正在听…" if chinese else "Listening…")
                hud.animation.setCurrentTime(hud.animation.duration())
            if n < 72:
                hud.level(0.12 + 0.81 * abs(sin(8 * seconds) * cos(4.3 * seconds)))
            if 16 <= n <= 65:
                count = min(len(text), 1 + (n - 16) * len(text) // 49)
                prefix = text[:count]
                if hud.detail != prefix:
                    hud.show_state(screen, "record", "", prefix)
            if n == 73:
                hud.present_transcript(screen, text)
            if n == 93:
                hud.begin_task(screen, text, work)
            if n == 123:
                hud.show_state(screen, "done", done)
            if n == 152:
                hud.retire()
            hud._tick()
            frame = QImage(base)
            with QPainter(frame) as p:
                draw_widget(p, hud, 190)
            yield rgb(frame)
    finally:
        hud.clear()


def sample_dual(screen, chinese):
    hud = hidden(island.Island())
    hidden(hud.marker)
    edit = hidden(composer.Composer())
    hint = "输入指令，按 Enter 发送" if chinese else "Type a command and press Enter"
    text = "把这一页整理成三条笔记" if chinese else "Summarize this page in three bullets"
    base = stage(236)
    try:
        for n, seconds in timeline(4.8):
            if n == 0:
                hud.set_continuous(True)
                hud.show_state(
                    screen, "listen", "持续聆听中" if chinese else "Hands-free listening"
                )
                hud.animation.setCurrentTime(hud.animation.duration())
            hud.level(0.12 + 0.25 * abs(sin(4.1 * seconds)))
            hud._tick()
            if n == 10:
                edit.open_on(screen, Preferences())
                edit.editor.setPlaceholderText(hint)
            if 26 <= n <= 84:
                count = 1 + (n - 26) * len(text) // 58
                if edit.editor.text() != text[:count]:
                    edit.editor.setText(text[:count])
            if n == 110:
                edit.dismiss(None)
            if edit.reveal.isEnabled():
                elapsed = n - (110 if edit.closing else 10)
                edit.animation.setCurrentTime(round(1000 * elapsed / FPS))
            frame = QImage(base)
            with QPainter(frame) as p:
                draw_widget(p, hud, 149)
                draw_widget(p, edit, 227)
            yield rgb(frame)
    finally:
        edit.finish_dismissal()
        edit.hide()
        hud.clear()


def sample_pointer(screen, chinese):
    cursor = hidden(pointer.Pointer())
    labels = (
        ("单击", "双击", "右键", "滚动")
        if chinese
        else ("Click", "Double-click", "Right-click", "Scroll")
    )
    events = (("click", "left"), ("double_click", "left"), ("click", "right"), ("scroll", 0, -3))
    targets = (96, 232, 368, 504)
    base = stage(142)
    origin = screen.geometry().topLeft() + QPoint(50, 50)
    try:
        for n, _ in timeline(4.8):
            index, phase = divmod(n, 30)
            x = targets[index]
            delta = targets[(index + 1) % len(targets)] - x
            t = ease_motion((phase - 20) / 10)
            point = QPoint(round(x + t * delta), round(54 - 17 * sin(pi * t)))
            cursor.show_at(point + origin)
            if phase == 4:
                cursor.feedback(*events[index])
            cursor.tick()
            frame = QImage(base)
            with QPainter(frame) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setFont(theme.font(14))
                for i, (x, label) in enumerate(zip(targets, labels)):
                    active = i == index and phase < 24
                    p.setPen(QPen(QColor("#5ce9c8" if active else "#41646b"), 1))
                    p.drawEllipse(QPointF(x, 54), 17, 17)
                    p.setPen(QColor("#edfffb" if active else "#94afb8"))
                    p.drawText(QRectF(x - 65, 88, 130, 24), Qt.AlignmentFlag.AlignCenter, label)
                p.drawImage(cursor.pos() - origin, cursor.grab().toImage())
            yield rgb(frame)
    finally:
        cursor.hide()


def sample_drawing(screen, chinese):
    """Run the drawing parser on each frame of a synchronized orbit and sine wave."""
    base = stage(184)
    heading = "圆周运动" if chinese else "Circular motion"
    wave = "正弦波" if chinese else "Sine wave"
    label_x = 162 if chinese else 124
    wave_x = 630 if chinese else 607
    prefs = Preferences()
    for _, seconds in timeline(4):
        phase = tau * seconds / 4
        x, y = 210 + round(80 * cos(phase)), 429 - round(261 * sin(phase))
        points = [(410 + 8 * i, 429 - round(261 * sin(phase - tau * i / 49))) for i in range(63)]
        source = f"""
ring(210,429,261,'#46666e')
line(127,429,302,429,'#345159')
line(410,429,926,429,'#345159')
line(210,429,{x},{y},'#6df1cb')
line({x},{y},410,{y},'#588a96')
path({points},'#80caff')
disk({x},{y},24,'#a1ffe1')
disk(410,{y},24,'#ebfffc')
text({label_x},800,14,'{heading}','white')
text({wave_x},800,14,'{wave}','white')
"""
        frame = QImage(base)
        with QPainter(frame) as p:
            Renderer(p, WIDTH, 184, prefs).paint(parse_scene(source))
        yield rgb(frame)


def timeline(seconds):
    tick = 0.0

    def clock():
        return 100.0 + tick

    with (
        patch.object(island, "monotonic", clock),
        patch.object(composer, "monotonic", clock),
        patch.object(pointer, "monotonic", clock),
        patch.object(pointer.Pointer, "target_opacity", return_value=1.0),
    ):
        for n in range(round(seconds * FPS)):
            tick = n / FPS
            yield n, tick


def main():
    os.environ.setdefault("QT_SCALE_FACTOR", str(SCALE))
    app = QApplication([])
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    warm_up()
    print("Renderer", bloom.renderer(), flush=True)
    try:
        render_logo()
        for locale in ("en", "zh-CN"):
            for name, render in (
                ("island", sample_voice),
                ("dual", sample_dual),
                ("pointer", sample_pointer),
                ("drawing", sample_drawing),
            ):
                path = ROOT / "docs" / f"{name}.{locale}.gif"
                encode(path, list(render(app.primaryScreen(), locale == "zh-CN")))
    finally:
        bloom.shutdown()


if __name__ == "__main__":
    main()
