"""Open a named installed application and return a verified native window."""

import asyncio
import configparser
import os
import re
import shlex
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from time import monotonic
from unicodedata import normalize

from .preferences import KEY_PATTERN

BROWSER_NAMES = frozenset(
    {
        "Chrome",
        "Edge",
        "Firefox",
        "Safari",
        "Brave",
        "Arc",
        "Vivaldi",
        "Opera",
        "Chromium",
        "Waterfox",
        "Zen",
        "LibreWolf",
        "Floorp",
        "Thorium",
        "Cent Browser",
        "夸克",
        "QQ浏览器",
        "360极速浏览器",
        "360安全浏览器",
        "搜狗浏览器",
    }
)
_BROWSERS = BROWSER_NAMES | {"浏览器"}
_NON_WEB_BROWSER = re.compile(
    r"文件|资源|图片|看图|相册|字体|数据库|注册表|对象|日志|pdf|file|image|photo|font|sqlite|db\b|\bexplorer\b",
    re.IGNORECASE,
)
_BROWSER_FAMILY = re.compile(
    r"\b(?:chrome|chromium|firefox|msedge|edge|safari|brave|vivaldi|opera|waterfox|"
    r"librewolf|floorp|thorium|maxthon|yandex|cent\s*browser|zen\s*browser|arc\s*browser|"
    r"quark(?:\s*browser)?|qq\s*browser|uc\s*browser)\b|"
    r"(?:谷歌|火狐|微软|夸克|QQ|360(?:极速|安全)?|搜狗(?:高速)?|百分|星愿|猎豹|UC)浏览器|"
    r"(?:浏览器|\bbrowser)$",
    re.IGNORECASE,
)

# The display name, spoken aliases and executable stems are not command lines.
_NAMES = {
    "浏览器": (
        "浏览器",
        "默认浏览器",
        "系统默认浏览器",
        "browser",
        "default browser",
        "web browser",
    ),
    "腾讯会议": ("WeMeet", "WeMeetApp", "腾讯会议", "Tencent Meeting", "VooV Meeting"),
    "微信": ("微信", "微信电脑版", "电脑版微信", "WeChat", "Weixin"),
    "Blender": ("Blender",),
    "Photoshop": ("Photoshop", "Adobe Photoshop", "PS"),
    "记事本": ("记事本", "Notepad"),
    "Chrome": ("Chrome", "Chrome浏览器", "谷歌浏览器", "Google Chrome"),
    "Firefox": ("Firefox", "Firefox浏览器", "火狐浏览器", "Mozilla Firefox"),
    "Edge": ("Edge", "Edge浏览器", "微软浏览器", "Microsoft Edge", "Microsoft Edge浏览器"),
}
_STEMS = {
    "腾讯会议": ("WeMeetApp", "VooVMeeting"),
    "微信": ("Weixin", "WeChat"),
    "Blender": ("blender",),
    "Photoshop": ("Photoshop",),
    "记事本": ("notepad",),
    "Chrome": ("chrome", "google-chrome"),
    "Firefox": ("firefox",),
    "Edge": ("msedge", "microsoft-edge"),
}
_INSTALLED = {
    "腾讯会议": ("Tencent/WeMeet/WeMeetApp.exe", "Tencent/VooVMeeting/VooVMeeting.exe"),
    "微信": ("Tencent/Weixin/Weixin.exe", "Tencent/WeChat/WeChat.exe"),
    "Blender": ("Blender Foundation/Blender */blender.exe",),
    "Photoshop": ("Adobe/Adobe Photoshop */Photoshop.exe",),
    "Chrome": ("Google/Chrome/Application/chrome.exe",),
    "Firefox": ("Mozilla Firefox/firefox.exe",),
    "Edge": ("Microsoft/Edge/Application/msedge.exe",),
}
# Bilingual spoken-name bridges where colloquial Chinese/abbreviated names differ from `.exe` stems.
_BRIDGES = {
    "资源管理器": (
        ("资源管理器", "文件资源管理器", "文件管理器", "此电脑", "我的电脑", "File Explorer", "Windows Explorer"),
        ("explorer",),
        (),
    ),
    "飞书": (
        ("飞书", "Feishu", "Lark"),
        ("Feishu", "Lark"),
        ("Feishu/Feishu.exe", "Feishu/app-*/Feishu.exe", "Lark/Lark.exe"),
    ),
    "VS Code": (
        ("VS Code", "VSCode", "Visual Studio Code"),
        ("Code", "Code - Insiders"),
        ("Microsoft VS Code/Code.exe",),
    ),
    "QQ": (
        ("QQ", "腾讯QQ", "Tencent QQ"),
        ("QQ",),
        ("Tencent/QQNT/QQ.exe", "Tencent/QQ/Bin/QQ.exe"),
    ),
    "钉钉": (
        ("钉钉", "DingTalk"),
        ("DingTalk", "DingtalkLauncher"),
        ("DingDing/DingtalkLauncher.exe", "DingTalk/DingTalk.exe"),
    ),
    "企业微信": (
        ("企业微信", "企微", "WeCom", "WXWork"),
        ("WXWork",),
        ("WXWork/WXWork.exe",),
    ),
    "网易云音乐": (
        ("网易云音乐", "网易云", "NetEase Cloud Music", "CloudMusic"),
        ("cloudmusic",),
        ("NetEase/CloudMusic/cloudmusic.exe", "CloudMusic/cloudmusic.exe"),
    ),
    "QQ音乐": (
        ("QQ音乐", "QQ Music"),
        ("QQMusic",),
        ("Tencent/QQMusic/QQMusic.exe", "QQMusic/QQMusic.exe"),
    ),
    "哔哩哔哩": (
        ("哔哩哔哩", "B站", "B 站", "bilibili", "Bilibili客户端"),
        ("哔哩哔哩", "bilibili"),
        ("bilibili/哔哩哔哩.exe",),
    ),
    "WPS": (
        ("WPS", "WPS Office"),
        ("ksolaunch", "wps"),
        ("Kingsoft/WPS Office/ksolaunch.exe", "WPS Office/ksolaunch.exe"),
    ),
    "剪映": (
        ("剪映", "剪映专业版", "JianyingPro", "CapCut"),
        ("JianyingPro", "CapCut"),
        ("JianyingPro/JianyingPro.exe", "CapCut/CapCut.exe"),
    ),
    "豆包": (
        ("豆包", "Doubao"),
        ("Doubao",),
        ("Doubao/Doubao.exe", "Doubao/Application/Doubao.exe"),
    ),
    "Steam": (
        ("Steam",),
        ("steam",),
        ("Steam/steam.exe",),
    ),
    "Brave": (
        ("Brave", "Brave浏览器", "Brave Browser"),
        ("brave", "brave-browser"),
        ("BraveSoftware/Brave-Browser/Application/brave.exe",),
    ),
    "Arc": (
        ("Arc", "Arc浏览器", "Arc Browser"),
        ("Arc",),
        ("Arc/Arc.exe",),
    ),
    "Vivaldi": (
        ("Vivaldi", "Vivaldi浏览器", "Vivaldi Browser"),
        ("vivaldi",),
        ("Vivaldi/Application/vivaldi.exe",),
    ),
    "Opera": (
        ("Opera", "Opera浏览器", "Opera Browser", "Opera GX"),
        ("opera",),
        ("Opera/opera.exe", "Opera GX/opera.exe"),
    ),
    "Chromium": (
        ("Chromium", "Chromium浏览器"),
        ("chromium", "chromium-browser"),
        ("Chromium/Application/chrome.exe", "Chromium/Application/chromium.exe"),
    ),
    "Waterfox": (
        ("Waterfox", "Waterfox浏览器"),
        ("waterfox",),
        ("Waterfox/waterfox.exe",),
    ),
    "Zen": (
        ("Zen Browser", "Zen浏览器"),
        ("zen",),
        ("Zen Browser/zen.exe",),
    ),
    "LibreWolf": (
        ("LibreWolf", "LibreWolf浏览器"),
        ("librewolf",),
        ("LibreWolf/librewolf.exe",),
    ),
    "Floorp": (
        ("Floorp", "Floorp浏览器"),
        ("floorp",),
        ("Ablaze Floorp/floorp.exe", "Floorp/floorp.exe"),
    ),
    "Thorium": (
        ("Thorium", "Thorium浏览器", "Thorium Browser"),
        ("thorium",),
        ("Thorium/Application/thorium.exe",),
    ),
    "Cent Browser": (
        ("Cent Browser", "百分浏览器"),
        ("centbrowser",),
        ("CentBrowser/Application/chrome.exe",),
    ),
    "夸克": (
        ("夸克", "夸克浏览器", "Quark", "Quark Browser"),
        ("quark", "quarkbrowser"),
        ("Quark/quark.exe", "Quark/Application/quark.exe"),
    ),
    "QQ浏览器": (
        ("QQ浏览器", "QQ Browser"),
        ("QQBrowser",),
        ("Tencent/QQBrowser/QQBrowser.exe",),
    ),
    "360极速浏览器": (
        ("360极速浏览器", "360极速浏览器X", "360Chrome", "360极速"),
        ("360chrome", "360chromex"),
        ("360Chrome/Chrome/Application/360chrome.exe", "360ChromeX/Chrome/Application/360chromex.exe"),
    ),
    "360安全浏览器": (
        ("360安全浏览器", "360浏览器", "360se"),
        ("360se",),
        ("360/360se6/Application/360se.exe",),
    ),
    "搜狗浏览器": (
        ("搜狗浏览器", "搜狗高速浏览器", "SogouExplorer"),
        ("SogouExplorer",),
        ("SogouInput/SogouExplorer/SogouExplorer.exe", "SogouExplorer/SogouExplorer.exe"),
    ),
}
_SHORTCUT_SKIP = re.compile(
    r"uninstall|卸载|setup|install|安装|updat|更新|help|帮助|manual|readme|说明|"
    r"website|官网|主页|repair|修复|config|配置|license|反馈",
    re.IGNORECASE,
)
_EDITION_SUFFIX = re.compile(
    r"(?:\s*(?:电脑版|桌面版|客户端|专业版|个人版|企业版|国际版|官方版|正式版|稳定版|"
    r"Desktop|Studio|Office|Player|\(?64-bit\)?|\(?32-bit\)?|\bx64\b|\bx86\b|\d+(?:\.\d+)*))+$",
    re.IGNORECASE,
)
_VENDOR_PREFIX = re.compile(
    r"^(?:Microsoft|Adobe|Google|Tencent|Apple|JetBrains|ByteDance|NetEase)\s+",
    re.IGNORECASE,
)
_GENERIC_STEMS = frozenset(
    {
        "app",
        "main",
        "client",
        "launcher",
        "start",
        "run",
        "host",
        "helper",
        "service",
        "agent",
        "daemon",
        "crashpad_handler",
        "codex",
    }
)
_UNSAFE_DIR_PARTS = frozenset(
    {"temp", "tmp", "cache", "inetcache", "downloads", "crashdumps", "recycle.bin", "$recycle.bin"}
)
_CATALOG_TTL = 10.0
_INSTALLED_TTL = 60.0
_CATALOG_LOCK = threading.Lock()
_BLOCKED = re.compile(
    r"cmd|powershell|pwsh|bash|shell|terminal|python|ruby|perl|node|wscript|cscript|mshta|"
    r"rundll32|regsvr32|regedit|msiexec|setup|install|unins|updat|卸载|安装|终端|命令提示符",
    re.IGNORECASE,
)
_DECLINE = re.compile(
    r"取消|不(?:要|许|用|想|允许|可以|必|需)|无需|禁止|"
    r"别\s*(?:再\s*)?(?:帮我|给我|去)?\s*(?:打开|再开|新开|开|启动|点开|双击|单击|点击|点|开启|运行|拉起|切换|切到|调出|唤起|动|碰|关|退出)|"
    r"别\s*(?:再\s*)?(?:把|将).{1,20}(?:打开|启动|点开|点击|开启|运行|切换|调出|唤起)|"
    r"^(?:(?:sky[\s-]*dive|斯凯戴夫|斯凯代夫|嘿+|嗨|你好[呀啊]?|您好|诶|哎|嗯|噢|哦|请问|麻烦你?)[\s,，。.!！:：]*)*(?:如何|怎么(?:样|才能)?|怎样|为什么|如果|假如|要是|是否|告诉我)|"
    r"(?:如何|怎么|怎样|为什么)\s*(?:样|去|才能|才可)?\s*(?:打开|启动|运行|点开|点击|切换|开启|调出|唤起|用|使用|安装|下载)|"
    r"比如|解释|翻译|教我|示例|(?:输入|复制|输出|转述|写下).{0,20}(?:打开|点击|启动)|"
    r"\b(?:do not|don['’]t|never|how to|how do i|explain|translate)\b",
    re.IGNORECASE,
)
_POLITE = re.compile(
    r"^(?:(?:sky[\s-]*dive|斯凯戴夫|斯凯代夫|嘿+|嗨+|你好[呀啊]?|您好|哈[啰喽罗]|"
    r"诶+|哎(?:呀|哟)?|唉+|呃+|嗯+|噢+|哦+|喔+|喂+|"
    r"那个(?:[,，。.!！:：、\s]+|(?=请|麻烦|帮|给|我|能|可|把|将|打|开|点|切))|"
    r"请问(?:一下)?|麻烦(?:你|您)?|劳驾|拜托|"
    r"请(?:你|您)?|你能不能|你能|你|可以|能不能|能否|能(?=帮我)|帮我|给我|帮忙|"
    r"现在|我想要?|我要|先|去|把|将|[,，。.!！:：、;；…~]|"
    r"(?:hey|hi|hello|okay|ok|um+|uh+|please)\b)\s*)+",
    re.IGNORECASE,
)
_LOCATION = (
    r"(?:(?:从|在|到|通过)?(?:我的|系统|当前)?(?:[左右][上下]角的?|底部的?)?(?:任务栏|电脑桌面|桌面|开始菜单|托盘|通知区域|通知区)"
    r"(?:上面|里面|上|里|中)?的?\s*)"
)
_LOOK = re.compile(r"^(?:看一下|看下|看一眼|看看)" + _LOCATION + r"[,。]?\s*")
_LOCATION_PREFIX = re.compile("^" + _LOCATION)
_ICON_RELATION = re.compile(r"(?:旁边|左边|右边|左侧|右侧|隔壁)\s*的?\s*")
_SWITCH = (
    r"(?:切换到前台|切到前台|调到前台|移到前台|放到前台|带到前台|拉到前台|显示到前台|"
    r"放到最前面|切换至|切换到|切到|切回|恢复窗口|调出来|调出|唤起|"
    r"(?:switch to|bring to front|focus)\b)"
)
_VERB = (
    rf"(?:{_SWITCH}|(?:再|重新|新)?打开|再开|新开|开一下|开下|启动|点开|双击|单击|点击|点一下|开启|运行|拉起|"
    r"(?:open|launch|start)\b)"
)
_FORWARD = re.compile("^" + _VERB + r"\s*(?:一下|一个|个|下)?\s*", re.IGNORECASE)
_REVERSE = re.compile(r"\s*(?:给我|帮我|给它|给)?" + _VERB + r"$", re.IGNORECASE)
_FOLLOWUP = re.compile(r"[,。!;]|然后|并且|接着|\s+and\s+", re.IGNORECASE)
_COURTESY = re.compile(
    r"[,。!;]\s*(?:谢谢你?|麻烦了|辛苦了|可以吗|好吗|行吗|please|thanks|thank you)[ ?]*$",
    re.IGNORECASE,
)


def _key(name):
    return "".join(normalize("NFKC", name).casefold().split())


def _name(value):
    if not isinstance(value, str):
        raise TypeError("请指定应用名称")
    name = normalize("NFKC", value).strip()
    if (
        not re.fullmatch(r"[^\W_][\w +.-]{0,63}", name)
        or ".." in name
        or " -" in name
        or name.lower().endswith((".", ".exe", ".app", ".lnk", ".cmd", ".bat", ".ps1"))
        or _BLOCKED.search(name)
        or KEY_PATTERN.search(name)
    ):
        raise ValueError("只能打开已安装的桌面应用")
    return known_name(name) or name


_ALIAS = {_key(alias): name for name, aliases in _NAMES.items() for alias in (name, *aliases)}
_BRIDGE_ALIAS = {
    _key(alias): name
    for name, (aliases, _, _) in _BRIDGES.items()
    for alias in (name, *aliases)
}
_STEM_TO_NAME = {
    _key(stem): name
    for source in (_STEMS, {k: v[1] for k, v in _BRIDGES.items()})
    for name, stems in source.items()
    for stem in stems
    if _key(stem) != "explorer"
}


def _valid_discovered_label(label: str) -> bool:
    label = normalize("NFKC", label or "").strip()
    if (
        not 2 <= len(label) <= 48
        or not re.fullmatch(r"[^\W_][\w +.-]{1,47}", label)
        or ".." in label
        or " -" in label
        or "- " in label
        or label.isdigit()
        or _BLOCKED.search(label)
        or _SHORTCUT_SKIP.search(label)
        or KEY_PATTERN.search(label)
    ):
        return False
    return _key(label) not in _GENERIC_STEMS


def _derived_labels(display: str) -> set[str]:
    """Derive natural spoken variants (`OBS Studio` -> `OBS`, `Visual Studio Code` -> `VS Code`)."""
    clean = normalize("NFKC", display).strip()
    variants = {clean}
    no_vendor = _VENDOR_PREFIX.sub("", clean).strip()
    if len(no_vendor) >= 2 and _valid_discovered_label(no_vendor):
        variants.add(no_vendor)
    for base in tuple(variants):
        stripped = _EDITION_SUFFIX.sub("", base).strip()
        if (
            stripped
            and stripped != base
            and (len(stripped) >= 3 or any("\u4e00" <= c <= "\u9fff" for c in stripped))
            and _valid_discovered_label(stripped)
        ):
            variants.add(stripped)
    words = [w for w in re.split(r"[\s_-]+", no_vendor) if w]
    if len(words) >= 3 and all(w.isascii() and w.isalpha() for w in words):
        initials_last = "".join(w[0] for w in words[:-1]) + " " + words[-1]
        if len(_key(initials_last)) >= 4 and _valid_discovered_label(initials_last):
            variants.add(initials_last)
    return variants


@dataclass
class _DynamicCatalog:
    expires: float = 0.0
    alias_to_name: dict[str, str] = field(default_factory=dict)
    aliases_by_name: dict[str, set[str]] = field(default_factory=dict)
    paths_by_name: dict[str, set[Path]] = field(default_factory=dict)
    links_by_name: dict[str, list[Path]] = field(default_factory=dict)
    name_by_stem: dict[str, str] = field(default_factory=dict)

    def register(
        self,
        canonical: str,
        *,
        aliases: tuple[str, ...] | set[str] = (),
        exe: Path | None = None,
        link: Path | None = None,
    ):
        canonical = _ALIAS.get(_key(canonical)) or _BRIDGE_ALIAS.get(_key(canonical)) or canonical
        all_labels = _derived_labels(canonical)
        for alias in aliases:
            if _valid_discovered_label(alias):
                all_labels.update(_derived_labels(alias))
        bucket = self.aliases_by_name.setdefault(canonical, {canonical})
        for label in all_labels:
            k = _key(label)
            if not k or k in _ALIAS or k in _BRIDGE_ALIAS:
                continue
            bucket.add(label)
            self.alias_to_name.setdefault(k, canonical)
        if exe is not None:
            self.paths_by_name.setdefault(canonical, set()).add(exe)
            stem_k = _key(exe.stem)
            if stem_k and stem_k not in _GENERIC_STEMS:
                self.name_by_stem.setdefault(stem_k, canonical)
        if link is not None:
            self.links_by_name.setdefault(canonical, []).append(link)


_CATALOG = _DynamicCatalog()


def clear_catalog_cache():
    with _CATALOG_LOCK:
        _CATALOG.expires = 0.0
        _INSTALLED_CACHE.expires = 0.0


def _parse_reg_exe_path(raw: str) -> Path | None:
    """Extract a clean executable path from a registry value; reject trailing CLI flags."""
    if not isinstance(raw, str):
        return None
    expanded = os.path.expandvars(raw.strip())
    if not expanded:
        return None
    if expanded.startswith('"'):
        end = expanded.find('"', 1)
        if end <= 1 or expanded[end + 1 :].strip():
            return None
        expanded = expanded[1:end].strip()
    elif any(ch in expanded for ch in '<>"|?*'):
        return None
    return Path(expanded) if expanded else None


def _safe_discovered_exe(path: Path, roots: tuple[Path, ...] = ()) -> bool:
    try:
        if (
            not path.is_absolute()
            or path.drive.startswith("\\\\")
            or path.suffix.casefold() != ".exe"
        ):
            return False
        if _BLOCKED.search(path.stem):
            return False
        if roots and any(path.is_relative_to(r) for r in roots):
            return True
        lowered_parts = {part.casefold() for part in path.parts}
        return not bool(lowered_parts & _UNSAFE_DIR_PARTS)
    except OSError:
        return False


def _shortcut_dirs() -> tuple[Path, ...]:
    dirs = []
    for env_key in ("PROGRAMDATA", "APPDATA"):
        if base := os.environ.get(env_key):
            dirs.append(Path(base) / "Microsoft/Windows/Start Menu/Programs")
    for env_key in ("USERPROFILE", "PUBLIC"):
        if base := os.environ.get(env_key):
            dirs.append(Path(base) / "Desktop")
    return tuple(d for d in dirs if d.is_dir())


def _iter_shortcut_links(folder: Path):
    """Read top-level Desktop links and 1-level Start Menu folders; never walk user trees."""
    is_desktop = folder.name.casefold() == "desktop"
    try:
        yield from folder.glob("*.lnk")
        if not is_desktop:
            yield from folder.glob("*/*.lnk")
    except OSError:
        return


_INSTALLED_CACHE = _DynamicCatalog()


def _installed_catalog() -> _DynamicCatalog:
    now = monotonic()
    if now < _INSTALLED_CACHE.expires:
        return _INSTALLED_CACHE
    catalog = _DynamicCatalog(expires=now + _INSTALLED_TTL)
    if sys.platform != "win32":
        globals()["_INSTALLED_CACHE"] = catalog
        return catalog

    # 1. Start Menu & top-level Desktop `.lnk` display names (<2 ms, zero COM overhead).
    for folder in _shortcut_dirs():
        for link in _iter_shortcut_links(folder):
            stem = link.stem.strip()
            if _valid_discovered_label(stem):
                catalog.register(stem, link=link)

    # 2. Windows Registry `App Paths` subkeys (<1 ms).
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for prefix in ("SOFTWARE", r"SOFTWARE\WOW6432Node"):
                reg_path = rf"{prefix}\Microsoft\Windows\CurrentVersion\App Paths"
                try:
                    with winreg.OpenKey(hive, reg_path) as root_key:
                        index = 0
                        while True:
                            try:
                                sub = winreg.EnumKey(root_key, index)
                            except OSError:
                                break
                            index += 1
                            if not sub.casefold().endswith(".exe"):
                                continue
                            stem = sub[:-4].strip()
                            if not _valid_discovered_label(stem):
                                continue
                            try:
                                with winreg.OpenKey(root_key, sub) as item_key:
                                    raw_val, _ = winreg.QueryValueEx(item_key, "")
                            except OSError:
                                continue
                            if not isinstance(raw_val, str) or not raw_val.strip():
                                continue
                            exe = _parse_reg_exe_path(raw_val)
                            if exe is not None and _safe_discovered_exe(exe):
                                parent = exe.parent.name
                                extra = (parent,) if _valid_discovered_label(parent) else ()
                                catalog.register(stem, aliases=extra, exe=exe)
                except OSError:
                    continue
    except ImportError:
        pass

    globals()["_INSTALLED_CACHE"] = catalog
    return catalog


def _build_dynamic_catalog() -> _DynamicCatalog:
    base = _installed_catalog()
    catalog = _DynamicCatalog(
        expires=monotonic() + _CATALOG_TTL,
        alias_to_name=dict(base.alias_to_name),
        aliases_by_name={k: set(v) for k, v in base.aliases_by_name.items()},
        paths_by_name={k: set(v) for k, v in base.paths_by_name.items()},
        links_by_name={k: list(v) for k, v in base.links_by_name.items()},
        name_by_stem=dict(base.name_by_stem),
    )
    if sys.platform != "win32":
        return catalog

    # 3. Currently visible top-level desktop application windows.
    try:
        from . import running_apps

        roots = _windows_roots()
        for exe, _caption in running_apps.visible_apps():
            if not _safe_discovered_exe(exe, roots):
                continue
            known = _STEM_TO_NAME.get(_key(exe.stem)) or catalog.name_by_stem.get(_key(exe.stem))
            parent = exe.parent.name
            if re.fullmatch(r"app-\d[\w.-]*|bin|application|\d+(?:\.\d+)+", parent, re.IGNORECASE):
                parent = exe.parent.parent.name
            display = known or (
                stem if _valid_discovered_label(stem := exe.stem) else parent
            )
            if display and (known or _valid_discovered_label(display)):
                extra = (parent, exe.stem)
                catalog.register(display, aliases=extra, exe=exe)
    except (OSError, ImportError, RuntimeError):
        return catalog

    return catalog


def _dynamic_catalog() -> _DynamicCatalog:
    now = monotonic()
    current = _CATALOG
    if now < current.expires:
        return current
    with _CATALOG_LOCK:
        if now < _CATALOG.expires:
            return _CATALOG
        fresh = _build_dynamic_catalog()
        globals()["_CATALOG"] = fresh
        return fresh


def _all_stems(name: str) -> tuple[str, ...]:
    if name in _STEMS:
        return _STEMS[name]
    if name in _BRIDGES:
        return _BRIDGES[name][1]
    catalog = _dynamic_catalog()
    paths = catalog.paths_by_name.get(name, ())
    return tuple(dict.fromkeys((name, *(p.stem for p in paths))))


def _all_installed_patterns(name: str) -> tuple[str, ...]:
    if name in _INSTALLED:
        return _INSTALLED[name]
    if name in _BRIDGES:
        return _BRIDGES[name][2]
    return ()


def _all_aliases(name: str) -> tuple[str, ...]:
    labels: list[str] = [name]
    if name in _NAMES:
        labels.extend(_NAMES[name])
    if name in _BRIDGES:
        labels.extend(_BRIDGES[name][0])
        labels.extend(_BRIDGES[name][1])
    catalog = _dynamic_catalog()
    if name in catalog.aliases_by_name:
        labels.extend(catalog.aliases_by_name[name])
    return tuple(dict.fromkeys(labels))


def _root_patterns(root: Path, pattern: str) -> tuple[str, ...]:
    """Match both `<ProgramFiles>/Vendor/App.exe` and `%LOCALAPPDATA%/<Vendor>/App.exe`."""
    parts = Path(pattern).parts
    if len(parts) >= 2 and parts[0].casefold() == root.name.casefold():
        return (pattern, "/".join(parts[1:]))
    return (pattern,)


def is_browser_name(value: str | None) -> bool:
    """Recognize canonical, dynamic, and channel-variant web browsers (never file/image viewers)."""
    if not isinstance(value, str):
        return False
    clean = normalize("NFKC", value).strip()
    if not clean:
        return False
    if clean in _BROWSERS:
        return True
    canonical = known_name(clean)
    if canonical in _BROWSERS:
        return True
    if _NON_WEB_BROWSER.search(clean):
        return False
    return bool(_BROWSER_FAMILY.search(clean))


def known_name(value):
    """Match a whole alias or installed/running app name, never an unrelated document title."""
    if not isinstance(value, str):
        return None
    key = _key(value)
    if not key:
        return None
    if hit := (_ALIAS.get(key) or _BRIDGE_ALIAS.get(key)):
        return hit
    return _dynamic_catalog().alias_to_name.get(key)


def mentioned(text, name):
    """A planner cannot derive an application name from the screen alone."""
    try:
        name = _name(name)
    except (TypeError, ValueError):
        return False
    if not isinstance(text, str):
        return False
    words = normalize("NFKC", text).casefold()
    if _DECLINE.search(words):
        return False
    words = re.sub(r"\b(?:[a-z]+://|www\.)\S+", " ", words)
    for alias in _all_aliases(name):
        # Preserve Latin word boundaries even next to Chinese verbs. In particular
        # a two-letter alias must not match inside another application or URL.
        pattern = r"\s*".join(re.escape(word) for word in alias.casefold().split())
        if re.search(r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])", words):
            return True
    return False


def _spoken(text, *, discover=False):
    """Parse only the first explicit action, preserving whether more work follows."""
    if not isinstance(text, str) or not text or len(text) > 1200:
        return None
    words = normalize("NFKC", text).strip(" \t。.,!")
    if _DECLINE.search(words):
        return None
    # A trailing courtesy is not a second task. Never drop an actual follow-up.
    words = _COURTESY.sub("", words).rstrip()
    if re.search(r"[?吗]", words) and not re.search("帮我|麻烦|请你|请问|给我|能不能", words):
        return None
    # Remove desktop orientation only at the beginning or directly before the
    # named target. Other references to a window remain part of the command.
    words = _POLITE.sub("", words)
    words = _POLITE.sub("", _LOOK.sub("", words))
    words = _POLITE.sub("", _LOCATION_PREFIX.sub("", words))
    first, *followup = _FOLLOWUP.split(words, maxsplit=1)
    first = re.sub(r"(?:给我看看|一下|谢谢你?|好吗|可以吗|[吧呀啊吗哈呗?])+$", "", first).strip()
    if prefix := _FORWARD.match(first):
        target = _LOCATION_PREFIX.sub("", first[prefix.end() :])
    elif suffix := _REVERSE.search(first):
        target = first[: suffix.start()]
    else:
        return None

    explicit = re.match(r"^(?:应用程序|应用|软件)\s*", target)
    if explicit:
        target = target[explicit.end() :]
    target = re.sub(r"(?:的)?(?:图标|客户端|主窗口|窗口|应用程序|应用|软件)$", "", target)
    target = target.removeprefix("我的").removeprefix("这个").strip(' \t"“”「」《》')
    # For a named icon, the first name in "A 旁边的 B" is only a landmark.
    # Resolve before planning so neither coordinates nor a launch can target A.
    if re.search(r"任务栏|托盘|通知区|图标", text):
        parts = _ICON_RELATION.split(target)
        if len(parts) == 2 and parts[0].strip() and (name := known_name(parts[1])):
            return name, not followup
    if name := known_name(target):
        return name, not followup
    # A second action may follow the application without punctuation.
    if (
        prefix
        and (
            more := re.search(
                r"帮我|和我|给我|看看|看下|看一眼|查看|查一下|查下|找|搜|发|回|修|调|编辑|建模|处理",
                target,
            )
        )
        and (name := known_name(target[: more.start()]))
    ):
        return name, False
    if explicit or discover:
        try:
            return _name(target), not followup
        except ValueError:
            return None
    return None


def switch_requested(text: str) -> bool:
    """Distinguish a request to focus an existing window from permission to launch."""
    if not isinstance(text, str):
        return False
    words = normalize("NFKC", text).strip(" \t。.,!")
    if _DECLINE.search(words):
        return False
    words = _POLITE.sub("", _LOOK.sub("", _POLITE.sub("", words)))
    first = _FOLLOWUP.split(words, maxsplit=1)[0]
    first = re.sub(r"(?:一下|吧|啊|呀|嘛|呗|好吗|吗|[?])+$", "", first).strip()
    return bool(re.search(_SWITCH, first, re.IGNORECASE))


def launch_target(text: str) -> str | None:
    """Return an explicit initial launch even if there is a follow-up task."""
    result = _spoken(text)
    return result[0] if result else None


def availability(text):
    """Return only evidence for the named target, without leaking the app inventory."""
    from . import windows
    from .agent import UserError

    result = _spoken(text, discover=True)
    if not result:
        return None
    name = result[0]
    try:
        installed = resolve(name, allow_missing=True)
    except UserError:
        installed = None
    try:
        matches = sum(_key(item.title) == _key(name) for item in windows.windows())
    except (OSError, ImportError, RuntimeError):
        matches = None
    return {
        "目标": name,
        "安装记录": "找到，可用 launch" if installed else "未匹配，可尝试其他入口",
        "同名窗口数": matches,
    }


def operation_target(text):
    """Identify the object of a direct command, not an app named in quoted content."""
    words = _POLITE.sub("", normalize("NFKC", text).strip())
    match = re.match(
        r"^(?:在|到|用|操作|退出|登出|登录|登陆|重启|重新登录|关闭|"
        r"log (?:in to|out of) |restart )\s*(?:一下|我的|这个|当前的?)?\s*(.+)",
        words,
        re.IGNORECASE,
    )
    if not match or _DECLINE.search(words):
        return None
    target = match[1].removeprefix("我的")
    if words.startswith(("在", "到", "用")) and not re.search(
        "打开|访问|点击|输入|按|粘贴|搜索|登录|退出|切换|操作|选择|关闭|修改", target
    ):
        return None
    combined_aliases = {**_dynamic_catalog().alias_to_name, **_BRIDGE_ALIAS, **_ALIAS}
    for alias, name in sorted(combined_aliases.items(), key=lambda item: -len(item[0])):
        if _key(target).startswith(alias) and mentioned(text, name):
            suffix = _key(target)[len(alias) :]
            if not suffix or re.match(
                r"^(?:[,.!。]|的|里|中|上|客户端|账号|登录|然后|并|再|打开|访问|搜索|点击|输入|退出|帮我)",
                suffix,
            ):
                return name
    return None


def foreground_name(handle):
    """Expose a recognized app only. No private titles, paths or arbitrary executable names."""
    if not handle:
        return ""
    try:
        owner = identity(handle)
    except (OSError, ImportError):
        return ""
    if not owner:
        return ""
    stem = owner[1].stem.casefold()
    for name, stems in _STEMS.items():
        if any(stem == value.casefold() for value in stems):
            return name
    browser_hit = {
        "safari": "Safari",
        "brave": "Brave",
        "brave-browser": "Brave",
        "opera": "Opera",
        "vivaldi": "Vivaldi",
        "chromium": "Chromium",
        "google chrome": "Chrome",
        "microsoft edge": "Edge",
    }.get(stem, "")
    if browser_hit:
        return browser_hit
    if stem == "explorer" and sys.platform == "win32":
        try:
            import win32gui

            if win32gui.GetClassName(handle) in ("CabinetWClass", "ExploreWClass"):
                return "资源管理器"
        except (OSError, ImportError, RuntimeError):
            return ""
        return ""
    stem_key = _key(stem)
    if hit := _STEM_TO_NAME.get(stem_key):
        return hit
    return _dynamic_catalog().name_by_stem.get(stem_key, "")


def local_request(text: str) -> str | None:
    result = _spoken(text)
    return result[0] if result and result[1] else None


def requested(text: str, app: str) -> bool:
    target = launch_target(text)
    try:
        return bool(target and _key(_name(app)) == _key(target))
    except (TypeError, ValueError):
        return False


@lru_cache(maxsize=1)
def _cached_windows_roots() -> tuple[Path, ...]:
    roots = [
        Path(os.environ[key]).resolve()
        for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
        if key in os.environ
    ]
    for drive in ("C:", "D:", "E:", "F:"):
        for folder in ("Program Files", "Program Files (x86)"):
            candidate = Path(f"{drive}/{folder}")
            if candidate.is_dir():
                roots.append(candidate.resolve())
    if local := os.environ.get("LOCALAPPDATA"):
        local_path = Path(local)
        roots.extend(
            (
                (local_path / "Programs").resolve(),
                (local_path / "Google/Chrome/Application").resolve(),
                (local_path / "Microsoft/Edge/Application").resolve(),
            )
        )
        # Electron / Squirrel user-scope apps install directly under %LOCALAPPDATA%\<App>.
        if local_path.is_dir():
            try:
                for child in local_path.iterdir():
                    if child.is_dir() and child.name.casefold() not in (
                        *_UNSAFE_DIR_PARTS,
                        "packages",
                        "microsoft",
                        "connecteddevicesplatform",
                        "d3dscache",
                        "fontcache",
                    ):
                        roots.append(child.resolve())
            except OSError:
                pass
    return tuple(dict.fromkeys(roots))


def _windows_roots():
    return _cached_windows_roots()


def default_browser():
    """Ask Windows for the HTTPS handler image, never parse or run a registry command."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes as win

    query = ctypes.WinDLL("shlwapi").AssocQueryStringW
    query.argtypes = (
        win.DWORD,
        win.DWORD,
        win.LPCWSTR,
        win.LPCWSTR,
        win.LPWSTR,
        ctypes.POINTER(win.DWORD),
    )
    buf = ctypes.create_unicode_buffer(32768)
    size = win.DWORD(len(buf))
    if query(0x1000, 2, "https", "open", buf, ctypes.byref(size)) != 0:
        return None
    handler = Path(buf.value)
    if not handler.is_absolute() or handler.drive.startswith("\\\\"):
        return None
    handler = handler.resolve()
    if (
        handler.suffix.lower() == ".exe"
        and not _BLOCKED.search(handler.stem)
        and any(handler.is_relative_to(root) for root in _windows_roots())
        and handler.is_file()
    ):
        return handler
    return None


def _registry(stems):
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for stem in stems:
            for prefix in ("SOFTWARE", r"SOFTWARE\WOW6432Node"):
                key = rf"{prefix}\Microsoft\Windows\CurrentVersion\App Paths\{stem}.exe"
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        value, _ = winreg.QueryValueEx(handle, "")
                except OSError:
                    continue
                if isinstance(value, str) and (parsed := _parse_reg_exe_path(value)) is not None:
                    yield parsed


def _shortcuts(names):
    """Use shell links for discovery only. Never run a link or inherit its arguments."""
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    shell = shortcut = None
    try:
        shell = Dispatch("WScript.Shell")
        for start in _shortcut_dirs():
            for link in _iter_shortcut_links(start):
                keys = {_key(link.stem)} | {_key(v) for v in _derived_labels(link.stem)}
                if not (keys & names):
                    continue
                try:
                    shortcut = shell.CreateShortcut(str(link))
                    if not shortcut.Arguments and shortcut.TargetPath:
                        yield Path(shortcut.TargetPath)
                except pythoncom.com_error:
                    continue
    finally:
        # Release both COM references on this thread before its apartment closes.
        shortcut = shell = None
        pythoncom.CoUninitialize()


def _windows_app(name, *, allow_missing=False):
    if name == "浏览器":
        return default_browser()
    roots = _windows_roots()
    stems = _all_stems(name)
    trusted = {_key(stem) for stem in stems}

    def accept(path, *, shortcut=False):
        try:
            if not path.is_absolute() or path.drive.startswith("\\\\"):
                return False
            resolved = path.resolve()
            return (
                resolved.suffix.lower() == ".exe"
                and any(resolved.is_relative_to(root) for root in roots)
                and not _BLOCKED.search(resolved.stem)
                and (_key(resolved.stem) in trusted or (shortcut and name not in _NAMES))
                and resolved.is_file()
            )
        except OSError:
            return False

    if name == "记事本":
        path = Path(os.environ["SystemRoot"]) / "System32/notepad.exe"
        if path.is_file():
            return path
    if name == "资源管理器":
        path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"
        if path.is_file():
            return path
    for root in roots:
        for raw_pattern in _all_installed_patterns(name):
            for pattern in _root_patterns(root, raw_pattern):
                try:
                    choices = [p for p in root.glob(pattern) if accept(p)]
                except OSError:
                    continue
                if choices:
                    # Prefer the latest independent vendor installation over game launchers.
                    return max(
                        choices, key=lambda p: tuple(map(int, re.findall(r"\d+", p.parent.name)))
                    )
    paths = {path.resolve() for path in _registry(stems) if accept(path)}
    if not paths:
        names = {_key(label) for label in _all_aliases(name)}
        paths = {p.resolve() for p in _shortcuts(names) if accept(p, shortcut=True)}
    if not paths:
        catalog = _dynamic_catalog()
        paths = set()
        for p in catalog.paths_by_name.get(name, ()):
            try:
                resolved = p.resolve()
                if accept(p, shortcut=True) or (
                    _safe_discovered_exe(p)
                    and resolved.is_file()
                    and any(resolved.is_relative_to(r) for r in roots)
                ):
                    paths.add(resolved)
            except OSError:
                continue
    if allow_missing and not paths:
        return None
    return _unique(paths)


def _unique(paths):
    from .agent import AppLookupError

    if len(paths) != 1:
        if paths:
            raise AppLookupError("找到多个同名应用，请使用更完整的应用名称")
        raise AppLookupError("未匹配到应用安装记录，仍可尝试其他入口")
    return next(iter(paths))


def _mac_app(name):
    import plistlib

    names = {_key(label) for label in _NAMES.get(name, (name,))}
    paths = set()
    for root in (Path("/Applications"), Path("/System/Applications")):
        for bundle in (*root.glob("*.app"), *root.glob("*/*.app")):
            if _key(bundle.stem) not in names or not bundle.resolve().is_relative_to(root):
                continue
            info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
            exe = (bundle / "Contents/MacOS" / info["CFBundleExecutable"]).resolve()
            if (
                exe.is_relative_to(bundle.resolve())
                and exe.is_file()
                and not _BLOCKED.search(exe.name)
            ):
                paths.add(exe)
    return _unique(paths)


def _linux_app(name):
    names = {_key(label) for label in _NAMES.get(name, (name,))}
    roots = (Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt"))
    paths = set()
    for entry in Path("/usr/share/applications").glob("*.desktop"):
        config = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            config.read(entry, encoding="utf-8")
            app = config["Desktop Entry"]
            if app["Type"] != "Application" or _key(app["Name"]) not in names:
                continue
            command, *args = shlex.split(app["Exec"])
        except (KeyError, ValueError, configparser.Error):
            continue
        if any(arg not in ("%f", "%F", "%u", "%U") for arg in args):
            continue
        for root in roots:
            path = (root / command).resolve()
            if (
                path.is_relative_to(root)
                and path.is_file()
                and os.access(path, os.X_OK)
                and not _BLOCKED.search(path.name)
            ):
                paths.add(path)
    return _unique(paths)


def resolve(name: str, *, allow_missing=False) -> Path | None:
    """Resolve to a local executable without searching PATH, a URL or user files."""
    from .agent import UserError

    try:
        name = _name(name)
        if sys.platform == "win32":
            return _windows_app(name, allow_missing=allow_missing)
        if sys.platform == "darwin":
            return _mac_app(name)
        return _linux_app(name)
    except (OSError, ImportError, RuntimeError, KeyError, ValueError, TypeError):
        raise UserError("找不到可信的应用安装，请检查应用名称") from None


@lru_cache(maxsize=1)
def _win_api():
    import ctypes
    from ctypes import wintypes as win

    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    user.GetShellWindow.argtypes = ()
    user.GetShellWindow.restype = win.HWND
    user.IsIconic.argtypes = (win.HWND,)
    user.IsWindowVisible.argtypes = (win.HWND,)
    user.IsHungAppWindow.argtypes = (win.HWND,)
    user.AttachThreadInput.argtypes = (win.DWORD, win.DWORD, win.BOOL)
    user.GetForegroundWindow.restype = win.HWND
    user.ShowWindowAsync.argtypes = (win.HWND, ctypes.c_int)
    user.SetForegroundWindow.argtypes = (win.HWND,)
    user.GetWindowThreadProcessId.argtypes = (win.HWND, ctypes.POINTER(win.DWORD))
    kernel.OpenProcess.restype = win.HANDLE
    kernel.CloseHandle.argtypes = (win.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (
        win.HANDLE,
        win.DWORD,
        win.LPWSTR,
        ctypes.POINTER(win.DWORD),
    )
    return user, kernel


def _win_process(hwnd):
    import ctypes
    from ctypes import wintypes as win

    user, _ = _win_api()
    pid = win.DWORD()
    if not user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return None
    return _win_image(pid.value)


def _win_image(pid):
    import ctypes
    from ctypes import wintypes as win

    _, kernel = _win_api()
    process = kernel.OpenProcess(0x1000, False, pid)
    if not process:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        length = win.DWORD(len(buf))
        if kernel.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(length)):
            return pid, Path(buf.value)
    finally:
        kernel.CloseHandle(process)
    return None


def identity(hwnd):
    if sys.platform == "win32":
        return _win_process(hwnd)
    if sys.platform == "darwin":
        from AppKit import NSRunningApplication

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(hwnd)
        if app and app.executableURL():
            return hwnd, Path(str(app.executableURL().path()))
        return None
    from Xlib.display import Display

    display = Display()
    try:
        win = display.create_resource_object("window", hwnd)
        prop = win.get_full_property(display.intern_atom("_NET_WM_PID"), 0)
        if prop is not None and len(prop.value):
            pid = int(prop.value[0])
            return pid, Path(f"/proc/{pid}/exe").resolve()
    finally:
        display.close()
    return None


def _main_handles(gui):
    """List visible Windows app handles, including windows without a caption."""
    handles = []

    def visit(hwnd, _):
        try:
            if (
                gui.IsWindowVisible(hwnd)
                and gui.IsWindowEnabled(hwnd)
                and not gui.GetWindow(hwnd, 4)  # GW_OWNER
                and not gui.GetWindowLong(hwnd, -20) & (0x80 | 0x08000000)
            ):
                handles.append(hwnd)
        except gui.error:
            pass  # The window may disappear during enumeration.
        return True

    gui.EnumWindows(visit, None)
    return handles


def _candidates(executable):
    from . import windows

    if sys.platform != "win32":
        return windows.windows()
    import win32gui

    return [windows.Window(hwnd, executable.stem) for hwnd in _main_handles(win32gui)]


def _same_install(path, executable):
    # Some launchers hand off to the same binary in a numbered release directory.
    return path == executable or (
        path.name.casefold() == executable.name.casefold()
        and path.parent.parent == executable.parent
        and re.fullmatch(r"\d+(?:\.\d+)+", path.parent.name) is not None
    )


def _matching(executable, pid=None, *, first=False, exclude=(), browser=False):
    from .agent import UserError

    found = []
    for window in _candidates(executable):
        if window.handle in exclude:
            continue
        owner = identity(window.handle)
        if not owner or (pid is not None and pid != owner[0]):
            continue
        if _same_install(owner[1], executable):
            if executable.stem.casefold() == "explorer" and sys.platform == "win32":
                import win32gui

                try:
                    if win32gui.GetClassName(window.handle) not in (
                        "CabinetWClass",
                        "ExploreWClass",
                    ):
                        continue
                except win32gui.error:
                    continue
            if browser and sys.platform == "win32":
                from .running_apps import browser_frame

                if not browser_frame(window.handle):
                    continue
            # EnumWindows follows Z order. Foreground launches may reuse the
            # topmost verified window, while background operations need one target.
            if first:
                return window, owner
            found.append((window, owner))
    if len(found) > 1:
        from .desktop import foreground

        active = foreground()
        found = [pair for pair in found if pair[0].handle == active]
        if len(found) != 1:
            raise UserError("同一应用有多个窗口，请先选中要操作的窗口")
    return found[0] if found else None


def _spawn(exe, options):
    return subprocess.Popen(
        [str(exe), *options],
        cwd=exe.parent,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _check_owner(window, owner):
    from .agent import UserError

    if identity(window.handle) != owner:
        raise UserError("应用窗口已改变，请重新指定")


def _shell_surface(active):
    """An Explorer tray popup opened by our own request may temporarily take focus."""
    from . import shell_apps

    if sys.platform != "win32":
        return False
    import win32api
    import win32gui

    try:
        if win32gui.GetClassName(active) not in shell_apps._BARS + shell_apps._POPUPS:
            return False
        owner = identity(active)
        return bool(
            owner
            and owner[1] == Path(win32api.GetWindowsDirectory()) / "explorer.exe"
            and owner == identity(_win_api()[0].GetShellWindow())
        )
    except win32gui.error:
        return False


def _check_focus(original, target=None, *, after_shell=False):
    from .agent import FocusChanged
    from .desktop import foreground

    active = foreground()
    if active and active not in (original, target):
        if after_shell and _shell_surface(active):
            return active
        raise FocusChanged(original, active, "前台已切换，已停止唤起应用")
    return active


async def _wait_for_window(
    exe, *, process=None, studio=None, present=False, exclude=(), browser=False
):
    from .agent import UserError

    pid = process.pid if studio else None
    for delay in _window_checks(immediate=sys.platform == "win32" and not studio):
        if delay:
            await asyncio.sleep(delay)
        match = await asyncio.to_thread(
            _matching, exe, pid, first=present, exclude=exclude, browser=browser
        )
        if match and (not studio or studio.ready()):
            return match
        if process and process.poll() not in (None, 0):
            raise UserError("应用未能启动，请手动检查")


def _window_checks(*, immediate=True):
    """Look for a ready window first, then back off during a cold application start."""
    if immediate:
        yield from (0, 0.025, 0.05, 0.1)
    while True:
        yield 0.2


async def _settle(ready, timeout=0.2):
    """Skip the Windows transition delay once ready. The caller still verifies ownership."""
    for delay in (0.025, 0.05, timeout - 0.075):
        if ready():
            return
        await asyncio.sleep(delay)


async def _from_verified_icon(app, *, reuse_only=False):
    """No installation path was found. A verified shell action may reveal a running app.

    This path never spawns a process or redirects input. Accept only a matching
    foreground executable and a visible main window belonging to that PID.
    """
    from . import desktop, shell_apps
    from .agent import AppLookupError

    if not await shell_apps.reveal(app, None, running_only=reuse_only):
        raise AppLookupError("当前安装记录和任务栏都未匹配到应用，可尝试其他入口")
    stems = {_key(stem) for stem in _STEMS[app]}
    for delay in _window_checks():
        if delay:
            await asyncio.sleep(delay)
        hwnd = desktop.foreground()
        owner = identity(hwnd) if hwnd else None
        if not owner:
            continue
        pid, path = owner
        if path.suffix.casefold() != ".exe" or _key(path.stem) not in stems:
            continue
        match = await asyncio.to_thread(_matching, path, pid, first=True)
        if match and match[0].handle == hwnd and match[1] == owner:
            _check_owner(match[0], owner)
            if desktop.foreground() == hwnd:
                return match[0]


def _existing(app, exe):
    """Inspect the running desktop independently of the installation location."""
    from . import running_apps

    visible = _matching(exe, first=True) if exe else None
    path = exe if visible else running_apps.running_image(app, exe)
    if not path:
        return None, None
    if path != exe:
        visible = _matching(path, first=True)
    return path, running_apps.preferred_main(app, path, visible)


async def _restore_hidden(app, exe, match, original):
    """Prefer the app's native tray action, with the exact hidden frame as fallback."""
    from . import desktop, shell_apps
    from .agent import UserError

    target, owner = match
    user, _ = _win_api()
    _check_focus(original, target.handle)
    _check_owner(target, owner)
    if await shell_apps.reveal(app, exe, running_only=True):
        await _settle(lambda: user.IsWindowVisible(target.handle))
        if identity(target.handle) != owner:
            # Some apps recreate the top-level window on leaving the tray.
            candidate = await asyncio.to_thread(_matching, exe, owner[0], first=True)
            if candidate and candidate[0].handle == desktop.foreground():
                return candidate
    _check_owner(target, owner)
    if not user.IsWindowVisible(target.handle):
        _check_focus(original, target.handle, after_shell=True)
        user.ShowWindowAsync(target.handle, 5)  # SW_SHOW, preserve prior size and position
        await _settle(lambda: user.IsWindowVisible(target.handle))
        _check_owner(target, owner)
        if not user.IsWindowVisible(target.handle):
            raise UserError(f"{app} 已在运行，未能恢复原窗口")
    return target, owner


async def _desktop_target(app, exe, original, reuse_only):
    """Return executable, verified target and whether Explorer was already invoked."""
    from . import shell_apps
    from .agent import UserError

    if is_browser_name(app) and exe:
        # A browser can keep background processes alive after its last window closes.
        match = await asyncio.to_thread(_matching, exe, first=True, browser=True)
        if not match and reuse_only:
            raise UserError(f"未找到正在运行的 {app} 窗口")
        return exe, match, False
    running, match = await asyncio.to_thread(_existing, app, exe)
    exe = running or exe
    if match:
        if not _win_api()[0].IsWindowVisible(match[0].handle):
            match = await _restore_hidden(app, exe, match, original)
            return exe, match, True
        return exe, match, False
    _check_focus(original)
    if exe is None:
        window = await _from_verified_icon(app, reuse_only=reuse_only)
        owner = identity(window.handle)
        if not owner:
            raise UserError("应用窗口已改变，请重新指定")
        return owner[1], (window, owner), True
    if running or reuse_only:
        invoked = await shell_apps.reveal(app, exe, running_only=True)
    else:
        invoked = await shell_apps.reveal(app, exe)
    if invoked:
        return exe, await _wait_for_window(exe, present=True), True

    # An icon invocation can time out after dispatch. Recheck the desktop and
    # processes before allowing a cold launch, even if the UIA call returned false.
    path, match = await asyncio.to_thread(_existing, app, exe)
    if match:
        if not _win_api()[0].IsWindowVisible(match[0].handle):
            raise UserError(f"{app} 已在运行，未能恢复原窗口")
        return path, match, True
    _check_focus(original, after_shell=True)
    if running or path:
        raise UserError(f"{app} 已在运行，暂未找到可切换的窗口")
    if reuse_only:
        raise UserError(f"未找到正在运行的 {app}")
    return exe, None, True


async def _bring_forward(app, exe, match, original, *, after_shell, allow_shell):
    from . import desktop, shell_apps, windows
    from .agent import UserError

    target, owner = match
    if _check_focus(original, target.handle, after_shell=after_shell) != target.handle:
        _check_owner(target, owner)
        if sys.platform == "win32":
            # An application window may have no title at all. Only the handle
            # and verified process identity participate in this transition.
            def check():
                _check_owner(target, owner)
                return _check_focus(original, target.handle, after_shell=after_shell)

            active = await windows.present_window(target.handle, check, _win_api()[0])
            if not active and allow_shell:
                _check_owner(target, owner)
                if await shell_apps.reveal(app, exe, running_only=True):
                    await _settle(lambda: desktop.foreground() == target.handle)
                    match = await asyncio.to_thread(_matching, exe, owner[0], first=True)
                    if match:
                        target, owner = match
        else:
            await windows.activate(target)
    _check_owner(target, owner)
    # A window shown by a taskbar or tray click can finish activating a little
    # later. Wait for it without stealing focus again.
    for _ in range(5):
        if desktop.foreground() == target.handle:
            return target, owner
        await asyncio.sleep(0.2)
        _check_owner(target, owner)
    if desktop.foreground() == target.handle:
        return target, owner
    _check_focus(original, target.handle, after_shell=after_shell)
    raise UserError(f"{app} 已在运行，暂时无法切到前台")


async def _restore(app, match, original, *, present, after_shell):
    from .agent import UserError

    window, owner = match
    _check_owner(window, owner)
    if sys.platform != "win32":
        return
    user, _ = _win_api()
    if not user.IsIconic(window.handle):
        return
    if present:
        _check_focus(original, window.handle, after_shell=after_shell)
    user.ShowWindowAsync(window.handle, 9 if present else 4)
    await _settle(lambda: not user.IsIconic(window.handle), timeout=0.15)
    _check_owner(window, owner)
    if present and user.IsIconic(window.handle):
        raise UserError(f"{app} 仍处于最小化状态")


async def present_browser(exe, original, *, match=None, exclude=(), app="浏览器"):
    """Follow a replaced startup frame without relaunching or choosing an older window."""
    from . import desktop, running_apps
    from .agent import FocusChanged, UserError

    for delay in (0, 0.05, 0.12, 0.24, 0.4):
        if delay:
            await asyncio.sleep(delay)
        if match is None:
            match = await asyncio.to_thread(
                _matching, exe, first=True, exclude=exclude, browser=True
            )
            if not match:
                continue
        window, owner = match
        try:
            await _restore(app, match, original, present=True, after_shell=False)
            await _bring_forward(app, exe, match, original, after_shell=False, allow_shell=False)
            # A newly created frame may be destroyed during browser startup.
            await asyncio.sleep(0.055)
            _check_owner(window, owner)
            current = desktop.foreground()
            if current == window.handle and running_apps.browser_frame(window.handle):
                return window
            raise FocusChanged(window.handle, current, "浏览器前台已变化，已暂停输入")
        except UserError:
            current = identity(window.handle)
            if current and (current != owner or running_apps.browser_frame(window.handle)):
                # Never chase a recycled HWND or override an intervening user switch.
                raise
            match = None
    raise UserError("尚未找到可操作的浏览器主窗口")


async def open_app(
    name: str, *, creative=None, timeout=25, present=False, reuse_only=False, new_window=False
):
    """Reuse a verified window or launch once. Foreground presentation is explicit."""
    from . import desktop
    from .agent import UserError

    original = desktop.foreground() if present else None
    canonical = known_name(name)
    editor = creative is not None and canonical in ("Blender", "Photoshop")
    allow_icon = present and not editor and canonical in _STEMS and sys.platform == "win32"
    exe = await asyncio.to_thread(resolve, name, allow_missing=allow_icon)
    app = _name(name)
    studio = creative if editor and app == "Blender" else None
    shell_attempted = False
    try:
        async with asyncio.timeout(timeout):
            match = None
            is_browser = is_browser_name(app)
            browser_window = (
                present
                and new_window
                and not reuse_only
                and sys.platform == "win32"
                and is_browser
                and exe
            )
            exclude = set()
            if browser_window:
                exclude = {item.handle for item in await asyncio.to_thread(_candidates, exe)}
            elif present and sys.platform == "win32" and not studio:
                if exe is None and not allow_icon:
                    raise UserError("没有可核验的应用安装")
                exe, match, shell_attempted = await _desktop_target(app, exe, original, reuse_only)
            elif not studio or studio.blender_pid:
                pid = studio.blender_pid if studio else None
                match = await asyncio.to_thread(_matching, exe, pid, first=present)
            if not match:
                if reuse_only:
                    raise UserError(f"未找到正在运行的 {app}")
                if present:
                    _check_focus(original, after_shell=shell_attempted)
                options = studio.prepare_blender() if studio else []
                stem_low = exe.stem.lower()
                if browser_window and stem_low in (
                    "firefox",
                    "waterfox",
                    "librewolf",
                    "floorp",
                    "zen",
                ):
                    options = ["-new-window", "about:blank"]
                elif browser_window and stem_low in (
                    "chrome",
                    "msedge",
                    "brave",
                    "vivaldi",
                    "chromium",
                    "thorium",
                    "360chrome",
                    "360chromex",
                    "centbrowser",
                ):
                    options = ["--new-window", "about:blank"]
                process = _spawn(exe, options)
                match = await _wait_for_window(
                    exe,
                    process=process,
                    studio=studio,
                    present=present,
                    exclude=exclude,
                    browser=present and is_browser,
                )

            if present and is_browser and sys.platform == "win32":
                return await present_browser(exe, original, match=match, exclude=exclude, app=app)
            window, owner = match
            await _restore(app, match, original, present=present, after_shell=shell_attempted)
            if present:
                window, owner = await _bring_forward(
                    app,
                    exe,
                    match,
                    original,
                    after_shell=shell_attempted,
                    allow_shell=not shell_attempted and not studio,
                )
            if editor:
                creative.bind(app.lower(), window.handle, owner)
            return window
    except TimeoutError:
        raise UserError("应用已请求启动，未能确认唯一主窗口，请稍后重试") from None
    except (OSError, ImportError, RuntimeError):
        raise UserError("应用启动或窗口识别失败，请检查系统权限") from None
