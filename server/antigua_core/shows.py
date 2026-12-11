"""TV shows from TVmaze (free, no key): next/last episode, seasons, episode
counts, season dates, renewed-or-ended, where it airs, and followed shows
announced in the morning. Plan: the movies and TV design notes.

Same shape as sports.py: the network lives in Client (cached, serves stale on
an error), and every phrase_*() is pure over a Show, so tests need no network.
TVmaze data is CC BY-SA; TVmaze asks for at most 20 calls per 10 seconds,
which a cache of hours never comes near.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import settings
from .intents.shows import ShowRequest

log = logging.getLogger("antigua_core")

API = "https://api.tvmaze.com"
_UA = {"User-Agent": "Antigua/1.0 (home voice assistant)"}


# ── Model ──────────────────────────────────────────────────────────────────


@dataclass
class Episode:
    season: int
    number: int | None
    name: str
    airdate: date | None
    airstamp: datetime | None    # UTC; None when TVmaze has only a date
    timed: bool                  # TVmaze has a real air time (not a streaming drop)
    runtime: int | None = None   # minutes

    @classmethod
    def from_json(cls, j: dict | None) -> "Episode | None":
        if not j:
            return None
        ad = _date(j.get("airdate"))
        stamp = None
        if j.get("airstamp"):
            try:
                stamp = datetime.fromisoformat(j["airstamp"]).astimezone(timezone.utc)
            except ValueError:
                stamp = None
        return cls(int(j.get("season") or 0), j.get("number"), (j.get("name") or "").strip(),
                   ad, stamp, bool(j.get("airtime")), j.get("runtime"))


@dataclass
class Season:
    id: int
    number: int
    premiere: date | None
    end: date | None
    episodes: int | None         # TVmaze's episodeOrder: planned count, may be None


@dataclass
class Show:
    id: int
    name: str
    status: str                  # Running | Ended | To Be Determined | In Development
    premiered: date | None
    ended: date | None
    network: str                 # "HBO", "Apple TV", "" when unknown
    seasons: list[Season] = field(default_factory=list)
    previous: Episode | None = None
    next: Episode | None = None
    image: str = ""
    summary: str = ""

    @classmethod
    def from_json(cls, j: dict) -> "Show":
        emb = j.get("_embedded") or {}
        net = j.get("network") or j.get("webChannel") or {}
        seasons = [Season(s["id"], int(s["number"]), _date(s.get("premiereDate")),
                          _date(s.get("endDate")), s.get("episodeOrder"))
                   for s in emb.get("seasons") or [] if s.get("number")]
        return cls(int(j["id"]), j.get("name") or "", j.get("status") or "",
                   _date(j.get("premiered")), _date(j.get("ended")), net.get("name") or "",
                   sorted(seasons, key=lambda s: s.number),
                   Episode.from_json(emb.get("previousepisode")),
                   Episode.from_json(emb.get("nextepisode")),
                   ((j.get("image") or {}).get("original") or (j.get("image") or {}).get("medium") or ""),
                   re.sub(r"<[^>]+>", "", j.get("summary") or "").strip())

    def season(self, n: int) -> Season | None:
        return next((s for s in self.seasons if s.number == n), None)

    def aired_seasons(self, today: date) -> list[Season]:
        return [s for s in self.seasons if s.premiere and s.premiere <= today]

    def upcoming_season(self, today: date) -> Season | None:
        """The first season that hasn't started: dated or merely announced."""
        aired = self.aired_seasons(today)
        last = aired[-1].number if aired else 0
        return next((s for s in self.seasons if s.number > last), None)


def _date(s) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


# ── Choosing the show a title means ────────────────────────────────────────


def _key(name: str) -> str:
    n = re.sub(r"[^a-z0-9 ]", "", name.lower().replace("&", "and"))
    return re.sub(r"^the ", "", re.sub(r"\s+", " ", n)).strip()


def _is_us(j: dict) -> bool:
    if j.get("network"):
        return ((j["network"].get("country") or {}).get("code")) == "US"
    web = j.get("webChannel") or {}
    return bool(web) and (web.get("country") or {}).get("code") in (None, "US")


def pick(title: str, results: list[dict]) -> dict | None:
    """TVmaze /search/shows results → the show meant. An exact name wins; among
    exact names a US network or a streamer wins ("The Office" is NBC's), then
    TVmaze's own score. Without an exact name, only a close one is taken."""
    want = _key(title)
    if not want:
        return None
    scored = [(r.get("score") or 0, r["show"]) for r in results if r.get("show")]
    exact = [(sc, s) for sc, s in scored if _key(s.get("name") or "") == want]
    if exact:
        return max(exact, key=lambda x: (_is_us(x[1]), x[0]))[1]
    best = None
    for sc, s in scored:
        ratio = difflib.SequenceMatcher(None, want, _key(s.get("name") or "")).ratio()
        if ratio >= 0.85 and (best is None or (ratio, sc) > best[0]):
            best = ((ratio, sc), s)
    return best[1] if best else None


# ── Network ────────────────────────────────────────────────────────────────


class Client:
    """TVmaze over HTTP with a TTL cache; a failed refresh serves the last
    good copy. Thread-safe enough for one pipeline plus the follow checker."""

    def __init__(self, ttl: float | None = None, timeout: float | None = None, fetch=None):
        self.ttl = ttl if ttl is not None else settings.SHOWS_TTL
        self.timeout = timeout if timeout is not None else settings.SHOWS_TIMEOUT
        self._fetch = fetch or self._http
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def _http(self, url: str):
        req = urllib.request.Request(url, headers=_UA)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def get(self, path: str, ttl: float | None = None):
        url = API + path
        with self._lock:
            hit = self._cache.get(url)
        if hit and time.time() - hit[0] < (ttl if ttl is not None else self.ttl):
            return hit[1]
        try:
            data = self._fetch(url)
        except Exception as e:  # noqa: BLE001 — any failure: stale beats nothing
            log.warning("TVmaze %s failed: %s", path, e)
            return hit[1] if hit else None
        with self._lock:
            self._cache[url] = (time.time(), data)
        return data

    def find(self, title: str) -> Show | None:
        results = self.get("/search/shows?q=" + urllib.parse.quote(title), ttl=86400)
        chosen = pick(title, results or [])
        return self.show(chosen["id"]) if chosen else None

    def show(self, show_id: int) -> Show | None:
        j = self.get(f"/shows/{show_id}?embed[]=nextepisode&embed[]=previousepisode&embed[]=seasons")
        return Show.from_json(j) if j else None

    def season_episode_count(self, season_id: int) -> int | None:
        eps = self.get(f"/seasons/{season_id}/episodes")
        return len([e for e in eps or [] if e.get("type", "regular") == "regular"]) or None

    def season_episodes(self, season_id: int) -> list[Episode]:
        return [e for e in map(Episode.from_json, self.get(f"/seasons/{season_id}/episodes") or []) if e]

    def aired_episode_count(self, show_id: int, today: date) -> int | None:
        eps = self.get(f"/shows/{show_id}/episodes")
        if eps is None:
            return None
        return sum(1 for e in eps if (_date(e.get("airdate")) or date.max) <= today)


# ── Phrasing (pure) ────────────────────────────────────────────────────────


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.WEATHER_HOME_TZ)


def today_local(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(_tz()).date()


def spoken_day(d: date, today: date) -> str:
    """'today', 'tomorrow', 'Friday', 'Friday, March 21', 'March 21, 2027'."""
    delta = (d - today).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if delta == -1:
        return "yesterday"
    if 1 < delta < 7:
        return d.strftime("%A")
    month_day = f"{d.strftime('%B')} {d.day}"
    if d.year != today.year:
        return f"{month_day}, {d.year}"
    return f"{d.strftime('%A')}, {month_day}"


def _when(ep: Episode, today: date) -> str:
    """'Friday at 9 PM' for a timed broadcast; 'Friday' for a streaming drop."""
    if ep.timed and ep.airstamp is not None:
        local = ep.airstamp.astimezone(_tz())
        day = spoken_day(local.date(), today)
        clock = local.strftime("%-I:%M %p").replace(":00", "")
        return f"{day} at {clock}"
    return spoken_day(ep.airdate, today) if ep.airdate else "soon"


def _on(show: Show) -> str:
    return f" on {show.network}" if show.network else ""


def _se(ep: Episode) -> str:
    return f"season {ep.season}, episode {ep.number}" if ep.number else f"a season {ep.season} special"


def _ended_line(show: Show, today: date) -> str:
    n = len(show.aired_seasons(today)) or len(show.seasons)
    span = ""
    if show.premiered and show.ended and show.premiered.year != show.ended.year:
        span = f", from {show.premiered.year} to {show.ended.year}"
    elif show.ended:
        span = f", ending in {show.ended.year}"
    seasons = f"{n} season{'s' if n != 1 else ''}" if n else "its run"
    return f"{show.name} has ended. It ran for {seasons}{span}."


def phrase_next(show: Show, today: date) -> str:
    ep = show.next
    if ep is not None:
        when = _when(ep, today)
        verb = "comes out" if not ep.timed else "airs"
        if ep.airdate and ep.airdate == today and not ep.timed:
            return f"Yes, a new {show.name} is out today: {_se(ep)}{_on(show)}."
        premiere = " It's the season premiere." if ep.number == 1 else ""
        return f"The next {show.name} is {_se(ep)}, which {verb} {when}{_on(show)}.{premiere}"
    if show.status == "Ended":
        return _ended_line(show, today)
    up = show.upcoming_season(today)
    last = f" The last one was {spoken_day(show.previous.airdate, today)}." if (
        show.previous and show.previous.airdate) else ""
    if up and up.premiere:
        return f"Season {up.number} of {show.name} starts {spoken_day(up.premiere, today)}{_on(show)}.{last}"
    if up:
        return f"There's no date yet for the next episode of {show.name}. Season {up.number} is confirmed, but not scheduled.{last}"
    return f"There's no new episode of {show.name} scheduled yet.{last}"


def phrase_last(show: Show, today: date) -> str:
    ep = show.previous
    if ep is None or ep.airdate is None:
        return f"{show.name} hasn't aired yet." if show.next else f"I don't have episode dates for {show.name}."
    name = f', "{ep.name}",' if ep.name and not re.match(r"(?i)episode \d+$", ep.name) else ""
    return f"The latest {show.name} was {_se(ep)}{name} {spoken_day(ep.airdate, today)}."


def phrase_seasons(show: Show, today: date) -> str:
    aired = show.aired_seasons(today)
    n = len(aired)
    if show.status == "Ended":
        return _ended_line(show, today)
    if n == 0:
        up = show.upcoming_season(today)
        when = f" It starts {spoken_day(up.premiere, today)}." if up and up.premiere else ""
        return f"{show.name} hasn't premiered yet.{when}"
    up = show.upcoming_season(today)
    base = f"{show.name} has {n} season{'s' if n != 1 else ''} so far"
    if up and up.premiere:
        return f"{base}, and season {up.number} starts {spoken_day(up.premiere, today)}."
    if up:
        return f"{base}, and season {up.number} is on the way."
    return f"{base}."


def phrase_episodes(show: Show, today: date, season: int | str | None, count: int | None) -> str:
    """`count` comes from the client: a season's episode list, or every aired
    episode when no season was named."""
    if season is None:
        if count is None:
            return f"I couldn't get the episode count for {show.name}."
        if show.status == "Ended":
            return f"{show.name} had {count} episode{'s' if count != 1 else ''} in all."
        return f"{show.name} has {count} episode{'s' if count != 1 else ''} so far."
    s = _season_for(show, season, today)
    if s is None:
        return f"I don't see a season {season} of {show.name}." if isinstance(season, int) else \
            f"I don't see a new season of {show.name} yet."
    n = count or s.episodes
    if not n:
        return f"There's no episode count for season {s.number} of {show.name} yet."
    if s.premiere and s.premiere > today:
        return f"Season {s.number} of {show.name} is set for {n} episodes."
    return f"Season {s.number} of {show.name} has {n} episodes."


def _season_for(show: Show, season: int | str, today: date) -> Season | None:
    if isinstance(season, int):
        return show.season(season)
    if season == "next":
        return show.upcoming_season(today)
    aired = show.aired_seasons(today)      # "latest"
    return show.upcoming_season(today) if show.upcoming_season(today) and \
        show.upcoming_season(today).premiere else (aired[-1] if aired else None)


def phrase_season(show: Show, today: date, season: int | str | None, end: bool = False) -> str:
    season = season if season is not None else "next"
    s = _season_for(show, season, today)
    if s is None:
        if show.status == "Ended":
            return _ended_line(show, today)
        if isinstance(season, int):
            return f"There's no word on a season {season} of {show.name} yet."
        return f"There's no word on another season of {show.name} yet."
    if end:
        if s.end:
            tense = "ended" if s.end < today else "ends"
            return f"Season {s.number} of {show.name} {tense} {spoken_day(s.end, today)}."
        return f"There's no end date for season {s.number} of {show.name} yet."
    if s.premiere is None:
        return f"Season {s.number} of {show.name} is confirmed, but there's no release date yet."
    if s.premiere < today:
        ended = f", and ended {spoken_day(s.end, today)}" if s.end and s.end < today else ""
        return f"Season {s.number} of {show.name} came out {spoken_day(s.premiere, today)}{ended}."
    if s.premiere == today:
        return f"Season {s.number} of {show.name} premieres today{_on(show)}."
    return f"Season {s.number} of {show.name} comes out {spoken_day(s.premiere, today)}{_on(show)}."


def phrase_premiered(show: Show, today: date) -> str:
    if not show.premiered:
        return f"I don't have a premiere date for {show.name}."
    tense = "premiered" if show.premiered <= today else "premieres"
    return f"{show.name} {tense} {spoken_day(show.premiered, today)}{_on(show)}."


def phrase_status(show: Show, today: date) -> str:
    up = show.upcoming_season(today)
    if show.status == "Ended":
        return "No. " + _ended_line(show, today)
    if show.next is not None and (up is None or up.premiere is None or up.premiere > today) \
            and show.next.season in {s.number for s in show.aired_seasons(today)}:
        return f"{show.name} is airing now. {phrase_next(show, today)}"
    if up and up.premiere:
        return f"Yes, {show.name} is coming back. Season {up.number} starts {spoken_day(up.premiere, today)}."
    if up:
        return f"Yes, {show.name} has been renewed for season {up.number}, but there's no date yet."
    if show.status == "In Development":
        return f"{show.name} is still in development."
    return f"There's no word yet on another season of {show.name}."


def phrase_where(show: Show) -> str:
    if not show.network:
        return f"I don't know where {show.name} airs."
    return f"{show.name} is on {show.network}."


# ── The display's card (PinedaView's tv_show takeover) ─────────────────


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _short_date(d: date | None) -> str:
    return f"{d.strftime('%b')} {d.day}" if d else ""


def _schedule(show: Show, today: date) -> str:
    """"Wednesdays at 7 PM" from a recent or coming episode, in home time."""
    ep = show.next or show.previous
    if show.status == "Ended" or ep is None or ep.airdate is None or abs((ep.airdate - today).days) > 14:
        return ""
    if ep.timed and ep.airstamp is not None:
        local = ep.airstamp.astimezone(_tz())
        return f"{local.strftime('%A')}s at {local.strftime('%-I:%M %p').replace(':00', '')}"
    return f"New episodes {ep.airdate.strftime('%A')}s"


def _headline(show: Show, today: date) -> dict:
    ep = show.next
    if ep is not None:
        when = _when(ep, today).replace(" at ", ", ")
        bits = [f"Episode {ep.number}" if ep.number else "Special"]
        if ep.name and not re.match(r"(?i)episode \d+$", ep.name):
            bits.append(f"“{ep.name}”")
        if ep.runtime:
            bits.append(f"{ep.runtime} min")
        label = "Season premiere" if ep.number == 1 else "Next episode"
        return {"label": label, "big": _cap(when), "detail": " · ".join(bits)}
    if show.status == "Ended":
        span = f"{show.premiered.year} to {show.ended.year}" if show.premiered and show.ended else "Ended"
        n = len(show.aired_seasons(today)) or len(show.seasons)
        return {"label": "Ended", "big": span, "detail": f"{n} season{'s' if n != 1 else ''}" if n else ""}
    up = show.upcoming_season(today)
    if up is not None:
        return {"label": f"Season {up.number}",
                "big": _cap(spoken_day(up.premiere, today)) if up.premiere else "No date yet",
                "detail": "Renewed" if up.premiere is None else ""}
    if show.previous and show.previous.airdate:
        return {"label": "Latest episode", "big": _cap(spoken_day(show.previous.airdate, today)),
                "detail": _se(show.previous).capitalize()}
    return {"label": _cap(show.status or "TV show"), "big": "No episodes scheduled", "detail": ""}


def tv_card(show: Show, today: date, episodes: list[Episode] | None = None,
            following: bool = False) -> dict:
    """The tv_show takeover for `show`; `episodes` are the listed season's."""
    sub = [x for x in (show.network, _schedule(show, today)) if x]
    season_no = episodes[0].season if episodes else None
    total = len(show.aired_seasons(today))
    if season_no:
        sub.append(f"Season {season_no} of {max(total, season_no)}")
    rows, lit = [], False
    for e in episodes or []:
        if e.airdate and e.airdate < today:
            state = "aired"
        elif not lit:
            state, lit = "next", True
        else:
            state = "upcoming"
        rows.append({"number": str(e.number) if e.number else "S", "name": e.name,
                     "date": _short_date(e.airdate), "state": state})
    card = {
        "kind": "tv_show",
        "title": show.name,
        "subtitle": " · ".join(sub),
        "images": [{"id": "P", "url": show.image, "title": show.name, "source": "tvmaze.com"}] if show.image else [],
        "following": following,
        "headline": _headline(show, today),
        "season": f"Season {season_no}" if season_no else "",
        "episodes": rows[:40],
        "hint": "stop following" if following else f"follow {show.name}",
    }
    return card


def card_season(show: Show, today: date) -> Season | None:
    """The season the card lists: the next episode's, else the newest started."""
    if show.next is not None and show.season(show.next.season):
        return show.season(show.next.season)
    aired = show.aired_seasons(today)
    return aired[-1] if aired else None


# ── Followed shows ─────────────────────────────────────────────────────────


class Follows:
    """Followed shows plus what has been announced about each, in one JSON
    file. snapshot() records what is already known when a show is followed,
    so only news after that gets announced."""

    def __init__(self, path=None) -> None:
        self.path = path or settings.SHOWS_FOLLOWS_PATH
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {"shows": {}, "notices": []}

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1, default=str))
        tmp.replace(self.path)

    def shows(self) -> dict[str, dict]:
        with self._lock:
            return self._load()["shows"]

    def names(self) -> list[str]:
        return [v["name"] for v in self.shows().values()]

    def follow(self, show: Show, today: date) -> bool:
        """False when it was already followed."""
        with self._lock:
            d = self._load()
            if str(show.id) in d["shows"]:
                return False
            d["shows"][str(show.id)] = {"name": show.name, "since": today.isoformat(),
                                        "seen": _facts(show)}
            self._save(d)
            return True

    def unfollow(self, name_or_id) -> str | None:
        """The removed show's name, or None."""
        with self._lock:
            d = self._load()
            key = str(name_or_id)
            if key not in d["shows"]:
                want = _key(str(name_or_id))
                key = next((k for k, v in d["shows"].items() if _key(v["name"]) == want), None)
            if key is None:
                return None
            name = d["shows"].pop(key)["name"]
            d["notices"] = [n for n in d["notices"] if n.get("show") != key]
            self._save(d)
            return name

    def check(self, client: Client, today: date) -> list[str]:
        """Refresh every followed show and queue anything new. Returns what was
        queued (for the log)."""
        queued = []
        for sid, entry in self.shows().items():
            show = client.show(int(sid))
            if show is None:
                continue
            for key, text, until in _news(show, entry.get("seen", []), today):
                with self._lock:
                    d = self._load()
                    e = d["shows"].get(sid)
                    if e is None or key in e.setdefault("seen", []):
                        continue
                    e["seen"].append(key)
                    d["notices"].append({"show": sid, "key": key, "text": text,
                                         "until": until.isoformat()})
                    self._save(d)
                queued.append(text)
        return queued

    def take(self, today: date, peek: bool = False) -> list[str]:
        """Queued news still current, oldest first; marked told unless `peek`."""
        with self._lock:
            d = self._load()
            live = [n for n in d["notices"] if (_date(n.get("until")) or today) >= today]
            if not peek:
                d["notices"] = []
                self._save(d)
            elif len(live) != len(d["notices"]):
                d["notices"] = live
                self._save(d)
            return [n["text"] for n in live]


def _facts(show: Show) -> list[str]:
    """Keys for what is already known: season dates, an ended status, the next
    episode. _news() announces a key only once."""
    keys = [f"season:{s.number}:{s.premiere}" for s in show.seasons if s.premiere]
    keys += [f"announced:{s.number}" for s in show.seasons]
    if show.status == "Ended":
        keys.append("ended")
    return keys


def _news(show: Show, seen: list[str], today: date):
    """(key, text, last day worth saying it) for each new thing about `show`."""
    out = []
    ep = show.next
    if ep and ep.airdate == today:
        key = f"ep:{ep.season}:{ep.number}:{ep.airdate}"
        if ep.number == 1:
            text = f"Season {ep.season} of {show.name} premieres today{_on(show)}."
        else:
            text = f"There's a new {show.name} today{_on(show)}."
        out.append((key, text, today))
    for s in show.seasons:
        if f"announced:{s.number}" not in seen and s.number > 1:
            out.append((f"announced:{s.number}",
                        f"{show.name} has been renewed for season {s.number}.", today + timedelta(days=7)))
        if s.premiere and s.premiere > today and f"season:{s.number}:{s.premiere}" not in seen:
            out.append((f"season:{s.number}:{s.premiere}",
                        f"Season {s.number} of {show.name} now has a date: {spoken_day(s.premiere, today)}.",
                        s.premiere))
    if show.status == "Ended" and "ended" not in seen:
        out.append(("ended", f"{show.name} has ended; there won't be new episodes.", today + timedelta(days=7)))
    # A renewal and its date in the same check read as one line, not two.
    dated = {k.split(":")[1] for k, _, _ in out if k.startswith("season:")}
    return [o for o in out if not (o[0].startswith("announced:") and o[0].split(":")[1] in dated)]


def spoken_news(items: list[str], limit: int = 3) -> str:
    if not items:
        return ""
    more = len(items) - limit
    tail = f" And {more} more." if more > 0 else ""
    return " ".join(items[:limit]) + tail


class Checker:
    """Checks followed shows a few times a day on a daemon thread."""

    def __init__(self, follows: Follows, client: Client, every_s: float = 6 * 3600):
        self.follows, self.client, self.every_s = follows, client, every_s
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="shows-check", daemon=True).start()

    def _run(self) -> None:
        self._stop.wait(60)                    # let startup settle
        while not self._stop.is_set():
            try:
                queued = self.follows.check(self.client, today_local())
                if queued:
                    log.info("Shows: queued %s", queued)
            except Exception:
                log.exception("Shows: check failed")
            self._stop.wait(self.every_s)


# ── The skill ──────────────────────────────────────────────────────────────


def answer(req: ShowRequest, show: Show | None, client: Client, follows: Follows,
           title: str | None = None, now: datetime | None = None) -> str:
    """Reply for `req` about `show` (already resolved, or None if not found)."""
    today = today_local(now)
    if req.kind == "list":
        names = follows.names()
        if not names:
            return "You're not following any shows yet. Say \"follow\" and a show's name."
        return "You're following " + _join(names) + "."
    if req.kind == "news":
        follows.check(client, today)
        items = follows.take(today)
        if items:
            return spoken_news(items, limit=5)
        if not follows.names():
            return "You're not following any shows yet."
        soon = []
        for sid in follows.shows():
            s = client.show(int(sid))
            if s and s.next and s.next.airdate and (s.next.airdate - today).days < 7:
                soon.append(f"{s.name} {_when(s.next, today)}")
        if soon:
            return "Nothing new today. Coming up this week: " + _join(soon) + "."
        return "Nothing new on your shows this week."
    if show is None:
        return f"I couldn't find a show called {title}." if title else "Which show?"
    if req.kind == "follow":
        if not follows.follow(show, today):
            return f"You're already following {show.name}."
        nxt = ""
        if show.status == "Ended":
            nxt = " It has ended, though, so there may be nothing new."
        return f"Okay, I'm following {show.name}. I'll mention new episodes and seasons in the morning.{nxt}"
    if req.kind == "unfollow":
        name = follows.unfollow(show.id)
        return f"Okay, I stopped following {name}." if name else f"You weren't following {show.name}."
    if req.kind == "next":
        return phrase_next(show, today)
    if req.kind == "last":
        return phrase_last(show, today)
    if req.kind == "seasons":
        return phrase_seasons(show, today)
    if req.kind == "episodes":
        count = None
        if req.season is None:
            count = client.aired_episode_count(show.id, today)
        else:
            s = _season_for(show, req.season, today)
            if s is not None:
                count = client.season_episode_count(s.id) if s.premiere and s.premiere <= today else None
        return phrase_episodes(show, today, req.season, count)
    if req.kind in ("season", "season_end"):
        return phrase_season(show, today, req.season, end=req.kind == "season_end")
    if req.kind == "premiered":
        return phrase_premiered(show, today)
    if req.kind == "status":
        if isinstance(req.season, int):
            return phrase_season(show, today, req.season)
        return phrase_status(show, today)
    if req.kind == "where":
        return phrase_where(show)
    if req.kind == "display":
        return f"Here's {show.name}."
    return phrase_next(show, today)


def _join(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]
