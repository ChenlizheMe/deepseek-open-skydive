# Screen drawing · 屏幕绘图

[English README](../README.md) · [中文说明](../README.zh-CN.md)

> [!WARNING]
> **All is on by default.** Model-generated and third-party Python can access files and the network with your account’s permissions. Untrusted content can mislead the model. Turn off **设置 → 通用 → All** and save to disable model Python and require F9 for actions. You can still draw with `.draw` files.
>
> **默认开启 All。** 模型生成的 Python 和第三方脚本能以当前用户的权限读写文件并联网。不可信内容可能诱导模型执行错误操作。关闭 **设置 → 通用 → All** 并保存后，模型 Python 会停用，操作需按 F9 确认，仍可使用 `.draw` 文件绘图。

Open **设置 → 绘图工作台**. Use **文件** to load an example or open and save a UTF-8 `.draw` file. **语法** expands the 19-command reference. **桌面预览** overlays the scene on the display under your pointer for eight seconds. **Esc** clears it. The editor and model share the [parser](../skydive/drawing.py) and [renderer](../skydive/canvas.py). Overlays leave the underlying document unchanged.

进入 **设置 → 绘图工作台**，通过 **文件** 载入示例、打开或另存为 UTF-8 编码的 `.draw` 文件。点击 **语法** 查看 19 条指令。点击 **桌面预览** 在鼠标所在显示器上预览八秒，按 **Esc** 可提前清除。编辑器和模型共用同一套解析和绘图逻辑，图形叠加在透明图层上，底下的文件保持原样。

To ask the model for an annotation, close Settings, focus the target and hold **Alt+Q** to speak, or press **Alt+W** to type in the lower island. Press **Enter** to submit text. With the prompt open, **Esc** or **Alt+W** discards the draft. Press **Esc** with the prompt closed to stop the task and clear its drawing.

要让模型标注，请先关闭设置并选中目标窗口。按住 **Alt+Q** 说话，或按 **Alt+W** 在下方输入岛键入指令，再按 **Enter** 提交。输入岛打开时，**Esc** 或 **Alt+W** 会丢弃草稿并收起输入岛。输入岛关闭时按 **Esc**，可停止任务并清除标注。

## Coordinates · 坐标

| Drawing surface · 绘图范围 | Coordinates · 坐标基准 |
| --- | --- |
| Voice or text · 语音或文字标注 | The display used for the task. 坐标基于当前任务所在的显示器。 |
| Desktop preview and manually started Python · 桌面预览和手动启动的 Python | The display under the pointer when starting the preview or script. 开始预览或运行脚本时鼠标所在的显示器。 |

External display recording can include the overlay. Skydive filters its own live desktop feed on supported Windows systems.

外部显示器录制可以包含悬浮层。在支持窗口过滤的 Windows 系统上，Skydive 会过滤自己的桌面画面。

**Saving the scene.** The [screenshot tool](../README.md#take-a-screenshot) clears the drawing layer before capture. To keep an editable copy, save the drawing commands as a `.draw` file in the workshop. A standalone typed command such as `Screenshot` can run locally. Voice requests send audio for transcription. A request that also asks the model to analyze the screen may send an image before F9 approval.

**保留绘图。** [截图工具](../README.zh-CN.md#截图复制与保存)会在取图前清除绘图层。如需保留可编辑的图形，请在工作台把绘图指令另存为 `.draw` 文件。单独键入 `截图` 可在本机处理。口述时录音会先发给 DeepSeek 转写。如果同时要求模型分析画面，按 F9 确认导出前，截图就可能已经发给模型。

- Use integers from 0 to 1000 relative to the full drawing surface, even inside a sheet. The origin is the top left. Radius uses the shorter side. Text size uses logical pixels.
- 以绘图范围左上角为原点，用 0 至 1000 的整数表示位置。叠加纸张后仍沿用整幅画面的坐标。圆半径按短边计算，文字大小使用逻辑像素。
- Write one call per line. Each frame accepts 1–36 calls and up to 3,500 characters. Use only literal arguments. Each text string can contain 1–72 printable characters.
- 每行一次调用。每帧 1 至 36 条指令，最多 3500 字符。参数只能是字面量，每段文字为 1 至 72 个可打印字符。
- The optional last argument overrides the skin color. Use a quoted value such as `'#45E59A'` or a name from the palette below.
- 省略最后一个颜色参数时使用皮肤配色。可指定带引号的十六进制颜色或下列色名。

`'ice'` · `'amber'` · `'coral'` · `'mint'` · `'blue'` · `'red'` · `'white'` · `'ink'` · `'paper'`

```python
sheet(60,185,270,470,'paper')
ring(195,420,161,'ink')
ticks(195,420,161,36,'ink')
line(195,420,250,293,'#08764B')
disk(195,420,8,'ink')
text(63,100,24,'HEADING','white')
arrow(480,265,297,360,'#AEFFDA')
bars(560,160,'Signal',['A','B'],[91,72])
trend(560,460,'Altitude',[120,148,156,142,179,190])
```

| Commands · 指令 | Arguments · 参数 | Limits · 限制 |
| --- | --- | --- |
| `ring`, `disk`, `ticks` | `x, y, radius` | Add a fourth argument for ticks, 2–60. 刻度需加第四个参数，取 2 至 60。 |
| `rect`, `sheet`, `highlight`, `ellipse` | `x, y, width, height` | Bounding box from the top left. 从左上角指定宽高。 |
| `line`, `arrow`, `curve` | `x1, y1, x2, y2` | For a cubic curve, insert two control points between the endpoints. 曲线在两端之间插入两组控制点坐标。 |
| `path`, `polygon` | `[(x1,y1), (x2,y2), …]` | 2–80 points for paths, 3–80 for polygons. 路径至少两点，多边形至少三点，最多 80 点。 |
| `label`, `text` | `x, y, string` / `x, y, size, string` | Font size 11–72 px. 字号 11 至 72 像素。 |
| `card`, `checklist` | `x, y, title, lines` / `x, y, lines, completed` | 1–6 lines. Completed count cannot exceed list length. 1 至 6 行，完成数不超过总行数。 |
| `bars`, `trend` | `x, y, title, labels, values` / `x, y, title, values` | 1–6 labeled nonnegative bars or 2–12 trend points. 条形图 1 至 6 组标签和非负值，趋势图 2 至 12 点。 |
| `score` | `x, y, left, leftScore, right, rightScore` | 0–1000 per side. 每方 0 至 1000 分。 |

## Skin files · 自定义皮肤

The **共振** (Resonance) preset uses charcoal, green and mint. **月岩** (Moonstone) uses a light background with deeper greens. Both the status and text islands use the active skin. Unedited presets from older versions adopt the new palette. Custom colors stay as saved.

Open **设置 → 灵动岛 → 自定义** to edit colors, fonts, strokes, corners and shadows. Use **导入** and **导出** to exchange UTF-8 JSON files. Saving Settings stores the active skin locally. Export variants you want to keep before switching. Missing fields inherit defaults and unknown fields are rejected. See the [skin definitions](../skydive/skins.py) for the complete list.

**共振** 使用冷炭黑、青翠绿和薄荷色，**月岩** 使用浅色底和深绿色。状态岛和输入岛共用当前皮肤。旧版未修改的预设会采用新配色，已自定义的颜色保持原样。

进入 **设置 → 灵动岛 → 自定义** 调整颜色、字体、线宽、圆角和投影。点击 **导入**、**导出** 交换 UTF-8 编码的 JSON 文件。保存设置会在本机保存当前皮肤，切换前可导出想保留的版本。缺失字段继承默认值，未知字段会被拒绝。下面的示例可以直接导入。

```json
{
  "name": "Mint",
  "island": "#080E10",
  "accent": "#45E59A",
  "wave": "色带",
  "signal1": "#25C781",
  "signal2": "#54EFA6",
  "signal3": "#AEFFDA",
  "signal4": "#45E59A",
  "stroke": 2,
  "radius": 20
}
```

## Live Python · 本地脚本

**Full Python has your account’s permissions.** The first run creates a dedicated venv using an installed Python interpreter. Select **设置 → 本地 Python → 解释器路径** to see the exact interpreter. The venv separates packages only. Both model code under All and local scripts can access your files and network, even if they only display drawings.

**完整 Python 拥有当前用户权限。** 首次运行会调用本机 Python 创建专用 venv，点击 **设置 → 本地 Python → 解释器路径** 查看实际位置。虚拟环境只隔离依赖。开启 All 后的模型代码和手动启动的本地文件，即使只显示绘图，也有权读写文件和联网。

### Paths · 文件位置

The following paths are relative to the app’s local data directory. On Windows that directory normally resolves to `%LOCALAPPDATA%\DeepSeek Open Skydive`. The script environment is separate from the source checkout’s `.venv`.

下列路径相对于应用的本地数据目录。在 Windows 上，该目录通常是 `%LOCALAPPDATA%\DeepSeek Open Skydive`。这里的脚本环境与仓库中的 `.venv` 分开管理。

| Resource · 内容 | Relative path · 相对路径 |
| --- | --- |
| Windows interpreter · Windows 解释器 | `python/.venv/Scripts/python.exe` |
| macOS and Linux interpreter · macOS 和 Linux 解释器 | `python/.venv/bin/python` |
| Example created by **载入示例** · 示例脚本 | `python/scripts/orbit.py` |

**脚本目录** opens the selected file’s directory, or `python/scripts/` if no file is selected. A custom file stays at the location you selected.

点击 **脚本目录** 可打开所选文件所在的目录。尚未选择文件时，会打开默认的 `python/scripts/`。自选脚本保留在原位置。

### Run and reload a script

1. In **设置 → 本地 Python**, choose **载入示例** or **选择文件** for a trusted `.py` file up to 512 KiB. With All off, check **我信任此文件及其后续修改** after reviewing the source.
2. Set **单次运行上限** (1–300 seconds, default 60), optionally enable **保存时热加载**, then choose **运行脚本**. The limit also caps the duration the model can request.
3. With hot reload on, changing the selected file restarts the process and timer after about 350 ms. Only watch files you control. With the text prompt closed, press **Esc** or choose **设置 → 本地 Python → 停止** to end both the process and watcher. The tray contains only Settings and Quit.

### 运行与热加载

1. 进入 **设置 → 本地 Python**，选择 **载入示例** 或用 **选择文件** 打开不超过 512 KiB 的可信 `.py`。关闭 All 时，请先审查源码，再勾选 **我信任此文件及其后续修改**。
2. 设置 **单次运行上限**（1 至 300 秒，默认 60 秒），按需开启 **保存时热加载**，点击 **运行脚本**。此时限也约束模型请求的运行时长。
3. 开启热加载后，所选文件的内容发生变化时，程序会等待约 350 毫秒，再重启进程并重新计时。请只监听自己能控制的文件。在输入岛关闭时按 **Esc**，或点击 **设置 → 本地 Python → 停止**，即可停止进程和监听。托盘仅保留设置和退出。

### Drawing frames · 逐帧绘图

The runner supplies `skydive_draw` to its child process. Each call to `frame` replaces the scene and validates the same drawing commands as the editor.

运行器会向子进程提供 `skydive_draw` 模块。每次调用 `frame` 都用新画面替换上一帧，绘图指令与编辑器使用相同的校验规则。

```python
import time

from skydive_draw import frame

for completed in range(4):
    frame(
        "text(80,160,20,'Preflight')",
        f"checklist(80,240,['Capture','Inspect','Confirm'],{completed})",
    )
    time.sleep(1)
```
