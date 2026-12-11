"""Recipes: find one online, offer choices on the kiosk, and cook it step by step.

Never a made-up recipe: no page with recipe data means saying so (see
ANTIGUA_SKILLS/recipes/README.md). The cooking session itself lives in
recipe_session; this module routes turns to it and keeps the kiosk card
in step with it.
"""

from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, field
from threading import Thread
from typing import TYPE_CHECKING, Any

from antigua_core import household_memory, recipe_box, recipe_session, settings, turn, voices
from antigua_core import pineda as pineda_skill
from antigua_core.intents.pineda import parse_recipe_display
from antigua_core.intents.recipe import (
    is_bare_recipe_request,
    parse_dish_answer,
    parse_recipe_pick,
    parse_recipe_request,
    requested_servings,
)
from antigua_core.intents.timers import parse_timer_request
from antigua_core.recipe_subs import step_ingredients
from antigua_core.skills import screen

if TYPE_CHECKING:
    from collections.abc import Callable

    from antigua_core.recipe import Recipe

log = logging.getLogger("antigua_core")

# Recipes up on the kiosk to choose from (user decision 2026-10-25): people
# eat with their eyes. "Show me recipes for chia pudding" puts the best
# three up, each with photos from its own page, and asks which; "B" (or
# "the second one", "the one from Allrecipes") opens that one. Household-
# wide like the cooking session: whoever's at the screen answers.
PICK_COUNT = 3
# The choices are up 30 s, then the screen goes back to its clock (user
# decision 2026-10-25). The answer needs the wake word ("Alexa, B"), so it's
# still taken for two minutes after they've gone.
_PICK_SECONDS = 30
_PICK_LATE_S = 120
# "Show me recipes" with no dish: "Sure. Recipes for what?"; the answer is taken this long.
_RECIPE_ASK_S = 60
_PAIR = 2
_PHOTO_CHECK = 6  # recipes whose photos are looked for before saying "let me pull up..."


@dataclass
class _Choices:
    """The recipes up on the kiosk, waiting for "A", "B" or "the second one"."""

    dish: str = ""
    recipes: list[Recipe] = field(default_factory=list)
    choices: list[Recipe] = field(default_factory=list)
    servings: int = 0
    dish_of: dict[str, str] = field(default_factory=dict)
    until: float = 0.0

    def hold(self, new: _Choices) -> None:
        """Hold ``new`` in place of what is held now."""
        vars(self).update(vars(new))

    def clear(self) -> None:
        """Hold nothing."""
        self.hold(_Choices())

    def waiting(self) -> bool:
        """Tell whether an answer would still be taken."""
        return bool(self.choices) and time.time() <= self.until


_picking = _Choices()
_dish_asked = {"until": 0.0}
_prefetch = {"gen": 0}
_display: list[pineda_skill.RecipeDisplay] = []


def recipe_display() -> pineda_skill.RecipeDisplay | None:
    """The recipe card on the kiosk, or None where there's no display.

    Returns:
        The display, made again whenever the kiosk client changed.
    """
    if turn.B.pineda is None:
        return None
    if not _display or not _display[0].drives(turn.B.pineda):
        _display[:] = [
            pineda_skill.RecipeDisplay(
                turn.B.pineda,
                settings.DATA_DIR / "pineda_recipe_card.json",
                settings.PINEDA_RECIPE_SECONDS,
            )
        ]
    return _display[0]


def _lit_lines(session: recipe_session.CookSession, step: int | None) -> list[int]:
    """Pick the ingredient lines to light on the card.

    What this turn's answer was about ("how much butter?"), else the line
    being checked or swapped, else what the step being read uses.
    """
    if session.asked:
        return list(session.asked)
    if session.awaiting == "checklist" and session.check_i >= 0:
        return [session.check_i]
    if session.awaiting == "have_sub" and session.sub:
        return [session.sub["i"]]
    if step is not None:
        r = session.recipe
        return list(step_ingredients(r.steps, r.ingredients, r.groups, r.title)[step])
    return []


def session_card() -> dict[str, Any] | None:
    """The kiosk card for the open recipe, or None when none is open.

    Returns:
        The card, showing the step being cooked or the ingredients.
    """
    session = recipe_session.current()
    if session is None:
        return None
    cooking = session.stage in ("steps", "finished") and session.step >= 0
    step = session.step if cooking else None
    checked = (
        [i for i in range(session.check_i) if i not in session.missing]
        if session.check_i > 0
        else []
    )
    card: dict[str, Any] = pineda_skill.recipe_card(
        session.recipe,
        session.line,
        step,
        stage="steps" if cooking else "ingredients",
        lit=_lit_lines(session, step),
        checked=checked,
        skipped=session.skipped,
        swaps=session.swaps,
    )
    return card


def recipe_reply(result: turn.Response) -> turn.Response:
    """Finish a recipe turn: the kiosk card follows the open recipe.

    It goes up when a recipe opens, changes with it, and comes down when it
    ends. The mic doesn't open for the answer: everything said while
    cooking starts with the wake word (user decision 2026-10-25), which the
    step prompts name.

    Args:
        result: The turn's reply.

    Returns:
        The same reply.
    """
    display = recipe_display()
    if display is not None:
        display.mirror(session_card())
    return result


def prefetch_audio(t: turn.Turn) -> None:
    """Synthesize the likely next recipe reply in the background.

    A chunk at a time, as speaking would, so "next" plays from the TTS cache
    instead of waiting on synthesis. A newer turn's prefetch supersedes this one.

    Args:
        t: The turn that just moved the recipe on.
    """
    if t.quiet or t.language != "en":
        return
    _prefetch["gen"] += 1
    gen = _prefetch["gen"]
    voice = voices.active().id  # the turn's voice, in the prefetch thread too

    def run() -> None:
        voices.speak_for_turn(voice)
        try:
            for text in recipe_session.likely_next():
                for chunk in turn.speech_chunks(text):
                    if gen != _prefetch["gen"]:
                        return
                    turn.B.synthesize(chunk, lang="en")
        except Exception:  # a background warm-up never fails anything
            log.exception("Recipe audio prefetch failed")

    Thread(target=run, daemon=True, name="recipe-prefetch").start()


def letters_said(letters: list[str]) -> str:
    """Say the choices' letters: "A or B", "A, B, or C".

    Args:
        letters: Two or more letters.

    Returns:
        The letters as asked.
    """
    if len(letters) == _PAIR:
        return " or ".join(letters)
    return ", ".join(letters[:-1]) + f", or {letters[-1]}"


@dataclass
class Offer:
    """How to put recipe choices up.

    Attributes:
        servings: The "for 4 people" to scale the chosen one to, or 0.
        lead: What recall_recipe said about last time, or "".
        streamed: Whether this turn already spoke ("Let me find...").
        count: How many to put up.
        say: Words the question from the letters and choices, instead of
            the default "Which one would you like?".
        dish_of: The dish each recipe (by url) is for, when they differ.
    """

    servings: int = 0
    lead: str = ""
    streamed: bool = False
    count: int = PICK_COUNT
    say: Callable[[list[str], list[Recipe]], str] | None = None
    dish_of: dict[str, str] = field(default_factory=dict)


def _fill_choices(dish: str, recipes: list[Recipe], count: int) -> list[Recipe]:
    """Recipes with photos first; ones without fill the rest."""
    try:
        choices: list[Recipe] = turn.B.recipes.with_photos(dish, recipes, count)
    except Exception:  # photos are a nicety: choose without them
        log.warning("Recipe photos for %r failed", dish, exc_info=True)
        choices = []
    have = {r.url for r in choices}
    for r in recipes:
        if len(choices) == count:
            break
        if r.url not in have:
            bare = copy.copy(r)
            bare.images = []
            choices.append(bare)
    return choices


def _choices_question(dish: str, choices: list[Recipe], letters: list[str], offer: Offer) -> str:
    if offer.say is not None:
        return offer.say(letters, choices)
    if len(choices) == 1:
        return (
            f"I found one recipe for {dish}, from {choices[0].source}. "
            "It's on Pineda Display now. Want to make it?"
        )
    return (
        f"I've pulled up recipes for {dish}. They're on Pineda Display now. "
        f"Which one would you like? {letters_said(letters)}?"
    )


def offer_recipes(
    t: turn.Turn, dish: str, recipes: list[Recipe], offer: Offer
) -> turn.Response | None:
    """Put recipe choices on the kiosk and ask which.

    Always the first time a dish is asked for (user decision 2026-10-25),
    photos or not. A lone recipe goes up on its own: "want to make it?".

    Args:
        t: The turn.
        dish: What they're for ("apple pie", "your favorite recipes").
        recipes: The candidates, best first.
        offer: How to put them up.

    Returns:
        The question, or None when there's nothing to offer.
    """
    if not recipes:
        return None
    streamed = offer.streamed
    if not streamed and any(r.images is None for r in recipes[:_PHOTO_CHECK]):
        turn.publish_audio(t, f"Let me pull up some {dish} recipes.")  # their pages, again
        streamed = True
    choices = _fill_choices(dish, recipes, offer.count)
    # A recipe still open from before (its "do you have everything?" or
    # "next") would answer the turns meant for these.
    old = recipe_session.current()
    if old is not None:
        log.info("Recipe choices for %r close the open %r", dish, old.dish)
        recipe_session.clear()
    display = recipe_display()
    if display is not None:
        display.show_choices(pineda_skill.recipe_choices_card(dish, choices), _PICK_SECONDS)
    _picking.hold(
        _Choices(
            dish=dish,
            recipes=recipes,
            choices=choices,
            servings=offer.servings,
            dish_of=offer.dish_of,
            until=time.time() + _PICK_SECONDS + _PICK_LATE_S,
        )
    )
    letters = [chr(ord("A") + i) for i in range(len(choices))]
    reply = _choices_question(dish, choices, letters, offer)
    if offer.lead and choices[0].url == recipes[0].url:
        reply += f" A is the one you {'made' if 'you made' in offer.lead else 'picked'} last time."
    log.info(
        "Recipe choices for %r: %s",
        dish,
        ", ".join(f"{letter} {r.source}" for letter, r in zip(letters, choices, strict=False)),
    )
    if streamed:
        turn.publish_audio(t, reply)
        return turn.resp(t, reply, None, streaming=True, action="recipe_choices")
    return turn.speak(t, reply, action="recipe_choices")


def _more_recipes(
    t: turn.Turn, dish: str, recipes: list[Recipe], *, streamed: bool
) -> tuple[list[Recipe], bool]:
    """Top up to three to choose from: the cookbook keeps 1-3 per dish."""
    if not streamed and not turn.B.recipes.searched(dish):
        turn.publish_audio(t, f"Let me find some {dish} recipes.")
        streamed = True
    try:
        more: list[Recipe] = turn.B.recipes.search(dish)
    except Exception:  # what we already have still answers
        log.warning("Recipe search for more %r failed", dish, exc_info=True)
        more = []
    have = {r.url for r in recipes}
    return recipes + [r for r in more if r.url not in have], streamed


def _find(t: turn.Turn, dish: str, *, offer: bool) -> tuple[list[Recipe], bool]:
    """Search for ``dish``, saying something first when a fresh search will take a while."""
    streamed = not turn.B.recipes.cached(dish) and t.language == "en"
    if streamed:
        turn.publish_audio(
            t,
            f"Let me find some {dish} recipes." if offer else f"Let me find a good {dish} recipe.",
        )
    try:
        recipes: list[Recipe] = turn.B.recipes.find(dish)
    except Exception:  # no recipe is said as such, never made up
        log.warning("Recipe search failed for %r", dish, exc_info=True)
        recipes = []
    if offer and 0 < len(recipes) < PICK_COUNT and hasattr(turn.B.recipes, "search"):
        recipes, streamed = _more_recipes(t, dish, recipes, streamed=streamed)
    return recipes, streamed


def start_recipe(t: turn.Turn, dish: str, servings: int = 0) -> turn.Response | None:
    """Find ``dish`` online and read its ingredients, or offer choices on the kiosk.

    Args:
        t: The turn.
        dish: What to cook.
        servings: The "for 4 people" of the request, or the target carried
            from the recipe before it; 0 for as written.

    Returns:
        The reply.
    """
    offer = recipe_display() is not None and t.language == "en"
    recipes, streamed = _find(t, dish, offer=offer)
    if not recipes:
        log.info("recipe_not_found: %r", dish)
        reply = f"Sorry, I couldn't find a recipe online for {dish}."
    else:
        # The one picked or cooked last time goes first.
        recipes, lead = household_memory.store().recall_recipe(dish, recipes)
        if offer:
            offered = offer_recipes(t, dish, recipes, Offer(servings, lead, streamed))
            if offered is not None:
                return offered
        session, reply = recipe_session.start(dish, recipes, servings, lead)
        recipe_box.box().note_opened(dish, session.recipe, t.speaker)
        log.info(
            "Recipe: %r -> %r from %s (%d candidates)",
            dish,
            session.recipe.title,
            session.recipe.url,
            len(recipes),
        )
    if streamed:
        turn.publish_audio(t, reply)
        result = turn.resp(t, reply, None, streaming=True)
    else:
        result = turn.speak(t, reply)
    if recipes:
        prefetch_audio(t)
    return recipe_reply(result)


def handle_dish(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the dish after "Recipes for what?", if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing was asked or this
        isn't a dish.
    """
    if time.time() > _dish_asked["until"] or not t.transcript:
        return None
    if parse_recipe_request(t.transcript):
        _dish_asked["until"] = 0.0
        return None  # a whole request: the recipe route takes it
    dish = parse_dish_answer(t.transcript)
    if dish is None:
        return None
    _dish_asked["until"] = 0.0
    if not dish:
        return turn.speak(t, "Okay.", action="recipe_ask_cancel")
    log.info("Recipe dish answer: %r -> %r", t.transcript, dish)
    return start_recipe(t, dish.lower(), requested_servings(t.transcript))


def _take_choices_down() -> None:
    display = recipe_display()
    try:
        if display is not None:
            display.hide()
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: taking the recipe choices down: %s", e)


def handle_pick(t: turn.Turn) -> turn.Response | None:
    """Open the recipe picked from the kiosk's choices ("B", "the second one"), or "never mind".

    Taken while the choices are up, or just after they've gone.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing is offered or this
        isn't a pick.
    """
    if not _picking.waiting() or turn.B.recipes is None or not t.transcript:
        return None
    p = _Choices(**vars(_picking))
    got = parse_recipe_pick(t.transcript, len(p.choices), [r.source for r in p.choices])
    if got is None:
        return None
    _picking.clear()
    if got[0] == "cancel":
        _take_choices_down()
        return turn.speak(t, "Okay.", action="recipe_pick_cancel")
    chosen = p.choices[got[1]]
    dish = p.dish_of.get(chosen.url) or p.dish
    ordered = [chosen] + [r for r in p.recipes if r.url != chosen.url and not p.dish_of]
    _, reply = recipe_session.start(dish, ordered, p.servings, "Good choice. ")
    recipe_box.box().note_opened(dish, chosen, t.speaker)
    log.info("Recipe pick %s: %r from %s", chr(ord("A") + got[1]), chosen.title, chosen.url)
    result = turn.speak(t, reply)
    prefetch_audio(t)
    return recipe_reply(result)


def handle(t: turn.Turn) -> turn.Response | None:
    """Start a recipe ("how do I make chia pudding"), or ask which dish.

    Mid-recipe, a different dish asks before switching.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    dish = parse_recipe_request(t.transcript)
    if not dish:
        if turn.B.recipes is not None and is_bare_recipe_request(t.transcript):
            _dish_asked["until"] = time.time() + _RECIPE_ASK_S  # handle_dish takes the answer
            return turn.speak(t, "Sure. Recipes for what?", action="recipe_ask")
        return None
    _dish_asked["until"] = 0.0
    if turn.B.recipes is None:
        return turn.speak(t, "Recipes need the main server, and I can't reach it right now.")
    session = recipe_session.current()
    if session and session.stage == "steps" and session.dish.lower() != dish.lower():
        session.pending_dish = dish
        session.pending_servings = requested_servings(t.transcript)
        session.ask("switch")
        recipe_session.save(session)
        return recipe_reply(
            turn.speak(
                t, f"You're on step {session.step + 1} of the {session.name}. Switch to {dish}?"
            )
        )
    return start_recipe(t, dish, requested_servings(t.transcript))


def _side_effects(reply: recipe_session.Reply) -> None:
    """Set the step's timer and add what ran out to the shopping list."""
    if reply.timer_minutes:
        spec = parse_timer_request(
            f"set a {reply.timer_minutes} minute timer for the {reply.timer_label}"
        )
        if spec:
            turn.B.timers.set(spec)
    if reply.shop_item:
        turn.B.list_store.add("shopping", [reply.shop_item])


def handle_session(t: turn.Turn) -> turn.Response | None:
    """While a recipe is open: next, back, repeat, how much salt, I don't have eggs...

    The session decides what it can claim.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the session doesn't take the turn.
    """
    if turn.B.recipes is None or not t.transcript:
        return None
    session = recipe_session.current()
    before = session.stage if session else None
    reply = recipe_session.handle(t.transcript)
    if reply is None:
        return None
    log.info("Recipe turn: %r -> %r", t.transcript, reply.text[:80])
    if session is not None:  # the same object, moved on by handle()
        household_memory.store().note_cooking(
            session.dish, session.recipe, before, session.stage, t.speaker
        )
        if session.stage == "finished" and before != "finished":
            recipe_box.box().note_cooked(session.recipe)
    if reply.fetch:
        prev = recipe_session.current()
        return start_recipe(t, reply.fetch, getattr(prev, "pending_servings", 0) if prev else 0)
    _side_effects(reply)
    result = turn.speak(t, reply.text)
    if not reply.ended:
        prefetch_audio(t)
    return recipe_reply(result)


def _hide(t: turn.Turn, display: pineda_skill.RecipeDisplay) -> turn.Response:
    """Take the recipe card (and any image search) off the display."""
    screen.image_searches.clear()
    if not display.hide():
        return turn.speak(t, "The display's already back to normal.")
    return turn.speak(t, "Okay.", action="pineda_recipe_hide")


def handle_display(t: turn.Turn) -> turn.Response | None:
    """Show the recipe card again, or take the display back ("stop the display").

    Runs before the session, whose "go back" means the previous step.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    action = parse_recipe_display(t.transcript)
    if action is None:
        return None
    display = recipe_display()
    if display is None:
        return turn.speak(t, "I can't control the display from here.")
    try:
        if action == "hide":
            return _hide(t, display)
        if not display.show(session_card()):
            return turn.speak(t, "I haven't shown a recipe yet.")
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: %s", e)
        return turn.speak(t, screen.PINEDA_DOWN)
    return recipe_reply(turn.speak(t, "It's on the display.", action="pineda_recipe_show"))
