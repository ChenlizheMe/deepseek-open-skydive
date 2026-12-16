# <img src="docs/logo.png" width="52" height="52" align="absmiddle" alt=""> DeepSeek Open Skydive

**English** · [简体中文](README.zh-CN.md)　　 [Download for Windows x64](https://github.com/ChenlizheMe/deepseek-open-skydive/releases/download/v1.0.0/DeepSeek-Open-Skydive-1.0.0-windows-x64.zip) · [Release notes](docs/releases/v1.0.0.md)

Hold **Alt+Q** and say “Copy this window to the clipboard.” Skydive shows what it heard, then keeps your request above the current action while it works. The assistant lives in the Windows tray and uses your DeepSeek API key.

![Voice captions expanding into a two-line task and a screenshot confirmation](docs/island.en.gif)

## Start with one window

1. Download [v1.0.0 for Windows x64](https://github.com/ChenlizheMe/deepseek-open-skydive/releases/download/v1.0.0/DeepSeek-Open-Skydive-1.0.0-windows-x64.zip) and extract the entire ZIP. Keep the folders beside `OpenSkydive.exe`. Python is included.
2. Run `OpenSkydive.exe`. Right-click the tray icon and open **设置 → 通用** (Settings → General). Save your own DeepSeek key or set `DEEPSEEK_API_KEY`. Windows Credential Manager stores keys saved in the app.
3. Open a document, hold **Alt+Q**, speak, then release. You can also press **Alt+W** and type. Try “Summarize this page in three bullets.”

> [!IMPORTANT]
> **All mode is on by default.** For a first run, turn off **All** in Settings to require **F9** approval for actions and disable model-generated Python. With All enabled, a task can send messages, modify files and run Python with your account's access. Audio, instructions and selected screenshots may go to DeepSeek. Review what's on screen before starting.

The Windows package targets Windows 10 (2004+) and Windows 11. The app menus are in Simplified Chinese. These previews use the actual [Qt widgets with scripted inputs](tools/render_readme.py) and localized captions. They illustrate the interface and do not measure model speed.

## Speak or type

The top island can stay in hands-free mode while you type below. If you release **Alt+Q** before the live text catches up, the assistant waits for transcription of the entire recording. Optional microphone warm-up keeps 300 ms of recent audio in memory to catch the first syllable.

![Hands-free listening stays visible while a text command is entered below](docs/dual.en.gif)

| Shortcut | What happens |
| --- | --- |
| Hold **Alt+Q** | Speak a command and release to submit. Change the shortcut in Settings. |
| **Ctrl+Alt+Q** | Toggle hands-free listening. |
| **Alt+W** | Show or dismiss the text island. **Enter** submits the command. |
| **F9** | Approve the pending action when All is off. |
| **Esc** | Dismiss the editor first, then stop the task or leave hands-free mode. |

## Follow the pointer

Skydive can open applications, bring an existing window forward and use the mouse and keyboard. The luminous pointer shows the target and distinguishes clicks from scrolling. If focus changes, pending input stops while the assistant checks the new foreground window. Some operations use the real desktop and can affect the active app.

![The pointer moves between click, double-click, right-click and scroll targets](docs/pointer.en.gif)

### Take a screenshot

Ask for “Copy the current window to the clipboard” or “Save a screenshot of this display to Pictures.” The built-in capture tool can copy or save a PNG. For external recordings, choose **display capture** to include the floating islands. Capturing a single application may omit them. Live captions and typed commands can appear in recordings.

## Draw on screen

Open **设置 → 绘图工作台** to try a `.draw` scene, or use a local Python script to update it over time. This example projects a point on a circle onto a sine wave. The [drawing guide](docs/drawing.md) covers coordinates, shapes, skins and script hot reload.

![A rotating point and its projection trace a sine wave on the drawing canvas](docs/drawing.en.gif)

## How a task runs

| Stage | Implementation |
| --- | --- |
| Listen | [Audio capture](skydive/audio.py) and [microphone warm-up](skydive/warm_mic.py) feed streaming captions and the final transcript. |
| Observe | [Adaptive sampling](skydive/live_vision.py) speeds up during motion. [Event detection](skydive/visual_events.py) retains short-lived changes between decisions. |
| Locate | [Grid coordinates](skydive/targeting.py) and [local tracking](skydive/tracking.py) refine targets without showing the grid on your display. |
| Decide | [Reasoning budgets](skydive/reasoning.py) keep routine inputs short and allow more work for analysis and recovery. A [parallel advisor](skydive/advisor.py) can help with strategy. |
| Act | [Action sequences](skydive/action_sequence.py) and [pointer interpolation](skydive/motion.py) handle related inputs locally. [The workflow](skydive/workflow.py) checks focus and reads the screen again. |
| Render | [Qt overlays](skydive/island.py) and [bloom](skydive/bloom.py) render locally. [Windows filtering](skydive/windows_capture.py) removes the HUD from the assistant's own frames where supported. |

[Validation notes](docs/validation.md) · [Video keyframe evaluation](docs/video-eval.md) · [Report an issue](https://github.com/ChenlizheMe/deepseek-open-skydive/issues)

## Run from source

Use Python 3.11–3.13. A standalone Windows build also needs MSVC and the Windows SDK.

```powershell
git clone https://github.com/ChenlizheMe/deepseek-open-skydive.git
cd deepseek-open-skydive
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m skydive
```

<details>
<summary>Tests, animations and Nuitka packaging</summary>

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,docs]"
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
.\.venv\Scripts\python.exe -m ruff check skydive tests tools build_release.py
.\.venv\Scripts\python.exe -m tools.render_readme
.\.venv\Scripts\python.exe -m tools.check_previews
.\.venv\Scripts\python.exe -m tools.target_eval --save
.\.venv\Scripts\python.exe -m skydive --check-gl --check-window --check-filter
.\.venv\Scripts\python.exe build_release.py
```

</details>

The `docs` extra is only needed to regenerate and validate the preview animations. The renderer uses sample commands and never records your desktop. The standalone build is in `dist/OpenSkydive.dist/`.

This is an independent project inspired by OpenAI Skydive. It is not an official OpenAI or DeepSeek product. [Contact the maintainer](mailto:chenlizheme@outlook.com).
