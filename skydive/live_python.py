"""Child processes for local files and All-mode Python. A venv isolates packages, not OS privileges."""

import asyncio
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QStandardPaths, QTimer, Signal

from .drawing import parse_scene
from .preferences import KEY_PATTERN

MAX_SOURCE_BYTES = 512 * 1024
FRAME_PREFIX = "SKYDIVE_FRAME "

EXAMPLE = """# Save to refresh the overlay. Esc stops both the program and the file watcher.
import math
import time
from skydive_draw import frame

for index in range(300):
    phase = math.tau * index / 100
    x = round(500 + math.cos(phase) * 85)
    y = round(440 + math.sin(phase) * 150)
    frame(
        "sheet(370,215,260,450,'paper')",
        "ring(500,440,175,'ink')",
        "ticks(500,440,175,36,'ink')",
        f"line(500,440,{x},{y},'red')",
        "disk(500,440,9,'ink')",
        "text(370,700,18,'Live Python','white')",
    )
    time.sleep(0.1)
"""

# This bootstrap runs in the child. The UI process only accepts declarative frames.
BOOTSTRAP = r"""
import json
import sys
import types
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
path = Path(sys.argv[1])
source = sys.stdin.buffer.read()
sys.path.insert(0, str(path.parent))

def frame(*calls):
    print("SKYDIVE_FRAME " + json.dumps("\n".join(calls)), flush=True)

module = types.ModuleType("skydive_draw")
module.frame = frame
sys.modules["skydive_draw"] = module
sys.argv = [str(path)]
exec(compile(source, str(path), "exec"), {"__name__": "__main__", "__file__": str(path)})
"""


def data_dir():
    root = Path(
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    )
    return root / "python"


def interpreter(root):
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def base_python():
    if "__compiled__" not in globals() and not getattr(sys, "frozen", False):
        return [sys.executable]
    if os.name == "nt" and shutil.which("py"):
        return [shutil.which("py"), "-3"]
    for name in ("python3", "python"):
        exe = shutil.which(name)
        if exe and "WindowsApps" not in exe:
            return [exe]
    raise RuntimeError("请先安装 Python 3.11 或更高版本")


async def launch(*args, cwd, stdin=None):
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"DEEPSEEK_API_KEY", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"}
    }
    return await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        stdin=stdin or asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )


class WindowsJob:
    """Keep descendants in one job, even if they inherit the script's output pipe."""

    def __init__(self, pid):
        import ctypes
        from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = (LPVOID, LPCWSTR)
        api.CreateJobObjectW.restype = HANDLE
        api.OpenProcess.argtypes = (DWORD, BOOL, DWORD)
        api.OpenProcess.restype = HANDLE
        api.AssignProcessToJobObject.argtypes = (HANDLE, HANDLE)
        api.TerminateJobObject.argtypes = (HANDLE, DWORD)
        api.CloseHandle.argtypes = (HANDLE,)
        self.api = api
        self.job = api.CreateJobObjectW(None, None)
        if not self.job:
            raise ctypes.WinError(ctypes.get_last_error())
        # The bootstrap waits for its stdin, so assignment precedes any user code.
        process_set_quota = 0x0100
        process_terminate = 0x0001
        child = api.OpenProcess(process_set_quota | process_terminate, False, pid)
        try:
            if not child or not api.AssignProcessToJobObject(self.job, child):
                error = ctypes.get_last_error()
                api.CloseHandle(self.job)
                raise ctypes.WinError(error)
        finally:
            if child:
                api.CloseHandle(child)

    def terminate(self):
        self.api.TerminateJobObject(self.job, 1)
        self.api.CloseHandle(self.job)


async def finish(process, job=None):
    if job is not None:
        job.terminate()
    elif os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.communicate()


async def ensure_python(root):
    exe = interpreter(root)
    ready = root / ".venv/.ready"
    if exe.is_file() and ready.is_file() and (root / ".venv/pyvenv.cfg").exists():
        return exe
    root.mkdir(parents=True, exist_ok=True)
    process = await launch(*base_python(), "-I", "-m", "venv", str(root / ".venv"), cwd=root)
    try:
        await asyncio.wait_for(process.communicate(), 90)
    finally:
        if process.returncode is None:
            await finish(process)
    if process.returncode or not exe.is_file():
        raise RuntimeError("虚拟环境创建失败，请检查 Python 和 venv")
    ready.touch()
    return exe


async def run_file(exe, path, content, seconds, present, output):
    process = await launch(
        str(exe),
        "-I",
        "-u",
        "-c",
        BOOTSTRAP,
        str(path),
        cwd=path.parent,
        stdin=asyncio.subprocess.PIPE,
    )
    job = None
    try:
        if os.name == "nt":
            job = WindowsJob(process.pid)
        async with asyncio.timeout(seconds):
            process.stdin.write(content)
            await process.stdin.drain()
            process.stdin.close()
            while raw := await process.stdout.readline():
                text = raw.decode("utf-8", "replace").rstrip()
                if text.startswith(FRAME_PREFIX):
                    try:
                        source = json.loads(text.removeprefix(FRAME_PREFIX))
                    except RecursionError:
                        raise ValueError("绘图消息嵌套过深") from None
                    if not isinstance(source, str):
                        raise ValueError("绘图消息不是文本")
                    scene = parse_scene(KEY_PATTERN.sub("[已隐藏]", source))
                    present(scene)
                    await asyncio.sleep(0.05)
                else:
                    output(KEY_PATTERN.sub("[已隐藏]", text)[:240])
                    await asyncio.sleep(0.01)
            return await process.wait()
    finally:
        await finish(process, job)


class LivePython(QObject):
    status = Signal(str)
    output = Signal(str)
    stopped = Signal()

    def __init__(self, present, root=None):
        super().__init__()
        self.root = root or data_dir()
        self.present = present
        self.path = None
        self.hot = False
        self._reload_retries = 0
        self.digest = None
        self.job = None
        self.execution = asyncio.Lock()
        self.watcher = QFileSystemWatcher(self)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(350)
        self.debounce.timeout.connect(self.reload)
        self.watcher.fileChanged.connect(self.schedule)
        self.watcher.directoryChanged.connect(self.schedule)

    def sample(self):
        folder = self.root / "scripts"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "orbit.py"
        if not path.exists():
            path.write_text(EXAMPLE, encoding="utf-8")
        return path

    def schedule(self, _):
        if self.path:
            self.debounce.start(350)

    def start(self, path, seconds, hot):
        self.stop()
        path = Path(path)
        if path.is_symlink() or path.suffix.lower() != ".py" or not path.is_file():
            raise ValueError("请选择 Python 文件")
        self.path = path.resolve(strict=True)
        self.hot = hot
        self._reload_retries = 0
        self.seconds = seconds
        self.digest = None
        if hot and self.watcher.addPaths([str(self.path.parent), str(self.path)]):
            self.stop()
            raise OSError("无法监听脚本文件")
        self.reload()

    def reload(self):
        path = self.path
        if not path:
            return
        try:
            if path.is_symlink():
                raise ValueError
            if not path.exists():
                raise FileNotFoundError
            if not path.is_file() or path.resolve(strict=True) != path:
                raise ValueError
            with path.open("rb") as source:
                content = source.read(MAX_SOURCE_BYTES + 1)
            if len(content) > MAX_SOURCE_BYTES:
                raise ValueError
        except (PermissionError, FileNotFoundError):
            if self.hot and not path.is_symlink() and self._reload_retries < 5:
                self._reload_retries += 1
                self.debounce.start(80)
                return
            self.stop()
            self.status.emit("文件已移除、替换为链接或超过 512 KiB")
            return
        except (OSError, ValueError):
            self.stop()
            self.status.emit("文件已移除、替换为链接或超过 512 KiB")
            return
        self._reload_retries = 0
        if self.hot and str(path) not in self.watcher.files():
            self.watcher.addPath(str(path))
        digest = hashlib.sha256(content).digest()
        if digest == self.digest:
            return
        self.digest = digest
        if self.job:
            self.job.cancel()
        self.job = asyncio.get_event_loop().create_task(self._run(path, content))

    async def _run(self, path, content):
        # A new interpreter must not start before the previous process has exited.
        async with self.execution:
            await self._execute(path, content)

    async def _execute(self, path, content):
        try:
            self.status.emit("正在准备独立 Python 环境")
            exe = await ensure_python(self.root)
            self.status.emit("热加载中 · Esc 停止" if self.hot else "Python 正在运行 · Esc 停止")
            result = await run_file(
                exe, path, content, self.seconds, self.present, self.output.emit
            )
            status = f"脚本已退出 · {result}"
        except TimeoutError:
            status = "运行时间已到"
        except RuntimeError as exc:
            status = str(exc)
        except (OSError, ValueError, asyncio.IncompleteReadError):
            status = "无法运行脚本或绘图输出不符合规范"
        if self.job is asyncio.current_task():
            self.job = None
            self.status.emit(status + (" · 等待保存" if self.hot else ""))
            if not self.hot:
                self.stop()

    def stop(self):
        self.debounce.stop()
        self._reload_retries = 0
        paths = self.watcher.files() + self.watcher.directories()
        if paths:
            self.watcher.removePaths(paths)
        if self.job:
            self.job.cancel()
            self.job = None
        if self.path:
            self.path = None
            self.stopped.emit()
