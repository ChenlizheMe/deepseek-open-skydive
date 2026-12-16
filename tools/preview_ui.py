"""Render the islands, cursor, feedback and icons into one contact sheet.

    python tools/preview_ui.py out.png [scale]

Nothing is shown on screen. Use it to review visual changes side by side.
"""
# isort: skip_file

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import skydive  # noqa: F401 - initialize Windows ICU before Qt
from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication


def _hidden(widget):
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    return widget


def _settle(widget):
    animation = getattr(widget, "animation", None)
    if animation is not None and animation.duration() > 0:
        animation.setCurrentTime(animation.duration())


def islands(app):
    from unittest.mock import patch
    from skydive import island as island_mod
    from skydive.island import Island

    screen = app.primaryScreen()
    shots = []
    island = Island()
    for widget in (island, island.marker):
        _hidden(widget)

    # 1. Ambient continuous listening + smooth streaming speech-to-text progression
    now = 100.0
    with patch.object(island_mod, "monotonic", side_effect=lambda: now):
        island.set_continuous(True)
        for value in (0.18, 0.42, 0.65, 0.38, 0.55, 0.25, 0.48, 0.30, 0.60, 0.35):
            island.level(value)
        island.show_state(screen, "listen", "持续聆听 · 随时开口说话")
        _settle(island)
        shots.append(island.grab().toImage())
        island.set_continuous(False)

        now = 100.3
        island.show_state(screen, "record", "", "")
        _settle(island)
        for value in (0.3, 0.7, 0.95, 0.6, 0.85, 0.4, 0.75, 0.5, 0.9, 0.65):
            island.level(value)
        shots.append(island.grab().toImage())

        now = 100.55
        island.show_state(screen, "record", "", "帮我把任务栏")
        _settle(island)
        now = 100.74  # Smooth 42ms/grapheme stream with leading Black-Ice cyan wave!
        shots.append(island.grab().toImage())

        now = 101.10
        island.show_state(screen, "record", "", "帮我把任务栏里的微信打开")
        _settle(island)
        now = 101.36  # Prefix locked solid, suffix smoothly unveiled!
        shots.append(island.grab().toImage())

        island.microphone(False)
        now = 102.0
        island.set_request("帮我把任务栏里的微信打开，然后查看未读消息")
        for mode, title in (
            ("wait", "在底部任务栏定位微信图标"),
            ("wait", "单击任务栏中的微信并等待主窗口置顶"),
            ("done", "已打开微信主窗口"),
        ):
            island.show_state(screen, mode, title)
            _settle(island)
            now += 0.6
            shots.append(island.grab().toImage())

        island.forget()
        now += 0.6
        island.show_state(screen, "error", "无法连接 DeepSeek，请检查网络")
        _settle(island)
        now += 0.6
        shots.append(island.grab().toImage())

        island.set_request("帮我把任务栏里的微信打开")
        island.show_state(screen, "confirm", "单击标记处 · 微信\nfor i in range(3):\n    press('down')")
        _settle(island)
        shots.append(island.grab().toImage())
    island.clear()
    return shots


def composer(app):
    from skydive.composer import Composer
    from skydive.preferences import Preferences

    editor = _hidden(Composer())
    editor.open_on(app.primaryScreen(), Preferences(motion=False))
    shots = [editor.grab().toImage()]
    editor.editor.setText("把这张截图放到剪贴板")
    shots.append(editor.grab().toImage())
    editor.dismiss(None)
    return shots


def pointers(app):
    from skydive import pointer

    shots = []
    overlay = pointer.Pointer()
    _hidden(overlay)
    overlay.show_at(QPoint(400, 400))
    clock = pointer.monotonic
    events = (
        (None, ()),
        ("click", ("left",)),
        ("click", ("right",)),
        ("double_click", ("left",)),
        ("mouse_down", ("left",)),
        ("scroll", (0, -3)),
        ("scroll", (0, 3)),
        ("scroll", (2, 0)),
    )
    try:
        for name, args in events:
            row = []
            for age in (0.06, 0.16, 0.3):
                overlay.pulses.clear()
                overlay.held.clear()
                pointer.monotonic = lambda: 100.0
                if name:
                    overlay.feedback(name, *args)
                pointer.monotonic = lambda age=age: 100.0 + age
                overlay.tick()
                row.append(overlay.grab().toImage())
            shots.append(row)
    finally:
        pointer.monotonic = clock
        overlay.pulses.clear()
        overlay.held.clear()
        overlay.hide()
    return shots


def icons():
    from skydive.island import tray_icon

    icon = tray_icon()
    return [icon.pixmap(QSize(size, size), 1.0).toImage() for size in (16, 20, 24, 32, 48, 96)]


def sheet(path):
    app = QApplication.instance() or QApplication(sys.argv)
    scale = app.primaryScreen().devicePixelRatio()
    groups = [islands(app), composer(app)]
    cursor_rows = pointers(app)
    tray = icons()
    margin = 24
    width = 1100
    height = margin
    for group in groups:
        height += sum(int(img.height() / img.devicePixelRatio()) + 8 for img in group) + margin
    cursor_h = max(int(img.height() / img.devicePixelRatio()) for row in cursor_rows for img in row)
    tray_max = max(int(img.height() / img.devicePixelRatio()) for img in tray)
    tray_offset = tray_max + 20
    height += cursor_h * 3 + margin + (tray_offset + tray_max + 12) + margin
    out = QImage(QSize(width, height) * scale, QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(scale)
    with QPainter(out) as p:
        p.fillRect(QRectF(0, 0, width, height), QColor("#161B22"))
        p.fillRect(QRectF(width / 2, 0, width / 2, height), QColor("#DCE2E8"))
        y = margin
        for group in groups:
            for img in group:
                w = img.width() / img.devicePixelRatio()
                p.drawImage(QPointF(width / 4 - w / 2, y), img)
                p.drawImage(QPointF(3 * width / 4 - w / 2, y), img)
                y += img.height() / img.devicePixelRatio() + 8
            y += margin
        cell = width / len(cursor_rows)
        for column, row in enumerate(cursor_rows):
            for line, img in enumerate(row):
                w = img.width() / img.devicePixelRatio()
                p.drawImage(QPointF(column * cell + (cell - w) / 2, y + line * cursor_h), img)
        y += cursor_h * 3 + margin
        x = margin
        for img in tray:
            iw = img.width() / img.devicePixelRatio()
            ih = img.height() / img.devicePixelRatio()
            for background, offset in (("#0D1218", 0), ("#F3F6F9", tray_offset)):
                p.fillRect(QRectF(x - 6, y - 6 + offset, iw + 12, ih + 12), QColor(background))
                p.drawImage(QPointF(x, y + offset), img)
            x += iw + 30
    out.save(str(path))
    print(path)


if __name__ == "__main__":
    sheet(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "artifacts" / "preview.png")
