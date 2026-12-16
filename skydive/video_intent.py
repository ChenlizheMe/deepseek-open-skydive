"""Recognize explicit video requests without loading the media or UI stack."""

import re

EXTENSIONS = "mp4 m4v mkv mov webm avi mpg mpeg ogv wmv flv ts"
VIDEO_PATH = re.compile(
    r"""(?P<file>(?:[a-z]:[\\/]|/)[^\r\n"'“”<>|?*]*?\.(?:"""
    + "|".join(EXTENSIONS.split())
    + r"))(?![a-z0-9])",
    re.IGNORECASE,
)
_VIDEO = re.compile(
    r"视频|录像|录屏|短片|影片|视频片段|\b(?:video|clip|footage|movie)\b", re.IGNORECASE
)
_ANALYSIS = re.compile(
    r"分析|理解|总结|概括|解读|描述|讲解|看懂|梳理|看一下|发生了什么|讲了什么|讲的(?:什么|啥)"
    r"|说的(?:什么|啥)|演的?(?:什么|啥)|拍的?(?:什么|啥)|里面有什么|内容是什么"
    r"|\b(?:analy[sz]e|summari[sz]e|describe|explain|understand|what happens)\b",
    re.IGNORECASE,
)
_BALL = re.compile(r"网球|球路|小球|\b(?:tennis|ball)\b", re.IGNORECASE)
_TRACK = re.compile(
    r"轨迹|球路|追踪|跟踪|运动路径|\b(?:track|tracking|trajectory|trail)\b", re.IGNORECASE
)
PICK = re.compile(
    r"(?:选择|选取|挑选|选个|选一|导入|选本地|从本地选).{0,8}(?:文件|视频)|\b(?:choose|select|pick)\b.{0,20}\b(?:video|file)\b",
    re.IGNORECASE,
)
MOVIE = re.compile(
    r"(?:导出|生成|保存|输出)(?:为|成)?(?:一段|一个)?(?:带有?|含有?)?(?:网球|球的?)?(?:轨迹|球路)?的?(?:视频|影片|mp4)(?!里|中|的)"
    r"|(?:export|save|render).{0,25}(?:video|mp4)",
    re.IGNORECASE,
)


def tracking(text):
    if re.search(
        r"比分|赛程|排名|\b(?:score|rankings?|schedule)\b", text, re.IGNORECASE
    ) and not re.search(r"轨迹|球路|trajectory|trail", text, re.IGNORECASE):
        return False
    target = _BALL.search(text) or (_VIDEO.search(text) and re.search(r"球的?(?:运动)?轨迹", text))
    return bool(target and _TRACK.search(text))


def requested(text):
    """Ordinary player controls, filenames alone and unrelated motion stay in the planner."""
    if not text or re.search(
        r"(?:不要|别(?!的|人)|不用|停止|取消).{0,8}(?:分析|追踪|跟踪|总结|轨迹)"
        r"|(?:点击|按下|点开).{0,16}(?:按钮|菜单|选项|图标)"
        r"|^(?:请问)?(?:什么是|怎么|如何|怎样|how (?:to|do I)|what is)"
        r"|\b(?:don't|do not|cancel|stop)\b.{0,20}(?:analy[sz]|track|summari[sz])",
        text,
        re.IGNORECASE,
    ):
        return False
    goal = VIDEO_PATH.sub("视频", text)
    return tracking(goal) or bool(_VIDEO.search(goal) and _ANALYSIS.search(goal))
