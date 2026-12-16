"""Local intent hints and bounded working state. Routing never executes an action."""

import re
from collections import deque
from dataclasses import dataclass, field
from time import monotonic

from . import applications, navigation, screenshots, video_intent
from .duration import seconds
from .preferences import KEY_PATTERN
from .scripts import ScriptError, desktop_key

_WAKE = re.compile(
    r"^\s*(?:sky[\s-]*dive|斯凯戴夫|斯凯代夫)[\s，,。.!！?？:：、;；…~]*", re.IGNORECASE
)
GREETING = re.compile(
    r"(?:你好[呀啊吗]?|您好|早上好|晚上好|在吗|嗨+|嘿+|哈[啰喽罗]|hello|hi|hey)"
    r"(?:[\s，,]*?(?:sky[\s-]*dive|斯凯戴夫|斯凯代夫))?[\s！!。，,.?？]*",
    re.IGNORECASE,
)
_CONVERSATIONAL = re.compile(
    r"^(?:"
    r"(?:嘿+|嗨+|哈[啰喽罗]|你好[呀啊吗]?|您好|早上好|晚上好|诶+|哎(?:呀|哟)?|唉+|呃+|嗯+|噢+|哦+|喔+|喂+)"
    r"[\s，,。.!！?？:：、;；…~]*"
    r"|(?:那个|就是说|对了)(?:[\s，,。.!！?？:：、;；…~]+|(?=请|麻烦|帮我|给我|帮忙|我想|我要|能|可|把|将|打|开|点|截|查|搜|看|问))"
    r"|(?:请问(?:一下)?|麻烦(?:你|您)?)(?:[\s，,。.!！?？:：、;；…~]+|(?=帮我|给我|能|可|把|将|今天|现在|这|那|哪|什|怎|为|多|有|是))"
    r"|(?:hey|hi|hello|okay|ok|um+|uh+|well|oh|ah)\b[\s，,。.!！?？:：、;；…~]*"
    r"|[\s，,。.!！:：、;；…~]+"
    r")+",
    re.IGNORECASE,
)
_STOP_RECORD = re.compile(
    r"^(?:请|麻烦|帮我)?(?:结束|停止|完成|整理|生成)(?:本次|这次)?(?:会议记录|会议纪要|会议摘要|轨迹记录|视频分析)[。！!]*$"
)
_VISUAL = re.compile(
    r"桌面|任务栏|菜单|托盘|指针|显示器|图标|桌布|壁纸|软件|操作电脑|desktop|taskbar|"
    r"窗口|屏幕|画面|按钮|鼠标|点击|拖动|键盘|焦点|聚焦|输入框|搜索框|文本框|地址栏|链接|标签页|选项卡|"
    r"这[个张份]|图中|标注|打开|截图|屏里|选中|网页|向[上下左右]|翻页|滚动|click|cursor|screen|window|focus",
    re.IGNORECASE,
)
_DEICTIC = re.compile(
    r"这(?!几天|两天|周|个?星期|个?月|年|会儿?|阵子|次|回|种|类|样(?:子|的话)?)"
    r"|那(?:是|个|些|里|儿|边|块|行|列|段|句|页|张|份|处|上面|下面|里面|旁边)"
    r"|它(?:涨|跌|是|在|的|有|显示|写|报|弹|卡|动|变|怎么|为什么|多少)"
    r"|(?:点|选|开|关|删|拖|移|看|读|复制|双击|单击)(?:一下|开|掉)?它"
    r"|(?:点|选|打开|点开|切到)第[一二两三四五六七八九十\d]+[个条项行页栏张]"
    r"|(?:上面|下面|左边|右边|左侧|右侧|左上|左下|右上|右下|中间|顶上|底部|里面|旁边)"
    r"(?:写|显示|有|是|的|那|这)"
    r"|当前|前台|报错|错误提示|弹窗|对话框|截图里|图中|图里|画面里|屏幕上|桌面上|窗口里|页面上"
    r"|(?:帮我|给我)?(?:看看|看下|看一眼|瞄一眼|读一下|识别一下)"
    r"|写的(?:啥|什么)|显示的(?:啥|什么)"
    r"|\b(?:this|that|these|those)\s+(?:error|window|page|screen|button|icon|chart|image|text|box|dialog|popup|line|code)\b"
    r"|\bwhat(?:'s| is)\s+(?:this|that|on (?:the |my )?screen|here)\b",
    re.IGNORECASE,
)
_TROUBLESHOOT = re.compile(
    r"怎么办[呀啊啦吧呢]*[。！!，,?？]*$"
    r"|^(?:请问)?(?:什么是|怎么|如何|怎样|为什么)(?!.*(?:这|那|当前|我的|看看|帮我(?:打开|点|关|截)))"
    r"|(?:打不开|连不上|闪退|卡死|没反应|蓝屏|黑屏).*(?:怎么办|怎么解决|怎么修|怎么弄|如何解决|为什么)",
    re.IGNORECASE,
)
_MEDIA_PLAY = re.compile(
    r"\bplay\s+(?:(?:the|a|an|some|my|this|that)\s+)?"
    r"(?:music|videos?|songs?|audio|tracks?|movies?|clips?|podcasts?|playlists?|episodes?|recordings?)\b",
    re.IGNORECASE,
)
_NON_GAME_MOVE = re.compile(
    r"鼠标|光标|指针|窗口|文件|目录|图标|图层|滑块|进度条|cursor|mouse|pointer|window|file|slider",
    re.IGNORECASE,
)
_SINGLE_MOVE = re.compile(
    r"(?:走|动|移)(?:一[步不部布]|1步)|下(?:一步棋|一子)|\b(?:make (?:a |one )?move|one move)\b",
    re.IGNORECASE,
)
_GAME = re.compile(
    r"游戏|打\s*(?:lol|英雄联盟|一局|一把|一盘|排位)|对局|一局|一把|(?<![古文游赏把好])玩(?!具|笑|偶|意|耍)"
    r"|走[上中下]路|补刀|出装|回城|打野|敌方|下棋|比赛中|gameplay"
    r"|\b(?:keep playing|auto[- ]?play)\b"
    r"|\bplay\s+(?:autonomously|automatically|continuously|for me|by yourself|on your own|"
    r"(?:the |a |this |that )?(?:game|round|match|turn|move|2048|chess|"
    r"\d+\b(?!\s*(?:songs?|videos?|tracks?|minutes?|seconds?|hours?))))",
    re.IGNORECASE,
)
_LONG = re.compile(
    r"直到|持续|一直|整局|一整[场局]|一把|一局|打完|自己(?:去|接着|继续)?玩|自行(?:去)?玩|"
    r"自主|自动(?:玩)?|继续玩|接着玩|玩到|玩下去|通关|结束为止|"
    r"\b(?:until|keep playing|autonomously|automatically|continuously|auto[- ]?play)\b",
    re.IGNORECASE,
)
_COMPUTE = re.compile(
    r"计算|求和|算(?:一[下算]|出)|阶乘|编程|代码|python|程序|脚本|calculate|factorial",
    re.IGNORECASE,
)
_CHAT = re.compile(
    r"^(?:谢谢|再见|聊会|你好吗|讲讲|你可以|你会|你叫什么|麻烦解释|请问|什么是|讲个|聊聊|你是|你能|介绍一下|帮我写一|翻译|解释一下|为什么|如何|怎么|what |who |why |explain )",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"^(?:请|麻烦|帮我|给我|请你|能不能)*(?:查询|查一下|查查|查一查|查下|搜一下|搜索|告诉我|我想知道)"
    r"|(?:怎么办|怎么样|怎样|如何|多少|在哪[儿里]?|几点|是什么|是啥|是谁|什么意思|有哪些|吗|呢)[呀啊啦了嘛吗呢吧]*[。！!，,]*$|[?？]$"
    r"|^(?:look up|find out|when|where|how|is|does|can)\b",
    re.IGNORECASE,
)
_MEETING = re.compile(r"会议|会中|开会|这场会|本次会|meeting", re.IGNORECASE)
_NOTES = re.compile(r"摘要|纪要|记录|总结|整理|minutes|summari[sz]e", re.IGNORECASE)
_HISTORY = re.compile(
    r"^(?:再|然后|继续|刚才|上次|把它|帮我加|接着|低一点|高一点|往|调|改成|加[个点]|还原|撤销|好[，, ]?再)"
)
_NEGATIVE = re.compile(r"不要|别再|不用|取消|禁止|无需|do not|don't", re.IGNORECASE)


def _is_game(text):
    if _MEDIA_PLAY.search(text):
        return False
    if _GAME.search(text):
        return True
    return bool(_SINGLE_MOVE.search(text) and not _NON_GAME_MOVE.search(text))


def clean(text):
    woken = _WAKE.sub("", text).strip()
    if not woken or GREETING.fullmatch(woken):
        return woken
    stripped = _CONVERSATIONAL.sub("", woken).strip()
    if stripped:
        after_wake = _WAKE.sub("", stripped).strip()
        if after_wake:
            stripped = _CONVERSATIONAL.sub("", after_wake).strip() or after_wake
    return stripped if stripped else woken.strip(" \t，,。.!！?？:：、;；…~")


_KEY_REQUEST = re.compile(
    r"(?:按|敲|点按|\bpress\s+|\btap\s+)(?:下|一下|一次|一回)?\s*"
    r"(?P<key>[a-z0-9_+ -]+|[↑↓←→]|(?:方向|向)?[上下左右](?:方向|箭头)?|回车|回撤|空格|空一格|换行|退格|退一格|删除|制表)"
    r"\s*(?:键)?(?:一下|一次|一回|一次就好|\s+once)?[吧啊。.!！ ]*$",
    re.IGNORECASE,
)
_KEY_NAMES = {
    "上": "up",
    "下": "down",
    "左": "left",
    "右": "right",
    "↑": "up",
    "↓": "down",
    "←": "left",
    "→": "right",
    "回车": "enter",
    "回撤": "enter",
    "换行": "enter",
    "空格": "space",
    "空一格": "space",
    "退格": "backspace",
    "退一格": "backspace",
    "删除": "delete",
    "制表": "tab",
}


def requested_key(text):
    """A bare key press has a one-input budget, independent of the target app."""
    match = _KEY_REQUEST.search(text)
    if not match or _LONG.search(text) or _NEGATIVE.search(text):
        return ""
    prefix = text[: match.start()]
    if re.search(
        r"连续|连$|重复|不停|多次|循环|每隔|按|敲|别|不许|如果|怎么|如何|翻译|输入|写|秒|分钟",
        prefix,
    ):
        return ""
    key = match["key"].strip().casefold().removesuffix(" once")
    key = re.sub(r"方向|箭头|向", "", key)
    try:
        return desktop_key(_KEY_NAMES.get(key, key))
    except ScriptError:
        return ""


def is_steering(text: str, *, playing: bool) -> bool:
    """Keep explicit in-task refinements, default to a fresh goal elsewhere."""
    if re.match(r"^(顺便|顺手|同时|继续|在此基础上|also\b|while you're)", text, re.IGNORECASE):
        return True
    return playing and not re.match(
        r"^(?:(?:请|帮我|给我|替我)\s*)*(?:打开|启动|切换|搜索|查[找询]|新建|换个|发给|"
        r"open\b|launch\b|switch\b|search\b)", text, re.IGNORECASE
    )


def redirects_play(text):
    cleaned = clean(text)
    return bool(
        cleaned
        and not re.search(
            r"退出|取消|停止|后台|前台|别动|别玩了|不要抢|换个任务|别做这个", cleaned
        )
    )


def finish_recording(text):
    return bool(_STOP_RECORD.fullmatch(clean(text)))


def asks_for_delivery(text):
    match = re.search(r"(?:微信|wechat)", text, re.IGNORECASE)
    return bool(
        match
        and "文件传输助手" in text
        and re.search(
            r"(?:发(?:送)?|传|投递)(?:文件)?(?:给|至|到)?(?:微信(?:的)?)?[「“\" ]*文件传输助手",
            text,
        )
        and not _NEGATIVE.search(text)
        and not re.search(r"[?？]|是否|能否|怎么|如何", text)
    )


@dataclass(frozen=True)
class Task:
    kind: str
    subject: str = ""
    continuous: bool = False
    duration: int = 0
    single: bool = False
    prepare_play: bool = False
    key: str = ""

    @property
    def fast(self):
        return self.kind == "play"

    @property
    def local(self):
        return self.kind in {"greet", "launch", "screenshot"}


def choose(text, *, studio="", hint="", previous=""):
    """Keep unambiguous local requests and social turns out of the screenshot path."""
    text = clean(text)
    if GREETING.fullmatch(text):
        return Task("greet")
    if screenshots.local_request(text):
        return Task("screenshot")
    if (
        _MEETING.search(text)
        and _NOTES.search(text)
        and not _NEGATIVE.search(text)
        and not _CHAT.search(text)
        and not re.search(
            r"[?？]|上次|昨天|已结束|历史会议|如何|怎么|能否|可不可以|是否|发送.*已有|取消|不用|结束会议纪要",
            text,
        )
        and re.search(
            r"帮我|记录一下|开始|做[个份]?会议|记[一下]|生成|直到|跟踪|持续|开会时|从现在|take notes|record|summari[sz]e",
            text,
            re.IGNORECASE,
        )
    ):
        return Task("meeting")
    app = applications.launch_target(text)
    if app and applications.local_request(text):
        return Task("launch", app)
    if video_intent.requested(text):
        return Task("video")
    key = requested_key(text)
    if key:
        return Task("desktop", app or "", single=True, key=key)
    if app in ("Blender", "Photoshop"):
        return Task("creative", app)
    game = _is_game(text)
    if (
        studio
        and not game
        and not app
        and (
            _HISTORY.search(text)
            or re.search(r"建模|屋顶|曝光|对比度|亮度|图层|立方体|四面墙|模型上", text)
        )
    ):
        return Task("creative")
    visual_blocked = bool(_DEICTIC.search(text)) or (
        bool(_VISUAL.search(text)) and not _TROUBLESHOOT.search(text)
    )
    if (
        not app
        and not (game and re.search("帮我|请玩|帮忙|替我", text))
        and (
            hint == "chat"
            or _CHAT.search(text)
            or _QUESTION.search(text)
            or (
                previous == "chat"
                and not (_COMPUTE.search(text) or game or _HISTORY.search(text))
                and not re.search(
                    r"^(?:帮我|给我|请|把|将|操作|运行|关闭|关掉|退出|切(?:换|到|回|过去|回去)|"
                    r"启动|打开|点|选|双?击|按|敲|输入|写|填|聚焦|定位|滚|翻|滑|拉|拖|移|保存|发送|复制|粘贴)",
                    text,
                )
            )
        )
        and not visual_blocked
    ):
        return Task("chat")
    if not app and _COMPUTE.search(text) and not visual_blocked and not game:
        return Task("compute")
    play = (
        (hint == "play" and not _MEDIA_PLAY.search(text))
        or game
        or (
            previous == "play"
            and bool(_HISTORY.search(text) or re.search("再来|好[，,]?再|换个方向|走一步", text))
        )
    )
    preparing = navigation.opening(text) and play
    if preparing:
        # A game mentioned as a destination does not itself authorize gameplay.
        play = bool(
            re.search(
                r"玩(?!具|笑|偶|意)|打(?:一|这)|对局|开局|(?:走|动|移)一[步不部布]|"
                r"\b(?:play|make (?:a |one )?move|one move)\b",
                text,
                re.IGNORECASE,
            )
        ) and not bool(_MEDIA_PLAY.search(text))
    continuous = bool(_LONG.search(text)) and (play or "操作" in text)
    duration = int(seconds(text, maximum=7200)) if play else 0
    if duration:
        continuous = True
    single = (
        play
        and not continuous
        and bool(
            _SINGLE_MOVE.search(text)
            or re.search(
                r"一步|一次|玩一下|动一下|按一下|(?:玩|走|移|动)一[不部布][。！! ]*$",
                text,
                re.IGNORECASE,
            )
        )
    )
    return Task(
        "play" if play and not preparing else "desktop",
        app or "",
        continuous=continuous,
        duration=duration,
        single=single,
        prepare_play=play and preparing,
    )


def _brief(value, limit=130):
    return KEY_PATTERN.sub("…", str(value))[:limit]


@dataclass
class RunState:
    """Evidence from one task. No extra language-model call to compress a long trace."""

    task: Task
    recent: deque = field(default_factory=lambda: deque(maxlen=5))
    milestones: deque = field(default_factory=lambda: deque(maxlen=6))
    anchor: str = ""
    last_effect: str = ""
    failed: deque = field(default_factory=lambda: deque(maxlen=3))
    started: float = field(default_factory=monotonic)
    last_view: bytes = b""
    unchanged: int = 0
    turns: int = 0
    last_latency: float = 0
    repairs: deque = field(default_factory=lambda: deque(maxlen=3))
    consecutive_errors: int = 0
    focus_event: dict | None = None

    def focus_changed(self, previous, current, stage, inputs, *, control=False):
        """Coalesce short focus transitions until the planner gets a fresh desktop frame."""

        def label(handle):
            if not handle:
                return "暂无前台"
            return applications.foreground_name(handle) or "其他窗口"

        event = self.focus_event
        self.focus_event = {
            "类型": "控件焦点变化" if control else "前台窗口变化",
            "之前": event["之前"] if event else label(previous),
            "当前": label(current),
            "阶段": event["阶段"] if event else stage,
            "已发出输入": event["已发出输入"] if event else inputs,
        }
        # An application change says nothing about the success of the last input.
        self.last_view = b""
        self.unchanged = 0

    def repair(self, reason):
        """Replan only undispatched actions. Keep failed attempts out of successful history."""
        self.consecutive_errors += 1
        self.repairs.append(_brief(reason))
        return self.consecutive_errors <= 2

    def failure_summary(self, reason):
        actions = "、".join(item["action"] for item in self.recent)
        progress = f"已执行 {actions}，需重新核实。 " if actions else ""
        return _brief(f"未完成。{progress}{reason}", 160)

    def view(self, signature, *, transient=False):
        if self.last_view and signature:
            equal = self.last_view == signature or (
                len(signature) == len(self.last_view)
                and sum(abs(a - b) > 10 for a, b in zip(signature, self.last_view))
                < max(2, len(signature) // 200)
            )
            if transient:
                equal = False
            self.unchanged = self.unchanged + 1 if equal else 0
            if self.recent:
                previous = self.recent[-1]
                if self.task.fast and previous["action"] not in ("wait", "done"):
                    signal = (
                        previous.get("code") or f"{previous['action']} {previous.get('point', '')}"
                    )
                    if equal:
                        self.failed.append(signal)
                    else:
                        self.last_effect = signal
                        if signal in self.failed:
                            self.failed.remove(signal)
                self.recent[-1]["反馈"] = (
                    "画面近似不变，核实局部变化或等待状态"
                    if equal
                    else "画面已变化，检查目标是否达成"
                )
        self.last_view = signature

    def remember(self, proposal):
        if proposal.action != "wait":
            self.consecutive_errors = 0
        self.turns += 1
        record = proposal.record()
        record = {key: value for key, value in record.items() if value}
        record["message"] = _brief(proposal.message)
        self.recent.append(record)
        if proposal.checkpoint and (
            not self.milestones or proposal.checkpoint != self.milestones[-1]
        ):
            self.milestones.append(_brief(proposal.checkpoint))
            if not self.anchor:
                self.anchor = self.milestones[-1]
        elif self.turns % 5 == 0:
            self.milestones.append(f"第{self.turns}步 {_brief(proposal.message, 64)}")

    def packet(self):
        return {
            **({"焦点事件": self.focus_event} if self.focus_event else {}),
            "当前步": self.turns + 1,
            "未执行的尝试": list(self.repairs),
            "纠错": self.consecutive_errors,
            "最近有画面变化的输入": self.last_effect,
            "画面未明显变化的输入": list(self.failed),
            "已用秒": int(monotonic() - self.started),
            "进展摘要": (
                [self.anchor] if self.anchor and self.anchor not in self.milestones else []
            )
            + list(self.milestones),
            "连续静帧": self.unchanged,
            "上次看图往返毫秒": round(self.last_latency * 1000),
            "目标持续": self.task.continuous,
            "只做一步": self.task.single,
            "目标按键": self.task.key,
        }
