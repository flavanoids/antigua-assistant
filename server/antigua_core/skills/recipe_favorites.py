"""The recipe box: favorites and recently opened recipes, by voice and from the menu.

"Favorite this recipe" keeps the open one (or the one just closed); "show
my favorite recipes" and "show my recent recipes" put them up as choices;
"make my favorite apple pie" opens it straight away.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from antigua_core import recipe_box, recipe_session, settings, spoken, turn
from antigua_core.intents.recipe import parse_recipe_box, requested_servings
from antigua_core.recipe import spoken_title
from antigua_core.skills import recipe

if TYPE_CHECKING:
    from antigua_core.recipe import Recipe

log = logging.getLogger("antigua_core")

_FAV_TARGET_S = 2 * 3600  # "favorite this recipe" still means one closed this recently
_SHOWN = 4  # choices put up at once; the rest are in the menu's Recipes tab


def _wake_word() -> str:
    return (settings.WAKE_WORDS or ["Alexa"])[0].title()


def box_dish(r: Recipe) -> str:
    """The dish a saved recipe is for ("apple pie"), or its spoken title.

    Args:
        r: The recipe.

    Returns:
        The dish.
    """
    return recipe_box.box().dish_of(recipe_box.recipe_id(r)) or spoken_title(r.title)


def open_from_menu(rid: str) -> dict[str, object] | None:
    """Open a saved recipe from the phone menu's "Show on display", silently.

    Its card goes up, ready for "Alexa, I'm ready" or "Alexa, next".

    Args:
        rid: The recipe box id.

    Returns:
        What happened, or None when there is no such recipe.
    """
    box = recipe_box.box()
    r = box.get(rid)
    if r is None:
        return None
    dish = box_dish(r)
    recipe_session.start(dish, [r])
    box.note_opened(dish, r, "menu")
    display = recipe.recipe_display()
    if display is not None:
        display.mirror(recipe.session_card())
    log.info("Recipe box: opened %r from the menu", r.title)
    return {"opened": rid, "shown": display is not None}


def _say(t: turn.Turn, reply: str) -> turn.Response:
    return turn.speak(t, reply, action="recipe_box")


def _favorite(t: turn.Turn, *, add: bool) -> turn.Response:
    """Save the open (or just closed) recipe as a favorite, or take it out."""
    box = recipe_box.box()
    s = recipe_session.current()
    r = s.recipe if s is not None and s.recipe.kind == "recipe" else box.last_opened(_FAV_TARGET_S)
    if r is None:
        return _say(
            t,
            "There's no recipe open to save. "
            f"Open one, then say {_wake_word()}, favorite this recipe.",
        )
    name = f"the {spoken_title(r.title)} from {r.source}"
    if add:
        if not box.add_favorite(r, t.speaker):
            return _say(t, "That one's already a favorite.")
        log.info("Recipe box: favorite %r (%s)", r.title, r.url)
        return _say(t, f"Saved {name} to your favorites.")
    if not box.remove_favorite(r):
        return _say(t, "That one isn't a favorite.")
    return _say(t, f"Okay, I took {name} out of your favorites.")


def _open_favorite(t: turn.Turn, dish: str) -> turn.Response | None:
    """Open a favorite ("make my favorite apple pie"), or choose when there are several."""
    favs: list[Recipe] = recipe_box.box().favorites(dish)
    if not favs:
        return _say(
            t,
            f"You don't have a favorite {dish} recipe yet. "
            f"Say {_wake_word()}, show me recipes for {dish}, to find one.",
        )
    if len(favs) > 1:
        return _box_choices(t, favs, f"your favorite {dish} recipes", "favorite")
    r = favs[0]
    session, reply = recipe_session.start(
        box_dish(r), [r], requested_servings(t.transcript), "Here's your favorite. "
    )
    recipe_box.box().note_opened(session.dish, r, t.speaker)
    recipe.prefetch_audio(t)
    return recipe.recipe_reply(turn.speak(t, reply))


def _list_label(what: str, dish: str) -> str:
    if what != "favorites":
        return "the recipes you've opened lately"
    return f"your favorite {dish} recipes" if dish else "your favorite recipes"


def handle_box(t: turn.Turn) -> turn.Response | None:
    """Favorite, unfavorite, open a favorite, or show favorites or recent recipes.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    if turn.B.recipes is None or not t.transcript:
        return None
    cmd = parse_recipe_box(t.transcript)
    if cmd is None:
        return None
    what, dish = cmd
    if what in ("favorite", "unfavorite"):
        return _favorite(t, add=what == "favorite")
    if what == "open_favorite":
        return _open_favorite(t, dish)
    return _show_box(t, what, dish)


def _show_box(t: turn.Turn, what: str, dish: str) -> turn.Response | None:
    """Put favorites or recently opened recipes up to choose from."""
    box = recipe_box.box()
    rows: list[Recipe] = box.favorites(dish) if what == "favorites" else box.recent(_SHOWN)
    if rows:
        return _box_choices(t, rows, _list_label(what, dish), what)
    if what == "favorites":
        return _say(
            t,
            "You don't have any favorite recipes yet. "
            f"While one's open, say {_wake_word()}, favorite this recipe.",
        )
    return _say(t, "You haven't opened any recipes yet.")


def _more_tail(more: int) -> str:
    if more <= 0:
        return ""
    if more == 1:
        return " There's 1 more in the Recipes tab on the menu."
    return f" There are {more} more in the Recipes tab on the menu."


def _box_choices(t: turn.Turn, rows: list[Recipe], label: str, what: str) -> turn.Response | None:
    """Put saved recipes up to choose from; without a screen, say them."""
    shown = rows[:_SHOWN]
    if recipe.recipe_display() is None:
        names = spoken.join([f"the {spoken_title(r.title)}" for r in shown], serial_comma=False)
        if what == "recent":
            return _say(t, f"Lately: {names}.")
        return _say(
            t,
            f"{label[0].upper()}{label[1:]}: {names}. "
            f"Say {_wake_word()}, make my favorite, and the dish, to open one.",
        )
    tail = _more_tail(len(rows) - _SHOWN)

    def say(letters: list[str], choices: list[Recipe]) -> str:
        if len(choices) == 1:
            only = choices[0]
            return (
                f"Just one so far: the {spoken_title(only.title)} from {only.source}. "
                "It's on Pineda Display now. Want to make it?"
            )
        return (
            f"Here are {label}. They're on Pineda Display now. "
            f"Which one would you like? {recipe.letters_said(letters)}?{tail}"
        )

    offer = recipe.Offer(count=len(shown), say=say, dish_of={r.url: box_dish(r) for r in shown})
    return recipe.offer_recipes(t, label, shown, offer)
