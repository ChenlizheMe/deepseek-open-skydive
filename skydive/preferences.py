"""Validated, local preferences. Credentials and conversation history never enter QSettings."""

import json
import re
from dataclasses import asdict, dataclass, fields, replace

KEY_PATTERN = re.compile(r"sk-[a-zA-Z0-9_-]{20,200}")
LANGUAGES = ("跟随口述", "简体中文", "English", "日本語", "繁體中文")

SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0)
BOUNDS = {
    "hold_seconds": (15, 120),
    "memory": (0, 20),
    "expiry": (1, 60),
    "steps": (2, 24),
    "script_seconds": (1, 300),
    "review_seconds": (10, 90),
    "frames": (1, 6),
    "watch_seconds": (5, 180),
    "interval_ms": (800, 8000),
    "opacity": (75, 100),
    "overlay_seconds": (3, 60),
    "font_size": (13, 26),
}


@dataclass(frozen=True)
class Preferences:
    device: str = ""
    output_device: str = ""
    hold_seconds: int = 120
    all_access: bool = True
    attention: bool = False
    filter_chat: bool = True
    identity: str = ""
    language: str = LANGUAGES[0]
    memory: int = 6
    expiry: int = 15
    speed: float = 1.0
    steps: int = 8
    script_seconds: int = 300
    review_seconds: int = 20
    handoff: bool = True
    watch: bool = True
    frames: int = 3
    watch_seconds: int = 30
    interval_ms: int = 1800
    bottom: bool = True
    opacity: int = 96
    skin: str = ""
    font_size: int = 16
    overlay_seconds: int = 12
    motion: bool = True
    warm_mic: bool = False

    @classmethod
    def load(cls, store):
        try:
            values = json.loads(store.value("preferences/v2", "{}"))
        except (TypeError, ValueError, RecursionError):
            return cls()
        if not isinstance(values, dict):
            return cls()
        # Older builds capped one hold for automatic sentence splitting.
        if "early" in values or "previews" in values:
            values.pop("hold_seconds", None)
        # The run limit is no longer a setting. Scripts stop with Esc.
        values.pop("script_seconds", None)
        clean = {}
        for field in fields(cls):
            k = field.name
            v = values.get(k, field.default)
            if type(v) is not type(field.default):
                continue
            if k in BOUNDS and not BOUNDS[k][0] <= v <= BOUNDS[k][1]:
                continue
            choices = {"speed": SPEEDS, "language": LANGUAGES}.get(k)
            if choices and v not in choices:
                continue
            if isinstance(v, str) and (
                len(v) > (8192 if k == "skin" else 1200) or KEY_PATTERN.search(v)
            ):
                continue
            clean[k] = v
        return replace(cls(), **clean)

    def save(self, store):
        if any(KEY_PATTERN.search(value) for value in (self.skin, self.device, self.output_device)):
            raise ValueError("设置中不能包含密钥")
        if KEY_PATTERN.search(self.identity) or len(self.identity) > 1200:
            raise ValueError("身份设定请限制在 1200 字内，并移除密钥。")
        store.setValue("preferences/v2", json.dumps(asdict(self), ensure_ascii=False))
        store.sync()
