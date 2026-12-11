"""Who was / tell me about: answers grounded in the Wikipedia article, people cards, ages.

The article is kept for follow-ups ("was she married?"). "Show me" puts
the person's card on the kiosk; something that isn't a person (an event,
a place) gets pictures instead. Ages come from Wikidata birth dates:
search snippets go stale and the model won't do the math.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from typing import TYPE_CHECKING, Any

from antigua_core import focus, photo_pick, roles, settings, turn, turn_timing
from antigua_core import movies as movies_skill
from antigua_core import pineda as pineda_skill
from antigua_core import profile as profile_skill
from antigua_core.intents.knowledge import (
    is_show_request,
    knowledge_language,
    parse_knowledge_request,
    show_who_request,
    split_possessive,
    who_kind,
)
from antigua_core.skills import images, search, watch

if TYPE_CHECKING:
    from antigua_core.knowledge import Topic

log = logging.getLogger("antigua_core")

# The subject last described ({"topic", "at"}), so "was she married?" is
# answered from the same article. Household-wide rather than per
# conversation: the mics end a conversation when the follow-up window
# closes, and a question asked a minute later with the wake word is a new
# conversation id about the same subject.
last_topic: dict[str, Any] = {}

ROLES_DEADLINE = 3.0  # seconds; past it, search answers (the lookup finishes and is kept)
roles_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="roles")

_PROFILE_CARD_SECONDS = 60
_PHOTOS_WAIT_SECONDS = 45  # how long the card waits for its chosen photos (it's up meanwhile)
_MAX_PHOTOS = 12
_BETTER_PHOTOS = 4
_PHOTO_DELAY_S = 3  # photos are chosen a few seconds in, so the answer starts first
_MAX_NAME = 60
_CANT_SHOW = "I can't show that on the display right now."
_AGE_RE = re.compile(
    r"^(?:hey |so )?(?:how old(?: is| was|'s) |what(?:'s| is| was) the age of |what age is )"
    r"(?P<name>.+?)(?: now| today| right now| these days)?[?.!]*$"
    r"|^what(?:'s| is) (?P<name2>.+?)'s? age[?.!]*$",
    re.IGNORECASE,
)
_AGE_PRONOUNS = {"he", "she", "they", "him", "her", "it", "that", "this", "you", "i", "we"}


def focus_person(topic: Topic) -> None:
    """Make ``topic`` what "how old is he" and "show me" are about.

    Args:
        topic: The article's subject.
    """
    last_topic.update(topic=topic, at=time.time())
    focus.set("topic", topic.title, topic, "knowledge")
    roles.note(topic.title, topic.qid)


def _lookup(t: turn.Turn, subject: str, asked: str) -> Topic | None:
    try:
        topic: Topic | None = turn.B.knowledge.lookup(
            subject, lang=knowledge_language(t.transcript, t.language), who=who_kind(asked)
        )
    except Exception as e:  # no article: plain search answers
        log.warning("Knowledge lookup failed for %r: %s", subject, e, exc_info=True)
        return None
    return topic


def handle(t: turn.Turn) -> None:
    """Ground "who was / tell me about" in the article; plain search when none fits.

    Args:
        t: The turn.

    Returns:
        Always None: the model answers from the article (or the search).
    """
    shown = show_who_request(t.transcript)  # "show me who Frida Kahlo was"
    asked = shown or t.transcript
    subject, attribute = split_possessive(parse_knowledge_request(asked) or "")
    topic = _lookup(t, subject, asked) if turn.B.knowledge is not None and subject else None
    if topic is None:
        # A new subject was asked about; "his albums" next must not land on the previous one.
        last_topic.clear()
        if settings.SEARCH_ENABLED:
            search.handle(t)
        return
    focus_person(topic)
    if topic.qid and not shown:
        # The card's photos get chosen while the answer is spoken, ready for "show me".
        photo_pick.start(turn.B.knowledge, topic.qid, topic.lang, delay=_PHOTO_DELAY_S)
    if shown:
        Thread(target=show_profile, args=(topic,), daemon=True, name="profile-card").start()
    if attribute:
        # "Who was Frida Kahlo's husband" asks one thing about her.
        t.extra_context = t.grounding = turn.B.knowledge.followup_context(topic, t.transcript)
        t.max_tokens = settings.KNOWLEDGE_FOLLOWUP_MAX_TOKENS
    else:
        t.extra_context = t.grounding = turn.B.knowledge.overview_context(topic)
        t.max_tokens = settings.KNOWLEDGE_MAX_TOKENS


def profile_card(topic: Topic) -> dict[str, Any] | None:
    """The people card for a topic, with an actor's films from the movie skill.

    Args:
        topic: The article's subject.

    Returns:
        The card, or None for anything that isn't a person or a group.
    """
    today = movies_skill.now_local().date()
    card: dict[str, Any] | None = profile_skill.build(turn.B.knowledge, topic, today)
    if card and card["kicker"] == "Actor" and not card["row"]:
        sk = watch.movies_state()
        try:
            p = sk.tmdb.person(card["name"]) if sk is not None else None
            if sk is not None and p:
                profile_skill.add_films(
                    card, movies_skill.person_card(sk, p, today, directing=False)
                )
        except Exception as e:  # the card goes up without films
            log.warning("Profile: films for %s failed: %s", card["name"], e, exc_info=True)
    return card


def show_profile(topic: Topic, kicker: str = "") -> bool | None:
    """Put the people card up.

    Args:
        topic: The article's subject.
        kicker: The role asked about, as the card's label.

    Returns:
        True when it's up, False if the display couldn't take it, None if
        the topic isn't a person or a group.
    """
    display = turn.B.pineda
    if display is None or turn.B.knowledge is None:
        return False
    try:
        card = profile_card(topic)
    except Exception:  # no card is said, not crashed on
        log.exception("Profile: card for %s failed", topic.title)
        return False
    if card is None:
        return None
    chosen = card.pop("chosen_photos", False)
    if kicker:
        card["kicker"] = kicker
    try:
        display.show_takeover(card, seconds=_PROFILE_CARD_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: profile card failed: %s", e)
        return False
    log.info(
        "Profile: %s card up for %s (%s)",
        card["kicker"],
        card["name"],
        card["row_label"] or "no row",
    )
    if topic.qid and not chosen:
        # Up at once with the article's photos; the chosen ones follow when
        # they're ready, crossfading in on the same card.
        Thread(
            target=_better_photos, args=(topic, card), daemon=True, name="profile-photos"
        ).start()
    return True


def _better_photos(topic: Topic, card: dict[str, Any]) -> None:
    files = photo_pick.wait(topic.qid, _PHOTOS_WAIT_SECONDS)
    if not files or turn.B.pineda is None:
        return
    keep = [i for i in card["images"] if not re.match(r"^G\d", i["id"])]
    room = max(0, min(_BETTER_PHOTOS, _MAX_PHOTOS - len(keep)))
    better = profile_skill.picked_images(files[:room], topic.title, prefix="H")
    lead = ["P"] if any(i["id"] == "P" for i in keep) else []
    photos = lead + [i["id"] for i in better]
    change = {"profile": {"name": card["name"], "images": keep + better, "photos": photos}}
    try:
        turn.B.pineda.update_takeover(change)
    except pineda_skill.PinedaError as e:
        log.info("Profile: better photos for %s didn't land: %s", card["name"], e)
        return
    log.info("Profile: %d better photos for %s", len(better), card["name"])


def show_mentioned(t: turn.Turn) -> turn.Response | None:
    """Show the latest person an answer named, for a bare "show me him".

    Args:
        t: The turn.

    Returns:
        The reply, or None when no named person has a card.
    """
    if turn.B.knowledge is None:
        return None
    for name, _ in roles.recall("")[:3]:
        try:
            topic = turn.B.knowledge.lookup(name, who="person")
        except Exception:  # try the next name
            log.info("Profile: lookup of %r failed", name, exc_info=True)
            continue
        shown = show_profile(topic) if topic is not None else None
        if shown is None:
            continue
        focus_person(topic)
        if not shown:
            return turn.speak(t, _CANT_SHOW)
        return turn.speak(t, "Here you go.", action="profile_display")
    return None


def handle_display(t: turn.Turn) -> turn.Response | None:
    """Show the person just talked about ("show me", "show her"); pictures if not a person.

    Args:
        t: The turn.

    Returns:
        The reply, or None when this isn't a "show me".
    """
    if not is_show_request(t.transcript):
        return None
    if focus.get("topic") is None or not last_topic:
        return show_mentioned(t)  # nobody in focus, but an answer may have named someone
    shown = show_profile(last_topic["topic"])
    if shown is None and turn.B.pineda is not None:
        return images.focus_pictures(t, "it")
    if not shown:
        return turn.speak(t, _CANT_SHOW)
    focus.touch()
    last_topic["at"] = time.time()
    return turn.speak(t, "Here you go.", action="profile_display")


def _age_name(t: turn.Turn) -> str | None:
    """The name in "how old is <name>", unless it's a pronoun ("how old is he")."""
    m = _AGE_RE.match((t.english or t.transcript or "").strip())
    name = (m.group("name") or m.group("name2") or "").strip() if m else ""
    if not name or name.lower() in _AGE_PRONOUNS or len(name) > _MAX_NAME:
        return None
    return name


def _same_person(asked_name: str, title: str) -> bool:
    """Tell whether the article is the person asked about ("Paris" is not Paris Hilton)."""
    asked, found = roles.fold(asked_name).split(), roles.fold(title).split()
    if asked == found:
        return True
    if len(asked) == 1:
        return asked[0] == found[-1]
    return set(asked) <= set(found)


def handle_age(t: turn.Turn, route: str) -> turn.Response | None:
    """Answer "how old is Beyoncé?" from the birth date in Wikidata.

    "How old is he" stays with the knowledge follow-up, which has the facts.

    Args:
        t: The turn.
        route: Where the turn was routed; only general questions are taken.

    Returns:
        The reply, or None for search to answer (slow, unknown, or not the
        same person).
    """
    if route not in ("llm", "search", "knowledge") or turn.B.knowledge is None:
        return None
    name = _age_name(t)
    if name is None:
        return None

    def look() -> tuple[Topic | None, str | None]:
        topic = turn.B.knowledge.lookup(name, who="person")
        return topic, (turn.B.knowledge.age(topic.qid) if topic is not None and topic.qid else None)

    try:
        topic, age = roles_pool.submit(look).result(timeout=ROLES_DEADLINE)
    except Exception as e:  # slow or failed: search answers as before
        log.info("Age: no Wikidata answer for %r (%s)", name, e or "timeout", exc_info=True)
        return None
    if not age or topic is None:
        return None
    who = re.sub(r"\s*\([^)]*\)$", "", topic.title)  # "Rosalía (singer)" -> "Rosalía"
    if not _same_person(name, who):
        log.info("Age: %r looked up %r; not the same person, search answers", name, topic.title)
        return None
    turn_timing.set_route("age")
    focus_person(topic)
    years = age.split(": ")[1]
    reply = (
        f"{who} died at the age of {years}."
        if age.startswith("Age at death")
        else f"{who} is {years} years old."
    )
    log.info("Age: %r -> %s", name, reply)
    return turn.speak(t, reply)
