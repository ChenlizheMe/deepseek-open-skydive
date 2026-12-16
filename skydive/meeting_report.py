"""Local, replayable meeting notes. No recorded audio, HTML from the model or remote assets."""

import asyncio
import base64
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from uuid import uuid4

from .agent import UserError

MAX_JPEG = 320_000
MAX_LINE = 500_000
MAX_FIGURES = 10
BATCH_SIZE = 12_000


@dataclass(frozen=True)
class MeetingResult:
    path: Path
    reason: str
    summary: str
    complete: bool


@dataclass(frozen=True)
class Note:
    at: int
    source: str
    text: str


@dataclass(frozen=True)
class Digest:
    summary: str = ""
    done: tuple[Note, ...] = ()
    todo: tuple[Note, ...] = ()


def verified_digest(data, notes, previous):
    """Require an exact quote from a local ASR segment at a real offset for each claim."""
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        raise TypeError("摘要格式无效")
    summary = data["summary"].strip()[:2500]
    if not summary:
        raise ValueError("摘要为空")
    sources = [n for n in notes if n.source == "speech"]
    sources.extend(previous.done + previous.todo)
    seen = set()

    def claims(key):
        values = data.get(key, [])
        if not isinstance(values, list):
            raise TypeError("事项格式无效")
        result = []
        for item in values:
            if not isinstance(item, dict):
                continue
            at, quote = item.get("at"), item.get("quote")
            if type(at) is not int or not isinstance(quote, str) or quote in seen:
                continue
            if not 4 <= len(quote.strip()) <= 160:
                continue
            if any(n.at == at and quote in n.text for n in sources):
                result.append(Note(at, "speech", quote))
                seen.add(quote)
            if len(result) >= 6:
                break
        return tuple(result)

    return Digest(summary, claims("done"), claims("todo"))


def allocation(directory):
    if directory is None:
        from PySide6.QtCore import QStandardPaths

        folder = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        )
        if not folder:
            raise UserError("无法确定会议纪要保存位置")
        directory = Path(folder) / "meetings"
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    checkpoint = root / f"会议纪要-{now:%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.jsonl"
    with checkpoint.open("x", encoding="utf-8") as file:
        file.write(json.dumps({"schema": 1, "started": now.isoformat()}) + "\n")
    return checkpoint


def _append(path, note, jpeg):
    record = asdict(note)
    if jpeg and valid_image(jpeg):
        record["image"] = base64.b64encode(jpeg).decode("ascii")
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


def valid_image(image):
    return (
        isinstance(image, bytes)
        and 4 <= len(image) <= MAX_JPEG
        and image.startswith(b"\xff\xd8")
        and image.endswith(b"\xff\xd9")
    )


class Journal:
    """One writer at a time. A completed append survives interruption of the next one."""

    def __init__(self, path):
        self.path = path
        self.lock = asyncio.Lock()

    async def append(self, at, source, text, jpeg=None):
        note = Note(max(0, int(at)), source, text.strip()[:8000])
        async with self.lock:
            await asyncio.to_thread(_append, self.path, note, jpeg)


def _thin(items, limit):
    """Retain the beginning and end, and thin the densest part of the timeline."""
    if len(items) <= limit:
        return
    index = min(range(1, len(items) - 1), key=lambda i: items[i + 1][0] - items[i - 1][0])
    items.pop(index)


class Report:
    def __init__(self):
        self.started = None
        self.duration = 0
        self.digest = Digest()
        self.timeline = []
        self.figures = []
        self.warnings = []
        self.speech = 0

    def warn(self, message):
        if message not in self.warnings and len(self.warnings) < 8:
            self.warnings.append(message)

    def _note(self, data):
        if not isinstance(data, dict):
            raise TypeError
        at, source, text = data["at"], data["source"], data["text"]
        if type(at) is not int or not 0 <= at < 10**9 or source not in ("speech", "screen", "gap"):
            raise ValueError
        if not isinstance(text, str) or not text or len(text) > 8000:
            raise ValueError
        self.duration = max(at, self.duration)
        if source == "gap":
            self.warn(text[:250])
            return None
        if source == "speech":
            self.speech += 1
        self.timeline.append((at, source, text[:260]))
        self.timeline.sort()
        _thin(self.timeline, 30)
        image = data.get("image")
        if image:
            jpeg = base64.b64decode(image, validate=True)
            if valid_image(jpeg):
                self.figures.append((at, text[:220], image))
                self.figures.sort()
                _thin(self.figures, MAX_FIGURES)
        return Note(at, source, text)

    def batches(self, path):
        """Read one bounded group, including on recovery of an interrupted file."""
        with path.open("rb") as file:
            try:
                header = json.loads(file.readline(1024))
                if header["schema"] != 1:
                    raise ValueError
                self.started = datetime.fromisoformat(header["started"])
            except (KeyError, TypeError, ValueError, RecursionError):
                raise UserError("无效的会议检查点") from None
            batch = []
            used = 0
            while line := file.readline(MAX_LINE):
                if len(line) == MAX_LINE:
                    raise UserError("会议记录过长，无法恢复")
                try:
                    note = self._note(json.loads(line))
                except (ValueError, TypeError, RecursionError, KeyError):
                    self.warn("部分检查点记录已损坏，已跳过。")
                    continue
                if note is None:
                    continue
                if used + len(note.text) > BATCH_SIZE or len(batch) >= 80:
                    yield tuple(sorted(batch, key=lambda n: n.at))
                    batch.clear()
                    used = 0
                used += len(note.text)
                batch.append(note)
            if batch:
                yield tuple(sorted(batch, key=lambda n: n.at))

    async def summarize(self, path, summarize):
        for batch in self.batches(path):
            try:
                data = await summarize(batch, self.digest)
                self.digest = verified_digest(data, batch, self.digest)
            except (UserError, ValueError, TypeError, RecursionError, TimeoutError):
                self.warn("部分片段未能自动整理，请核对时间线。")
        if not self.speech:
            self.warn("没有可核对的系统声音转写。")
        if not self.timeline:
            self.warn("尚未取得有效的会议内容。")

    def clock(self, seconds):
        return (self.started + timedelta(seconds=seconds)).strftime("%H:%M:%S")

    def _claims(self, title, notes):
        if not notes:
            return ""
        points = "".join(f"<li><time>{self.clock(n.at)}</time>{escape(n.text)}</li>" for n in notes)
        return f"<section><h2>{title}</h2><ul>{points}</ul></section>"

    def write(self, path, reason, duration, complete):
        summary = self.digest.summary or "自动摘要暂不可用，请查看下方已记录的内容。"
        end = self.started + timedelta(seconds=max(self.duration, duration))
        status = "会议纪要" if complete else "会议纪要 · 部分记录"
        temporary = path.with_suffix(".html.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                file.write(HEAD)
                file.write(f"<header><h1>{status}</h1><p>{self.started:%Y-%m-%d %H:%M:%S} — ")
                file.write(f"{end:%Y-%m-%d %H:%M:%S}　{escape(reason)}</p></header>")
                for warning in self.warnings:
                    file.write(f"<aside>{escape(warning)}</aside>")
                file.write(f"<h2>会议摘要</h2><p class='summary'>{escape(summary)}</p>")
                if self.digest.done or self.digest.todo:
                    file.write("<p class='hint'>以下摘录来自系统声音转写，时间指片段开始时刻。</p>")
                file.write(self._claims("已完成", self.digest.done))
                file.write(self._claims("待处理", self.digest.todo))
                if self.figures:
                    file.write("<h2>关键画面</h2>")
                    for at, caption, image in self.figures:
                        file.write(
                            f"<figure><img alt='会议画面' src='data:image/jpeg;base64,{image}'>"
                        )
                        file.write(
                            f"<figcaption><time>{self.clock(at)}</time>{escape(caption)}</figcaption></figure>"
                        )
                if self.timeline:
                    file.write("<h2>会议片段</h2><ul>")
                    for at, source, text in self.timeline:
                        kind = "转写" if source == "speech" else "画面"
                        file.write(f"<li><time>{self.clock(at)}　{kind}</time>{escape(text)}</li>")
                    file.write("</ul>")
                file.write("</main></html>")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return MeetingResult(path, reason, summary, complete)


HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>会议纪要</title>
<style>
body{margin:0;background:#f4f7f5;color:#15201d;font:16px/1.8 system-ui,'Microsoft YaHei',sans-serif}
main{max-width:860px;margin:auto;padding:4vw;background:#fff;overflow-wrap:anywhere}
header{border-top:4px solid #13855e;padding-top:16px}h1{margin:0;font-size:32px}
h2{font-size:20px;margin:32px 0 10px}p{margin:8px 0}.summary{white-space:pre-wrap}
header p,.hint,figcaption,time{font-size:14px;color:#4a6258}
ul{list-style:none;margin:0;padding:0}li{padding:10px 0;border-bottom:1px solid #e7eeea}
time{display:inline-block;margin-right:20px;font-variant-numeric:tabular-nums;color:#156349}
aside{background:#fff2de;padding:8px 14px;margin-top:12px}figure{margin:20px 0;break-inside:avoid}
img{display:block;width:100%;height:auto;border-radius:8px}figcaption{padding:7px 0}
@media print{body{background:white}main{padding:0}h2{break-after:avoid}}
</style><main>"""
