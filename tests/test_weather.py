#!/usr/bin/env python3
"""Snapshot tests for the deterministic weather phrasing layer.

No network: a synthetic Forecast drives every phrase_* path. Each spoken
string is also run through clean_for_tts() so a wording change that breaks
out loud shows up as a failure here.

Run: python3 tests/test_weather.py   (also works under pytest)
"""

import itertools
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import settings

settings.configure({})

from antigua_core import weather as w
from antigua_core.intents.weather import is_not_weather, is_weather_question
from antigua_core.tts_text import clean_for_tts

NOW = datetime(2025, 6, 4, 9, 0)
HOME = w.Location(29.76, -95.37, "America/Chicago", "", "home", True)


def _forecast(*, cur_code=2, cur_temp=72, cur_feels=72, wind=6,
              hourly_rain=None, hourly_codes=None, daily_rain=None, highs=None, lows=None,
              day_codes=None, yesterday_high=70):
    """Build a Forecast. hourly_rain: dict{hour_offset: pct}. daily_rain/highs/
    lows/day_codes: 7-length lists indexed from today."""
    hourly_rain = hourly_rain or {}
    hourly_codes = hourly_codes or {}
    daily_rain = daily_rain or [0] * 7
    highs = highs or [88] * 7
    lows = lows or [68] * 7
    day_codes = day_codes or [cur_code] * 7

    hours = []
    start = NOW.replace(minute=0)
    for h in range(48):
        dt = start + timedelta(hours=h)
        code = hourly_codes.get(h, cur_code)
        hours.append(w.Hour(dt=dt, temp_f=75, rain_pct=hourly_rain.get(h, 0),
                            code=code))
    days = []
    for i in range(7):
        d = NOW.date() + timedelta(days=i)
        days.append(w.Day(d=d, high_f=highs[i], low_f=lows[i], code=day_codes[i],
                          rain_pct=daily_rain[i], sunrise="6:20 AM", sunset="8:20 PM",
                          uv_max=7.0))
    yest = w.Day(d=NOW.date() - timedelta(days=1), high_f=yesterday_high, low_f=66,
                 code=2, rain_pct=0, sunrise="6:21 AM", sunset="8:19 PM")
    return w.Forecast(location=HOME, tz="America/Chicago",
                      current=w.Conditions(cur_temp, cur_feels, 55, wind, cur_code),
                      hourly=hours, days=days, yesterday=yest)


CASES = []


def case(intent, text, forecast, expected):
    CASES.append((intent, text, forecast, expected))


# ── rain, today ─────────────────────────────────────────────────────────────
case("rain", "is it going to rain today",
     _forecast(daily_rain=[70] + [0] * 6, day_codes=[63] + [2] * 6,
               hourly_rain={6: 70, 7: 60}),
     "Yes, today has about a 70 percent chance of rain.")

case("rain", "will it rain this afternoon",
     _forecast(hourly_rain={h: 65 for h in range(3, 9)}),
     "Yes — the best chance this afternoon is around noon, about 65 percent.")

case("rain", "is it raining", _forecast(cur_code=63),
     "Yes, it's coming down right now.")

case("rain", "is it going to rain later",
     _forecast(hourly_rain={7: 70, 8: 75}),
     "Dry right now, but rain's likely later, around 5 PM, about 75 percent.")

case("rain", "is it going to rain tomorrow",
     _forecast(daily_rain=[0, 15] + [0] * 5),
     "Tomorrow looks dry, only about 15 percent.")

case("rain", "will it rain tomorrow",
     _forecast(daily_rain=[0] * 7),
     "Tomorrow looks dry.")

case("rain", "any rain this weekend",
     _forecast(daily_rain=[0, 0, 0, 80, 15, 0, 0]),
     "It looks like Saturday is the wet one, around 80 percent. "
     "The other days look drier.")

# ── rain start / stop ───────────────────────────────────────────────────────
case("rain_start", "what time is the rain going to start",
     _forecast(hourly_rain={8: 70}),
     "Rain is expected to start today around 5 PM, about 70 percent chance.")

case("rain_start", "when will it start raining",
     _forecast(hourly_rain={}),
     "No rain is expected for the rest of the day or tomorrow.")

case("rain_stop", "when will the rain stop",
     _forecast(cur_code=61, hourly_rain={0: 80, 1: 70, 2: 60, 3: 5},
               hourly_codes={0: 61, 1: 61, 2: 61, 3: 2}),
     "The rain should clear up around noon.")

case("rain_stop", "what time does the rain stop",
     _forecast(hourly_rain={}),
     "It is not raining right now, and no rain is expected today.")

# ── umbrella / jacket ───────────────────────────────────────────────────────
case("umbrella", "do i need an umbrella",
     _forecast(daily_rain=[75] + [0] * 6), "Yes, I'd take one — rain's likely today, around 75 percent.")

case("jacket", "do i need a jacket",
     _forecast(cur_feels=51), "A light one — it's about 51 right now.")

case("jacket", "is it cold out", _forecast(cur_feels=40),
     "Yes, bundle up — it's cold right now, around 40.")

# ── temperature ─────────────────────────────────────────────────────────────
case("temp", "how hot will it get today", _forecast(highs=[95] + [88] * 6),
     "Today tops out near 95, down to about 70.")

case("temp", "what's the temperature", _forecast(cur_temp=81, cur_feels=88),
     "It's 81 out, feels like 88, so hot.")

# ── general ─────────────────────────────────────────────────────────────────
case("general", "what's the weather", _forecast(cur_temp=64, cur_code=45,
     highs=[79] + [88] * 6),
     "It's 64 and foggy right now, heading for a high near 80.")

case("general", "what's the forecast for saturday",
     _forecast(day_codes=[2, 2, 2, 3, 2, 2, 2], highs=[88, 88, 88, 91] + [88] * 3),
     "Saturday: cloudy, high near 90, low around 70.")

# ── far-out hedging ─────────────────────────────────────────────────────────
case("general", "what's the weather next tuesday",
     _forecast(highs=[88] * 5 + [88, 84], day_codes=[2] * 7),
     "Early signs point to Tuesday: partly cloudy, high near 85, low around 70.")

# ── compare to yesterday ────────────────────────────────────────────────────
case("compare", "is it warmer than yesterday",
     _forecast(highs=[85] + [88] * 6, yesterday_high=72),
     "About 13 degrees warmer than yesterday, near 85.")

# ── sunset ──────────────────────────────────────────────────────────────────
case("sunset", "when is sunset", _forecast(), "Sunset tonight is at 8:20 PM.")

# ── beyond horizon ──────────────────────────────────────────────────────────


# ── natural questions over a cold front ─────────────────────────────────────
# Friday 3 PM, mild; rain Saturday afternoon; a front Saturday night drops
# Sunday to 52/38 and Monday to 48/34 before it warms back up. Temperatures
# move smoothly between a 6 AM low and a 3 PM high, as a real forecast does.
FRONT_NOW = NOW.replace(year=2026, month=12, day=11, hour=15)


def _at(days, hour):
    """Days after FRONT_NOW's date, at an hour."""
    midnight = datetime.combine(FRONT_NOW.date(), datetime.min.time())
    return midnight + timedelta(days=days, hours=hour)


def _front_forecast(cur=73):
    highs = [74, 70, 52, 48, 58, 66, 71]
    lows = [58, 55, 38, 34, 40, 50, 56]
    rain = [5, 60, 20, 0, 0, 10, 40]
    base = datetime.combine(FRONT_NOW.date(), datetime.min.time())
    anchors = []
    for i in range(-1, 8):
        j = max(0, min(i, 6))
        d0 = base + timedelta(days=i)
        anchors += [(d0 + timedelta(hours=6), lows[j]), (d0 + timedelta(hours=15), highs[j])]

    def temp_at(dt):
        for (a, ta), (b, tb) in itertools.pairwise(anchors):
            if a <= dt <= b:
                return round(ta + (tb - ta) * (dt - a) / (b - a))
        return lows[0]

    def hour(dt):
        wet = (dt.date() - FRONT_NOW.date()).days == 1 and 14 <= dt.hour <= 20
        return w.Hour(dt=dt, temp_f=temp_at(dt), rain_pct=70 if wet else 0, code=61 if wet else 3)

    hours = [hour(base + timedelta(hours=h)) for h in range(FRONT_NOW.hour, 24 * 7)]
    days = [w.Day(d=FRONT_NOW.date() + timedelta(days=i), high_f=highs[i], low_f=lows[i],
                  code=61 if rain[i] >= 40 else 3, rain_pct=rain[i], sunrise="7:10 AM",
                  sunset="5:25 PM", wind_max=[9, 22, 14, 6, 8, 10, 12][i],
                  gust_max=[15, 35, 22, 10, 12, 16, 18][i],
                  dew_max=[55, 62, 40, 35, 45, 58, 64][i])
            for i in range(7)]
    return w.Forecast(location=HOME, tz="America/Chicago",
                      current=w.Conditions(cur, cur, 60, 8, 3), hourly=hours, days=days,
                      yesterday=w.Day(d=FRONT_NOW.date() - timedelta(days=1), high_f=69,
                                      low_f=55, code=3, rain_pct=0))


# question -> (intent, words the answer must contain)
NATURAL = {
    "Is it going to get cold tomorrow": ("temp_check", ["Yes", "tomorrow night", "38"]),
    "When is it going to get cold": ("temp_when", ["turns cold", "tomorrow night", "38"]),
    "When's it gonna get cold tomorrow": ("temp_when", ["tomorrow night"]),
    "Whens the next time its going to rain": ("rain_next", ["tomorrow afternoon", "70 percent"]),
    "How hot is it going to be tonight": ("temp", ["won't be hot", "55"]),
    "How cold is it going to be tonight": ("temp", ["55", "not cold"]),
    "What's the low tonight": ("temp", ["55", "6 AM"]),
    "Do I need a jacket tonight": ("jacket", ["light one", "55"]),
    "Do I need a jacket": ("jacket", ["No"]),
    "Will it freeze this week": ("temp_check", ["No freeze", "34", "plants"]),
    "Do I need to cover the plants": ("temp_check", ["No freeze", "34"]),
    "When's it going to warm up": ("warm_up", ["Monday", "58", "Tuesday"]),
    "How long will it be cold": ("warm_up", ["not cold yet", "Tuesday"]),
    "Will it be warmer tomorrow": ("compare_days", ["No", "cooler", "70"]),
    "Is it going to cool down": ("cool_down", ["Yes", "Sunday", "52"]),
    "When's the coldest day this week": ("extreme_day", ["Sunday", "52"]),
    "What's the coldest it's going to get": ("extreme_day", ["34", "Monday morning"]),
    "Is it going to be nice tomorrow": ("nice", ["Not really", "wet"]),
    "Is it gonna be chilly in the morning": ("temp_check", ["tomorrow morning", "55"]),
    "Is it going to be warm enough for shorts tomorrow": ("shorts", ["Borderline", "70"]),
    "Is it going to be windy tomorrow": ("wind", ["windy", "22", "35"]),
    "Will it be humid tomorrow": ("humid", ["muggy", "62"]),
    "Is it going to rain later": ("rain", ["Not today", "tomorrow afternoon"]),
    "What's the forecast for tomorrow night": ("general", ["cooling to around 38"]),
}

# Hot, cold and tomorrow that aren't the forecast: never weather intents
# worth answering, and the router (tests/fixtures/routing.yaml) keeps them out.
NOT_WEATHER = ["how hot is the oven", "is the coffee still hot", "what's it like being an AI",
               "will it be nice to see her", "when is it going to be ready"]


class _FixedProvider:
    def __init__(self, fc):
        self.home = HOME
        self.radar = None
        self._fc = fc
        self.geocode = type("NoGeo", (), {"resolve": staticmethod(lambda *_args: (None, None))})()

    def get(self, _loc=None):
        return self._fc


def check_natural():
    """Natural phrasings pick the right intent and say the right thing."""
    prov = _FixedProvider(_front_forecast())
    bad = []
    for q, (intent, words) in NATURAL.items():
        got_intent = w.classify_weather_intent(q)
        ans = w.answer(q, prov, now=FRONT_NOW) or ""
        clean_for_tts(ans)
        missing = [x for x in words if x not in ans]
        if got_intent != intent or missing:
            bad.append(f"{q!r}: intent {got_intent} (want {intent}), missing {missing}: {ans!r}")
        else:
            print(f"[ok] {q!r} -> {ans!r}")
    bad.extend(f"{q!r} looks like a weather question" for q in NOT_WEATHER
               if is_weather_question(q) and not is_not_weather(q))
    # Already cold, and summer: the honest versions.
    cold = _FixedProvider(_front_forecast(cur=40))
    ans = w.answer("when is it going to get cold", cold, now=FRONT_NOW)
    if not ans.startswith("It's already cold"):
        bad.append(f"already cold: {ans!r}")
    assert w._when(_at(2, 1), FRONT_NOW) == "late tomorrow night, around 1 AM"
    assert w._when(_at(3, 4), FRONT_NOW, clock=False) == "early Monday morning"
    assert w._when(_at(0, 22), FRONT_NOW) == "tonight around 10 PM"
    # "Tonight" runs to 6 AM, so its low is the overnight low.
    tf = w.resolve_timeframe("tonight", FRONT_NOW)
    assert tf.end == _at(1, 6), tf.end
    # "In the morning" asked in the afternoon is tomorrow's.
    assert w.resolve_timeframe("cold in the morning", FRONT_NOW).label == "tomorrow morning"
    if bad:
        print("\n".join(["", "natural questions failed:", *bad]))
    return len(bad)


def run():
    failed = 0
    for intent, text, fc, expected in CASES:
        tf = w.resolve_timeframe(text, NOW)
        got = w._INTENT_FUNCS[intent](fc, tf, NOW)
        got = w._cap_sentence(got)
        spoken = clean_for_tts(got)
        status = "ok" if got == expected else "FAIL"
        if got != expected:
            failed += 1
            print(f"[{status}] {text!r}\n   expected: {expected!r}\n   got:      {got!r}")
        else:
            print(f"[ok] {text!r} -> {got!r}")
            print(f"     tts: {spoken!r}")

    # intent classifier sanity
    assert w.classify_weather_intent("is it going to rain today") == "rain"
    assert w.classify_weather_intent("do i need an umbrella") == "umbrella"
    assert w.classify_weather_intent("what time is it") is None
    assert w.classify_weather_intent("what's the weather in Denver") == "general"
    assert w.classify_weather_intent("check the radar") == "radar"
    assert w.classify_weather_intent("is rain coming our way") == "radar"
    assert w.classify_weather_intent("is that storm going to hit us") == "radar"
    assert w.classify_weather_intent("how strong is the rain") == "radar"
    assert w.classify_weather_intent("what time is the rain going to start") == "rain_start"
    assert w.classify_weather_intent("when does it start raining") == "rain_start"
    assert w.classify_weather_intent("when will the rain stop") == "rain_stop"
    assert w.classify_weather_intent("what time does it stop raining") == "rain_stop"

    # radar answer test
    from antigua_core import radar as rad_mod
    cell_hit = rad_mod.StormCell(
        lat=29.62, lon=-95.62, dbz=36, speed_mph=28, heading_deg=45,
        distance_mi=14, bearing_deg=225, is_approaching=True,
        eta_minutes=25, closest_dist_mi=0.5, will_hit=True
    )
    radar_prov = type("MockRadar", (), {
        "get": lambda self, *a: rad_mod.RadarAssessment(cells=[cell_hit], will_hit=[cell_hit])
    })()
    prov_with_radar = w.WeatherProvider(HOME, radar_provider=radar_prov)
    radar_ans = w.answer("check the radar", prov_with_radar)
    assert "moderate rain" in radar_ans
    assert "southwest" in radar_ans
    assert clean_for_tts(radar_ans)

    # rain_start with radar approach
    start_radar_ans = w.answer("what time is the rain going to start", prov_with_radar, now=NOW)
    assert "25 minutes" in start_radar_ans and "radar" in start_radar_ans
    assert clean_for_tts(start_radar_ans)

    # A cell that only passes nearby never makes "when does the rain start"
    # say it's on its way (2026-12-03: "heading our way in 9 minutes" for a
    # storm the radar answer said would pass 14 miles east).
    cell_miss = rad_mod.StormCell(
        lat=29.62, lon=-95.62, dbz=36, speed_mph=28, heading_deg=0,
        distance_mi=14, bearing_deg=225, is_approaching=True,
        eta_minutes=9, closest_dist_mi=14, will_hit=False
    )
    miss_prov = w.WeatherProvider(HOME, radar_provider=type("MockRadar", (), {
        "get": lambda self, *a: rad_mod.RadarAssessment(cells=[cell_miss], approaching=[cell_miss])
    })())
    assert "on its way" not in w.answer("what time is the rain going to start", miss_prov, now=NOW)

    # The mosaic wins over the model's weather code: raining at the house.
    wet_grid = rad_mod.RainGrid(valid=NOW, raining_here=True, here_dbz=35)
    wet_prov = w.WeatherProvider(HOME, radar_provider=type("MockRadar", (), {
        "get": lambda self, *a: rad_mod.RadarAssessment(grid=wet_grid)
    })())
    wet_prov.get = lambda loc: _forecast()
    assert w.answer("is it raining", wet_prov, now=NOW).startswith("Yes, moderate rain is falling here")
    assert w.answer("when will the rain start", wet_prov, now=NOW) == "It's already raining here."

    # location extraction
    assert w.extract_location_query("what's the weather in Denver") == ("Denver", None)
    assert w.extract_location_query("will it rain in Portland, Maine") == ("Portland", "Maine")
    assert w.extract_location_query("is it going to rain today") is None

    # timeframe resolver
    assert w.resolve_timeframe("weather tomorrow", NOW).day == date(2025, 6, 5)
    assert w.resolve_timeframe("weather this weekend", NOW).kind == "range"
    assert w.resolve_timeframe("weather in 20 days", NOW).kind == "beyond"
    assert w.resolve_timeframe("what's the weather", NOW).kind == "current"

    # Provider: one fetch per location at a time, however many callers ask.
    import threading
    import time

    class SlowProvider(w.WeatherProvider):
        fetches = 0
        fail = False

        def _fetch(self, loc):
            SlowProvider.fetches += 1
            time.sleep(0.2)
            if self.fail:
                raise OSError("down")
            return _forecast()

    # No-op radar: prewarm() warms it too, and the real one fetches over the
    # network (seconds on CI), aging the forecast past the freshness check.
    prov = SlowProvider(HOME, radar_provider=type("NoRadar", (), {"prewarm": lambda self: None})())
    callers = [threading.Thread(target=prov.get) for _ in range(4)]
    for c in callers:
        c.start()
    for c in callers:
        c.join()
    assert SlowProvider.fetches == 1, SlowProvider.fetches
    # Stale: prewarm refreshes (blocking) while a get() in the middle of it
    # serves the old forecast without starting a second fetch.
    k = prov._key(HOME)
    prov._cache[k] = (prov._cache[k][0], time.time() - prov._ttl - 1)
    pw = threading.Thread(target=prov.prewarm, args=([],))
    pw.start()
    time.sleep(0.05)
    assert prov.get() is not None
    pw.join()
    time.sleep(0.05)
    assert SlowProvider.fetches == 2, SlowProvider.fetches
    assert time.time() - prov._cache[k][1] < 5   # prewarm left it fresh
    # A failed cold fetch caches None; once due again, get() retries cleanly.
    down = SlowProvider(HOME)
    down.fail = True
    assert down.get() is None
    down._cache[k] = (None, time.time() - down._ttl - 1)
    assert down.get() is None

    failed += check_natural()

    if failed:
        print(f"\n{failed} snapshot(s) failed")
        sys.exit(1)
    print(f"\nAll {len(CASES)} snapshots + assertions passed")


if __name__ == "__main__":
    run()
