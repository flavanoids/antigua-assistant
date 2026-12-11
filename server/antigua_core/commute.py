"""Drive times: "how long to get to Lowe's on Elm", "how far is Mom's house",
"how's traffic to work". Car only, always from home. Deterministic replies.

Pieces, none of them Google:
  places    server/config/places.yaml (git-ignored, chmod 600): home and the
            household's favorites — people's houses, work. Never spoken back
            as addresses, never logged, never handed to the LLM.
  search    Photon (photon.komoot.io, OpenStreetMap data) for businesses near
            home and for addresses in places.yaml. No key.
  routing   TomTom when TOMTOM_API_KEY is in the mcp env file (live traffic +
            what the trip usually takes at this hour); otherwise OSRM
            (OpenStreetMap, no traffic of its own). No Google either way.
  traffic   Houston TranStar (transtar.py): live speeds vs normal and incidents
            on the route. Preferred over TomTom for "is it unusual" wherever it
            has coverage.

Which store: a qualifier ("on Elm", "Oak Hill", "in Midtown") picks among
a chain's locations; without one, the nearest wins when it's clearly the
nearest, and otherwise Antigua asks which one.
"""

import base64
import hashlib
import json
import logging
import math
import os
import re
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import requests
import yaml

from . import settings
from .intents.commute import CommuteRequest
from .transtar import TranStar, spoken_incident, spoken_segment

log = logging.getLogger("antigua_core")


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    kind: str = "poi"        # "poi" | "favorite" | "home" | "place" | "address"
    street: str = ""
    housenumber: str = ""
    district: str = ""
    locality: str = ""
    city: str = ""
    osm_value: str = ""
    label: str = ""          # how a reply names it; set by resolve()
    private: bool = False    # favorites/home: coordinates rounded before they leave the house
    note: str = ""           # said before the answer ("I couldn't find a Target on 12th...")
    osm: str = ""            # "node/123" — the store-hours skill reads its opening_hours


@dataclass
class Reply:
    text: str
    pending: dict | None = None   # set when the reply asks "which one?"


# ── Places file ──────────────────────────────────────────────────────────────


def _norm(s: str) -> str:
    """'Mel's Diner' / 'niko nikos' -> 'nikonikos'; 'H-E-B' / 'HEB' -> 'heb'."""
    s = s.lower().replace("&", "and").replace("centre", "center")
    s = re.sub(r"^(?:the|my|our)\s+", "", s.strip())
    return re.sub(r"[^a-z0-9]", "", s)


def _favorite_keys(phrase: str) -> set[str]:
    """Every way a spoken destination might name a favorite: 'my mom's house'
    -> {'momshouse', 'moms', 'mom'}."""
    p = re.sub(r"^(?:the|my|our)\s+", "", phrase.lower().strip())
    keys = {_norm(p)}
    bare = re.sub(r"\s+(?:house|place|apartment|apt|home|condo)$", "", p)
    keys.add(_norm(bare))
    keys.add(_norm(re.sub(r"'?s$", "", bare)))
    return {k for k in keys if k}


class Places:
    """places.yaml: home + favorites, reloaded when the file changes."""

    def __init__(self, path=None, geocode=None):
        self._path = Path(path or settings.COMMUTE_PLACES_PATH)
        self._geocode = geocode           # (address) -> (lat, lon) | None
        self._mtime = None
        self._home: Place | None = None
        self._favorites: list[tuple[set, Place]] = []
        self._lock = threading.Lock()
        self._cache_path = settings.DATA_DIR / "commute_places.json"

    def _load_cache(self) -> dict:
        try:
            return json.loads(self._cache_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save_cache(self, data: dict):
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._cache_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
        except OSError as e:
            log.warning("commute: place cache save failed: %s", type(e).__name__)

    def _point(self, entry: dict, cache: dict) -> tuple | None:
        if entry.get("lat") is not None and entry.get("lon") is not None:
            return float(entry["lat"]), float(entry["lon"])
        addr = (entry.get("address") or "").strip()
        if not addr or self._geocode is None:
            return None
        # Keyed by a hash so the cache file doesn't hold a second copy of the address.
        k = hashlib.sha256(addr.lower().encode()).hexdigest()[:24]
        if k in cache:
            return tuple(cache[k])
        pt = self._geocode(addr)
        if pt:
            cache[k] = list(pt)
        return pt

    def _reload(self):
        try:
            st = self._path.stat()
        except OSError:
            if self._mtime is not None or self._home is None:
                log.info("commute: no %s — home from weather settings, no favorites", self._path.name)
            self._mtime, self._favorites = None, []
            self._home = Place("home", settings.WEATHER_HOME_LAT, settings.WEATHER_HOME_LON,
                               kind="home", private=True)
            return
        if st.st_mtime == self._mtime:
            return
        if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            log.warning("commute: %s is readable by other users — chmod 600 it", self._path)
        try:
            data = yaml.safe_load(self._path.read_text()) or {}
        except (OSError, yaml.YAMLError) as e:
            log.warning("commute: %s unreadable: %s", self._path.name, type(e).__name__)
            data = {}
        cache = self._load_cache()
        before = dict(cache)
        home = self._point(data.get("home") or {}, cache)
        if home is None:
            log.warning("commute: home in %s has no lat/lon and its address didn't geocode — "
                        "using the weather home point", self._path.name)
            home = (settings.WEATHER_HOME_LAT, settings.WEATHER_HOME_LON)
        favorites = []
        for f in data.get("favorites") or []:
            name = (f.get("name") or "").strip()
            pt = self._point(f, cache) if name else None
            if pt is None:
                if name:
                    log.warning("commute: favorite %r has no location", name)
                continue
            keys = set()
            for alias in [name, *(f.get("aliases") or [])]:
                keys |= _favorite_keys(str(alias))
            favorites.append((keys, Place(f.get("say_as") or name, *pt, kind="favorite", private=True)))
        if cache != before:
            self._save_cache(cache)
        self._home = Place("home", *home, kind="home", private=True)
        self._favorites = favorites
        self._mtime = st.st_mtime
        log.info("commute: loaded home + %d favorites", len(favorites))

    def home(self) -> Place:
        with self._lock:
            self._reload()
            return self._home

    def favorite(self, phrase: str) -> Place | None:
        with self._lock:
            self._reload()
            keys = _favorite_keys(phrase)
            for fkeys, place in self._favorites:
                if keys & fkeys:
                    return place
        return None


# ── Search (Photon / OpenStreetMap) ──────────────────────────────────────────

# Same-brand records that aren't the store itself.
_SIDE_VALUES = {"fuel", "car_wash", "pharmacy", "atm", "parking", "charging_station",
                "vending_machine", "bicycle_rental", "parcel_locker", "post_box"}
_POI_KEYS = {"shop", "amenity", "leisure", "tourism", "office", "craft", "healthcare",
             "sport", "club", "historic", "aeroway", "railway"}


def _feature_to_place(f: dict) -> Place:
    p = f.get("properties", {})
    lon, lat = f["geometry"]["coordinates"][:2]
    district = (p.get("district") or "").split("/")[-1].strip()
    key = p.get("osm_key", "")
    kind = "poi" if key in _POI_KEYS else ("place" if key == "place" else "other")
    return Place(p.get("name") or "", lat, lon, kind=kind, street=p.get("street") or "",
                 housenumber=p.get("housenumber") or "", district=district,
                 locality=p.get("locality") or "", city=p.get("city") or "",
                 osm_value=p.get("osm_value") or "",
                 osm=(f"{_OSM_TYPES.get(p.get('osm_type'), '')}/{p['osm_id']}"
                      if p.get("osm_type") in _OSM_TYPES and p.get("osm_id") else ""))


_OSM_TYPES = {"N": "node", "W": "way", "R": "relation"}


def _km(a: Place, b: Place) -> float:
    dx = (b.lon - a.lon) * 111.32 * math.cos(math.radians(a.lat))
    dy = (b.lat - a.lat) * 111.32
    return math.hypot(dx, dy)


class Photon:
    def __init__(self, url=None, timeout=None):
        self._url = (url or settings.COMMUTE_PHOTON_URL).rstrip("/")
        self._timeout = timeout or settings.COMMUTE_TIMEOUT
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "Antigua-home-assistant/1.0"
        self._cache: dict[tuple, tuple[list, float]] = {}
        self._lock = threading.Lock()
        self.failed_at = 0.0   # last search that errored (an empty list isn't "no such place" then)

    def search(self, q: str, near: Place, *, local=True, limit=15) -> list[Place]:
        """Places matching q. local=True keeps to ~45 km around `near`; the
        bias and box use a ~10 km-rounded point, not the house."""
        lat, lon = round(near.lat, 1), round(near.lon, 1)
        key = (q.lower(), lat, lon, local, limit)
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[1] < 86400:
            return hit[0]
        params = {"q": q, "lat": lat, "lon": lon, "limit": limit, "lang": "en"}
        if local:
            params["bbox"] = f"{lon - 0.5},{lat - 0.42},{lon + 0.5},{lat + 0.42}"
        try:
            r = self._session.get(f"{self._url}/api/", params=params, timeout=self._timeout)
            r.raise_for_status()
            places = [_feature_to_place(f) for f in r.json().get("features", [])]
        except Exception as e:
            # Never the exception text: its URL carries the query, which can be
            # a favorite's street address.
            log.warning("commute: place search failed (%s)", type(e).__name__)
            self.failed_at = time.time()
            return []
        with self._lock:
            self._cache[key] = (places, now)
        return places

    def geocode(self, address: str, near: Place | None = None) -> tuple | None:
        near = near or Place("", settings.WEATHER_HOME_LAT, settings.WEATHER_HOME_LON)
        hits = self.search(address, near, local=False, limit=1)
        return (hits[0].lat, hits[0].lon) if hits else None


# ── Resolving a spoken destination ───────────────────────────────────────────

_QUALIFIER_SPLIT_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<sep>on|in|at|by|near|off(?:\s+of)?|over\s+(?:on|by|in)|close\s+to|"
    r"next\s+to|around)\s+(?:the\s+)?(?P<qual>.+)$", re.I)

# Spoken road names -> what OpenStreetMap calls them. Houston's, mostly; extend
# per house with places.yaml `road_aliases`.
_ROAD_ALIASES = {
    "beltway": "samhouston", "beltway8": "samhouston", "bw8": "samhouston",
    "thebeltway": "samhouston", "tollway": "samhouston",
    "610": "loop", "theloop": "loop",
    "290": "northwestfreeway", "us290": "northwestfreeway",
}
# Street-type words say nothing about which store: "Elm Boulevard" is "Elm".
_GENERIC_WORDS = {"road", "street", "boulevard", "drive", "avenue", "lane", "parkway",
                  "freeway", "highway", "way", "north", "south", "east", "west", "loop",
                  "the", "one", "near", "area", "side", "there", "that", "this"}
_QUAL_NEAR_KM = 1.2      # a qualifier street/area this close to a store picks it
_SIBLING_KM = 0.6        # same-brand fuel/pharmacy records count as the store's streets
_DEDUPE_KM = 0.5         # same name this close = one place (a campus and its gate)
_CLEARLY_NEAREST = 1.4   # nearest is "the" one when the next is this many times farther
_MAX_OPTIONS = 3


# Places people name by a short form: "Hobby Airport" is "William P. Hobby
# Airport"; "Minute Maid Park" is now "Daikin Park". A loose match or Photon's
# own top hit is only trusted for these kinds of places.
_LANDMARK_VALUES = {"aerodrome", "stadium", "university", "college", "mall", "hospital", "museum",
                    "arts_centre", "theatre", "zoo", "theme_park", "attraction", "park",
                    "events_venue", "conference_centre", "exhibition_centre", "station",
                    "library", "cinema", "sports_centre", "golf_course", "aquarium"}
_AREA_VALUES = {"suburb", "neighbourhood", "quarter", "city", "town", "village", "hamlet", "borough"}
_FILLER_TOKENS = {"the", "a", "an", "of", "at", "and"}


def _dedupe_km(a: Place, b: Place) -> float:
    """Two same-named records this close are one place. A campus or airport
    shows up as several points (Rice University and its memorial)."""
    return 1.5 if _LANDMARK_VALUES & {a.osm_value, b.osm_value} else _DEDUPE_KM


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower().replace("'s", "s").replace("'", "")))


def _name_matches(query: str, place: Place) -> tuple[int, int]:
    """(tier, extra words). 3 = same name, or the name plus the home city
    ('POST Houston', 'Riverside'); 1 = starts with it ('Lowe's Home
    Improvement') or, for a landmark, has every word of it ('William P. Hobby
    Airport'); 0 = no match. Among tier 1, fewest extra words wins."""
    qn, n = _norm(query), _norm(place.name)
    city = _norm(settings.SEARCH_HOME_CITY)
    if not n or not qn:
        return 0, 0
    if n == qn or (city and n in (qn + city, city + qn)):
        return 3, 0
    if place.osm_value in _SIDE_VALUES:
        return 0, 0
    skip = _FILLER_TOKENS | _tokens(settings.SEARCH_HOME_CITY)
    qt, nt = _tokens(query) - skip, _tokens(place.name) - _FILLER_TOKENS
    extra = len(nt - qt - skip)
    if n.startswith(qn):
        return 1, extra
    # Any word order only for landmarks and neighborhoods: a hotel named for
    # the airport isn't the airport.
    if place.osm_value in _LANDMARK_VALUES or place.osm_value in _AREA_VALUES:
        if qt and qt <= nt:
            return 1, extra
    return 0, 0


def _qual_keys(qual: str, aliases: dict) -> set[str]:
    q = _norm(qual)
    keys = {q}
    for k, v in aliases.items():
        if q == k or q.startswith(k) or q.endswith(k):
            keys.add(v)
    keys |= {_norm(w) for w in qual.split() if len(_norm(w)) >= 4 and _norm(w) not in _GENERIC_WORDS}
    return {k for k in keys if k and k not in _GENERIC_WORDS}


def _text_fields(p: Place) -> list[str]:
    return [_norm(x) for x in (p.street, p.district, p.locality, p.city, p.name,
                               p.osm_value.replace("_", " ")) if x]


def _text_match(keys: set, p: Place) -> bool:
    fields = _text_fields(p)
    return any(k in f for k in keys for f in fields)


def _mid_sentence(name: str) -> str:
    """'The Galleria' reads 'the Galleria' inside a reply; 'George Bush
    Intercontinental Airport - Houston' drops the home city."""
    name = name.split(";")[-1].strip()
    city = settings.SEARCH_HOME_CITY
    if city:
        name = re.sub(rf"\s*[-–,]\s*{re.escape(city)}$", "", name, flags=re.I)
    if re.fullmatch(r"(?:Downtown|Midtown|Uptown)", name):
        return name.lower()
    return re.sub(r"^The\s", "the ", name)


def _plural(name: str) -> str:
    name = re.sub(r"^The\s+", "", name)
    if name.lower().endswith(("s", "'s")):
        return name
    if re.search(r"[^aeiou]y$", name, re.I):
        return name[:-1] + "ies"
    return name + "s"


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def describe(p: Place) -> str:
    """'on Midtown Boulevard' / 'on West Sam Houston Parkway North in Downtown'."""
    parts = []
    if p.street:
        parts.append(f"on {p.street}")
    area = p.district or p.locality
    if area and _norm(area) not in _norm(p.street) and (not p.street or area != p.city):
        parts.append(f"in {area}")
    if not parts and p.city:
        parts.append(f"in {p.city}")
    return " ".join(parts)


def _sentence_list(items: list[str]) -> str:
    if len(items) <= 2:
        return " or ".join(items)
    return ", ".join(items[:-1]) + ", or " + items[-1]


class Resolver:
    def __init__(self, photon: Photon, places: Places, road_aliases=None):
        self.photon = photon
        self.places = places
        self.aliases = {**_ROAD_ALIASES, **{_norm(k): _norm(v) for k, v in (road_aliases or {}).items()}}

    def _town(self, name: str, home: Place) -> Place | None:
        for p in self.photon.search(name, home, local=False, limit=5):
            if p.kind == "place" and _norm(p.name) == _norm(name):
                return p
        return None

    def _chain(self, name: str, home: Place, results: list, qual_reading=False) -> list[Place]:
        """Places called `name` within the search radius, nearest first: one
        chain's locations, or a few different places sharing the name."""
        scored = []
        for p in results:
            usable = p.kind == "poi" or (p.kind == "place" and p.osm_value in _AREA_VALUES)
            if not usable or _km(home, p) > settings.COMMUTE_SEARCH_RADIUS_KM:
                continue
            tier, extra = _name_matches(name, p)
            if tier:
                scored.append((tier, extra, p))
        if not scored:
            return []
        if max(t for t, _, _ in scored) < 3 and not qual_reading and self._town(name, home):
            return []   # "Galveston" is the city, not "Galveston Bay/Harbor"
        best = max(t for t, _, _ in scored)
        group = [(e, p) for t, e, p in scored if t == best]
        if best == 1:
            # Fewest extra words, and a landmark over the hotels named after it
            # ("Hyatt Place Bush Intercontinental Airport").
            fewest = min(e for e, _ in group)
            group = [(e, p) for e, p in group if e == fewest]
            for keep in (_AREA_VALUES, _LANDMARK_VALUES):   # "the medical center" is the district
                if any(p.osm_value in keep for _, p in group):
                    group = [(e, p) for e, p in group if p.osm_value in keep]
                    break
        # One place per real place: the exact name before its "+ city" variant,
        # a neighborhood before a park or trail sharing its name, and two
        # matches this close together are one place under two names (The
        # Galleria, The Houston Galleria).
        group.sort(key=lambda ep: (_norm(ep[1].name) != _norm(name), ep[1].kind != "place"))
        out: list[Place] = []
        for _, p in group:
            if any(_km(o, p) < _DEDUPE_KM
                   or (_norm(o.name) == _norm(p.name)
                       and (_km(o, p) < _dedupe_km(o, p) or "place" in (o.kind, p.kind)))
                   for o in out):
                continue
            out.append(p)
        return sorted(out, key=lambda p: _km(home, p))

    def _qualified(self, chain, qual, results, home) -> list[Place]:
        """The chain's locations the qualifier points at."""
        keys = _qual_keys(qual, self.aliases)
        hits = [p for p in chain if _text_match(keys, p)]
        if hits:
            return hits
        # "H-E-B Oak Hill": the store's address is on the freeway, but its
        # gas station and car wash are listed on Oak Hill Road.
        side = [s for s in results if s.street and _text_match(keys, s)
                and _norm(s.name).startswith(_norm(chain[0].name)[:3])]
        hits = [p for p in chain if any(_km(p, s) <= _SIBLING_KM for s in side)]
        if hits:
            return hits
        # "Lowe's on Elm": the qualifier is a street or area near the store.
        spots = [s for s in self.photon.search(qual, home) if _km(home, s) <= settings.COMMUTE_SEARCH_RADIUS_KM]
        scored = sorted((min(_km(p, s) for s in spots), i, p) for i, p in enumerate(chain)) if spots else []
        return [p for d, _, p in scored if d <= _QUAL_NEAR_KM]

    def resolve(self, dest: str, *, nearest: bool = False) -> tuple[str, object]:
        """('found', Place) | ('nearest', (Place, Place | None)) | ('ask', (name, [Place])) | ('home', None) | ('none', None)."""
        if _norm(dest) in ("home", "myhouse", "thehouse", "ourhouse", "here"):
            return "home", None
        fav = self.places.favorite(dest)
        if fav is not None:
            fav.label = fav.name
            return ("nearest", (fav, None)) if nearest else ("found", fav)
        home = self.places.home()

        # A street address: "1521 North Loop West".
        if re.match(r"^\d+\s+\w", dest):
            hits = [p for p in self.photon.search(dest, home, limit=3)
                    if _km(home, p) <= settings.COMMUTE_SEARCH_RADIUS_KM * 2]
            if hits:
                p = hits[0]
                p.kind = "address"
                p.label = f"{p.housenumber} {p.street}".strip() or dest
                return ("nearest", (p, None)) if nearest else ("found", p)
            return "none", None

        splits = []   # (name, qualifier) readings, most literal first
        m = _QUALIFIER_SPLIT_RE.match(dest)
        if m:
            splits.append((m.group("name"), m.group("qual")))
        splits.append((dest, None))
        words = dest.split()
        if not m and 2 <= len(words) <= 5:
            splits += [(" ".join(words[:k]), " ".join(words[k:])) for k in range(len(words) - 1, 0, -1)]

        names = list(dict.fromkeys(n for n, _ in splits))
        # "The POST" is listed as "POST Houston", "the zoo" as "Houston Zoo":
        # the whole phrase is also searched with the home city.
        city = settings.SEARCH_HOME_CITY
        bare = re.sub(r"^the\s+", "", dest, flags=re.I)
        with_city = f"{bare} {city}" if city and city.lower() not in dest.lower() else None
        # And without "the": Photon takes "the Houston Zoo" literally.
        extra = [q for q in (with_city, bare) if q and q not in names]
        queries = names + extra
        with ThreadPoolExecutor(max_workers=4) as ex:
            found = dict(zip(queries, ex.map(lambda n: self.photon.search(n, home, limit=25), queries)))
        for q in extra:
            found[dest] = found[dest] + found.pop(q)
        # Every record any reading turned up, for the same-brand side listings.
        pool = [p for ps in found.values() for p in ps]

        missed = None   # "Target on 12th": there's a Target, just not on 12th
        for name, qual in splits:
            chain = self._chain(name, home, found[name], qual_reading=bool(qual))
            if not chain:
                continue
            if qual:
                picked = self._qualified(chain, qual, pool, home)
                if not picked:
                    if m and missed is None and name == m.group("name"):
                        missed = (chain, f"I couldn't find {_a(chain[0].name)} {m.group('sep').lower()} "
                                         f"{m.group('qual')}, so here's the closest one.")
                    continue
                return self._pick(picked, home, chain, nearest=nearest)
            return self._pick(chain, home, chain, nearest=nearest)

        if missed:
            chain, note = missed
            p = chain[0]
            self._label([p], chain)
            p.note = note
            return ("nearest", (p, chain[1] if len(chain) > 1 else None)) if nearest else ("found", p)

        # Photon's own best hit for a landmark under a name OSM doesn't use any
        # more ("Minute Maid Park" -> Daikin Park).
        top = next((p for p in found[dest] if p.kind == "poi"), None)
        words = _tokens(bare) - _FILLER_TOKENS - _tokens(settings.SEARCH_HOME_CITY)
        if (top and top.osm_value in _LANDMARK_VALUES and len(words) >= 2
                and _km(home, top) <= settings.COMMUTE_SEARCH_RADIUS_KM):
            top.label = _mid_sentence(top.name)
            return ("nearest", (top, None)) if nearest else ("found", top)

        # A town or city ("how long to Galveston"), any distance.
        p = self._town(dest, home)
        if p:
            p.label = _mid_sentence(p.name)
            return ("nearest", (p, None)) if nearest else ("found", p)
        return "none", None

    @staticmethod
    def _label(cands: list[Place], chain: list[Place]):
        for p in cands:
            same = sum(1 for o in chain if o.name == p.name)
            bare = re.sub(r"^The\s+", "", p.name)
            p.label = f"the {bare} {describe(p)}" if same > 1 and describe(p) else _mid_sentence(p.name)

    def _pick(self, cands: list[Place], home: Place, chain: list[Place], *, nearest: bool = False):
        self._label(cands, chain)
        for p in cands:
            p.note = ""
        if nearest:
            runner_up = cands[1] if len(cands) > 1 else None
            return "nearest", (cands[0], runner_up)
        if len(cands) == 1:
            return "found", cands[0]
        if len({p.name for p in cands}) > 1:
            # Different places that share a name (The Post, POST Houston):
            # nearest says nothing about which one was meant.
            return "ask", (None, cands[:_MAX_OPTIONS])
        d1, d2 = _km(home, cands[0]), _km(home, cands[1])
        if d2 >= d1 * _CLEARLY_NEAREST:
            return "found", cands[0]
        opts = [p for p in cands if _km(home, p) < d1 * _CLEARLY_NEAREST][:_MAX_OPTIONS]
        return "ask", (cands[0].name, opts)


def ask_text(name: str | None, opts: list[Place]) -> str:
    """name None = differently named places: "Do you mean The Post on North
    Main Street, or POST Houston on Franklin Street?"
    """
    if name is None:
        return f"Do you mean {_sentence_list([f'{p.name} {describe(p)}'.strip() for p in opts])}?"
    n = len(opts)
    count = "two" if n == 2 else "a few"
    descs = [describe(p) or p.name for p in opts]
    if n == 2:
        return f"There are two {_plural(name)} near you: one {descs[0]}, and one {descs[1]}. Which one?"
    return f"There are {count} {_plural(name)} near you: {_sentence_list(descs)}. Which one?"


_ANSWER_STOP = {"on", "in", "by", "at", "please", "i", "mean", "meant", "uh", "um", "oh", "yeah",
                "store", "location", "go", "to", "with", "over", "off", "of", "and", "is", "it"} | _GENERIC_WORDS
_NEAREST_RE = re.compile(r"\b(?:closer|closest|nearest|nearer|either|whichever|any|doesn'?t\s+matter)\b", re.I)
_CANCEL_RE = re.compile(r"^(?:never\s*mind|nevermind|cancel|forget\s+it|neither|no(?:ne)?|stop|nothing)\b", re.I)
_ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1}


def pick_answer(text: str, opts: list[Place], aliases: dict) -> int | str | None:
    """Index of the option the answer names, 'cancel', or None (not an answer)."""
    t = text.strip().lower().rstrip(".!?")
    if not t:
        return None
    if _CANCEL_RE.match(t):
        return "cancel"
    for w, i in _ORDINALS.items():
        if re.search(rf"\b{w}\b", t):
            return i % len(opts)
    if _NEAREST_RE.search(t):
        return 0     # options are nearest first
    words = [w for w in re.findall(r"[a-z0-9']+", t) if w not in _ANSWER_STOP]
    if not words or len(words) > 8:
        return None
    keys = _qual_keys(" ".join(words), aliases) | {_norm(w) for w in words if len(_norm(w)) >= 3}
    keys -= _GENERIC_WORDS
    scores = [sum(1 for k in keys if any(k in f for f in _text_fields(p))) for p in opts]
    best = max(scores)
    if best and scores.count(best) == 1:
        return scores.index(best)
    return None


# ── Routing ──────────────────────────────────────────────────────────────────


@dataclass
class Route:
    seconds: float              # best estimate now, with traffic where known
    meters: float
    points: list                # [(lat, lon)]
    usual_seconds: float | None = None   # TomTom: this trip at this hour, historically
    source: str = "osrm"
    steps: list = field(default_factory=list)   # [(instruction, meters)], only when asked for


def _send_point(p: Place) -> tuple:
    """Home and favorites leave the house rounded to ~100 m."""
    return (round(p.lat, 3), round(p.lon, 3)) if p.private else (p.lat, p.lon)


class Router:
    def __init__(self, tomtom_key=None, osrm_url=None, timeout=None):
        self._key = tomtom_key
        self._osrm = (osrm_url or settings.COMMUTE_OSRM_URL).rstrip("/")
        self._timeout = timeout or settings.COMMUTE_TIMEOUT
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "Antigua-home-assistant/1.0"

    @property
    def live(self) -> bool:
        return bool(self._key)

    def route(self, a: Place, b: Place, steps: bool = False) -> Route | None:
        """steps: also fetch turn-by-turn instructions (the phone route card)."""
        if self._key:
            r = self._tomtom(a, b, steps)
            if r is not None:
                return r
        return self._osrm_route(a, b, steps)

    def _tomtom(self, a: Place, b: Place, steps: bool = False) -> Route | None:
        (alat, alon), (blat, blon) = _send_point(a), _send_point(b)
        url = f"https://api.tomtom.com/routing/1/calculateRoute/{alat},{alon}:{blat},{blon}/json"
        try:
            params = {"key": self._key, "traffic": "true", "travelMode": "car",
                      "routeType": "fastest", "computeTravelTimeFor": "all"}
            if steps:
                params.update(instructionsType="text", language="en-US")
            r = self._session.get(url, timeout=self._timeout, params=params)
            r.raise_for_status()
            return parse_tomtom(r.json())
        except Exception as e:
            # Not the message: the URL in it carries the API key.
            log.warning("commute: TomTom routing failed (%s) — trying OSRM", type(e).__name__)
            return None

    def _osrm_route(self, a: Place, b: Place, steps: bool = False) -> Route | None:
        (alat, alon), (blat, blon) = _send_point(a), _send_point(b)
        try:
            r = self._session.get(f"{self._osrm}/route/v1/driving/{alon},{alat};{blon},{blat}",
                                  params={"overview": "full", "geometries": "geojson",
                                          **({"steps": "true"} if steps else {})},
                                  timeout=self._timeout)
            r.raise_for_status()
            return parse_osrm(r.json())
        except Exception as e:
            log.warning("commute: OSRM routing failed (%s)", type(e).__name__)
            return None


def parse_tomtom(data: dict) -> Route | None:
    routes = data.get("routes") or []
    if not routes:
        return None
    s = routes[0]["summary"]
    pts = [(p["latitude"], p["longitude"]) for leg in routes[0].get("legs", [])
           for p in leg.get("points", [])]
    ins = [i for i in (routes[0].get("guidance") or {}).get("instructions", []) if i.get("message")]
    steps = [(i["message"], max(0, (ins[k + 1].get("routeOffsetInMeters", 0) if k + 1 < len(ins) else
                                    s["lengthInMeters"]) - i.get("routeOffsetInMeters", 0)))
             for k, i in enumerate(ins)]
    return Route(s["travelTimeInSeconds"], s["lengthInMeters"], pts,
                 s.get("historicTrafficTravelTimeInSeconds"), "tomtom", steps)


def parse_osrm(data: dict) -> Route | None:
    if data.get("code") != "Ok" or not data.get("routes"):
        return None
    r = data["routes"][0]
    pts = [(la, lo) for lo, la in r["geometry"]["coordinates"]]
    steps = [(osrm_instruction(st), st.get("distance", 0))
             for leg in r.get("legs", []) for st in leg.get("steps", [])]
    return Route(r["duration"], r["distance"], pts, None, "osrm", [x for x in steps if x[0]])


def osrm_instruction(step: dict) -> str:
    """OSRM has no text of its own: 'Turn left onto Elm Boulevard'."""
    m = step.get("maneuver") or {}
    kind, mod = m.get("type", ""), m.get("modifier", "")
    road = step.get("ref") or step.get("name") or ""
    onto = f" onto {road}" if road else ""
    if kind == "depart":
        return f"Start on {road}" if road else "Start"
    if kind == "arrive":
        return "Arrive at the destination" + (" on the " + mod if mod in ("left", "right") else "")
    if kind in ("roundabout", "rotary"):
        n = m.get("exit")
        return f"At the roundabout, take exit {n}{onto}" if n else f"Go through the roundabout{onto}"
    toward = step.get("destinations") or ""
    toward = f" toward {toward.split(':')[-1].strip()}" if toward else ""
    if kind == "on ramp":
        return f"Take the ramp{onto or toward}"
    if kind == "off ramp":
        n = (step.get("exits") or "").split(";")[0]
        return f"Take exit {n}{toward or onto}" if n else f"Take the exit{toward or onto}"
    if kind == "fork":
        return f"Keep {mod or 'ahead'} at the fork{onto}"
    if kind == "merge":
        return f"Merge{onto}"
    if kind in ("new name", "continue", "notification") or mod == "straight":
        return f"Continue{onto}" if road else ""
    if kind == "end of road":
        return f"At the end of the road, turn {mod}{onto}"
    turn = "Make a U-turn" if mod == "uturn" else f"Turn {mod}" if mod else "Turn"
    return turn + onto


# ── Putting it together ──────────────────────────────────────────────────────


@dataclass
class Trip:
    seconds: float
    miles: float
    live: bool                 # traffic is counted in `seconds`
    excess_s: float            # over what this trip usually takes now
    usual_s: float
    slow: list = field(default_factory=list)       # [Segment]
    incidents: list = field(default_factory=list)  # [Incident]
    steps: list = field(default_factory=list)      # Route.steps
    points: list = field(default_factory=list)     # Route.points (the phone map)
    segments: list = field(default_factory=list)   # [(transtar.Segment, coverage)] on the route

    @property
    def unusual(self) -> bool:
        return self.live and self.excess_s >= max(settings.COMMUTE_UNUSUAL_MIN_MINUTES * 60,
                                                  self.usual_s * settings.COMMUTE_UNUSUAL_PCT / 100)


_TRANSTAR_TRUST_COVERAGE = 0.3   # of the route's length


def combine(route: Route, traffic) -> Trip:
    """One estimate from a route and TranStar's view of it (traffic may be None).

    TomTom: its live time is the ETA. What counts as unusual comes from TranStar
    where it covers enough of the route, else from TomTom's historical time.
    OSRM: no traffic of its own, so TranStar's delays are added on top of it.
    """
    covered = traffic.covered_m / route.meters if traffic and route.meters else 0.0
    ts_excess = traffic.excess_s if traffic else 0.0
    if route.source == "tomtom":
        seconds, live = route.seconds, True
        if covered >= _TRANSTAR_TRUST_COVERAGE or route.usual_seconds is None:
            excess = ts_excess
        else:
            excess = max(0.0, route.seconds - route.usual_seconds)
    else:
        live = covered > 0
        street_excess = sum(s.excess_s * c for s, c in traffic.segments if s.kind == "street") if traffic else 0
        seconds = route.seconds + (traffic.freeway_delay_s if traffic else 0) + street_excess
        excess = ts_excess
    return Trip(seconds, route.meters / 1609.34, live, excess, max(seconds - excess, 60),
                traffic.slowest() if traffic else [], traffic.incidents if traffic else [], route.steps,
                route.points, traffic.segments if traffic else [])


def spoken_minutes(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    if m < 60:
        return "a minute" if m == 1 else f"{m} minutes"
    h, m = divmod(m, 60)
    lead = "an hour" if h == 1 else f"{h} hours"
    if m < 3:
        return lead
    return f"{lead} and {m} minutes"


def spoken_miles(miles: float) -> str:
    if miles < 0.75:
        return "less than a mile"
    n = round(miles)
    return "a mile" if n == 1 else f"{n} miles"


def road_pattern(road: str) -> re.Pattern:
    """A spoken road -> a pattern over TranStar names: 'I-10' / 'interstate 45'
    -> IH-10, '290' -> US-290, 'the beltway' -> Sam Houston / Beltway 8."""
    r = road.lower().strip()
    r = re.sub(r"^the\s+", "", r)
    if re.search(r"\b(?:beltway|bw\s*-?\s*8|sam\s+houston|tollway)\b", r):
        return re.compile(r"Sam Houston|Beltway 8|BW-?8", re.I)
    m = re.match(r"^(?:i|ih|interstate|us|sh|state\s+highway|highway|hwy|fm|loop)?[\s-]*(\d+)$", r)
    if m:
        return re.compile(rf"\b(?:IH|US|SH|FM|I)-{m.group(1)}\b", re.I)
    words = [w for w in re.findall(r"[a-z0-9]+", r) if w not in ("freeway", "street", "road", "highway")]
    return re.compile(r"\b" + r"\s+".join(map(re.escape, words or [r])) + r"\b", re.I)


def _notable(inc) -> bool:
    """Worth a heads-up on a normal day: a crash or a blocked lane on the
    freeway, a major crash on a city street (HPD logs every fender-bender)."""
    d = inc.desc.lower()
    if inc.kind == "street":
        return "major" in d
    return ("accident" in d or "collision" in d or "lane" in inc.lanes.lower()
            or "construction" in d or "closure" in d or "roadwork" in d or inc.kind == "construction")


def _worst_incident(incidents) -> object | None:
    def rank(i):
        d = i.desc.lower()
        return (("accident" in d or "collision" in d), "lane" in i.lanes.lower(), i.kind == "freeway")
    return max(incidents, key=rank) if incidents else None


def phrase_trip(trip: Trip, label: str, kind: str) -> str:
    eta = spoken_minutes(trip.seconds)
    if kind == "comparison":
        if trip.live:
            if trip.unusual:
                lead = (f"Your drive to {label} usually takes about {spoken_minutes(trip.usual_s)}, "
                        f"but right now it's running {eta} — about {spoken_minutes(trip.excess_s)} slower than usual.")
            else:
                lead = f"Your drive to {label} is about {eta}, which is typical for this time of day. Traffic looks normal."
        else:
            lead = f"It's about {eta} to {label}, but I don't have live traffic data to compare against normal."
    elif kind == "distance":
        lead = f"{label[0].upper()}{label[1:]} is about {spoken_miles(trip.miles)} away, about {eta} by car."
    elif kind == "traffic" and trip.live:
        state = "heavier than usual" if trip.unusual else "normal"
        lead = f"Traffic to {label} looks {state}. It's about {eta}."
    else:
        lead = f"It's about {eta} to {label}."
    worst = _worst_incident(trip.incidents)
    if not trip.live:
        if worst and _notable(worst):
            return f"{lead} I don't have live speeds for that route, but there's {spoken_incident(worst)}."
        return f"{lead} That's without live traffic."
    parts = [lead]
    if kind == "comparison":
        if trip.unusual:
            why = [f"traffic's slow on {spoken_segment(s)}" for s in trip.slow[:1]]
            if worst:
                why.append(f"there's {spoken_incident(worst)}")
            if why:
                s = " and ".join(why)
                parts.append(s[0].upper() + s[1:] + ".")
        elif worst and _notable(worst):
            parts.append(f"Heads up, there's {spoken_incident(worst)}.")
        return " ".join(parts)
    if trip.unusual:
        parts.append(f"That's about {spoken_minutes(trip.excess_s)} more than usual.")
        why = [f"traffic's slow on {spoken_segment(s)}" for s in trip.slow[:1]]
        if worst:
            why.append(f"there's {spoken_incident(worst)}")
        if why:
            s = " and ".join(why)
            parts.append(s[0].upper() + s[1:] + ".")
    else:
        if kind != "traffic":
            parts.append("Traffic looks normal.")
        if worst and _notable(worst):
            parts.append(f"Heads up, there's {spoken_incident(worst)}.")
    return " ".join(parts)


def navigation_urls(dest: Place) -> dict[str, str]:
    import urllib.parse
    q = urllib.parse.quote_plus(dest.label or dest.name or f"{dest.lat},{dest.lon}")
    return {
        "apple": f"https://maps.apple.com/?daddr={dest.lat},{dest.lon}&dirflg=d",
        "google": f"https://www.google.com/maps/dir/?api=1&destination={dest.lat},{dest.lon}",
        "geo": f"geo:{dest.lat},{dest.lon}?q={q}",
    }


def render_url_shortcut(dest: Place) -> str:
    urls = navigation_urls(dest)
    return f"[InternetShortcut]\nURL={urls['google']}\n"


def closing_line(week: dict, trip: Trip, now: datetime) -> str:
    """The route card's countdown: 'Closes at 9 PM · you'd arrive with 28 minutes to spare'."""
    from . import hours as hours_skill
    cur = hours_skill._open_span(week, now)
    if not cur:
        nxt = hours_skill._next_open(week, now)
        return "Closed now" + (f" · opens at {hours_skill._clock(nxt[0])} "
                               f"{hours_skill._day_word(nxt[1], now.date())}" if nxt else "")
    if cur[1] - cur[0] >= 1440:
        return "Open 24 hours"
    now_min = now.hour * 60 + now.minute
    margin = cur[1] - (now_min + max(1, round(trip.seconds / 60)))
    close = f"Closes at {hours_skill._clock(cur[1])} (in {spoken_minutes((cur[1] - now_min) * 60)})"
    if margin < 0:
        return f"{close} · probably before you'd get there"
    return f"{close} · you'd arrive with {'only ' if margin < 15 else ''}{spoken_minutes(margin * 60)} to spare"


def _step_distance(meters: float) -> str:
    mi = meters / 1609.34
    return f"{round(meters * 3.281 / 50) * 50:.0f} ft" if mi < 0.2 else f"{mi:.1f} mi"


def render_route_card(dest: Place, trip: Trip, hours_text: str = "", phone: str = "",
                      closing: str = "", now: datetime | None = None, map_png: bytes | None = None) -> str:
    """A self-contained page for the phone: ETA vs usual, hours, alerts, steps, map buttons."""
    from html import escape
    def e(x):
        return escape(x, quote=False)
    now = now or datetime.now()
    urls = navigation_urls(dest)
    name = e(dest.label or dest.name)
    address = " ".join(x for x in (dest.housenumber, dest.street) if x)
    address = ", ".join(x for x in (address, dest.city) if x) if not dest.private else ""
    usual = (f"usually {spoken_minutes(trip.usual_s)}" if trip.live and abs(trip.seconds - trip.usual_s) >= 60
             else "about usual" if trip.live else "no live traffic")
    if trip.unusual:
        status, color = f"Heavier than usual (+{spoken_minutes(trip.excess_s)})", "#c53030"
    else:
        status, color = ("Normal traffic", "#2f855a") if trip.live else ("Traffic unknown", "#718096")

    boxes = []
    if closing or hours_text:
        boxes.append('<div class="box"><strong>Hours</strong>'
                     + (f'<div class="hot">{e(closing)}</div>' if closing else "")
                     + (f"<div>{e(hours_text)}</div>" if hours_text else "") + "</div>")
    if trip.incidents:
        items = "".join(f"<li>{e(spoken_incident(i))}</li>" for i in trip.incidents[:3])
        boxes.append(f'<div class="box"><strong>On the way</strong><ul>{items}</ul></div>')
    if trip.steps:
        items = "".join(f"<li><span>{e(t)}</span><small>{_step_distance(m)}</small></li>" if m >= 10
                        else f"<li><span>{e(t)}</span></li>" for t, m in trip.steps[:60])
        boxes.append(f'<div class="box"><strong>Directions</strong><ol class="steps">{items}</ol></div>')
    phone_html = (f'<a class="phone" href="tel:{re.sub(r"[^0-9+]", "", phone)}">{e(phone)}</a>'
                  if phone else "")
    map_html = (f'<img class="map" alt="Route map" src="data:image/png;base64,{base64.b64encode(map_png).decode()}">'
                if map_png else "")
    where = "" if dest.private else e(address or describe(dest))
    sub = " · ".join(x for x in (where, phone_html) if x)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Directions to {name}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 16px; background: #f7fafc; color: #1a202c; }}
  .card {{ background: #fff; border-radius: 12px; padding: 20px; box-shadow: 0 4px 6px rgba(0,0,0,.1); max-width: 480px; margin: 0 auto; }}
  h2 {{ margin: 0 0 6px; }}
  .desc {{ color: #718096; margin-bottom: 16px; font-size: 15px; }}
  .phone {{ color: inherit; }}
  .tag {{ display: inline-block; padding: 4px 10px; border-radius: 9999px; font-size: 13px; font-weight: 600; color: #fff; background: {color}; margin-bottom: 16px; }}
  .stats {{ display: flex; gap: 12px; margin-bottom: 16px; }}
  .stat {{ flex: 1; background: #edf2f7; padding: 12px; border-radius: 8px; text-align: center; }}
  .val {{ font-size: 20px; font-weight: bold; }}
  .lbl {{ font-size: 12px; color: #718096; text-transform: uppercase; margin-top: 4px; }}
  .map {{ width: 100%; height: auto; border-radius: 8px; margin-bottom: 16px; display: block; }}
  .box {{ background: #edf2f7; padding: 12px; border-radius: 8px; margin-bottom: 16px; font-size: 14px; }}
  .box strong {{ display: block; margin-bottom: 6px; }}
  .hot {{ font-weight: 600; margin-bottom: 4px; }}
  ul, ol {{ margin: 0; padding-left: 20px; }}
  .steps li {{ padding: 4px 0; }}
  .steps small {{ color: #718096; margin-left: 6px; white-space: nowrap; }}
  .launch {{ display: block; padding: 16px; text-align: center; border-radius: 10px; font-weight: bold; font-size: 18px; text-decoration: none; background: #2b6cb0; color: #fff; margin: 4px 0 10px; }}
  .btn-row {{ display: flex; gap: 10px; }}
  .btn {{ flex: 1; padding: 12px; text-align: center; border-radius: 8px; font-weight: bold; text-decoration: none; }}
  .btn-apple {{ background: #000; color: #fff; }}
  .btn-google {{ background: #4285f4; color: #fff; }}
  .asof {{ color: #a0aec0; font-size: 12px; text-align: center; margin-top: 14px; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #1a202c; color: #f7fafc; }} .card {{ background: #2d3748; }}
    .stat, .box {{ background: #4a5568; }} .btn-apple {{ background: #f7fafc; color: #000; }}
  }}
</style>
</head>
<body>
<div class="card">
  <h2>{name}</h2>
  <div class="desc">{sub}</div>
  <div class="tag">{e(status)}</div>
  {map_html}
  <div class="stats">
    <div class="stat"><div class="val">{spoken_minutes(trip.seconds)}</div><div class="lbl">Drive · {usual}</div></div>
    <div class="stat"><div class="val">{trip.miles:.1f} mi</div><div class="lbl">Distance</div></div>
  </div>
  {"".join(boxes)}
  <a href="{escape(urls['geo'])}" class="launch">Launch in Maps</a>
  <div class="btn-row">
    <a href="{escape(urls['apple'])}" class="btn btn-apple">Apple Maps</a>
    <a href="{escape(urls['google'])}" class="btn btn-google">Google Maps</a>
  </div>
  <div class="asof">From home, as of {now.strftime("%-I:%M %p").lower()}</div>
</div>
</body>
</html>
"""


class CommuteProvider:
    def __init__(self, tomtom_key: str | None = None, places: Places | None = None,
                 photon: Photon | None = None, router: Router | None = None,
                 transtar: TranStar | None = None) -> None:
        self.photon = photon or Photon()
        self.places = places or Places(geocode=lambda a: self.photon.geocode(a))
        self.resolver = Resolver(self.photon, self.places, settings.COMMUTE_ROAD_ALIASES)
        self.router = router or Router(tomtom_key)
        self.transtar = transtar if transtar is not None else (
            TranStar(settings.COMMUTE_TIMEOUT) if settings.COMMUTE_TRANSTAR else None)
        self.last_trip: tuple[Place, Trip] | None = None
        self.last_trip_at = 0.0
        self._auto_sent: dict[str, float] = {}   # place key -> when its route last went to the phone
        self._probe = ThreadPoolExecutor(1, thread_name_prefix="phone-probe")

    def _note_drive(self, dest: Place, trip: Trip | None) -> None:
        if trip is not None:
            self.__dict__.setdefault("_drives", {})[(dest.lat, dest.lon)] = (trip.seconds, time.time())

    def drive_minutes(self, dest: Place, max_age: float = 900) -> int | None:
        """Minutes of the last drive worked out to `dest`, if recent (a map
        pin's "9 min")."""
        hit = self.__dict__.get("_drives", {}).get((dest.lat, dest.lon))
        if hit is None or time.time() - hit[1] > max_age:
            return None
        return max(1, round(hit[0] / 60))

    def drive_seconds(self, lat: float, lon: float) -> float | None:
        """Home → a point (the airport), with live traffic where there is
        some. For the flight tracker's leave-by time; nothing is spoken here."""
        route = self.router.route(self.places.home(), Place("airport", lat, lon, kind="place"))
        if route is None:
            return None
        traffic = self.transtar.along(route.points) if self.transtar and route.points else None
        return combine(route, traffic).seconds

    def _remember(self, dest: Place, trip: Trip, alts=()) -> None:
        from . import focus
        self.last_trip, self.last_trip_at = (dest, trip), time.time()
        self._note_drive(dest, trip)
        # "What time do they close?" next means this place (focus.py).
        focus.set("place", dest.label or dest.name, dest, "commute", alts=[a for a in alts if a is not None])

    # Store trips ("how long to Lowe's") also go to the phone when it's there.
    _AUTO_KINDS = ("eta", "nearest", "closing_check")

    def answer(self, req: CommuteRequest) -> Reply | None:
        """None = no place by that name; the caller lets the LLM have it."""
        return self._with_auto_send(req.kind, lambda: self._answer(req))

    def choose(self, pending: dict, text: str) -> Reply | None:
        """The answer to "which one?" — None if `text` isn't one."""
        return self._with_auto_send(pending.get("kind", ""), lambda: self._choose(pending, text))

    def _with_auto_send(self, kind: str, fn) -> Reply | None:
        from . import localsend
        probe = None
        if kind in self._AUTO_KINDS and settings.LOCALSEND_AUTO_SEND and localsend.configured():
            client = localsend.LocalSendClient()
            probe = self._probe.submit(client.resolve)   # runs while the route is fetched
        before = self.last_trip_at
        reply = fn()
        if probe is None or reply is None or reply.pending or self.last_trip_at == before:
            return reply
        dest, trip = self.last_trip
        key = f"{dest.name}|{dest.lat:.4f},{dest.lon:.4f}"
        if dest.private or dest.kind != "poi" or time.time() - self._auto_sent.get(key, 0) < 1800:
            return reply
        try:
            ip = probe.result(timeout=0.5)
        except Exception:
            ip = ""
        if ip and localsend.deliver(lambda: self.directions_files(dest, trip), "route card",
                                    _Resolved(client, ip)):
            self._auto_sent[key] = time.time()
            reply.text += " I'm sending the route and map to your phone."
        return reply

    def send_reply(self, dest_text: str) -> Reply:
        """"Send directions to my phone" (the last trip) / "... to Lowe's to my phone"."""
        from . import localsend
        if dest_text:
            status, val = self.resolver.resolve(dest_text, nearest=True)
            if status == "home":
                return Reply("You're already home.")
            if status == "none":
                log.info("commute: no place found for %r", dest_text)
                return Reply(f"I couldn't find {dest_text} to send directions.")
            dest = val[0] if status == "nearest" else (val[1][0] if status == "ask" else val)
        else:
            if self.last_trip is None or time.time() - self.last_trip_at > 3600:
                return Reply("Where would you like directions to?")
            dest = self.last_trip[0]
        if not localsend.configured():
            return Reply(localsend.NOT_SET_UP)
        label = dest.label or dest.name
        prior = self.last_trip[1] if self.last_trip and self.last_trip[0] is dest else None
        if not self.send_directions(dest, prior):
            return Reply(localsend.UNREACHABLE)
        return Reply(f"I'm sending directions to {label} to your phone.")

    def _answer(self, req: CommuteRequest) -> Reply | None:
        if req.kind == "area":
            return self.area_report(req.dest)
        if req.kind == "nearest":
            status, val = self.resolver.resolve(req.dest, nearest=True)
            if status == "home":
                return Reply("You're already home.")
            if status == "none":
                log.info("commute: no place found for %r", req.dest)
                return None
            primary, runner_up = val if status == "nearest" else (val, None)
            return self.nearest_reply(primary, runner_up)
        if req.kind == "closing_check":
            status, val = self.resolver.resolve(req.dest, nearest=True)
            if status == "home":
                return Reply("You're already home.")
            if status == "none":
                log.info("commute: no place found for %r", req.dest)
                return None
            dest = val[0] if status == "nearest" else (val[1][0] if status == "ask" else val)
            return self.closing_reply(dest)
        if req.kind == "send_directions":
            return self.send_reply(req.dest)
        status, val = self.resolver.resolve(req.dest)
        if status == "home":
            return Reply("You're already home.")
        if status == "none":
            log.info("commute: no place found for %r", req.dest)
            return None
        if status == "ask":
            name, opts = val
            log.info("commute: %d %s nearby, asking which", len(opts), name or "places by that name")
            return Reply(ask_text(name, opts),
                         pending={"options": [asdict(p) for p in opts], "kind": req.kind})
        reply = self.trip_reply(val, req.kind)
        if val.note:
            reply.text = f"{val.note} {reply.text}"
        return reply

    def nearest_reply(self, primary: Place, runner_up: Place | None) -> Reply:
        home = self.places.home()
        route1 = self.router.route(home, primary)
        if route1 is None:
            return Reply("I couldn't get directions right now.")
        traffic1 = self.transtar.along(route1.points) if self.transtar and route1.points else None
        trip1 = combine(route1, traffic1)
        eta1 = spoken_minutes(trip1.seconds)
        dist1 = spoken_miles(trip1.miles)
        desc1 = describe(primary)
        name = primary.name
        where1 = f" {desc1}" if desc1 else ""
        lead = f"The closest {name} is{where1}, about {eta1} away ({dist1})."

        if runner_up is not None:
            route2 = self.router.route(home, runner_up)
            if route2 is not None:
                traffic2 = self.transtar.along(route2.points) if self.transtar and route2.points else None
                trip2 = combine(route2, traffic2)
                self._note_drive(runner_up, trip2)
                eta2 = spoken_minutes(trip2.seconds)
                desc2 = describe(runner_up)
                where2 = f" {desc2}" if desc2 else ""
                lead += f" The next closest is{where2}, about {eta2} away."
            elif describe(runner_up):
                lead += f" There's also one {describe(runner_up)}."

        worst = _worst_incident(trip1.incidents)
        if trip1.unusual:
            lead += f" Heads up: traffic is running about {spoken_minutes(trip1.excess_s)} slower than usual."
        elif worst and _notable(worst):
            lead += f" Heads up: there's {spoken_incident(worst)}."

        if primary.note:
            lead = f"{primary.note} {lead}"
        self._remember(primary, trip1, alts=[runner_up])
        return Reply(lead)

    def closing_reply(self, dest: Place, now: datetime | None = None) -> Reply:
        from . import hours as hours_skill
        home = self.places.home()
        route = self.router.route(home, dest)
        if route is None:
            return Reply("I couldn't get directions right now.")
        traffic = self.transtar.along(route.points) if self.transtar and route.points else None
        trip = combine(route, traffic)
        self._remember(dest, trip)
        drive_eta = spoken_minutes(trip.seconds)
        label = dest.label or dest.name

        tag = hours_skill.opening_hours(dest)
        week = hours_skill.parse_opening_hours(tag or "") if tag else None
        if not week:
            return Reply(f"It's about {drive_eta} to {label}, but I don't have their closing hours.")

        now = now or datetime.now()
        cur = hours_skill._open_span(week, now)
        if not cur:
            nxt = hours_skill._next_open(week, now)
            name = label[:1].upper() + label[1:]
            if nxt and nxt[1] == now.date():   # before opening, not after closing
                return Reply(f"{name} isn't open yet. It opens at {hours_skill._clock(nxt[0])}, "
                             f"and the drive is about {drive_eta}.")
            reopens = f" It opens at {hours_skill._clock(nxt[0])} {hours_skill._day_word(nxt[1], now.date())}." if nxt else ""
            return Reply(f"{name} is already closed today.{reopens} The drive is about {drive_eta}.")

        close_min = cur[1]
        now_min = now.hour * 60 + now.minute
        drive_min = max(1, round(trip.seconds / 60))
        arrival_min = now_min + drive_min
        margin_min = close_min - arrival_min
        close_clock = hours_skill._clock(close_min)

        name = label[:1].upper() + label[1:]
        if margin_min >= 15:
            text = (f"Yes, you'll make it. {name} closes at {close_clock}, and it's a {drive_eta} drive, "
                    f"so you'll arrive with about {spoken_minutes(margin_min * 60)} to spare.")
        elif margin_min >= 0:
            text = (f"It'll be close. {name} closes at {close_clock}, and the drive is about {drive_eta}. "
                    f"You'd arrive just {spoken_minutes(margin_min * 60)} before they close.")
        else:
            time_left = max(1, close_min - now_min)
            text = (f"You probably won't make it. The drive is about {drive_eta}, "
                    f"but {name} closes in {spoken_minutes(time_left * 60)} at {close_clock}.")

        worst = _worst_incident(trip.incidents)
        if trip.unusual:
            text += f" Traffic is running about {spoken_minutes(trip.excess_s)} slower than usual."
        elif worst and _notable(worst):
            text += f" Heads up: there's {spoken_incident(worst)}."
        return Reply(text)

    def area_report(self, road: str) -> Reply:
        """"How's traffic" / "is there traffic on I-10": TranStar around home."""
        if self.transtar is None:
            return Reply("I don't have live traffic here.")
        home = self.places.home()
        segments, incidents = self.transtar.fetch_all()
        near_km = settings.COMMUTE_AREA_RADIUS_KM
        reach = near_km * 1.5 if road else near_km
        seg_near = [s for s in segments if _km(home, Place("", *s.points[len(s.points) // 2])) <= reach]
        if not seg_near:
            return Reply("I only have live traffic for the Houston area.")
        inc_near = [i for i in incidents if _km(home, Place("", i.lat, i.lon)) <= near_km]
        where = "around you"
        if road:
            rx = road_pattern(road)
            # The segment's own road: "Bellaire from Gessner to Beltway 8-West"
            # is Bellaire, not the Beltway.
            seg_near = [s for s in seg_near if rx.search(s.name.split(" from ")[0])]
            inc_near = [i for i in incidents if rx.search(re.split(r" (?:At|Before|After|Near|@) ", i.location)[0])
                        and _km(home, Place("", i.lat, i.lon)) <= reach]
            where = f"on {_mid_sentence(road)}"
            if not seg_near and not inc_near:
                return Reply(f"I don't see {road} in the traffic data.")
        slow = sorted((s for s in seg_near if s.excess_s >= 120 and s.pct_slower >= 25),
                      key=lambda s: -s.excess_s)
        worst = _worst_incident([i for i in inc_near if i.kind == "freeway"] or inc_near)
        parts = []
        if slow:
            parts.append(f"{spoken_segment(slow[0])} is running about "
                         f"{spoken_minutes(slow[0].excess_s)} slower than usual")
        if worst:
            parts.append(f"there's {spoken_incident(worst)}")
        log.info("commute: traffic report %s — %d slow, %d incidents", where, len(slow), len(inc_near))
        if not parts:
            return Reply(f"Traffic {where} looks normal.")
        text = " and ".join(parts)
        return Reply(text[0].upper() + text[1:] + ".")

    def _choose(self, pending: dict, text: str) -> Reply | None:
        opts = [Place(**d) for d in pending["options"]]
        i = pick_answer(text, opts, self.resolver.aliases)
        if i is None:
            # A short reply right after the question is meant as the answer —
            # ask once more rather than send "the one on I-10" to the LLM.
            if pending.get("retried") or len(text.split()) > 6:
                return None
            choices = _sentence_list([f"the one {describe(p) or p.name}" for p in opts])
            return Reply(f"Sorry, which one? {choices[0].upper()}{choices[1:]}?",
                         pending={**pending, "retried": True})
        if i == "cancel":
            return Reply("Okay.")
        return self.trip_reply(opts[i], pending["kind"])

    def trip_reply(self, dest: Place, kind: str) -> Reply:
        home = self.places.home()
        route = self.router.route(home, dest)
        if route is None:
            return Reply("I couldn't get directions right now.")
        traffic = self.transtar.along(route.points) if self.transtar and route.points else None
        trip = combine(route, traffic)
        self._remember(dest, trip)
        # Favorites by name only: their whereabouts stay out of the log.
        log.info("commute: %s (%s) %.0f min, %.1f mi, excess %.0f s, live=%s, %d slow, %d incidents",
                 dest.label if not dest.private else f"favorite {dest.name!r}", route.source,
                 trip.seconds / 60, trip.miles, trip.excess_s, trip.live,
                 len(trip.slow), len(trip.incidents))
        return Reply(phrase_trip(trip, dest.label or dest.name, kind))

    def directions_files(self, dest: Place, trip: Trip | None = None, now: datetime | None = None) -> list:
        """The route card, its map and a maps shortcut, as LocalSend files.
        Routes again with turn-by-turn; `trip` (the spoken one) is the fallback."""
        from .localsend import LocalSendFile
        from . import hours as hours_skill
        from . import routemap

        now = now or datetime.now()
        route = self.router.route(self.places.home(), dest, steps=True)
        if route is not None:
            traffic = self.transtar.along(route.points) if self.transtar and route.points else None
            trip = combine(route, traffic)
        if trip is None:
            return []
        hours_text = closing = phone = ""
        if dest.osm and not dest.private:
            tag = hours_skill.opening_hours(dest)
            week = hours_skill.parse_opening_hours(tag) if tag else None
            if week:
                hours_text = hours_skill.answer("hours", dest.label or dest.name, week, now=now)
                closing = closing_line(week, trip, now)
            phone = hours_skill.phone(dest)
        try:
            png = routemap.render(trip.points, trip.segments) if trip.points else None
        except Exception:
            log.exception("routemap: render failed")
            png = None

        safe = re.sub(r"[^a-z0-9_-]+", "_", dest.name.lower()).strip("_") or "place"
        files = [LocalSendFile("nav_card", f"directions_{safe}.html",
                               render_route_card(dest, trip, hours_text, phone, closing, now, png).encode(),
                               "text/html")]
        if png:
            files.append(LocalSendFile("nav_map", f"map_{safe}.png", png, "image/png"))
        files.append(LocalSendFile("nav_url", f"open_{safe}_maps.url",
                                   render_url_shortcut(dest).encode(), "application/internet-shortcut"))
        return files

    def send_directions(self, dest: Place, trip: Trip | None = None) -> bool:
        """False = the phone didn't answer. The files are built and sent in the background."""
        from . import localsend
        return localsend.deliver(lambda: self.directions_files(dest, trip), "route card")


class _Resolved:
    """A LocalSendClient whose target was already found (the auto-send probe)."""
    def __init__(self, client, ip):
        self._c, self._ip = client, ip

    def resolve(self, timeout: float = 1.5) -> str:
        return self._ip

    def send_files(self, *a, **k):
        return self._c.send_files(*a, **k)
