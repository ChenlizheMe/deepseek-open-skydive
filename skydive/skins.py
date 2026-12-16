"""Portable skin documents are pure data. No HTML, Python or external resources."""

import json
import re
from dataclasses import asdict, dataclass, fields, replace
from functools import lru_cache

HEX = re.compile(r"#[0-9a-fA-F]{6}")
TINTS = (
    "island",
    "voice",
    "surface",
    "ink",
    "muted",
    "accent",
    "text",
    "signal1",
    "signal2",
    "signal3",
    "signal4",
)
STYLES = ("圆角", "直角", "细线")
WAVES = ("光谱", "色带", "单色", "圆点")
METRICS = {"corners": (0, 26), "radius": (0, 20), "stroke": (1, 8), "alpha": (45, 100)}


@dataclass(frozen=True)
class Skin:
    name: str = "共振"
    island: str = "#031316"
    voice: str = "#F4FFFC"
    surface: str = "#0D2429"
    ink: str = "#EBFAFA"
    muted: str = "#86ACB3"
    accent: str = "#32F6B1"
    text: str = "#F1FCFF"
    signal1: str = "#27EB98"
    signal2: str = "#52FFCC"
    signal3: str = "#AEEAFF"
    signal4: str = "#3BB4FF"
    corners: int = 9
    radius: int = 20
    stroke: int = 2
    alpha: int = 96
    style: str = "圆角"
    wave: str = "色带"
    family: str = ""
    shadow: bool = True

    @property
    def signals(self):
        if self.wave == "单色":
            return (self.accent,) * 4
        return self.signal1, self.signal2, self.signal3, self.signal4

    def export(self):
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def parse(cls, source):
        if not isinstance(source, str) or len(source) > 8192:
            raise ValueError("皮肤文件过大")
        try:
            raw = json.loads(source)
        except (RecursionError, ValueError) as exc:
            raise ValueError("皮肤 JSON 格式错误") from exc
        if not isinstance(raw, dict) or not raw or raw.keys() - {f.name for f in fields(cls)}:
            raise ValueError("皮肤包含未知选项")
        result = cls(**raw)
        for key in TINTS:
            value = getattr(result, key)
            if not isinstance(value, str) or not HEX.fullmatch(value):
                raise ValueError(f"{key} 需要 #RRGGBB 颜色")
        for key, (low, high) in METRICS.items():
            value = getattr(result, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} 请设为 {low}–{high} 的整数")
        if (
            type(result.shadow) is not bool
            or result.wave not in WAVES
            or result.style not in STYLES
        ):
            raise ValueError("不支持的波形或面板样式")
        for word in (result.name, result.family):
            if (
                not isinstance(word, str)
                or len(word) > 64
                or not word.isprintable()
                or re.search(r"sk-[A-Za-z0-9_-]{20,}", word)
            ):
                raise ValueError("名称或字体无效")
        if not result.name.strip():
            raise ValueError("请填写皮肤名称")
        return result


RESONANCE = Skin()
MOONSTONE = Skin(
    name="月岩",
    island="#EDF4FA",
    voice="#091826",
    surface="#F2F7FC",
    ink="#091826",
    muted="#4A657A",
    accent="#0B5E8A",
    text="#091826",
    signal1="#1674A8",
    signal2="#09486B",
    signal3="#143247",
    signal4="#0B5E8A",
    alpha=96,
)
PRESETS = (RESONANCE, MOONSTONE)

# Migrate only complete stock palettes. Edited skins keep their chosen colors.
_BLACK_ICE = Skin(
    island="#040C14",
    voice="#EAF7FF",
    surface="#0E2033",
    ink="#EAF7FF",
    muted="#7FA1B8",
    accent="#38C8FF",
    text="#EAF7FF",
    signal1="#1698E0",
    signal2="#4CD2FF",
    signal3="#DCF6FF",
    signal4="#5AE0FF",
)
_EMERALD_RESONANCE = Skin(
    name="共振",
    island="#031316",
    voice="#E5FFFA",
    surface="#0C2023",
    ink="#EAFFFB",
    muted="#86ABA9",
    accent="#26FFCD",
    text="#EAFFFB",
    signal1="#0CD9A5",
    signal2="#32FFD6",
    signal3="#C1FFF4",
    signal4="#37F3EA",
)
_EMERALD_MOONSTONE = Skin(
    name="月岩",
    island="#EAF3EE",
    voice="#0A1F17",
    surface="#EDF6F1",
    ink="#0A1F17",
    muted="#46605A",
    accent="#0B7A4E",
    text="#EAFFFB",
    signal1="#1C8A5C",
    signal2="#06583B",
    signal3="#163B30",
    signal4="#0B7A4E",
    alpha=96,
)

_JADE = Skin(
    island="#070E0D",
    voice="#EAF4F0",
    surface="#101F1D",
    ink="#EAF4F0",
    muted="#86A39A",
    accent="#3EE89D",
    text="#EAF4F0",
    signal1="#22C47F",
    signal2="#4BEBA4",
    signal3="#B4FFDF",
    signal4="#3EE89D",
)
_MATRIX = Skin(
    island="#010603",
    voice="#D2FFDF",
    surface="#081A0F",
    ink="#D2FFDF",
    muted="#4E9E68",
    accent="#1EFF72",
    text="#D2FFDF",
    signal1="#00B347",
    signal2="#1EFF72",
    signal3="#B8FFCC",
    signal4="#1EFF72",
)
# The ink-green default of the previous redesign.
_INK = Skin(
    island="#06110D",
    voice="#E4F3EB",
    surface="#11261E",
    ink="#E4F3EB",
    muted="#86A698",
    accent="#3DF5A0",
    text="#E4F3EB",
    signal1="#1FC77E",
    signal2="#3DF5A0",
    signal3="#A8FFD6",
    signal4="#3DF5A0",
)

# The previous ink-and-mint defaults, saved verbatim by older versions.
_MINT = Skin(
    island="#080E10",
    voice="#EAF5F0",
    surface="#192321",
    ink="#EAF5F0",
    muted="#A0B5AD",
    accent="#45E59A",
    text="#EAF5F0",
    signal1="#25C781",
    signal2="#54EFA6",
    signal3="#AEFFDA",
    signal4="#45E59A",
    alpha=96,
)
_MINT_MOONSTONE = replace(
    _MINT,
    name="月岩",
    island="#ECF6F1",
    voice="#0E211D",
    surface="#EDF7F3",
    ink="#0E211D",
    muted="#486059",
    accent="#08764B",
    text="#EAF5F0",
    signal1="#20865A",
    signal2="#06583B",
    signal3="#163B30",
    signal4="#08764B",
)

# Old preferences contain complete exported skins. Use the entire immutable
# document as a key so even a one-field customization survives an upgrade.
_COPPER = Skin(
    island="#0B0B0C",
    voice="#FAF8F1",
    surface="#252629",
    ink="#FAF8F1",
    muted="#AFABA4",
    accent="#E26D41",
    text="#FAF8F1",
    signal1="#AFABA4",
    signal2="#FAF8F1",
    signal3="#FAF8F1",
    signal4="#E26D41",
)
_PULSE = Skin(
    name="脉冲",
    island="#020203",
    voice="#FBFBFD",
    surface="#202025",
    ink="#FAFAFF",
    muted="#CDCDD6",
    accent="#98A8FF",
    text="#FFFFFF",
    signal1="#65DEFF",
    signal2="#8995FF",
    signal3="#D78FFF",
    signal4="#FF7EB1",
    corners=14,
    wave="光谱",
)


_LEGACY_PRESETS = {
    _BLACK_ICE: RESONANCE,
    _EMERALD_RESONANCE: RESONANCE,
    _EMERALD_MOONSTONE: MOONSTONE,
    replace(_EMERALD_MOONSTONE, text="#0A1F17"): MOONSTONE,
    replace(_EMERALD_MOONSTONE, text=_JADE.text): MOONSTONE,
    _JADE: RESONANCE,
    replace(MOONSTONE, text=_JADE.text): MOONSTONE,
    _MATRIX: RESONANCE,
    _INK: RESONANCE,
    _MINT: RESONANCE,
    _MINT_MOONSTONE: MOONSTONE,
    _COPPER: RESONANCE,
    replace(
        _COPPER,
        name="月岩",
        island="#F5F2EB",
        voice="#202123",
        surface="#F8F6F0",
        ink="#202123",
        muted="#535252",
        accent="#B85029",
        signal1="#6F6965",
        signal2="#252629",
        signal3="#252629",
        signal4="#B85029",
    ): MOONSTONE,
    _PULSE: RESONANCE,
    replace(
        _PULSE,
        name="轨道",
        island="#101216",
        surface="#F2EEDF",
        ink="#242832",
        muted="#565B66",
        accent="#FF664A",
        signal1="#93B8CD",
        signal2="#F0C36E",
        signal3="#F39050",
        signal4="#F4674D",
        corners=7,
        style="细线",
        wave="色带",
    ): RESONANCE,
    replace(
        _PULSE,
        name="深空",
        island="#0A1119",
        surface="#162330",
        ink="#FBF9EE",
        muted="#C6D2DA",
        accent="#7EE1CE",
        style="细线",
        corners=8,
        wave="单色",
        radius=12,
    ): RESONANCE,
    replace(
        _PULSE,
        name="月岩",
        island="#FCFAF2",
        voice="#15222D",
        surface="#FFFCF4",
        ink="#202934",
        muted="#566374",
        accent="#336BB0",
        wave="圆点",
        corners=19,
        alpha=98,
    ): MOONSTONE,
    replace(
        _PULSE,
        name="共振",
        island="#100306",
        surface="#211317",
        ink="#FFF3DC",
        muted="#F1CDAF",
        accent="#FF5761",
        signal1="#FF354B",
        signal2="#FF8D91",
        signal3="#FFE7DF",
        signal4="#FF253A",
        style="直角",
        wave="光谱",
        radius=17,
        corners=3,
    ): RESONANCE,
}


@lru_cache(maxsize=12)
def skin_for(source):
    if not source:
        return RESONANCE
    try:
        parsed = Skin.parse(source)
    except ValueError:
        return RESONANCE
    return _LEGACY_PRESETS.get(parsed, parsed)
