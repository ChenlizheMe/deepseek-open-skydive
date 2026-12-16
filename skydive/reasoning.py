"""Separate real-time decisions from bounded, deliberate reasoning."""

import re

# Reasoning and the returned JSON share the same max_tokens limit.
MAX_TOKENS = 3072
ADVICE_TOKENS = 512
_BUDGET = {"none": 0, "low": 384, "high": 1024}
_ANALYSIS = re.compile(
    r"分析|规划|推导|论证|比较|对比(?!度)|诊断|推理|maximum reasoning|\b(analy[sz]e|plan|compare|diagnose|prove)\b",
    re.IGNORECASE,
)
_JOIN = re.compile(
    r"然后|接着|(?<=\S)再|最后|同时|如果|否则|\b(then|until|unless|otherwise)\b", re.IGNORECASE
)
_ADJUST = re.compile(r"高一点|低一点|调高|调低|降低|拉高|亮度|对比度|曝光|饱和度|撤销|还原")


def _needs_recovery(state: dict) -> bool:
    if not state or state.get("本步已输入"):
        return False
    if state.get("连续静帧", 0) >= 2:
        return True
    if state.get("纠错") or state.get("未执行的尝试") or state.get("焦点事件"):
        return True
    if state.get("重试次数", 0) >= 1:
        return True
    last_exec = str(state.get("上段执行", ""))
    feedback = str(state.get("反馈", ""))
    return "上次未执行" in last_exec or "上次未执行" in feedback or "没有执行" in feedback


def _complex_goal(goal: str) -> bool:
    if not goal:
        return False
    if _JOIN.search(goal) or _ANALYSIS.search(goal):
        return True
    if re.search(r"重新登[录陆]|重启|筛选|汇总|统计|核对.*并", goal):
        return True
    return goal.count("，") + goal.count(",") >= 2 and len(goal) >= 24


def choose(text, *, fast=False, progress=None, retry=False, planning=False):
    """Non-interactive tasks and recovery turns can spend extra tokens on analysis."""
    progress = progress or {}
    if retry or _needs_recovery(progress):
        return "low"
    if fast:
        return "none"
    if progress.get("当前步", 1) != 1:
        return "low" if len(_JOIN.findall(text)) >= 2 else "none"
    if _ANALYSIS.search(text):
        return "high"
    if len(_JOIN.findall(text)) >= 2 or len(text) >= 160:
        return "low"
    if planning and not _ADJUST.search(text):
        return "low"
    return "none"


def visual(payload, *, fast):
    """Keep effort='none' on routine real-time turns; escalate to 'low' on stalls, repairs, or complex turns."""
    state = payload.get("工作记忆", {})
    if state.get("本步已输入"):
        return "none"
    if "格式反馈" in payload or _needs_recovery(state):
        return "low"
    if fast:
        return "none"
    goal = payload.get("用户口述") or payload.get("目标") or ""
    steering = state.get("临时要求", "")
    if steering and (_complex_goal(steering) or re.search(r"不对|改成|不要|换个|重新", steering)):
        return "low"
    if state.get("当前步", 1) > 1:
        return "low" if len(_JOIN.findall(goal)) >= 2 else "none"
    if state.get("准备游戏") or _complex_goal(goal):
        return "low"
    return "none"


def intent(text, *, active=False):
    """Spend a small budget on ambiguous questions and changes to active tasks."""
    if active or _JOIN.search(text) or re.search(r"[?？]|怎么样|如何|改成|不对|刚才|上次", text):
        return "low"
    return "none"


def options(effort, tokens, *, ceiling=MAX_TOKENS):
    return {
        "thinking": {"type": "disabled" if effort == "none" else "enabled"},
        "reasoning_effort": effort,
        "max_tokens": min(MAX_TOKENS, ceiling, tokens + _BUDGET[effort]),
    }
