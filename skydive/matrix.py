"""Native shaped streaming captions with adaptive token-by-token pacing.

Spoken prefixes lock into a crisp native text run without ever blanking or
reflowing settled glyphs. During live listening, newly recognized words unveil
continuously left-to-right (~42 ms/grapheme, smoothly accelerating only when the
unrevealed backlog exceeds ~8 graphemes, and flushing at <=10 ms/char on release)
with a soft Black-Ice cyan-blue luminous wave at the active leading character.
"""

from difflib import SequenceMatcher
from functools import lru_cache
from math import ceil, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QTextLayout

from . import theme

STREAM_STEP = 0.042
SPEECH_STEP = 0.014
FINAL_STEP = 0.009
BACKLOG_PIVOT = 8
_PAD = 7


def _matches(old, new):
    """Anchor repeated phrases at both ends before matching interior corrections."""
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    yield 0, 0, prefix
    left, right = len(old), len(new)
    while min(left, right) > prefix and old[left - 1] == new[right - 1]:
        left -= 1
        right -= 1
    yield left, right, len(old) - left
    if min(left, right) > prefix:
        middle = SequenceMatcher(None, old[prefix:left], new[prefix:right])
        for a, b, size in middle.get_matching_blocks():
            yield prefix + a, prefix + b, size


class SpeechScrambler:
    """Adaptive streaming caption pacer keeping settled prefixes rock-solid."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.text = ""
        self.locked = 0
        self._reveal = []
        self._born = []
        self._line = None

    def reveal_all(self):
        """A confirmed transcript must never wait behind the streaming animation."""
        self._born = [0.0] * len(self.text)
        self._reveal = [0.0] * len(self.text)
        self.locked = len(self.text)
        self._line = None

    def finalize(self, now: float):
        """Accelerate any queued streaming graphemes to <=10 ms/char on key release."""
        if not self._reveal:
            return
        due = now + 0.010
        changed = False
        for i, saved in enumerate(self._reveal):
            if saved > due:
                self._born[i] = min(self._born[i], now)
                self._reveal[i] = due
                due += FINAL_STEP
                changed = True
            else:
                due = max(due, saved + FINAL_STEP)
        if changed:
            self._line = None

    def update(self, text: str, now: float, *, listening: bool = False, final: bool = False):
        text = text or ""
        if text == self.text:
            if final:
                self.finalize(now)
            return
        # A shorter preview of the exact same prefix often comes from incomplete audio.
        if listening and not final and self.text.startswith(text):
            return

        times = [None] * len(text)
        born = [now] * len(text)
        for old, new, count in _matches(self.text, text):
            times[new : new + count] = self._reveal[old : old + count]
            born[new : new + count] = self._born[old : old + count]

        new_count = times.count(None)
        if final:
            due = now + 0.010
            for index, saved in enumerate(times):
                if saved is None or saved > due:
                    born[index] = min(born[index], now)
                    times[index] = due
                    due += FINAL_STEP
                else:
                    due = max(due, saved + FINAL_STEP)
        elif listening:
            pending = sum(1 for t in times if t is not None and t > now)
            backlog = pending + new_count
            if backlog > BACKLOG_PIVOT:
                step = max(0.015, STREAM_STEP * (BACKLOG_PIVOT / backlog))
            else:
                step = STREAM_STEP
            frontier = now
            for index, saved in enumerate(times):
                if saved is None:
                    start_t = max(now, frontier - step * 0.45)
                    due = max(frontier + step, now + 0.038)
                    born[index] = start_t
                    times[index] = due
                    frontier = due
                else:
                    frontier = max(frontier, saved)
        else:
            step = min(SPEECH_STEP, 0.29 / max(1, new_count))
            due = now + 0.038
            for index, saved in enumerate(times):
                if saved is None:
                    born[index] = now
                    times[index] = due
                    due += step
                else:
                    due = max(due, saved + step)

        self.text, self._reveal, self._born = text, times, born
        self.locked = self.settled_count(now)
        self._line = None

    def settled_count(self, now: float | None) -> int:
        """Length of the continuous settled prefix. Later slots may also be settled."""
        if now is not None:
            for i, due in enumerate(self._reveal):
                if now < due:
                    return i
        return len(self.text)

    def active(self, now: float | None, listening: bool) -> bool:
        return listening or self.settled_count(now) < len(self.text)

    def tail_length(self, energy: float, now: float, listening: bool) -> int:
        if not listening:
            return 0
        return 3 if not self.text else 2


class _Caption:
    """Shape once per hypothesis. Transition only the glyphs still sliding in."""

    def __init__(self, speech, font, width, listening):
        self.key = (QFont(font), width, listening)
        self.metrics = metrics = QFontMetricsF(font)
        self.em = metrics.horizontalAdvance("的")
        reserve = 1.5 * self.em if listening and width > 5 * self.em else 0
        avail = max(0, int(width - reserve))
        full = speech.text
        text = metrics.elidedText(full, Qt.TextElideMode.ElideLeft, avail) if avail > 0 else ""
        self.layout = layout = QTextLayout(text, font)
        layout.setCacheEnabled(True)
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        self.width = line.horizontalAdvance()
        self.ascent = line.ascent()
        self.cells = []
        self.raster_key = self.ink = None

        # Map each UTF-16 code unit in `text` back to its exact code-point index in
        # `speech.text`. Handles surrogate pairs (emoji / supplementary CJK), combining
        # marks, and left-elision markers ("…" or "...") without drift or IndexError.
        if text == full:
            prefix_chars = 0
            base_slot = 0
        else:
            max_tail = min(len(text), len(full))
            tail_len = 0
            while tail_len < max_tail and text[-1 - tail_len] == full[-1 - tail_len]:
                tail_len += 1
            prefix_chars = len(text) - tail_len
            base_slot = len(full) - tail_len

        u16_to_slot: list[int | None] = []
        for char_idx, ch in enumerate(text):
            mapped = None if char_idx < prefix_chars else (base_slot + char_idx - prefix_chars)
            u16_to_slot.append(mapped)
            if ord(ch) > 0xFFFF:
                u16_to_slot.append(mapped)

        data = text.encode("utf-16-le")
        total_u16 = min(line.textLength(), len(u16_to_slot))
        cursor = 0
        while cursor < total_u16:
            end = min(total_u16, max(cursor + 1, layout.nextCursorPosition(cursor)))
            glyph = data[2 * cursor : 2 * end].decode("utf-16-le", errors="replace")
            x, right = line.cursorToX(cursor)[0], line.cursorToX(end)[0]
            if not glyph.isspace() and right != x:
                valid_slots = [
                    s for s in u16_to_slot[cursor:end] if s is not None and 0 <= s < len(full)
                ]
                if valid_slots:
                    s0, s1 = valid_slots[0], valid_slots[-1] + 1
                    slot = s0
                    start_t = min(speech._born[s0:s1], default=0.0)
                    due = max(speech._reveal[s0:s1], default=0.0)
                else:
                    slot = -1
                    start_t = due = 0.0
                self.cells.append(
                    (slot, glyph, min(x, right), abs(right - x), start_t, due, cursor, end)
                )
            cursor = end

    def strokes(self, hidden, color, scale):
        """Keep the shaped run intact and integrate coverage over physical pixels."""
        key = (tuple((item.start, item.length) for item in hidden), color, scale)
        if self.raster_key == key:
            return self.ink
        width = ceil((self.width + 2 * _PAD) * scale)
        height = ceil((self.metrics.height() + 2 * _PAD) * scale)
        samples = 3 if scale < 1.5 else 2
        source = theme.blank(width / scale, height / scale, scale * samples)
        with QPainter(source) as painter:
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            painter.setPen(QColor(color))
            self.layout.draw(painter, QPointF(_PAD, _PAD), hidden)
        self.ink = source.scaled(
            width,
            height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.ink.setDevicePixelRatio(scale)
        self.raster_key = key
        return self.ink


@lru_cache(maxsize=256)
def _halo(font, glyph, color):
    """Blur each distinct glyph once. Only the soft layer uses a logical-pixel grid."""
    metrics = QFontMetricsF(font)
    emission = theme.blank(
        metrics.horizontalAdvance(glyph) + 2 * _PAD, metrics.height() + 2 * _PAD, 1
    )
    with QPainter(emission) as p:
        p.setFont(font)
        p.setPen(theme.mix(color, "#FFFFFF", 0.72))
        p.drawText(QPointF(_PAD, _PAD + metrics.ascent()), glyph)
    return theme.bloom(emission, radii=(0.95, 2.3, 4.8), weights=(0.75, 0.58, 0.48))


def draw_cyber_speech(
    p: QPainter,
    rect: QRectF,
    scrambler: SpeechScrambler,
    qfont: QFont,
    voice_color,
    accent_color,
    now: float | None,
    *,
    listening: bool,
    energy: float = 0.5,
    glow: bool = True,
):
    """Draw shaped caption run with smooth token-by-token unveiling and leading ice-cyan wave."""
    if rect.isEmpty():
        return
    listening = listening and now is not None
    line = scrambler._line
    if line is None or line.key != (qfont, rect.width(), listening):
        scrambler._line = line = _Caption(scrambler, qfont, rect.width(), listening)
    metrics = line.metrics
    baseline = rect.center().y() + (metrics.ascent() - metrics.descent()) / 2
    accent = QColor(accent_color).name()
    p.save()
    p.setClipRect(rect.adjusted(-6, -3, 4, 4), Qt.ClipOperation.IntersectClip)
    p.translate(rect.left(), baseline)
    p.setFont(qfont)
    opacity = p.opacity()
    hidden, emerging = [], []
    unveiled_right = 0.0
    has_unborn = False
    halo_y = -metrics.ascent() - _PAD
    if glow:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setOpacity(opacity * 0.4)
    for _slot, glyph, x, width, start_t, due, start, end in line.cells:
        if now is not None and now < due:
            # Combine adjacent hidden cells so QTextLayout never leaks intermediate strokes.
            if hidden and hidden[-1].start + hidden[-1].length == start:
                hidden[-1].length = end - hidden[-1].start
            else:
                hide = QTextLayout.FormatRange()
                hide.start, hide.length = start, end - start
                hide.format.setForeground(Qt.GlobalColor.transparent)
                hidden.append(hide)
            if listening and now < start_t:
                has_unborn = True
                continue
            span = max(0.024, due - start_t)
            raw = max(0.0, min(1.0, (now - start_t) / span))
            ease = theme.ease_out(raw)
            lead = max(0.28, 0.72 - len(emerging) * 0.07)
            fade = lead + (1.0 - lead) * ease
            dy = (1.0 - ease) * 3.0
            emerging.append((x, width, glyph, dy, fade, ease))
            unveiled_right = max(unveiled_right, x + width)
        else:
            unveiled_right = max(unveiled_right, x + width)
            if glow:
                p.drawImage(QPointF(x - _PAD, halo_y), _halo(qfont, glyph, accent))
    p.setOpacity(opacity)
    scale = p.device().devicePixelRatioF() if p.device() else 1.0
    ink = line.strokes(hidden, voice_color, scale)
    # Snap the settled bitmap to the device grid without rounding individual glyphs.
    x_snap = round((rect.left() - _PAD) * scale) / scale - rect.left()
    y_snap = round((baseline - line.ascent - _PAD) * scale) / scale - baseline
    p.drawImage(QPointF(x_snap, y_snap), ink)

    # Smoothly slide & fade in the unveiled real glyphs, with a soft ice-cyan wave at the head.
    for idx, (x, width, glyph, dy, fade, ease) in enumerate(emerging):
        p.setOpacity(opacity * fade)
        if glow:
            p.drawImage(QPointF(x - _PAD, halo_y + dy), _halo(qfont, glyph, accent))
            if listening and idx == len(emerging) - 1:
                crest = theme.glow_dot(accent, 12, round(scale * 100) / 100)
                p.setOpacity(opacity * fade * 0.46)
                p.drawImage(QPointF(x + width * 0.5 - 12, -metrics.ascent() * 0.42 - 12 + dy), crest)
                p.setOpacity(opacity * fade)
        p.setPen(theme.mix(accent, voice_color, 0.14 + 0.60 * ease))
        p.drawText(QPointF(x, dy), glyph)

    # Continuous breathing ice-cyan voice pulse riding smoothly ahead of the unveiled frontier.
    if listening and (not emerging or has_unborn):
        count = scrambler.tail_length(energy, now, True)
        frontier_x = unveiled_right if (has_unborn or emerging) else line.width
        base_x = (frontier_x + 6.0) if (scrambler.text and frontier_x > 0) else 2.0
        mid_y = -(metrics.ascent() - metrics.descent()) * 0.36
        p.setPen(Qt.PenStyle.NoPen)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(count):
            dot_x = base_x + i * 6.0
            if dot_x + 4.0 > rect.width():
                break
            wave = 0.5 + 0.5 * sin(now * 6.4 - i * 1.05)
            fade = (0.86, 0.60, 0.36)[i] * (0.65 + 0.35 * max(energy, wave))
            h = 2.6 + (3.6 + 3.2 * energy) * wave
            p.setOpacity(opacity * fade)
            p.setBrush(theme.mix(accent, voice_color, 0.22))
            p.drawRoundedRect(QRectF(dot_x, mid_y - h / 2, 2.4, h), 1.2, 1.2)
    p.restore()
