"""Voice packs by voice: "switch to Ana's voice", "whose voice is this?", "go back".

A switch makes the pack the house voice until someone switches back (user
decisions 2026-12-05 and 2026-12-07); its reply is the new voice's own
greeting. Alerts follow the house voice. A pack that owns a topic answers
those turns in its own voice and personality, with no hand-off line.
"""

from __future__ import annotations

import logging
import secrets
from typing import TYPE_CHECKING

from antigua_core import turn, voices
from antigua_core.intents import voice_switch

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

log = logging.getLogger("antigua_core")

_ACTION = "voice_switch"


def swap_for_topic(t: turn.Turn, route: str) -> None:
    """Answer this turn in the voice of the pack that owns its topic, if any.

    Args:
        t: The turn.
        route: Where the turn was routed.
    """
    own = voices.owner(route, t.language, t.transcript)
    if own is not None:
        voices.speak_for_turn(own.id)
        topic = voices.topic_of(route) or "food/language"
        log.info("Voices: %s answers this %s turn (%s, %s)", own.id, topic, route, t.language)


def handle_offer(t: turn.Turn) -> turn.Response | None:
    """Take the answer to "Your new voice, Ana, is ready. Want to switch to it?".

    Yes makes it the house voice, and the reply is said in it.

    Args:
        t: The turn.

    Returns:
        The reply, or None when no offer is waiting or this isn't an answer.
    """
    offers = turn.B.voice_offers
    if offers is None or not t.conversation_id.startswith("offer-"):
        return None
    got = offers.answer(t.conversation_id, t.transcript, t.english or "")
    if got is None:
        return None
    reply, lang = got
    return turn.speak(t, reply, action=_ACTION, say_lang=lang)


def _names(packs: Sequence[voices.VoicePack]) -> str:
    names = [f"{p.name}'s" for p in packs]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _say(t: turn.Turn, text: str, say_lang: str | None = None) -> turn.Response:
    return turn.speak(t, text, action=_ACTION, say_lang=say_lang)


def _greeting(pack: voices.VoicePack, fallback: str) -> str:
    return secrets.choice(pack.lines_or("switch_in", [fallback])).format(name=pack.name)


def _not_found(t: turn.Turn, name: str | None, packs: Sequence[voices.VoicePack]) -> turn.Response:
    have = f" I have {_names(packs)}." if packs else ""
    return _say(t, f"I don't have {name}'s voice.{have}")


def _who(
    t: turn.Turn, _name: str | None, _packs: Sequence[voices.VoicePack]
) -> turn.Response | None:
    now = voices.house_active()
    if now is voices.BUILTIN:
        return _say(t, "That's my own voice.")
    return _say(t, f"I'm borrowing {now.name}'s voice. I'm still Antigua, though.")


def _list(
    t: turn.Turn, _name: str | None, packs: Sequence[voices.VoicePack]
) -> turn.Response | None:
    if not packs:
        return _say(t, "Just my own voice for now.")
    if len(packs) == 1:
        return _say(t, f"Just one for now: {packs[0].name}'s.")
    return _say(
        t, f"I've got {_names(packs)} voices. Right now it's {voices.house_active().name}'s."
    )


def _back(t: turn.Turn, *, bare: bool) -> turn.Response | None:
    now, house = voices.house_active(), voices.default()
    if now.id == house.id:
        # A bare "back to normal" is about something else.
        return None if bare else _say(t, "This is my usual voice already.")
    voices.set_active(None)
    log.info("Voices: %s switched back to %s (from %s)", t.speaker or "someone", house.id, now.id)
    return _say(t, _greeting(house, "Back to my usual voice."))


def _default(
    t: turn.Turn, name: str | None, packs: Sequence[voices.VoicePack]
) -> turn.Response | None:
    """Make the named voice the default ("make Ana the default voice")."""
    lang = "es" if t.language == "es" else "en"
    offers = turn.B.voice_offers
    reply = offers.default_by_voice(name or "", lang) if offers is not None else None
    if reply is None:
        return _not_found(t, name, packs)
    log.info("Voices: %s made %s the house voice", t.speaker or "someone", name)
    return _say(t, reply, lang)


def _switch(
    t: turn.Turn, name: str | None, packs: Sequence[voices.VoicePack], *, asked: bool
) -> turn.Response | None:
    """Switch to the named voice ("switch to Ana's voice"); it becomes the house voice."""
    pack = voices.find(name or "")
    if pack is None:
        # "Switch to Netflix" asked for something else.
        return None if asked else _not_found(t, name, packs)
    now, house = voices.house_active(), voices.default()
    if pack.id == now.id:
        return _say(t, f"You're already hearing {pack.name}'s voice.")
    greeting = _greeting(pack, f"Okay, {pack.name}'s voice it is.")
    offers = getattr(turn.B, "voice_offers", None)
    if offers is not None and pack.id != house.id:
        # User decision 2026-12-07: a switch makes it the house voice (alerts
        # too). Topic owners keep their topics. The backup, without
        # voice_offers, still switches in.
        offers.make_default(pack.id)
        log.info(
            "Voices: %s made %s the house voice (from %s)",
            t.speaker or "someone",
            pack.id,
            house.id,
        )
        return _say(t, greeting)
    voices.set_active(pack.id)
    log.info(
        "Voices: %s switched the house to %s (from %s)", t.speaker or "someone", pack.id, now.id
    )
    return _say(t, greeting)


_BY_KIND: dict[
    str, Callable[[turn.Turn, str | None, Sequence[voices.VoicePack]], turn.Response | None]
] = {
    "who": _who,
    "list": _list,
    "default": _default,
    "back": lambda t, _n, _p: _back(t, bare=False),
    "back_bare": lambda t, _n, _p: _back(t, bare=True),
    "ask": lambda t, n, p: _switch(t, n, p, asked=True),
}


def handle_switch(t: turn.Turn) -> turn.Response | None:
    """Switch the house voice, say whose it is, or list the voices.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't about voices.
    """
    req = voice_switch.parse(t.english or t.transcript) or voice_switch.parse(t.transcript)
    if req is None:
        return None
    kind, name = req
    packs = sorted(voices.packs().values(), key=lambda p: (not p.default, p.name))
    by_kind = _BY_KIND.get(kind)
    if by_kind is not None:
        return by_kind(t, name, packs)
    return _switch(t, name, packs, asked=False)
