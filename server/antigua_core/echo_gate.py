"""Speaker ID must not take a cloned voice for its person (voice packs Phase 4).

A pack's clone scores 0.38–0.48 against its person's speaker profile, inside
the range real speech scores (0.42–0.65), so no similarity bar separates them.
Timing does: the server knows when it plays a clone. Each wav it makes is
noted with its voice and length; each publish of one to a speaker opens a
window (queued behind what's already playing, as the satellite plays them in
order). A clip recorded while a clone of person P was audible is never
identified as P. It falls back to asking, the same as an unknown voice, which
is the safe direction (speaker_id.py).
"""

from __future__ import annotations

import threading
import time
import wave
from collections import OrderedDict
from pathlib import Path

TAIL_S = 1.0          # the room's reverb, the satellite's late start
KEEP_S = 300          # forget windows older than this
_MAX_FILES = 512

_lock = threading.Lock()
_files: OrderedDict[str, tuple[str, float]] = OrderedDict()   # wav name -> (person, seconds)
_windows: list[tuple[float, float, str]] = []                # (start, end, person)
_queue_end = 0.0


def wav_seconds(path: str) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate())
    except (OSError, wave.Error, EOFError, ZeroDivisionError):
        return 0.0


def note_file(path: str, person: str | None) -> None:
    """A wav synthesized in a cloned voice of person (None: not a person's voice)."""
    if not person or not path:
        return
    with _lock:
        _files[Path(path).name] = (person.lower(), wav_seconds(path))
        _files.move_to_end(Path(path).name)
        while len(_files) > _MAX_FILES:
            _files.popitem(last=False)


def note_published(audio_url: str, now: float | None = None, hold_s: float = 0.0) -> None:
    """A wav sent to a speaker: if it's a clone, open its playing window.
    hold_s: at least this long (an alarm repeats until stopped; see stopped())."""
    global _queue_end
    now = time.time() if now is None else now
    name = audio_url.rsplit("/", 1)[-1]
    with _lock:
        hit = _files.get(name)
        start = max(now, _queue_end)
        if hit is None:
            return
        person, seconds = hit
        _queue_end = start + seconds
        _windows.append((start, max(_queue_end, start + hold_s) + TAIL_S, person))
        _windows[:] = [w for w in _windows if w[1] > now - KEEP_S]


def stopped(now: float | None = None) -> None:
    """Playback was stopped (an alarm acknowledged): close every open window."""
    global _queue_end
    now = time.time() if now is None else now
    with _lock:
        _windows[:] = [(st, min(e, now + TAIL_S), who) for st, e, who in _windows]
        _queue_end = min(_queue_end, now)


def heard_clone_of(person: str, clip_start: float, clip_end: float) -> bool:
    """Was a clone of person playing at any point of [clip_start, clip_end]?"""
    p = person.lower()
    with _lock:
        return any(who == p and s < clip_end and e > clip_start for s, e, who in _windows)


def reset() -> None:
    global _queue_end
    with _lock:
        _files.clear()
        _windows.clear()
        _queue_end = 0.0
