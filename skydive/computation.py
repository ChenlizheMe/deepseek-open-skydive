"""Run one model computation in a separate, time-limited interpreter."""

from collections import deque

from . import live_python
from .agent import UserError


async def run_python(proposal, session, screen):
    if not session.preferences.all_access:
        raise UserError("已禁用模型 Python")
    root = live_python.data_dir()
    lines = deque(maxlen=5)
    last_frame = None

    def present(scene):
        nonlocal last_frame
        last_frame = scene
        if not session.browser:
            session.canvas.display(screen, scene, session.preferences)
            session.island.raise_()

    try:
        exe = await live_python.ensure_python(root)
        # The source goes through stdin. No temporary source file is created.
        result = await live_python.run_file(
            exe,
            root / "calculation.py",
            proposal.python_code.encode("utf-8"),
            proposal.seconds,
            present,
            lines.append,
        )
    except TimeoutError:
        raise UserError("Python 超时，已停止") from None
    except RuntimeError as exc:
        raise UserError(str(exc)) from exc
    except (OSError, ValueError):
        raise UserError("Python 启动或输出失败，请检查本机环境") from None

    summary = " ".join(" ".join(lines).split())[-200:]
    if result:
        raise UserError(f"Python 执行失败 · {summary or result}")
    if last_frame is not None:
        if session.browser:
            await session.browser.display(last_frame, session.preferences)
        session.drawing = "Python"
    session.local_result = True
    return summary or "Python 运行完成"
