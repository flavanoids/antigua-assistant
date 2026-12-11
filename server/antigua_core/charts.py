"""Charts on PinedaView for "graph that" and "graph the temperature this
week" (plan: the follow up context design notes, Phase 5). A skill
that answered with numbers leaves a Subject in focus ("series"); build()
fetches the numbers again and returns a Chart, whose card() is the display's
ChartTakeover and whose takeaway is the one line Antigua says. The chart
carries the rest.

Sources are the skills' own: the weather provider's forecast, Yahoo Finance
and CoinGecko (live.py), Open-Meteo air quality and pollen.com, and the AC
controller's /history for the house.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime

import requests

from . import live, settings
from .server_common import get_http_session

log = logging.getLogger("antigua_core")

MAX_POINTS = 48


@dataclass
class Subject:
    """What a chart would show. `what`: weather_week | weather_hours |
    rain_hours | market | air | pollen | indoor."""
    what: str
    label: str                      # "this week's weather", "Tesla stock"
    day: date | None = None         # weather_hours / rain_hours
    market: tuple = ()              # (kind, key) as live.market_answer takes
    today: bool = False             # market: today's trading, not the month


@dataclass
class Chart:
    title: str
    x: list[str]
    series: list[dict]              # [{"name", "values"}]
    takeaway: str
    unit: str = ""
    style: str = "line"

    def card(self) -> dict:
        # Said "80 degrees", "60 percent"; read "80°", "60%".
        shown = re.sub(r" degrees\b", "°", re.sub(r" percent\b", "%", self.takeaway))
        return {"kind": "chart", "title": self.title, "takeaway": shown,
                "unit": self.unit, "x": self.x, "series": self.series, "style": self.style}


def _hour(dt: datetime) -> str:
    return f"{dt:%-I %p}"


def _day_name(d: date, today: date) -> str:
    return "Today" if d == today else f"{d:%a}"


def _spoken_day(d: date, today: date) -> str:
    return "today" if d == today else ("tomorrow" if (d - today).days == 1 else f"{d:%A}")


def _thin(x: list, *cols: list) -> tuple:
    """Every k-th point so there are at most MAX_POINTS (the last kept)."""
    if len(x) <= MAX_POINTS:
        return (x, *cols)
    step = -(-len(x) // MAX_POINTS)
    keep = list(range(0, len(x), step))
    if keep[-1] != len(x) - 1:
        keep[-1] = len(x) - 1
    return ([x[i] for i in keep], *[[c[i] for i in keep] for c in cols])


# ── weather ──

def weather_week(fc, today: date) -> Chart | None:
    days = fc.days[:7]
    if len(days) < 2:
        return None
    hi = max(days, key=lambda d: d.high_f)
    lo = min(days, key=lambda d: d.low_f)
    takeaway = (f"Warmest {_spoken_day(hi.d, today)} at {hi.high_f} degrees, "
                f"coldest night {'tonight' if lo.d == today else _spoken_day(lo.d, today)} at {lo.low_f}.")
    return Chart("This week's temperatures", [_day_name(d.d, today) for d in days],
                 [{"name": "High", "values": [d.high_f for d in days]},
                  {"name": "Low", "values": [d.low_f for d in days]}], takeaway, unit="°")


def weather_hours(fc, day: date, now: datetime, rain: bool = False) -> Chart | None:
    hours = [h for h in fc.hourly if h.dt.date() == day and (day != now.date() or h.dt >= now.replace(minute=0, second=0, microsecond=0))]
    if len(hours) < 2:
        return None
    when = _spoken_day(day, now.date())
    x = [_hour(h.dt) for h in hours]
    if rain:
        top = max(hours, key=lambda h: h.rain_pct)
        takeaway = (f"No rain in the forecast {when}." if top.rain_pct == 0 else
                    f"Little chance of rain {when}, {top.rain_pct} percent at most." if top.rain_pct < 20 else
                    f"The best chance of rain {when} is {top.rain_pct} percent, around {_hour(top.dt)}.")
        return Chart(f"Chance of rain {when}", x, [{"name": "Rain", "values": [h.rain_pct for h in hours]}],
                     takeaway, unit="%", style="bar")
    top = max(hours, key=lambda h: h.temp_f)
    low = min(hours, key=lambda h: h.temp_f)
    takeaway = (f"It peaks at {top.temp_f} degrees around {_hour(top.dt)}"
                + (f", down to {low.temp_f} by {_hour(low.dt)}." if low.dt > top.dt else "."))
    return Chart(f"Temperature {when}", x, [{"name": "Temperature", "values": [h.temp_f for h in hours]}],
                 takeaway, unit="°")


# ── markets ──

def _yahoo(symbol: str, today: bool) -> list[tuple[datetime, float]]:
    rng = "range=1d&interval=30m" if today else "range=1mo&interval=1d"
    data = live._get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}?{rng}",
                     300 if today else 3600)
    res = (((data or {}).get("chart") or {}).get("result") or [{}])[0]
    stamps = res.get("timestamp") or []
    closes = (((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    return [(datetime.fromtimestamp(s), c) for s, c in zip(stamps, closes) if c is not None]


def _coingecko(key: str, today: bool) -> list[tuple[datetime, float]]:
    data = live._get(f"https://api.coingecko.com/api/v3/coins/{key}/market_chart?vs_currency=usd"
                     + ("&days=1" if today else "&days=30&interval=daily"), 600)
    return [(datetime.fromtimestamp(ms / 1000), p) for ms, p in (data or {}).get("prices") or []]


def market(kind: str, key: str, today: bool = False) -> Chart | None:
    if kind == "crypto":
        name = "XRP" if key == "ripple" else key.capitalize()
        points = _coingecko(key, today)
    else:
        if kind == "stock":
            hit = live._symbol(key)
            if not hit:
                return None
            symbol, company = hit
            name = f"{live._short(company)} stock"
        else:
            symbol = key
            name = {"^GSPC": "The S&P 500", "^DJI": "The Dow", "^IXIC": "The Nasdaq"}.get(key, key)
        points = _yahoo(symbol, today)
    if len(points) < 2:
        return None
    x = [_hour(t) if today else f"{t:%b} {t.day}" for t, _ in points]
    values = [round(v, 2 if v < 1000 else 0) for _, v in points]
    x, values = _thin(x, values)
    first, last = values[0], values[-1]
    pct = (last - first) / first * 100 if first else 0
    span = "today" if today else "over the past month"
    move = "about flat" if abs(pct) < 0.5 else f"{'up' if pct > 0 else 'down'} {abs(pct):.1f} percent"
    title = f"{name} {'today' if today else 'this month'}"
    unit = "" if kind == "index" else "$"
    return Chart(title[:1].upper() + title[1:], x, [{"name": name, "values": values}],
                 f"{name[:1].upper() + name[1:]} is {move} {span}.", unit=unit)


# ── air and pollen ──

def air(now: datetime) -> Chart | None:
    data = live._get("https://air-quality-api.open-meteo.com/v1/air-quality"
                     f"?latitude={settings.WEATHER_HOME_LAT}&longitude={settings.WEATHER_HOME_LON}"
                     "&hourly=us_aqi&forecast_days=2&timezone=auto", 900)
    hourly = (data or {}).get("hourly") or {}
    rows = [(datetime.fromisoformat(t), v) for t, v in zip(hourly.get("time") or [], hourly.get("us_aqi") or [])
            if v is not None]
    start = now.replace(minute=0, second=0, microsecond=0)
    rows = [(t, v) for t, v in rows if t >= start][:24]
    if len(rows) < 2:
        return None
    worst = max(rows, key=lambda r: r[1])
    word = next(w for top, w in live._AQI if worst[1] <= top)
    return Chart("Air quality, next 24 hours", [_hour(t) for t, _ in rows],
                 [{"name": "Air quality index", "values": [round(v) for _, v in rows]}],
                 f"The air is worst around {_hour(worst[0])}, at {round(worst[1])}, which is {word}.",
                 unit="AQI")


def pollen() -> Chart | None:
    zip_code = str(settings.DEFAULT_WEATHER_LOCATION or "")
    if not re.fullmatch(r"\d{5}", zip_code):
        return None
    url = f"https://www.pollen.com/api/forecast/current/pollen/{zip_code}"
    data = live._get(url, 3 * 3600, headers={"Referer": f"https://www.pollen.com/forecast/current/pollen/{zip_code}"})
    periods = [p for p in ((data or {}).get("Location") or {}).get("periods") or []
               if p.get("Index") is not None and p.get("Type") in ("Yesterday", "Today", "Tomorrow")]
    if len(periods) < 2:
        return None
    vals = [round(float(p["Index"]), 1) for p in periods]
    top = max(range(len(periods)), key=lambda i: vals[i])
    word = next(w for t, w in live._POLLEN if vals[top] <= t)
    when = periods[top]["Type"].lower()
    verb = "was" if when == "yesterday" else "is"
    return Chart("Pollen", [p["Type"] for p in periods], [{"name": "Pollen index", "values": vals}],
                 f"Pollen {verb} highest {when}, at {vals[top]:g}, {word}.", style="bar")


# ── the house ──

def indoor() -> Chart | None:
    if not settings.CLIMATE_URL:
        return None
    try:
        r = get_http_session().get(f"{settings.CLIMATE_URL.rstrip('/')}/history", params={"hours": 24},
                                   timeout=settings.CLIMATE_TIMEOUT)
        r.raise_for_status()
        rows = r.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("Chart: climate history: %s", e)
        return None
    # Half-hourly rows → one point an hour, so the labels land on the hour.
    by_hour: dict[datetime, list] = {}
    for row in rows if isinstance(rows, list) else []:
        try:
            t = datetime.fromisoformat(row["time"]).replace(minute=0)
        except (KeyError, TypeError, ValueError):
            continue
        by_hour.setdefault(t, []).append(row)
    hours = sorted(by_hour)[-24:]
    if len(hours) < 2:
        return None

    def avg(t, key):
        vals = [r.get(key) for r in by_hour[t] if isinstance(r.get(key), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else None

    inside = [avg(t, "indoor_temp") for t in hours]
    outside = [avg(t, "weather_outdoor") if avg(t, "weather_outdoor") is not None else avg(t, "thermostat_outdoor")
               for t in hours]
    ins = [v for v in inside if v is not None]
    outs = [v for v in outside if v is not None]
    if not ins:
        return None
    series = [{"name": "Inside", "values": inside}]
    lo_in, hi_in = round(min(ins)), round(max(ins))
    takeaway = (f"Inside held at {lo_in} degrees" if lo_in == hi_in
                else f"Inside stayed between {lo_in} and {hi_in} degrees")
    if outs:
        series.append({"name": "Outside", "values": outside})
        takeaway += f", while outside went from {round(min(outs))} to {round(max(outs))}."
    else:
        takeaway += "."
    return Chart("The house, last 24 hours", [_hour(t) for t in hours], series, takeaway, unit="°")


# ── which ──

_RAIN = re.compile(r"\b(?:rain\w*|showers?|storms?|precip\w*|umbrella|wet)\b", re.I)
_WEEK = re.compile(r"\b(?:week|weekly|(?:next|coming)\s+(?:few|couple(?:\s+of)?|\d+|seven)\s+days|7.day|"
                   r"seven.day|forecast|highs?|lows?)\b", re.I)
_HOURS = re.compile(r"\b(?:today|tonight|tomorrow|this\s+(?:morning|afternoon|evening)|hourly|"
                    r"hour\s+by\s+hour|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
_INDOOR = re.compile(r"\b(?:inside|indoors?|in\s+(?:the|our)\s+house|the\s+house|house|home|thermostat|"
                     r"downstairs|upstairs)\b", re.I)


def weather_subject(text: str, now: datetime) -> Subject:
    """What a weather turn would graph: the hours of the day it asked about
    (temperature, or rain if it asked about rain), else the week."""
    from .weather import resolve_timeframe
    tf = resolve_timeframe(text, now)
    rain = bool(_RAIN.search(text))
    day = tf.start.date() if tf.kind == "hourly" and tf.start else tf.day if tf.kind == "day" else None
    if day is None and rain and tf.kind == "current":
        day = now.date()
    if day is None or (_WEEK.search(text) and not _HOURS.search(text)):
        return Subject("weather_week", "this week's weather")
    when = _spoken_day(day, now.date())
    return Subject("rain_hours" if rain else "weather_hours",
                   f"the chance of rain {when}" if rain else f"the temperature {when}", day=day)


def subject_for(words: str, now: datetime) -> Subject | None:
    """"graph the temperature this week", "chart Tesla stock this month",
    "plot the air quality": the Subject `words` name, or None."""
    from .intents.live import parse_market_request
    w = re.sub(r"\s+", " ", words.strip().rstrip(".?!")).strip()
    if re.search(r"\bpollen\b", w, re.I):
        return Subject("pollen", "the pollen")
    if re.search(r"\b(?:air(?:\s+quality)?|aqi|smog|pollution)\b", w, re.I):
        return Subject("air", "the air quality")
    temp = re.search(r"\b(?:temp\w*|weather|forecast|hot|cold|warm|highs?|lows?|degrees)\b", w, re.I)
    if temp and _INDOOR.search(w) or re.search(r"\bthermostat\b", w, re.I):
        return Subject("indoor", "the house's temperature")
    if temp or _RAIN.search(w):
        return weather_subject(w, now)
    today = bool(re.search(r"\btoday\b|\bintraday\b", w, re.I))
    bare = re.sub(r"\b(?:over\s+)?(?:the\s+)?(?:(?:past|last)\s+month|this\s+month|today|intraday)\b", "", w, flags=re.I)
    bare = re.sub(r"^(?:the\s+)?(?:price\s+of\s+)?", "", bare.strip(), flags=re.I).strip()
    req = parse_market_request(f"how is {bare}") if bare else None
    if req is None and bare and not re.search(r"\b(?:stock|shares?|my|our)\b", bare, re.I):
        # "graph Tesla": a stock only if Yahoo knows the name.
        req = parse_market_request(f"how is {bare} stock")
        if req is not None and live._symbol(req.key) is None:
            req = None
    if req is None:
        return None
    return Subject("market", bare, market=(req.kind, req.key), today=today)


def build(subject: Subject, weather_provider=None, now: datetime | None = None) -> Chart | None:
    """The chart for `subject`, or None when its source didn't answer."""
    try:
        if subject.what in ("weather_week", "weather_hours", "rain_hours"):
            if weather_provider is None:
                return None
            fc = weather_provider.get(weather_provider.home)
            if fc is None:
                return None
            from .weather import now_local
            now = now or now_local(fc.tz)
            if subject.what == "weather_week":
                return weather_week(fc, now.date())
            return weather_hours(fc, subject.day or now.date(), now, rain=subject.what == "rain_hours")
        now = now or datetime.now()
        if subject.what == "market":
            return market(*subject.market, today=subject.today)
        if subject.what == "air":
            return air(now)
        if subject.what == "pollen":
            return pollen()
        if subject.what == "indoor":
            return indoor()
    except Exception:
        log.exception("Chart: building %s", subject.what)
    return None
