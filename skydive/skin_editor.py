"""Edit a skin as data and preview with the same painter as the live overlays."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractButton,
    QColorDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .appearance import (
    ACCENT,
    BORDER,
    FIELD,
    HOVER,
    MINT,
    TEXT,
    Selector,
    Stepper,
    Switch,
    backdrop,
    button,
    label,
    row,
)
from .canvas import Renderer
from .capsule import outline
from .island import CROWN, OUTER, Island
from .preferences import Preferences
from .skins import METRICS, PRESETS, STYLES, WAVES, Skin, skin_for

SWATCHES = {
    "island": "岛面",
    "voice": "字幕",
    "surface": "卡片",
    "ink": "标题",
    "muted": "正文",
    "accent": "强调",
    "text": "标注",
    "signal1": "波形 1",
    "signal2": "波形 2",
    "signal3": "波形 3",
    "signal4": "波形 4",
}
METRIC_NAMES = {
    "radius": "岛面圆角",
    "corners": "卡片圆角",
    "stroke": "线宽",
    "alpha": "不透明度",
}


class Preview(QWidget):
    """Use the actual island or canvas painter, without creating a visible overlay."""

    def __init__(self, island=False):
        super().__init__()
        self.scene = ()
        self.prefs = Preferences()
        self.caption = None
        if island:
            self.caption = Island()
            self.caption.setParent(self)
            self.caption.hide()
            self.caption.mode = "record"
            self.caption.detail = "正在听你说话"
            self.caption.speech.update(self.caption.detail, 0.0)
            self.caption.levels.extend([0.05, 0.1, 0.3, 0.4, 1, 1, 0.5, 0.4, 0.1, 0.05])
            self.caption.listening = True
            self.restage()

    def restage(self):
        caption = self.caption
        caption.preferences = self.prefs
        caption.body_width, caption.body_height, caption.blocks = caption._measure(420)
        caption.resize(
            caption.body_width + OUTER * 2 + 8,
            caption.body_height + CROWN + OUTER * 2 + 8,
        )

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            if self.caption:
                backdrop(p, self.rect(), contours=True)
                self.restage()
                shot = self.caption.grab()
                dpr = shot.devicePixelRatioF() or 1.0
                sw, sh = shot.width() / dpr, shot.height() / dpr
                # Center the visible cube+pill optically (top halo has ~36px transparent feather).
                vis_top = 30.0
                vis_h = max(1.0, sh - vis_top - 6.0)
                factor = min(1.0, (self.width() - 16.0) / max(1.0, sw), (self.height() - 10.0) / vis_h)
                p.save()
                p.translate(self.width() / 2.0, self.height() / 2.0)
                p.scale(factor, factor)
                p.drawPixmap(QPointF(-sw / 2.0, -(vis_top + vis_h / 2.0)), shot)
                p.restore()
            else:
                backdrop(p, self.rect())
                factor = min(self.width() / 960, self.height() / 540)
                p.translate((self.width() - 960 * factor) / 2, (self.height() - 540 * factor) / 2)
                p.scale(factor, factor)
                Renderer(p, 960, 540, self.prefs).paint(self.scene)


class PresetButton(QAbstractButton):
    def __init__(self, skin):
        super().__init__()
        self.setText(skin.name)
        self.skin = skin
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setFixedHeight(58)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            border = ACCENT if self.isChecked() else BORDER
            p.setPen(QPen(QColor(MINT if self.hasFocus() else border), 1))
            p.setBrush(QColor(HOVER if self.underMouse() else FIELD))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
            pill = outline(QRectF(16, 23, 44, 19), 9.5)
            p.setPen(QPen(QColor(self.skin.accent), 0.9))
            p.setBrush(QColor(self.skin.island))
            p.drawPath(pill)
            # Miniature centered floating Cube crown above the preset pill.
            crown = QPolygonF(
                [QPointF(38, 12.5), QPointF(43.5, 16.5), QPointF(38, 21.5), QPointF(32.5, 16.5)]
            )
            p.setPen(QPen(QColor(self.skin.accent), 1.1))
            p.setBrush(QColor(self.skin.island))
            p.drawPolygon(crown)
            p.setPen(Qt.PenStyle.NoPen)
            for i, level in enumerate((4, 8, 10, 5)):
                p.setBrush(QColor(self.skin.signals[i]))
                p.drawRect(QRectF(29 + i * 5, 32.5 - level / 2, 2.3, level))
            p.setPen(QColor(TEXT))
            p.drawText(
                self.rect().adjusted(74, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text()
            )
            if self.isChecked():
                p.setPen(QPen(QColor(ACCENT), 1.6))
                p.drawLine(self.width() - 30, 29, self.width() - 26, 33)
                p.drawLine(self.width() - 26, 33, self.width() - 18, 25)


class SkinEditor(QWidget):
    changed = Signal()
    editing = Signal(bool)
    error = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.preview = Preview(island=True)
        self.preview.setFixedHeight(186)
        layout.addWidget(self.preview)
        self.current = label("皮肤")
        self.name = QLineEdit()
        self.name.setMaxLength(64)
        self.name.setPlaceholderText("皮肤名称")
        self.name.setAccessibleName("皮肤名称")
        self.name.textEdited.connect(self.update_skin)
        self.customize = button("自定义", self.toggle_editor, quiet=True)
        self.transfer = QWidget()
        files = row(
            button("导入", self.import_skin, quiet=True),
            button("导出", self.export_skin, quiet=True),
        )
        files.setSpacing(0)
        files.setContentsMargins(0, 0, 0, 0)
        self.transfer.setLayout(files)
        self.transfer.hide()
        self.name.hide()
        header = row(self.current, self.name, self.transfer, self.customize)
        header.setStretch(0, 1)
        header.setStretch(1, 1)
        layout.addLayout(header)
        choices = QHBoxLayout()
        choices.setSpacing(12)
        self.presets = []
        for index, item in enumerate(PRESETS):
            choice = PresetButton(item)
            choice.clicked.connect(lambda checked=False, i=index: self.select(i))
            choices.addWidget(choice, 1)
            self.presets.append(choice)
        layout.addLayout(choices)

        self.panel = QWidget()
        layout.addWidget(self.panel)
        self.panel.hide()
        self.edit_fields()
        self.load("")

    def edit_fields(self):
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        colors = QGridLayout()
        colors.setSpacing(8)
        self.colors = {}
        for index, (field, title) in enumerate(SWATCHES.items()):
            cell = QVBoxLayout()
            cell.setSpacing(4)
            color = QPushButton()
            color.setAutoDefault(False)
            color.setAccessibleName(title)
            color.setObjectName("swatch")
            color.setFixedSize(24, 24)
            color.setCursor(Qt.CursorShape.PointingHandCursor)
            color.clicked.connect(lambda checked=False, key=field: self.choose(key))
            self.colors[field] = color
            cell.addWidget(color, 0, Qt.AlignmentFlag.AlignHCenter)
            caption = label(title, "swatch")
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.addWidget(caption)
            colors.addLayout(cell, index // 6, index % 6)
        layout.addLayout(colors)

        self.fields = {}
        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        for index, (key, title) in enumerate(METRIC_NAMES.items()):
            box = Stepper()
            box.setAccessibleName(title)
            box.setMinimumWidth(94)
            box.setRange(*METRICS[key])
            box.setSuffix(" %" if key == "alpha" else " px")
            box.valueChanged.connect(self.update_skin)
            self.fields[key] = box
            form.addWidget(label(title), index // 2, 2 * (index % 2))
            form.addWidget(box, index // 2, 2 * (index % 2) + 1)
        for column, key, title, items in ((0, "style", "面板", STYLES), (2, "wave", "波形", WAVES)):
            box = Selector()
            box.setAccessibleName(title)
            box.addItems(items)
            box.activated.connect(self.update_skin)
            self.fields[key] = box
            form.addWidget(label(title), 2, column)
            form.addWidget(box, 2, column + 1)
        self.shadow = Switch("投影")
        self.shadow.clicked.connect(self.update_skin)
        self.family = QLineEdit()
        self.family.setAccessibleName("字体")
        self.family.setPlaceholderText("默认系统字体")
        self.family.setMaxLength(64)
        self.family.textEdited.connect(self.update_skin)
        form.addWidget(label("字体"), 3, 0)
        form.addWidget(self.family, 3, 1, 1, 2)
        form.addWidget(self.shadow, 3, 3)
        layout.addLayout(form)

    def toggle_editor(self):
        editing = self.panel.isHidden()
        self.panel.setVisible(editing)
        self.transfer.setVisible(editing)
        self.preview.setFixedHeight(132 if editing else 188)
        self.customize.setText("收起" if editing else "自定义")
        self.current.setVisible(not editing)
        self.name.setVisible(editing)
        for item in self.presets:
            item.setVisible(not editing)
        self.editing.emit(editing)

    def select(self, index):
        self.load(PRESETS[index].export())

    def load(self, source):
        self.skin = skin_for(source)
        self.name.setText(self.skin.name)
        self.family.setText(self.skin.family)
        self.shadow.setChecked(self.skin.shadow)
        for key, widget in self.fields.items():
            widget.blockSignals(True)
            if key in METRICS:
                widget.setValue(getattr(self.skin, key))
            else:
                widget.setCurrentText(getattr(self.skin, key))
            widget.blockSignals(False)
        self.refresh()

    def choose(self, key):
        color = QColorDialog.getColor(QColor(getattr(self.skin, key)), self, SWATCHES[key])
        if color.isValid():
            self.skin = replace(self.skin, **{key: color.name().upper()})
            self.refresh()

    def update_skin(self):
        fields = {
            key: widget.value() if key in METRICS else widget.currentText()
            for key, widget in self.fields.items()
        }
        self.skin = replace(
            self.skin,
            name=self.name.text().strip(),
            family=self.family.text().strip(),
            shadow=self.shadow.isChecked(),
            **fields,
        )
        self.refresh()

    def refresh(self):
        index = PRESETS.index(self.skin) if self.skin in PRESETS else len(PRESETS)
        for i, preset in enumerate(self.presets):
            preset.setChecked(index == i)
        self.current.setText("皮肤" if self.skin in PRESETS else "自定义 · " + self.skin.name[:12])
        for key, swatch in self.colors.items():
            value = getattr(self.skin, key)
            swatch.setToolTip(value)
            swatch.setStyleSheet(
                f"QPushButton#swatch {{background:{value}; border:1px solid {BORDER};"
                "border-radius:12px; padding:0; min-height:22px; max-height:22px;}"
                f"QPushButton#swatch:focus {{border-color:{MINT};}}"
            )
        self.preview.prefs = replace(self.preview.prefs, skin=self.skin.export())
        self.preview.update()
        self.changed.emit()

    def import_skin(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入皮肤", "", "JSON (*.json)")
        if not path:
            return
        try:
            if Path(path).stat().st_size > 32768:
                raise ValueError("文件过大")
            skin = Skin.parse(Path(path).read_text(encoding="utf-8-sig"))
            self.load(skin.export())
            self.error.emit("")
        except (ValueError, OSError) as exc:
            self.error.emit(f"导入失败 · {exc}")

    def export_skin(self):
        try:
            skin = Skin.parse(self.skin.export())
            path, _ = QFileDialog.getSaveFileName(self, "导出皮肤", "skydive.json", "JSON (*.json)")
            if path:
                Path(path).write_text(skin.export(), encoding="utf-8")
                self.error.emit("")
        except (ValueError, OSError) as exc:
            self.error.emit(f"导出失败 · {exc}")
