"""Public browser navigation. Never accept a command line or a search URL from a frame."""

import re
from unicodedata import normalize
from urllib.parse import urlencode

from . import applications
from .preferences import KEY_PATTERN

HOME = "https://www.bing.com/"
BROWSERS = applications.BROWSER_NAMES
_GENERIC = {"默认浏览器", "系统默认浏览器", "浏览器", "browser", "default browser", "web browser"}
_WEB = re.compile(
    r"浏览器|网址|网页|网站|上网|官网|地址栏|https?://|在线|browser|website|webpage",
    re.IGNORECASE,
)
_OPEN = re.compile(
    r"打开|访问|进入|点开|启动|搜|查找|开一个|open\b|visit\b|search\b", re.IGNORECASE
)
_ACCOUNT = re.compile(
    r"退出|登出|注销登录|登录|登陆|重启|重新打开|log\s*(?:out|in)|sign\s*(?:out|in)|restart",
    re.IGNORECASE,
)


def web_request(text):
    return bool(_WEB.search(text) or any(applications.mentioned(text, app) for app in BROWSERS))


def opening(text):
    return bool(_OPEN.search(text))


def account_request(text):
    return bool(_ACCOUNT.search(text))


def is_browser(name: str | None) -> bool:
    """Return True when `name` identifies a recognized web browser (canonical, dynamic, or generic)."""
    if not isinstance(name, str) or not name.strip():
        return False
    return (
        name.strip().casefold() in _GENERIC
        or name.strip() in BROWSERS
        or applications.is_browser_name(name)
    )


def browser_alias(value):
    return is_browser(value)


def default_browser_request(text, app):
    """'Open a browser' authorizes the OS handler, not a model-selected installation."""
    return (
        browser_alias(app)
        and web_request(text)
        and opening(text)
        and not applications.switch_requested(text)
        and not any(applications.mentioned(text, name) for name in BROWSERS)
    )


_QUALIFIERS = re.compile(
    r"^(?:官方网站|官网|官方|网页版?|在线|游戏|网站|天气预报|预报|今日|今天|最新|实时|查询|价格|时间|"
    r"地址|电话|教程|攻略|方法|原因|简介|介绍|新闻|动态|行情|汇率|比分|结果|视频|回放|"
    r"official|online|game|website|weather|forecast|latest|today|guide|tutorial|video)$",
    re.IGNORECASE,
)
_QUALIFIER_AFFIX = re.compile(
    r"(?:官方网站|官网|官方|网页版?|在线|游戏|网站|预报|查询|最新|今日|实时|教程|攻略|"
    r"official|online|game|website|forecast|latest|today)$",
    re.IGNORECASE,
)
_SYNONYMS = (
    ("今日", "今天"),
    ("bilibili", "b站"),
    ("wechat", "微信"),
)
_STOP_CHARS = frozenset("的了是在有和与或帮我请把将去到个一这那你他她它吗呢吧啊呀哦嗯嘿嗨诶哎")


def _expanded_sources(source: str) -> str:
    variants = [source, source.replace("的", "")]
    for left, right in _SYNONYMS:
        if left in source:
            variants.append(source.replace(left, right))
        if right in source:
            variants.append(source.replace(right, left))
    return "\n".join(dict.fromkeys(variants))


def _user_terms(word, source):
    """Recognize unspaced CJK phrases composed of literal user-provided terms."""
    if word in source:
        return True
    stem = _QUALIFIER_AFFIX.sub("", word)
    if len(stem) >= 2 and stem != word and _user_terms(stem, source):
        return True
    if not re.fullmatch(r"[\u3400-\u9fff]{4,64}", word):
        return False
    # Each piece must be at least two characters. Never assemble arbitrary
    # text from unrelated individual characters scattered through history.
    ends = {0}
    for end in range(2, len(word) + 1):
        if any(end - start >= 2 and word[start:end] in source for start in ends):
            ends.add(end)
    return len(word) in ends


def _asr_near_match(word: str, source: str, *, anchored: bool) -> bool:
    """Allow 1-character ASR homophone normalization without accepting scrambled text."""
    n = len(word)
    if n < 2 or (n == 2 and not anchored) or not re.fullmatch(r"[\w.-]+", word):
        return False
    needed = n - 1
    for line in source.splitlines():
        for i in range(len(line) - n + 1):
            span = line[i : i + n]
            if any(ch.isspace() for ch in span):
                continue
            shared = [a for a, b in zip(word, span) if a == b]
            if len(shared) >= needed and any(ch not in _STOP_CHARS for ch in shared):
                return True
    return False


def _clean_query(query):
    if not isinstance(query, str) or not query.isprintable():
        raise ValueError
    query = " ".join(normalize("NFKC", query).split())
    if (
        not 1 <= len(query) <= 64
        or ".." in query
        or query.casefold().startswith("www.")
        or not re.fullmatch(r"[\w +#.·'’-]+", query)
        or KEY_PATTERN.search(query)
    ):
        raise ValueError
    return query


def _search_url(query):
    return HOME + "search?" + urlencode({"q": query})


def search_url(query, goal):
    """Allow public user terms, helpful search qualifiers, and ASR typo normalization."""
    query = _clean_query(query)
    source = _expanded_sources(normalize("NFKC", goal).casefold())
    lowered = query.casefold()
    if lowered in source or _user_terms(lowered, source) or _asr_near_match(
        lowered, source, anchored=False
    ):
        return _search_url(query)
    tokens = lowered.split()
    grounded = [t for t in tokens if _user_terms(t, source)]
    if grounded or any(_asr_near_match(t, source, anchored=bool(grounded)) for t in tokens):
        return _search_url(query)
    # Also accept compound queries where a grounded >=2-char user bigram is paired with qualifiers.
    stripped = re.sub(
        r"官方网站|官网|官方|网页版?|在线|游戏|网站|天气预报|预报|今日|最新|实时|查询|教程|"
        r"official|online|game|website|weather|forecast|latest|today",
        " ",
        lowered,
    )
    parts = [p for p in stripped.split() if len(p) >= 2]
    if parts and any(p in source or _user_terms(p, source) for p in parts):
        return _search_url(query)
    raise ValueError


def question_search(query, questions):
    """Keep user-grounded terms, ASR homophone fixes, and standard search qualifiers."""
    query = _clean_query(query)
    source = _expanded_sources(normalize("NFKC", "\n".join(questions)).casefold())
    raw_tokens = query.split()
    lowered = [w.casefold() for w in raw_tokens]
    anchored = any(_user_terms(w, source) for w in lowered if not _QUALIFIERS.fullmatch(w))
    terms = [
        word
        for word, low in zip(raw_tokens, lowered)
        if _user_terms(low, source)
        or (anchored and _QUALIFIERS.fullmatch(low))
        or _asr_near_match(low, source, anchored=anchored)
    ]
    if not terms:
        raise ValueError
    query = " ".join(terms)
    return query, _search_url(query)


def browser_key(obj):
    """Interpret only one exact browser keystroke, never a partial batch."""
    key = None
    if obj.get("action") == "key":
        key = obj.get("key")
    elif obj.get("action") == "sequence":
        match obj.get("commands"):
            case [["press", str(value)]]:
                key = value
    if isinstance(key, str):
        return {
            "ctrl+l": "address_bar",
            "cmd+l": "address_bar",
        }.get(key.lower())
    return None
