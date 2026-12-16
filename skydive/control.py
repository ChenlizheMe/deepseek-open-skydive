"""Shared execution pacing and ephemeral per-mode context."""

import asyncio
from dataclasses import dataclass, field
from time import monotonic

from .preferences import SPEEDS


@dataclass
class Pace:
    speed: float = 1.0
    paused: bool = False
    speaking: bool = False
    desktop: bool = False

    def change(self, action):
        if isinstance(action, float):
            self.speed = action
        elif action in ("pause", "resume"):
            self.paused = action == "pause"
        else:
            step = 1 if action == "faster" else -1
            nearest = (
                SPEEDS.index(self.speed)
                if self.speed in SPEEDS
                else min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - self.speed))
            )
            index = max(0, min(len(SPEEDS) - 1, nearest + step))
            self.speed = SPEEDS[index]
        return "已暂停" if self.paused else f"速度 {self.speed:g}×"

    async def checkpoint(self):
        while self.paused or (self.desktop and self.speaking):
            await asyncio.sleep(0.025)

    async def delay(self, duration):
        # Re-read speed every 40 ms, even during a long sleep or drag.
        remaining = duration
        while remaining > 0:
            await self.checkpoint()
            speed = self.speed
            start = monotonic()
            await asyncio.sleep(min(0.04, remaining / speed))
            remaining -= (monotonic() - start) * speed


@dataclass
class Memory:
    turns: list = field(default_factory=list)

    def clear(self):
        self.turns.clear()

    def context(self, scope, prefs):
        if not prefs.memory:
            self.clear()
            return []
        threshold = monotonic() - prefs.expiry * 60
        self.turns = [entry for entry in self.turns if entry[0] >= threshold]
        return [item for _, mode, item in self.turns if mode == scope][-prefs.memory :]

    def add(self, scope, prefs, text, outcome, drawing=""):
        if not prefs.memory:
            self.clear()
            return
        item = {"口述": text[-500:], "结果": outcome[:160]}
        if drawing:
            item["图形"] = drawing[:3500]
        now = monotonic()
        threshold = now - prefs.expiry * 60
        fresh = [entry for entry in self.turns if entry[0] >= threshold]
        current = [entry for entry in fresh if entry[1] == scope]
        current.append((now, scope, item))
        self.turns = [entry for entry in fresh if entry[1] != scope]
        self.turns.extend(current[-prefs.memory :])
        # Separate windows do not share conversation, even with a busy desktop.
        self.turns = self.turns[-8 * prefs.memory :]
