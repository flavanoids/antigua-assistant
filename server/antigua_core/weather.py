"""Weather skill: Open-Meteo forecast + deterministic spoken answers.

Three orthogonal resolvers turn a transcript into an answer:

    intent   — what she asked (rain / temperature / general / umbrella / …)
    timeframe — when (now / soon / tonight / tomorrow / this Thursday / weekend / range)
    location  — where (home / a city / a region or country)

Each `phrase_*()` function is pure: forecast data + timeframe in, one spoken
sentence out. No LLM, so a weather answer cannot hallucinate, ramble, or stall.
The network lives entirely in WeatherProvider / GeocodeCache; everything below
that is unit-testable with a synthetic Forecast.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import netstatus, radar, settings
from .intents.timers import resolve_day_offset

log = logging.getLogger("antigua_core")

_GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HORIZON_DAYS = 7


# ── WMO weather codes ────────────────────────────────────────────────────────
# (spoken phrase, is_precip) — phrases are already TTS-friendly.
_WMO = {
    0: ("clear", False), 1: ("mostly clear", False), 2: ("partly cloudy", False),
    3: ("cloudy", False), 45: ("foggy", False), 48: ("foggy", False),
    51: ("drizzly", True), 53: ("drizzly", True), 55: ("drizzly", True),
    56: ("freezing drizzle", True), 57: ("freezing drizzle", True),
    61: ("light rain", True), 63: ("rain", True), 65: ("heavy rain", True),
    66: ("freezing rain", True), 67: ("freezing rain", True),
    71: ("light snow", True), 73: ("snow", True), 75: ("heavy snow", True),
    77: ("snow", True), 80: ("rain showers", True), 81: ("rain showers", True),
    82: ("heavy showers", True), 85: ("snow showers", True), 86: ("snow showers", True),
    95: ("thunderstorms", True), 96: ("thunderstorms", True), 99: ("thunderstorms", True),
}


def _wmo_desc(code) -> str:
    return _WMO.get(int(code or 0), ("unsettled", False))[0]


def _wmo_is_precip(code) -> bool:
    return _WMO.get(int(code or 0), ("", False))[1]


def _precip_noun(code) -> str:
    c = int(code or 0)
    if c in (71, 73, 75, 77, 85, 86):
        return "snow"
    if c in (95, 96, 99):
        return "storms"
    return "rain"


# ── US state → representative city (Open-Meteo geocoding has no reliable ADM1
# entries for US states, so "weather in Hawaii" needs a lookup table). ────────
_US_STATES = {
    "alabama": ("Birmingham", 33.52, -86.81), "alaska": ("Anchorage", 61.22, -149.90),
    "arizona": ("Phoenix", 33.45, -112.07), "arkansas": ("Little Rock", 34.75, -92.29),
    "california": ("Los Angeles", 34.05, -118.24), "colorado": ("Denver", 39.74, -104.98),
    "connecticut": ("Hartford", 41.76, -72.69), "delaware": ("Wilmington", 39.75, -75.55),
    "florida": ("Miami", 25.76, -80.19), "georgia": ("Atlanta", 33.75, -84.39),
    "hawaii": ("Honolulu", 21.31, -157.86), "idaho": ("Boise", 43.62, -116.20),
    "illinois": ("Chicago", 41.85, -87.65), "indiana": ("Indianapolis", 39.77, -86.16),
    "iowa": ("Des Moines", 41.60, -93.61), "kansas": ("Wichita", 37.69, -97.34),
    "kentucky": ("Louisville", 38.25, -85.76), "louisiana": ("New Orleans", 29.95, -90.07),
    "maine": ("Portland", 43.66, -70.26), "maryland": ("Baltimore", 39.29, -76.61),
    "massachusetts": ("Boston", 42.36, -71.06), "michigan": ("Detroit", 42.33, -83.05),
    "minnesota": ("Minneapolis", 44.98, -93.27), "mississippi": ("Jackson", 32.30, -90.18),
    "missouri": ("Kansas City", 39.10, -94.58), "montana": ("Billings", 45.78, -108.50),
    "nebraska": ("Omaha", 41.26, -95.93), "nevada": ("Las Vegas", 36.17, -115.14),
    "new hampshire": ("Manchester", 42.99, -71.46), "new jersey": ("Newark", 40.74, -74.17),
    "new mexico": ("Albuquerque", 35.08, -106.65), "new york": ("New York City", 40.71, -74.01),
    "north carolina": ("Charlotte", 35.23, -80.84), "north dakota": ("Fargo", 46.88, -96.79),
    "ohio": ("Columbus", 39.96, -83.00), "oklahoma": ("Oklahoma City", 35.47, -97.52),
    "oregon": ("Portland", 45.52, -122.68), "pennsylvania": ("Philadelphia", 39.95, -75.16),
    "rhode island": ("Providence", 41.82, -71.41), "south carolina": ("Columbia", 34.00, -81.03),
    "south dakota": ("Sioux Falls", 43.55, -96.70), "tennessee": ("Nashville", 36.16, -86.78),
    "texas": ("Houston", 29.76, -95.37), "utah": ("Salt Lake City", 40.76, -111.89),
    "vermont": ("Burlington", 44.48, -73.21), "virginia": ("Virginia Beach", 36.85, -75.98),
    "washington": ("Seattle", 47.61, -122.33), "west virginia": ("Charleston", 38.35, -81.63),
    "wisconsin": ("Milwaukee", 43.04, -87.91), "wyoming": ("Cheyenne", 41.14, -104.82),
}


# ── Data model ──────────────────────────────────────────────────────────────


@dataclass
class Location:
    lat: float
    lon: float
    tz: str = "America/Chicago"
    spoken: str = ""       # how the answer names the place ("Denver", "Guatemala City")
    kind: str = "home"     # home | city | region
    is_us: bool = True


@dataclass
class Conditions:
    temp_f: int
    feels_f: int
    humidity: int
    wind_mph: int
    code: int


@dataclass
class Day:
    d: date
    high_f: int
    low_f: int
    code: int
    rain_pct: int
    sunrise: str = ""   # "6:48 AM"
    sunset: str = ""
    uv_max: float = 0.0
    wind_max: int = 0       # mph
    gust_max: int = 0
    dew_max: int = 0        # °F: what "humid" means to a person


@dataclass
class Hour:
    dt: datetime        # location-local, naive
    temp_f: int
    rain_pct: int
    code: int


@dataclass
class Forecast:
    location: Location
    tz: str
    current: Conditions
    hourly: list[Hour]
    days: list[Day]                       # today first, HORIZON_DAYS long
    yesterday: Day | None = None
    fetched_at: float = field(default_factory=time.time)
    stale: bool = False

    def day_for(self, d: date) -> Day | None:
        return next((x for x in self.days if x.d == d), None)


# ── Timeframe resolver ──────────────────────────────────────────────────────


@dataclass
class Timeframe:
    kind: str            # current | hourly | day | range | beyond
    label: str           # spoken ("this afternoon", "Thursday", "this weekend")
    start: datetime | None = None    # for hourly
    end: datetime | None = None
    day: date | None = None          # for day
    days: list[date] = field(default_factory=list)   # for range
    days_out: int = 0                 # max horizon distance, drives hedging


# Hours past 23 run into the next morning: "tonight" ends at 6 AM, so its low
# is the overnight low, not 11 PM's temperature.
_PART_HOURS = {
    "morning": (6, 11), "afternoon": (12, 17), "evening": (18, 21),
    "night": (18, 30), "tonight": (18, 30),
}
_SOON_RE = re.compile(
    r"\b(right now|in a bit|in a moment|soon|shortly|"
    r"in (?:the )?next (?:hour|couple hours|few hours)|later today|"
    r"rest of (?:the|today)|this hour)\b", re.IGNORECASE)
_WEEKEND_RE = re.compile(r"\b(this |next |the )?weekend\b", re.IGNORECASE)
_WEEK_RE = re.compile(r"\b(this week|rest of the week|next few days|coming days|"
                      r"next couple(?: of)? days|next (\d+) days)\b", re.IGNORECASE)
_IN_N_DAYS_RE = re.compile(r"\bin (\d+) days?\b", re.IGNORECASE)
_DOW = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DOW_RE = re.compile(r"\b(?:this |next |on |coming )?(" + "|".join(_DOW) + r")\b", re.IGNORECASE)


_MONTH_RE = re.compile(
    r"\b(?:in|for|during)\s+(january|february|march|april|may|june|july|"
    r"august|september|october|november|december)\b|\b(next|this)\s+month\b",
    re.IGNORECASE)
_SEASON_RE = re.compile(r"\b(?:this |next |in (?:the )?)(spring|summer|fall|autumn|winter)\b",
                        re.IGNORECASE)


def resolve_timeframe(text: str, now: datetime) -> Timeframe:
    """Map a transcript + current local time to a concrete window."""
    t = text.lower()
    today = now.date()

    # Seasonal / month-out questions are past the forecast horizon.
    m = _MONTH_RE.search(t) or _SEASON_RE.search(t)
    if m:
        return Timeframe("beyond", next((g for g in m.groups() if g), "then"), days_out=99)

    # "in N days" / "in 3 days"
    m = _IN_N_DAYS_RE.search(t)
    if m:
        n = int(m.group(1))
        if n > HORIZON_DAYS:
            return Timeframe("beyond", f"in {n} days", days_out=n)
        return Timeframe("day", _day_label(today, today + timedelta(days=n), now),
                         day=today + timedelta(days=n), days_out=n)

    # weekend
    m = _WEEKEND_RE.search(t)
    if m:
        which = (m.group(1) or "this").strip().lower()
        sat = today + timedelta(days=(5 - today.weekday()) % 7)
        if today.weekday() >= 5 and which != "next":   # already the weekend
            sat = today - timedelta(days=today.weekday() - 5)
        if which == "next":
            sat = sat + timedelta(days=7)
        days = [sat, sat + timedelta(days=1)]
        days_out = (days[-1] - today).days
        if days_out > HORIZON_DAYS:
            return Timeframe("beyond", f"{which} weekend", days_out=days_out)
        return Timeframe("range", f"{which} weekend" if which != "this" else "this weekend",
                         days=days, days_out=days_out)

    # multi-day ranges
    m = _WEEK_RE.search(t)
    if m:
        n = int(m.group(2)) if m.group(2) else (
            (6 - today.weekday()) if "week" in m.group(1) else 3)
        n = max(1, min(n, HORIZON_DAYS))
        days = [today + timedelta(days=i) for i in range(n + 1)]
        return Timeframe("range", _range_label(m.group(1)), days=days, days_out=n)

    # named weekday
    m = _DOW_RE.search(t)
    if m:
        offset = resolve_day_offset(m.group(1), now)
        if offset is not None:
            # "next Thursday" pushes a week out only when that stays in range.
            if re.search(r"\bnext\b", t[max(0, m.start() - 6):m.start()]) \
                    and offset + 7 <= HORIZON_DAYS:
                offset += 7
            d = today + timedelta(days=offset)
            if offset > HORIZON_DAYS:
                return Timeframe("beyond", m.group(1).title(), days_out=offset)
            part = _part_in(t)
            if part and offset <= 1:
                return _hourly_tf(now, d, part, offset)
            return Timeframe("day", _day_label(today, d, now), day=d, days_out=offset)

    # tomorrow (+ optional part of day)
    if "tomorrow" in t:
        d = today + timedelta(days=1)
        part = _part_in(t)
        if part:
            return _hourly_tf(now, d, part, 1)
        return Timeframe("day", "tomorrow", day=d, days_out=1)

    # tonight / this evening / this afternoon / this morning. A part of the day
    # already over ("in the morning", asked at 3 PM) means tomorrow's — unless
    # they said "this morning".
    part = _part_in(t)
    if part:
        if part in ("morning", "afternoon") and now.hour > _PART_HOURS[part][1] \
                and not re.search(rf"\bthis\s+{part}\b", t):
            return _hourly_tf(now, today + timedelta(days=1), part, 1)
        return _hourly_tf(now, today, part, 0)

    # soon / later today / rest of the day
    if _SOON_RE.search(t):
        if re.search(r"\b(later today|rest of (?:the|today))\b", t):
            end = now.replace(hour=23, minute=59, second=0, microsecond=0)
            return Timeframe("hourly", "later today", start=now, end=end, days_out=0)
        return Timeframe("hourly", "in the next few hours", start=now,
                         end=now + timedelta(hours=3), days_out=0)

    # explicit "today"
    if re.search(r"\btoday\b", t):
        return Timeframe("day", "today", day=today, days_out=0)

    return Timeframe("current", "right now", days_out=0)


def _part_in(t: str) -> str | None:
    for part in ("morning", "afternoon", "evening", "tonight", "night"):
        if re.search(rf"\b{part}\b", t):
            return "night" if part in ("tonight", "night") else part
    return None


def _hourly_tf(now: datetime, d: date, part: str, days_out: int) -> Timeframe:
    lo, hi = _PART_HOURS[part]
    midnight = datetime.combine(d, datetime.min.time())
    start = midnight + timedelta(hours=lo)
    end = midnight + timedelta(hours=hi)
    if days_out == 0 and now.hour > lo:
        start = now.replace(minute=0, second=0, microsecond=0)
    label = ("tonight" if part == "night" and days_out == 0 else
             f"{'tomorrow ' if days_out == 1 else 'this '}{part}"
             if part != "night" else
             ("tomorrow night" if days_out == 1 else "tonight"))
    return Timeframe("hourly", label, start=start, end=end, days_out=days_out)


def _day_label(today: date, d: date, now: datetime) -> str:
    delta = (d - today).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    return d.strftime("%A")


def _range_label(g: str) -> str:
    g = (g or "").strip().lower()
    if "rest of the week" in g:
        return "the rest of the week"
    if g in ("this week",):
        return "this week"
    return "the next few days"


# ── Phrasing helpers ────────────────────────────────────────────────────────


def _round5(n) -> int:
    return int(round(float(n) / 5.0) * 5)


def _hedge(days_out: int) -> str:
    """Confidence-graded lead-in. Flat for 0-2 days, softened beyond."""
    if days_out <= 3:
        return ""
    if days_out <= 5:
        return "it looks like "
    return "early signs point to "


def _band(feels_f: int) -> str:
    if feels_f >= 95:
        return "sweltering"
    if feels_f >= 85:
        return "hot"
    if feels_f >= 72:
        return "warm"
    if feels_f >= 60:
        return "mild"
    if feels_f >= 45:
        return "chilly"
    if feels_f >= 32:
        return "cold"
    return "freezing"


def _hours_in(fc: Forecast, tf: Timeframe) -> list[Hour]:
    if tf.start and tf.end:
        return [h for h in fc.hourly if tf.start <= h.dt <= tf.end]
    if tf.day:
        return [h for h in fc.hourly if h.dt.date() == tf.day]
    return []


def _rain_verdict(pct: int) -> str:
    likely = settings.WEATHER_RAIN_LIKELY_PCT
    slight = settings.WEATHER_RAIN_SLIGHT_PCT
    if pct >= likely:
        return "likely"
    if pct >= slight:
        return "possible"
    return "unlikely"


def _fmt_hour(dt: datetime) -> str:
    if dt.hour == 12 and dt.minute == 0:
        return "noon"
    if dt.hour == 0 and dt.minute == 0:
        return "midnight"
    return dt.strftime("%-I %p")


def _fmt_hour_minute(dt: datetime) -> str:
    if dt.minute == 0:
        return _fmt_hour(dt)
    return dt.strftime("%-I:%M %p")


# ── phrase_* : forecast + timeframe -> one spoken sentence ───────────────────


def phrase_current(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    c = fc.current
    today = fc.days[0] if fc.days else None
    desc = _wmo_desc(c.code)
    s = f"It's {c.temp_f} and {desc} right now"
    if today and now.hour < 15:
        s += f", heading for a high near {_round5(today.high_f)}"
    elif today:
        s += f", with a low tonight around {_round5(today.low_f)}"
    return s + "."


def _radar_grid(radar_assessment):
    return getattr(radar_assessment, "grid", None) if radar_assessment else None


def _raining_now(fc: Forecast | None, radar_assessment) -> bool:
    """The radar mosaic at the house when there is one; the model's current
    weather code (an hourly guess) only without it."""
    g = _radar_grid(radar_assessment)
    if g is not None:
        return g.raining_here
    return bool((fc and _wmo_is_precip(fc.current.code))
                or (radar_assessment and radar_assessment.overhead))


def phrase_rain(fc: Forecast, tf: Timeframe, now: datetime, radar_assessment=None) -> str:
    if tf.kind == "current":
        g = _radar_grid(radar_assessment)
        if _raining_now(fc, radar_assessment):
            if g is not None:
                return f"Yes, {radar.classify_intensity(g.here_dbz)} is falling here right now."
            return "Yes, it's coming down right now."
        if g is not None and g.arrival_min is not None and g.arrival_min <= 60:
            return (f"Not yet — {radar.classify_intensity(g.arrival_dbz)} on radar should reach us "
                    f"{radar._fmt_eta(g.arrival_min)}.")
        near = [h for h in fc.hourly if 0 <= (h.dt - now).total_seconds() <= 7200]
        rest = [h for h in fc.hourly if now <= h.dt and h.dt.date() == now.date()]
        near_pct = max((h.rain_pct for h in near), default=0)
        if _rain_verdict(near_pct) != "unlikely":
            lead = "Yes" if _rain_verdict(near_pct) == "likely" else "Maybe"
            return f"{lead} — rain's {_rain_verdict(near_pct)} within the hour, around {near_pct} percent."
        later = max(rest, key=lambda h: h.rain_pct, default=None)
        if later and _rain_verdict(later.rain_pct) != "unlikely":
            return (f"Dry right now, but rain's {_rain_verdict(later.rain_pct)} later, "
                    f"around {_fmt_hour(later.dt)}, about {later.rain_pct} percent.")
        nxt = next((h for h in fc.hourly if h.dt.date() > now.date()
                    and h.rain_pct >= settings.WEATHER_RAIN_SLIGHT_PCT
                    and h.dt - now <= timedelta(hours=48)), None)
        if nxt:
            return (f"Not today, it looks dry for the rest of the day. The next chance is "
                    f"{_when(nxt.dt, now)}, about {nxt.rain_pct} percent.")
        return "No, it looks dry for the rest of the day."

    if tf.kind == "range":
        wet = _wettest_day(fc, tf.days)
        h = _hedge(tf.days_out)
        if wet is None or wet[1] < settings.WEATHER_RAIN_SLIGHT_PCT:
            return f"{h.capitalize()}{tf.label} looks dry.".replace("  ", " ")
        day, pct = wet
        name = "today" if day.d == now.date() else day.d.strftime("%A")
        noun = _precip_noun(day.code)
        if pct >= settings.WEATHER_RAIN_LIKELY_PCT:
            return (f"{h.capitalize()}{name} is the wet one, around {pct} percent. "
                    f"The other days look drier.").replace("  ", " ")
        return (f"{h.capitalize()}mostly dry, with the best chance of {noun} {name}, "
                f"about {pct} percent.").replace("  ", " ")

    if tf.kind == "hourly":
        hrs = _hours_in(fc, tf)
        if hrs:
            peak = max(hrs, key=lambda h: h.rain_pct)
            v = _rain_verdict(peak.rain_pct)
            if v == "unlikely":
                return f"Probably not — under {settings.WEATHER_RAIN_SLIGHT_PCT} percent through {tf.label}."
            when = _fmt_hour(peak.dt)
            lead = "Yes" if v == "likely" else "Maybe"
            return f"{lead} — the best chance {tf.label} is around {when}, about {peak.rain_pct} percent."
        # fall through to the day summary

    # day
    day = fc.day_for(tf.day) if tf.day else (fc.days[0] if fc.days else None)
    if day is None:
        return "I don't have the forecast for that day."
    v = _rain_verdict(day.rain_pct)
    h = _hedge(tf.days_out)
    noun = _precip_noun(day.code)
    if v == "unlikely":
        odds = f", only about {day.rain_pct} percent" if day.rain_pct else ""  # not "about 0 percent"
        return f"{h.capitalize()}{tf.label} looks dry{odds}.".replace("  ", " ")
    lead = "Yes" if v == "likely" else "Maybe"
    return f"{lead}, {h}{tf.label} has about a {day.rain_pct} percent chance of {noun}.".replace("  ", " ")


def phrase_rain_start(fc: Forecast | None, tf: Timeframe, now: datetime, radar_assessment=None) -> str:
    """Answer 'what time is the rain going to start?' / 'when does it start raining?'.

    Today's answer comes from radar when rain is on its way to the house: the
    mosaic's arrival time, or (no mosaic) a tracked cell that will actually
    hit — never one that only passes nearby."""
    today = not tf.day or tf.day == now.date()
    if today and _raining_now(fc, radar_assessment):
        return "It's already raining here."
    g = _radar_grid(radar_assessment)
    eta = dbz = None
    if g is not None and g.arrival_min is not None:
        eta, dbz = g.arrival_min, g.arrival_dbz
    elif g is None and radar_assessment and radar_assessment.will_hit:
        cell = radar_assessment.will_hit[0]
        eta, dbz = cell.eta_minutes, cell.dbz
    if today and eta is not None:
        cat = radar.classify_intensity(dbz).capitalize()
        if eta <= 5:
            return f"{cat} is arriving right now."
        mins = max(5, int(round(eta / 5.0)) * 5)
        return f"{cat} is on its way on radar, about {mins} minutes out, around {_fmt_hour_minute(now + timedelta(minutes=eta))}."

    if fc is None:
        return "Radar is clear — no rain is approaching right now."

    if tf.day and tf.day != now.date():
        hrs = [h for h in fc.hourly if h.dt.date() == tf.day]
        rain_hr = next((h for h in hrs if _rain_verdict(h.rain_pct) != "unlikely" or _wmo_is_precip(h.code)), None)
        name = "Tomorrow" if tf.day == now.date() + timedelta(days=1) else tf.day.strftime("%A")
        if rain_hr:
            return f"{name}, rain is expected to start around {_fmt_hour(rain_hr.dt)}, about {rain_hr.rain_pct} percent chance."
        return f"{name} looks dry — no rain is expected."

    upcoming = [h for h in fc.hourly if h.dt >= now]
    rain_hr = next((h for h in upcoming if _rain_verdict(h.rain_pct) != "unlikely" or _wmo_is_precip(h.code)), None)
    if rain_hr:
        when = _fmt_hour(rain_hr.dt)
        if rain_hr.dt.date() == now.date():
            return f"Rain is expected to start today around {when}, about {rain_hr.rain_pct} percent chance."
        name = "tomorrow" if rain_hr.dt.date() == now.date() + timedelta(days=1) else rain_hr.dt.strftime("%A")
        return f"No rain is expected today. The next chance of rain is {name} around {when}, about {rain_hr.rain_pct} percent."

    return "No rain is expected for the rest of the day or tomorrow."


def phrase_rain_stop(fc: Forecast, tf: Timeframe, now: datetime, radar_assessment=None) -> str:
    """Answer 'what time is the rain going to stop?' / 'when does it stop raining?'."""
    if tf.day and tf.day != now.date():
        hrs = [h for h in fc.hourly if h.dt.date() == tf.day]
        rain_hrs = [h for h in hrs if _rain_verdict(h.rain_pct) != "unlikely" or _wmo_is_precip(h.code)]
        name = "Tomorrow" if tf.day == now.date() + timedelta(days=1) else tf.day.strftime("%A")
        if not rain_hrs:
            return f"{name} looks dry — no rain is expected."
        last_rain = rain_hrs[-1]
        stop_hr = next((h for h in hrs if h.dt > last_rain.dt and _rain_verdict(h.rain_pct) == "unlikely" and not _wmo_is_precip(h.code)), None)
        if stop_hr:
            return f"{name}, the rain should clear up around {_fmt_hour(stop_hr.dt)}."
        return f"{name}, rain is expected through the evening."

    is_raining = _raining_now(fc, radar_assessment)
    today_hrs = [h for h in fc.hourly if h.dt >= now and h.dt.date() == now.date()]
    g = _radar_grid(radar_assessment)

    if is_raining and g is not None and g.stop_min is not None and not g.stop_open:
        mins = max(5, int(round(g.stop_min / 5.0)) * 5)
        return (f"Radar shows it letting up in about {mins} minutes, "
                f"around {_fmt_hour_minute(now + timedelta(minutes=g.stop_min))}.")
    if is_raining:
        stop_hr = next((h for h in today_hrs if _rain_verdict(h.rain_pct) == "unlikely" and not _wmo_is_precip(h.code)), None)
        if stop_hr:
            return f"The rain should clear up around {_fmt_hour(stop_hr.dt)}."
        return "Rain looks likely to continue through the rest of the day."

    rain_hrs = [h for h in today_hrs if _rain_verdict(h.rain_pct) != "unlikely" or _wmo_is_precip(h.code)]
    if rain_hrs:
        first_rain = rain_hrs[0]
        last_rain = rain_hrs[-1]
        stop_hr = next((h for h in today_hrs if h.dt > last_rain.dt and _rain_verdict(h.rain_pct) == "unlikely" and not _wmo_is_precip(h.code)), None)
        start_str = _fmt_hour(first_rain.dt)
        if stop_hr:
            stop_str = _fmt_hour(stop_hr.dt)
            return f"It is not raining right now. Rain is expected later between {start_str} and {stop_str}."
        return f"It is not raining right now, but rain is expected starting around {start_str} through the evening."

    return "It is not raining right now, and no rain is expected today."


def phrase_general(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    if tf.kind == "current":
        return phrase_current(fc, tf, now)
    if tf.kind == "range":
        return phrase_range(fc, tf, now)
    if tf.kind == "hourly":
        hrs = _hours_in(fc, tf)
        if hrs:
            codes = [h.code for h in hrs]
            desc = _wmo_desc(max(set(codes), key=codes.count))
            return f"{tf.label.capitalize()}: {desc}, {_shape(hrs)}."
    day = fc.day_for(tf.day) if tf.day else (fc.days[0] if fc.days else None)
    if day is None:
        return "I don't have that day's forecast yet."
    h = _hedge(tf.days_out)
    rain = ""
    if day.rain_pct >= settings.WEATHER_RAIN_SLIGHT_PCT:
        rain = f", {day.rain_pct} percent chance of rain"
    return (f"{h.capitalize()}{tf.label}: {_wmo_desc(day.code)}, high near "
            f"{_round5(day.high_f)}, low around {_round5(day.low_f)}{rain}.").replace("  ", " ")


def phrase_range(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    days = [fc.day_for(d) for d in tf.days]
    days = [d for d in days if d]
    if not days:
        return "I don't have the forecast that far out."
    if len(days) <= 2:
        parts = []
        for d in days:
            name = "today" if d.d == now.date() else (
                "tomorrow" if d.d == now.date() + timedelta(days=1) else d.d.strftime("%A"))
            parts.append(f"{name} {_wmo_desc(d.code)}, near {_round5(d.high_f)}")
        return _sentence_join(parts) + "."
    highs = [d.high_f for d in days]
    wet = _wettest_day(fc, tf.days)
    warm_trend = "warming up" if highs[-1] - highs[0] >= 8 else (
        "cooling off" if highs[0] - highs[-1] >= 8 else "steady")
    h = _hedge(tf.days_out)
    base = f"{h.capitalize()}{tf.label}: {warm_trend}, highs in the {_round5(sum(highs)//len(highs))}s".replace("  ", " ")
    if wet and wet[1] >= settings.WEATHER_RAIN_SLIGHT_PCT:
        wname = "today" if wet[0].d == now.date() else wet[0].d.strftime("%A")
        return base + f", with rain most likely {wname}."
    return base + ", staying mostly dry."


def phrase_umbrella(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    # "Do I need an umbrella?" with no timeframe means today, not this instant.
    label = "today" if tf.kind == "current" else tf.label
    day = _reference_day(fc, tf, now)
    pct = day.rain_pct if day else 0
    if tf.kind == "hourly":
        hrs = _hours_in(fc, tf)
        if hrs:
            pct = max(h.rain_pct for h in hrs)
    if pct >= settings.WEATHER_RAIN_LIKELY_PCT:
        return f"Yes, I'd take one — rain's likely {label}, around {pct} percent."
    if pct >= settings.WEATHER_RAIN_SLIGHT_PCT:
        return f"Maybe keep one handy — about a {pct} percent chance {label}."
    return f"No, you should be fine {label}."


def phrase_sunset(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    day = _reference_day(fc, tf, now) or (fc.days[0] if fc.days else None)
    if not day or not day.sunset:
        return "I don't have the sunset time right now."
    when = "tonight" if day.d == now.date() else tf.label
    return f"Sunset {when} is at {day.sunset}."


def phrase_sunrise(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    day = _reference_day(fc, tf, now) or (fc.days[0] if fc.days else None)
    if not day or not day.sunrise:
        return "I don't have the sunrise time right now."
    return f"Sunrise is at {day.sunrise}."


def phrase_compare_yesterday(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    y = fc.yesterday
    today = fc.days[0] if fc.days else None
    if not y or not today:
        return "I don't have yesterday's numbers to compare."
    diff = today.high_f - y.high_f
    if abs(diff) <= 2:
        return f"About the same as yesterday, near {_round5(today.high_f)}."
    word = "warmer" if diff > 0 else "cooler"
    return f"About {abs(diff)} degrees {word} than yesterday, near {_round5(today.high_f)}."


# ── Temperature, wind and humidity talk ─────────────────────────────────────
#
# "Is it going to get cold tomorrow", "when does it warm up", "how hot is it
# going to be tonight": answered from the hourly forecast, for the end of the
# range that was asked about, and honestly when the answer is "not very".

_SPREAD_F = 4             # under this, a window is "steady" rather than "X to Y"
_TREND_F = 8              # a day-to-day change in highs that counts as warming/cooling
_SAME_F = 3               # within this, two days are "about the same"
_PLANT_RISK_F = 36        # close enough to freezing to cover tender plants
_COLD_F = 50              # where "cold" starts when nothing else is named
_NICE_LOW_F = 60          # a "nice" day: dry, highs between these
_HOT_DAY_F = 90           # a day too hot to call nice
_HOT_NOW_F = 85           # feels-like too hot to call nice right now
_SHORTS_F = 75            # shorts weather
_SHORTS_MAYBE_F = 68      # borderline
_STAYS_WARM_F = 72        # warm even at the coolest hour
_FEELS_NOTE_F = 4         # feels-like this far from the air temperature is worth saying
_BUNDLE_MARGIN_F = 12     # this far under the jacket line: a warm coat, not a light one
_LAYER_MARGIN_F = 5       # this close over it: "maybe a light layer"
_LATE_DAY_HOUR = 16       # after this, today's high is behind us
_DAY_HOURS = range(9, 21)     # daytime, for heat and shorts
_OUT_HOURS = range(7, 23)     # hours someone is out, for a jacket
_AHEAD = timedelta(hours=18)  # "how cold will it get" looks this far ahead
_EVENING = timedelta(hours=8)  # a jacket for later today
_SPELL = timedelta(hours=18)  # after it turns cold, how long to look for the bottom
_RADAR_SOON_MIN = 60
_ETA_STEP_MIN = 5
_BREEZY_MPH = 12
_GUSTY_MPH = 30
_GUST_EXTRA_MPH = 8
_STICKY_DEW_F = 70
_MUGGY_DEW_F = 62
_HUMID_PCT = 80
_SOMEWHAT_HUMID_PCT = 60
# Hour of day → part of day. The small hours belong to the night before.
_DAYPARTS = ((3, "late"), (6, "early"), (12, "morning"), (17, "afternoon"),
             (21, "evening"), (24, "night"))


@dataclass(frozen=True)
class _Ask:
    """Which side of the thermometer a question is about, and where it starts."""

    side: str    # cold | hot
    thr: int     # °F: below it (cold) or at/above it (hot) counts
    word: str    # how to say it: freezing, cold, chilly, hot, warm


# First match wins, so "freeze" is tested before "cold". Plants and pipes are
# freeze questions ("do I need to cover the plants").
_TEMP_WORDS = (
    (re.compile(r"\b(?:freez\w*|frost\w*|below\s+freezing|plants|faucets?|pipes)\b",
                re.IGNORECASE), _Ask("cold", 32, "freezing")),
    (re.compile(r"\b(?:cold\w*|bundle)\b", re.IGNORECASE), _Ask("cold", _COLD_F, "cold")),
    (re.compile(r"\b(?:chill\w*|cool|cooler|nippy|brisk|sweater)\b", re.IGNORECASE),
     _Ask("cold", 60, "chilly")),
    (re.compile(r"\b(?:hot|hotter|heat|scorch\w*|swelter\w*|boiling)\b", re.IGNORECASE),
     _Ask("hot", 85, "hot")),
    (re.compile(r"\b(?:warm|warmer|shorts)\b", re.IGNORECASE), _Ask("hot", 72, "warm")),
)
# A question about later, not this moment: "is it going to get cold".
_FUTURE_VERB_RE = re.compile(r"\b(?:going\s+to|gonna|will|supposed\s+to|get|turn|'ll)\b",
                             re.IGNORECASE)
_LOW_SLANT_RE = re.compile(r"\b(?:low|lowest|cold\w*|cool\w*|chill\w*|drop|down\s+to|freez\w*)\b",
                           re.IGNORECASE)
_HIGH_SLANT_RE = re.compile(r"\b(?:high|highest|hot\w*|warm\w*|top\s+out|heat)\b", re.IGNORECASE)
_YESTERDAY_RE = re.compile(r"\byesterday\b", re.IGNORECASE)
_PAST_TODAY_RE = re.compile(r"\b(?:did|was)\b.*\btoday\b|\btoday\b.*\b(?:did|was)\b",
                            re.IGNORECASE)
_WHEN_RE = re.compile(r"\bwhen\b", re.IGNORECASE)
_WARM_WORD_RE = re.compile(r"\b(?:warm\w*|hot\w*|heat)\b", re.IGNORECASE)
_HOT_WORD_RE = re.compile(r"\b(?:hot|heat)\b", re.IGNORECASE)
_DAY_WORD_RE = re.compile(r"\b(?:day|days|afternoon)\b", re.IGNORECASE)
_NIGHT_WORD_RE = re.compile(r"\b(?:night|morning|low)\b", re.IGNORECASE)
_YES_NO_RE = re.compile(r"\s*(?:is|will|are|does)\b", re.IGNORECASE)
_MISMATCH = {"hot": "It won't be hot", "warm": "It won't be very warm",
             "cold": "It won't really get cold", "chilly": "It won't be very chilly",
             "freezing": "No freeze"}
_ARRIVAL_NOUN = {"freezing": "The first freeze", "cold": "The real cold", "chilly": "The chill",
                 "hot": "The heat", "warm": "The warm-up"}


def _temp_word(text: str) -> _Ask:
    """The temperature a question names; "cold" when it names none."""
    return next((ask for pat, ask in _TEMP_WORDS if pat.search(text)),
                _Ask("cold", _COLD_F, "cold"))


def _names_temp(text: str) -> bool:
    return any(pat.search(text) for pat, _ in _TEMP_WORDS)


def _slant(text: str) -> str:
    """Which end of the range was asked about: low, high, or neither."""
    if _LOW_SLANT_RE.search(text):
        return "low"
    return "high" if _HIGH_SLANT_RE.search(text) else ""


def _past(value: int, ask: _Ask) -> bool:
    """Whether a temperature is on the asked-about side of the line."""
    return value < ask.thr if ask.side == "cold" else value >= ask.thr


def _toward(side: str) -> str:
    return "down to" if side == "cold" else "up to"


def _temp_of(h: Hour) -> int:
    return h.temp_f


def _extreme(hours: list[Hour], side: str) -> Hour:
    return min(hours, key=_temp_of) if side == "cold" else max(hours, key=_temp_of)


def _first_cross(hours: list[Hour], ask: _Ask) -> Hour | None:
    return next((h for h in hours if _past(h.temp_f, ask)), None)


def _future(hours: list[Hour], now: datetime) -> list[Hour]:
    """The hours from the current one on."""
    start = now.replace(minute=0, second=0, microsecond=0)
    return [h for h in hours if h.dt >= start]


def _day_name(d: date, now: datetime) -> str:
    delta = (d - now.date()).days
    if delta == 0:
        return "today"
    return "tomorrow" if delta == 1 else d.strftime("%A")


def _night_name(d: date, now: datetime) -> str:
    """'tonight', 'tomorrow night', 'Saturday night' for the night that starts on d."""
    delta = (d - now.date()).days
    if delta <= 0:
        return "tonight"
    return "tomorrow night" if delta == 1 else f"{d.strftime('%A')} night"


def _when(dt: datetime, now: datetime, *, clock: bool = True) -> str:
    """Speak an hour relative to now.

    'tonight around 11 PM', 'late Saturday night, around 1 AM', 'early Monday
    morning', 'tomorrow afternoon around 2 PM'. Without clock, no time of day.
    """
    part = next(name for end, name in _DAYPARTS if dt.hour < end)
    at = f"around {_fmt_hour(dt)}" if clock else ""
    if part == "late":
        night = _night_name(dt.date() - timedelta(days=1), now)
        if dt.hour == 0:
            return f"{night} {at}".strip()
        return f"late {night}, {at}" if clock else f"late {night}"
    if part == "early":
        days = (dt.date() - now.date()).days
        name = "this" if days == 0 else _day_name(dt.date(), now)
        return f"early {name} morning, {at}" if clock else f"early {name} morning"
    if dt.date() == now.date():
        lead = "tonight" if part == "night" else f"this {part}"
    else:
        lead = f"{_day_name(dt.date(), now)} {part}"
    return f"{lead} {at}".strip()


def _temp_window(fc: Forecast, tf: Timeframe, now: datetime) -> list[Hour]:
    """The future hours a temperature question covers.

    A day runs 6 AM to 6 AM, so its night counts; no timeframe means the whole
    forecast.
    """
    if tf.kind == "hourly":
        return _future(_hours_in(fc, tf), now)
    if tf.kind == "day" and tf.day:
        start = datetime.combine(tf.day, datetime.min.time()) + timedelta(hours=6)
        end = start + timedelta(hours=24)
    elif tf.kind == "range" and tf.days:
        start = datetime.combine(tf.days[0], datetime.min.time())
        end = datetime.combine(tf.days[-1], datetime.min.time()) + timedelta(hours=30)
    else:
        return _future(fc.hourly, now)
    return [h for h in _future(fc.hourly, now) if start <= h.dt <= end]


def _shape(hours: list[Hour]) -> str:
    """How the temperature moves through a window: 'about 70 at 6 PM, cooling to 58 by 6 AM'."""
    first, last = hours[0], hours[-1]
    lo, hi = _extreme(hours, "cold"), _extreme(hours, "hot")
    if hi.temp_f - lo.temp_f < _SPREAD_F:
        return f"steady around {hi.temp_f}"
    if first.temp_f >= last.temp_f:
        return (f"about {first.temp_f} at {_fmt_hour(first.dt)}, cooling to around "
                f"{lo.temp_f} by {_fmt_hour(lo.dt)}")
    return f"from {lo.temp_f} up to about {hi.temp_f} by {_fmt_hour(hi.dt)}"


def _later_cross(fc: Forecast, after: datetime, ask: _Ask, now: datetime) -> str:
    """' The real cold comes Saturday night, down to about 38.' if it comes after the window."""
    later = [h for h in fc.hourly if h.dt > after]
    first = _first_cross(later, ask)
    if first is None:
        return ""
    peak = _extreme([h for h in later if h.dt <= first.dt + _SPELL], ask.side)
    return (f" {_ARRIVAL_NOUN[ask.word]} comes {_when(first.dt, now, clock=False)}, "
            f"{_toward(ask.side)} about {peak.temp_f}.")


# ── "How cold will it get tonight?" / "What's the high tomorrow?" ──


def phrase_temp(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer how hot or cold it is or will be, for the end of the range asked about.

    "How hot is it going to be tonight" on a chilly night says it won't be hot.
    """
    slant = _slant(text)
    past = _temp_past(fc, now, text, slant)
    if past:
        return past
    if tf.kind == "current":
        return _temp_now(fc, now, text, slant)
    if tf.kind == "hourly":
        hrs = _future(_hours_in(fc, tf), now)
        if hrs:
            return _temp_hours(hrs, tf.label, text, slant)
    if tf.kind == "range" and tf.days:
        return _temp_range(fc, tf, now, slant)
    return _temp_day(fc, tf, now, text)


def _temp_past(fc: Forecast, now: datetime, text: str, slant: str) -> str | None:
    """'How hot was it yesterday?' / 'How hot did it get today?', else None."""
    if _YESTERDAY_RE.search(text) and fc.yesterday:
        y = fc.yesterday
        return f"Yesterday got up to {y.high_f} and down to {y.low_f}."
    if not (_PAST_TODAY_RE.search(text) and fc.days):
        return None
    d = fc.days[0]
    if slant == "low":
        return f"This morning got down to about {d.low_f}."
    if now.hour >= _LATE_DAY_HOUR:
        return f"Today topped out around {d.high_f}."
    return f"Today's high is about {d.high_f}, and it's {fc.current.temp_f} right now."


def _temp_now(fc: Forecast, now: datetime, text: str, slant: str) -> str:
    """Right now, or "how cold will it get" with no time named (the hours ahead)."""
    c = fc.current
    if slant == "low" and _FUTURE_VERB_RE.search(text):
        hrs = [h for h in _future(fc.hourly, now) if h.dt <= now + _AHEAD]
        lo = min(hrs, key=_temp_of, default=None)
        return (f"Down to about {lo.temp_f} {_when(lo.dt, now)}." if lo
                else "I don't have the hourly forecast right now.")
    if slant == "high" and _FUTURE_VERB_RE.search(text):
        hrs = [h for h in _future(fc.hourly, now) if h.dt.date() == now.date()]
        hi = max(hrs, key=_temp_of, default=None)
        if hi and hi.temp_f > c.temp_f + 1:
            return f"Up to about {hi.temp_f} {_when(hi.dt, now)}."
        tmr = fc.day_for(now.date() + timedelta(days=1))
        more = f" Tomorrow's high is about {tmr.high_f}." if tmr else ""
        return f"It's about as warm as it gets today, {c.temp_f} right now.{more}"
    extra = f", feels like {c.feels_f}" if abs(c.feels_f - c.temp_f) >= _FEELS_NOTE_F else ""
    return f"It's {c.temp_f} out{extra}, so {_band(c.feels_f)}."


def _temp_hours(hrs: list[Hour], label: str, text: str, slant: str) -> str:
    """A part of a day: tonight, tomorrow morning, this afternoon."""
    ask = _temp_word(text)
    named = _names_temp(text)
    lo, hi = _extreme(hrs, "cold"), _extreme(hrs, "hot")
    swing = hi.temp_f - lo.temp_f >= _SPREAD_F
    if named and slant == "high" and hi.temp_f < ask.thr:
        return f"{_MISMATCH[ask.word]} {label} — {_shape(hrs)}."
    if named and slant == "low" and lo.temp_f >= ask.thr:
        band = _band(lo.temp_f)
        verdict = (f"so it stays {band}" if lo.temp_f >= _STAYS_WARM_F
                   else f"so {band} but not {ask.word}")
        only = "only " if lo.temp_f >= _STAYS_WARM_F else ""
        return (f"{label.capitalize()} it {only}drops to about {lo.temp_f} by "
                f"{_fmt_hour(lo.dt)}, {verdict}.")
    if slant == "low":
        if lo.dt == hrs[0].dt and swing:
            return (f"It starts around {lo.temp_f} {label}, then warms to {hi.temp_f} "
                    f"by {_fmt_hour(hi.dt)}.")
        return f"{label.capitalize()} it drops to about {lo.temp_f} by {_fmt_hour(lo.dt)}."
    if slant == "high":
        return (f"It's warmest early on, about {hi.temp_f} at {_fmt_hour(hi.dt)}, then cools "
                f"to {lo.temp_f} {label}." if hi.dt == hrs[0].dt and swing else
                f"{label.capitalize()} it gets up to about {hi.temp_f}, "
                f"around {_fmt_hour(hi.dt)}.")
    return f"{label.capitalize()}: {_shape(hrs)}."


def _temp_range(fc: Forecast, tf: Timeframe, now: datetime, slant: str) -> str:
    """Several days: the coldest or warmest hour, or the spread of highs and lows."""
    hedge = _hedge(tf.days_out)
    hrs = _temp_window(fc, tf, now)
    if slant and hrs:
        pk = _extreme(hrs, "cold" if slant == "low" else "hot")
        which = "coldest" if slant == "low" else "warmest"
        return _cap_sentence(f"{hedge}the {which} {tf.label} is about {pk.temp_f}, "
                             f"{_when(pk.dt, now, clock=False)}.")
    days = [d for d in (fc.day_for(x) for x in tf.days) if d]
    if not days:
        return "I don't have the forecast that far out."
    lo = min(days, key=lambda d: d.low_f)
    hi = max(days, key=lambda d: d.high_f)
    return _cap_sentence(f"{hedge}{tf.label}: highs up to {hi.high_f} {_day_name(hi.d, now)}, "
                         f"lows down to {lo.low_f} {_day_name(lo.d, now)}.")


def _temp_day(fc: Forecast, tf: Timeframe, now: datetime, text: str) -> str:
    """One day: its high, its low, or both."""
    slant, ask, named = _slant(text), _temp_word(text), _names_temp(text)
    day = fc.day_for(tf.day) if tf.day else (fc.days[0] if fc.days else None)
    if day is None:
        return "I don't have that day's forecast."
    label, hedge = tf.label, _hedge(tf.days_out)
    if named and slant == "high" and day.high_f < ask.thr:
        return f"{_MISMATCH[ask.word]} {label} — the high's only about {day.high_f}."
    if named and slant == "low" and day.low_f >= ask.thr:
        return f"{_MISMATCH[ask.word]} {label} — the low's about {day.low_f}."
    if day.d == now.date() and slant:
        # Today's low is behind us by morning; "the low today" means tonight's.
        return (phrase_temp(fc, _hourly_tf(now, now.date(), "night", 0), now, text)
                if slant == "low" else f"Today's high is about {day.high_f}.")
    if slant:
        which, val, other, oval = (("low", day.low_f, "high", day.high_f) if slant == "low"
                                   else ("high", day.high_f, "low", day.low_f))
        return _cap_sentence(f"{hedge}{label}'s {which} is about {val}, "
                             f"with a {other} near {oval}.")
    return _cap_sentence(f"{hedge}{label} tops out near {_round5(day.high_f)}, "
                         f"down to about {_round5(day.low_f)}.")


# ── "Do I need a jacket?" / "Is it warm enough for shorts?" ──


def phrase_jacket(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    """Answer 'do I need a jacket' for now and the hours you'd be out, not one number."""
    if tf.kind == "current":
        return _jacket_now(fc, now)
    hrs, label = _jacket_hours(fc, tf, now)
    if hrs:
        return _jacket_window(hrs, label)
    day = _reference_day(fc, tf, now)
    return _jacket_feels(day.low_f if day else fc.current.feels_f, label)


def _jacket_feels(feels: int, when: str) -> str:
    thresh = settings.WEATHER_JACKET_BELOW_F
    if feels < thresh - _BUNDLE_MARGIN_F:
        return f"Yes, bundle up — it's {_band(feels)} {when}, around {feels}."
    if feels < thresh:
        return f"A light one — it's about {feels} {when}."
    return f"No, it's {_band(feels)} {when}, around {feels}."


def _jacket_now(fc: Forecast, now: datetime) -> str:
    """Right now, and whether it turns jacket weather in the next few hours."""
    feels = fc.current.feels_f
    thresh = settings.WEATHER_JACKET_BELOW_F
    later = [h for h in fc.hourly if now < h.dt <= now + _EVENING]
    lo = min(later, key=_temp_of, default=None)
    if feels >= thresh and lo and lo.temp_f < thresh:
        return (f"Not right now, it's {fc.current.temp_f}, but it drops to about {lo.temp_f} "
                f"{_when(lo.dt, now)}, so bring one if you'll be out.")
    return _jacket_feels(feels, "right now")


def _out_hours(fc: Forecast, d: date, now: datetime) -> list[Hour]:
    return [h for h in _future(fc.hourly, now) if h.dt.date() == d and h.dt.hour in _OUT_HOURS]


def _jacket_hours(fc: Forecast, tf: Timeframe, now: datetime) -> tuple[list[Hour], str]:
    """The hours a jacket question covers; a weekend means its coldest day."""
    if tf.kind == "range" and tf.days:
        days = [x for x in (fc.day_for(dd) for dd in tf.days) if x]
        if days:
            d = min(days, key=lambda x: x.high_f)
            return _out_hours(fc, d.d, now), _day_name(d.d, now)
    if tf.kind == "hourly":
        return _future(_hours_in(fc, tf), now), tf.label
    day = _reference_day(fc, tf, now)
    return (_out_hours(fc, day.d, now) if day else []), tf.label


def _jacket_window(hrs: list[Hour], label: str) -> str:
    thresh = settings.WEATHER_JACKET_BELOW_F
    bundle = thresh - _BUNDLE_MARGIN_F
    lo, hi = _extreme(hrs, "cold"), _extreme(hrs, "hot")
    if hi.temp_f < bundle:
        return f"Yes, bundle up — {label} stays {_band(hi.temp_f)}, {lo.temp_f} to {hi.temp_f}."
    if lo.temp_f < bundle and hi.temp_f >= thresh:
        return (f"For the morning, yes — it starts near {lo.temp_f} but warms to {hi.temp_f} "
                f"by {_fmt_hour(hi.dt)}." if lo.dt < hi.dt else
                f"Yes, by evening — it drops to about {lo.temp_f} by {_fmt_hour(lo.dt)}.")
    if lo.temp_f < thresh:
        kind = "Yes, a warm one" if lo.temp_f < bundle else "A light one"
        return f"{kind} — {label} gets down to about {lo.temp_f}."
    if lo.temp_f < thresh + _LAYER_MARGIN_F:
        return f"Probably not — the coolest {label} is about {lo.temp_f}, so maybe a light layer."
    return f"No, {label} stays {_band(lo.temp_f)}, {lo.temp_f} to {hi.temp_f}."


def phrase_shorts(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'is it warm enough for shorts tomorrow' or 'when's it shorts weather'."""
    if _WHEN_RE.search(text):
        return _shorts_when(fc, now)
    if tf.kind == "current":
        hrs = [h for h in _future(fc.hourly, now) if h.dt <= now + timedelta(hours=6)]
        label = "the rest of today"
    else:
        d = _reference_day(fc, tf, now)
        hrs = [h for h in fc.hourly if d and h.dt.date() == d.d and h.dt.hour in _DAY_HOURS]
        label = tf.label
    if not hrs:
        return "I don't have the hourly forecast for that."
    lo, hi = _extreme(hrs, "cold").temp_f, _extreme(hrs, "hot").temp_f
    if lo >= _STAYS_WARM_F:
        return f"Yes, it stays warm {label}, {lo} to {hi}."
    if hi >= _SHORTS_F:
        return f"Mostly — it gets up to {hi}, but it's {lo} at the coolest."
    return (f"Borderline — it tops out around {hi} {label}." if hi >= _SHORTS_MAYBE_F
            else f"No, {label} only gets up to {hi}.")


def _shorts_when(fc: Forecast, now: datetime) -> str:
    ahead = _future(fc.hourly, now)
    warm = next((h for h in ahead if h.dt.hour in _DAY_HOURS and h.temp_f >= _SHORTS_F), None)
    if warm:
        return (f"It should be shorts weather {_when(warm.dt, now, clock=False)}, "
                f"up to about {warm.temp_f}.")
    pk = max(ahead, key=_temp_of, default=None)
    if pk is None:
        return "I don't have the hourly forecast right now."
    return f"Not this week — the warmest is about {pk.temp_f}, {_when(pk.dt, now, clock=False)}."


# ── "Is it going to get cold tomorrow?" / "Will it freeze this week?" ──


def phrase_temp_check(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer yes or no to 'is it going to get cold', with the numbers that decide it."""
    ask = _temp_word(text)
    if tf.kind == "current" and not _FUTURE_VERB_RE.search(text) and ask.word != "freezing":
        return _check_now(fc, now, ask)
    hours = _temp_window(fc, tf, now)
    if ask.side == "hot" and tf.kind != "hourly":
        hours = [h for h in hours if h.dt.hour in _DAY_HOURS]   # heat is a daytime question
    if not hours:
        return _check_day(fc, tf, now, ask)
    if _past(_extreme(hours, ask.side).temp_f, ask):
        return _check_yes(hours, tf, now, ask)
    return _check_no(fc, hours, tf, now, ask)


def _check_now(fc: Forecast, now: datetime, ask: _Ask) -> str:
    """'Is it cold out?' — the air now, and the drop tonight if it's coming."""
    c = fc.current
    if _past(c.feels_f, ask):
        feels = f", feels like {c.feels_f}" if abs(c.feels_f - c.temp_f) >= _FEELS_NOTE_F else ""
        return f"Yes, it's {_band(c.feels_f)} out — {c.temp_f} right now{feels}."
    note = ""
    if ask.side == "cold":
        lo = min((h for h in fc.hourly if now < h.dt <= now + _AHEAD), key=_temp_of, default=None)
        if lo and _past(lo.temp_f, ask):
            note = f", but it drops to about {lo.temp_f} {_when(lo.dt, now, clock=False)}"
    return f"Not really, it's {c.temp_f} and {_band(c.feels_f)} right now{note}."


def _check_day(fc: Forecast, tf: Timeframe, now: datetime, ask: _Ask) -> str:
    """No hourly data for the day asked about: decide on its high or low."""
    day = _reference_day(fc, tf, now)
    if day is None:
        return "I don't have that far out yet."
    which, val = ("low", day.low_f) if ask.side == "cold" else ("high", day.high_f)
    lead = "Yes" if _past(val, ask) else "Not really"
    return _cap_sentence(f"{lead}, {_hedge(tf.days_out)}{tf.label}'s {which} is about {val}.")


def _check_yes(hours: list[Hour], tf: Timeframe, now: datetime, ask: _Ask) -> str:
    peak = _extreme(hours, ask.side)
    first = _first_cross(hours, ask)
    hedge = _hedge(tf.days_out)
    to = _toward(ask.side)
    if ask.word == "freezing":
        return (f"Yes, {hedge}it looks like a freeze — down to about {peak.temp_f} "
                f"{_when(peak.dt, now)}.")
    if tf.kind == "hourly":
        return f"Yes, {hedge}{tf.label} gets {to} about {peak.temp_f} by {_fmt_hour(peak.dt)}."
    if ask.side == "cold" and first and first.dt > now and peak.dt - first.dt >= timedelta(hours=2):
        same_night = _when(first.dt, now, clock=False) == _when(peak.dt, now, clock=False)
        by = _fmt_hour(peak.dt) if same_night else _when(peak.dt, now, clock=False)
        return (f"Yes, {hedge}it turns {ask.word} {_when(first.dt, now)}, and gets {to} "
                f"about {peak.temp_f} by {by}.")
    return f"Yes, {hedge}{to} about {peak.temp_f} {_when(peak.dt, now)}."


def _check_no(fc: Forecast, hours: list[Hour], tf: Timeframe, now: datetime, ask: _Ask) -> str:
    peak = _extreme(hours, ask.side)
    label = "this week" if tf.kind == "current" else tf.label
    hedge = _hedge(tf.days_out)
    if ask.word == "freezing":
        body = (f"No freeze {label} — the coldest is about {peak.temp_f}, "
                f"{_when(peak.dt, now, clock=False)}.")
        if peak.temp_f <= _PLANT_RISK_F:
            body += " That's close, so covering tender plants wouldn't hurt."
    elif ask.side == "cold":
        body = f"Not really, {hedge}{label} only gets down to about {peak.temp_f}."
    else:
        body = f"No, {hedge}{label} tops out around {peak.temp_f}."
    if tf.kind == "current":
        return body
    return body + _later_cross(fc, hours[-1].dt, ask, now)


# ── "When is it going to get cold?" / "When's it going to warm up?" ──


def phrase_temp_when(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'when is it going to get cold': the hour it crosses, and how far it goes."""
    ask = _temp_word(text)
    hours = _temp_window(fc, tf, now)
    if not hours:
        return "I don't have the hourly forecast for that."
    from_now = tf.kind in ("current", "range") or tf.day == now.date()
    if from_now and _past(fc.current.temp_f, ask):
        return _already(fc, hours, now, ask)
    first = _first_cross(hours, ask)
    if first is None:
        return _never(fc, hours, tf, now, ask)
    hedge = _hedge((first.dt.date() - now.date()).days)
    peak = _extreme([h for h in hours if first.dt <= h.dt <= first.dt + _SPELL], ask.side)
    if ask.word == "freezing":
        return _cap_sentence(f"{hedge}the first freeze looks like {_when(peak.dt, now)}, "
                             f"down to about {peak.temp_f}.")
    lead = f"{hedge}it turns {ask.word} {_when(first.dt, now)}"
    if abs(peak.temp_f - first.temp_f) >= _SPREAD_F:
        return _cap_sentence(f"{lead}, and gets {_toward(ask.side)} about {peak.temp_f} by "
                             f"{_when(peak.dt, now, clock=False)}.")
    edge = "under" if ask.side == "cold" else "over"
    return _cap_sentence(f"{lead}, {edge} {ask.thr}.")


def _already(fc: Forecast, hours: list[Hour], now: datetime, ask: _Ask) -> str:
    c = fc.current
    peak = _extreme([h for h in hours if h.dt <= now + _AHEAD] or hours, ask.side)
    tail = (f", and it gets {_toward(ask.side)} about {peak.temp_f} "
            f"{_when(peak.dt, now, clock=False)}" if abs(peak.temp_f - c.temp_f) >= _SAME_F else "")
    return f"It's already {ask.word} — {c.temp_f} right now{tail}."


def _never(fc: Forecast, hours: list[Hour], tf: Timeframe, now: datetime, ask: _Ask) -> str:
    """It doesn't cross in the window: say how far it does get, and when it will."""
    peak = _extreme(hours, ask.side)
    where = "this week" if tf.kind == "current" else tf.label
    at = _when(peak.dt, now, clock=False)
    if ask.word == "freezing":
        body = f"No freeze in the forecast {where} — the coldest is about {peak.temp_f}, {at}."
    else:
        which = "coldest" if ask.side == "cold" else "warmest"
        body = (f"It doesn't really get {ask.word} {where} — the {which} is about "
                f"{peak.temp_f}, {at}.")
    if tf.kind != "current":
        body += _later_cross(fc, hours[-1].dt, ask, now)
    return body


def phrase_warm_up(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'when is it going to warm up' / 'how long will it be cold'."""
    if _HOT_WORD_RE.search(text):
        return phrase_temp_when(fc, tf, now, text)
    days = fc.days
    if not days:
        return "I don't have the forecast right now."
    coldest = min(range(len(days)), key=lambda i: days[i].high_f)
    if fc.current.feels_f >= _STAYS_WARM_F and days[coldest].high_f >= _STAYS_WARM_F:
        avg = _round5(sum(d.high_f for d in days) // len(days))
        return (f"It's already warm — {fc.current.temp_f} right now, "
                f"with highs around {avg} this week.")
    back = next((d for d in days[coldest + 1:] if d.high_f >= days[coldest].high_f + _TREND_F),
                None)
    if coldest == 0 or days[coldest].high_f >= days[0].high_f - _SAME_F:
        return _warm_from_here(days, back, now)
    return _cold_spell(fc, days[coldest], back, now)


def _warm_from_here(days: list[Day], back: Day | None, now: datetime) -> str:
    """The coldest day is today (or close): the first day that's clearly warmer."""
    if back is None:
        avg = _round5(sum(d.high_f for d in days) // len(days))
        return f"Not much this week — highs stay around {avg}."
    return _cap_sentence(f"{_hedge((back.d - now.date()).days)}it warms up "
                         f"{_day_name(back.d, now)}, with a high near {back.high_f}.")


def _cold_spell(fc: Forecast, cold: Day, back: Day | None, now: datetime) -> str:
    """A cold stretch ahead: when it comes (if it isn't here), its bottom, and the way out."""
    if fc.current.feels_f >= _NICE_LOW_F:
        first = _first_cross(_future(fc.hourly, now), _Ask("cold", _COLD_F, "cold"))
        arrive = f"it turns cold {_when(first.dt, now, clock=False)}, " if first else ""
        lead = f"It's not cold yet — {arrive}bottoms out"
    else:
        lead = "It stays cold through"
    s = f"{lead} {_day_name(cold.d, now)} with a high near {cold.high_f}"
    if back:
        return s + f", then warms up to about {back.high_f} {_day_name(back.d, now)}."
    return s + ", and doesn't warm up much after that."


def phrase_cool_down(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'when is it going to cool down' / 'is it going to cool off'."""
    days = fc.days
    if not days:
        return "I don't have the forecast right now."
    yes_no = bool(_YES_NO_RE.match(text))
    drop = next((i for i in range(1, len(days)) if days[i].high_f <= days[0].high_f - _TREND_F
                 or days[i].high_f <= days[i - 1].high_f - _TREND_F), None)
    if drop is None:
        hi = _round5(sum(d.high_f for d in days) // len(days))
        return f"{'No, not' if yes_no else 'Not'} really this week — highs stay around {hi}."
    d = days[drop]
    lead = "Yes, it" if yes_no else "It"
    return _cap_sentence(f"{lead} {_hedge(drop)}cools down {_day_name(d.d, now)} — highs drop "
                         f"from {days[drop - 1].high_f} to about {d.high_f}, "
                         f"with a low near {d.low_f}.")


def phrase_compare_days(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'will it be warmer tomorrow' / 'is Sunday colder than today'."""
    d = tf.start.date() if tf.kind == "hourly" and tf.start else (tf.day or now.date())
    if d == now.date():
        d += timedelta(days=1)
    this, before = fc.day_for(d), fc.day_for(d - timedelta(days=1))
    if not this or not before:
        return "I don't have that day's forecast yet."
    name, prev = _day_name(d, now), _day_name(before.d, now)
    diff = this.high_f - before.high_f
    if abs(diff) <= _SAME_F:
        return (f"About the same — {name}'s high is near {this.high_f}, "
                f"close to {prev}'s {before.high_f}.")
    actual = "warmer" if diff > 0 else ("cooler" if abs(diff) < _TREND_F else "colder")
    size = "a bit" if abs(diff) < _TREND_F else f"about {abs(diff)} degrees"
    lead = "Yes" if (diff > 0) == bool(_WARM_WORD_RE.search(text)) else "No"
    return (f"{lead}, {name}'s {size} {actual}, with a high near {this.high_f} "
            f"after {before.high_f} {prev}.")


def phrase_extreme_day(fc: Forecast, tf: Timeframe, now: datetime, text: str = "") -> str:
    """Answer 'when's the coldest day this week' / 'what's the coldest it's going to get'."""
    days = [fc.day_for(x) for x in tf.days] if tf.kind == "range" else list(fc.days)
    days = [d for d in days if d]
    if not days:
        return "I don't have the forecast right now."
    cold = not _WARM_WORD_RE.search(text)
    hrs = _temp_window(fc, tf, now) if tf.kind == "range" else _future(fc.hourly, now)
    if not _DAY_WORD_RE.search(text) and hrs:
        pk = _extreme(hrs, "cold" if cold else "hot")
        word = "coldest" if cold else "warmest"
        return f"The {word} it gets is about {pk.temp_f}, {_when(pk.dt, now)}."
    if cold and _NIGHT_WORD_RE.search(text):
        d = min(days, key=lambda x: x.low_f)
        return f"The coldest morning looks like {_day_name(d.d, now)}, around {d.low_f}."
    d = (min if cold else max)(days, key=lambda x: x.high_f)
    word = "coldest" if cold else "warmest"
    return (f"{_day_name(d.d, now).capitalize()} looks like the {word}, "
            f"with a high near {d.high_f} and a low around {d.low_f}.")


def phrase_nice(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    """Answer 'is it going to be nice tomorrow': dry and comfortable, or why not."""
    if tf.kind == "current":
        c = fc.current
        ok = not _wmo_is_precip(c.code) and _NICE_LOW_F <= c.feels_f < _HOT_NOW_F
        return f"{'Yes' if ok else 'Not really'}, it's {c.temp_f} and {_wmo_desc(c.code)}."
    day = _reference_day(fc, tf, now)
    if day is None:
        return "I don't have that day's forecast yet."
    hedge, label = _hedge(tf.days_out), tf.label
    if day.rain_pct >= settings.WEATHER_RAIN_LIKELY_PCT:
        return _cap_sentence(f"Not really, {hedge}{label} looks wet, {day.rain_pct} percent "
                             f"chance of rain and a high near {day.high_f}.")
    if not _NICE_LOW_F <= day.high_f <= _HOT_DAY_F:
        feel = "cold" if day.high_f < _NICE_LOW_F else "hot"
        return _cap_sentence(f"Not really, {hedge}{label} is {feel}, "
                             f"with a high near {day.high_f}.")
    desc = f"{_wmo_desc(day.code)}, high near {day.high_f}"
    if day.rain_pct >= settings.WEATHER_RAIN_SLIGHT_PCT:
        return _cap_sentence(f"Mostly, {hedge}{desc}, "
                             f"with a {day.rain_pct} percent chance of rain.")
    return _cap_sentence(f"Yes, {hedge}{label} looks nice, {desc}.")


# ── Wind and humidity ──


def phrase_wind(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    """Answer 'is it windy' now, or 'is it going to be windy tomorrow' from the day's peak."""
    day = _reference_day(fc, tf, now) if tf.kind != "current" else None
    if day and (day.wind_max or day.gust_max):
        gust = (f", gusting near {day.gust_max}"
                if day.gust_max >= day.wind_max + _GUST_EXTRA_MPH else "")
        if day.wind_max >= settings.WEATHER_NOTABLE_WIND_MPH or day.gust_max >= _GUSTY_MPH:
            return f"Yes, {tf.label} looks windy, up to about {day.wind_max} miles an hour{gust}."
        if day.wind_max >= _BREEZY_MPH:
            return f"A little breezy {tf.label}, up to about {day.wind_max} miles an hour{gust}."
        return f"Not really, {tf.label} stays light, under {max(day.wind_max, 5)} miles an hour."
    w = fc.current.wind_mph
    if w >= settings.WEATHER_NOTABLE_WIND_MPH:
        return f"Breezy — wind's around {w} miles an hour."
    return f"Light wind, about {w} miles an hour."


def phrase_humid(fc: Forecast, tf: Timeframe, now: datetime) -> str:
    """Answer 'is it humid' / 'will it be muggy tomorrow' — by dew point for a day ahead."""
    if tf.kind == "current":
        return _humid_now(fc.current.humidity)
    day = _reference_day(fc, tf, now)
    if day is None or not day.dew_max:
        return "I don't have the humidity for that day."
    if day.dew_max >= _STICKY_DEW_F:
        return f"Yes, {tf.label} feels sticky, with a dew point near {day.dew_max}."
    if day.dew_max >= _MUGGY_DEW_F:
        return f"A bit muggy {tf.label}, dew point near {day.dew_max}."
    return f"No, {tf.label} feels dry, dew point around {day.dew_max}."


def _humid_now(pct: int) -> str:
    if pct >= _HUMID_PCT:
        return f"Yes, it's humid, about {pct} percent."
    if pct >= _SOMEWHAT_HUMID_PCT:
        return f"Somewhat, about {pct} percent humidity."
    return f"Not really, about {pct} percent humidity."


# ── "When's the next time it's going to rain?" ──


def phrase_rain_next(fc: Forecast, tf: Timeframe, now: datetime,
                     radar_assessment: object = None) -> str:
    """Answer 'when's the next time it's going to rain' across the whole forecast."""
    if tf.kind in ("day", "hourly") and (tf.day or tf.start):
        return phrase_rain_start(fc, tf, now, radar_assessment=radar_assessment)
    soon = _rain_soon(fc, radar_assessment)
    if soon:
        return soon
    slight = settings.WEATHER_RAIN_SLIGHT_PCT
    ahead = _future(fc.hourly, now)
    # By chance, not weather code: a lone "drizzle" hour at 7 percent isn't the next rain.
    first = next((h for h in ahead if h.rain_pct >= slight), None)
    if first is not None:
        return _rain_first(ahead, first, now)
    last = ahead[-1].dt.date() if ahead else now.date()
    day = next((d for d in fc.days if d.d > last and d.rain_pct >= slight), None)
    if day:
        return _cap_sentence(f"{_hedge((day.d - now.date()).days)}the next chance looks like "
                             f"{day.d.strftime('%A')}, about {day.rain_pct} percent.")
    return "No rain in the forecast for the next week."


def _rain_soon(fc: Forecast, radar_assessment: object) -> str | None:
    """Raining now, or rain on radar within the hour; else None."""
    if _raining_now(fc, radar_assessment):
        return "It's raining right now."
    g = _radar_grid(radar_assessment)
    if g is not None and g.arrival_min is not None and g.arrival_min <= _RADAR_SOON_MIN:
        mins = max(_ETA_STEP_MIN, round(g.arrival_min / _ETA_STEP_MIN) * _ETA_STEP_MIN)
        return (f"Soon — {radar.classify_intensity(g.arrival_dbz)} on radar should reach us "
                f"in about {mins} minutes.")
    return None


def _rain_first(ahead: list[Hour], first: Hour, now: datetime) -> str:
    s = f"The next chance of rain is {_when(first.dt, now)}, about {first.rain_pct} percent"
    if first.rain_pct >= settings.WEATHER_RAIN_LIKELY_PCT:
        return s + "."
    better = next((h for h in ahead if first.dt < h.dt <= first.dt + timedelta(hours=12)
                   and h.rain_pct >= settings.WEATHER_RAIN_LIKELY_PCT), None)
    return s + (f", and it's likely by {_fmt_hour(better.dt)}." if better else ".")


# ── phrasing utilities ──────────────────────────────────────────────────────


def _reference_day(fc: Forecast, tf: Timeframe, now: datetime) -> Day | None:
    if tf.day:
        return fc.day_for(tf.day)
    if tf.days:
        return fc.day_for(tf.days[0])
    if tf.start:
        return fc.day_for(tf.start.date())
    return fc.days[0] if fc.days else None


def _wettest_day(fc: Forecast, days: list[date]):
    cand = [(fc.day_for(d)) for d in days]
    cand = [d for d in cand if d]
    if not cand:
        return None
    top = max(cand, key=lambda d: d.rain_pct)
    return (top, top.rain_pct)


def _sentence_join(parts: list[str]) -> str:
    return ", ".join(parts[:-1]) + (f", and {parts[-1]}" if len(parts) > 1 else parts[0])


# ── Intent classifier ───────────────────────────────────────────────────────

_INTENT_PATTERNS = [
    ("compare", re.compile(r"\b(warmer|colder|cooler|hotter|hot|cold)\s+"
                           r"(?:today\s+)?than\s+(yesterday|it was)", re.IGNORECASE)),
    # Day against day: "will it be warmer tomorrow", "is Sunday colder than today".
    ("compare_days", re.compile(
        r"\b(?:warmer|colder|cooler|hotter|chillier)\b(?=.*\b(?:tomorrow|than\s+today|"
        + "|".join(_DOW) + r")\b)|\b(?:tomorrow|" + "|".join(_DOW) + r")\b.*\b(?:warmer|colder|"
        r"cooler|hotter|chillier)\b", re.IGNORECASE)),
    ("umbrella", re.compile(r"\b(umbrella|rain\s*coat|rain\s*jacket)\b", re.IGNORECASE)),
    ("extreme_day", re.compile(r"\b(?:coldest|warmest|hottest|chilliest)\b", re.IGNORECASE)),
    ("warm_up", re.compile(
        r"\b(?:warm(?:s|ing)?\s+(?:back\s+)?up|stop\s+being\s+(?:so\s+)?(?:cold|chilly)|"
        r"warm(?:er)?\s+again|stay\s+(?:cold|chilly|cool)|how\s+long\b.*\b(?:cold|chill\w*|freez\w*)|"
        r"(?:cold|chill)\s+(?:end|go\s+away|let\s+up|break)\w*|get\s+warm(?:er)?\s+again)\b",
        re.IGNORECASE)),
    ("cool_down", re.compile(
        r"\b(?:cool(?:s|ing)?\s+(?:back\s+)?(?:down|off)|stop\s+being\s+(?:so\s+)?hot|"
        r"stay\s+(?:hot|warm)|how\s+long\b.*\b(?:heat|hot)|"
        r"(?:heat|hot)\s+(?:end|go\s+away|let\s+up|break)\w*|(?:get|turn)(?:ting)?\s+(?:colder|cooler))\b",
        re.IGNORECASE)),
    ("humid", re.compile(r"\b(?:humid\w*|muggy|sticky|dew\s*point)\b", re.IGNORECASE)),
    ("shorts", re.compile(r"\b(?:shorts|warm\s+enough\s+(?:for|to)\s+"
                          r"(?:swim|go\s+swimming|the\s+pool|a\s+t-?shirt))\b",
                          re.IGNORECASE)),
    ("jacket", re.compile(r"\b(?:jackets?|coats?|sweaters?|hoodies?|sweatshirts?|layers|"
                          r"bundle\s+up|"
                          r"dress\s+warm\w*|warm\s+enough)\b", re.IGNORECASE)),
    ("temp_when", re.compile(
        r"\b(?:when|what\s+time|what\s+day)\b(?!.*\b(?:sun\s*set|sun\s*rise|rain\w*)\b).*"
        r"\b(?:cold|colder|chilly|chillier|freez\w*|frost\w*|hot|hotter|warm|warmer|cool|cooler|"
        r"cold\s+front)\b", re.IGNORECASE)),
    ("temp_check", re.compile(
        r"\b(?:is|will|was|are)\s+(?:it|tomorrow|tonight|today|the\s+weekend|this\s+weekend|"
        + "|".join(_DOW) + r")\s+(?:(?:going\s+to|gonna|supposed\s+to)\s+)?"
        r"(?:be\s+|get\s+|stay\s+|turn\s+)?(?:\w+\s+)?(?:cold|chilly|cool|hot|warm|freezing|frosty|nippy)\b|"
        r"\b(?:is|will)\s+it\s+(?:(?:going\s+to|gonna|supposed\s+to)\s+)?(?:freeze|frost)\b|"
        r"\b(?:any|a)\s+(?:freeze|frost|hard\s+freeze)\b|"
        r"\b(?:cover|protect|bring\s+in)\s+(?:the|my|our)\s+(?:plants|pipes)|"
        r"\bdrip\s+(?:the|my|our)\s+(?:faucets?|pipes)", re.IGNORECASE)),
    ("radar", re.compile(r"\b(radar|storm\s+track\w*|"
                         r"(?:is\s+there\s+|is\s+|any\s+)?rain\s+(?:coming|heading|near\s*by|close\s*by|around|approaching|on\s+the\s+way)|"
                         r"rain\s+(?:coming|heading|approaching)\s*(?:our\s+way|towards?\s+us|soon)?|"
                         r"how\s+(?:strong|hard|heavy|bad)\s+(?:is\s+the\s+rain|is\s+it\s+raining)|"
                         r"(?:will|is)\s+(?:that|the|this|a)\s+storm\s+(?:going\s+to\s+)?hit\s+us|"
                         r"(?:storm|rain)\w*.*(?:going\s+to\s+)?hit\s+us)\b", re.IGNORECASE)),
    ("rain_start", re.compile(
        r"\b(?:what\s+time|when)\s+(?:is|will|does|did)?\s*(?:the\s+)?(?:rain|it)\s+"
        r"(?:going\s+to\s+|gonna\s+)?(?:start|begin)(?:\s+(?:raining|to\s+rain))?\b|"
        r"\b(?:what\s+time|when)\s+(?:is|will|does)?\s*(?:it\s+)?(?:start|begin)\s+(?:raining|to\s+rain)\b",
        re.IGNORECASE
    )),
    ("rain_stop", re.compile(
        r"\b(?:what\s+time|when)\s+(?:is|will|does|did)?\s*(?:the\s+)?(?:rain|it)\s+"
        r"(?:going\s+to\s+|gonna\s+)?(?:stop|end|clear\s*up|let\s*up)(?:\s+(?:raining|to\s+rain))?\b|"
        r"\b(?:what\s+time|when)\s+(?:is|will|does)?\s*(?:it\s+)?(?:stop|end|let\s*up)\s+(?:raining|to\s+rain)\b|"
        r"\b(?:what\s+time|when)\s+(?:will\s+it|does\s+it|is\s+it\s+going\s+to)\s+clear\s*up\b|"
        r"\bhow\s+long\b.*\brain\w*\b",
        re.IGNORECASE
    )),
    # "When's the next time it's going to rain", "when will it rain", "what time
    # will it rain tomorrow" (a day hands over to rain_start's day answer).
    ("rain_next", re.compile(
        r"\bnext\b.*\b(?:rain\w*|showers?|storms?|wet)\b|"
        r"\b(?:rain|showers?|storms?)\s+in\s+the\s+forecast\b|"
        r"\b(?:when|what\s+time|what\s+day)\b.*\b(?:rain|showers?|storm)\b", re.IGNORECASE)),
    ("rain", re.compile(r"\b(rain|raining|rainy|drizzl\w*|pouring|showers?|storm|storms|stormy|"
                        r"thunder\w*|thunderstorm\w*|hail|snow\w*|sleet|"
                        r"chance of (?:rain|showers|storms)|wet outside)\b", re.IGNORECASE)),
    ("sunset", re.compile(r"\bsun\s*set\b|\bget\s+dark\b|\bwhen.*(dusk|nightfall)\b",
                          re.IGNORECASE)),
    ("sunrise", re.compile(r"\bsun\s*rise\b|\bwhen.*(sunup|get\s+light)\b", re.IGNORECASE)),
    ("wind", re.compile(r"\b(wind|windy|winds|breezy|breeze|gusty|gusts)\b", re.IGNORECASE)),
    ("temp", re.compile(r"\b(temperature|how hot|how warm|how cold|how chilly|how cool|how low|"
                        r"how high|hot out|high (?:today|tomorrow)|how many degrees|"
                        r"what.*(?:the )?(?:temp|degrees)|feels? like out|get\s+down\s+to|"
                        r"feel\s+like\s+(?:out|outside|tonight|tomorrow|today|this)|"
                        r"(?:the|tonight'?s|tomorrow'?s|today'?s)\s+(?:low|high)s?)\b",
                        re.IGNORECASE)),
    ("nice", re.compile(r"\b(?:is|will|are|was)\s+(?:it|tomorrow|today|tonight|the\s+weekend|"
                        + "|".join(_DOW) + r")\s+"
                        r"(?:(?:going\s+to|gonna|supposed\s+to)\s+)?(?:be\s+)?"
                        r"(?:a\s+)?(?:nice|beautiful)\b", re.IGNORECASE)),
    ("general", re.compile(r"\b(weather|forecast|nice out|nice outside|"
                           r"how.?s it (?:look|feel)ing? outside|"
                           r"what(?:'s|\s+is|\s+will)\s+(?:tomorrow|tonight|today|the\s+weekend)\s+"
                           r"(?:going\s+to\s+|gonna\s+)?(?:be\s+)?(?:look\s+)?like|"
                           r"what(?:'s|\s+is|\s+will)\s+it\s+(?:going\s+to\s+|gonna\s+)?(?:be\s+)?like\s+"
                           r"(?:out|outside|tomorrow|tonight|today|this|on)|"
                           r"how(?:'s|\s+is|\s+does)\s+(?:tomorrow|tonight|today|the\s+weekend|"
                           r"this\s+weekend|" + "|".join(_DOW) + r")\s+look\w*|"
                           r"(?:be\s+)?nice\s+(?:out|outside|tomorrow|today|tonight|this|on))\b",
                           re.IGNORECASE)),
]


def classify_weather_intent(text: str) -> str | None:
    """Return the weather intent for a transcript, or None if it isn't weather.

    Selects which phrase_*() function answers. classify._WEATHER_ROUTE_RE is the
    coarser gate that decides the turn is weather at all — keep the two in sync.
    """
    for name, pat in _INTENT_PATTERNS:
        if pat.search(text):
            return name
    return None


_INTENT_FUNCS = {
    "compare": phrase_compare_yesterday,
    "umbrella": phrase_umbrella,
    "jacket": phrase_jacket,
    "rain_start": phrase_rain_start,
    "rain_stop": phrase_rain_stop,
    "rain": phrase_rain,
    "sunset": phrase_sunset,
    "sunrise": phrase_sunrise,
    "wind": phrase_wind,
    "temp": phrase_temp,
    "general": phrase_general,
    "compare_days": phrase_compare_days,
    "extreme_day": phrase_extreme_day,
    "warm_up": phrase_warm_up,
    "cool_down": phrase_cool_down,
    "temp_when": phrase_temp_when,
    "temp_check": phrase_temp_check,
    "rain_next": phrase_rain_next,
    "shorts": phrase_shorts,
    "humid": phrase_humid,
    "nice": phrase_nice,
}
# Intents whose answer depends on the words asked ("cold" vs "freeze" vs "hot").
_TEXT_INTENTS = {"temp", "compare_days", "extreme_day", "warm_up", "cool_down",
                 "temp_when", "temp_check", "shorts"}
_RAIN_INTENTS = ("rain_start", "rain_stop", "rain", "rain_next")


# ── Location extraction ─────────────────────────────────────────────────────

_LOC_RE = re.compile(
    r"\b(?:in|for|at|around|near|over)\s+"
    r"(?:the\s+(?:city\s+of\s+|country\s+of\s+|state\s+of\s+)?)?"
    r"([A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){0,3})"
    r"(?:\s*,?\s*([A-Z][A-Za-z]+))?",
)
_LOC_STOPWORDS = {
    "here", "outside", "town", "my area", "the morning", "the afternoon",
    "the evening", "a bit", "a moment", "the next", "a few", "the week",
    "the weekend", "the day", "fahrenheit", "celsius", "the sun", "the shade",
    "general", "particular", "fact", "case", "advance",
}
_MONTHS = {"january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"}


def extract_location_query(text: str) -> tuple[str, str | None] | None:
    """Return (place, admin_hint) from 'weather in Denver' / 'rain in Portland, Maine'."""
    for m in _LOC_RE.finditer(text):
        place = m.group(1).strip()
        low = place.lower()
        if low in _LOC_STOPWORDS or low in _MONTHS or low in _DOW:
            continue
        if low in ("today", "tomorrow", "tonight", "the weekend", "a week"):
            continue
        return place, (m.group(2).strip() if m.group(2) else None)
    return None


# ── Geocoding ───────────────────────────────────────────────────────────────


class GeocodeCache:
    """Name -> Location, with persistent cache and user corrections."""

    def __init__(self, path=None):
        self._path = path or (settings.DATA_DIR / "geocode_cache.json")
        self._lock = threading.Lock()
        self._data = {"places": {}, "corrections": {}}
        self._load()

    def _load(self):
        try:
            with open(self._path) as f:
                self._data.update(json.load(f))
        except (OSError, ValueError):
            pass

    def _save(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path, "w") as f:
                json.dump(self._data, f, indent=2)
        except OSError as e:
            log.warning("geocode cache save failed: %s", e)

    def remember_correction(self, query: str, loc: Location):
        with self._lock:
            self._data["corrections"][query.lower().strip()] = _loc_to_dict(loc)
            self._save()

    def resolve(self, place: str, admin_hint: str | None = None):
        """Return (Location, ambiguous) — ambiguous is a (name_a, name_b) tuple
        when two candidates are close and no hint disambiguates."""
        key = place.lower().strip()
        with self._lock:
            if key in self._data["corrections"]:
                return _loc_from_dict(self._data["corrections"][key]), None
            if not admin_hint and key in self._data["places"]:
                return _loc_from_dict(self._data["places"][key]), None

        # US state shortcut
        if key in _US_STATES:
            city, lat, lon = _US_STATES[key]
            loc = Location(lat, lon, _tz_guess(lon), city, "city", True)
            self._store(key, loc)
            return loc, None

        results = self._geo_lookup(place, admin_hint)
        if not results:
            return None, None

        if admin_hint:
            h = admin_hint.lower()
            results = [r for r in results
                       if h in (r.get("admin1", "") or "").lower()
                       or h in (r.get("country", "") or "").lower()] or results

        top = results[0]
        # near-tie? second candidate with comparable population in another region
        if (len(results) > 1 and not admin_hint
                and (results[1].get("population") or 0) > 0.5 * (top.get("population") or 1)
                and results[1].get("admin1") != top.get("admin1")):
            return None, (_cand_name(top), _cand_name(results[1]))

        loc = _result_to_location(top)
        self._store(key, loc)
        return loc, None

    def _store(self, key, loc: Location):
        with self._lock:
            self._data["places"][key] = _loc_to_dict(loc)
            self._save()

    def _geo_lookup(self, place, admin_hint):
        q = urllib.parse.urlencode(
            {"name": place, "count": 5, "language": "en", "format": "json"})
        try:
            with urllib.request.urlopen(f"{_GEO_URL}?{q}",
                                        timeout=settings.WEATHER_TIMEOUT) as r:
                return json.loads(r.read()).get("results", []) or []
        except Exception as e:
            log.warning("geocoding failed for %r: %s", place, e)
            return []


def _cand_name(r: dict) -> str:
    a = r.get("admin1")
    return f"{r['name']}, {a}" if a else r["name"]


def _result_to_location(r: dict) -> Location:
    fc = r.get("feature_code", "")
    is_us = (r.get("country_code") == "US") or (r.get("country") == "United States")
    kind = "region" if fc.startswith(("PCLI", "ADM1", "ADM2")) else "city"
    return Location(r["latitude"], r["longitude"],
                    r.get("timezone") or _tz_guess(r["longitude"]),
                    r["name"], kind, is_us)


def _tz_guess(lon: float) -> str:
    # Rough US fallback when the API omits a timezone.
    if lon < -115:
        return "America/Los_Angeles"
    if lon < -100:
        return "America/Denver"
    if lon < -87:
        return "America/Chicago"
    return "America/New_York"


def _loc_to_dict(loc: Location) -> dict:
    return {"lat": loc.lat, "lon": loc.lon, "tz": loc.tz,
            "spoken": loc.spoken, "kind": loc.kind, "is_us": loc.is_us}


def _loc_from_dict(d: dict) -> Location:
    return Location(d["lat"], d["lon"], d.get("tz", "America/Chicago"),
                    d.get("spoken", ""), d.get("kind", "city"), d.get("is_us", True))


# ── Weather provider (forecast fetch + cache) ───────────────────────────────


class WeatherProvider:
    def __init__(self, home: Location, geocode: GeocodeCache | None = None,
                 radar_provider: radar.RadarProvider | None = None):
        self.home = home
        self.geocode = geocode or GeocodeCache()
        self.radar = radar_provider or radar.RadarProvider(home_lat=home.lat, home_lon=home.lon)
        self._cache: dict[tuple, tuple[Forecast, float]] = {}
        self._lock = threading.Lock()
        self._ttl = settings.WEATHER_TTL
        self._inflight: dict[tuple, threading.Event] = {}  # key -> set when its fetch ends

    @staticmethod
    def _key(loc: Location) -> tuple:
        return (round(loc.lat, 2), round(loc.lon, 2))

    def get(self, loc: Location | None = None) -> Forecast | None:
        loc = loc or self.home
        k = self._key(loc)
        now = time.time()
        with self._lock:
            hit = self._cache.get(k)
        if hit:
            fc, at = hit
            if now - at >= self._ttl:
                with self._lock:
                    busy = k in self._inflight
                if not busy and netstatus.online():
                    threading.Thread(target=self._refresh_once, args=(loc,), daemon=True).start()
                if fc is not None:   # None = a failed cold fetch, retried here
                    fc.stale = now - at >= self._ttl * 4
            return fc
        return self._refresh_once(loc) if netstatus.online() else None

    _FAIL_TTL = 90

    def _refresh_once(self, loc: Location) -> Forecast | None:
        """_refresh, one fetch per location at a time. A caller arriving while
        one is in flight waits for it instead of fetching again (the prewarm
        and the answer it pre-speaks used to fetch twice every cycle)."""
        k = self._key(loc)
        with self._lock:
            done = self._inflight.get(k)
            if done is None:
                self._inflight[k] = threading.Event()
        if done is not None:
            done.wait(settings.WEATHER_TIMEOUT + 2)
            with self._lock:
                hit = self._cache.get(k)
            return hit[0] if hit else None
        try:
            return self._refresh(loc)
        finally:
            with self._lock:
                self._inflight.pop(k).set()

    def _refresh(self, loc: Location) -> Forecast | None:
        k = self._key(loc)
        try:
            fc = self._fetch(loc)
            with self._lock:
                self._cache[k] = (fc, time.time())
            log.info("weather fetched: %s %d°F", loc.spoken or "home", fc.current.temp_f)
            return fc
        except Exception as e:
            log.warning("weather fetch failed for %s: %s", loc.spoken or "home", e)
            with self._lock:
                if k in self._cache:
                    fc = self._cache[k][0]
                    fc.stale = True
                    return fc
                self._cache[k] = (None, time.time() - self._ttl + self._FAIL_TTL)
            return None

    def prewarm(self, city_names: list[str]):
        """Refresh home now, blocking, so a reply built right after reads the
        new forecast (a background refresh left the pre-spoken weather one
        fetch behind, so it rarely matched what was asked). Cities refresh
        in the background."""
        self._refresh_once(self.home)
        if getattr(self, "radar", None):
            self.radar.prewarm()
        for name in city_names or []:
            loc, _ = self.geocode.resolve(name)
            if loc:
                threading.Thread(target=self.get, args=(loc,), daemon=True).start()

    def _fetch(self, loc: Location) -> Forecast:
        params = {
            "latitude": loc.lat, "longitude": loc.lon,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                       "weather_code,wind_speed_10m",
            "hourly": "temperature_2m,precipitation_probability,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max,sunrise,sunset,uv_index_max,"
                     "wind_speed_10m_max,wind_gusts_10m_max,dew_point_2m_max",
            "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
            "precipitation_unit": "inch", "timezone": "auto",
            "forecast_days": HORIZON_DAYS, "forecast_hours": HORIZON_DAYS * 24, "past_days": 1,
        }
        url = f"{_FORECAST_URL}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=settings.WEATHER_TIMEOUT) as r:
            raw = json.loads(r.read())
        return _parse_forecast(raw, loc)


def _parse_forecast(raw: dict, loc: Location) -> Forecast:
    tz = raw.get("timezone", loc.tz)
    cur = raw["current"]
    current = Conditions(
        temp_f=round(cur["temperature_2m"]),
        feels_f=round(cur["apparent_temperature"]),
        humidity=round(cur["relative_humidity_2m"]),
        wind_mph=round(cur["wind_speed_10m"]),
        code=int(cur["weather_code"]),
    )
    hrs = raw.get("hourly", {})
    hourly = []
    for i, ts in enumerate(hrs.get("time", [])):
        hourly.append(Hour(
            dt=datetime.fromisoformat(ts),
            temp_f=round(hrs["temperature_2m"][i]),
            rain_pct=int(hrs["precipitation_probability"][i] or 0),
            code=int(hrs["weather_code"][i]),
        ))
    dl = raw.get("daily", {})
    parsed_days = []
    for i, ds in enumerate(dl.get("time", [])):
        parsed_days.append(Day(
            d=date.fromisoformat(ds),
            high_f=round(dl["temperature_2m_max"][i]),
            low_f=round(dl["temperature_2m_min"][i]),
            code=int(dl["weather_code"][i]),
            rain_pct=int(dl["precipitation_probability_max"][i] or 0),
            sunrise=_iso_to_clock(dl["sunrise"][i]),
            sunset=_iso_to_clock(dl["sunset"][i]),
            uv_max=float(dl["uv_index_max"][i] or 0),
            wind_max=round(_num(dl, "wind_speed_10m_max", i)),
            gust_max=round(_num(dl, "wind_gusts_10m_max", i)),
            dew_max=round(_num(dl, "dew_point_2m_max", i)),
        ))
    today = datetime.now(ZoneInfo(tz)).date()
    yesterday = next((d for d in parsed_days if d.d == today - timedelta(days=1)), None)
    days = [d for d in parsed_days if d.d >= today]
    return Forecast(location=loc, tz=tz, current=current, hourly=hourly,
                    days=days, yesterday=yesterday)


def _num(block: dict, key: str, i: int) -> float:
    """block[key][i] as a number, 0 when the field or the value is missing."""
    vals = block.get(key) or []
    return float(vals[i] or 0) if i < len(vals) else 0.0


def _iso_to_clock(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%-I:%M %p")
    except ValueError:
        return ""


# ── Entry point ─────────────────────────────────────────────────────────────


def now_local(tz: str) -> datetime:
    """The wall-clock time now in ``tz``, as a naive datetime (how forecasts are keyed)."""
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None)


def _loc_prefix(loc: Location, home: Location) -> str:
    if loc is home or loc.kind == "home":
        return ""
    if loc.kind == "region":
        return f"Across {loc.spoken}, "
    return f"In {loc.spoken}, "


def _cap_sentence(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s[:1].upper() + s[1:] if s else s


def answer(text: str, provider: WeatherProvider, *, now: datetime | None = None) -> str | None:
    """Full deterministic weather answer, or None if this isn't a weather turn."""
    intent = classify_weather_intent(text)
    if intent is None:
        return None

    home = provider.home
    loc = home
    lq = extract_location_query(text)
    if lq:
        resolved, ambiguous = provider.geocode.resolve(lq[0], lq[1])
        if ambiguous:
            return f"Do you mean {ambiguous[0]} or {ambiguous[1]}?"
        if resolved:
            loc = resolved
        else:
            return f"I couldn't find {lq[0]}."

    if intent == "radar":
        radar_prov = getattr(provider, "radar", None)
        assessment = radar_prov.get(loc.lat, loc.lon) if radar_prov else None
        body = radar.phrase_radar(assessment)
        if loc is not home:
            body = radar.for_elsewhere(body)
        prefix = _loc_prefix(loc, home)
        if prefix:
            body = body[:1].lower() + body[1:]
        return _cap_sentence(prefix + body)

    radar_assessment = None
    if intent in _RAIN_INTENTS:
        radar_prov = getattr(provider, "radar", None)
        radar_assessment = radar_prov.get(loc.lat, loc.lon) if radar_prov else None

    fc = provider.get(loc)
    if fc is None and intent == "rain_start" and radar_assessment is not None:
        # The forecast is down but radar answers "when does it start" for now.
        body = phrase_rain_start(None, Timeframe(kind="current", label="today"),
                                 now or now_local(home.tz), radar_assessment=radar_assessment)
        if loc is not home:
            body = radar.for_elsewhere(body)
        prefix = _loc_prefix(loc, home)
        if prefix:
            body = body[:1].lower() + body[1:]
        return _cap_sentence(prefix + body)
    if fc is None:
        where = "" if loc is home else f" for {loc.spoken}"
        return (f"I can't reach the weather service{where} right now. "
                f"Try again in a few minutes.")

    now = now or now_local(fc.tz)
    tf = resolve_timeframe(text, now)
    if tf.kind == "beyond":
        last = fc.days[-1].d.strftime("%A") if fc.days else "about a week out"
        return f"I can only see about a week ahead — want the forecast through {last}?"

    fn = _INTENT_FUNCS[intent]
    kw = ({"radar_assessment": radar_assessment} if intent in _RAIN_INTENTS
          else {"text": text} if intent in _TEXT_INTENTS else {})
    body = fn(fc, tf, now, **kw)
    if loc is not home and intent in _RAIN_INTENTS:
        body = radar.for_elsewhere(body)
    prefix = _loc_prefix(loc, home)
    if prefix:
        body = body[:1].lower() + body[1:]
    stale_note = (" (that's from before the internet went down)" if not netstatus.online()
                  else " (my data's a little old right now)" if fc.stale else "")
    return _cap_sentence(prefix + body + stale_note)


# ── LLM-prompt context ──────────────────────────────────────────────────────


def context_for_prompt(provider: WeatherProvider, transcript: str,
                       now: datetime | None = None) -> str:
    """Compact weather block for the LLM system prompt — only the location and
    window the turn is about, so there's less for a small model to stray over.
    Falls back to a plain 'unavailable' line the caller's claim guard tolerates.
    """
    loc = provider.home
    lq = extract_location_query(transcript)
    if lq:
        resolved, _ = provider.geocode.resolve(lq[0], lq[1])
        if resolved:
            loc = resolved
    fc = provider.get(loc)
    if fc is None:
        return "Current weather: unavailable."

    now = now or now_local(fc.tz)
    tf = resolve_timeframe(transcript, now)
    where = "" if loc is provider.home else f" in {loc.spoken}"
    c = fc.current
    lines = [(f"Weather{where} now: {c.temp_f}°F (feels {c.feels_f}°F), "
              f"{_wmo_desc(c.code)}, wind {c.wind_mph} mph.")]

    want_days = tf.days or ([tf.day] if tf.day else [])
    if tf.kind in ("current", "hourly") or not want_days:
        want_days = [now.date()]
    for d in want_days[:3]:
        day = fc.day_for(d)
        if day:
            lbl = _day_label(now.date(), d, now)
            lines.append(f"{lbl.capitalize()}: {_wmo_desc(day.code)}, high "
                         f"{day.high_f}°F, low {day.low_f}°F, {day.rain_pct}% rain. "
                         f"Sunrise {day.sunrise}, sunset {day.sunset}.")
    if tf.kind == "hourly":
        hrs = _hours_in(fc, tf)
        if hrs:
            peak = max(hrs, key=lambda h: h.rain_pct)
            lines.append(f"{tf.label.capitalize()}: "
                         f"{min(h.temp_f for h in hrs)}-{max(h.temp_f for h in hrs)}°F, "
                         f"rain peaks {peak.rain_pct}% around {_fmt_hour(peak.dt)}.")
    if fc.yesterday:
        lines.append(f"Yesterday's high was {fc.yesterday.high_f}°F.")
    return " ".join(lines)
