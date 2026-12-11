"""Picture searches on the kiosk: a lettered collage, "show me B", next, previous, back.

"Show me pictures of puppies" puts up to six pictures up, lettered A-F;
"what's C?" opens one full screen and says what it is. "Show me pictures
of it" pictures whatever is in focus, its own photo first.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

from num2words import num2words

from antigua_core import focus, image_search, turn
from antigua_core import hours as hours_skill
from antigua_core import pineda as pineda_skill
from antigua_core.intents.pineda import parse_image_nav
from antigua_core.skills import places, screen

if TYPE_CHECKING:
    from collections.abc import Sequence

    from antigua_core.commute import Place

log = logging.getLogger("antigua_core")

Image = dict[str, Any]

# How long a collage stays up, and how long each picture opened from it
# does (each one opened gets fresh time, and so does going back).
_IMAGE_SECONDS = 30
_SEARCH_TTL_S = 300  # a follow-up ("what's B?") is taken this long after the search
_COLLAGE_COUNT = 6
_PAIR = 2
_PICTURE_EXT = re.compile(r"\.(?:jpe?g|png|webp)$", re.IGNORECASE)


def _is_picture(url: str) -> bool:
    return bool(_PICTURE_EXT.search(url.split("?", maxsplit=1)[0]))


def _place_photos(place: Place) -> list[Image]:
    """The place's own photo, from its OSM image or wikimedia_commons tag."""
    tags = hours_skill.osm_tags(place) if place.osm else {}
    url = tags.get("image", "").split(";")[0].strip()
    if not _is_picture(url):
        url = image_search.commons_url(tags.get("wikimedia_commons", ""))
    if not _is_picture(url):
        return []
    pic = image_search.pinned(url, place.name, "OpenStreetMap")
    return [pic] if pic else []


def _focus_subject(
    t: turn.Turn, f: focus.Focus, said: str
) -> tuple[str, str, list[Image]] | turn.Response | None:
    """(query, label, pinned photos) for what's in focus; a reply when it can't be pictured."""
    if f.kind == "place":
        place = f.alts[0] if said.lower() == "the other one" and f.alts else f.data
        label = places.focus_label(place)
        if place.private or place.kind in ("home", "favorite"):
            return turn.speak(t, f"I don't have pictures of {label}.")
        query = " ".join(x for x in (place.name, place.city or place.locality) if x)
        return query, label, _place_photos(place)
    if f.kind == "topic":
        img = getattr(f.data, "image", None) or {}
        first: list[Image] = []
        if img.get("url") and _is_picture(img["url"]):
            pic = image_search.pinned(
                img["url"], f.label, "Wikipedia", img.get("width"), img.get("height")
            )
            first = [pic] if pic else []
        return f.label, f.label, first
    if f.label:
        return f.label, f.label, []  # a headline, or the last picture search
    return None


def focus_pictures(t: turn.Turn, said: str) -> turn.Response | None:
    """Picture whatever is in focus ("show me pictures of it", "what does she look like").

    Its own photo comes first: an OSM tag, the article's lead image.

    Args:
        t: The turn.
        said: How they referred to it ("it", "the other one").

    Returns:
        The reply, or None when nothing picturable is in focus.
    """
    f = focus.get()
    if f is None or f.kind == "memory":
        return None
    subject = _focus_subject(t, f, said)
    if subject is None or isinstance(subject, dict):
        return subject
    query, label, first = subject
    log.info("Focus: pictures of %r -> %r (%s, %d pinned)", said, query, f.kind, len(first))
    return show_search(t, query, label=label, first=first, keep_focus=True)


def _letter_span(ids: list[str]) -> str:
    """Say a run of letters: "A through C", "D and E", "F"."""
    if len(ids) == 1:
        return ids[0]
    if len(ids) == _PAIR:
        return f"{ids[0]} and {ids[1]}"
    return f"{ids[0]} through {ids[-1]}"


def _collage_reply(query: str, ids: list[str]) -> str:
    """Say what went up: "Here are six pictures of X. Ask about any of them, A through F."."""
    if len(ids) == 1:
        return f"Here's a picture of {query}."
    if len(ids) == _PAIR:
        return f"Here are two pictures of {query}. Ask about {ids[0]} or {ids[1]}."
    return (
        f"Here are {num2words(len(ids))} pictures of {query}. "
        f"Ask about any of them, {ids[0]} through {ids[-1]}."
    )


def _find(query: str, *, comparing: bool) -> tuple[list[Image], list[dict[str, Any]]]:
    """The pictures for ``query``, and their groups for "X vs Y" comparisons."""
    sides = image_search.split_comparison(query) if comparing else None
    if not sides:
        return turn.B.searxng.search_images(query, count=_COLLAGE_COUNT), []
    images, groups = turn.B.searxng.search_image_comparison(*sides)
    return images, groups if len(groups) >= _PAIR else []  # one side found nothing: a plain collage


def _remember(
    t: turn.Turn, query: str, images: list[Image], groups: list[dict[str, Any]]
) -> dict[str, Any]:
    entry = {
        "query": query,
        "images": {img["id"].upper(): img for img in images},
        "groups": groups,
        "expires": time.time() + _SEARCH_TTL_S,
    }
    screen.image_searches["latest"] = entry
    if t.conversation_id:
        screen.image_searches[t.conversation_id] = entry
    return entry


def show_search(
    t: turn.Turn,
    query: str,
    *,
    label: str | None = None,
    first: Sequence[Image] = (),
    keep_focus: bool = False,
) -> turn.Response:
    """Search pictures and put them up as a lettered collage.

    Args:
        t: The turn.
        query: What to search for.
        label: How to say it, when not the query.
        first: Pictures pinned ahead of the search results.
        keep_focus: Leave the focus on its subject instead of the pictures.

    Returns:
        The reply.
    """
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, "I can't control the display from here.")
    if turn.B.searxng is None:
        return turn.speak(t, "Search is currently unavailable.")
    label = label or query
    try:
        images, groups = _find(query, comparing=not first)
    except Exception:  # pinned pictures still go up without results
        log.warning("Image search failed", exc_info=True)
        if not first:
            return turn.speak(t, f"I couldn't find pictures of {label}.")
        images, groups = [], []
    if first:
        images = image_search.with_pinned(list(first), images or [])
    if not images:
        return turn.speak(t, f"I couldn't find any pictures of {label}.")
    entry = _remember(t, query, images, groups)
    # "Where's that from?" next: the pictures' subject, unless they were of
    # the place or person already in focus, which stays "they".
    if keep_focus:
        focus.touch()
    else:
        focus.set("images", query, entry, "image_search")
    return _put_up(t, display, label, images, groups)


def _put_up(
    t: turn.Turn,
    display: pineda_skill.PinedaClient,
    label: str,
    images: list[Image],
    groups: list[dict[str, Any]],
) -> turn.Response:
    """Show the collage and say what's on it."""
    try:
        display.show_image_collage(label, images, seconds=_IMAGE_SECONDS, groups=groups)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: image collage failed: %s", e)
        return turn.speak(t, f"Here's what I found for {label}, but I couldn't reach the display.")
    if groups:
        sides = [f"{g['label']}, {_letter_span(g['ids'])}" for g in groups]
        return turn.speak(t, f"Here are {sides[0]}, and {sides[1]}.", action="pineda_image_search")
    reply = _collage_reply(label, [img["id"] for img in images])
    return turn.speak(t, reply, action="pineda_image_search")


def _collage_up(display: pineda_skill.PinedaClient) -> dict[str, Any] | None:
    """The image search card on screen, or None."""
    up = screen.current_takeover(display)
    card = up.get("card") if up else None
    if isinstance(card, dict) and card.get("kind") == "image_search":
        return card
    return None


def _on_screen(card: dict[str, Any] | None) -> tuple[str, dict[str, Image]]:
    """The query and pictures (by letter) of the collage on screen."""
    if card is None:
        return "", {}
    images = {
        img["id"].upper(): img
        for img in card.get("images", [])
        if isinstance(img, dict) and "id" in img
    }
    return card.get("query", ""), images


def _say_picture(letter: str, img: Image) -> str:
    """Say what a picture is: "Picture B is a golden retriever from Wikipedia." and its snippet."""
    parts = []
    if img.get("title"):
        parts.append(f"Picture {letter} is {img['title']}")
    if img.get("source"):
        parts.append(f"from {img['source']}")
    intro = " ".join(parts) + "." if parts else f"Here is picture {letter}."
    snippet = img.get("snippet") or ""
    return f"{intro} {snippet}" if snippet else intro


def _open_picture(
    display: pineda_skill.PinedaClient,
    letter: str,
    shown: tuple[str, dict[str, Image]],
    search: dict[str, Any] | None,
    *,
    live: bool,
) -> None:
    """Open the picture full screen; a collage that timed out comes back first."""
    query, images = shown
    try:
        if live:
            display.highlight_image(letter, seconds=_IMAGE_SECONDS)
            return
        card: dict[str, Any] = {
            "kind": "image_search",
            "query": query,
            "images": list(images.values()),
            "highlight": letter,
        }
        if search and search.get("groups"):
            card["groups"] = search["groups"]
        display.show_takeover(card, seconds=_IMAGE_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda highlight/show failed: %s", e)


def show_detail(t: turn.Turn, letter: str) -> turn.Response:
    """Open one picture of the collage full screen and say what it is ("what's B?").

    Args:
        t: The turn.
        letter: The picture's letter.

    Returns:
        The reply.
    """
    letter = letter.upper()
    display = turn.B.pineda
    live_card = _collage_up(display) if display is not None else None
    query, images = _on_screen(live_card)
    search = screen.image_search(t.conversation_id)
    now = time.time()
    if not images and search and search.get("expires", 0) > now:
        images, query = search.get("images", {}), search.get("query", "")
    if not images:
        return turn.speak(t, "I don't have an active image search on the screen right now.")
    if letter not in images:
        valid = ", ".join(sorted(images.keys()))
        return turn.speak(t, f"I don't see picture {letter}. You can ask about {valid}.")
    if display is not None:
        _open_picture(display, letter, (query, images), search, live=live_card is not None)
    if search:
        search["expires"] = now + _SEARCH_TTL_S
    return turn.speak(t, _say_picture(letter, images[letter]), action="pineda_image_detail")


def _back_to_collage(t: turn.Turn, display: pineda_skill.PinedaClient, lit: str) -> turn.Response:
    if not lit:
        return turn.speak(t, "That's all of them.", action="pineda_image_grid")
    try:
        display.update_takeover({"highlight": None, "seconds": _IMAGE_SECONDS})
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: back to the collage failed: %s", e)
        return turn.speak(t, screen.PINEDA_DOWN)
    return turn.speak(t, "Here they all are.", action="pineda_image_grid")


def _zoom(t: turn.Turn, letter: str | None, ids: list[str], lit: str) -> turn.Response:
    if letter:
        return show_detail(t, letter)
    if lit:
        return turn.speak(t, "That's as big as it goes.", action="pineda_image_zoom")
    return turn.speak(
        t, f"Which one? Say a letter, like show me {ids[0]}.", action="pineda_image_zoom"
    )


def _reopen(t: turn.Turn, step: str, letter: str | None) -> turn.Response | None:
    """Bring back a collage that timed out, opened at the picture named ("show me B")."""
    recent = screen.image_search(t.conversation_id)
    if step == "zoom" and letter and recent and recent.get("expires", 0) > time.time():
        return show_detail(t, letter)
    return None


def handle_nav(t: turn.Turn) -> turn.Response | None:
    """Step through the collage on screen: "show me A", "next", "previous", "go back".

    Only while one is up, so the words still reach the recipe and the music
    otherwise; a named picture also brings back a collage that just timed out.

    Args:
        t: The turn.

    Returns:
        The reply, or None when no collage is up or this isn't a step.
    """
    nav = parse_image_nav(t.transcript)
    display = turn.B.pineda
    if nav is None or display is None:
        return None
    step, letter = nav
    card = _collage_up(display)
    if card is None:
        return _reopen(t, step, letter)
    ids = [str(i.get("id", "")).upper() for i in card.get("images", []) if isinstance(i, dict)]
    if not ids:
        return None
    lit = str(card.get("highlight") or "").upper()
    if step == "zoom":
        return _zoom(t, letter, ids, lit)
    if step == "grid":
        return _back_to_collage(t, display, lit)
    if lit in ids:
        at = ids.index(lit) + (1 if step == "next" else -1)
    else:
        at = 0 if step == "next" else len(ids) - 1
    return show_detail(t, ids[at % len(ids)])
