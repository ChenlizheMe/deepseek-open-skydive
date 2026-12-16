"""Exercise only temporary files and simulated windows. Never change foreground focus."""

import asyncio
import os
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from skydive import live_python, windows
from skydive.agent import UserError
from skydive.live_python import LivePython, ensure_python, interpreter, run_file
from skydive.windows import Window


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        # Exercise a real interpreter with no package downloads or user data.
        venv.EnvBuilder(with_pip=False).create(cls.root / ".venv")
        (cls.root / ".venv/.ready").touch()
        cls.exe = interpreter(cls.root)

    def setUp(self):
        self.frames = []
        self.logs = []
        self.status = []
        self.developer = LivePython(self.frames.append, self.root)
        self.developer.status.connect(self.status.append)
        self.developer.output.connect(self.logs.append)
        self.path = self.root / "测试.py"

    async def asyncTearDown(self):
        task = self.developer.job
        self.developer.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def wait_for(self, condition, timeout=5):
        async with asyncio.timeout(timeout):
            while not condition():
                self.app.processEvents()
                await asyncio.sleep(0.02)

    async def run_source(self, source, seconds=5):
        return await run_file(
            self.exe,
            self.path,
            source.encode("utf-8"),
            seconds,
            self.frames.append,
            self.logs.append,
        )

    async def test_isolation_utf8_and_secret_redaction(self):
        self.assertEqual(await ensure_python(self.root), self.exe)
        source = """
import os,sys
from skydive_draw import frame
assert sys.prefix != sys.base_prefix and sys.flags.isolated
assert 'DEEPSEEK_API_KEY' not in os.environ
assert 'PYTHONPATH' not in os.environ
print('准备完成', 'sk-' + 'x'*30)
frame("label(10,20,'中文')", "line(0,1,100,200)")
"""
        with patch.dict(os.environ, DEEPSEEK_API_KEY="test", PYTHONPATH="test"):
            result = await self.run_source(source)
        self.assertEqual(result, 0, self.logs)
        self.assertEqual(self.logs, ["准备完成 [已隐藏]"])
        self.assertEqual(self.frames[0][0].args[-1], "中文")
        self.assertEqual(len(self.frames[0]), 2)

    async def test_bad_frame_never_reaches_renderer(self):
        invalid = "from skydive_draw import frame\nframe('import os')"
        with self.assertRaises(ValueError):
            await self.run_source(invalid)
        self.assertEqual(self.frames, [])

    async def test_timeout_stops_process_tree(self):
        marker = self.root / "unexpected-write"
        source = """
import subprocess,sys
child = "import time; print('started',flush=True); time.sleep(1.25); open('unexpected-write','w').close()"
subprocess.run([sys.executable,'-c',child], check=True)
"""
        with self.assertRaises(TimeoutError):
            await self.run_source(source, seconds=1)
        self.assertEqual(self.logs, ["started"])
        await asyncio.sleep(1.35)
        self.assertFalse(marker.exists())

    async def test_hot_reload_after_atomic_replace_and_stop(self):
        self.path.write_text("import time\nprint('a')\ntime.sleep(10)", encoding="utf-8")
        self.developer.start(self.path, 12, True)
        await self.wait_for(lambda: "a" in self.logs)
        first = self.developer.job
        replacement = self.path.with_suffix(".tmp")
        replacement.write_text("print('b')", encoding="utf-8")
        for attempt in range(15):
            try:
                replacement.replace(self.path)
                break
            except PermissionError:
                if attempt == 14:
                    raise
                self.app.processEvents()
                await asyncio.sleep(0.02)
        await self.wait_for(lambda: "b" in self.logs and self.developer.job is None)
        self.assertTrue(first.cancelled())
        self.assertIn("等待保存", self.status[-1])
        self.path.write_text("print('c')", encoding="utf-8")
        await self.wait_for(lambda: "c" in self.logs and self.developer.job is None)
        self.developer.reload()
        self.assertIsNone(self.developer.job)
        self.developer.stop()
        self.path.write_text("print('d')", encoding="utf-8")
        self.app.processEvents()
        self.assertFalse(self.developer.debounce.isActive())
        self.assertEqual(self.developer.watcher.files(), [])
        self.assertEqual(self.developer.watcher.directories(), [])
        self.assertEqual(self.logs, ["a", "b", "c"])

    async def test_one_shot_uses_original_snapshot(self):
        self.path.write_text("print('original')", encoding="utf-8")
        self.developer.start(self.path, 5, False)
        self.path.write_text("print('changed')", encoding="utf-8")
        await self.developer.job
        self.assertIsNone(self.developer.path)
        self.assertEqual(self.logs, ["original"])

    def test_oversized_file_and_wrong_extension_do_not_run(self):
        self.path.write_bytes(b" " * (live_python.MAX_SOURCE_BYTES + 1))
        self.developer.start(self.path, 1, True)
        self.assertIsNone(self.developer.job)
        self.assertIsNone(self.developer.path)
        self.assertIn("512", self.status[-1])
        with self.assertRaises(ValueError):
            self.developer.start(self.path.with_suffix(".txt"), 1, False)

    async def test_hot_reload_survives_transient_save_locks_and_stops_when_exhausted(self):
        self.path.write_text("print('v1')", encoding="utf-8")
        self.developer.start(self.path, 5, True)
        await self.wait_for(lambda: "v1" in self.logs and self.developer.job is None)

        # 1. Transient missing file mid-atomic-save does not kill hot reload.
        self.path.unlink()
        self.developer.reload()
        self.assertIsNotNone(self.developer.path)
        self.assertTrue(self.developer.debounce.isActive())
        self.assertEqual(self.developer._reload_retries, 1)

        # 2. Transient PermissionError mid-save also schedules retry without stopping.
        self.path.write_text("print('v2')", encoding="utf-8")
        with patch.object(Path, "open", side_effect=PermissionError("sharing violation")):
            self.developer.reload()
        self.assertIsNotNone(self.developer.path)
        self.assertEqual(self.developer._reload_retries, 2)

        # 3. Once lock clears, reload succeeds and resets retry counter.
        self.developer.reload()
        self.assertEqual(self.developer._reload_retries, 0)
        await self.wait_for(lambda: "v2" in self.logs and self.developer.job is None)

        # 4. Permanent deletion stops cleanly after retries exhaust.
        self.path.unlink()
        for _ in range(6):
            self.developer.reload()
        self.assertIsNone(self.developer.path)
        self.assertIn("文件已移除", self.status[-1])


class WindowTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_match_wins_and_ambiguous_titles_fail(self):
        available = [Window(42, "Editor"), Window(43, "Report - Editor")]
        with patch.object(windows, "windows", return_value=available):
            self.assertEqual(windows.find_window(" ＥＤＩＴＯＲ "), available[0])
            self.assertEqual(windows.find_window("report"), available[1])
            for query in ("edi", "missing", "  "):
                with self.subTest(query=query), self.assertRaises(UserError):
                    windows.find_window(query)

    async def test_changed_target_never_gets_activated(self):
        with (
            patch.object(windows, "windows", return_value=[Window(42, "New title")]),
            self.assertRaisesRegex(UserError, "目标窗口已经改变"),
        ):
            await windows.activate(Window(42, "Old title"))

    def test_unsafe_window_preview_is_rejected(self):
        for name in ("Editor\nNext line", "Editor " + "sk-" + "x" * 30):
            with (
                patch.object(windows, "windows", return_value=[Window(42, name)]),
                self.assertRaises(UserError),
            ):
                windows.find_window("Editor")
