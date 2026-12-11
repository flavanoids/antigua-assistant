#!/usr/bin/env python3
"""Charts on the display (charts.py, intents/followup.parse_chart_request):
"graph that" after a forecast, a stock or the air quality, and "graph the
temperature this week" on its own. No network: the forecast, the market,
air and house numbers are fakes.

Run: python3 tests/test_charts.py   (also works under pytest)
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import charts, focus, live, pipeline, settings, turn
from antigua_core import weather as w
from antigua_core.intents.followup import parse_chart_request

sys.path.insert(0, str(Path(__file__).parent))
from test_pipeline import make_backend

settings.SEARCH_ENABLED = False
TZ = "America/Chicago"
HIGHS = [70, 74, 66, 58, 61, 63, 68]
LOWS = [51, 55, 49, 45, 44, 47, 50]


class FakeWeather:
    home = w.Location(39.8, -105.4, TZ, kind="home")

    def get(self, loc=None):
        today = datetime.now(ZoneInfo(TZ)).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        days = [w.Day(d=today.date() + timedelta(days=i), high_f=HIGHS[i], low_f=LOWS[i], code=2,
                      rain_pct=10) for i in range(7)]
        # Tomorrow: 50° at midnight up to 70° at 3 PM, rain at 60% from 4 to 6 PM.
        hourly = [w.Hour(dt=today + timedelta(hours=h), temp_f=50 + min(h % 24, 15) + (0 if h % 24 < 16 else -(h % 24 - 15)),
                         rain_pct=60 if 40 <= h <= 42 else 5, code=2) for h in range(72)]
        return w.Forecast(location=self.home, tz=TZ, current=w.Conditions(60, 60, 50, 5, 2),
                          hourly=hourly, days=days)


class ChartDisplay:
    takeover = None

    def __init__(self):
        self.charts = []

    def show_chart(self, card, seconds=60):
        self.charts.append(card)


def say(text):
    return pipeline.dispatch_text(text, conversation_id="c1", quiet=True)["response"]


def setup():
    pipeline.init(make_backend(""))
    turn.B.check_addressed = None
    turn.B.weather_provider = FakeWeather()
    turn.B.pineda = ChartDisplay()
    focus.clear()
    return turn.B.pineda


def test_parse():
    for text in ("graph that", "Can you graph that for me?", "show me a graph", "okay, chart it",
                 "show me a chart of that", "put it on a graph", "show that as a chart on the display"):
        assert parse_chart_request(text).what is None, text
    assert parse_chart_request("graph the temperature this week").what == "the temperature this week"
    assert parse_chart_request("show me a graph of the air quality").what == "the air quality"
    for text in ("what is a graph", "the chart topping song", "how's the weather"):
        assert parse_chart_request(text) is None, text


def test_subjects():
    now = datetime(2026, 11, 26, 9, 0)
    tomorrow = date(2026, 11, 27)
    got = {words: charts.subject_for(words, now) for words in (
        "the temperature this week", "the chance of rain tomorrow", "the temperature tomorrow",
        "Tesla stock", "bitcoin this month", "the stock market today", "the air quality", "pollen",
        "the temperature in the house", "the thermostat")}
    assert got["the temperature this week"].what == "weather_week"
    assert (got["the chance of rain tomorrow"].what, got["the chance of rain tomorrow"].day) == ("rain_hours", tomorrow)
    assert got["the temperature tomorrow"].what == "weather_hours"
    assert got["Tesla stock"].market == ("stock", "tesla")
    assert got["bitcoin this month"].market == ("crypto", "bitcoin") and not got["bitcoin this month"].today
    assert got["the stock market today"].market == ("index", "^GSPC") and got["the stock market today"].today
    assert [got[k].what for k in ("the air quality", "pollen", "the temperature in the house", "the thermostat")] == \
        ["air", "pollen", "indoor", "indoor"]
    assert charts.weather_subject("will it rain tomorrow", now).what == "rain_hours"
    assert charts.weather_subject("what's the forecast this week", now).what == "weather_week"


def test_graph_the_week_directly():
    shown = setup()
    reply = say("graph the temperature this week")
    card = shown.charts[-1]
    assert card["kind"] == "chart" and card["unit"] == "°" and card["x"][0] == "Today"
    assert [s["name"] for s in card["series"]] == ["High", "Low"]
    assert card["series"][0]["values"] == HIGHS
    sunday = f"{(datetime.now(ZoneInfo(TZ)).date() + timedelta(days=4)):%A}"
    assert reply == f"Warmest tomorrow at 74 degrees, coldest night {sunday} at 44."
    assert card["takeaway"] == f"Warmest tomorrow at 74°, coldest night {sunday} at 44."   # read, not said


def test_graph_that_after_a_forecast():
    shown = setup()
    say("will it rain tomorrow")
    assert focus.get("series").data.what == "rain_hours"
    reply = say("graph that")
    card = shown.charts[-1]
    assert card["style"] == "bar" and card["unit"] == "%" and len(card["x"]) == 24
    assert reply == "The best chance of rain tomorrow is 60 percent, around 4 PM."
    say("what's the temperature tomorrow")
    say("show me a graph")
    assert shown.charts[-1]["title"] == "Temperature tomorrow"
    assert shown.charts[-1]["takeaway"].startswith("It peaks at 65° around 3 PM")


def test_nothing_to_graph():
    shown = setup()
    assert "Which one?" in say("graph that")
    real = live._symbol
    live._symbol = lambda name: None
    try:
        assert "I don't have numbers to graph" in say("graph my mood")
        assert "I don't have numbers to graph" in say("graph the zebras")
    finally:
        live._symbol = real
    assert shown.charts == []


def test_market_air_and_house():
    shown = setup()
    real = live._get, live._symbol, charts.get_http_session
    month = [(datetime(2026, 11, 1) + timedelta(days=i)).timestamp() for i in range(20)]

    def fake_get(url, ttl, **kw):
        if "finance/chart" in url and "range=1mo" in url:
            return {"chart": {"result": [{"timestamp": month, "indicators": {"quote": [{"close": [100 + i for i in range(20)]}]}}]}}
        if "finance/chart" in url:
            return {"chart": {"result": [{"meta": {"regularMarketPrice": 119.0, "chartPreviousClose": 118.0,
                                                   "regularMarketTime": datetime.now().timestamp()}}]}}
        if "air-quality" in url:
            start = datetime.now().replace(minute=0, second=0, microsecond=0)
            times = [(start + timedelta(hours=h)).isoformat(timespec="minutes") for h in range(30)]
            return {"current": {"us_aqi": 40}, "hourly": {"time": times, "us_aqi": [40 + (h == 5) * 30 for h in range(30)]}}
        return None

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            start = datetime(2026, 11, 25, 3, 0)
            return [{"time": (start + timedelta(minutes=30 * i)).isoformat(timespec="minutes"),
                     "indoor_temp": 67 + i // 16, "weather_outdoor": 40 + i / 4} for i in range(48)]

    class Session:
        def get(self, *a, **kw):
            return Resp()

    live._get, live._symbol = fake_get, lambda name: ("TSLA", "Tesla, Inc.")
    charts.get_http_session = lambda: Session()
    settings.CLIMATE_URL = "http://climate.test"
    try:
        say("how's Tesla stock doing")
        assert say("graph that") == "Tesla stock is up 19.0 percent over the past month."
        card = shown.charts[-1]
        assert card["unit"] == "$" and card["x"][0] == "Nov 1" and card["series"][0]["values"][-1] == 119
        assert focus.summary() == "tesla stock"

        assert say("chart the air quality").startswith("The air is worst around")
        assert shown.charts[-1]["unit"] == "AQI" and max(shown.charts[-1]["series"][0]["values"]) == 70

        reply = say("graph the temperature in the house")
        card = shown.charts[-1]
        assert [s["name"] for s in card["series"]] == ["Inside", "Outside"] and len(card["x"]) == 24
        assert reply.startswith("Inside stayed between 67 and 69 degrees")
        assert focus.summary() == ""      # the house's numbers never go to a search
    finally:
        live._get, live._symbol, charts.get_http_session = real
        settings.CLIMATE_URL = None


def test_no_display_or_no_numbers():
    setup()
    turn.B.pineda = None
    assert say("graph the temperature this week") == "I can't show a chart from here."
    setup()
    turn.B.weather_provider = None
    assert "couldn't get the numbers" in say("graph the temperature this week")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
