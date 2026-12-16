"""Live voice acceptance in a clean browser. No desktop input or desktop capture."""

import asyncio
import getpass
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from skydive import harness
from skydive.agent import API, DeepSeek, UserError
from skydive.browser import Browser
from skydive.island import Island
from skydive.preferences import Preferences
from skydive.session import Session
from skydive.workflow import Workflow


async def check(key, utterances):
    folder = Path("artifacts") / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(exist_ok=True, parents=True)
    print("Run:", folder, flush=True)
    browser = Browser(headless=True)

    async def approve(screen, proposal, target=None):
        print("Model:", proposal.action, proposal.preview, flush=True)
        if proposal.executable:
            preview = folder / "review.jpg"
            preview.write_bytes(await browser.capture(include_art=True))
            if (
                not sys.stdin.isatty()
                or input(f"Inspect {preview} {proposal.point}. Type F9 to approve: ").strip()
                != "F9"
            ):
                raise UserError("Action cancelled")

    try:
        async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
            agent = DeepSeek(key, client)
            agent.scope = "独立浏览器"
            island = Island()
            island.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            session = Session(island, client, key)
            session.configure(Preferences(all_access=False))
            agent.preferences = session.preferences
            session.browser = browser
            session._approve = approve
            for i, utterance in enumerate(utterances):
                response = await client.post(
                    API + "/v1/tools/tts",
                    headers={"Authorization": "Bearer " + key},
                    json={"text": utterance, "format": "wav"},
                )
                response.raise_for_status()
                transcript = await agent.transcribe(response.content)
                print("ASR:", transcript, flush=True)
                await session.clear_art()
                agent.context = session.memory.context(agent.scope, session.preferences)
                # This probe runs only in a disposable page. Never dispatch to
                # local applications, meeting capture or other desktop services.
                request = harness.choose(transcript)
                session.route = (
                    request if request.fast and not request.subject else harness.Task("desktop")
                )
                workflow = Workflow(session, QApplication.primaryScreen(), None, transcript, agent)
                out, _ = await workflow.run()
                session.memory.add(
                    agent.scope, session.preferences, transcript, out, session.drawing
                )
                await asyncio.sleep(0.4)
                print("Result:", out, flush=True)
                (folder / f"step-{i + 1}.jpg").write_bytes(await browser.capture(include_art=True))
    finally:
        if browser.active:
            (folder / "last.jpg").write_bytes(await browser.capture(include_art=True))
        await browser.close()


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Provide one or more utterances as arguments")
    app = QApplication([])
    secret = os.environ.pop("DEEPSEEK_API_KEY", None) or getpass.getpass("API Key: ")
    try:
        asyncio.run(check(secret, sys.argv[1:]))
    except (UserError, httpx.HTTPError) as exc:
        print(exc if isinstance(exc, UserError) else type(exc).__name__)
        raise SystemExit(1) from None
