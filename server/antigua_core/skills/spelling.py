"""Spell a word out loud ("how do you spell necessary")."""

from __future__ import annotations

from antigua_core import turn
from antigua_core.intents import utility

# Letter names as words, so TTS says "double-you", not a bare "w".
_LETTER_NAMES = dict(
    zip(
        "abcdefghijklmnopqrstuvwxyz",
        [
            "ay",
            "bee",
            "see",
            "dee",
            "ee",
            "eff",
            "gee",
            "aitch",
            "eye",
            "jay",
            "kay",
            "el",
            "em",
            "en",
            "oh",
            "pee",
            "cue",
            "ar",
            "ess",
            "tee",
            "you",
            "vee",
            "double-you",
            "ex",
            "why",
            "zee",
        ],
        strict=True,
    )
)


def handle(t: turn.Turn) -> turn.Response | None:
    """Spell the asked word, letter by letter.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    word = utility.parse_spell(t.transcript)
    if word is None:
        return None
    letters = [_LETTER_NAMES.get(c, c) for c in word if c.isalpha()]
    return turn.speak(t, f"{word.capitalize()} is spelled {', '.join(letters)}.")
