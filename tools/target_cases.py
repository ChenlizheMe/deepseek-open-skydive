"""Synthetic click targets in native desktop pixels. The caller owns the Qt application."""

from collections.abc import Iterator
from math import cos, pi, sin
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygon,
)

_FONTS_READY = False


def _ensure_fonts():
    """Load Windows CJK/UI system fonts when running under the offscreen QPA plugin."""
    global _FONTS_READY
    if _FONTS_READY:
        return
    _FONTS_READY = True
    families = set(QFontDatabase.families())
    if "Microsoft YaHei UI" in families:
        return
    fonts_dir = Path("C:/Windows/Fonts")
    for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        candidate = fonts_dir / filename
        if candidate.is_file():
            QFontDatabase.addApplicationFont(str(candidate))


def _box(p, rect, color, radius=0, border=None):
    p.setPen(QPen(QColor(border), 1) if border else Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(rect, radius, radius)


def _text(p, rect, text, size=16, color="#25324C", *, center=False):
    font = QFont()
    font.setFamilies(["Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Segoe UI"])
    font.setPixelSize(size)
    p.setFont(font)
    p.setPen(QColor(color))
    align = Qt.AlignmentFlag.AlignCenter if center else Qt.AlignmentFlag.AlignVCenter
    p.drawText(rect, int(align), text)


def _cross(p, rect, color, span=4, width=1.8):
    c = rect.center()
    p.setPen(QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(c.x() - span, c.y() - span, c.x() + span, c.y() + span)
    p.drawLine(c.x() - span, c.y() + span, c.x() + span, c.y() - span)


def _star(p, rect, color, outer=8.5, inner=3.8, width=1.7):
    cx, cy = rect.center().x(), rect.center().y()
    pts = []
    for i in range(10):
        angle = -pi / 2 + i * pi / 5
        r = outer if i % 2 == 0 else inner
        pts.append(QPoint(round(cx + r * cos(angle)), round(cy + r * sin(angle))))
    p.setPen(
        QPen(
            QColor(color),
            width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPolygon(QPolygon(pts))


def _sky(p, width, height, top, bottom):
    sky = QLinearGradient(0, 0, width, height)
    sky.setColorAt(0, QColor(top))
    sky.setColorAt(1, QColor(bottom))
    p.fillRect(0, 0, width, height, sky)


def _taskbar(p):
    _sky(p, 1920, 1080, "#18375B", "#128B9A")
    _text(p, QRect(92, 92, 520, 90), "09:41", 74, "#F5FAFF")
    _text(p, QRect(98, 186, 520, 42), "6 月 10 日   星期二", 22, "#D6EFF6")
    p.fillRect(0, 1024, 1920, 56, QColor("#141F30"))
    colors = ("#2661D4", "#7557C8", "#0B8D6A", "#B13F61", "#367BA6")
    for i, label in enumerate("始搜文图乐云画历会聊录书邮表盘码设"):
        rect = QRect(622 + i * 40, 1036, 32, 32)
        color = colors[i % len(colors)]
        if label == "邮":
            target = rect
            color = "#DA661B"
        _box(p, rect, color, 8)
        _text(p, rect, label, 19, "#FFFFFF", center=True)
    _text(p, QRect(1822, 1024, 90, 56), "09:41", 16, "#EBF3FA")
    return "点击任务栏上橙色的「邮」图标。", target


def _list(p):
    p.fillRect(0, 0, 1440, 900, QColor("#F7F9FD"))
    _text(p, QRect(48, 16, 500, 50), "设计资源  /  交付记录", 23)
    for x, title in ((64, "编号"), (238, "文件名称"), (775, "版本"), (978, "状态"), (1300, "操作")):
        _text(p, QRect(x, 78, 130, 42), title, 15, "#657085")
    names = ("封面", "横幅", "图集", "海报", "标志", "插图", "背景", "图标")
    for i in range(22):
        y = 122 + i * 34
        p.fillRect(42, y, 1356, 33, QColor("#FFFFFF" if i % 2 == 0 else "#EEF2FA"))
        _text(p, QRect(64, y, 130, 34), f"F-{i + 12:03}", 16)
        _text(p, QRect(238, y, 400, 34), f"{names[i % 8]}设计稿 · 第 {i + 1} 组", 16)
        _text(p, QRect(775, y, 120, 34), f"v{1 + i % 3}.0", 15)
        _text(p, QRect(978, y, 120, 34), "已同步", 15, "#177861")
        button = QRect(1288, y + 4, 56, 26)
        _box(p, button, "#D8E6FF", 5)
        _text(p, button, "查看", 15, "#1C53B7", center=True)
        if i == 15:
            target = button
    return "点击编号 F-027 那一行的「查看」按钮。", target


def _settings(p):
    p.fillRect(0, 0, 1536, 864, QColor("#F2F4FA"))
    p.fillRect(0, 0, 290, 864, QColor("#202D43"))
    for i, label in enumerate(("设置", "通用", "通知", "显示", "同步", "快捷键", "关于")):
        if label == "通知":
            _box(p, QRect(19, 35 + 65 * i, 252, 52), "#394F70", 9)
        _text(p, QRect(45, 35 + 65 * i, 220, 52), label, 25 if i == 0 else 18, "#F3F7FF")
    _text(p, QRect(386, 44, 640, 54), "消息通知", 28)
    _box(p, QRect(380, 134, 1030, 642), "#FFFFFF", 15)
    labels = (
        "桌面提醒",
        "显示消息预览",
        "播放提示音",
        "会议期间静音",
        "任务栏闪烁",
        "每日摘要",
        "更新提醒",
    )
    for i, label in enumerate(labels):
        y = 151 + 87 * i
        _text(p, QRect(416, y, 620, 86), label, 19)
        if i:
            p.fillRect(415, y, 952, 1, QColor("#EBEDF1"))
        toggle = QRect(1317, y + 32, 42, 22)
        enabled = i in (0, 2, 5)
        _box(p, toggle, "#3676E7" if enabled else "#A5B1C4", 11)
        _box(p, QRect(toggle.x() + (22 if enabled else 2), y + 34, 18, 18), "#FFFFFF", 9)
        if label == "会议期间静音":
            target = toggle
    return "点击「会议期间静音」对应的开关。", target


def _toolbar(p):
    p.fillRect(0, 0, 1600, 900, QColor("#1A1D22"))
    p.fillRect(0, 0, 1600, 86, QColor("#282C34"))
    _text(
        p,
        QRect(20, 0, 1000, 35),
        "文件     编辑     视图     对象     排列     帮助",
        15,
        "#DAE0E8",
    )
    for i, symbol in enumerate(("+", "↖", "T", "◆", "●", "■", "▲", "−")):
        rect = QRect(16 + i * 39, 44, 32, 32)
        _box(p, rect, "#383E48", 6)
        if symbol == "◆":
            target = rect
        _text(p, rect, symbol, 20, "#FFD068" if symbol == "◆" else "#E4E9F0", center=True)
    _text(p, QRect(325, 40, 290, 38), "形状工具", 14, "#AAB3BF")
    _box(p, QRect(326, 180, 760, 628), "#FAF4E8")
    _box(p, QRect(477, 300, 374, 374), "#F28E55", 187)
    _box(p, QRect(677, 393, 250, 250), "#33778A", 18)
    p.fillRect(1330, 86, 270, 814, QColor("#252930"))
    for i, layer in enumerate(("图层", "矩形", "圆形", "背景")):
        _text(p, QRect(1352, 106 + i * 50, 210, 42), layer, 16, "#CAD4E0")
    return "点击工具栏中黄色菱形的按钮。", target


def _player(p):
    _sky(p, 1920, 1080, "#685095", "#FFC190")
    _box(p, QRect(1092, 227, 270, 270), "#FFF2C7", 135)
    for color, heights in (
        ("#785989", (612, 400, 590, 345, 640, 520, 635, 470, 595)),
        ("#473C64", (565, 720, 625, 718, 577, 752, 598, 660, 682)),
        ("#2F3047", (826, 755, 875, 737, 835, 769, 930, 752, 851)),
    ):
        points = [QPoint(i * 240, y) for i, y in enumerate(heights)]
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygon([*points, QPoint(1920, 1080), QPoint(0, 1080)]))
    p.fillRect(0, 974, 1920, 106, QColor("#14141D"))
    p.fillRect(30, 988, 1860, 4, QColor("#525465"))
    p.fillRect(30, 988, 626, 4, QColor("#FFAB74"))
    _text(p, QRect(36, 1001, 450, 66), "▶      04:12  /  12:30", 20, "#FFFFFF")
    _text(p, QRect(1580, 1001, 280, 66), "倍速      高清      字幕      设置", 17, "#E5E9EF")
    target = QRect(1859, 1018, 32, 32)
    p.setPen(QPen(QColor("#FFFFFF"), 2.5))
    for dx in (-1, 1):
        for dy in (-1, 1):
            corner = target.center() + QPoint(10 * dx, 10 * dy)
            p.drawLine(corner, corner - QPoint(7 * dx, 0))
            p.drawLine(corner, corner - QPoint(0, 7 * dy))
    return "点击视频播放器的全屏按钮。", target


def _wide(p):
    p.fillRect(0, 0, 3440, 1440, QColor("#E9EEF6"))
    _text(p, QRect(60, 20, 1200, 95), "内容工作台   /   选题看板", 32)
    sections = ("收集", "策划", "撰写", "插图", "审核", "待发布", "归档")
    topics = ("春季", "夏季", "秋季", "冬季", "节日", "周年")
    for col, section in enumerate(sections):
        x = 58 + col * 478
        _text(p, QRect(x, 137, 400, 55), section, 24)
        for row in range(6):
            y = 222 + row * 193
            _box(p, QRect(x, y, 450, 168), "#FFFFFF", 12)
            topic = topics[(row + col) % len(topics)]
            _text(p, QRect(x + 25, y + 10, 320, 58), topic + "专题", 22)
            _text(p, QRect(x + 25, y + 92, 320, 54), f"内容组   ·   {row + 1} 项", 18, "#79869A")
            button = QRect(x + 386, y + 21, 40, 36)
            _box(p, button, "#EDF1F7", 8)
            _text(p, button, "•••", 16, "#46536B", center=True)
            if section == "待发布" and topic == "夏季":
                target = button
    return "点击「待发布」列中「夏季专题」卡片的三点菜单。", target


def _browser_tab(p):
    p.fillRect(0, 0, 1920, 1080, QColor("#F4F6FA"))
    p.fillRect(0, 0, 1920, 42, QColor("#D9DFE9"))
    tabs = ("工作台概览", "季度预算表", "接口文档 v2", "构建流水线", "客户反馈汇总", "团队日历")
    for i, title in enumerate(tabs):
        tx = 14 + i * 218
        active = title == "构建流水线"
        _box(p, QRect(tx, 7, 212, 35), "#FFFFFF" if active else "#C8D0DE", 8)
        _box(p, QRect(tx + 12, 16, 14, 14), "#3B78E7" if active else "#7C8AA1", 4)
        _text(p, QRect(tx + 34, 7, 142, 34), title, 14, "#1E2634" if active else "#3C485C")
        close_rect = QRect(tx + 184, 15, 18, 18)
        _cross(p, close_rect, "#4D596E", span=4, width=1.7)
        if title == "接口文档 v2":
            target = close_rect
    p.fillRect(0, 42, 1920, 46, QColor("#FFFFFF"))
    for i, nav in enumerate(("←", "→", "⌂")):
        _text(p, QRect(16 + i * 34, 49, 28, 30), nav, 18, "#4A5568", center=True)
    _box(p, QRect(132, 49, 1560, 32), "#EFF2F7", 16)
    _text(p, QRect(156, 49, 980, 32), "https://ci.internal.example/pipelines/release-064", 14)
    for row in range(6):
        y = 128 + row * 144
        _box(p, QRect(56, y, 1808, 122), "#FFFFFF", 10, border="#E2E7F0")
        _text(p, QRect(88, y + 18, 420, 36), f"构建阶段 #{row + 1} · 自动化验证套件", 18)
        _text(p, QRect(88, y + 62, 680, 32), "状态：已通过   ·   耗时 42s   ·   产物已归档", 14, "#667388")
    return "点击「接口文档 v2」标签页右侧的关闭（×）图标。", target


def _omnibox_icon(p):
    p.fillRect(0, 0, 1920, 1080, QColor("#F8FAFC"))
    p.fillRect(0, 0, 1920, 40, QColor("#DEE3EC"))
    for i, title in enumerate(("开发者指南", "视觉定位规范", "评测看板")):
        _box(p, QRect(14 + i * 210, 6, 202, 34), "#FFFFFF" if i == 1 else "#CFD6E2", 8)
        _text(p, QRect(28 + i * 210, 6, 156, 34), title, 14)
    p.fillRect(0, 40, 1920, 48, QColor("#FFFFFF"))
    p.fillRect(0, 87, 1920, 1, QColor("#E2E8F0"))
    for i, nav in enumerate(("←", "→", "⌂")):
        _text(p, QRect(16 + i * 36, 50, 28, 28), nav, 18, "#475569", center=True)
    _box(p, QRect(138, 47, 1528, 34), "#F1F4F9", 17)
    _text(p, QRect(166, 47, 900, 34), "https://docs.example.org/vision/coordinate-grounding", 14)
    _text(p, QRect(1548, 53, 24, 22), "译", 13, "#526075", center=True)
    _text(p, QRect(1588, 53, 24, 22), "⊕", 16, "#526075", center=True)
    target = QRect(1628, 53, 22, 22)
    _star(p, target, "#4B586E", outer=8.0, inner=3.6, width=1.7)
    for i, ext in enumerate(("⊞", "↓", "☰")):
        _text(p, QRect(1688 + i * 40, 50, 28, 28), ext, 16, "#475569", center=True)
    p.fillRect(0, 88, 280, 992, QColor("#F1F5F9"))
    for i, item in enumerate(("概述", "千分比坐标系", "双层网格规范", "局部中心校准", "离线与实测指标")):
        _text(p, QRect(32, 122 + i * 48, 220, 36), item, 15, "#1E293B" if i == 2 else "#475569")
    _text(p, QRect(348, 128, 920, 56), "双层坐标网格与局部微调规范", 30, "#0F172A")
    _box(p, QRect(348, 212, 1460, 260), "#0F172A", 10)
    _text(p, QRect(380, 240, 1200, 36), "point = (round(cx * 1000 / (w - 1)), round(cy * 1000 / (h - 1)))", 17, "#93C5FD")
    return "点击浏览器地址栏内右侧的五角星收藏图标。", target


def _dark_ide(p):
    p.fillRect(0, 0, 1920, 1080, QColor("#1E1E1E"))
    p.fillRect(0, 0, 48, 1056, QColor("#181818"))
    p.fillRect(48, 0, 262, 1056, QColor("#252526"))
    p.fillRect(310, 0, 1610, 38, QColor("#252526"))
    for i, tab in enumerate(("targeting.py", "workflow.py", "desktop.py", "test_targeting.py")):
        tx = 310 + i * 176
        _box(p, QRect(tx, 0, 174, 38), "#1E1E1E" if i == 0 else "#2D2D2D", 0)
        _text(p, QRect(tx + 16, 0, 130, 38), tab, 14, "#FFFFFF" if i == 0 else "#969696")
    for i, node in enumerate(("skydive", "  agent.py", "  desktop.py", "  targeting.py", "  workflow.py", "tests", "  test_targeting.py")):
        _text(p, QRect(66, 48 + i * 30, 220, 26), node, 14, "#CCCCCC")
    code_lines = (
        "def button_center(jpeg: bytes, point: tuple[int, int]) -> tuple[int, int]:",
        "    if not jpeg.startswith(b'\\xff\\xd8'):",
        "        return point",
        "    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)",
        "    if image is None or image.shape[1] < _MIN_WIDTH:",
        "        return point",
        "    height, width = image.shape[:2]",
        "    x, y = position(point[0], width), position(point[1], height)",
        "    return _refine_local_control(image, x, y, point)",
    )
    for i, line in enumerate(code_lines):
        _text(p, QRect(326, 62 + i * 28, 44, 24), f"{i + 127}", 14, "#6E7681")
        _text(p, QRect(386, 62 + i * 28, 1100, 24), line, 15, "#D4D4D4")
    # Floating dark-mode Find bar with low-contrast toggle buttons spaced 4 px apart
    _box(p, QRect(1264, 52, 608, 42), "#252526", 6, border="#3C3C3C")
    _box(p, QRect(1276, 59, 362, 28), "#313338", 4, border="#454952")
    _text(p, QRect(1288, 59, 240, 28), "button_center", 14, "#E2E8F0")
    for i, badge in enumerate(("Aa", "ab", ".*")):
        btn = QRect(1556 + i * 26, 62, 22, 22)
        _box(p, btn, "#2B2F38", 4, border="#484E5C")
        _text(p, btn, badge, 12, "#D4DAE4", center=True)
        if badge == "Aa":
            target = btn
    _text(p, QRect(1652, 59, 64, 28), "1 / 4", 13, "#9DA5B4")
    for i, sym in enumerate(("↑", "↓", "≡")):
        _text(p, QRect(1724 + i * 32, 61, 24, 24), sym, 15, "#C5CBD6", center=True)
    _cross(p, QRect(1826, 62, 22, 22), "#C5CBD6", span=4, width=1.6)
    p.fillRect(310, 720, 1610, 336, QColor("#181818"))
    _text(p, QRect(334, 728, 520, 28), "问题      输出      调试控制台      终端", 13, "#CCCCCC")
    _text(p, QRect(334, 772, 920, 26), "PS E:\\project> python -m unittest tests.test_targeting", 14, "#7EE787")
    p.fillRect(0, 1056, 1920, 24, QColor("#007ACC"))
    return "点击代码编辑器右上查找栏中的「Aa」区分大小写按钮。", target


def _dark_chat(p):
    p.fillRect(0, 0, 1920, 1080, QColor("#171A21"))
    p.fillRect(0, 0, 310, 1080, QColor("#12141A"))
    for i, room in enumerate(("架构评审群", "发布值班室", "压测播报助手", "视觉定位组", "桌面客户端")):
        if i == 2:
            _box(p, QRect(14, 78 + i * 62, 282, 50), "#232834", 8)
        _text(p, QRect(32, 78 + i * 62, 240, 50), room, 16, "#E5E9F0" if i == 2 else "#8F99AC")
    _text(p, QRect(352, 22, 460, 44), "压测播报助手", 20, "#EEF2F8")
    p.fillRect(310, 78, 1610, 1, QColor("#242936"))
    # First exchange
    _box(p, QRect(360, 118, 760, 92), "#202531", 10)
    _text(p, QRect(384, 134, 710, 60), "第一轮基线采样已归档：平均响应 142ms，峰值连接数 512。", 16, "#D8DEE9")
    for i, act in enumerate(("复制", "重试", "引用", "收藏")):
        btn = QRect(366 + i * 54, 218, 46, 22)
        _box(p, btn, "#232834", 5, border="#31384A")
        _text(p, btn, act, 12, "#9AA5B8", center=True)
    # User prompt
    _box(p, QRect(1290, 290, 540, 66), "#2753A8", 10)
    _text(p, QRect(1314, 305, 496, 36), "把开启连接复用后的第二轮压测对比发出来。", 16, "#F8FAFC")
    # Second reply right in the dead center of the 1920x1080 screen
    _box(p, QRect(360, 412, 820, 108), "#202531", 10)
    _text(p, QRect(384, 430, 770, 34), "第二轮压测完成：P95 延迟从 142ms 降至 68ms，错误率 0.02%。", 16, "#E5E9F0")
    _text(p, QRect(384, 468, 770, 32), "吞吐提升 2.1 倍，无超时重传。", 15, "#A8B3C7")
    for i, act in enumerate(("复制", "重试", "引用", "收藏")):
        btn = QRect(366 + i * 54, 530, 46, 22)
        _box(p, btn, "#232834", 5, border="#31384A")
        _text(p, btn, act, 12, "#A6B1C4", center=True)
        if act == "复制":
            target = btn
    # Composer at bottom
    _box(p, QRect(360, 888, 1480, 142), "#202531", 12, border="#2E3546")
    _text(p, QRect(388, 906, 620, 36), "输入消息或指令…", 15, "#6C7689")
    _box(p, QRect(1766, 982, 54, 32), "#366EE2", 8)
    _text(p, QRect(1766, 982, 54, 32), "发送", 14, "#FFFFFF", center=True)
    return "点击第二轮压测结果回复下方的「复制」小按钮。", target


def _dialog_close(p):
    p.fillRect(0, 0, 1920, 1080, QColor("#EEF2F7"))
    # Background spreadsheet grid
    p.fillRect(0, 0, 1920, 54, QColor("#213047"))
    _text(p, QRect(32, 8, 520, 38), "季度经营数据总表.xlsx", 18, "#F1F5F9")
    for r in range(20):
        y = 66 + r * 48
        p.fillRect(24, y, 1872, 46, QColor("#FFFFFF" if r % 2 == 0 else "#F7F9FC"))
        for c in range(7):
            _text(p, QRect(44 + c * 260, y, 220, 46), f"R{r + 1:02}-C{c + 1}   12,480", 14, "#64748B")
    # Dim backdrop + centered floating modal dialog
    p.fillRect(0, 0, 1920, 1080, QColor(18, 24, 36, 110))
    dialog = QRect(610, 272, 700, 516)
    _box(p, dialog, "#FFFFFF", 14, border="#CBD5E1")
    _text(p, QRect(646, 290, 460, 38), "批量导出与权限核验", 21, "#0F172A")
    target = QRect(1268, 298, 20, 20)
    _cross(p, target, "#526075", span=5, width=1.9)
    p.fillRect(610, 344, 700, 1, QColor("#E2E8F0"))
    options = ("导出筛选后的可见行", "附带字段校验摘要", "压缩为加密归档包", "完成后打开输出目录")
    for i, opt in enumerate(options):
        oy = 378 + i * 68
        _box(p, QRect(650, oy + 8, 18, 18), "#3B82F6" if i < 2 else "#FFFFFF", 4, border="#94A3B8")
        _text(p, QRect(682, oy, 520, 34), opt, 16, "#1E293B")
    _box(p, QRect(1062, 722, 96, 38), "#F1F5F9", 8, border="#CBD5E1")
    _text(p, QRect(1062, 722, 96, 38), "取消", 15, "#334155", center=True)
    _box(p, QRect(1174, 722, 108, 38), "#2563EB", 8)
    _text(p, QRect(1174, 722, 108, 38), "开始导出", 15, "#FFFFFF", center=True)
    return "点击居中弹窗「批量导出与权限核验」右上角的关闭（×）图标。", target


def _dense_settings(p):
    p.fillRect(0, 0, 2560, 1440, QColor("#EEF2F8"))
    p.fillRect(0, 0, 2560, 74, QColor("#1B2538"))
    _text(p, QRect(48, 12, 780, 50), "音视频工作站  /  高级链路参数", 24, "#F8FAFC")
    left_rows = (
        "硬件解码加速",
        "色彩空间映射",
        "动态帧率同步",
        "丢帧自动补偿",
        "副屏预览镜像",
        "边缘锐化滤波",
        "高动态范围色调",
        "窗口捕获排除指针",
        "低带宽自适应码率",
        "关键帧间隔锁定",
        "画面静止降频",
        "本地录制缓存",
    )
    right_rows = (
        "回声消除滤波",
        "键盘敲击声抑制",
        "自动增益控制",
        "静音检测门限",
        "双声道自动混音",
        "采样率锁定 48kHz",
        "耳返低延迟监听",
        "断线自动重连",
        "外设热插拔切换",
        "后台持续热麦",
        "语音活动包络指示",
        "峰值削波保护",
    )
    for col, (title, rows) in enumerate((("视频与采集参数", left_rows), ("音频与语音链路", right_rows))):
        cx = 68 + col * 1236
        _box(p, QRect(cx, 112, 1188, 1268), "#FFFFFF", 16, border="#DCE3EE")
        _text(p, QRect(cx + 38, 134, 620, 48), title, 23, "#0F172A")
        for i, label in enumerate(rows):
            ry = 208 + i * 94
            p.fillRect(cx + 34, ry, 1120, 1, QColor("#EDF1F7"))
            _text(p, QRect(cx + 38, ry + 18, 560, 56), label, 19, "#1E293B")
            reset_btn = QRect(cx + 984, ry + 34, 52, 24)
            _box(p, reset_btn, "#F1F5F9", 6, border="#CBD5E1")
            _text(p, reset_btn, "默认", 13, "#475569", center=True)
            toggle = QRect(cx + 1064, ry + 36, 38, 20)
            on = (i + col) % 2 == 0 and label != "自动增益控制"
            _box(p, toggle, "#2563EB" if on else "#94A3B8", 10)
            _box(p, QRect(toggle.x() + (20 if on else 2), toggle.y() + 2, 16, 16), "#FFFFFF", 8)
            if col == 1 and label == "自动增益控制":
                target = toggle
    return "点击右侧「音频与语音链路」中「自动增益控制」对应的开关。", target


def cases() -> Iterator[tuple[str, str, QImage, QRect]]:
    """Each rectangle is the hit area at the original resolution, before any rescaling."""
    _ensure_fonts()
    for name, width, height, render in (
        ("taskbar", 1920, 1080, _taskbar),
        ("list", 1440, 900, _list),
        ("settings", 1536, 864, _settings),
        ("toolbar", 1600, 900, _toolbar),
        ("player", 1920, 1080, _player),
        ("ultrawide", 3440, 1440, _wide),
        ("browser_tab", 1920, 1080, _browser_tab),
        ("omnibox_icon", 1920, 1080, _omnibox_icon),
        ("dark_ide", 1920, 1080, _dark_ide),
        ("dark_chat", 1920, 1080, _dark_chat),
        ("dialog_close", 1920, 1080, _dialog_close),
        ("dense_settings", 2560, 1440, _dense_settings),
    ):
        image = QImage(width, height, QImage.Format.Format_RGB32)
        with QPainter(image) as p:
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
            )
            request, target = render(p)
        yield name, request, image, target
