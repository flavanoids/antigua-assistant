"""Send the open recipe, its ingredients, or a list to the phone (LocalSend).

"Send this recipe / my grocery list to my phone". Directions go through the
commute skill; a bare "send this to my phone" means the recipe only while
cooking is more recent than the last trip asked about.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from antigua_core import localsend, phone_cards, recipe_session, turn
from antigua_core.intents.lists import parse_list_send_request
from antigua_core.intents.recipe import parse_recipe_send_request
from antigua_core.recipe import scale_step_text
from antigua_core.skills import lists

log = logging.getLogger("antigua_core")

_SEND_IT_RE = re.compile(
    r"^(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:send|beam|push|text)\s+(?:this|that|it)"
    r"\s+(?:over\s+)?to\s+(?:my\s+phone|local\s?send|my\s+device)[.!?]*$",
    re.IGNORECASE,
)

_Build = Callable[[], list[localsend.LocalSendFile]]


def _what(text: str) -> tuple[str | None, str | None] | None:
    """("recipe" | "ingredients", None) or (None, list name); None when not a send request."""
    what = parse_recipe_send_request(text)
    if what:
        return what, None
    list_name = parse_list_send_request(text)
    if list_name is not None:
        return None, list_name
    if not _SEND_IT_RE.search(text):
        return None
    s = recipe_session.current()
    if s is None or s.at < getattr(turn.B.commute, "last_trip_at", 0):
        return None  # the commute skill sends the last trip
    return "recipe", None


def _recipe_card(session: recipe_session.CookSession, *, with_steps: bool) -> tuple[_Build, str]:
    """The recipe (or just its ingredients) as the cook has it: scaled, swapped, skipped."""
    r = session.recipe
    lines = [
        session.line(i) + (f" (using {session.swaps[i]} instead)" if i in session.swaps else "")
        for i in range(len(r.ingredients))
        if i not in session.skipped
    ]
    steps = [scale_step_text(x, r.amounts, session.scale) for x in r.steps] if with_steps else None
    groups = r.groups if not session.skipped else None  # indexes shift once lines are left out
    title, servings = r.title, session.scaled_servings()

    def build() -> list[localsend.LocalSendFile]:
        html = phone_cards.recipe_card(title, lines, steps, servings, r.source, r.url, groups)
        name = phone_cards.filename(title + ("" if steps else " ingredients"))
        return [localsend.LocalSendFile("recipe", name, html.encode(), "text/html")]

    if with_steps:
        return build, f"I'm sending the {session.name} recipe to your phone."
    return build, f"I'm sending the ingredients for {session.name} to your phone."


def _list_card(label: str, items: list[str]) -> _Build:
    def build() -> list[localsend.LocalSendFile]:
        html = phone_cards.list_card(label, items)
        return [
            localsend.LocalSendFile("list", phone_cards.filename(label), html.encode(), "text/html")
        ]

    return build


def handle(t: turn.Turn) -> turn.Response | None:
    """Send a recipe, its ingredients, or a list to the phone.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    asked = _what((t.transcript or "").strip())
    if asked is None:
        return None
    what, list_name = asked
    if not localsend.configured():
        return turn.speak(t, localsend.NOT_SET_UP)
    if what:
        session = recipe_session.current()
        if session is None:
            return turn.speak(t, "There's no recipe open right now.")
        build, reply = _recipe_card(session, with_steps=what == "recipe")
        what_log = "recipe card"
    else:
        items = turn.B.list_store.read(list_name)
        label = lists.label(list_name or "")
        if not items:
            return turn.speak(t, f"Your {label} is empty.")
        build, reply, what_log = (
            _list_card(label, items),
            f"I'm sending your {label} to your phone.",
            "list card",
        )
    if not localsend.deliver(build, what_log):
        return turn.speak(t, localsend.UNREACHABLE)
    log.info("Send to phone: %s", what_log)
    return turn.speak(t, reply)
