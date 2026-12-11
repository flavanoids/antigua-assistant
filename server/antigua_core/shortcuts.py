"""Household shortcuts: a phrase the house says → what Antigua does for it.

They live in server/config/shortcuts.yaml (git-ignored; shortcuts.example.yaml
is the tracked sample), reloaded whenever the file changes, so adding one
needs no restart and nothing household-specific sits in the code:

    shortcuts:
      - say: [play classic for the dogs, play classical for the dogs]
        play: https://music.apple.com/us/playlist/…/pl.…   # or an MA uri
        shuffle: true
        volume: 30                  # 0-100, set every time (play: only)
      - say: bedtime sounds
        do: play rain sounds for an hour        # any request Antigua knows

`do:` is said again as if someone had asked it, so a shortcut can reach any
skill. `play:` starts one exact playlist/album/song (a pasted Apple Music link
works) and is what to use when a spoken name would be ambiguous. `speaker:`
picks a speaker, and a trailing "in the living room" on the spoken phrase
overrides it.

A match is the whole request, give or take "hey Antigua", "can you", "please"
and punctuation, so "play classic for the dogs" never fires inside a longer
sentence. Like the household rules, shortcuts are only ever written by hand:
voice can't add one.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import yaml

from . import settings
from .music_intents import _speaker_suffix

log = logging.getLogger("antigua_core.shortcuts")


@dataclass
class Shortcut:
    """One entry of shortcuts.yaml, its phrases already normalized."""

    say: list[str]
    do: str = ""
    play: str = ""
    shuffle: bool = False
    speaker: str | None = None
    volume: int | None = None    # play: shortcuts only, 0-100


def _volume(raw) -> int | None:
    try:
        return max(0, min(100, int(raw)))
    except (TypeError, ValueError):
        return None


@dataclass
class Match:
    """A request that is a shortcut, and the speaker it should play on."""

    shortcut: Shortcut
    phrase: str
    speaker: str | None      # spoken override, else the shortcut's own


_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay|so|and)\s+)?(?:(?:alexa|antigua)\s+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|go\s+ahead\s+and\s+|let'?s\s+)?")
_TRAIL = re.compile(r"(?:\s+(?:please|for\s+me|now|thanks|thank\s+you))+$")

_lock = Lock()
_cache: dict = {"mtime": None, "items": []}


def path() -> Path:
    """The shortcuts file."""
    return settings.BASE_DIR / "server" / "config" / "shortcuts.yaml"


def norm(text: str) -> str:
    """Lowercase, no punctuation, no "hey Antigua, can you … please"."""
    t = re.sub(r"[^\w\s']", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = _LEAD.sub("", t)
    return _TRAIL.sub("", t).strip()


def _parse(data) -> list[Shortcut]:
    out = []
    for i, raw in enumerate((data or {}).get("shortcuts") or []):
        if not isinstance(raw, dict):
            continue
        say = raw.get("say")
        say = [say] if isinstance(say, str) else [s for s in say or [] if isinstance(s, str)]
        say = [n for n in (norm(s) for s in say) if n]
        do, play = str(raw.get("do") or "").strip(), str(raw.get("play") or "").strip()
        if not say or not (do or play):
            log.warning("Shortcut %d in %s needs `say:` and `do:` or `play:`", i + 1, path().name)
            continue
        out.append(Shortcut(say, do, play, bool(raw.get("shuffle")),
                            str(raw["speaker"]).lower() if raw.get("speaker") else None,
                            _volume(raw.get("volume"))))
    return out


def load() -> list[Shortcut]:
    """The shortcuts, re-read whenever the file changes."""
    p = path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return []
    with _lock:
        if _cache["mtime"] != mtime:
            try:
                _cache["items"] = _parse(yaml.safe_load(p.read_text()))
                log.info("Shortcuts: %d loaded from %s", len(_cache["items"]), p.name)
            except (OSError, yaml.YAMLError) as e:
                log.warning("Shortcuts: %s unreadable, keeping the last good ones: %s", p.name, e)
            _cache["mtime"] = mtime
        return _cache["items"]


def match(text: str, items: list[Shortcut] | None = None) -> Match | None:
    """The shortcut `text` is, if it is one (`items` defaults to the file's)."""
    t = norm(text)
    if not t:
        return None
    rest, spk = _speaker_suffix(t)
    for sc in load() if items is None else items:
        for phrase in sc.say:
            if t == phrase:
                return Match(sc, phrase, sc.speaker)
            if spk and rest == phrase:
                return Match(sc, phrase, spk)
    return None


def command(m: Match) -> str:
    """The request a `do:` shortcut stands for, with any spoken speaker."""
    cmd = m.shortcut.do
    if m.speaker and m.speaker != m.shortcut.speaker:
        cmd = f"{cmd} {'everywhere' if m.speaker == '*' else 'on the ' + m.speaker}"
    elif m.shortcut.speaker and not _speaker_suffix(cmd)[1]:
        cmd = f"{cmd} on the {m.shortcut.speaker}"
    return cmd
