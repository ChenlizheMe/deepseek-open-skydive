"""Send generated audio through the production voice pipeline, without taking desktop actions."""

import asyncio
import getpass
import os
from unittest.mock import patch

import httpx
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from skydive import audio
from skydive.agent import API, DeepSeek, UserError
from skydive.island import Island
from skydive.session import Session


async def main(key):
    async with httpx.AsyncClient(trust_env=False, timeout=40) as client:
        chunks = []
        for words in ("帮我打开", "浏览器", "向下翻一页"):
            response = await client.post(
                API + "/v1/tools/tts",
                headers={"Authorization": "Bearer " + key},
                json={"text": words, "format": "pcm"},
            )
            response.raise_for_status()
            rate = 24000
            chunks.append(response.content)
            print("Audio bytes", len(response.content), flush=True)

        island = Island()
        session = Session(island, client, key)
        seen = []

        uploads = []

        async def capture(released, level, preferences):
            # Hand the entire take to the production pipeline at key-up.
            pcm = bytes(rate * 2 * 2).join(chunks)
            size = rate // audio.BLOCKS_PER_SECOND * 2
            for i in range(0, len(pcm), size):
                level(min(1.0, (audio.amplitude(pcm[i : i + size]) / 4200) ** 0.6))
                await asyncio.sleep(1 / audio.BLOCKS_PER_SECOND)
            if seen or uploads:
                raise UserError("在松开快捷键前开始了识别或执行")
            session.edge("talk", False)
            return audio.encode_wav(pcm, rate)

        async def handle(screen, focus, transcript, agent):
            print("Complete:", transcript, "while held:", not session.released.is_set(), flush=True)
            seen.append(transcript)
            return "已识别", None

        class Traced(DeepSeek):
            async def transcribe(self, wav):
                uploads.append(len(wav))
                words = await super().transcribe(wav)
                print("ASR", words, flush=True)
                return words

            async def complete(self, phrase):
                result = await super().complete(phrase)
                print("Intent", phrase, result, flush=True)
                return result

        with (
            patch("skydive.session.DeepSeek", Traced),
            patch("skydive.audio.record", side_effect=capture),
            patch.object(session, "_perform", side_effect=handle),
        ):
            session.edge("talk", True)
            await session.task
            if (
                len(uploads) != 1
                or len(seen) != 1
                or "浏览器" not in seen[0]
                or "翻" not in seen[0]
            ):
                print("Check failed:", island.title, seen)
                return False
            session.stop()
            return True


if __name__ == "__main__":
    secret = os.environ.pop("DEEPSEEK_API_KEY", None) or getpass.getpass("API Key: ")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with QEventLoop(app) as loop:
        asyncio.set_event_loop(loop)
        try:
            passed = loop.run_until_complete(main(secret))
        except (httpx.HTTPError, UserError) as error:
            print(type(error).__name__)
            raise SystemExit(1) from None
    if not passed:
        raise SystemExit(1)
