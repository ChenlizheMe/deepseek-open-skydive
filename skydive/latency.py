"""In-memory counters for one dialogue. No request or application data is recorded."""

from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic


@dataclass(slots=True)
class _Wait:
    count: int = 0
    seconds: float = 0.0
    pending: int = 0
    started: float = 0.0

    def duration(self):
        elapsed = self.seconds
        if self.pending:
            elapsed += monotonic() - self.started
        value = f"{elapsed:.1f}s" if elapsed >= 1 else f"{elapsed * 1000:.0f}ms"
        return value + "…" if self.pending else value


class Latency:
    def __init__(self):
        self.speech = _Wait()
        self.model = _Wait()
        self.app = _Wait()
        self.thinking = 0
        self.refresh = lambda: None

    @classmethod
    def of(cls, owner):
        """Allow lightweight agents and sessions without instrumentation."""
        meter = getattr(owner, "latency", None)
        return meter if isinstance(meter, cls) else cls()

    def request(self, *, speech=False, thinking=False):
        return self._measure(self.speech if speech else self.model, thinking and not speech)

    def launch(self):
        return self._measure(self.app)

    @contextmanager
    def _measure(self, wait, thinking=False):
        # A simultaneous quick decision and consultation share wall-clock time.
        if not wait.pending:
            wait.started = monotonic()
        wait.pending += 1
        wait.count += 1
        if thinking:
            self.thinking += 1
        try:
            self.refresh()
            yield
        finally:
            wait.pending -= 1
            if not wait.pending:
                wait.seconds += monotonic() - wait.started
            self.refresh()

    def summary(self):
        parts = []
        if self.speech.count:
            parts.append(f"转写 {self.speech.duration()}")
        model = f"模型 {self.model.count} 次"
        if self.model.count:
            model += f" {self.model.duration()}（思考 {self.thinking} 次）"
        parts.append(model)
        if self.app.count:
            parts.append(f"唤起 {self.app.duration()}")
        return " · ".join(parts)
