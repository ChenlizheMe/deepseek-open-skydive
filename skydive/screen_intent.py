"""Only explicit monitor selection and requests to move the physical cursor."""

import re
from unicodedata import normalize

_NAMES = {
    "主": "primary",
    "副": "secondary",
    "左": "left",
    "右": "right",
    "main": "primary",
    "first": "1",
    "second": "2",
    "third": "3",
}
_NUMBER = r"([0-9]+|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
_DISPLAY = re.compile(
    r"([主副左右])(?:边|侧)?的?(?:那|这)?[块个台]?(?:显示器|显示屏|屏)"
    rf"|第?{_NUMBER}[号块个台]?(?:显示器|显示屏|屏)"
    rf"|第{_NUMBER}块(?=$|[,.?!。])|(?:屏幕|显示器)([0-9]+)"
    r"|\b(main|primary|secondary|left|right|first|second|third)(?:-hand)? (?:monitor|screen|display)\b"
    r"|\b(?:monitor|screen|display) #?([0-9]+)\b"
)
_MOVE = re.compile(
    r"(?:移动|挪|动|接管|控制|操作)(?:一下)?(?:我的|系统|真实的?)?(?:鼠标|光标)"
    r"|(?:鼠标(?:指针|光标)?|系统指针|光标)(?:移|挪|滑|动|停在|放到|悬停|指向|对准)"
    r"|(?:系统|真实|我的)鼠标.{0,5}(?:点|按|操作)"
    r"|\b(?:move|place|hover|point) (?:the |my )?(?:system |real )?(?:mouse|cursor|pointer)\b"
)
_NO_MOVE = re.compile(
    r"(?:不要?|别(?!的|人)|勿|禁止|取消|停止|黑色|助手|虚拟)[^,.。!?]{0,10}(?:鼠标|光标|指针|箭头)"
    r"|skydive\s*的?\s*(?:鼠标|光标|指针|箭头)"
    r"|(?:鼠标|光标)(?:不|别)动|(?:输入|文本|插入)光标|光标.{0,8}(?:行首|行尾|下一行)"
    r"|鼠标移动(?:事件|速度)|怎么|如何"
    r"|\b(?:don't|do not|never|how to|how do i|virtual|black|assistant|skydive) .{0,20}(?:mouse|pointer|cursor)\b"
)


def _words(text: str) -> str:
    words = normalize("NFKC", text).casefold().replace("’", "'").strip()
    return re.sub(r"(?<=[一-鿿0-9])\s+(?=[一-鿿0-9])", "", words)


def _selector(match: re.Match) -> str:
    label = next(value for value in match.groups() if value).replace("两", "二")
    if label.isascii() or label in _NAMES:
        return _NAMES.get(label, label)
    digits = "零一二三四五六七八九"
    tens, sep, units = label.partition("十")
    return str(10 * digits.index(tens or "一") + digits.index(units) if sep else digits.index(tens))


def select_display(text: str) -> str | None:
    """Return a single named or numbered monitor. The caller owns the default display."""
    screens = {_selector(match) for match in _DISPLAY.finditer(_words(text))}
    if len(screens) != 1:
        return None
    target = screens.pop()
    return None if target.startswith("0") else target


def wants_pointer(text: str) -> bool:
    """A click or a request for the assistant's drawn pointer does not authorize cursor motion."""
    words = _words(text)
    return bool(_MOVE.search(words) and not _NO_MOVE.search(words))
