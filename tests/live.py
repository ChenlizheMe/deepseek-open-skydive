"""Opt-in integration check. Only synthesized speech and a private Qt widget leave the process."""

import asyncio
import getpass
import os

import httpx
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from skydive.agent import API, DeepSeek, UserError
from skydive.desktop import Frame, locate


async def check(key):
    widget = QWidget()
    widget.resize(960, 540)
    widget.setStyleSheet("""
        QWidget {background: #f4f7fc; color:#142345; font-size: 22px;}
        QPushButton {background:#165cef; color:white; border-radius:12px;}
    """)
    title = QLabel("项目列表", widget)
    title.setGeometry(60, 38, 370, 56)
    other = QPushButton("归档", widget)
    other.setGeometry(100, 350, 180, 62)
    button = QPushButton("新建项目", widget)
    button.setGeometry(640, 112, 210, 64)
    status = []
    button.clicked.connect(lambda: status.append("created"))
    image = widget.grab().toImage()
    frame = Frame(widget.rect(), widget.screen(), image)
    async with httpx.AsyncClient(timeout=35, trust_env=False) as client:
        agent = DeepSeek(key, client)
        command = "请点击新建项目按钮。"
        response = await client.post(
            API + "/v1/tools/tts",
            headers={"Authorization": "Bearer " + key},
            json={"text": command, "format": "wav"},
        )
        print(f"TTS HTTP {response.status_code}", flush=True)
        speech_ok = False
        if response.status_code == 200:
            try:
                command = await agent.transcribe(response.content)
                print("ASR", command, flush=True)
                speech_ok = "新建" in command
            except UserError as error:
                print("ASR", error, flush=True)

        proposal = await agent.plan(command, frame.jpeg(), [])
        print("Vision", proposal.action, proposal.point, flush=True)
        if proposal.action != "click" or proposal.point is None:
            raise UserError("模型未返回点击操作")
        pos = locate(frame.bounds, proposal.point)
        target = widget.childAt(pos)
        if target is not button:
            raise UserError(f"定位未命中测试控件 ({pos.x()}, {pos.y()})")
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFrom(widget, pos))
        if status != ["created"]:
            raise UserError("控件未收到点击")
        print("PASS private Qt button", flush=True)
        if not speech_ok:
            raise UserError("语音链路未通过")


if __name__ == "__main__":
    app = QApplication([])
    try:
        asyncio.run(check(os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("API Key: ")))
    except (UserError, httpx.HTTPError) as exc:
        print(str(exc) if isinstance(exc, UserError) else type(exc).__name__)
        raise SystemExit(1) from None
