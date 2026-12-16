"""Local screenshot commands. Native pixels stay on the device."""

import asyncio
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from unicodedata import normalize

from PySide6.QtCore import QBuffer, QIODevice, QStandardPaths
from PySide6.QtGui import QGuiApplication, QImage, QScreen

from .preferences import KEY_PATTERN

_SCREENS = {
    "current": "当前屏幕",
    "primary": "主屏",
    "secondary": "副屏",
    "left": "最左屏",
    "right": "最右屏",
}
_FOLDERS = {
    "pictures": (QStandardPaths.PicturesLocation, "图片 / Open Skydive"),
    "desktop": (QStandardPaths.DesktopLocation, "桌面"),
    "downloads": (QStandardPaths.DownloadLocation, "下载"),
}


def _safe_stem(value: str) -> str:
    if not value:
        return ""
    # A name may never select a directory, drive, share or NTFS stream.
    name = normalize("NFKC", value).strip()
    if "/" in name or "\\" in name or re.match(r"^[a-zA-Z]:", name):
        raise ValueError("截图文件名不能包含路径")
    name = re.sub(r"\.png$", "", name, flags=re.IGNORECASE)
    name = re.sub(r'[<>:"|?*]', "_", name)[:58].strip(" .")
    if not name:
        raise ValueError("截图文件名不能为空")
    base = name.partition(".")[0].rstrip()
    if re.fullmatch(r"con|aux|prn|nul|com[0-9]|lpt[0-9]|conin\$|conout\$", base, re.IGNORECASE):
        name = "_" + name
    return name


@dataclass(frozen=True)
class ScreenshotRequest:
    target: str = "screen"
    selector: str = "current"
    destination: str = "clipboard"
    folder: str = "pictures"
    filename: str = ""

    def __post_init__(self):
        for value in (self.target, self.selector, self.destination, self.folder, self.filename):
            if (
                not isinstance(value, str)
                or len(value) > 256
                or (value and not value.isprintable())
                or KEY_PATTERN.search(value)
            ):
                raise ValueError("截图参数无效")
        selector = self.selector.strip()
        if self.target not in ("screen", "window") or not selector:
            raise ValueError("截图目标无效")
        if self.destination not in ("clipboard", "file", "both") or self.folder not in _FOLDERS:
            raise ValueError("截图保存位置无效")
        keywords = _SCREENS if self.target == "screen" else ("current",)
        if selector.casefold() in keywords:
            selector = selector.casefold()
        if (
            self.target == "screen"
            and re.fullmatch(r"[+-]?\d+", selector)
            and not re.fullmatch(r"[1-9][0-9]*", selector)
        ):
            raise ValueError("屏幕编号从 1 开始")
        object.__setattr__(self, "selector", selector)
        object.__setattr__(self, "filename", _safe_stem(self.filename))

    @classmethod
    def parse(cls, data: dict) -> "ScreenshotRequest":
        """Validate the flat screenshot tool arguments before showing the preview."""
        fields = {"target", "selector", "destination", "folder", "filename"}
        if not isinstance(data, dict) or data.keys() - fields - {"action", "message"}:
            raise ValueError("截图参数无效")
        args = {name: data[name] for name in fields if name in data}
        if args.get("target", "screen") == "screen" and type(args.get("selector")) is int:
            args["selector"] = str(args["selector"])
        if "folder" in args or args.get("filename"):
            args.setdefault("destination", "file")
        return cls(**args)

    @property
    def preview(self) -> str:
        if self.target == "window":
            subject = "当前窗口" if self.selector == "current" else f"窗口「{self.selector}」"
        elif self.selector.isdecimal():
            subject = f"第 {self.selector} 块屏幕"
        else:
            subject = _SCREENS.get(self.selector, f"屏幕「{self.selector}」")
        actions = []
        if self.destination != "clipboard":
            folder = _FOLDERS[self.folder][1]
            name = f" / {self.filename}.png" if self.filename else ""
            actions.append(f"保存到{folder}{name}")
        if self.destination != "file":
            actions.append("复制到剪贴板")
        return f"截取{subject} · " + "并".join(actions)


_DIRECTIONS = {
    "": "current",
    "当前": "current",
    "这个": "current",
    "这块": "current",
    "全": "current",
    "主": "primary",
    "副": "secondary",
    "左": "left",
    "左边": "left",
    "左侧": "left",
    "最左": "left",
    "右": "right",
    "右边": "right",
    "右侧": "right",
    "最右": "right",
}
_ORDINALS = {"first": "1", "second": "2", "third": "3"}
_LOCATIONS = {"桌面": "desktop", "下载": "downloads", "图片": "pictures"}
_OUTPUT = re.compile(
    r"(?:\s*[,、]?\s*(?:并且|并|再|然后|和|同时|以及|and\s+)?)\s*"
    r"(?:(?P<copy>(?:复制|拷贝|放|存|保存)?(?:一份)?(?:到|至|进|入)?剪[贴切]板"
    r"|copy(?: it)? to (?:the )?clipboard)"
    r"|(?:另存|保存|存储|存|放)?(?:一份)?(?:到|至|在|入)"
    r"(?P<folder>桌面|下载|图片|本地)(?:文件夹|目录)?"
    r"|(?:另存|保存|存储|存)(?:一份)?(?:为?(?:PNG|文件|图片))?"
    r"|save(?: it)?(?: to (?:the )?(?P<location>desktop|downloads|pictures))?)$",
    re.IGNORECASE,
)


def _subject(text: str, allow_name: bool) -> tuple[str, str] | None:
    if not text or text in ("桌面", "当前桌面", "整个桌面"):
        return "screen", "current"
    if match := re.fullmatch(r"(?:屏幕|显示器)([1-9]\d*)", text):
        return "screen", match[1]
    match = re.fullmatch(r"(.*?)(?:的)?(显示屏|屏幕|显示器|屏|窗口)", text)
    if match:
        label, kind = match.groups()
        label = label.strip()
        quoted = label.startswith(('"', "“", "「", "《"))
        label = label.strip('"“”「」《》')
        named = allow_name or quoted or label.isascii()
        if kind == "窗口":
            if label in ("", "当前", "活动", "当前活动", "前台", "这个"):
                return "window", "current"
            return ("window", label) if named else None
        if label in _DIRECTIONS:
            return "screen", _DIRECTIONS[label]
        index = re.fullmatch(r"第?([一二三四五六七八九十两]|\d+)[号块个台]?", label)
        if index:
            value = index[1].replace("两", "二")
            if not value.isdecimal():
                value = str("一二三四五六七八九十".index(value) + 1)
            return "screen", value
        return ("screen", label) if named else None
    words = text.casefold().removeprefix("the ")
    if words in ("window", "current window", "active window"):
        return "window", "current"
    match = re.fullmatch(r"(?:(\w+) )?(?:monitor|screen|display)(?: (\d+))?", words)
    if match and not (match[1] and match[2]):
        selector = match[1] or match[2] or "current"
        if selector in _SCREENS or selector in _ORDINALS or selector.isdecimal():
            return "screen", _ORDINALS.get(selector, selector)
    return None


def requests_capture(text: str) -> bool:
    """Never let a page alone authorize a planner-requested image export."""
    words = normalize("NFKC", text).casefold()
    if re.search(
        r"已有|昨天|这张|如何|怎么|分析.*截图|看看.*截图|截图.{0,4}(?:看看|判断|识别|分析)|what is|explain",
        words,
    ):
        return False
    if re.search(
        r"不(?:要|用|需|想|允许)|(?:别|勿|禁止|取消|停止|怎么|如何|怎样|教我|解释|讨论|分析已有)"
        r".{0,12}(?:截|保存)|\b(?:never|don['’]t|do not|how to|explain|without)\b",
        words,
    ):
        return False
    return bool(
        re.search(
            r"截.{0,16}(?:图|屏|取|窗口|桌面)|保存.{0,8}画面|screen ?shot|capture.{0,16}(?:window|screen|display)",
            words,
        )
    )


_CONVERSATIONAL = re.compile(
    r"^(?:(?:sky[\s-]*dive|斯凯戴夫|斯凯代夫|嘿+|嗨+|你好[呀啊]?|您好|哈[啰喽罗]|"
    r"诶+|哎(?:呀|哟)?|唉+|呃+|嗯+|噢+|哦+|喔+|喂+|"
    r"那个(?:[,，。.!！:：、\s]+|(?=请|麻烦|帮|给|把|将|对|截))|"
    r"(?:hey|hi|hello|okay|ok|um+|uh+)\b)[\s,，。.!！:：、;；…~]*)+",
    re.IGNORECASE,
)


def local_request(text: str) -> ScreenshotRequest | None:
    """Recognise a complete, unambiguous command, never a fragment of a conversation."""
    if not isinstance(text, str) or not text or len(text) > 512:
        return None
    words = normalize("NFKC", text).strip(" \t。.,!").strip()
    words = _CONVERSATIONAL.sub("", words).strip(" \t。.,!").strip()
    if "截" not in words and "screenshot" not in words.casefold():
        return None
    words = " ".join(words.split())
    if re.search(r"[?吗呢不别没勿]|如何|怎样|怎么|能否|可以|取消|停止|如果|是否|什么", words):
        return None
    words = words.removesuffix("吧")
    words = re.sub(r"\s+(?=[\u4e00-\u9fff,])|(?<=[\u4e00-\u9fff,])\s+", "", words)
    allow_name = words.startswith(("截", "请", "帮我", "给我", "把", "将", "对", "麻烦"))
    words = re.sub(
        r"^(?:请问(?:一下)?[,，]?|请你?|麻烦你?[,，]?|please )?(?:现在)?(?:帮我|给我|帮忙)?(?:把|将|对)?",
        "",
        words,
        flags=re.IGNORECASE,
    )
    filename = ""
    name = re.search(r",?(?:命名为|文件名为|取名为)[“「\x22]?([\w .-]{1,64})[”」\x22]?$", words)
    if name:
        filename = name[1]
        words = words[: name.start()]
    copy = save = False
    folder = "pictures"
    while delivery := _OUTPUT.search(words):
        if delivery["copy"]:
            if copy:
                return None
            copy = True
        else:
            if save:
                return None
            save = True
            folder = _LOCATIONS.get(delivery["folder"], delivery["location"] or "pictures").lower()
        words = words[: delivery.start()].strip()

    # Keep the capture verb mandatory. A request about an existing image is unrelated.
    phrase = re.fullmatch(r"(.*?)截(?:一下|一张|个|张|次)?[图屏](?:一下)?", words)
    if phrase:
        subject = re.sub(r"^截取?(?:下|一下|一张|张|个)?", "", phrase[1])
        subject = subject.removesuffix("的屏幕").removesuffix("的")
    elif phrase := re.fullmatch(r"截取?(?:下|一下|一张|张|个|图|屏)?(.+?)(?:的图)?", words):
        subject = phrase[1]
    else:
        phrase = re.fullmatch(
            r"(?:take (?:a )?screenshot|screenshot)(?: (?:of )?(.+))?", words, re.IGNORECASE
        )
        if not phrase:
            return None
        subject = phrase[1] or ""
    if re.search(r"[,。!]|然后|并且|分析|看看|解释|查看|识别|讨论|介绍|教我", subject):
        return None
    result = _subject(subject, allow_name)
    if result is None:
        return None
    save = save or bool(filename)
    destination = ("both" if copy else "file") if save else "clipboard"
    try:
        return ScreenshotRequest(*result, destination, folder, filename)
    except ValueError:
        return None


def resolve_screen(selector: str, current: QScreen | None) -> QScreen:
    from .agent import UserError

    screens = QGuiApplication.screens()
    primary = QGuiApplication.primaryScreen()
    if selector in ("current", "primary"):
        monitor = current if selector == "current" else primary
        if monitor not in screens:
            raise UserError("目标显示器已断开")
        return monitor
    if selector.isdecimal():
        number = int(selector)
        if not 1 <= number <= len(screens):
            raise UserError(f"屏幕编号超出范围，当前共有 {len(screens)} 块屏幕")
        return screens[number - 1]
    if selector == "secondary":
        matches = [monitor for monitor in screens if monitor != primary]
    elif selector in ("left", "right"):
        positions = [monitor.geometry().center().x() for monitor in screens]
        if len(set(positions)) < 2:
            raise UserError("无法区分左右屏，请指定屏幕编号")
        edge = min(positions) if selector == "left" else max(positions)
        matches = [monitor for monitor, x in zip(screens, positions) if x == edge]
    else:
        query = normalize("NFKC", selector).casefold()
        names = [(monitor, normalize("NFKC", monitor.name()).casefold()) for monitor in screens]
        matches = [monitor for monitor, name in names if query == name]
        if not matches:
            matches = [monitor for monitor, name in names if query in name]
    if len(matches) != 1:
        raise UserError("找不到唯一显示器，请指定屏幕编号")
    return matches[0]


async def _window_image(selector, focus, window):
    from . import desktop, window_target, windows
    from .agent import UserError

    if sys.platform != "win32":
        raise UserError("后台窗口截图目前仅支持 Windows，请指定屏幕")
    if selector != "current":
        focus = windows.find_window(selector).handle
        window = None
    if window is None:
        if not focus:
            raise UserError("未找到要截取的窗口")
        window = window_target.bind(focus, desktop.PointerState())
    return (await window.capture()).image


def _encode(image: QImage) -> bytes:
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
        raise OSError("PNG encoding failed")
    return bytes(buffer.data())


def _save(request: ScreenshotRequest, png: bytes) -> Path:
    location = QStandardPaths.writableLocation(_FOLDERS[request.folder][0])
    if not location or not Path(location).is_absolute():
        raise OSError("Missing system folder")
    folder = Path(location)
    if request.folder == "pictures":
        folder = folder / "Open Skydive"
        if folder.resolve() != Path(location).resolve() / folder.name:
            raise OSError("Unexpected screenshot folder")
    folder.mkdir(exist_ok=True, parents=True)
    stem = request.filename or datetime.now().strftime("Screenshot %Y-%m-%d %H-%M-%S")
    for index in range(1, 1001):
        suffix = "" if index == 1 else f" ({index})"
        path = folder / f"{stem}{suffix}.png"
        try:
            stream = path.open("xb")
        except FileExistsError:
            continue
        try:
            with stream:
                stream.write(png)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path
    raise OSError("No available name")


def _copy(image: QImage):
    clipboard = QGuiApplication.clipboard()
    if clipboard is None:
        raise RuntimeError("No clipboard")
    clipboard.setImage(image)
    # Qt's Windows backend can log an OLE error without raising. Its ownership
    # check verifies the new data object without reading clipboard contents.
    if sys.platform == "win32" and not clipboard.ownsClipboard():
        raise RuntimeError("Clipboard unavailable")


async def take(request: ScreenshotRequest, *, screen, focus, hide=None, window=None) -> str:
    """Hide transient UI and capture at native resolution, without sending a frame."""
    from . import desktop
    from .agent import UserError

    try:
        if hide is not None:
            hide()
            await asyncio.sleep(0.06)  # Let the compositor retire overlays before reading pixels.
        if request.target == "window":
            image = await _window_image(request.selector, focus, window)
        else:
            image = desktop.capture(resolve_screen(request.selector, screen)).image
        if image.isNull():
            raise UserError("截图为空，请检查系统录屏权限")
    except (OSError, RuntimeError, MemoryError):
        raise UserError("无法截取指定画面，请检查目标和系统权限") from None

    # Cancellation during expensive PNG encoding cannot write a file or the clipboard.
    path = None
    try:
        png = None
        if request.destination != "clipboard":
            png = await asyncio.to_thread(_encode, image)
        await asyncio.sleep(0)
        if png is not None:
            path = _save(request, png)
    except (OSError, RuntimeError, MemoryError):
        raise UserError("截图保存失败，请检查目录权限和可用空间") from None
    if request.destination != "file":
        try:
            _copy(image)
        except (OSError, RuntimeError, MemoryError):
            saved = f"已保存到 {path}，" if path else ""
            raise UserError(f"{saved}无法复制到剪贴板") from None
    if path is None:
        return "截图已复制到剪贴板"
    copied = "，并已复制到剪贴板" if request.destination == "both" else ""
    return f"截图已保存到 {path}{copied}"
