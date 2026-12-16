"""A small Python subset: validate every statement before dispatching the first call."""

import ast
import asyncio
import math
import re
from dataclasses import dataclass
from string import ascii_lowercase, digits
from time import monotonic

from .control import Pace
from .preferences import KEY_PATTERN

MAX_SECONDS = 300
MAX_TEXT = 64
DESKTOP_MAX_TEXT = 500
BUTTONS = {"left", "middle", "right"}
NAVIGATION_KEYS = frozenset({"up", "down", "left", "right", "home", "end", "pageup", "pagedown"})
ALPHANUMERIC_KEYS = frozenset(ascii_lowercase + digits)
KEYS = NAVIGATION_KEYS | ALPHANUMERIC_KEYS | {"space", "tab"}
DESKTOP_KEYS = KEYS | {
    "enter",
    "esc",
    "backspace",
    "delete",
    "insert",
    "caps_lock",
    "num_lock",
    "scroll_lock",
    "menu",
    "pause",
    "print_screen",
    "media_play_pause",
    "media_volume_mute",
    "media_volume_down",
    "media_volume_up",
    "media_previous",
    "media_next",
}
MODIFIERS = {
    mod + suffix for mod in ("ctrl", "alt", "shift", "cmd") for suffix in ("", "_l", "_r")
} | {"alt_gr"}
_ALIASES = {
    "control": "ctrl",
    "command": "cmd",
    "option": "alt",
    "win": "cmd",
    "windows": "cmd",
    "super": "cmd",
    "escape": "esc",
    "return": "enter",
    "del": "delete",
    "page_down": "pagedown",
    "page_up": "pageup",
    "capslock": "caps_lock",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "plus": "+",
    "minus": "-",
    "printscreen": "print_screen",
    "spacebar": "space",
}


class ScriptError(ValueError):
    pass


def key_parts(value):
    if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value) <= 80:
        raise ScriptError("按键应为单键或以 + 连接的组合键")
    value = value.strip().lower()
    if value == "+" or value.endswith("++"):
        value = value[:-1] + "plus"
    parts = [part.strip() for part in value.split("+")]
    *mods, key = [_ALIASES.get(part, part) for part in parts]
    valid = (
        len(key) == 1
        or key in DESKTOP_KEYS
        or key in MODIFIERS
        or re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])|numpad[0-9]", key)
        or (re.fullmatch(r"vk_[0-9]{1,3}", key) and 1 <= int(key[3:]) <= 254)
    )
    if (
        not valid
        or len(mods) > 4
        or len(set(mods)) != len(mods)
        or not set(mods) <= MODIFIERS
        or key in mods
    ):
        raise ScriptError("未知按键，请用按键名、组合键或 Windows 虚拟键 vk_1~vk_254")
    return mods, key


def desktop_key(value):
    mods, key = key_parts(value)
    return "+".join([*mods, key])


def integer(lo, hi):
    return lambda v: type(v) is int and lo <= v <= hi


def delay(v):
    return type(v) in (float, int) and math.isfinite(v) and 0.02 <= v <= 30


def valid_text(v, *, limit=MAX_TEXT, multiline=False):
    if not isinstance(v, str) or not 1 <= len(v) <= limit or KEY_PATTERN.search(v):
        return False
    if not multiline:
        return v.isprintable()
    return all(ch in ("\n", "\r", "\t") or ch.isprintable() for ch in v)


def safe_text(v):
    return valid_text(v, limit=MAX_TEXT, multiline=False)


def desktop_text(v):
    return valid_text(v, limit=DESKTOP_MAX_TEXT, multiline=True)


coord = integer(0, 1000)
relative = integer(-1000, 1000)
ticks = integer(-10, 10)
TOOLS = {
    "press": (KEYS.__contains__,),
    "type": (safe_text,),
    "move_to": (coord, coord),
    "move_by": (relative, relative),
    "hover": (coord, coord),
    "drag_to": (coord, coord, delay),
    "click": (BUTTONS.__contains__,),
    "double_click": (BUTTONS.__contains__,),
    "mouse_down": (BUTTONS.__contains__,),
    "mouse_up": (BUTTONS.__contains__,),
    "scroll": (ticks, ticks),
    "sleep": (delay,),
}

_RULES = {
    coord: "坐标需要 0~1000 的整数，按画面比例换算",
    relative: "位移需要 -1000~1000 的整数",
    ticks: "滚动需要 -10~10 的整数",
    delay: "时长需要 0.02~30 秒",
    safe_text: "文本需要 1~64 个可打印字符，不含换行或密钥",
    desktop_text: "文本需要 1~500 个有效字符，不含控制符或密钥",
    KEYS.__contains__: "仅支持单字母、数字、方向、翻页、home/end、space/tab，网页搜索用 web_search",
    BUTTONS.__contains__: "按钮应为 left、right 或 middle",
}


def validate_args(name, args, checks):
    if len(checks) != len(args):
        raise ScriptError(f"{name} 需要 {len(checks)} 个参数，实际收到 {len(args)} 个")
    for index, (check, value) in enumerate(zip(checks, args, strict=True), 1):
        if type(value) not in (int, float, str) or not check(value):
            raise ScriptError(f"{name} 第 {index} 项{_RULES[check]}")


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple


def key_call(value):
    key = desktop_key(value)
    return Call("press" if key in KEYS else "shortcut", (key,))


@dataclass(frozen=True)
class Loop:
    times: int | None
    body: tuple


def _literal(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float, str):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) in (int, float)
    ):
        return -node.operand.value
    raise ScriptError("参数必须是常量")


def _parse(node, allowed, depth=0, *, desktop_keys=False):
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        call = node.value
        if not isinstance(call.func, ast.Name) or call.func.id not in allowed or call.keywords:
            raise ScriptError("不支持此函数")
        name = call.func.id
        args = tuple(_literal(arg) for arg in call.args)
        if desktop_keys and name == "press" and len(args) == 1:
            return key_call(args[0])
        if desktop_keys and name == "type":
            validate_args(name, args, (desktop_text,))
            return Call(name, (args[0].replace("\r\n", "\n").replace("\r", "\n"),))
        validate_args(name, args, allowed[name])
        return Call(name, args)
    if depth < 2 and isinstance(node, (ast.For, ast.While)) and not node.orelse:
        if (
            isinstance(node, ast.While)
            and isinstance(node.test, ast.Constant)
            and node.test.value is True
        ):
            times = None
        elif (
            isinstance(node, ast.For)
            and isinstance(node.target, ast.Name)
            and isinstance(node.iter, ast.Call)
            and isinstance(node.iter.func, ast.Name)
            and node.iter.func.id == "range"
            and len(node.iter.args) == 1
            and not node.iter.keywords
            and integer(1, 1000)(_literal(node.iter.args[0]))
        ):
            times = _literal(node.iter.args[0])
        else:
            raise ScriptError("只支持 range(n) 和 while True")
        return Loop(
            times,
            tuple(
                _parse(child, allowed, depth + 1, desktop_keys=desktop_keys) for child in node.body
            ),
        )
    raise ScriptError("不支持此 Python 语句")


@dataclass(frozen=True)
class Program:
    source: str
    seconds: int
    body: tuple

    @classmethod
    def parse(cls, source, seconds, *, desktop_keys=False):
        if (
            not isinstance(source, str)
            or not 1 <= len(source) <= 380
            or not integer(1, MAX_SECONDS)(seconds)
        ):
            raise ScriptError("脚本或时长超出限制")
        try:
            tree = ast.parse(source.strip())
            if not tree.body or len(tree.body) > 12:
                raise ScriptError("脚本长度不正确")
            body = tuple(_parse(node, TOOLS, desktop_keys=desktop_keys) for node in tree.body)
        except ScriptError:
            raise
        except (SyntaxError, RecursionError, OverflowError, ValueError) as exc:
            raise ScriptError("脚本未通过检查") from exc
        return cls(ast.unparse(tree), seconds, body)

    @property
    def navigation_only(self):
        def limited(nodes):
            return all(
                limited(n.body)
                if isinstance(n, Loop)
                else n.name == "sleep" or (n.name == "press" and n.args[0] in NAVIGATION_KEYS)
                for n in nodes
            )

        return limited(self.body)

    async def run(self, dispatch, progress=None, pace=None):
        pace = pace or Pace()
        start = monotonic()
        count = 0

        async def block(nodes, *, in_loop=False):
            nonlocal count
            for index, node in enumerate(nodes):
                if isinstance(node, Loop):
                    n = 0
                    while node.times is None or n < node.times:
                        await block(node.body, in_loop=True)
                        n += 1
                else:
                    remaining = self.seconds - (monotonic() - start)
                    if remaining <= 0:
                        raise TimeoutError
                    await pace.checkpoint()
                    if progress:
                        progress(count, math.ceil(remaining))
                    if node.name == "sleep":
                        await pace.delay(node.args[0])
                    else:
                        await dispatch(node.name, *node.args)
                        count += 1
                        # Each glide already yields to the UI at display cadence, and mouse
                        # actions settle upon arrival. Keep inter-step pacing between inputs.
                        following = nodes[index + 1] if index + 1 < len(nodes) else None
                        moves = ("move_to", "move_by")
                        next_name = getattr(following, "name", None)
                        if node.name in moves and next_name in (
                            *moves,
                            "click",
                            "double_click",
                            "scroll",
                            "drag_to",
                            "hover",
                        ):
                            continue
                        if following is not None or in_loop:
                            await pace.delay(0.035)

        try:
            async with asyncio.timeout(self.seconds):
                await block(self.body)
        except TimeoutError:
            return count, True
        return count, False
