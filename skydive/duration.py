"""Recognize short spoken and typed time budgets without another model call."""

import re

_DURATION = re.compile(
    r"(\d+(?:\.\d+)?|半|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
    r"\s*(?:个)?(秒|分钟|分|小时|seconds?|secs?|s\b|minutes?|mins?|hours?)",
    re.IGNORECASE,
)


def seconds(text, *, maximum, default=0):
    match = _DURATION.search(text)
    if not match:
        return default
    unit = match[2].lower()
    scale = 3600 if unit.startswith(("小", "h")) else 60 if unit.startswith(("分", "m")) else 1
    value = match[1].replace("两", "二")
    if value[0].isdigit():
        amount = float(value)
    elif value == "半":
        amount = 0.5
    else:
        digits = "零一二三四五六七八九"
        tens, separator, units = value.partition("十")
        amount = (
            10 * digits.index(tens or "一") + digits.index(units)
            if separator
            else digits.index(value)
        )
    return min(maximum, max(1, amount * scale))
