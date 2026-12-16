"""Execute focused requests without entering the general screenshot and action loop."""

import asyncio
import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from . import applications, desktop, harness, window_target, windows
from .agent import Proposal, UserError
from .computation import run_python
from .narrator import initial_brief


async def _approve(flow, message):
    if not flow.prefs.all_access:
        await flow.session._approve(flow.screen, Proposal("notice", message))
    await flow.pace.checkpoint()


async def _launch(flow, route):
    if flow.browser or not applications.requested(flow.transcript, route.subject):
        raise UserError("请在桌面明确指定要启动的应用")
    await _approve(flow, f"打开 {route.subject}")
    await flow.launch(route.subject)


async def _question(flow):
    """Answer directly or hand a single public search to the normal visual loop."""
    flow.status(initial_brief(flow.transcript))
    answer = await flow.agent.answer(flow.transcript)
    if isinstance(answer, str):
        return answer
    if not isinstance(answer, Proposal) or answer.action != "open_url" or not answer.url:
        raise UserError("未能识别查询请求")
    await _approve(flow, answer.preview)
    flow.status(answer.summary)
    flow.web_task = True
    if flow.browser:
        await flow.browser.open()
        await flow.browser.execute(answer, flow.progress)
    else:
        desktop.open_url(answer.url)
    flow.state.remember(answer)
    if not flow.browser and not await flow.follow_browser():
        flow.command_result = "已提交查询，浏览器前台尚未确认，先核实新画面"
    return None


async def _edit(flow):
    studio = flow.session.creative
    state = await studio.inspect(hwnd=flow.focus)
    frames = ()
    if state.get("app") == "photoshop":
        frames = (await flow.sample(),)
    flow.status("正在规划本次修改")
    proposal = await flow.agent.studio_plan(flow.transcript, state, frames)
    if not proposal.edit:
        return proposal.message
    await flow.review(proposal, None)
    return await studio.apply(proposal.edit, hwnd=flow.focus)


async def _meeting(flow, stop):
    from .meeting import record_meeting

    if sys.platform != "win32" or flow.browser:
        raise UserError("会议音频记录需要 Windows 输出设备和会议窗口")
    target = flow.focus
    if "腾讯会议" in flow.transcript:
        target = windows.find_window("腾讯会议").handle
    source = window_target.bind(target, flow.session.pointer) if target else None
    if not source:
        raise UserError("请先选中正在开会的窗口")
    await _approve(flow, "记录会议窗口和输出设备上的全部声音，分段发送给 DeepSeek")
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    if not folder:
        raise UserError("无法定位文档目录")
    handle = ctypes.c_void_p(source.hwnd)

    async def capture():
        frame = await source.capture()
        return await asyncio.to_thread(frame.jpeg, 1120)

    flow.status("会议记录中 · 当前窗口和系统播放声音 · Esc 取消")
    result = await record_meeting(
        flow.agent,
        flow.transcript,
        capture,
        is_open=lambda: bool(ctypes.windll.user32.IsWindow(handle)),
        stop=stop,
        progress=flow.status,
        directory=Path(folder) / "Open Skydive",
    )
    saved = f"{result.reason} · 已保存 {result.path}"
    if not result.complete or not harness.asks_for_delivery(flow.transcript):
        return saved
    from .delivery import send_to_helper

    try:
        await _approve(flow, "通过微信发送本次纪要给文件传输助手")
        flow.status("正在核对微信文件传输助手")
        receipt = await send_to_helper(result.path)
    except UserError as exc:
        return f"{exc} · {saved}"
    return f"{receipt} · {saved}"


async def _capture_task(flow, kind):
    if not flow.prefs.watch:
        raise UserError("连续观察已在设置中关闭")
    session = flow.session
    session.exported_capture = True
    stop = asyncio.Event()
    session.finish_event = stop
    try:
        if kind == "meeting":
            return await _meeting(flow, stop)
        from .video_tasks import run_video

        await _approve(flow, "分析视频或当前屏幕，按需发送关键帧并在本机保存轨迹")
        return await run_video(
            flow.agent, flow.transcript, progress=flow.status, capture=flow.sample, stop=stop
        )
    finally:
        if session.finish_event is stop:
            session.finish_event = None


async def dispatch(flow):
    route = flow.session.route
    if route.kind == "greet":
        return "你好，我在。"
    if route.kind == "chat":
        return await _question(flow)
    if route.kind == "compute":
        flow.status(initial_brief(flow.transcript))
        proposal = flow.restrict(await flow.agent.compute(flow.transcript))
        if proposal.action == "python":
            return await run_python(proposal, flow.session, flow.screen)
        return proposal.message
    if route.kind in ("meeting", "video"):
        return await _capture_task(flow, route.kind)
    if route.subject:
        await _launch(flow, route)
    elif route.kind == "desktop" and not flow.browser and flow.prefs.handoff:
        target = applications.operation_target(flow.transcript)
        if target and target != "浏览器":
            await _approve(flow, f"切换到 {target}")
            await flow.launch(target, reuse_only=not flow.needs_launch())
    if route.kind == "launch":
        return f"已打开 {route.subject}"
    if route.kind == "creative":
        return await _edit(flow)
    return None
