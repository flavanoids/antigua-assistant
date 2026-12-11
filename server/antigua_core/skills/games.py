"""NES games on the kiosk: play, start over, pause, resume, exit.

The game's sound comes out of the same speakers as the music, so starting
one pauses the music.
"""

from __future__ import annotations

import logging

from antigua_core import pineda as pineda_skill
from antigua_core import turn
from antigua_core.intents.games import parse_game_bare, parse_game_request
from antigua_core.music_intents import parse_music
from antigua_core.skills import screen

log = logging.getLogger("antigua_core")


def _pause_music() -> None:
    try:
        if turn.B.music is not None and turn.B.music.playing():
            turn.B.music.handle(parse_music("pause the music"))
            log.info("Game: paused the music")
    except Exception:  # the game starts anyway
        log.warning("Game: couldn't pause the music", exc_info=True)


def _play(display: pineda_skill.PinedaClient, action: str, game: str) -> str:
    _pause_music()
    r = display.game_play(game, fresh=action == "fresh")
    log.info("Game: %s %s (resumed=%s)", action, r["game"], r["resumed"])
    if action == "fresh":
        return f"Starting a new game of {r['name']}."
    if r["resumed"]:
        return f"Here's {r['name']}, right where you left off. Get ready."
    return f"Here's {r['name']}. Grab the controller."


def _control(display: pineda_skill.PinedaClient, action: str) -> str:
    r = display.game_control(action)
    log.info("Game: %s %s (changed=%s)", action, r["game"], r["changed"])
    if action == "pause":
        return "Paused." if r["changed"] else "It's already paused."
    if action == "resume":
        return "Get ready." if r["changed"] else "It's not paused."
    return "Saved. You can pick up where you left off next time."


def _failed(e: pineda_skill.PinedaError, game: str) -> str:
    if e.code == "no_game":
        return "There's no game up right now."
    if e.code == "games_off":
        return "The display doesn't have any games set up."
    if e.code == "unknown_game":
        have = e.data.get("games") or []
        if have:
            return f"I don't have {game or 'that'}. I have {pineda_skill.spoken_list(have)}."
        return "The display doesn't have any games yet."
    return screen.PINEDA_DOWN


def _reply(
    t: turn.Turn, display: pineda_skill.PinedaClient, action: str, game: str
) -> turn.Response:
    try:
        text = (
            _play(display, action, game)
            if action in ("play", "fresh")
            else _control(display, action)
        )
    except pineda_skill.PinedaError as e:
        log.warning("Game: %s failed: %s", action, e)
        return turn.speak(t, _failed(e, game))
    return turn.speak(t, text, action=f"game_{action}")


def handle(t: turn.Turn) -> turn.Response | None:
    """Play or control a game: "let's play Tetris", "pause the game", "exit the game".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_game_request(t.transcript)
    if parsed is None:
        return None
    if turn.B.pineda is None:
        return turn.speak(t, "I can't reach the display from here.")
    action, game = parsed
    return _reply(t, turn.B.pineda, action, game)


def handle_bare(t: turn.Turn) -> turn.Response | None:
    """Take a bare "pause", "resume" or "quit" for the game, while one is up.

    Otherwise the words go on to the music, the alarm and the rest.

    Args:
        t: The turn.

    Returns:
        The reply, or None when no game is up or this isn't one of those words.
    """
    action = parse_game_bare(t.transcript)
    display = turn.B.pineda
    if action is None or display is None:
        return None
    up = screen.current_takeover(display)
    card = up.get("card") if up else None
    if not isinstance(card, dict) or card.get("kind") != "game":
        return None
    return _reply(t, display, action, "")
