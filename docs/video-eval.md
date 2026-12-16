# 16 道合成视频题的抽帧测评

[中文说明](../README.zh-CN.md) · [English README](../README.md) · [逐题原始结果](video-eval.json)

给同一个 `deepseek-flash` 模型看两组选帧，每题最多 6 帧。**本轮自适应抽帧答对 14/16 题，参考组答对 12/16 题。** 自适应组多答对的两道短时提示题，分别出现了半秒的错误码和结束状态。它也在球到达最高点的位置判断上失分。

| 指标 | Video Understanding 参考帧 | Skydive 自适应抽帧 |
| --- | ---: | ---: |
| 送给模型的图片总数 | 96 | 74 |
| 每题平均图片数 | 6.00 | 4.63 |
| 覆盖标注时段 | 14/16（87.5%） | 15/16（93.75%） |
| 答对 | 12/16（75%） | 14/16（87.5%） |
| 答错且选择了具体选项 | 2 | 2 |
| 证据不足而弃答 | 2 | 0 |
| 请求或解析失败 | 0 | 0 |

合计少提交 22 张图片（22.9%）。逐题配对后，双方都答对 11 题，仅自适应组答对 3 题，仅参考组答对 1 题，双方都答错 1 题。

## 怎么判分

[生成脚本](../tools/video_cases.py)用 OpenCV 绘制 16 段合成画面，每段 6 秒，分辨率 480 × 270，每秒 12 帧。每段对应一道英文三选一题，共 96 秒、1,152 个源帧。没有使用真实桌面、会议录屏或音频。

- `video_tool` 使用事先由 Video Understanding 工具提取并保存在本地的参考帧。本轮各段实际采样时刻均为第 0、1、2、3、4、5 秒。
- `adaptive` 在同一视频的相同时段调用 [`select_frames`](../skydive/video.py)，按画面变化、细节与时间分布选帧，跳过相似画面。实际每题取 2 至 6 帧。
- [测评脚本](../tools/video_eval.py)将各组图片按时间排序，分别把题目、选项、帧时间和片段长度交给同一模型，每题每组调用一次。标准答案与标注时段只参与本地评分。模型选项编号从 0 起，`-1` 表示证据不足，计为未答对。
- `covered` 要求每个标注时段内至少有一帧。下表的时间均相对片段起点，单位为秒，包含起点、排除终点。`correct` 只看选项是否命中标准答案。两个指标独立计算。

## 逐题记录

表中保留英文选项原文。**粗体**表示未答对，† 表示未覆盖标注时段。参考组每题均为 6 帧，末列给出自适应组帧数。所有时间戳见 [JSON](video-eval.json)。

| 题号 | 问题简述 | 标注时段 | 标准选项 | 参考帧作答 | 自适应作答 | 帧数 |
| ---: | --- | --- | --- | --- | --- | ---: |
| 1 | 启动器切换到了哪个窗口 | [2.5, 6) | Meeting | Meeting | Meeting | 6 |
| 2 | 哪个开关被打开 | [2, 6) | Audio | Audio | Audio | 2 |
| 3 | 首尾两页之间显示哪天 | [1.8, 3.6) | May 24 | **May 18** | **May 18** | 6 |
| 4 | 谁短暂举手 | [2.75, 3.5) | Mei | Mei | Mei | 2 |
| 5 | 加屋顶前有几面矩形墙 | [1.5, 4) | 4 | 4 | 4 | 4 |
| 6 | 新增的屋顶是哪种 | [4, 6) | Green gable | Green gable | Green gable | 5 |
| 7 | 最后一次调整前的曝光值 | [2.8, 4.4) | +0.3 | **+0.5** | +0.3 | 4 |
| 8 | 最后选中了哪个调节项 | [4.5, 6) | Contrast | Contrast | Contrast | 5 |
| 9 | 球从场地哪侧出发 | [0, 1.5) | Left | Left | Left | 6 |
| 10 | 球到达最高点时位于哪侧 | [2.25, 3.75) | Center | Center | **Left** | 6 |
| 11 | 哪件物品出现了描边 | [1.5, 6) | Hat | Hat | Hat | 2 |
| 12 | 标记最终停在哪条线 | [4, 6) | Bottom | Bottom | Bottom † | 6 |
| 13 | 一闪而过的错误码 | [2.25, 2.75) | 504 | **弃答** † | 504 | 6 |
| 14 | 图表最后有几根柱子 | [4.5, 6) | 6 | 6 | 6 | 6 |
| 15 | 渲染任务的最终状态 | [5.5, 6) | Done | **弃答** † | Done | 6 |
| 16 | 消息送达哪个目的地 | [3, 6) | Local | Local | Local | 2 |

## 漏帧与误判

- **第 13、15 题**的提示都只持续 6 个源帧。第 13 题的错误码出现在 2 秒和 3 秒之间，参考组正好跨过。自适应组在 2.250 秒采到错误码，2.750 秒时提示已消失。第 15 题的完成状态从 5.5 秒开始，参考组止于 5 秒，自适应组取到了 5.833 秒的画面。
- **第 10 题**的抛物线在 3 秒时到达顶点。参考组正好取到这一帧。自适应组相邻两帧在 1.833 秒与 3.417 秒，后者落在标注区间，但没有拍到顶点。这一题说明覆盖区间仍可能错过关键瞬间。
- **第 12 题**中，自适应组最后一帧在 3.917 秒，比标记完全停下早一个源帧。模型选中了正确答案，但取样无法直接证实标记此后停在底线。
- **第 3、7 题**两组均覆盖目标时段。第 3 题两组都把末页日期当作中间页日期。第 7 题参考组把最终曝光值当作上一步的值。仅凭选项无法确定这些错误发生在读图还是时序判断阶段。

## 如何复核与重跑

在仓库根目录使用已安装项目依赖的 Python 3.11 至 3.13 环境，确保有 NumPy 和支持 `mp4v` 的 OpenCV。在 Python 交互环境中运行以下代码即可按题库复核已发布的覆盖数与得分，无需密钥、视频或外部服务。

```python
import json
from pathlib import Path
from tools.video_cases import CASES

rows = json.loads(Path("docs/video-eval.json").read_text(encoding="utf-8"))
for method in ("video_tool", "adaptive"):
    group = [row for row in rows if row["method"] == method]
    assert sorted(row["id"] for row in group) == list(range(1, len(CASES) + 1))
    for row in group:
        _, _, correct, spans = CASES[row["id"] - 1]
        assert row["correct"] == (row["answer"] == correct)
        assert row["covered"] == all(any(a <= t < b for t in row["times"]) for a, b in spans)
    print(method, sum(len(r["times"]) for r in group),
          sum(r["covered"] for r in group), sum(r["correct"] for r in group))
```

要从头生成合成片并离线比较时段覆盖，可执行以下命令。

```sh
python -m tools.video_cases
python -m tools.video_eval --uniform
```

`--uniform` 从本地视频按每秒一帧取样，结果写入 `artifacts/evaluation/uniform-coverage.json`。它能复现本轮参考时间点，图像解码与压缩细节可能不同。离线模式不会向模型提问，终端显示的答对数 0 没有评分意义。

本次实测保留了工具采集的 `artifacts/evaluation/ref0.json` 至 `ref15.json`，每个文件包含片段内秒数数组 `times` 和对应的 Base64 图片数组 `frames`。这些原始帧未随仓库发布。持有相同参考帧时可在生成合成片后运行下列命令。

```sh
python -m tools.video_eval
python -m tools.video_eval --live
```

第一条只比较覆盖。**第二条会使用系统凭据中已保存的 DeepSeek 密钥，将两组图片与题目发送至 DeepSeek，产生 32 次模型请求及相应费用。** 结果写入 `artifacts/evaluation/video_tool-results.json`，重跑会覆盖同名文件。缺少参考帧时可用 `--uniform --live` 单独测本地等间隔采样与自适应抽帧，结果应另行标注。

## 结论边界

这次只测了同一读图模型在两套输入上的表现。16 道题来自同一批合成素材，每组每题仅作答一次。模型输出可能变化，不能据此推断工具整体能力、真实比赛中的轨迹精度、长会议摘要质量或其他场景的正确率。测评未记录令牌数、实际账单或端到端耗时，不能按图片数量推算成本或速度。
