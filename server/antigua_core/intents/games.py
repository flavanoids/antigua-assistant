"""Games on the kitchen display (PinedaView's NES games, ADR 0051):
"let's play Tetris", "pause the game", "resume Tetris", "I'm done playing".

Pure regex. A game is named by a word in GAME_WORDS (seeded with the
household's games; pineda.games_list() adds the rest at start-up) or by the
word "game" itself. Bare "pause" / "resume" / "quit" while a game is up are
parse_game_bare's: the pipeline checks the screen before taking them.
"""

import re

GAME_WORDS: set[str] = {"tetris"}
"""Lower-case first words of the display's games ("tetris" for Tetris Zero):
enough to tell "play tetris" from "play Taylor Swift"."""

# "Play the Tetris theme" is music.
_MUSIC_AFTER = r"(?!\s+(?:theme|song|music|soundtrack|remix|on\s+(?:spotify|apple\s+music)))"


def set_game_words(names: list[str]) -> None:
    """The display's game names ("Tetris Zero", "Dr. Mario") → GAME_WORDS."""
    for name in names:
        words = re.findall(r"[a-z0-9]+", name.lower())
        if not words:
            continue
        GAME_WORDS.add(" ".join(words))                 # "tetris zero", "dr mario"
        key = next((w for w in words if w not in _FILLER), "")
        if len(key) >= 4:
            GAME_WORDS.add(key)                         # "tetris", "mario"


_FILLER = {"dr", "the", "super", "a", "of"}


def _game() -> str:
    names = "|".join(sorted((re.escape(w).replace(r"\ ", r"\s+") for w in GAME_WORDS),
                            key=len, reverse=True))
    return rf"(?:{names})"


def _re(pattern: str) -> re.Pattern:
    return re.compile(pattern.replace("{GAME}", _game()), re.IGNORECASE)


def _patterns() -> list[tuple[str, re.Pattern]]:
    """(action, pattern), first match wins. Built per call: GAME_WORDS can
    grow after import."""
    named = r"(?P<game>{GAME})" + _MUSIC_AFTER
    the_game = r"(?:(?:the|my|our)\s+)?(?:game|video\s*game)"
    table = [
        ("fresh", rf"\b(?:start|play|begin)\s+(?:a\s+)?new\s+game\s+of\s+{named}"),
        ("fresh", r"\b(?:start|play|begin)\s+(?:a\s+)?new\s+game\b"),
        ("fresh", rf"\b(?:new\s+game\s+of|restart)\s+{named}"),
        ("fresh", rf"\b(?:start|play)\s+{named}\s+(?:over|from\s+the\s+(?:start|beginning))\b"),
        ("fresh", rf"\brestart\s+{the_game}\b"),
        ("pause", rf"\bpause\s+{the_game}\b"),
        ("pause", rf"\bpause\s+{named}"),
        ("resume", rf"\b(?:resume|unpause|un-pause|continue|go\s+back\s+to)\s+{the_game}\b"),
        ("resume", rf"\b(?:resume|unpause|un-pause|continue|go\s+back\s+to)\s+{named}"),
        ("resume", r"^(?:let'?s\s+)?keep\s+playing\b"),
        ("exit", rf"\b(?:exit|quit|close|stop|end|leave|turn\s+off|put\s+away)\s+{the_game}\b"),
        ("exit", rf"\b(?:exit|quit|close|end|leave|turn\s+off|put\s+away)\s+{named}"),
        ("exit", rf"\bstop\s+playing\s+{named}"),
        ("exit", r"\b(?:i'?m|we'?re)\s+(?:all\s+)?done\s+playing\b"),
        ("play", rf"\b(?:play|load|start|open|launch|fire\s+up|boot\s+up|put\s+on|bring\s+up)\s+"
                 rf"(?:(?:a|some|the)\s+)?(?:game\s+of\s+)?{named}"),
        ("play", rf"\b(?:let'?s|i\s+want\s+to|can\s+we|wanna)\s+play\s+"
                 rf"(?:some\s+|a\s+game\s+of\s+)?{named}"),
        ("play", r"\b(?:play|load|start)\s+(?:a|the)\s+(?:video\s*)?game\s*[.!?]?$"),
        ("play", r"\blet'?s\s+play\s+(?:a\s+)?(?:video\s*)?game\b"),
    ]
    return [(action, _re(p)) for action, p in table]


def parse_game_request(transcript: str) -> tuple[str, str] | None:
    """(action, game said or "") for a request that names a game or "the
    game": action is play, fresh, pause, resume or exit. None otherwise."""
    text = transcript.strip()
    for action, pattern in _patterns():
        m = pattern.search(text)
        if m:
            return action, (m.groupdict().get("game") or "").strip()
    return None


_BARE = {
    "pause": re.compile(r"^(?:pause|pause\s+it|hold\s+on|wait)$", re.I),
    "resume": re.compile(r"^(?:resume|unpause|un-pause|continue|go|play|keep\s+going|i'?m\s+ready|ready)$", re.I),
    "exit": re.compile(r"^(?:quit|exit|stop|stop\s+playing|i'?m\s+done|we'?re\s+done|done|that'?s\s+enough)$",
                       re.I),
}


def parse_game_bare(transcript: str) -> str | None:
    """A bare "pause" / "resume" / "quit" — the game's only while one is up."""
    text = re.sub(r"[.!?,]+$", "", transcript.strip()).strip()
    for action, pattern in _BARE.items():
        if pattern.match(text):
            return action
    return None
