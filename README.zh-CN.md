# <img src="docs/logo.png" width="52" height="52" align="absmiddle" alt=""> DeepSeek Open Skydive

[English](README.md) · **简体中文**　　 [下载 Windows x64](https://github.com/ChenlizheMe/deepseek-open-skydive/releases/download/v1.0.0/DeepSeek-Open-Skydive-1.0.0-windows-x64.zip) · [首版说明](docs/releases/v1.0.0.md)

按住 **Alt+Q**，说一句「把这个窗口复制到剪贴板」。松开后，灵动岛先显示完整转写，执行时上方保留原指令，下方显示当前进度。Skydive 常驻 Windows 托盘，使用你自己的 DeepSeek API Key。

![从逐字转写、确认完整指令到截图复制完成](docs/island.zh-CN.gif)

## 第一次使用

1. 下载 [Windows x64 版 v1.0.0](https://github.com/ChenlizheMe/deepseek-open-skydive/releases/download/v1.0.0/DeepSeek-Open-Skydive-1.0.0-windows-x64.zip)，完整解压。保留 `OpenSkydive.exe` 旁边的文件和文件夹，程序已包含 Python 运行环境。
2. 运行 `OpenSkydive.exe`。右键托盘图标，进入**设置 → 通用**填写自己的 DeepSeek API Key。应用将密钥保存在 Windows 凭据管理器里，也支持环境变量 `DEEPSEEK_API_KEY`。
3. 打开一篇文档，按住 **Alt+Q** 说「把这一页整理成三条笔记」，说完松开。也可以按 **Alt+W** 输入同一条指令。

> [!IMPORTANT]
> **默认开启 All 自动执行。** 初次使用建议先在设置中关闭 All。关闭后，每步操作需要按 **F9** 确认，模型生成的 Python 也会停用。开启时，任务可以发送消息、修改文件，并以当前账户的权限运行 Python。语音、指令和选取的屏幕画面可能发往 DeepSeek，请留意屏幕上的敏感内容。

发行包面向 Windows 10 2004 及以上版本和 Windows 11。设置菜单使用简体中文。两份说明里的动图均由[真实 Qt 控件和示例指令](tools/render_readme.py)分别渲染，演示节奏不代表模型实际响应时间。

## 说话和打字可以同时用

上方的灵动岛可以保持持续聆听，下方的输入岛独立接收文字。按住 **Alt+Q** 说话时，即使字幕还没跟上，松开后也会等整段录音转写完成。打开可选的麦克风预热后，本机会在内存里保留最近 300 毫秒的声音，减少漏掉首字的情况。

![上方的持续聆听胶囊保持可见，下方逐字输入指令](docs/dual.zh-CN.gif)

| 快捷键 | 用法 |
| --- | --- |
| 按住 **Alt+Q** | 说话，松开提交。可在设置中更换快捷键。 |
| **Ctrl+Alt+Q** | 开启或关闭持续聆听。 |
| **Alt+W** | 打开或收起文字输入岛，按 **Enter** 发送。 |
| **F9** | 关闭 All 时确认当前操作。 |
| **Esc** | 优先收起输入框，再按可停止任务或退出持续聆听。 |

## 看见助手的操作

Skydive 能打开应用、切回已有窗口、输入文字和使用鼠标。发光指针会显示落点，单击、双击、右键和滚动各有反馈。焦点改变时，尚未发送的输入会暂停，助手会重新检查前台窗口。部分操作会使用真实桌面，可能影响当前应用。

![指针依次演示单击、双击、右键和滚动的反馈](docs/pointer.zh-CN.gif)

### 截图复制与保存

可以说「把当前窗口截图放进剪贴板」或「把这个屏幕截图保存到图片文件夹」。内置截图工具支持复制和保存 PNG。使用外部录屏工具时，选择**显示器捕获**可以录到悬浮层，单独捕获某个应用窗口时可能看不到它。直播时请留意字幕和输入内容。

## 在屏幕上画图

进入**设置 → 绘图工作台**，用 `.draw` 文件绘制标注，也可以通过本地 Python 脚本逐帧更新画面。下图把圆周运动的纵向位移投影成一条正弦波。[绘图指南](docs/drawing.md)介绍了坐标、图形、皮肤和脚本热加载。

![圆周运动的点和正弦波同步变化](docs/drawing.zh-CN.gif)

## 一条指令怎样执行

| 阶段 | 实现方式 |
| --- | --- |
| 听取指令 | [采集音频](skydive/audio.py)和[麦克风预热](skydive/warm_mic.py)为流式字幕与最终转写提供录音。 |
| 观察桌面 | [自适应采样](skydive/live_vision.py)在画面变化时提高频率，[瞬态检测](skydive/visual_events.py)保留两次决策之间短暂出现的提示。 |
| 定位目标 | [坐标网格](skydive/targeting.py)和[局部跟踪](skydive/tracking.py)辅助定位，屏幕上不显示网格。 |
| 选择动作 | [推理预算](skydive/reasoning.py)随任务复杂度和纠错需要调整，必要时可以并发请求[策略建议](skydive/advisor.py)。 |
| 执行操作 | [命令串](skydive/action_sequence.py)和[鼠标插值](skydive/motion.py)在本机执行连续输入。[任务流程](skydive/workflow.py)复查画面与焦点。 |
| 显示反馈 | [Qt 悬浮层](skydive/island.py)和[泛光](skydive/bloom.py)在本地渲染。支持[窗口过滤](skydive/windows_capture.py)时，助手只在自己的画面中去掉悬浮层。 |

[实测记录](docs/validation.md) · [视频关键帧评测](docs/video-eval.md) · [提交问题](https://github.com/ChenlizheMe/deepseek-open-skydive/issues)

## 从源码运行

使用 Python 3.11–3.13。用 Nuitka 构建 Windows 独立包还需要 MSVC 和 Windows SDK。

```powershell
git clone https://github.com/ChenlizheMe/deepseek-open-skydive.git
cd deepseek-open-skydive
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m skydive
```

<details>
<summary>测试、动图渲染与 Nuitka 打包</summary>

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

`docs` 扩展仅用于重新渲染和检查说明文档中的动图。渲染器使用示例指令，不会录制你的桌面。独立包输出目录为 `dist/OpenSkydive.dist/`。

本项目受 OpenAI Skydive 启发，由社区独立开发，与 OpenAI 和 DeepSeek 官方无隶属关系。[联系维护者](mailto:chenlizheme@outlook.com)。
