"""Build only with Nuitka. Run from a project virtual environment."""

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from skydive.island import tray_icon

ROOT = Path(__file__).resolve().parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def configure_sdk(env):
    if env.get("WindowsSDKVersion"):
        return
    kits = Path(env.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Windows Kits/10"
    for rc in sorted((kits / "bin").glob("10.*/x64/rc.exe"), reverse=True):
        version = rc.parents[1].name
        headers = kits / "Include" / version
        libs = kits / "Lib" / version
        if not (headers / "um/Windows.h").exists() or not (libs / "um/x64/kernel32.lib").exists():
            continue
        env.update(
            WindowsSDKVersion=version,
            WindowsSdkDir=str(kits) + "\\",
            UCRTVersion=version,
            UniversalCRTSdkDir=str(kits) + "\\",
        )
        env["PATH"] = str(rc.parent) + ";" + env["PATH"]
        for var, dirs in (
            ("INCLUDE", [headers / d for d in ("ucrt", "um", "shared", "winrt")]),
            ("LIB", [libs / "ucrt/x64", libs / "um/x64"]),
        ):
            env[var] = ";".join(map(str, dirs)) + ";" + env.get(var, "")
        break


def main():
    env = os.environ.copy()
    env.pop("DEEPSEEK_API_KEY", None)
    backend = {"win32": "win32", "darwin": "darwin"}.get(sys.platform, "xorg")
    flags = [
        "--mode=app" if sys.platform == "darwin" else "--mode=standalone",
        "--enable-plugin=pyside6",
        "--include-qt-plugins=platforms,imageformats,styles",
        "--noinclude-qt-translations",
        "--nofollow-import-to=tkinter,pytest,PyQt5,PyQt6",
        f"--include-module=pynput.keyboard._{backend}",
        f"--include-module=pynput.mouse._{backend}",
        f"--include-module=pynput._util.{backend}",
        "--include-module=anyio._backends._asyncio",
        f"--output-dir={env.get('SKYDIVE_BUILD_DIR', 'dist')}",
        "--lto=no",
        "--jobs=10",
        "--assume-yes-for-downloads",
        "--report=build/compilation-report.xml",
    ]
    (ROOT / "build").mkdir(exist_ok=True)
    if sys.platform == "win32":
        from comtypes import client
        from PySide6.QtWidgets import QApplication

        configure_sdk(env)
        # Generate the UIA types at build time. comtypes also imports stream by
        # name when Windows needs to regenerate a wrapper for another typelib.
        automation = client.GetModule("UIAutomationCore.dll")
        app = QApplication([])
        icon = ROOT / "build" / "tray.ico"
        if not tray_icon().pixmap(256).save(str(icon)):
            raise RuntimeError("Failed to generate Windows icon")
        app.quit()
        flags += [
            "--msvc=latest",
            f"--include-module={automation.__name__}",
            "--include-module=comtypes.stream",
            "--include-module=win32timezone",
            "--windows-console-mode=disable",
            f"--windows-icon-from-ico={icon}",
            "--noinclude-dlls=icuuc.dll",
            "--noinclude-dlls=icudt73.dll",
            "--product-name=DeepSeek Open Skydive",
            f"--file-version={VERSION}.0",
            f"--product-version={VERSION}.0",
            "--file-description=DeepSeek Open Skydive",
        ]
    elif sys.platform == "darwin":
        flags += [
            "--macos-app-mode=ui-element",
            "--macos-app-protected-resource=NSMicrophoneUsageDescription:按住快捷键时录制语音指令",
        ]
    # Nuitka starts Python subprocesses to discover Qt plugins. Apply the same
    # Windows ICU selection there, only in this project's isolated Conda venv.
    hook = None
    try:
        if (
            sys.platform == "win32"
            and Path(sys.prefix).resolve() == (ROOT / ".venv").resolve()
            and (Path(sys.base_prefix) / "conda-meta").is_dir()
        ):
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".pth", dir=ROOT / ".venv/Lib/site-packages", delete=False
            ) as file:
                hook = Path(file.name)
                file.write("import ctypes; _skydive_icu=ctypes.WinDLL('icuuc.dll',winmode=0x800)\n")
        subprocess.run(
            [sys.executable, "-m", "nuitka", *flags, "OpenSkydive.pyw"],
            cwd=ROOT,
            env=env,
            check=True,
        )
    finally:
        if hook is not None:
            hook.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
