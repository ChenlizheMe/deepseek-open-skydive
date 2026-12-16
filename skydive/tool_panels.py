"""Optional drawing and Python tools, independent of model credentials."""

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .appearance import Switch, button, label, row
from .drawing import EXAMPLE, GUIDE, parse_scene
from .live_python import interpreter
from .skin_editor import Preview


class Workshop(QWidget):
    preview = Signal(object)
    error = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.draft = Preview()
        self.draft.setMinimumHeight(206)
        layout.addWidget(self.draft)
        self.source = QPlainTextEdit()
        self.source.setObjectName("code")
        self.source.setAccessibleName("绘图指令")
        self.source.setFixedHeight(154)
        layout.addWidget(self.source)
        self.validation = label("", "sub")
        layout.addWidget(self.validation)
        self.show_draft = button("桌面预览", self.try_scene)
        self.show_draft.setObjectName("action")
        self.guide = QPlainTextEdit(GUIDE)
        self.guide.setObjectName("code")
        self.guide.setReadOnly(True)
        self.guide.hide()
        self.guide.setFixedHeight(170)
        self.syntax = button("语法", self.toggle_guide, quiet=True)
        files = QPushButton("文件")
        files.setAutoDefault(False)
        files.setObjectName("link")
        files.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(files)
        menu.addAction("打开…", self.open_drawing)
        menu.addAction("另存为…", self.save_drawing)
        menu.addSeparator()
        menu.addAction("载入示例", lambda: self.source.setPlainText(EXAMPLE))
        files.setMenu(menu)
        layout.addLayout(row(files, self.syntax, None, self.show_draft))
        layout.addWidget(self.guide)
        self.source.textChanged.connect(self.validate_source)
        self.source.setPlainText(EXAMPLE)

    def toggle_guide(self):
        expand = self.guide.isHidden()
        self.guide.setVisible(expand)
        self.syntax.setText("收起语法" if expand else "语法")
        if expand:
            self.guide.setFocus()

    def validate_source(self):
        try:
            scene = parse_scene(self.source.toPlainText())
            self.validation.setText(f"{len(scene)} 个图形    ·    按 Esc 清除预览")
        except ValueError as exc:
            scene = ()
            self.validation.setText(str(exc))
        self.draft.scene = scene
        self.draft.update()
        self.show_draft.setEnabled(bool(scene))

    def try_scene(self):
        self.preview.emit((self.draft.scene, self.draft.prefs))
        self.window().showMinimized()

    def open_drawing(self):
        file, _ = QFileDialog.getOpenFileName(self, "打开绘图", "", "Skydive (*.draw *.txt)")
        if file:
            try:
                with Path(file).open(encoding="utf-8-sig") as stream:
                    source = stream.read(3501)
                if len(source) > 3500:
                    raise ValueError("最多 3500 字符")
                self.source.setPlainText(source)
                self.error.emit("")
            except (OSError, ValueError) as exc:
                self.error.emit(str(exc))

    def save_drawing(self):
        file, _ = QFileDialog.getSaveFileName(self, "另存为", "scene.draw", "Skydive (*.draw)")
        if file:
            try:
                Path(file).write_text(self.source.toPlainText(), encoding="utf-8")
                self.error.emit("")
            except OSError as exc:
                self.error.emit(str(exc))


class ScriptPanel(QWidget):
    play = Signal(object, int, bool)
    error = Signal(str)

    def __init__(self, developer, duration):
        super().__init__()
        self.developer = developer
        self.duration = duration
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.file = QLineEdit()
        self.file.setReadOnly(True)
        self.file.setAccessibleName("脚本文件")
        self.file.setPlaceholderText("选择本地 .py 文件")
        layout.addLayout(
            row(
                self.file,
                button("选择文件", self.pick_script),
                button("载入示例", self.sample, quiet=True),
            )
        )
        self.trust = Switch("我信任此文件及其后续修改")
        self.hot = Switch("保存时热加载")
        self.hot.setToolTip("每次保存重新计时，按 Esc 停止进程和监听")
        self.file.textChanged.connect(lambda: self.trust.setChecked(False))
        layout.addWidget(self.hot)
        layout.addWidget(self.trust)
        self.runtime = label("按 Esc 停止运行和监听", "sub")
        self.run = button("运行脚本", self.play_script)
        self.run.setObjectName("action")
        self.stop = button("停止", self.developer.stop)
        self.all_access = False
        self.trust.toggled.connect(self.update_run)
        self.file.textChanged.connect(self.update_run)
        execution = row(self.runtime, self.stop, self.run)
        execution.setStretch(0, 1)
        layout.addLayout(execution)
        self.console = QPlainTextEdit()
        self.console.setObjectName("code")
        self.console.setAccessibleName("脚本输出")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(160)
        self.console.setFixedHeight(105)
        self.console.setPlaceholderText("脚本输出")
        layout.addWidget(self.console)
        self.developer.output.connect(self.console.appendPlainText)
        self.developer.status.connect(self.show_status)
        self.developer.stopped.connect(self.script_finished)

        self.location = QLineEdit(str(interpreter(self.developer.root)))
        self.location.setReadOnly(True)
        self.location.setAccessibleName("解释器路径")
        self.location.setToolTip(self.location.text())
        self.location.hide()
        self.environment = button("解释器路径", self.toggle_environment, quiet=True)
        environment = row(
            label("首次运行自动创建专用 venv", "sub"),
            self.environment,
            button("脚本目录", self.open_folder, quiet=True),
        )
        environment.setStretch(0, 1)
        layout.addLayout(environment)
        layout.addWidget(self.location)
        if developer.path:
            self.file.setText(str(developer.path))
            self.hot.setChecked(developer.hot)
            self.runtime.setText("热加载中" if developer.hot else "正在运行")
        self.update_run()

    def toggle_environment(self):
        expand = self.location.isHidden()
        self.location.setVisible(expand)
        self.environment.setText("收起路径" if expand else "解释器路径")
        if expand:
            self.location.setFocus()

    def set_access(self, enabled):
        self.all_access = enabled
        self.trust.setHidden(enabled)
        self.trust.setChecked(False)
        self.update_run()

    def update_run(self):
        active = self.developer.path is not None
        self.stop.setVisible(active)
        self.run.setVisible(not active)
        self.run.setEnabled(bool(self.file.text()) and (self.all_access or self.trust.isChecked()))

    def show_status(self, message):
        self.runtime.setText(message)
        self.update_run()

    def script_finished(self):
        if "正在" in self.runtime.text() or "热加载" in self.runtime.text():
            self.runtime.setText("已停止")
        self.update_run()

    def sample(self):
        try:
            self.file.setText(str(self.developer.sample()))
        except OSError:
            self.error.emit("无法写入脚本目录")

    def open_folder(self):
        folder = (
            Path(self.file.text()).parent if self.file.text() else self.developer.root / "scripts"
        )
        try:
            folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except OSError:
            self.error.emit("无法打开脚本目录")

    def pick_script(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择脚本", "", "Python (*.py)")
        if file:
            self.file.setText(file)

    def play_script(self):
        path = Path(self.file.text())
        if not (self.all_access or self.trust.isChecked()) or not path.is_file():
            self.error.emit("请先选择可信的 Python 脚本")
            return
        self.error.emit("")
        self.console.clear()
        self.play.emit(path, self.duration.value(), self.hot.isChecked())
        self.trust.setChecked(False)
