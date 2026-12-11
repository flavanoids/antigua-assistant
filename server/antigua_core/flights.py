"""Flight tracking: schedule from FlightAware's public page, live position from
adsb.lol, milestones (taxiing → took off → cruise → started down → about to
land → landed → at the gate) from the position samples.

No keys:
  FlightAware  www.flightaware.com/live/flight/<ident> (or /live/flight/id/<id>)
               embeds `trackpollBootstrap` JSON: route, gates, scheduled /
               estimated / actual gate-out, takeoff, landing, gate-in, aircraft,
               ATC callsign, and the flight number's last ~10 days + next ~2.
               Fetched rarely (see plan doc) through one shared rate limit.
  adsb.lol     api.adsb.lol/v2/callsign/<atc callsign> or /v2/hex/<hex>: live
               altitude, ground speed, vertical rate, on-ground. Needs the ATC
               callsign, which for regionals is not the ticket number
               (United Express 5xxx flies as SKW522A, RPA…), so it comes from
               FlightAware's `atcIdent`.

Plan: the flight tracker design notes.
"""

import json
import logging
import math
import re
import statistics
import threading
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger("antigua_core")

FA_BASE = "https://www.flightaware.com"
ADSB_BASE = "https://api.adsb.lol"
_UA = "Antigua-home-assistant/1.0"
FA_MIN_GAP_S = 120          # between any two FlightAware fetches
FA_BACKOFF_S = 3600         # after a 403/429/no-JSON page

_BOOT_RE = re.compile(r"trackpollBootstrap\s*=\s*(\{.*?\});\s*</script>", re.S)


# ── FlightAware ─────────────────────────────────────────────────────────────


@dataclass
class Leg:
    """One flight on one day, as FlightAware describes it. Times are epoch s."""
    flight_id: str
    ident: str                 # ICAO ident, "UAL1241"
    iata_ident: str            # "UA1241"
    atc_ident: str             # ATC callsign adsb.lol knows it by
    origin: str                # IATA
    dest: str
    origin_icao: str = ""
    dest_icao: str = ""
    origin_city: str = ""      # "Denver"
    dest_city: str = ""
    origin_coord: tuple | None = None   # (lat, lon)
    dest_coord: tuple | None = None
    origin_gate: str | None = None
    dest_gate: str | None = None
    dest_terminal: str | None = None
    baggage_claim: str | None = None
    aircraft: str = ""         # ICAO type, "B39M"
    status: str = ""           # FA flightStatus: "", "scheduled", "airborne", "arrived"...
    cancelled: bool = False
    diverted: bool = False
    hexid: str | None = None
    out: dict = field(default_factory=dict)   # gate departure {scheduled, estimated, actual}
    off: dict = field(default_factory=dict)   # takeoff
    on: dict = field(default_factory=dict)    # landing
    inn: dict = field(default_factory=dict)   # gate arrival

    def best(self, which: str) -> int | None:
        """actual, else estimated, else scheduled."""
        d = getattr(self, which)
        return d.get("actual") or d.get("estimated") or d.get("scheduled")


@dataclass
class History:
    """What this flight number usually does, from FlightAware's activity log."""
    taxi_out_s: list = field(default_factory=list)
    taxi_in_s: list = field(default_factory=list)
    arr_delay_s: list = field(default_factory=list)   # gate-in actual − scheduled

    @staticmethod
    def _med(xs):
        return statistics.median(xs) if xs else None

    @property
    def taxi_out_med(self):
        return self._med(self.taxi_out_s)

    @property
    def taxi_in_med(self):
        return self._med(self.taxi_in_s)


def _times(d) -> dict:
    return {k: v for k, v in (d or {}).items() if k in ("scheduled", "estimated", "actual") and v}


def _coord(ap: dict):
    c = ap.get("coord")
    return (c[1], c[0]) if c and len(c) == 2 else None


def parse_leg(f: dict) -> Leg:
    o, d = f.get("origin") or {}, f.get("destination") or {}
    return Leg(
        flight_id=f.get("flightId") or "",
        ident=f.get("ident") or f.get("displayIdent") or "",
        iata_ident=f.get("iataIdent") or "",
        atc_ident=f.get("atcIdent") or f.get("ident") or f.get("displayIdent") or "",
        origin=o.get("iata") or o.get("icao") or "", dest=d.get("iata") or d.get("icao") or "",
        origin_icao=o.get("icao") or "", dest_icao=d.get("icao") or "",
        origin_city=(o.get("friendlyLocation") or "").split(",")[0],
        dest_city=(d.get("friendlyLocation") or "").split(",")[0],
        origin_coord=_coord(o), dest_coord=_coord(d),
        origin_gate=o.get("gate"), dest_gate=d.get("gate"), dest_terminal=d.get("terminal"),
        baggage_claim=d.get("baggage_claim") or d.get("baggageClaim"),
        aircraft=(f.get("aircraft") or {}).get("type") or f.get("aircraftType") or "",
        status=f.get("flightStatus") or "",
        cancelled=bool(f.get("cancelled")), diverted=bool(f.get("diverted")),
        hexid=f.get("hexid"),
        out=_times(f.get("gateDepartureTimes")), off=_times(f.get("takeoffTimes")),
        on=_times(f.get("landingTimes")), inn=_times(f.get("gateArrivalTimes")),
    )


def parse_page(html: str) -> tuple[Leg, list[Leg], History] | None:
    """(the leg the page is about, every leg in its activity log, history)."""
    m = _BOOT_RE.search(html)
    if not m:
        return None
    data = json.loads(m.group(1))
    flights = list((data.get("flights") or {}).values())
    if not flights:
        return None
    main = flights[0]
    legs = [parse_leg(f) for f in (main.get("activityLog") or {}).get("flights") or []]
    hist = History()
    for lg in legs:
        go, to, la, gi = (lg.out.get("actual"), lg.off.get("actual"),
                          lg.on.get("actual"), lg.inn.get("actual"))
        if go and to and 0 < to - go < 3 * 3600:
            hist.taxi_out_s.append(to - go)
        if la and gi and 0 < gi - la < 2 * 3600:
            hist.taxi_in_s.append(gi - la)
        if gi and lg.inn.get("scheduled"):
            hist.arr_delay_s.append(gi - lg.inn["scheduled"])
    return parse_leg(main), legs, hist


def same_leg(a: str, b: str) -> bool:
    """FlightAware adds ':0' to a leg's id once it's active
    ('UAL588-1796110380-airline-628p' → '…-628p:0')."""
    return bool(a) and a.split(":", 1)[0] == b.split(":", 1)[0]


class FlightAware:
    """Polite fetcher: one shared clock across every tracked flight."""

    def __init__(self, session=None, min_gap_s=FA_MIN_GAP_S):
        self._s = session or requests.Session()
        self._s.headers["User-Agent"] = _UA
        self._lock = threading.Lock()
        self._min_gap = min_gap_s
        self._last = 0.0
        self._blocked_until = 0.0
        self.fetches = 0

    def wait_s(self) -> float:
        return max(0.0, self._last + self._min_gap - time.time(),
                   self._blocked_until - time.time())

    def fetch_leg(self, flight_id: str, wait=True) -> tuple[Leg, History] | None:
        """One leg by its FlightAware flight id ("UAL588-1796110380-airline-628p").
        Fetches the ident's page (the /live/flight/id/ URL redirects to a
        history page that refuses) and picks the leg out of it. The page's
        main flight carries ATC callsign, hex and gates; activity-log entries
        don't, so those fall back to the ident."""
        res = self.fetch(flight_id.split("-", 1)[0], wait=wait)
        if not res:
            return None
        main, legs, hist = res
        if same_leg(main.flight_id, flight_id):
            return main, hist
        for lg in legs:
            if same_leg(lg.flight_id, flight_id):
                return lg, hist
        return None

    def get_html(self, path: str, must_have: str, wait=True, min_gap: float | None = None) -> str | None:
        """One page through the shared clock. A 403/429, or a page without
        `must_have` (a captcha), rests FlightAware for an hour. `min_gap`
        shortens the clock for someone waiting on an answer."""
        with self._lock:
            w = self.wait_s() if min_gap is None else max(
                0.0, self._last + min_gap - time.time(), self._blocked_until - time.time())
            if w and not wait:
                return None
            if self._blocked_until > time.time():
                return None
            if w:
                time.sleep(w)
            self._last = time.time()
            self.fetches += 1
            try:
                r = self._s.get(FA_BASE + path, timeout=20)
            except requests.RequestException as e:
                log.warning("flights: FlightAware fetch failed (%s)", type(e).__name__)
                return None
            if r.status_code in (403, 429) or (r.ok and must_have not in r.text):
                self._blocked_until = time.time() + FA_BACKOFF_S
                log.warning("flights: FlightAware refused (%s) — backing off 1 h", r.status_code)
                return None
            return r.text if r.ok else None

    def fetch(self, ident: str, wait=True, min_gap: float | None = None):
        """Parsed page for an ident ("UAL1241"): (main leg, activity log, history)."""
        html = self.get_html(f"/live/flight/{ident}", "trackpollBootstrap", wait, min_gap)
        if html is None:
            return None
        try:
            return parse_page(html)
        except (ValueError, KeyError, TypeError):
            log.warning("flights: FlightAware page didn't parse", exc_info=True)
            return None

    def route_idents(self, origin_icao: str, dest_icao: str) -> list[str]:
        """Idents FlightAware lists for a route today, in page order."""
        html = self.get_html(f"/live/findflight?origin={origin_icao}&destination={dest_icao}",
                             "ffinder", wait=True)
        if not html:
            return []
        ids = re.findall(r"/live/flight/id/([A-Z]{3}\d{1,4}[A-Z]?)-", html)
        return list(dict.fromkeys(ids))


# ── adsb.lol ────────────────────────────────────────────────────────────────


@dataclass
class Sample:
    t: float                  # epoch s the position was current
    on_ground: bool
    alt: int | None           # baro ft; None on the ground
    gs: float | None          # kt
    rate: int | None          # ft/min
    lat: float | None
    lon: float | None
    hex: str = ""
    callsign: str = ""
    type: str = ""


def parse_ac(ac: dict, now_s: float) -> Sample:
    alt = ac.get("alt_baro")
    ground = alt == "ground"
    rate = ac.get("baro_rate", ac.get("geom_rate"))
    return Sample(
        t=now_s - float(ac.get("seen_pos", ac.get("seen", 0)) or 0),
        on_ground=ground, alt=None if ground else (int(alt) if isinstance(alt, (int, float)) else None),
        gs=ac.get("gs"), rate=None if rate is None else int(rate),
        lat=ac.get("lat"), lon=ac.get("lon"), hex=ac.get("hex") or "",
        callsign=(ac.get("flight") or "").strip(), type=ac.get("t") or "")


# Community ADS-B aggregators with the same readsb v2 JSON. Both are free and
# keyless and rate-limit per IP (adsb.lol answered 429 to 3 lookups / 30 s on
# 2026-12-03); a 429 rests that source and the next one answers.
ADSB_SOURCES = (("adsb.lol", ADSB_BASE), ("adsb.fi", "https://opendata.adsb.fi/api"))
ADSB_REST_S = 600


class ADSB:
    def __init__(self, session=None, sources=ADSB_SOURCES):
        self._s = session or requests.Session()
        self._s.headers["User-Agent"] = _UA
        self._sources = sources
        self._rest_until: dict[str, float] = {}
        self.last_source = ""
        self.limited = 0

    def lookup(self, callsign: str = "", hexid: str = "") -> tuple[Sample | None, dict | None]:
        """(sample, raw aircraft json); (None, None) when not being received.
        A hex lookup must still carry the callsign when one is given: the
        same airframe flies its next leg under another number."""
        path = f"/v2/hex/{hexid.lower()}" if hexid else f"/v2/callsign/{callsign.upper()}"
        for name, base in self._sources:
            if self._rest_until.get(name, 0) > time.time():
                continue
            try:
                r = self._s.get(base + path, timeout=15)
                if r.status_code == 429:
                    self._rest_until[name] = time.time() + ADSB_REST_S
                    self.limited += 1
                    log.info("flights: %s rate-limited us — resting it %d min", name, ADSB_REST_S // 60)
                    continue
                r.raise_for_status()
                d = r.json()
            except (requests.RequestException, ValueError) as e:
                log.debug("flights: %s failed (%s)", name, type(e).__name__)
                continue
            self.last_source = name
            acs = d.get("ac") or d.get("aircraft") or []
            if hexid and callsign:
                acs = [a for a in acs if (a.get("flight") or "").strip().upper() == callsign.upper()]
            if not acs:
                return None, None
            ac = min(acs, key=lambda a: a.get("seen", 99))
            return parse_ac(ac, (d.get("now") or time.time() * 1000) / 1000), ac
        return None, None


# ── Geometry ────────────────────────────────────────────────────────────────


def dist_nm(a, b) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 3440.065 * math.asin(math.sqrt(h))


# ── Milestones ──────────────────────────────────────────────────────────────

MILESTONES = ("taxiing", "took_off", "cruise", "descent", "approach", "landed", "at_gate")

# Tunables (Phase 0 replays set these).
TAXI_MIN_GS = 4             # kt; pushback is ~2
CRUISE_BAND_FT = 2000       # within this of the max altitude so far
CRUISE_MIN_ALT = 15000
CRUISE_HOLD_S = 240         # level that long = cruising
CRUISE_RATE = 500
DESCENT_RATE = -800         # ft/min, sustained
DESCENT_DROP_FT = 3000      # below the max altitude
DESCENT_HOLD_S = 90
APPROACH_NM = 25            # "about to land": this close…
APPROACH_ALT = 7000         # …and this low (ft above the field)
DEST_NM = 6                 # on the ground within this = at the destination
GATE_STILL_S = 120          # stopped this long after landing = at the gate
GATE_LOST_S = 300           # or signal gone this long on the ground


@dataclass
class Detector:
    """Feed samples in time order; step() returns milestones newly reached."""
    origin: tuple | None = None
    dest: tuple | None = None
    dest_elev: int = 0
    reached: dict = field(default_factory=dict)     # milestone -> epoch s
    max_alt: int = 0
    _level_since: float | None = None
    _desc_since: float | None = None
    _still_since: float | None = None
    _last_t: float = 0.0
    _last_ground_dest: bool = False

    def _hit(self, name: str, t: float, out: list):
        if name not in self.reached:
            # anything skipped (missed samples) counts as reached at the same time
            for m in MILESTONES[:MILESTONES.index(name)]:
                if m not in self.reached and m not in ("taxiing", "cruise", "descent", "approach"):
                    self.reached[m] = t
            self.reached[name] = t
            out.append(name)

    def step(self, s: Sample) -> list[str]:
        out: list[str] = []
        if s.t <= self._last_t:
            return out
        self._last_t = s.t
        airborne_seen = "took_off" in self.reached
        here = (s.lat, s.lon) if s.lat is not None else None
        to_dest = dist_nm(here, self.dest) if here and self.dest else None

        if s.on_ground:
            at_dest = to_dest is not None and to_dest < DEST_NM
            if not airborne_seen:
                if (s.gs or 0) >= TAXI_MIN_GS:
                    self._hit("taxiing", s.t, out)
            elif at_dest or "approach" in self.reached:
                self._hit("landed", s.t, out)
                self._last_ground_dest = True
                if (s.gs or 0) < 1:
                    self._still_since = self._still_since or s.t
                    if s.t - self._still_since >= GATE_STILL_S:
                        self._hit("at_gate", s.t, out)
                else:
                    self._still_since = None
            return out

        if s.alt is None:
            return out
        if (s.gs or 0) > 80:
            self._hit("took_off", s.t, out)
        self.max_alt = max(self.max_alt, s.alt)
        rate = s.rate or 0

        if "cruise" not in self.reached and s.alt >= CRUISE_MIN_ALT:
            if s.alt >= self.max_alt - CRUISE_BAND_FT and abs(rate) < CRUISE_RATE:
                self._level_since = self._level_since or s.t
                if s.t - self._level_since >= CRUISE_HOLD_S:
                    self._hit("cruise", self._level_since, out)
            else:
                self._level_since = None

        if ("descent" not in self.reached and self.max_alt >= CRUISE_MIN_ALT
                and s.alt < self.max_alt - DESCENT_DROP_FT and rate <= DESCENT_RATE
                and (to_dest is None or to_dest > APPROACH_NM)):
            self._desc_since = self._desc_since or s.t
            if s.t - self._desc_since >= DESCENT_HOLD_S:
                self._hit("descent", self._desc_since, out)
        elif rate > DESCENT_RATE / 2:
            self._desc_since = None

        if (to_dest is not None and to_dest < APPROACH_NM
                and s.alt - self.dest_elev < APPROACH_ALT and "landed" not in self.reached):
            self._hit("approach", s.t, out)
        return out

    def lost(self, now: float) -> list[str]:
        """No sample this time. Landed and silent a while = parked at the gate
        (many airliners stop transmitting there)."""
        out: list[str] = []
        if ("landed" in self.reached and "at_gate" not in self.reached
                and self._last_ground_dest and now - self._last_t >= GATE_LOST_S):
            self._hit("at_gate", self._last_t, out)
        return out
