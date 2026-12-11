"""TV shows (TVmaze) and movies (TMDB, OMDb, showtimes, the watchlist).

What a show or movie question can't answer (a podcast, a game, an album)
goes to the web search. The followed shows and the watchlist are shared
with the server's daily check and the morning greeting.
"""

from __future__ import annotations

import logging
from threading import Lock
from typing import TYPE_CHECKING, Generic, TypeVar

from antigua_core import focus, settings, spoken, turn
from antigua_core import movies as movies_skill
from antigua_core import pineda as pineda_skill
from antigua_core import shows as shows_skill
from antigua_core.intents.movies import MovieRequest
from antigua_core.intents.movies import parse as parse_movie_request
from antigua_core.intents.movies import parse_followup as parse_movie_followup
from antigua_core.intents.shows import ShowRequest
from antigua_core.intents.shows import parse as parse_show_request
from antigua_core.intents.shows import parse_followup as parse_show_followup
from antigua_core.mcp_client import read_env_file
from antigua_core.skills import search

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

_TV_CARD_SECONDS = 60
_MOVIE_CARD_SECONDS = 60
# Movie questions about what's on, not one movie.
_NEEDS_NO_MOVIE = ("playing", "upcoming", "now_playing", "digital_new", "person")
_LISTINGS = ("playing", "person", "upcoming", "digital_new")

T = TypeVar("T")


class _Once(Generic[T]):
    """A value made on first use, once, whichever thread asks first."""

    def __init__(self, make: Callable[[], T]) -> None:
        self._make = make
        self._lock = Lock()
        self._value: list[T] = []  # empty until made

    def get(self) -> T:
        """The value, made now if this is the first ask."""
        with self._lock:
            if not self._value:
                self._value.append(self._make())
            return self._value[0]


def _load_movies() -> movies_skill.Skill | None:
    env = read_env_file(settings.MEDIA_ENV_FILE) if settings.MEDIA_ENV_FILE.exists() else {}
    return movies_skill.load(env, (settings.WEATHER_HOME_LAT, settings.WEATHER_HOME_LON))


_shows: _Once[tuple[shows_skill.Client, shows_skill.Follows]] = _Once(
    lambda: (shows_skill.Client(), shows_skill.Follows())
)
_movies: _Once[movies_skill.Skill | None] = _Once(_load_movies)


def shows_state() -> tuple[shows_skill.Client, shows_skill.Follows]:
    """The TVmaze client and the followed shows.

    Returns:
        The client and the follows, made on first use.
    """
    return _shows.get()


def movies_state() -> movies_skill.Skill | None:
    """The movie skill, or None without a TMDB key (movie questions then go to search).

    Returns:
        The skill, made on first use.
    """
    return _movies.get()


def _searched(t: turn.Turn) -> turn.Response | None:
    """Hand the question to the web search, when search is on; the model answers."""
    if settings.SEARCH_ENABLED:
        search.handle(t)
    return None


# ── Shows ────────────────────────────────────────────────────────────────────


def _unfollow_unknown(t: turn.Turn, title: str, follows: shows_skill.Follows) -> turn.Response:
    """Stop following a show TVmaze doesn't know, or take it off the watchlist."""
    name = follows.unfollow(title)
    sk = movies_state()
    if name is None and sk is not None:
        gone = sk.watchlist.remove(title)
        if gone:
            return turn.speak(
                t, f"Okay, I took {gone} off your watchlist.", action="movies_unfollow"
            )
    reply = f"Okay, I stopped following {name}." if name else f"You weren't following {title}."
    return turn.speak(t, reply, action="shows_unfollow")


def _following(t: turn.Turn, follows: shows_skill.Follows, films: list[str]) -> turn.Response:
    """Say what is followed: the shows, and the movies waited for on digital."""
    parts = []
    if follows.names():
        parts.append(f"following {spoken.join(follows.names())}")
    parts.append(f"waiting for {spoken.join(films)} on digital")
    return turn.speak(t, f"You're {' and '.join(parts)}.", action="shows_list")


def _news(t: turn.Turn, req: ShowRequest, films: list[str]) -> turn.Response:
    """What's new: movies now on digital first, then the followed shows."""
    client, follows = shows_state()
    more = shows_skill.answer(req, None, client, follows) if follows.names() else ""
    more = "" if more.startswith("Nothing new") else more
    return turn.speak(
        t, " ".join([shows_skill.spoken_news(films), more]).strip(), action="shows_news"
    )


def _show_card(t: turn.Turn, show: shows_skill.Show) -> turn.Response | None:
    """Put the show's card up; a reply only when it couldn't go up."""
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, "I can't show that from here.")
    client, follows = shows_state()
    today = shows_skill.today_local()
    season = shows_skill.card_season(show, today)
    episodes = client.season_episodes(season.id) if season else []
    card = shows_skill.tv_card(show, today, episodes, following=str(show.id) in follows.shows())
    try:
        display.show_takeover(card, seconds=_TV_CARD_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: TV card failed: %s", e)
        return turn.speak(t, "I couldn't reach the display.")
    return None


def _find_show(title: str | None) -> tuple[shows_skill.Show | None, bool]:
    """(the show asked about, whether one was there to ask about): by title, else in focus."""
    client, _ = shows_state()
    if title is not None:
        return client.find(title), True
    f = focus.get("show")
    if f is None:
        return None, False
    return client.show(f.data.id) or f.data, True


def _watchlist_reply(t: turn.Turn, req: ShowRequest) -> turn.Response | None:
    """List and news answers that include the movie watchlist."""
    sk = movies_state()
    if sk is None:
        return None
    _, follows = shows_state()
    if req.kind == "list" and sk.watchlist.names():
        return _following(t, follows, sk.watchlist.names())
    if req.kind == "news":
        films = sk.watchlist.take(shows_skill.today_local())
        if films:
            return _news(t, req, films)
    return None


def _listing_or_card(
    t: turn.Turn, req: ShowRequest, show: shows_skill.Show | None
) -> turn.Response | None:
    """Answers that need more than the show: the watchlist, or a card that failed to go up."""
    if req.kind in ("list", "news"):
        return _watchlist_reply(t, req)
    if req.kind == "display" and show is not None:
        return _show_card(t, show)
    return None


def _show_reply(t: turn.Turn, req: ShowRequest, title: str | None) -> turn.Response | None:
    client, follows = shows_state()
    show = None
    if req.kind not in ("list", "news"):
        show, asked = _find_show(title)
        if not asked:
            return None
        if show is None and title and req.kind not in ("follow", "unfollow"):
            # Not a show TVmaze knows ("the next episode of Hard Fork" is a podcast).
            log.info("Shows: no TVmaze match for %r", title)
            return _searched(t)
    if show is None and title and req.kind == "unfollow":
        return _unfollow_unknown(t, title, follows)
    if show is None and title and req.kind == "follow" and movies_state() is not None:
        # "Add Hexed to my watchlist": not a show TVmaze knows; maybe a movie.
        return _movie_reply(t, MovieRequest("follow", title), title)
    early = _listing_or_card(t, req, show)
    if early is not None:
        return early
    reply = shows_skill.answer(req, show, client, follows, title=title)
    if show is not None:
        focus.set("show", show.name, show, "shows")
    log.info("Shows (%s): %s", req.kind, reply)
    return turn.speak(t, reply, action=f"shows_{req.kind}")


def handle_shows(t: turn.Turn) -> turn.Response | None:
    """Answer about a TV show, or follow, unfollow, list, or show it.

    Args:
        t: The turn.

    Returns:
        The reply, or None for the model or the search to answer.
    """
    req = parse_show_request(t.transcript)
    return _show_reply(t, req, req.title) if req else None


def handle_show_followup(t: turn.Turn) -> turn.Response | None:
    """Answer about the show just talked about ("is it renewed?", "when's the next one?").

    Args:
        t: The turn.

    Returns:
        The reply, or None when no show is in focus or this isn't about it.
    """
    if focus.get("show") is None:
        return None
    req = parse_show_followup(t.transcript)
    return _show_reply(t, req, None) if req else None


# ── Movies ───────────────────────────────────────────────────────────────────


def _needs_movie(req: MovieRequest, title: str | None) -> bool:
    if req.kind in _NEEDS_NO_MOVIE:
        return False
    return not (req.kind == "price" and title is None and focus.get("movie") is None)


def _no_match(t: turn.Turn, req: MovieRequest, title: str | None) -> turn.Response | None:
    log.info("Movies: no TMDB match for %r (%s)", title, req.kind)
    if req.kind == "follow":
        return turn.speak(t, f"I couldn't find a movie or show called {title}.")
    if req.kind == "review":
        # "Was colonialism really that bad?" fits "was X bad" but asks her
        # view: searched, she answered from snippets (2026-12-08). The rest
        # of routing has it.
        return None
    # "When does X come out" can be a game or an album: the web may know.
    return _searched(t)


def _answer(
    sk: movies_skill.Skill, req: MovieRequest, movie: movies_skill.Movie | None
) -> str | None:
    try:
        return movies_skill.answer(req, sk, movie, movies_skill.now_local())
    except Exception:  # the web search answers instead
        log.exception("Movies: %s failed", req.kind)
        return None


def _movie_reply(t: turn.Turn, req: MovieRequest, title: str | None) -> turn.Response | None:
    sk = movies_state()
    if sk is None:
        return _searched(t)
    movie = None
    if _needs_movie(req, title):
        if title is None:
            f = focus.get("movie")
            if f is None:
                return None
            movie = sk.tmdb.movie(f.data.id) or f.data
        else:
            movie = sk.tmdb.find(title)
        if movie is None:
            return _no_match(t, req, title)
    reply = _answer(sk, req, movie)
    if reply is None:
        return _searched(t)
    if movie is not None:
        focus.set("movie", movie.title, movie, "movies")
    elif sk.last_view is not None and req.kind in _LISTINGS:
        focus.set("movie_view", req.kind, None, "movies")
    if getattr(req, "display", False):
        _show_movie_card(sk)
    log.info("Movies (%s): %s", req.kind, reply)
    return turn.speak(t, reply, action=f"movies_{req.kind}")


def _show_movie_card(sk: movies_skill.Skill) -> bool:
    """Put the last movie answer on the display; False if it couldn't."""
    display = turn.B.pineda
    if display is None:
        return False
    try:
        card = movies_skill.card_for(sk, movies_skill.now_local())
    except Exception:  # no card is fine; the answer was spoken
        log.exception("Movies: card failed")
        return False
    if card is None:
        return False
    try:
        display.show_takeover(card, seconds=_MOVIE_CARD_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: movie card failed: %s", e)
        return False
    log.info("Movies: %s card up", card["kind"])
    return True


def handle_movies(t: turn.Turn) -> turn.Response | None:
    """Answer about a movie, showtimes, what's playing, or the watchlist.

    Args:
        t: The turn.

    Returns:
        The reply, or None for the model or the search to answer.
    """
    req = parse_movie_request(t.transcript)
    return _movie_reply(t, req, req.title) if req else None


def _same_theater_other_day(
    t: turn.Turn, req: MovieRequest, sk: movies_skill.Skill | None
) -> turn.Response | None:
    """Answer "what about Saturday?" after "what's playing tonight": same theater, another day."""
    last = sk.last_view if sk is not None else None
    if req.kind == "showtimes" and req.day and last and last[0] == "showtimes":
        theater = req.theater or last[1]["theater"].name
        return _movie_reply(t, MovieRequest("playing", None, req.day, theater), None)
    return None


def handle_movie_followup(t: turn.Turn) -> turn.Response | None:
    """Answer about the movie just talked about ("who's in it?", "is it any good?").

    Args:
        t: The turn.

    Returns:
        The reply, or None when no movie is in focus or this isn't about it.
    """
    f = focus.get("movie", "movie_view")
    if f is None:
        return None
    sk = movies_state()
    shown = parse_show_followup(t.transcript)
    if sk is not None and shown is not None and shown.kind == "display":
        if _show_movie_card(sk):
            focus.touch()
            return turn.speak(t, "Here it is.", action="movies_display")
        return turn.speak(t, "I can't show that on the display right now.")
    req = parse_movie_followup(t.transcript)
    if req is None:
        return None
    if f.kind == "movie_view":
        return _same_theater_other_day(t, req, sk)
    return _movie_reply(t, req, None)
