"""What the kitchen mic last heard on the turntable (kitchen-mic/bridge/vinyl.py).

The bridge POSTs /vinyl on every change: {title, artist, album, at} when a
record's song is recognised, {} when it stops. "What song is this?" reads it
when Music Assistant has nothing playing. In memory only — a restart forgets
it, and the next re-check (≤ 3 min) tells us again.
"""

import threading
import time

MAX_AGE_S = 30 * 60  # a song the bridge never cleared (it died) goes stale

_lock = threading.Lock()
_state: dict = {}


def set_state(body: dict) -> None:
    global _state
    with _lock:
        _state = ({k: str(body.get(k) or "")[:120] for k in ("title", "artist", "album")}
                  | {"at": float(body.get("at") or time.time())}
                  if body.get("title") and body.get("artist") else {})


def current() -> dict | None:
    with _lock:
        if _state and time.time() - _state["at"] < MAX_AGE_S:
            return dict(_state)
    return None


def spoken() -> str | None:
    """'This is <title> by <artist>, from <album>, on the record player.'"""
    song = current()
    if not song:
        return None
    reply = f"This is {song['title']} by {song['artist']}"
    if song["album"] and song["album"].lower() != song["title"].lower():
        reply += f", from {song['album']}"
    return reply + ", on the record player."
