"""What's true in the house right now, for chat turns (grounded chat, Phase 1:
the grounded chat design notes).

A chat turn used to get only the clock, so the 4B model gave its replies
colour by inventing it: "the heat" on a 55°F December day, "the recipe on
the kitchen display", "Morning!" after lunch. Now it gets a few true lines:
the part of the day, the weather here, what's playing, what the display
shows and the timers. These are the only house facts it has. claims.py
(Phase 2) checks what she says against facts().

Who's home is deliberately left out (user decision 2026-12-08).

Weather, music and the display cost a network call each, so a background
thread refreshes them every REFRESH_S. A turn only reads the cache: no wait,
and a line that couldn't be read is left out, never guessed.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from . import claims

log = logging.getLogger("antigua_core")

REFRESH_S = 30
STALE_S = 300   # an older line than this is dropped, not stated

# Only the clock goes in the hint. Measured 2026-12-08 (chat_eval phase1/1b):
# with the weather, music and display lines in it, the 4B model talked about
# them unasked (weather in 12 of 61 small-talk replies, up from 6), whatever
# the hint said about not bringing them up. The other lines stay in facts(),
# which claims.py checks replies against.
HINT_HEAD = "Right now: "
HINT_TAIL = (" You don't see or hear the house, and you know nothing about today, the weather or "
             "the people here beyond what they tell you, so never describe any of it. Your "
             "opinions, tastes and feelings are yours to make up.")


def daypart(hour: int) -> str:
    """The part of the day, the way she'd say it."""
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


@dataclass
class _Line:
    text: str
    at: float


@dataclass
class Sources:
    """Where each fact comes from; any can be None (that line is left out).
    weather() -> (temp_f, sky, sentence); music() and display() -> a sentence
    or ""; timers() -> a sentence (cheap, read every turn)."""

    weather: Callable[[], tuple[int, str, str] | None] | None = None
    music: Callable[[], str] | None = None
    display: Callable[[], str] | None = None
    timers: Callable[[], str] | None = None


@dataclass
class HouseNow:
    """The cached snapshot and its refresher."""

    sources: Sources
    _lines: dict[str, _Line] = field(default_factory=dict)
    _temp: tuple[int, str, float] | None = None   # (temp_f, sky, when)
    _started: bool = False

    def start(self) -> None:
        """Refresh once in the background now, then every REFRESH_S."""
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._loop, name="house-now", daemon=True).start()

    def _loop(self) -> None:
        while _snapshot is self:   # a newer install() retires this one
            self.refresh()
            time.sleep(REFRESH_S)

    def refresh(self) -> None:
        """Read every slow source once; a failing one keeps its last good line."""
        now = time.time()
        src = self.sources
        if src.weather:
            got = _safe(src.weather)
            if got:
                temp, sky, sentence = got
                self._temp = (temp, sky, now)
                self._lines["weather"] = _Line(sentence, now)
        for key, fn in (("music", src.music), ("display", src.display)):
            if fn:
                text = _safe(fn)
                if text is not None:
                    self._lines[key] = _Line(text, now)

    def lines(self, now: datetime | None = None) -> list[str]:
        """The true lines for this moment, freshest first in importance."""
        now = now or datetime.now()
        out = [f"It's {now:%A}, {now:%-I:%M} in the {daypart(now.hour)}."]
        fresh = time.time() - STALE_S
        out += [ln.text for key in ("weather", "music", "display")
                for ln in [self._lines.get(key)] if ln and ln.text and ln.at >= fresh]
        if self.sources.timers:
            timers = _safe(self.sources.timers)
            if timers:
                out.append(timers)
        return out

    def hint(self, now: datetime | None = None) -> str:
        """The per-turn hint line: the time of day only (see HINT_HEAD)."""
        return HINT_HEAD + self.lines(now)[0] + HINT_TAIL

    def facts(self, now: datetime | None = None) -> claims.Facts:
        """The same, for claims.unsupported() (Phase 2)."""
        now = now or datetime.now()
        temp, sky = None, ""
        if self._temp and self._temp[2] >= time.time() - STALE_S:
            temp, sky = self._temp[0], self._temp[1]
        return claims.Facts(now=now, temp_f=temp, sky=sky, house=self.lines(now)[1:])


def _safe(fn):
    try:
        return fn()
    except Exception:   # a source down costs its line, never the turn
        log.debug("house_now source failed", exc_info=True)
        return None


# ── Phrasing the sources ─────────────────────────────────────────────────────

def weather_line(fc) -> tuple[int, str, str] | None:
    """(temp_f, sky, sentence) from a weather.Forecast for home."""
    from .weather import _wmo_desc   # noqa: PLC0415 — weather pulls in a lot; only when used
    if fc is None or fc.stale:
        return None
    sky = _wmo_desc(fc.current.code)
    today = fc.days[0] if fc.days else None
    text = f"Outside it's {fc.current.temp_f}°F and {sky}"
    if today:
        text += f", high {today.high_f}, low {today.low_f}"
        if today.rain_pct >= 30:
            text += f", {today.rain_pct}% chance of rain"
    return fc.current.temp_f, sky, text + "."


def display_line(status: dict) -> str:
    """What the kitchen display shows, from pineda's display_status."""
    take = status.get("takeover")
    if take:
        kind = take.get("kind", "card") if isinstance(take, dict) else "card"
        title = take.get("title") if isinstance(take, dict) else None
        return f"The kitchen display is showing a {kind} card{f' ({title})' if title else ''}."
    if status.get("camera_streaming"):
        return "The kitchen display is showing a camera."
    if status.get("clock_mode"):
        return "The kitchen display shows the photo clock."
    return "The kitchen display shows the dashboard."


def music_line(spoken: str) -> str:
    """The music skill's now-playing answer as a fact line."""
    s = (spoken or "").strip()
    if not s or "couldn't reach" in s:
        return ""
    if s.lower().startswith("nothing"):
        return "No music is playing."
    if s.startswith("This is "):
        return "Playing now: " + s[len("This is "):]
    if s.startswith("Paused: "):
        return "The music is paused: " + s[len("Paused: "):]
    return s


_snapshot: HouseNow | None = None


def install(sources: Sources) -> HouseNow:
    """The process-wide snapshot (pipeline.init calls this) and its refresher."""
    global _snapshot
    _snapshot = HouseNow(sources)
    _snapshot.start()
    return _snapshot


def get() -> HouseNow | None:
    """The installed snapshot, or None before install()."""
    return _snapshot
