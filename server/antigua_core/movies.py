"""Movies: TMDB (details, cast, release and digital dates, where to stream,
what's coming out), OMDb (Rotten Tomatoes / IMDb / Metacritic scores), and
API Cinéma (showtimes at the household's theaters). Ticket prices are the
household's own typical-price table, said as "typically". Plan:
the movies and TV design notes.

Same shape as shows.py: the network lives in the clients (cached, stale on
an error), the phrase_*() functions are pure. Keys come from an env file
(TMDB_READ_TOKEN, OMDB_API_KEY, API_CINEMA_KEY); without TMDB the skill is
off and questions fall to search as before.

API Cinéma's free plan allows 100 requests a week, 50 showtimes each, and a
10 km radius per query; Cinemas keeps a weekly budget, caches every day it
fetched on disk, and covers a wider radius with several queries.
"""

from __future__ import annotations

import difflib
import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import settings
from .intents.movies import MovieRequest  # noqa: F401 — re-exported for the pipeline
from .shows import _join, spoken_day, today_local

log = logging.getLogger("antigua_core")

TMDB = "https://api.themoviedb.org/3"
OMDB = "https://www.omdbapi.com/"
CINEMA = "https://api.api-cinema.com/v1"
_UA = "Antigua/1.0 (home voice assistant)"
KM_PER_MI = 1.609344
_FREE_RADIUS_KM = 10.0


def _date(s) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


def _key(title: str) -> str:
    t = title.lower().replace("&", "and")
    t = re.sub(r"^(?:disney'?s|marvel'?s|\[en espanol\]|pixar'?s)\s+", "", t)
    t = re.sub(r"\((?:19|20)\d\d\)|\b(?:re-?release|anniversary|imax|3d|holiday movie clubhouse \d+)\b.*$", "", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    t = re.sub(r"^the ", "", re.sub(r"\s+", " ", t).strip())
    return t.strip()


# ── HTTP with a cache ──────────────────────────────────────────────────────


class _Http:
    def __init__(self, timeout: float = 6, fetch=None):
        self.timeout = timeout
        self._fetch = fetch or self._get
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self.last_headers: dict[str, str] = {}

    def _get(self, url: str, headers: dict):
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                self.last_headers = {k.lower(): v for k, v in r.headers.items()}
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            self.last_headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            if e.code == 404:
                return None
            raise

    def get(self, url: str, ttl: float, headers: dict | None = None):
        with self._lock:
            hit = self._cache.get(url)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            data = self._fetch(url, headers or {})
        except Exception as e:  # noqa: BLE001 — stale beats nothing
            log.warning("Movies: %s failed: %s", url.split("?")[0], e)
            return hit[1] if hit else None
        with self._lock:
            self._cache[url] = (time.time(), data)
        return data


# ── TMDB ───────────────────────────────────────────────────────────────────


@dataclass
class Movie:
    id: int
    title: str
    year: int | None = None
    overview: str = ""
    runtime: int | None = None
    certification: str = ""
    genres: list[str] = field(default_factory=list)
    imdb_id: str = ""
    poster: str = ""
    theatrical: date | None = None
    digital: date | None = None
    physical: date | None = None
    cast: list[tuple[str, str]] = field(default_factory=list)    # (name, character)
    cast_photos: list[str] = field(default_factory=list)          # TMDB profile URLs, "" for none
    directors: list[str] = field(default_factory=list)
    stream: list[str] = field(default_factory=list)
    rent: list[str] = field(default_factory=list)
    buy: list[str] = field(default_factory=list)
    vote: float = 0.0
    votes: int = 0

    @classmethod
    def from_tmdb(cls, j: dict) -> "Movie":
        rel = {1: [], 2: [], 3: [], 4: [], 5: [], 6: []}
        cert = ""
        for country in (j.get("release_dates") or {}).get("results", []):
            if country.get("iso_3166_1") != "US":
                continue
            for r in country.get("release_dates", []):
                d = _date(r.get("release_date"))
                if d and r.get("type") in rel:
                    rel[r["type"]].append(d)
                if r.get("certification") and (not cert or r.get("type") == 3):
                    cert = r["certification"]
        theatrical = min(rel[3] or rel[2] or [None], key=lambda d: d or date.max)
        if theatrical is None and not any(rel.values()):
            theatrical = _date(j.get("release_date"))
        prov = ((j.get("watch/providers") or {}).get("results") or {}).get("US") or {}
        names = lambda k: list(dict.fromkeys(_provider(p.get("provider_name", "")) for p in prov.get(k, [])))  # noqa: E731
        credits = j.get("credits") or {}
        released = _date(j.get("release_date"))
        return cls(
            id=int(j["id"]), title=j.get("title") or "", year=released.year if released else None,
            overview=j.get("overview") or "", runtime=j.get("runtime") or None, certification=cert,
            genres=[g["name"] for g in j.get("genres") or []], imdb_id=j.get("imdb_id") or "",
            poster=f"https://image.tmdb.org/t/p/w500{j['poster_path']}" if j.get("poster_path") else "",
            theatrical=theatrical, digital=min(rel[4]) if rel[4] else None,
            physical=min(rel[5]) if rel[5] else None,
            cast=[(c["name"], c.get("character") or "") for c in credits.get("cast", [])[:12]],
            cast_photos=[f"https://image.tmdb.org/t/p/w185{c['profile_path']}" if c.get("profile_path") else ""
                         for c in credits.get("cast", [])[:12]],
            directors=[c["name"] for c in credits.get("crew", []) if c.get("job") == "Director"],
            stream=names("flatrate"), rent=names("rent"), buy=names("buy"),
            vote=float(j.get("vote_average") or 0), votes=int(j.get("vote_count") or 0))


def _provider(name: str) -> str:
    """'Netflix Standard with Ads' → 'Netflix', 'Amazon Video' → 'Amazon'."""
    n = re.sub(r"\s+(?:Standard with Ads|with Ads|Basic with Ads|Amazon Channel|Apple TV Channel|Roku Premium Channel)$", "", name)
    return {"Amazon Video": "Amazon", "Apple TV Store": "Apple TV", "Google Play Movies": "Google Play",
            "Fandango At Home": "Fandango at Home", "Amazon Prime Video": "Prime Video"}.get(n, n)


def pick_movie(query: str, results: list[dict], year: int | None = None) -> dict | None:
    """The movie a spoken title means: an exact title (the year, if said,
    decides between remakes; else the most popular), else a close or
    containing title that's reasonably popular."""
    want = _key(query)
    if not want:
        return None
    exact = [r for r in results if want in (_key(r.get("title") or ""), _key(r.get("original_title") or ""))]
    if year:
        dated = [r for r in exact or results if (_date(r.get("release_date")) or date.min).year == year]
        if dated:
            return max(dated, key=lambda r: r.get("popularity") or 0)
    if exact:
        return max(exact, key=lambda r: r.get("popularity") or 0)
    best = None
    for r in results:
        title = _key(r.get("title") or "")
        ratio = difflib.SequenceMatcher(None, want, title).ratio()
        words = set(want.split())
        covers = len(want) >= 5 and words <= set(title.split()) and len(words) >= max(1, len(title.split()) // 2)
        if (ratio >= 0.85 or covers) and (r.get("popularity") or 0) >= 2:
            score = (ratio, r.get("popularity") or 0)
            if best is None or score > best[0]:
                best = (score, r)
    return best[1] if best else None


class Tmdb:
    def __init__(self, token: str, http: _Http | None = None):
        self.token = token
        self.http = http or _Http()

    def _get(self, path: str, ttl: float = 43200, **params):
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return self.http.get(f"{TMDB}{path}{'?' + q if q else ''}", ttl, {"Authorization": f"Bearer {self.token}"})

    def find(self, title: str) -> Movie | None:
        m = re.match(r"^(.*?)\s*\(?((?:19|20)\d\d)\)?$", title.strip())
        query, year = (m.group(1), int(m.group(2))) if m and m.group(1) else (title, None)
        data = self._get("/search/movie", 86400, query=query, include_adult="false", region="US", language="en-US")
        hit = pick_movie(query, (data or {}).get("results", []), year)
        return self.movie(hit["id"]) if hit else None

    def movie(self, movie_id: int) -> Movie | None:
        j = self._get(f"/movie/{movie_id}", append_to_response="release_dates,credits,watch/providers", language="en-US")
        return Movie.from_tmdb(j) if j and j.get("id") else None

    def person(self, name: str) -> dict | None:
        data = self._get("/search/person", 86400, query=name, include_adult="false")
        res = (data or {}).get("results", [])
        want = name.lower().strip()
        exact = [p for p in res if (p.get("name") or "").lower() == want]
        if exact:
            return max(exact, key=lambda p: p.get("popularity") or 0)
        close = [p for p in res if difflib.SequenceMatcher(None, want, (p.get("name") or "").lower()).ratio() >= 0.85]
        return max(close, key=lambda p: p.get("popularity") or 0) if close else None

    def person_details(self, person_id: int) -> dict:
        return self._get(f"/person/{person_id}", 86400, language="en-US") or {}

    def credits(self, person_id: int) -> dict:
        return self._get(f"/person/{person_id}/movie_credits", 86400, language="en-US") or {}

    def discover(self, start: date, end: date, release_type: str, sort: str = "popularity.desc") -> list[dict]:
        data = self._get("/discover/movie", 21600, region="US", language="en-US", sort_by=sort,
                         with_release_type=release_type, include_adult="false",
                         **{"release_date.gte": start.isoformat(), "release_date.lte": end.isoformat()})
        return (data or {}).get("results", [])

    def now_playing(self) -> list[dict]:
        return (self._get("/movie/now_playing", 21600, region="US", language="en-US") or {}).get("results", [])


class Omdb:
    def __init__(self, key: str, http: _Http | None = None):
        self.key = key
        self.http = http or _Http()

    def ratings(self, imdb_id: str) -> dict:
        """{'rt': 91, 'imdb': 7.8, 'meta': 78}, whichever OMDb has."""
        if not (self.key and imdb_id):
            return {}
        j = self.http.get(f"{OMDB}?{urllib.parse.urlencode({'apikey': self.key, 'i': imdb_id})}", 86400) or {}
        out: dict = {}
        for r in j.get("Ratings") or []:
            v = r.get("Value", "")
            if r.get("Source") == "Rotten Tomatoes" and v.endswith("%"):
                out["rt"] = int(v[:-1])
            elif r.get("Source") == "Metacritic" and "/" in v:
                out["meta"] = int(v.split("/")[0])
            elif r.get("Source") == "Internet Movie Database" and "/" in v:
                out["imdb"] = float(v.split("/")[0])
        return out


# ── Showtimes (API Cinéma) ─────────────────────────────────────────────────


@dataclass
class Theater:
    id: str
    name: str
    lat: float
    lon: float
    km: float = 0.0
    city: str = ""

    @property
    def short(self) -> str:
        """'Cinemark Example Springfield 16 and XD' → 'Example 16'."""
        return short_name(self.name, self.city)


def short_name(name: str, city: str = "") -> str:
    n = re.sub(r"\b(?:and XD|XD|ScreenX|4DX|IMAX|RPX|D-BOX|Dolby|and|&|,)\b", " ", name)
    n = n.replace("Marq*E", "Marq E").replace("*", "")
    chain = re.match(r"^(Cinemark|Regal(?: Edwards)?|AMC(?: DINE-IN)?|Studio Movie Grill|Alamo Drafthouse)\s+", n.strip())
    n = n.strip()[chain.end():] if chain else n.strip()
    n = re.sub(r"\bUSA\b", " ", n)
    if city:
        n = re.sub(rf"\b{re.escape(city)}\b", " ", n)
    n = re.sub(r"\s+", " ", n).strip(" ,&")
    if chain and (not n or n.isdigit() or len(n) <= 3):
        n = f"{chain.group(1).split()[0]} {n}".strip()
    return n or name


@dataclass
class Showing:
    theater_id: str
    theater: str
    starts: datetime            # local, naive
    fmt: str                    # "2D" | "3D" | "XD" | "IMAX" ...
    title: str
    tmdb_id: int | None
    booking: str = ""
    spanish: bool = False
    city: str = ""
    poster: str = ""

    @classmethod
    def from_api(cls, s: dict) -> "Showing | None":
        try:
            starts = datetime.fromisoformat(s["startsAt"])
        except (KeyError, ValueError):
            return None
        mv = s.get("movie") or {}
        cin = s.get("cinema") or {}
        title = mv.get("title") or ""
        return cls(s.get("cinemaId") or cin.get("id") or "", cin.get("name") or "", starts.replace(tzinfo=None),
                   (s.get("format") or "2D").upper(), title, mv.get("tmdbId"),
                   s.get("bookingUrl") or s.get("bookingLink") or "",
                   bool(re.search(r"(?i)espa[nñ]ol|spanish", title)) or (s.get("audioLanguage") == "es"),
                   cin.get("city") or "", mv.get("posterUrl") or "")


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def cover_points(center: tuple[float, float], radius_km: float, cap_km: float = _FREE_RADIUS_KM):
    """Query centres whose cap_km circles cover radius_km around center."""
    if radius_km <= cap_km:
        return [center]
    off = radius_km - cap_km * 0.55
    lat, lon = center
    dlat = off / 111.0
    dlon = off / (111.0 * math.cos(math.radians(lat)))
    pts = [center]
    for k in range(6):
        a = k * math.pi / 3
        pts.append((round(lat + dlat * math.sin(a), 5), round(lon + dlon * math.cos(a), 5)))
    return pts


class QuotaLow(Exception):
    pass


class Cinemas:
    """API Cinéma with a weekly budget. Every fetched (theater, day) is kept
    on disk, so a restart doesn't spend the week's requests again."""

    def __init__(self, key: str, state_dir: Path, home: tuple[float, float], radius_km: float,
                 fetch=None, reserve: int = 10):
        self.key = key
        self.dir = state_dir
        self.home = home
        self.radius_km = radius_km
        self.reserve = reserve
        self.http = _Http(timeout=8, fetch=fetch)
        self.remaining: int | None = None
        self._lock = threading.Lock()

    def _call(self, path: str, **params):
        if self.remaining is not None and self.remaining <= self.reserve:
            raise QuotaLow(self.remaining)
        url = f"{CINEMA}{path}?{urllib.parse.urlencode(params)}"
        data = self.http.get(url, 0, {"Authorization": f"Bearer {self.key}"})
        rem = self.http.last_headers.get("x-weekly-quota-remaining")
        if rem and rem.isdigit():
            self.remaining = int(rem)
        return data

    def _paged(self, path: str, max_pages: int = 8, **params) -> list[dict]:
        out, cursor = [], None
        for _ in range(max_pages):
            data = self._call(path, **params, **({"cursor": cursor} if cursor else {}))
            if not data:
                break
            out += data.get("data", [])
            cursor = (data.get("meta") or {}).get("nextCursor")
            if not cursor:
                break
        return out

    def _file(self, name: str) -> Path:
        return self.dir / name

    def _read(self, name: str):
        try:
            return json.loads(self._file(name).read_text())
        except (OSError, ValueError):
            return None

    def _write(self, name: str, data) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._file(name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self._file(name))

    def theaters(self) -> list[Theater]:
        """Theaters within the radius, nearest first; refreshed monthly."""
        cached = self._read("theaters.json")
        if cached and time.time() - cached.get("at", 0) < 30 * 86400 and cached.get("radius_km") == self.radius_km:
            return [Theater(**t) for t in cached["theaters"]]
        found: dict[str, Theater] = {}
        try:
            for lat, lon in cover_points(self.home, self.radius_km):
                for c in self._paged("/cinemas", 3, country="US", near=f"{lat},{lon}",
                                     radius_km=int(min(self.radius_km, _FREE_RADIUS_KM)), limit=50):
                    if c.get("lat") is None or c.get("active") is False:
                        continue
                    km = _haversine_km(self.home, (c["lat"], c["lng"]))
                    if km <= self.radius_km:
                        found[c["id"]] = Theater(c["id"], c.get("name") or "", c["lat"], c["lng"], round(km, 2),
                                                 c.get("city") or "")
        except QuotaLow:
            pass
        if not found:
            return [Theater(**t) for t in (cached or {}).get("theaters", [])]
        out = sorted(found.values(), key=lambda t: t.km)
        self._write("theaters.json", {"at": time.time(), "radius_km": self.radius_km,
                                      "theaters": [t.__dict__ for t in out]})
        return out

    def showings(self, theater_id: str, day: date, today: date) -> list[Showing] | None:
        """Every showing at a theater on a day (cached: today's for 6 h,
        later days for a day); None when it couldn't be fetched."""
        name = f"st_{theater_id}_{day.isoformat()}.json"
        cached = self._read(name)
        ttl = 6 * 3600 if day == today else 86400
        if cached and time.time() - cached.get("at", 0) < ttl:
            return [s for s in map(_showing_from_cache, cached["showings"]) if s]
        try:
            rows = self._paged(f"/cinemas/{urllib.parse.quote(theater_id)}/showtimes",
                               date=day.isoformat(), include="movie,cinema", limit=50)
        except QuotaLow:
            rows = None
        if rows is None or (not rows and self.http.last_headers.get("x-weekly-quota-remaining") is None):
            return [s for s in map(_showing_from_cache, cached["showings"]) if s] if cached else None
        shows = [s for s in map(Showing.from_api, rows) if s]
        self._write(name, {"at": time.time(), "showings": [_showing_to_cache(s) for s in shows]})
        self._prune(today)
        return shows

    def movie_showings(self, tmdb_id: int, day: date) -> list[Showing] | None:
        """A movie's showings on a day at every theater in the radius."""
        name = f"mv_{tmdb_id}_{day.isoformat()}.json"
        cached = self._read(name)
        if cached and time.time() - cached.get("at", 0) < 2 * 3600:
            return [s for s in map(_showing_from_cache, cached["showings"]) if s]
        theaters = self.theaters()
        ids = {t.id for t in theaters}
        # One query per city the radius touches (usually one or two), not
        # one per circle: the week's budget is 100.
        cities = list(dict.fromkeys(t.city for t in theaters if t.city))
        rows: list[dict] = []
        try:
            for city in cities or [None]:
                where = {"city": city} if city else {"near": f"{self.home[0]},{self.home[1]}",
                                                     "radius_km": int(min(self.radius_km, _FREE_RADIUS_KM))}
                rows += self._paged("/showtimes", 2, country="US", tmdb_id=tmdb_id, **where,
                                    date=day.isoformat(), include="movie,cinema", limit=50)
        except QuotaLow:
            if not rows:
                return [s for s in map(_showing_from_cache, cached["showings"]) if s] if cached else None
        seen, shows = set(), []
        for s in map(Showing.from_api, rows):
            if s and s.theater_id in ids and (s.theater_id, s.starts, s.fmt) not in seen:
                seen.add((s.theater_id, s.starts, s.fmt))
                shows.append(s)
        self._write(name, {"at": time.time(), "showings": [_showing_to_cache(s) for s in shows]})
        return shows

    def _prune(self, today: date) -> None:
        for p in self.dir.glob("*_*.json"):
            d = _date(p.stem.rsplit("_", 1)[-1])
            if d and d < today - timedelta(days=1):
                p.unlink(missing_ok=True)


def _showing_to_cache(s: Showing) -> dict:
    d = dict(s.__dict__)
    d["starts"] = s.starts.isoformat()
    return d


def _showing_from_cache(d: dict) -> Showing | None:
    try:
        return Showing(**{**d, "starts": datetime.fromisoformat(d["starts"])})
    except (KeyError, TypeError, ValueError):
        return None


# ── Phrasing (pure) ────────────────────────────────────────────────────────


def _clock(t: datetime) -> str:
    s = t.strftime("%-I:%M").replace(":00", "")
    return f"{s} in the morning" if t.hour < 12 else s


def _times(shows: list[Showing], limit: int = 4) -> str:
    """'4:10, 7 in XD, and 9:45'."""
    parts = [f"{_clock(s.starts)}{' in ' + s.fmt if s.fmt not in ('2D', '') else ''}"
             f"{' in Spanish' if s.spanish else ''}" for s in shows[:limit]]
    more = len(shows) - limit
    if more > 0:
        parts.append(f"{more} more")
    return _join(parts)


def _when_word(day: date, today: date, word: str | None) -> str:
    if word and "tonight" in word and day == today:
        return "tonight"
    if word and "night" in word:
        return f"{spoken_day(day, today)} night"
    return spoken_day(day, today)


def resolve_day(word: str | None, now: datetime) -> tuple[date, datetime | None]:
    """The day a spoken word means, and the earliest start worth listing."""
    today = now.date()
    w = (word or "").lower().replace("on ", "").replace("this ", "").strip()
    after = None
    if not w or w in ("today", "now", "right now", "later"):
        return today, now
    if w.startswith("tonight") or w == "evening":
        return today, max(now, now.replace(hour=17, minute=0, second=0, microsecond=0))
    if w == "afternoon":
        return today, max(now, now.replace(hour=12, minute=0, second=0, microsecond=0))
    if w.startswith("tomorrow"):
        d = today + timedelta(days=1)
    elif w == "weekend":
        d = today + timedelta(days=(5 - today.weekday()) % 7)
    else:
        names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        base = w.replace("next ", "").split()[0]
        if base not in names:
            return today, now
        d = today + timedelta(days=(names.index(base) - today.weekday()) % 7 or (7 if "next" in w else 0))
    if "night" in w or "evening" in w:
        after = datetime.combine(d, datetime.min.time()).replace(hour=17)
    return d, after


def _matches(s: Showing, movie: Movie) -> bool:
    if s.tmdb_id and s.tmdb_id == movie.id:
        return True
    return _key(s.title) == _key(movie.title)


def phrase_playing(theater: str, shows: list[Showing], when: str) -> str:
    if not shows:
        return f"I don't see anything else playing at {theater} {when}."
    by: dict[str, list[Showing]] = {}
    names: dict[str, str] = {}
    for s in sorted(shows, key=lambda s: s.starts):
        k = _key(s.title)
        names.setdefault(k, re.sub(r"^(?:\[En Espanol\]\s*|Disney's\s+)", "", s.title))
        by.setdefault(k, []).append(s)
    keys = sorted(by, key=lambda t: (-len(by[t]), by[t][0].starts))
    by = {names[k]: by[k] for k in keys}
    titles = list(by)
    if len(titles) <= 4:
        bits = [f"{t} at {_times(by[t], 3)}" for t in titles]
        return f"{_cap(when)} at {theater}: " + "; ".join(bits) + "."
    rest = len(titles) - 6
    head = f"{', '.join(titles[:6])}, and {rest} more" if rest > 0 else _join(titles)
    return (f"{len(titles)} movies are playing at {theater} {when}, including {head}. "
            "Ask about one for its times.")


def phrase_showtimes(movie: Movie, theater: str, shows: list[Showing], when: str) -> str:
    return f"{movie.title} is at {_times(shows)} {when} at {theater}."


def phrase_elsewhere(movie: Movie, theater: str, others: list[Showing], when: str) -> str:
    by: dict[str, list[Showing]] = {}
    for s in sorted(others, key=lambda s: s.starts):
        by.setdefault(short_name(s.theater, s.city), []).append(s)
    names = list(by)[:2]
    bits = [f"{n} has it at {_times(by[n], 3)}" for n in names]
    return f"{movie.title} isn't at {theater} {when}, but " + ", and ".join(bits) + "."


def phrase_not_playing(movie: Movie, when: str, today: date, theater: str | None) -> str:
    if movie.theatrical and movie.theatrical > today:
        return f"{movie.title} opens in theaters {spoken_day(movie.theatrical, today)}."
    where = f"at {theater}" if theater else "nearby"
    if movie.digital and movie.digital <= today:
        return f"I don't see {movie.title} playing {where} {when}. It's out on digital now."
    return f"I don't see {movie.title} playing {where} {when}."


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _money(x: float) -> str:
    return f"${x:,.2f}".replace(".00", "")


def ticket_price(prices: dict, starts: datetime, fmt: str) -> tuple[float, str] | None:
    """(price, why) for an adult ticket to a showing: Tuesday's all-day
    price, else the before-4 price, else the evening one; plus the format's
    upcharge (Cinemark adds it on Tuesdays too)."""
    adult = prices.get("adult")
    if not adult:
        return None
    cut = prices.get("matinee_before", "16:00")
    h, m = (int(x) for x in str(cut).split(":"))
    if prices.get("tuesday") and starts.weekday() == 1:
        base, why = prices["tuesday"], "Tuesday price"
    elif prices.get("matinee") and (starts.hour, starts.minute) < (h, m):
        base, why = prices["matinee"], f"before {_clock(starts.replace(hour=h, minute=m))}"
    else:
        base, why = adult, ""
    extra = (prices.get("premium") or {}).get(fmt, 0) if fmt not in ("2D", "") else 0
    return base + extra, why


def phrase_price(theater: str, prices: dict | None, show: Showing | None = None,
                 day: date | None = None, today: date | None = None, skip: set | None = None) -> str:
    if not prices or not prices.get("adult"):
        return (f"I don't have ticket prices for {theater} yet. They go in the movies prices "
                "list in Antigua's settings.")
    about = "about " if prices.get("estimated") else ""
    premium = {k: v for k, v in (prices.get("premium") or {}).items() if v and k.upper() not in (skip or set())}
    if show is not None:
        price, why = ticket_price(prices, show.starts, show.fmt)
        fmt = f" in {show.fmt}" if show.fmt not in ("2D", "") else ""
        tail = f", the {why}" if why else ""
        return f"An adult ticket for the {_clock(show.starts)}{fmt} at {theater} is typically {about}{_money(price)}{tail}."
    bits = [f"An adult ticket at {theater} is typically {about}{_money(prices['adult'])} in the evening"]
    if prices.get("matinee"):
        bits.append(f"{_money(prices['matinee'])} before {_clock(datetime(2000, 1, 1, *map(int, str(prices.get('matinee_before', '16:00')).split(':'))))}")
    line = ", ".join(bits) + "."
    if premium:
        line += " " + _cap(_join([f"{k} adds {_money(v)}" for k, v in premium.items()])) + "."
    if prices.get("tuesday"):
        if day and day.weekday() == 1:
            when = spoken_day(day, today or day)
            line += f" {_cap(when)} is a Discount Tuesday: {_money(prices['tuesday'])} all day."
        else:
            line += f" It's {_money(prices['tuesday'])} all day on Tuesdays."
    if prices.get("child"):
        line += f" Kids are {_money(prices['child'])}."
    return line


def phrase_review(movie: Movie, r: dict, today: date) -> str:
    if movie.theatrical and movie.theatrical > today and not r:
        return f"{movie.title} isn't out yet, so there are no reviews."
    critic = r.get("rt") if r.get("rt") is not None else r.get("meta")
    if critic is not None:
        verdict = ("Critics love it" if critic >= 85 else "Reviews are good" if critic >= 70
                   else "Reviews are mixed" if critic >= 50 else "Critics didn't like it")
    else:
        crowd = r.get("imdb") if r.get("imdb") is not None else (movie.vote if movie.votes >= 50 else None)
        if crowd is None:
            return f"There aren't enough reviews of {movie.title} yet."
        verdict = ("Audiences love it" if crowd >= 8 else "Audiences like it" if crowd >= 6.8
                   else "Audiences are mixed on it" if crowd >= 5.5 else "Audiences didn't like it")
    bits = []
    if r.get("rt") is not None:
        bits.append(f"{r['rt']}% on Rotten Tomatoes")
    if r.get("meta") is not None:
        bits.append(f"{r['meta']} on Metacritic")
    if r.get("imdb") is not None:
        bits.append(f"audiences give it {r['imdb']} on IMDb")
    elif not bits and movie.votes >= 50:
        bits.append(f"audiences give it {movie.vote:.1f} out of 10 on TMDB")
    return f"{verdict}: {_join(bits)}." if bits else f"{verdict}."


def phrase_release(movie: Movie, today: date, channel: str | None) -> str:
    ch = (channel or "").lower()
    t, d = movie.theatrical, movie.digital
    if ch in ("digital", "streaming", "home", "rent", "vod", "video on demand") or ch and ch not in (
            "theater", "theaters", "the theater", "the theaters", "dvd", "blu-ray", "bluray", "disc"):
        return _digital_line(movie, today, ch)
    if ch in ("dvd", "blu-ray", "bluray", "disc"):
        p = movie.physical
        if p is None:
            return f"There's no disc date for {movie.title} yet."
        return f"{movie.title} {'came' if p <= today else 'comes'} out on disc {spoken_day(p, today)}."
    if t is None:
        return f"There's no release date for {movie.title} yet."
    if t > today:
        return f"{movie.title} comes out in theaters {spoken_day(t, today)}."
    line = f"{movie.title} came out in theaters {spoken_day(t, today)}."
    if d and d <= today:
        line += f" It's been on digital since {spoken_day(d, today)}."
    elif d:
        line += f" It comes out on digital {spoken_day(d, today)}."
    return line


def _digital_line(movie: Movie, today: date, ch: str = "") -> str:
    d = movie.digital
    named = ch and ch not in ("digital", "streaming", "home", "rent", "vod", "video on demand")
    if movie.stream:
        on = [s for s in movie.stream if named and ch.split()[0] in s.lower()] or movie.stream
        if named and not [s for s in movie.stream if ch.split()[0] in s.lower()]:
            return f"{movie.title} isn't on {ch.title()}; it's streaming on {_join(movie.stream[:2])}."
        since = f" It's been on digital since {spoken_day(d, today)}." if d and d <= today and not named else ""
        return f"{movie.title} is streaming on {_join(on[:2])}.{since}"
    if named:
        if d and d <= today:
            return f"{movie.title} isn't on {ch.title()}. {_rent_line(movie) or 'It is out on digital.'}"
        return f"{movie.title} isn't streaming anywhere yet." + (
            f" It comes out on digital {spoken_day(d, today)}." if d else "")
    if d is None:
        if movie.theatrical and movie.theatrical > today:
            return f"{movie.title} hasn't come out yet. It opens in theaters {spoken_day(movie.theatrical, today)}."
        return f"There's no digital date for {movie.title} yet."
    if d > today:
        return f"{movie.title} comes out on digital {spoken_day(d, today)}."
    return f"{movie.title} has been on digital since {spoken_day(d, today)}. {_rent_line(movie)}".strip()


def _rent_line(movie: Movie) -> str:
    if movie.rent:
        return f"You can rent it on {_join(movie.rent[:3])}."
    if movie.buy:
        return f"You can buy it on {_join(movie.buy[:3])}."
    return ""


def phrase_stream(movie: Movie, today: date) -> str:
    if movie.stream:
        line = f"{movie.title} is streaming on {_join(movie.stream[:3])}."
        return line
    rent = _rent_line(movie)
    if rent:
        return f"{movie.title} isn't on a streaming service, but {rent[0].lower()}{rent[1:]}"
    if movie.theatrical and movie.theatrical <= today and not (movie.digital and movie.digital <= today):
        tail = f" It comes out on digital {spoken_day(movie.digital, today)}." if movie.digital else ""
        return f"{movie.title} is only in theaters right now.{tail}"
    return _digital_line(movie, today)


def phrase_cast(movie: Movie) -> str:
    if not movie.cast:
        return f"I don't have the cast for {movie.title}."
    names = [n for n, _ in movie.cast[:4]]
    d = f" It's directed by {_join(movie.directors[:2])}." if movie.directors else ""
    return f"{movie.title} stars {_join(names)}.{d}"


def phrase_role(movie: Movie, role: str) -> str:
    want = role.lower().strip()
    for name, character in movie.cast:
        parts = re.split(r"\s*/\s*|\s+\(|,\s*", character.lower())
        if want and (want in character.lower() or any(p and p.split()[0] == want.split()[0] for p in parts)):
            return f"{name} plays {character.split(' / ')[0]} in {movie.title}."
    return f"I don't see {role} in the cast of {movie.title}."


def phrase_director(movie: Movie) -> str:
    if not movie.directors:
        return f"I don't know who directed {movie.title}."
    return f"{movie.title} was directed by {_join(movie.directors[:2])}."


def _length(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} minutes"
    hrs = f"{h} hour{'s' if h != 1 else ''}"
    return f"{hrs} and {m} minutes" if m else hrs


def phrase_runtime(movie: Movie) -> str:
    if not movie.runtime:
        return f"I don't have a running time for {movie.title} yet."
    rated = f", rated {movie.certification}" if movie.certification else ""
    return f"{movie.title} is {_length(movie.runtime)} long{rated}."


def phrase_rated(movie: Movie) -> str:
    if not movie.certification:
        return f"{movie.title} doesn't have a rating yet."
    return f"{movie.title} is rated {movie.certification}."


def phrase_person(name: str, credits: dict, today: date, directing: bool = False) -> str:
    cast = credits.get("cast", []) if not directing else []
    crew = [c for c in credits.get("crew", []) if c.get("job") == "Director"]
    items = cast if cast and not directing else crew
    if not items:
        return f"I don't have any movies for {name}."
    dated = [(c, _date(c.get("release_date"))) for c in items]
    upcoming = sorted([(c, d) for c, d in dated if d and d > today], key=lambda x: x[1])
    past = sorted([(c, d) for c, d in dated if d and d <= today and (c.get("vote_count") or 0) >= 30],
                  key=lambda x: -(x[0].get("popularity") or 0))
    seen, best = set(), []
    for c, d in past:
        if c["title"] not in seen and not c.get("character", "").lower().startswith("self"):
            seen.add(c["title"])
            best.append(f"{c['title']} ({d.year})")
        if len(best) == 4:
            break
    verb = "directed" if items is crew else "has been in"
    line = f"{name} {verb} {_join(best)}." if best else ""
    if upcoming:
        c, d = upcoming[0]
        line += f" Next is {c['title']}, {spoken_day(d, today)}."
    return line.strip() or f"I don't have any movies for {name}."


def window_dates(win: str | None, today: date) -> tuple[date, date, str]:
    w = (win or "").lower()
    if w in ("this weekend", "this friday", "friday"):
        fri = today + timedelta(days=(4 - today.weekday()) % 7)
        return fri, fri + timedelta(days=2), "this weekend" if "weekend" in w else "Friday"
    if w == "next weekend":
        fri = today + timedelta(days=(4 - today.weekday()) % 7 + 7)
        return fri, fri + timedelta(days=2), "next weekend"
    if w == "today":
        return today, today, "today"
    if w == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1), "tomorrow"
    if w == "next week":
        mon = today + timedelta(days=7 - today.weekday())
        return mon, mon + timedelta(days=6), "next week"
    if w == "this month":
        end = (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return today, end, "this month"
    if w == "next month":
        first = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return first, end, f"in {first.strftime('%B')}"
    m = re.match(r"in (\w+)", w)
    if m:
        months = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
                  "october", "november", "december"]
        if m.group(1) in months:
            n = months.index(m.group(1)) + 1
            y = today.year + (1 if n < today.month else 0)
            first = date(y, n, 1)
            end = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            return max(first, today), end, f"in {first.strftime('%B')}"
    if w == "this week":
        return today, today + timedelta(days=6), "this week"
    return today, today + timedelta(days=13), "in the next two weeks"


def phrase_upcoming(items: list[tuple[str, date]], label: str, today: date, digital: bool = False) -> str:
    """`items`: (title, its US theatrical or digital date), most popular first."""
    rows = [({"title": t}, d) for t, d in items][:5]
    if not rows:
        return f"I don't see any big {'digital' if digital else 'theater'} releases {label}."
    by_day = {}
    for r, d in sorted(rows, key=lambda x: x[1]):
        by_day.setdefault(d, []).append(r["title"])
    bits = [f"{_join(ts)} {spoken_day(d, today)}" for d, ts in by_day.items()]
    where = "on digital" if digital else "in theaters"
    return f"Coming {where} {label}: {'; '.join(bits)}."


def phrase_now_playing(items: list[dict]) -> str:
    titles = [r["title"] for r in sorted(items, key=lambda r: -(r.get("popularity") or 0))[:6]]
    if not titles:
        return "I couldn't get what's in theaters right now."
    return f"The big movies in theaters right now are {_join(titles)}."


# ── Watchlist ──────────────────────────────────────────────────────────────


class Watchlist:
    """Movies the household is waiting for, and the news queued about them:
    a digital date announced, out on digital, streaming somewhere, opening."""

    def __init__(self, path: Path | None = None):
        self.path = path or settings.MOVIES_WATCHLIST_PATH
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {"movies": {}, "notices": []}

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        tmp.replace(self.path)

    def movies(self) -> dict[str, dict]:
        with self._lock:
            return self._load()["movies"]

    def names(self) -> list[str]:
        return [v["title"] for v in self.movies().values()]

    def add(self, movie: Movie, today: date) -> bool:
        with self._lock:
            d = self._load()
            if str(movie.id) in d["movies"]:
                return False
            d["movies"][str(movie.id)] = {"title": movie.title, "since": today.isoformat(),
                                         "seen": _movie_facts(movie, today)}
            self._save(d)
            return True

    def remove(self, title_or_id) -> str | None:
        with self._lock:
            d = self._load()
            k = str(title_or_id)
            if k not in d["movies"]:
                want = _key(k)
                k = next((i for i, v in d["movies"].items() if _key(v["title"]) == want), None)
            if k is None:
                return None
            title = d["movies"].pop(k)["title"]
            d["notices"] = [n for n in d["notices"] if n.get("movie") != k]
            self._save(d)
            return title

    def check(self, tmdb: Tmdb, today: date) -> list[str]:
        queued = []
        for mid, entry in self.movies().items():
            movie = tmdb.movie(int(mid))
            if movie is None:
                continue
            for key, text, until in _movie_news(movie, entry.get("seen", []), today):
                with self._lock:
                    d = self._load()
                    e = d["movies"].get(mid)
                    if e is None or key in e.setdefault("seen", []):
                        continue
                    e["seen"].append(key)
                    d["notices"].append({"movie": mid, "key": key, "text": text, "until": until.isoformat()})
                    if key.startswith(("digital_out:", "stream:")):
                        e["done"] = True
                    self._save(d)
                queued.append(text)
        return queued

    def take(self, today: date) -> list[str]:
        with self._lock:
            d = self._load()
            live = [n for n in d["notices"] if (_date(n.get("until")) or today) >= today]
            d["notices"] = []
            # Out on digital and told: it leaves the list.
            d["movies"] = {k: v for k, v in d["movies"].items() if not v.get("done")}
            self._save(d)
            return [n["text"] for n in live]


def _movie_facts(movie: Movie, today: date) -> list[str]:
    keys = []
    if movie.digital:
        keys.append(f"digital:{movie.digital}")
        if movie.digital <= today:
            keys.append(f"digital_out:{movie.digital}")
    if movie.theatrical and movie.theatrical <= today:
        keys.append(f"opened:{movie.theatrical}")
    keys += [f"stream:{s}" for s in movie.stream]
    return keys


def _movie_news(movie: Movie, seen: list[str], today: date):
    out = []
    t, d = movie.theatrical, movie.digital
    if t and t == today and f"opened:{t}" not in seen:
        out.append((f"opened:{t}", f"{movie.title} opens in theaters today.", today))
    if d and d > today and f"digital:{d}" not in seen:
        out.append((f"digital:{d}", f"{movie.title} now has a digital date: {spoken_day(d, today)}.", d))
    if d and d <= today and f"digital_out:{d}" not in seen:
        rent = _rent_line(movie)
        out.append((f"digital_out:{d}", f"{movie.title} is out on digital{' today' if d == today else ''}. {rent}".strip(),
                    today + timedelta(days=3)))
    for s in movie.stream:
        if f"stream:{s}" not in seen:
            out.append((f"stream:{s}", f"{movie.title} is now streaming on {s}.", today + timedelta(days=7)))
            break
    return out


# ── The skill ──────────────────────────────────────────────────────────────


class Skill:
    """The clients plus the household's theater preferences."""

    def __init__(self, tmdb: Tmdb, omdb: Omdb, cinemas: Cinemas | None, watchlist: Watchlist,
                 preferred: list[str], prices: dict, formats: dict | None = None):
        self.tmdb, self.omdb, self.cinemas, self.watchlist = tmdb, omdb, cinemas, watchlist
        self.preferred_names = preferred
        self.prices = prices
        formats = formats or {}
        self.prefer = [f.upper() for f in formats.get("prefer", ["XD", "2D"])]
        self.last_view: tuple[str, dict] | None = None   # what "show me" puts up
        self.skip = {f.upper() for f in formats.get("skip", [])}

    def keep(self, shows: list[Showing]) -> list[Showing]:
        """Without the formats the household never picks (3D)."""
        return [s for s in shows if s.fmt not in self.skip]

    def preferred_show(self, shows: list[Showing]) -> Showing | None:
        """The first showing in the favourite format, else the first."""
        for f in self.prefer:
            hit = next((s for s in shows if s.fmt == f), None)
            if hit:
                return hit
        return shows[0] if shows else None

    def theater(self, spoken: str | None) -> Theater | None:
        """The theater a spoken name means; the preferred one for none."""
        if self.cinemas is None:
            return None
        theaters = self.cinemas.theaters()
        if not theaters:
            return None
        pref = [t for name in self.preferred_names for t in theaters if _theater_match(name, t)]
        if not spoken:
            return pref[0] if pref else theaters[0]
        hits = [t for t in theaters if _theater_match(spoken, t)]
        for t in pref:            # "the Cinemark" is ours when ours is a Cinemark
            if t in hits:
                return t
        return hits[0] if hits else None

    def price_table(self, theater: Theater | None) -> dict | None:
        if theater is None:
            return None
        for name, table in (self.prices or {}).items():
            if _theater_match(name, theater):
                return table
        return None


_TH_STOP = {"the", "and", "xd", "cinema", "cinemas", "theater", "theatre", "movies", "houston", "screenx",
            "imax", "rpx", "4dx", "usa", "&"}


def _theater_match(spoken: str, t: Theater) -> bool:
    words = {w for w in re.findall(r"[a-z0-9*]+", spoken.lower().replace("marq*e", "marqe")) if w not in _TH_STOP}
    name = {w for w in re.findall(r"[a-z0-9*]+", t.name.lower().replace("marq*e", "marqe")) if w not in _TH_STOP}
    return bool(words) and words <= name


def load(env: dict, home: tuple[float, float]) -> Skill | None:
    """The skill from the media env file's keys, or None without TMDB."""
    token = env.get("TMDB_READ_TOKEN") or env.get("TMDB_API_KEY")
    if not token:
        return None
    cfg = settings.MOVIES or {}
    radius_km = float(cfg.get("radius_mi", 10)) * KM_PER_MI
    cinemas = Cinemas(env["API_CINEMA_KEY"], settings.DATA_DIR / "movies", home, radius_km) \
        if env.get("API_CINEMA_KEY") else None
    return Skill(Tmdb(token), Omdb(env.get("OMDB_API_KEY", "")), cinemas, Watchlist(),
                 list(cfg.get("preferred_theaters") or []), dict(cfg.get("prices") or {}),
                 dict(cfg.get("formats") or {}))


def answer(req: MovieRequest, skill: Skill, movie: Movie | None, now: datetime) -> str | None:
    """Reply for `req` (movie already resolved when the request names one);
    None when this skill can't answer (the caller falls back)."""
    today = now.date()
    k = req.kind
    if k in ("playing", "price") or (k == "showtimes" and movie is not None):
        if skill.cinemas is None:
            return "I don't have a showtimes service set up."
    if k == "playing":
        th = skill.theater(req.theater)
        if th is None:
            return f"I don't know a theater called {req.theater} nearby." if req.theater else \
                "I couldn't find any theaters nearby."
        day, after = resolve_day(req.day, now)
        shows = skill.cinemas.showings(th.id, day, today)
        if shows is None:
            return f"I couldn't get the showtimes for {th.short} right now."
        shows = skill.keep([s for s in shows if after is None or s.starts >= after])
        skill.last_view = ("showtimes", {"theater": th, "day": day})
        return phrase_playing(th.short, shows, _when_word(day, today, req.day))
    if k == "price":
        th = skill.theater(req.theater)
        name = th.short if th else (req.theater or "the theater")
        show = None
        day, after = resolve_day(req.day, now)
        if movie is not None and th is not None:
            todays = skill.keep([s for s in skill.cinemas.showings(th.id, day, today) or []
                                 if _matches(s, movie) and (after is None or s.starts >= after)])
            show = skill.preferred_show(todays)
        return phrase_price(name, skill.price_table(th), show, day, today, skill.skip)
    if k in ("upcoming", "digital_new"):
        start, end, label = window_dates(req.window, today)
        digital = k == "digital_new"
        found, movies_found = [], []
        for r in skill.tmdb.discover(start, end, "4" if digital else "2|3")[:12]:
            first = _date(r.get("release_date"))
            if (r.get("popularity") or 0) < 3 or (not digital and first and first.year < today.year - 1):
                continue                    # a re-release, or nobody's waiting for it
            m = skill.tmdb.movie(r["id"])
            d = (m.digital if digital else m.theatrical) if m else None
            if d and start <= d <= end:
                found.append((m.title, d))
                movies_found.append((m, d))
            if len(found) == 5:
                break
        skill.last_view = ("coming_soon", {"label": label, "digital": digital, "found": movies_found})
        return phrase_upcoming(found, label, today, digital=digital)
    if k == "now_playing":
        return phrase_now_playing(skill.tmdb.now_playing())
    if k == "person":
        p = skill.tmdb.person(req.person or "")
        if p is None:
            return None
        directing = bool(re.search(r"\bdirect", req.kind + " " + (req.role or ""))) or \
            (p.get("known_for_department") == "Directing")
        skill.last_view = ("person", {"person": p, "directing": directing})
        return phrase_person(p["name"], skill.tmdb.credits(p["id"]), today, directing)
    if movie is None:
        return None
    skill.last_view = ("movie", {"movie": movie})
    if k == "showtimes":
        th = None if req.nearby else skill.theater(req.theater)
        day, after = resolve_day(req.day, now)
        when = _when_word(day, today, req.day)
        if th is not None:
            shows = skill.cinemas.showings(th.id, day, today)
            allday = skill.keep([s for s in shows or [] if _matches(s, movie)])
            mine = [s for s in allday if after is None or s.starts >= after]
            if mine:
                return phrase_showtimes(movie, th.short, mine, when)
            if allday and day == today:
                nxt = skill.keep([s for s in skill.cinemas.showings(th.id, today + timedelta(days=1), today) or []
                                  if _matches(s, movie)])
                tail = f" Tomorrow it's at {_times(nxt, 3)}." if nxt else ""
                return f"The last {movie.title} at {th.short} today was {_clock(allday[-1].starts)}.{tail}"
        others = skill.keep([s for s in skill.cinemas.movie_showings(movie.id, day) or []
                             if (th is None or s.theater_id != th.id) and (after is None or s.starts >= after)])
        if others:
            if th is None:
                by: dict[str, list[Showing]] = {}
                for s in sorted(others, key=lambda s: s.starts):
                    by.setdefault(short_name(s.theater, s.city), []).append(s)
                bits = [f"{n} at {_times(v, 3)}" for n, v in list(by.items())[:3]]
                return f"{movie.title} {when}: " + "; ".join(bits) + "."
            return phrase_elsewhere(movie, th.short, others, when)
        return phrase_not_playing(movie, when, today, th.short if th else None)
    if k == "review":
        return phrase_review(movie, skill.omdb.ratings(movie.imdb_id), today)
    if k == "release":
        return phrase_release(movie, today, req.channel)
    if k == "stream":
        if req.channel and req.channel not in ("theater", "theaters", "digital", "streaming"):
            return _digital_line(movie, today, req.channel)
        return phrase_stream(movie, today)
    if k == "cast":
        return phrase_cast(movie)
    if k == "role":
        return phrase_role(movie, req.role or "")
    if k == "director":
        return phrase_director(movie)
    if k == "runtime":
        return phrase_runtime(movie)
    if k == "rated":
        return phrase_rated(movie)
    if k == "follow":
        if movie.digital and movie.digital <= today and movie.stream:
            return f"{movie.title} is already streaming on {_join(movie.stream[:2])}."
        if not skill.watchlist.add(movie, today):
            return f"{movie.title} is already on your watchlist."
        if movie.digital and movie.digital > today:
            return (f"Okay, {movie.title} is on your watchlist. It comes out on digital "
                    f"{spoken_day(movie.digital, today)}, and I'll remind you that morning.")
        return f"Okay, {movie.title} is on your watchlist. I'll tell you in the morning when it's on digital."
    if k == "unfollow":
        title = skill.watchlist.remove(movie.id)
        return f"Okay, I took {title} off your watchlist." if title else f"{movie.title} wasn't on your watchlist."
    return None


class Checker:
    """Checks the watchlist a few times a day, and warms the preferred
    theater's showtimes for today and tomorrow overnight."""

    def __init__(self, skill: Skill, every_s: float = 6 * 3600):
        self.skill, self.every_s = skill, every_s
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="movies-check", daemon=True).start()

    def _run(self) -> None:
        self._stop.wait(90)
        while not self._stop.is_set():
            try:
                today = today_local()
                queued = self.skill.watchlist.check(self.skill.tmdb, today)
                if queued:
                    log.info("Movies: queued %s", queued)
                th = self.skill.theater(None)
                if th is not None:
                    for d in (today, today + timedelta(days=1)):
                        self.skill.cinemas.showings(th.id, d, today)
            except Exception:
                log.exception("Movies: check failed")
            self._stop.wait(self.every_s)


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(settings.WEATHER_HOME_TZ)).replace(tzinfo=None)


# ── The display's cards (PinedaView takeovers) ─────────────────────────


def _img(i: str, url: str, title: str = "") -> dict:
    return {"id": i, "url": url, "title": title, "source": "tmdb.org"}


def _states(shows: list[Showing], now: datetime) -> list[dict]:
    """Chip states; only today's next showing is lit."""
    out, lit = [], any(s.starts.date() != now.date() for s in shows[:1])
    for s in shows:
        label = _clock(s.starts).replace(" in the morning", "") + ("" if s.fmt in ("2D", "") else f" {s.fmt}")
        if s.starts < now:
            state = "past"
        elif not lit:
            state, lit = "next", True
        else:
            state = "upcoming"
        out.append({"time": label, "state": state})
    return out


def _price_line(prices: dict | None, day: date, skip: set, short: bool = False) -> str:
    if not prices or not prices.get("adult"):
        return ""
    about = "about " if prices.get("estimated") else ""
    if prices.get("tuesday") and day.weekday() == 1:
        base = f"Discount Tuesday {about}{_money(prices['tuesday'])}"
    else:
        base = f"{_cap(about) or ''}{_money(prices['adult'])}" if short else f"Typically {about}{_money(prices['adult'])}"
        if prices.get("matinee"):
            base += f", {_money(prices['matinee'])} before 4"
    extras = [f"{k} +{_money(v)}" for k, v in (prices.get("premium") or {}).items() if v and k.upper() not in skip]
    return " · ".join([base, *extras])


def movie_card(skill: Skill, movie: Movie, now: datetime) -> dict:
    today = now.date()
    r = skill.omdb.ratings(movie.imdb_id)
    scores = []
    if r.get("rt") is not None:
        scores.append({"value": f"{r['rt']}%", "label": "Rotten Tomatoes critics"})
    if r.get("imdb") is not None:
        scores.append({"value": f"{r['imdb']}", "label": "IMDb users, of 10"})
    if r.get("meta") is not None:
        scores.append({"value": f"{r['meta']}", "label": "Metacritic, of 100"})
    if not scores and movie.votes >= 50:
        scores.append({"value": f"{movie.vote:.1f}", "label": "TMDB users, of 10"})
    t, d = movie.theatrical, movie.digital
    facts = []
    if t:
        facts.append({"label": "In theaters", "value": (f"Since {spoken_day(t, today)}" if t <= today
                                                        else f"Opens {spoken_day(t, today)}"), "dim": False})
    facts.append({"label": "Digital", "value": (spoken_day(d, today) if d else "No date yet")
                  + (" — rent or buy" if d and d <= today and (movie.rent or movie.buy) else ""), "dim": d is None})
    facts.append({"label": "Streaming", "value": _join(movie.stream[:2]) if movie.stream else "Not yet",
                  "dim": not movie.stream})
    sub = [x for x in (movie.certification, _length(movie.runtime).replace(" and ", " ").replace("hours", "h")
                       .replace("hour", "h").replace("minutes", "min") if movie.runtime else "",
                       movie.genres[0] if movie.genres else "", str(movie.year or "")) if x]
    images = [_img("P", movie.poster, movie.title)] if movie.poster else []
    cast = []
    for i, ((name, role), photo) in enumerate(zip(movie.cast[:4], movie.cast_photos[:4] or [""] * 4)):
        cid = None
        if photo:
            cid = f"C{i}"
            images.append(_img(cid, photo, name))
        role = re.sub(r"\s*\((?:voice|uncredited)\)", "", role.split(" / ")[0]).strip()
        cast.append({"name": name, "role": role, "image": cid})
    card = {"kind": "movie", "title": movie.title, "subtitle": " · ".join(sub), "images": images[:8],
            "scores": scores[:3], "facts": facts, "cast": cast, "hint": "showtimes"}
    th = skill.theater(None) if skill.cinemas else None
    if th is not None and (not t or t <= today + timedelta(days=6)):
        for day in (today, today + timedelta(days=1)):
            shows = skill.keep([s for s in skill.cinemas.showings(th.id, day, today) or [] if _matches(s, movie)])
            if shows and (day != today or shows[-1].starts >= now):
                card["times_label"] = f"{th.short} {'today' if day == today else 'tomorrow'}"
                if day == today:
                    past = [s for s in shows if s.starts < now]
                    shows = past[-1:] + [s for s in shows if s.starts >= now]
                card["times"] = _states(shows, now)[:5]
                price = _price_line(skill.price_table(th), day, skill.skip, short=True)
                if price:
                    card["facts"].append({"label": "Tickets", "value": price, "dim": False})
                break
    if not card.get("times"):
        card["hint"] = "tell me when it's on digital" if not (d and d <= today) else "who's in it"
    return card


def showtimes_card(skill: Skill, theater: Theater, day: date, now: datetime) -> dict | None:
    today = now.date()
    shows = skill.keep(skill.cinemas.showings(theater.id, day, today) or [])
    if not shows:
        return None
    by: dict[str, list[Showing]] = {}
    names: dict[str, str] = {}
    for s in sorted(shows, key=lambda s: s.starts):
        k = _key(s.title)
        names.setdefault(k, re.sub(r"^(?:\[En Espanol\]\s*|Disney's\s+)", "", s.title))
        by.setdefault(k, []).append(s)
    if day == today:   # tonight: the ones still to come first, finished movies last
        order = sorted(by, key=lambda k: (all(s.starts < now for s in by[k]), -len(by[k])))
    else:
        order = sorted(by, key=lambda k: -len(by[k]))
    images, movies = [], []
    for i, k in enumerate(order[:3]):
        rows = by[k]
        if day == today:
            past = [s for s in rows if s.starts < now]
            rows = past[-1:] + [s for s in rows if s.starts >= now]
        fmts: dict[str, list[Showing]] = {}
        for s in rows:
            fmts.setdefault("STANDARD" if s.fmt in ("2D", "") else s.fmt, []).append(s)
        tid = next((s.tmdb_id for s in by[k] if s.tmdb_id), None)
        found = skill.tmdb.movie(tid) if tid else skill.tmdb.find(names[k])
        poster = (found.poster if found else "") or next((s.poster for s in by[k] if s.poster), "")
        mid = None
        if poster:
            mid = f"M{i}"
            images.append({"id": mid, "url": poster, "title": names[k], "source": "api-cinema.com"})
        meta = " · ".join(x for x in (found.certification if found else "",
                                      _length(found.runtime).replace(" and ", " ").replace("hours", "h")
                                      .replace("hour", "h").replace("minutes", "m") if found and found.runtime else "")
                        if x)
        movies.append({"title": names[k], "meta": meta, "image": mid,
                       "formats": [{"name": f, "times": _states(v, now)[:4]} for f, v in list(fmts.items())[:2]]})
    days = [{"label": "Today" if i == 0 else (today + timedelta(days=i)).strftime("%a %-d"),
             "active": today + timedelta(days=i) == day} for i in range(7)]
    more = len(order) - 3
    pref = [t for name in skill.preferred_names for t in skill.cinemas.theaters() if _theater_match(name, t)]
    footer = [_price_line(skill.price_table(theater), day, skill.skip)]
    if more > 0:
        footer.append(f"{more} more movie{'s' if more != 1 else ''}")
    chain = theater.name.split()[0] if theater.name.split()[0] in ("Cinemark", "Regal", "AMC") else ""
    return {"kind": "showtimes", "theater": f"{chain} {theater.short}".strip(), "badge": "Your theater" if theater in pref else "",
            "days": days, "images": images, "movies": movies, "footer": " · ".join(x for x in footer if x),
            "hint": "what about tomorrow" if day == today else "what's playing tonight"}


def person_card(skill: Skill, p: dict, today: date, directing: bool) -> dict:
    details = skill.tmdb.person_details(p["id"])
    credits = skill.tmdb.credits(p["id"])
    sub = ["Director" if directing else ("Actor" if p.get("known_for_department") == "Acting" else
                                          p.get("known_for_department") or "")]
    born = _date(details.get("birthday"))
    if born:
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        sub.append(f"born {born.strftime('%B')} {born.day}, {born.year}" + ("" if details.get("deathday") else f" (age {age})"))
    images = []
    if details.get("profile_path") or p.get("profile_path"):
        images.append(_img("P", f"https://image.tmdb.org/t/p/w500{details.get('profile_path') or p['profile_path']}", p["name"]))
    items = credits.get("crew" if directing else "cast", [])
    if directing:
        items = [c for c in items if c.get("job") == "Director"]
    extra = re.compile(r"(?i)special features|making of|behind the scenes|featurette|documentary|in conversation")
    items = [c for c in items if not (c.get("character") or "").lower().startswith(("self", "himself", "herself"))
             and not extra.search(c.get("title") or "")]
    dated = [(c, _date(c.get("release_date"))) for c in items]
    now_c = sorted([(c, d) for c, d in dated if d and today - timedelta(days=60) <= d <= today],
                   key=lambda x: -(x[0].get("popularity") or 0))
    up = sorted([(c, d) for c, d in dated if d and d > today], key=lambda x: x[1])
    card = {"kind": "person", "name": p["name"], "subtitle": " · ".join(x for x in sub if x), "images": images,
            "known_for": [], "hint": "what else were they in"}
    pick = now_c[0] if now_c else (up[0] if up else None)
    if pick:
        c, d = pick
        if c.get("poster_path"):
            images.append(_img("N", f"https://image.tmdb.org/t/p/w342{c['poster_path']}", c["title"]))
        role = f"as {c['character']}" if c.get("character") else ""
        when = "" if d <= today else spoken_day(d, today)
        card["now_label"] = "In theaters now" if d <= today else "Coming soon"
        card["now"] = {"title": c["title"], "meta": " · ".join(x for x in (role, when) if x),
                       "image": "N" if c.get("poster_path") else None}
    seen, best = set(), []
    for c, d in sorted([(c, d) for c, d in dated if d and d <= today and (c.get("vote_count") or 0) >= 30],
                       key=lambda x: -(x[0].get("popularity") or 0)):
        if c["title"] in seen or (c.get("character") or "").lower().startswith("self"):
            continue
        seen.add(c["title"])
        kid = None
        if c.get("poster_path") and len(images) < 8:
            kid = f"K{len(best)}"
            images.append(_img(kid, f"https://image.tmdb.org/t/p/w342{c['poster_path']}", c["title"]))
        role = c.get("character") or ""
        best.append({"title": c["title"], "meta": " · ".join(x for x in (str(d.year), role.split(" / ")[0][:20]) if x),
                     "image": kid})
        if len(best) == 5:
            break
    card["known_for"] = best
    card["images"] = images[:8]
    return card


def coming_card(skill: Skill, label: str, found: list, digital: bool, today: date) -> dict | None:
    if not found:
        return None
    watch = {_key(t) for t in skill.watchlist.names()}
    title = _cap(label.replace("in ", "")) if label.startswith("in ") else _cap(label)
    images, theaters, dig = [], [], []
    for i, (m, d) in enumerate(found[:5]):
        if digital:
            dig.append({"date": f"{d.strftime('%b')} {d.day}", "title": m.title})
            continue
        mid = None
        if m.poster:
            mid = f"M{i}"
            images.append(_img(mid, m.poster, m.title))
        meta = " · ".join(x for x in (m.genres[0] if m.genres else "", m.certification) if x)
        theaters.append({"title": m.title, "meta": meta, "date": d.strftime("%a %-d"), "image": mid,
                         "watchlist": _key(m.title) in watch})
    return {"kind": "coming_soon", "title": title, "images": images[:6], "theaters": theaters, "digital": dig,
            "hint": "tell me when it's on digital" if not digital else "is it any good"}


def card_for(skill: Skill, now: datetime) -> dict | None:
    """The card for the last answer ("show me"), or None."""
    if skill.last_view is None:
        return None
    kind, data = skill.last_view
    if kind == "movie":
        return movie_card(skill, data["movie"], now)
    if kind == "showtimes":
        return showtimes_card(skill, data["theater"], data["day"], now)
    if kind == "person":
        return person_card(skill, data["person"], now.date(), data["directing"])
    if kind == "coming_soon":
        return coming_card(skill, data["label"], data["found"], data["digital"], now.date())
    return None
