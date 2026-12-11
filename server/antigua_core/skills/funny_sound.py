"""Play a funny sound clip ("make a funny noise").

The clips come from server/scripts/fetch_funny_sounds.py, already mixed to
half Antigua's voice level. Nothing is synthesized: the reply text is only
for the logs and the mic's mute sizing.
"""

from __future__ import annotations

import logging
import secrets

from antigua_core import turn

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response:
    """Play one of the funny sound clips at random.

    Args:
        t: The turn.

    Returns:
        The response around the clip.
    """
    sounds = sorted(turn.B.static_audio_dir.glob("funny_*.wav")) if turn.B.static_audio_dir else []
    if not sounds:
        return turn.speak(t, "I don't have any funny sounds yet.")
    wav = secrets.choice(sounds)
    log.info("Funny sound: %s", wav.name)
    return turn.resp(
        t, wav.stem.removeprefix("funny_").replace("-", " "), str(wav), action="funny_sound"
    )
