"""Validate one short, visually grounded group before dispatching any input."""

from .scripts import TOOLS, Call, Program, ScriptError, desktop_text, key_call, validate_args

GUIDE = """同图多步用 sequence(1~8条≤5秒)，如 {"message":"点击并搜索","action":"sequence","commands":[["click",360,65],["type","hi"],["press","enter"]]}。支持 click/double_click/right_click/hover/move_to/move_by/drag_to/scroll/type/press/sleep；无光标先 click 再 type。"""

ALLOWED = {
    "move_to",
    "move_by",
    "hover",
    "press",
    "type",
    "click",
    "double_click",
    "drag_to",
    "scroll",
    "sleep",
}


def _commands(commands):
    """Expand unambiguous shorthand before checking the entire batch."""
    for item in commands:
        if not isinstance(item, list) or not item or not isinstance(item[0], str):
            raise ScriptError("每条命令应为函数名和参数组成的数组")
        name, *args = item
        if name in ("hotkey", "press") and len(args) > 1 and all(isinstance(v, str) for v in args):
            name, args = "press", ["+".join(args)]
        if name == "type" and len(args) == 3 and all(type(v) is int for v in args[:2]):
            yield "move_to", args[:2]
            yield "click", ["left"]
            args = [args[2]]
        elif name in ("click", "double_click", "right_click"):
            button = "right" if name == "right_click" else "left"
            if len(args) == 2:
                yield "move_to", args
                args = []
            if name == "right_click":
                if args:
                    raise ScriptError("right_click 只接受一对坐标或先定位")
                name = "click"
            args = args or [button]
        elif name in ("drag", "drag_to"):
            if len(args) in (4, 5):
                yield "move_to", args[:2]
                args = [args[2], args[3], args[4] if len(args) == 5 else 0.3]
            elif len(args) == 2:
                args = [args[0], args[1], 0.3]
            name = "drag_to"
        elif name == "scroll" and len(args) == 1:
            args = [0, args[0]]
        elif name == "press" and len(args) == 1 and isinstance(args[0], str):
            key = args[0].lower()
            if key in ("arrowup", "arrowdown", "arrowleft", "arrowright"):
                key = key[5:]
            args = [key]
        yield name, args


def sequence(commands, *, desktop_keys=False):
    if not isinstance(commands, list) or not 1 <= len(commands) <= 8:
        raise ScriptError("命令串需要 1 至 8 条指令")
    calls = []
    located = False
    delays = 0
    for name, args in _commands(commands):
        if len(calls) >= 8:
            raise ScriptError("展开定位后超过 8 条，请缩短命令串")
        if name not in ALLOWED:
            raise ScriptError("命令串只支持键鼠、文本输入和短暂等待")
        if name == "press" and desktop_keys and len(args) == 1:
            calls.append(key_call(args[0]))
            continue
        if name == "type" and desktop_keys:
            validate_args(name, args, (desktop_text,))
            calls.append(Call(name, (args[0].replace("\r\n", "\n").replace("\r", "\n"),)))
            continue
        validate_args(name, args, TOOLS[name])
        if name in ("move_to", "move_by", "hover"):
            located = True
        if name in ("click", "double_click", "drag_to", "scroll") and not located:
            raise ScriptError("请先给出目标位置")
        if name in ("sleep", "drag_to"):
            delays += args[-1]
        calls.append(Call(name, tuple(args)))
    if delays > 4 or all(call.name == "sleep" for call in calls):
        raise ScriptError("命令串需包含有效输入并在 5 秒内完成")
    # Render the exact validated calls for approval/history. No Python eval or exec.
    source = "\n".join(f"{call.name}({', '.join(map(repr, call.args))})" for call in calls)
    return Program(source, 5, tuple(calls))
