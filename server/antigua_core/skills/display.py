"""The kiosk display (PinedaView): themes, rotation, pairing, clock mode, quotes, reboot.

Pictures are in skills/images.py, games in skills/games.py and the recipe
card in skills/recipe.py; this module is the display itself.
"""

from __future__ import annotations

import logging
import secrets
import time
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any

from antigua_core import pineda as pineda_skill
from antigua_core import podcast, settings, turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.pineda import (
    PRONOUN_QUERY,
    parse_clock_mode,
    parse_pair_request,
    parse_pineda_request,
    parse_screen_turn,
    spoken_code,
)
from antigua_core.intents.transcript import detect_display_command
from antigua_core.skills import images, screen, search

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

_YOUTUBE_SECONDS = 30

_NO_DISPLAY = "I can't control the display from here."
# "Reboot the display? Say yes." waiting for its answer: conv -> {expires}.
_pending_reboot = ExpiringMap("pending_reboot")
_REBOOT_ANSWER_S = 30
_TURNED = {
    "tall": "Okay, the screen's tall now.",
    "wide": "Okay, the screen's wide now.",
    "flip": "Okay, I flipped it over.",
    "turn": "Okay, I turned the screen.",
}

Display = pineda_skill.PinedaClient


def handle_screen_turn(t: turn.Turn) -> turn.Response | None:
    """Turn the picture: "turn the screen tall", "rotate the screen", "flip the screen over".

    Runs ahead of the clock and the recipe display, whose "switch the
    display to ..." it would otherwise reach.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    to = parse_screen_turn(t.transcript)
    if to is None:
        return None
    if turn.B.pineda is None:
        return turn.speak(t, _NO_DISPLAY)
    log.info("Pineda: turn %s", to)
    try:
        r = turn.B.pineda.turn_screen(to)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: turn %s failed: %s", to, e)
        return turn.speak(t, screen.PINEDA_DOWN)
    if r.get("changed"):
        reply = _TURNED[to]
    else:
        reply = "The screen's already " + ("tall." if to == "tall" else "wide.")
    return turn.speak(t, reply, action="pineda_turn")


def handle_pair_code(t: turn.Turn) -> turn.Response | None:
    """Show and say the pairing code ("pair my phone").

    Six digits along the bottom of the display for 30 s. When a phone types
    them, the display says so over MQTT and the server announces it.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    if not parse_pair_request(t.transcript):
        return None
    if turn.B.pineda is None:
        return turn.speak(t, _NO_DISPLAY)
    try:
        code = turn.B.pineda.show_pair_code()["code"]
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: pairing code failed: %s", e)
        if "Pairing is off" in str(e):
            return turn.speak(
                t, "The display doesn't need a code. Any phone on the home Wi-Fi can open it."
            )
        if "just used" in str(e):
            return turn.speak(t, "A code was just used. Ask me again in a few seconds.")
        return turn.speak(t, screen.PINEDA_DOWN)
    log.info("Pineda: pairing code shown")
    return turn.speak(
        t,
        f"The pairing code is {spoken_code(code)}. It's at the bottom of the screen. "
        "Open the display on your phone and type it in.",
        action="pineda_pair_code",
    )


def _clock_reply(action: str, up: str | None, *, changed: bool) -> str:
    if action == "home":
        if up == "game":
            return "Saved your game. Back home."
        return "Okay, home." if changed or up else "You're already home."
    if action == "clock":
        return "Okay, clock mode." if changed or up else "The clock's already up."
    return "Okay, the dashboard." if changed or up else "The display's already on the dashboard."


def handle_clock_mode(t: turn.Turn) -> turn.Response | None:
    """Go home ("go home", "clock mode", "back to the dashboard").

    Home is the Photo Clock, held: whatever is up (a game, which saves; a
    recipe; a collage) comes down. The dashboard only when asked for by
    name (user decision 2026-11-27). Runs ahead of the recipe display,
    which would take "go back to the dashboard" as only hiding the recipe.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    action = parse_clock_mode(t.transcript)
    if action is None:
        return None
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, _NO_DISPLAY)
    log.info("Pineda: %s", action)
    try:
        up = display.takeover_kind()
        if up:
            display.clear_takeover()
        changed = bool(display.hold_clock(action != "dashboard"))
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: %s failed: %s", action, e)
        return turn.speak(t, screen.PINEDA_DOWN)
    return turn.speak(t, _clock_reply(action, up, changed=changed), action=f"pineda_{action}")


def _theme(t: turn.Turn, display: Display, action: str, arg: str | None) -> turn.Response | None:
    """List, name, or change the display's theme."""
    themes = display.themes()
    names = pineda_skill.spoken_list([x["label"] for x in pineda_skill.base_themes(themes)])
    if action == "theme_list":
        return turn.speak(t, f"The display has {names}.")
    status = display.status()
    current = status["theme"]
    if action == "theme_current":
        return turn.speak(t, f"The display is on {status['theme_label']}.")
    chosen = (
        pineda_skill.match_theme(arg or "", themes) if action in ("theme", "theme_named") else None
    )
    if chosen is None and action == "theme_named":
        return None  # "I love this theme": not a request; the model answers
    if chosen is None and action == "theme" and not pineda_skill.is_bare_theme_change(arg or ""):
        return turn.speak(t, f"I don't know that theme. The display has {names}.")
    if chosen is None:  # theme_random, or a bare "change the theme"
        chosen = pineda_skill.pick_random_theme(themes, current)
    if chosen["name"] == current:
        return turn.speak(t, f"The display is already on {chosen['label']}.")
    display.set_theme(chosen["name"])
    return turn.speak(t, f"Switching the display to {chosen['label']}.", action="pineda_theme")


def _phrase(t: turn.Turn, phrase: dict[str, Any] | None) -> turn.Response:
    """Today's phrase in Spanish, its meaning in English, then the Spanish again.

    One WAV, so it plays as a single reply.
    """
    if not phrase or not phrase.get("spanish"):
        return turn.speak(t, "I can't tell which phrase is up right now.")
    spanish, meaning = pineda_skill.phrase_text(phrase)
    es_wav = turn.B.synthesize(spanish, lang="es")
    en_wav = turn.B.synthesize(meaning, lang="en")
    reply = f"{spanish}. {meaning} {spanish}."
    if es_wav and en_wav:
        out = Path(es_wav).with_name(f"phrase_{secrets.token_hex(4)}.wav")
        if pineda_skill.concat_wavs([es_wav, en_wav, es_wav], out):
            return turn.resp(t, reply, str(out), action="pineda_phrase")
    return turn.resp(t, reply, es_wav, action="pineda_phrase")


def _quote(t: turn.Turn, display: Display, action: str) -> turn.Response | None:
    """Who said the quote up, read it, or (quote_more) ground the model to explain it."""
    quote = display.now_showing()["quote"]
    if action == "quote_who":
        return turn.speak(t, pineda_skill.quote_who_reply(quote))
    if action == "quote_read" or quote is None:
        return turn.speak(t, pineda_skill.quote_read_reply(quote))
    # The model explains it, grounded in the quote plus what a search finds.
    if settings.SEARCH_ENABLED and turn.B.searxng is not None:
        search.run_search(t, pineda_skill.quote_search_query(quote), None)
    found = t.extra_context
    t.extra_context = pineda_skill.quote_context(quote) + (f"\n\n{found}" if found else "")
    t.grounding = t.extra_context
    t.max_tokens = settings.SEARCH_MAX_TOKENS
    return None


def _restart(t: turn.Turn, display: Display, _arg: str | None) -> turn.Response:
    display.restart_display()
    return turn.speak(t, "Restarting the display.", action="pineda_restart_display")


def _ask_reboot(t: turn.Turn, _display: Display, _arg: str | None) -> turn.Response:
    _pending_reboot[t.conversation_id] = {"expires": time.time() + _REBOOT_ANSWER_S}
    return turn.ask(
        t,
        f"Reboot {settings.PINEDA_KIOSK_NAME}? Music and my voice will be off for about a "
        "minute. Say yes to reboot.",
    )


def _pictures(t: turn.Turn, _display: Display, arg: str | None) -> turn.Response | None:
    query = arg or "it"
    if PRONOUN_QUERY.match(query):
        return images.focus_pictures(t, query)  # None: the model may know from the chat
    return images.show_search(t, query)


def _picture(t: turn.Turn, _display: Display, arg: str | None) -> turn.Response:
    return images.show_detail(t, arg or "")


def _photo_when(t: turn.Turn, display: Display, _arg: str | None) -> turn.Response:
    return turn.speak(t, pineda_skill.photo_taken_reply(display.now_showing()["photo"]))


def _phrase_up(t: turn.Turn, display: Display, _arg: str | None) -> turn.Response:
    return _phrase(t, display.now_showing()["phrase"])


_ACTIONS: dict[str, Callable[[turn.Turn, Display, str | None], turn.Response | None]] = {
    "restart_display": _restart,
    "reboot": _ask_reboot,
    "image_search": _pictures,
    "image_detail": _picture,
    "photo_when": _photo_when,
    "phrase": _phrase_up,
}


def handle(t: turn.Turn) -> turn.Response | None:
    """Ask or tell the display: themes, pictures, the photo, the phrase, the quote, restart.

    Args:
        t: The turn.

    Returns:
        The reply, or None for the model to answer (a quote to explain,
        a theme remark, pictures of something only the chat knows).
    """
    parsed = parse_pineda_request(t.transcript)
    if parsed is None:
        return None
    action, arg = parsed
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, _NO_DISPLAY)
    log.info("Pineda: %s", action)
    try:
        if action.startswith("theme"):
            return _theme(t, display, action, arg)
        if action.startswith("quote"):
            return _quote(t, display, action)
        return _ACTIONS[action](t, display, arg)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: %s failed: %s", action, e)
        return turn.speak(t, screen.PINEDA_DOWN)


def _reboot_after_reply() -> None:
    # The kiosk plays this very reply: let it finish before pulling the plug.
    time.sleep(settings.PINEDA_REBOOT_DELAY_S)
    try:
        turn.B.pineda.reboot()
        log.warning("Pineda: rebooting %s (asked by voice)", settings.PINEDA_KIOSK_NAME)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: reboot failed: %s", e)


def handle_pending_reboot(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the yes or no to "Reboot the display?", if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing was asked or this
        isn't a yes or no.
    """
    pending = _pending_reboot.pop(t.conversation_id, None)
    if not (isinstance(pending, dict) and time.time() < pending["expires"] and t.transcript):
        return None
    yes = podcast.answer(t.transcript)
    if yes is None:
        return None
    if not yes:
        return turn.speak(t, "Okay, I won't.")
    Thread(target=_reboot_after_reply, daemon=True, name="pineda-reboot").start()
    return turn.speak(
        t,
        f"Rebooting {settings.PINEDA_KIOSK_NAME}. I'll be back in about a minute.",
        action="pineda_reboot",
    )


def handle_youtube(t: turn.Turn) -> turn.Response | None:
    """Play a configured video on the kiosk for a while ("show me the fireplace").

    Args:
        t: The turn.

    Returns:
        The reply, or None when no configured video matches.
    """
    cmd = detect_display_command(t.transcript)
    if cmd is None:
        return None
    label = cmd.get("label", "that")
    duration = cmd.get("duration", _YOUTUBE_SECONDS)
    command = {"action": "youtube", "url": cmd["url"], "duration": duration, "label": label}
    settings.mqtt_publish("antigua/command", command)
    log.info("Display command: %s -> %s", label, cmd["url"])
    return turn.speak(t, f"Showing {label} for {duration} seconds.")
