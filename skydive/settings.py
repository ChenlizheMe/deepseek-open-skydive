"""Settings are edited as a draft. Toggling microphone preheating waits for Save."""

import asyncio
import threading
from dataclasses import replace

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import audio, audio_devices, credentials
from .appearance import (
    STYLE,
    Navigation,
    Selector,
    Stepper,
    Switch,
    brand_mark,
    button,
    chrome_palette,
    combo,
    label,
    row,
    rule,
    style_native_frame,
)
from .desktop import HOTKEYS
from .island import tray_icon
from .preferences import BOUNDS, KEY_PATTERN
from .skin_editor import SkinEditor
from .skins import Skin
from .tool_panels import ScriptPanel, Workshop
from .warm_mic import PRE_ROLL_MS


class DeviceScanner(QObject):
    """A slow driver must never block Qt or enqueue overlapping scans."""

    completed = Signal(object)

    def start(self):
        QThreadPool.globalInstance().start(self.scan)

    def scan(self):
        try:
            snapshot = audio_devices.enumerate_devices()
        except Exception:  # noqa: BLE001 - never display driver details
            snapshot = None
        self.completed.emit(snapshot)


class Settings(QDialog):
    saved = Signal(object, str, str)
    play = Signal(object, int, bool)
    preview = Signal(object)
    meter = Signal(int)

    def __init__(self, prefs, shortcut, developer, has_key=False):
        super().__init__()
        self.setWindowTitle("Open Skydive · 设置")
        self.setWindowIcon(tray_icon())
        self.setPalette(chrome_palette())
        self.setStyleSheet(STYLE)
        self.resize(884, 676)
        self.setMinimumSize(660, 450)
        self.prefs = prefs
        self.developer = developer
        self.controls = {}
        self.save_key = None
        self.testing = None
        self.snapshot = None
        self.scanning = False
        self.scanner = DeviceScanner()
        self.scanner.completed.connect(self.update_devices)
        self.device_timer = QTimer(self)
        self.device_timer.setInterval(2000)
        self.device_timer.timeout.connect(self.refresh_devices)
        self.pages = QStackedWidget()
        self.volume = QProgressBar()
        self.nav = QListWidget()
        self.nav.setItemDelegate(Navigation(self.nav))
        self.nav.setMouseTracking(True)
        self.nav.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.currentRowChanged.connect(self.stop_meter)
        self.nav.currentRowChanged.connect(self.watch_devices)
        rail = QWidget()
        rail.setObjectName("sidebar")
        rail.setFixedWidth(198)
        side = QVBoxLayout(rail)
        side.setContentsMargins(14, 22, 14, 26)
        icon = label("")
        screen = QGuiApplication.primaryScreen()
        icon.setPixmap(brand_mark(screen.devicePixelRatio() if screen else 2.0))
        brand = row(icon, label("Skydive", "brand"), None)
        brand.setSpacing(10)
        side.addLayout(brand)
        side.addSpacing(16)
        side.addWidget(self.nav, 1)
        for key, hint in (
            ("Ctrl+Alt+Q", "持续聆听"),
            ("Alt+W", "文字输入"),
            ("Enter", "发送指令"),
            ("Esc", "收起或停止"),
        ):
            keycap = label(key, "keycap")
            keycap.setFixedWidth(74 if len(key) > 5 else 56)
            keycap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            shortcut_hint = row(keycap, label(hint, "aside"), None)
            shortcut_hint.setContentsMargins(9, 4, 0, 0)
            side.addLayout(shortcut_hint)
        self.error = label("", "error")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("已载入，留空保留" if has_key else "保存到系统凭据管理器")
        self.shortcut = combo((key, key) for key in HOTKEYS)
        self.shortcut.setCurrentText(shortcut)

        self.general()
        self.appearance()
        self.tools()
        self.nav.setCurrentRow(0)

        buttons = row(
            self.error,
            button("取消", self.reject, quiet=True),
            button("保存设置", self.apply, True),
        )
        buttons.setStretch(0, 1)
        buttons.setContentsMargins(38, 17, 38, 18)
        body = QVBoxLayout()
        body.setSpacing(0)
        body.addWidget(self.pages, 1)
        body.addWidget(rule())
        body.addLayout(buttons)
        outer = QHBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(rail)
        outer.addLayout(body, 1)
        self.populate(prefs)

    def page(self, title, note):
        self.nav.addItem(title)
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(38, 28, 38, 22)
        layout.setSpacing(0)
        layout.addWidget(label(title, "h1"))
        layout.addSpacing(6)
        layout.addWidget(label(note, "sub"))
        layout.addSpacing(27)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.pages.addWidget(scroll)
        return layout

    def field(self, layout, key, title):
        widget = Switch(title)
        layout.addWidget(widget)
        self.controls[key] = widget
        return widget

    @staticmethod
    def section(layout, gap=20):
        layout.addSpacing(gap)
        layout.addWidget(rule())
        layout.addSpacing(gap)

    @staticmethod
    def entry(title, field, *actions):
        caption = label(title)
        caption.setMinimumWidth(118)
        caption.setBuddy(field)
        field.setAccessibleName(title)
        line = row(caption, field, *actions)
        line.setStretch(1, 1)
        return line

    def device_selector(self, key):
        selector = Selector()
        selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        selector.opening.connect(self.refresh_devices)
        selector.currentIndexChanged.connect(self.device_changed)
        self.controls[key] = selector
        return selector

    def general(self):
        layout = self.page(
            "通用",
            "按住快捷键说话，松开后整段识别；按 Ctrl+Alt+Q 开启或关闭免提持续聆听。单次录音最长 120 秒。",
        )
        self.devices = self.device_selector("device")
        self.outputs = self.device_selector("output_device")
        self.devices.currentIndexChanged.connect(self.stop_meter)
        self.test = button("测试", self.toggle_meter)
        self.test.setToolTip("只在本机测试麦克风，不上传录音")
        layout.addLayout(self.entry("麦克风", self.devices, self.test))
        self.volume.setRange(0, 100)
        self.volume.setFixedHeight(4)
        self.volume.setTextVisible(False)
        self.meter.connect(self.show_volume)
        self.volume.hide()
        meter = row(self.volume)
        meter.setContentsMargins(128, 6, 0, 0)
        layout.addLayout(meter)
        layout.addSpacing(6)
        layout.addLayout(self.entry("耳机 / 扬声器", self.outputs, label("仅保存偏好", "aside")))
        self.outputs.setAccessibleDescription("选择输出设备，暂不播放语音")
        layout.addSpacing(10)
        layout.addLayout(self.entry("说话快捷键", self.shortcut))
        layout.addSpacing(10)
        layout.addLayout(self.entry("DeepSeek Key", self.key))
        self.section(layout, gap=10)
        warm = self.field(layout, "warm_mic", "麦克风预热")
        note = (
            f"持续占用麦克风。仅在本机循环保留按键前最多 {PRE_ROLL_MS} 毫秒的声音，"
            "松开时随整段录音发送给 DeepSeek。"
        )
        warm.setAccessibleDescription(note)
        layout.addSpacing(2)
        layout.addWidget(label(note, "sub"))
        layout.addSpacing(8)
        self.field(layout, "all_access", "All  ·  自动执行")
        layout.addSpacing(4)
        layout.addWidget(
            label(
                "允许模型切换窗口、操作键鼠、连续观察并运行可读写文件和联网的 Python。"
                "\n关闭后禁用模型 Python，每步操作按 F9 确认。",
                "sub",
            )
        )
        self.section(layout, gap=10)
        self.identity = QPlainTextEdit()
        self.identity.setAccessibleName("身份设定")
        self.identity.setPlaceholderText("例如，用简短的中文回答，先在屏幕上标出关键位置。")
        self.identity.setTabChangesFocus(True)
        self.identity.setFixedHeight(62)
        layout.addWidget(label("身份设定"))
        layout.addSpacing(8)
        layout.addWidget(self.identity)
        layout.addSpacing(6)
        layout.addWidget(
            label("内容保存在本机，随请求发送给 DeepSeek。请勿填写隐私或密钥。", "sub")
        )

    def appearance(self):
        layout = self.page("灵动岛", "选择语音提示和窗口标注的外观。")
        self.editor = SkinEditor()
        self.editor.changed.connect(self.update_preview)
        self.editor.error.connect(self.error.setText)
        layout.addWidget(self.editor)
        position = QWidget()
        options = QVBoxLayout(position)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(0)
        self.section(options)
        self.field(options, "bottom", "状态岛放在输入框上方")
        options.addSpacing(14)
        self.field(options, "attention", "观察屏幕时显示微光边缘")
        self.editor.editing.connect(position.setHidden)
        layout.addWidget(position)

    def tools(self):
        workbench = self.page("绘图工作台", "坐标范围 0–1000，原点在画面左上角。")
        self.workshop = Workshop()
        workbench.addWidget(self.workshop)
        self.workshop.error.connect(self.error.setText)
        self.workshop.preview.connect(self.preview)
        scripts = self.page(
            "本地 Python", "脚本以当前用户权限运行，虚拟环境只隔离依赖。请只运行可信文件。"
        )
        # No user-facing run limit. Scripts use the maximum and stop with Esc.
        duration = Stepper()
        duration.setRange(*BOUNDS["script_seconds"])
        duration.setValue(BOUNDS["script_seconds"][1])
        duration.hide()
        self.scripts = ScriptPanel(self.developer, duration)
        self.controls["all_access"].toggled.connect(self.scripts.set_access)
        scripts.addWidget(self.scripts)
        self.scripts.error.connect(self.error.setText)
        self.scripts.play.connect(self.play)

    def update_preview(self):
        self.workshop.draft.prefs = replace(self.prefs, skin=self.editor.skin.export())
        self.workshop.draft.update()

    def showEvent(self, event):
        super().showEvent(event)
        style_native_frame(self)
        self.watch_devices()

    def hideEvent(self, event):
        self.device_timer.stop()
        self.stop_meter()
        super().hideEvent(event)

    def watch_devices(self):
        if self.nav.currentRow() == 0 and self.isVisible():
            self.refresh_devices()
            self.device_timer.start()
        else:
            self.device_timer.stop()

    def refresh_devices(self):
        if self.scanning or self.isMinimized():
            return
        self.scanning = True
        self.scanner.start()

    @Slot(object)
    def update_devices(self, snapshot):
        self.scanning = False
        if not self.isVisible():
            return
        message = "无法读取音频设备，稍后自动重试"
        if snapshot is None:
            if not self.error.text():
                self.error.setText(message)
            return
        if self.error.text() == message:
            self.error.clear()
        if snapshot == self.snapshot:
            return
        previous = self.current_input()
        self.snapshot = snapshot
        self.fill_devices(self.devices, self.devices.currentData())
        self.fill_devices(self.outputs, self.outputs.currentData())
        if self.testing and previous != self.current_input():
            self.stop_meter()
        self.device_changed()

    def current_input(self):
        if self.snapshot is None:
            return None
        key = self.devices.currentData()
        for item in self.snapshot.inputs:
            if item.key == key or (not key and item.default):
                return item.key
        return None

    def fill_devices(self, selector, selected):
        snapshot = self.snapshot or audio_devices.Devices()
        is_input = selector is self.devices
        endpoints = snapshot.inputs if is_input else snapshot.outputs
        key = audio_devices.resolve(selected, endpoints)
        default = "系统默认输入" if is_input else "系统默认输出"
        if self.snapshot is not None and not endpoints:
            default += " · 暂无可用设备"
        with QSignalBlocker(selector):
            selector.clear()
            selector.addItem(default, "")
            for token, name in audio_devices.display_names(endpoints).items():
                selector.addItem(name, token)
            index = selector.findData(key)
            if index < 0:
                note = "正在读取设备…" if self.snapshot is None else "所选设备未连接"
                selector.addItem(note, key)
                index = selector.count() - 1
            selector.setCurrentIndex(index)

    def device_changed(self):
        snapshot = self.snapshot or audio_devices.Devices()
        for box, endpoints in ((self.devices, snapshot.inputs), (self.outputs, snapshot.outputs)):
            name = box.currentText()
            if not box.currentData():
                name = next((item.name for item in endpoints if item.default), name)
            if box is self.outputs:
                name += "\n暂不播放语音，仅记录输出设备偏好"
            box.setToolTip(name)
        available = self.current_input() is not None
        if not audio_devices.WINDOWS and not self.devices.currentData():
            available = bool(snapshot.inputs)
        self.test.setEnabled(available)

    def show_volume(self, level):
        if self.testing:
            self.volume.setValue(level)

    def toggle_meter(self):
        if self.testing:
            self.stop_meter()
            return
        self.error.clear()
        self.testing = threading.Event()
        self.volume.show()
        self.test.setText("停止")
        asyncio.get_event_loop().create_task(self.measure(self.testing, self.devices.currentData()))

    async def measure(self, stop, device):
        try:
            await asyncio.to_thread(audio.measure, device, stop, self.meter.emit)
        except Exception:  # noqa: BLE001 - keep device driver messages local
            if self.testing is stop:
                self.error.setText("无法读取麦克风，请检查权限或重新选择设备")
        finally:
            if self.testing is stop:
                self.stop_meter()

    def stop_meter(self):
        if self.testing:
            self.testing.set()
            self.testing = None
            self.volume.reset()
            self.volume.hide()
            self.test.setText("测试")

    def populate(self, prefs):
        self.prefs = prefs
        self.identity.setPlainText(prefs.identity)
        for key, widget in self.controls.items():
            value = getattr(prefs, key)
            if key in ("device", "output_device"):
                self.fill_devices(widget, value)
            elif isinstance(widget, QSpinBox):
                widget.setValue(value)
            elif isinstance(widget, QComboBox):
                widget.setCurrentIndex(widget.findData(value))
            else:
                widget.setChecked(value)
        self.device_changed()
        self.editor.load(prefs.skin)

    def draft_preferences(self):
        values = {}
        for key, widget in self.controls.items():
            if isinstance(widget, QSpinBox):
                values[key] = widget.value()
            elif isinstance(widget, QComboBox):
                values[key] = widget.currentData()
            else:
                values[key] = widget.isChecked()
        identity = self.identity.toPlainText().strip()
        if len(identity) > 1200 or KEY_PATTERN.search(identity):
            raise ValueError("身份设定请控制在 1200 字内并移除密钥")
        skin = Skin.parse(self.editor.skin.export())
        return replace(self.prefs, **values, identity=identity, skin=skin.export())

    def apply(self):
        key = self.key.text().strip()
        if key and not KEY_PATTERN.fullmatch(key):
            self.error.setText("DeepSeek API Key 格式错误")
            return
        try:
            prefs = self.draft_preferences()
            if key and self.save_key:
                self.save_key(key)
        except (ValueError, credentials.VaultError) as exc:
            self.error.setText(str(exc))
            return
        self.saved.emit(prefs, self.shortcut.currentText(), key)
        self.accept()

    def done(self, result):
        self.device_timer.stop()
        self.stop_meter()
        self.key.clear()
        self.scripts.trust.setChecked(False)
        super().done(result)
