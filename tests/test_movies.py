#!/usr/bin/env python3
"""Tests for the movies skill: intent parsing, routing, picking the movie a
title means, TMDB release dates, phrasing, showtimes paging and the weekly
budget, and the watchlist. No network: canned JSON through fake fetches.

Run: python3 tests/test_movies.py   (also works under pytest)
"""

import sys
from datetime import date, datetime
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import settings

settings.configure({"weather": {"home_tz": "America/Chicago"}})

from antigua_core import movies
from antigua_core.classify import classify
from antigua_core.intents.movies import parse, parse_followup
from antigua_core.tts_text import clean_for_tts

failed = 0


def check(ok: bool, label: str) -> None:
    global failed
    if ok:
        print(f"[ok] {label}")
    else:
        failed += 1
        print(f"[FAIL] {label}")


# ── parse() ─────────────────────────────────────────────────────────────────

PARSE = [
    ("what movies are playing tonight", "playing", None, "tonight", None),
    ("what's playing at the Cinemark tomorrow", "playing", None, "tomorrow", "Cinemark"),
    ("what's playing tonight", "playing", None, "tonight", None),
    ("showtimes for Wicked For Good Saturday", "showtimes", "Wicked For Good", "saturday", None),
    ("what time is Hexed playing tonight at the Cinemark", "showtimes", "Hexed", "tonight", "Cinemark"),
    ("is Ebenezer still playing", "showtimes", "Ebenezer", None, None),
    ("how much are tickets at the Cinemark", "price", None, None, "Cinemark"),
    ("is Wicked For Good any good", "review", "Wicked For Good", None, None),
    ("what's the rotten tomatoes score for Hexed", "review", "Hexed", None, None),
    ("when does Avatar Fire and Ash come out", "release", "Avatar Fire and Ash", None, None),
    ("when is Hexed on digital", "release", "Hexed", None, None),
    ("where can I watch Sinners", "stream", "Sinners", None, None),
    ("is Sinners on Netflix", "stream", "Sinners", None, None),
    ("who's in Hexed", "cast", "Hexed", None, None),
    ("who plays Elphaba in Wicked", "role", "Wicked", None, None),
    ("who directed Oppenheimer", "director", "Oppenheimer", None, None),
    ("how long is the movie Hexed", "runtime", "Hexed", None, None),
    ("what is Hexed rated", "rated", "Hexed", None, None),
    ("what movies are coming out this weekend", "upcoming", None, None, None),
    ("what's new on digital this week", "digital_new", None, None, None),
    ("what movies are out right now", "now_playing", None, None, None),
    ("let me know when Hexed comes out on digital", "follow", "Hexed", None, None),
    ("remove Hexed from my watchlist", "unfollow", "Hexed", None, None),
]
for text, kind, title, day, theater in PARSE:
    r = parse(text)
    check(r is not None and (r.kind, r.title, r.day, r.theater) == (kind, title, day, theater),
          f"parse({text!r}) -> {r}")
check(parse("is Ebenezer playing nearby").nearby, "nearby flag")
check(parse("is Ebenezer playing nearby tomorrow").day == "tomorrow", "nearby before the day")
check(parse("is Sinners on Netflix").channel == "netflix", "service captured")
check(parse("what movies has Pedro Pascal been in").person == "Pedro Pascal", "person")

for text in ["what's playing", "what's playing right now", "who's in the kitchen", "how long is the drive to Costco",
             "what's the score of the astros game", "when does the new season of The Bear come out",
             "what's in the fridge", "is it worth it", "play the next song"]:
    check(parse(text) is None, f"parse declines {text!r}")

for text, kind in [("who's in it", "cast"), ("is it any good", "review"), ("how long is it", "runtime"),
                   ("when is it on digital", "release"), ("where can I stream it", "stream"),
                   ("what time is it playing tomorrow", "showtimes"), ("what about saturday", "showtimes"),
                   ("add it to my watchlist", "follow"), ("who plays Glinda", "role")]:
    r = parse_followup(text)
    check(r is not None and r.kind == kind and r.title is None, f"parse_followup({text!r}) -> {r}")

# ── classify() ──────────────────────────────────────────────────────────────

settings.MOVIES_ENABLED = True
for text, route in [("what movies are playing tonight", "movies"), ("what's playing tonight", "movies"),
                    ("what's playing", "music"), ("is Hexed any good", "movies"),
                    ("when is Hexed on digital", "movies"), ("remind me when Hexed comes out on digital", "movies"),
                    ("when does Costco open", "hours"), ("how long is the drive to Costco", "commute"),
                    ("what's the score of the astros game", "sports"),
                    ("when's the next episode of Survivor", "shows"),
                    ("remind me to call mom at 5", "reminder_set")]:
    check(classify(text) == route, f"classify({text!r}) = {classify(text)}, want {route}")

# ── pick_movie() ────────────────────────────────────────────────────────────

RESULTS = [
    {"id": 1, "title": "Wicked", "release_date": "2024-11-22", "popularity": 50},
    {"id": 2, "title": "Wicked: For Good", "release_date": "2025-11-21", "popularity": 80},
    {"id": 3, "title": "Wicked", "release_date": "1974-01-01", "popularity": 1},
    {"id": 4, "title": "Wicked Little Letters", "release_date": "2024-02-23", "popularity": 20},
]
check(movies.pick_movie("Wicked", RESULTS)["id"] == 1, "exact title, most popular")
check(movies.pick_movie("Wicked", RESULTS, 1974)["id"] == 3, "the year said picks the remake")
check(movies.pick_movie("wicked for good", RESULTS)["id"] == 2, "punctuation doesn't matter")
check(movies.pick_movie("Wicked Letters", RESULTS)["id"] == 4, "a covering title")
check(movies.pick_movie("Paddington", RESULTS) is None, "no loose match")

# ── Movie.from_tmdb ─────────────────────────────────────────────────────────

TMDB_MOVIE = {
    "id": 2, "title": "Wicked: For Good", "release_date": "2025-11-19", "runtime": 137, "imdb_id": "tt1",
    "vote_average": 6.9, "vote_count": 900, "poster_path": "/p.jpg", "genres": [{"name": "Fantasy"}],
    "release_dates": {"results": [
        {"iso_3166_1": "GB", "release_dates": [{"type": 3, "release_date": "2025-11-19T00:00:00Z"}]},
        {"iso_3166_1": "US", "release_dates": [
            {"type": 1, "release_date": "2025-11-17T00:00:00Z", "certification": ""},
            {"type": 3, "release_date": "2025-11-21T00:00:00Z", "certification": "PG"},
            {"type": 4, "release_date": "2026-03-20T00:00:00Z", "certification": "PG"},
            {"type": 4, "release_date": "2025-12-30T00:00:00Z", "certification": "PG"},
            {"type": 5, "release_date": "2026-01-20T00:00:00Z"}]}]},
    "credits": {"cast": [{"name": "Cynthia Erivo", "character": "Elphaba"},
                         {"name": "Ariana Grande", "character": "Glinda"}],
                "crew": [{"name": "Jon M. Chu", "job": "Director"}, {"name": "X", "job": "Writer"}]},
    "watch/providers": {"results": {"US": {"flatrate": [{"provider_name": "Netflix"},
                                                        {"provider_name": "Netflix Standard with Ads"}],
                                           "rent": [{"provider_name": "Apple TV Store"}]}}},
}
m = movies.Movie.from_tmdb(TMDB_MOVIE)
check((m.theatrical, m.digital, m.physical) == (date(2025, 11, 21), date(2025, 12, 30), date(2026, 1, 20)),
      f"US dates: {m.theatrical} {m.digital} {m.physical}")
check(m.certification == "PG" and m.stream == ["Netflix"] and m.rent == ["Apple TV"], "cert and providers")
check(m.directors == ["Jon M. Chu"] and m.year == 2025, "director and year")

# ── Phrasing ────────────────────────────────────────────────────────────────

TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 15, 0)
upcoming = movies.Movie(9, "Glass Orchard", theatrical=date(2026, 12, 18))
lines = [
    (movies.phrase_release(m, TODAY, None), "came out in theaters November 21, 2025. It's been on digital since December 30, 2025"),
    (movies.phrase_release(m, TODAY, "digital"), "streaming on Netflix. It's been on digital since December 30, 2025"),
    (movies.phrase_release(m, TODAY, "hulu"), "isn't on Hulu; it's streaming on Netflix"),
    (movies.phrase_release(upcoming, TODAY, None), "comes out in theaters Friday, December 18"),
    (movies.phrase_release(upcoming, TODAY, "digital"), "hasn't come out yet. It opens in theaters Friday, December 18"),
    (movies.phrase_stream(m, TODAY), "streaming on Netflix"),
    (movies.phrase_cast(m), "stars Cynthia Erivo and Ariana Grande. It's directed by Jon M. Chu"),
    (movies.phrase_role(m, "Glinda"), "Ariana Grande plays Glinda"),
    (movies.phrase_runtime(m), "2 hours and 17 minutes long, rated PG"),
    (movies.phrase_review(m, {"rt": 91, "meta": 78, "imdb": 7.8}, TODAY), "Critics love it: 91% on Rotten Tomatoes, 78 on Metacritic, and audiences give it 7.8 on IMDb"),
    (movies.phrase_review(m, {"meta": 58, "imdb": 6.6}, TODAY), "Reviews are mixed"),
    (movies.phrase_review(upcoming, {}, TODAY), "isn't out yet"),
    (movies.phrase_price("Example 16", None), "don't have ticket prices"),
    (movies.phrase_price("Example 16", {"adult": 14.5, "matinee": 9.5, "premium": {"XD": 3.5}, "tuesday": 6.5}),
     "An adult ticket at Example 16 is typically $14.50 in the evening, $9.50 before 4. XD adds $3.50. It's $6.50 all day on Tuesdays"),
]
show = movies.Showing("t1", "Cinemark Example Springfield 16 and XD", datetime(2026, 12, 1, 19, 0), "XD", "Hexed", 5)
P = {"adult": 14.5, "matinee": 9.5, "tuesday": 6.5, "estimated": True, "premium": {"XD": 3.5, "3D": 3}}
lines.append((movies.phrase_price("Example 16", P, None, TODAY, TODAY, {"3D"}), "XD adds $3.50. Today is a Discount Tuesday: $6.50 all day"))
lines.append((movies.phrase_price("Example 16", P, show), "for the 7 in XD at Example 16 is typically about $10, the Tuesday price"))
wed = movies.Showing("t1", "T", datetime(2026, 12, 2, 19, 0), "XD", "Hexed", 5)
lines.append((movies.phrase_price("Example 16", P, wed), "for the 7 in XD at Example 16 is typically about $18."))
mat = movies.Showing("t1", "T", datetime(2026, 12, 2, 13, 30), "2D", "Hexed", 5)
lines.append((movies.phrase_price("Example 16", P, mat), "typically about $9.50, the before 4"))
for reply, want in lines:
    check(want in reply, f"phrase {want!r} in {reply!r}")
    check(not any(c.isdigit() for c in clean_for_tts(reply)), f"speakable: {clean_for_tts(reply)!r}")

check(movies.short_name("Cinemark Example Springfield 16 and XD", "Springfield") == "Example 16", "short name drops chain and city")
check(movies.short_name("AMC Springfield 8", "Springfield") == "AMC 8", "short name keeps a bare number's chain")
check(movies.resolve_day("saturday", NOW)[0] == date(2026, 12, 5), "saturday")
check(movies.resolve_day("tonight", NOW) == (TODAY, datetime(2026, 12, 1, 17, 0)), "tonight starts at 5")
check(movies.resolve_day("this weekend", NOW)[0] == date(2026, 12, 5), "this weekend")
check(len(movies.cover_points((40.7, -74.0), 16.1)) == 7 and len(movies.cover_points((40.7, -74.0), 8)) == 1,
      "10 miles takes 7 queries on the free plan's 10 km")

shows = [movies.Showing("t1", "T", datetime(2026, 12, 1, h, mi), f, t, None)
         for h, mi, f, t in [(19, 0, "2D", "Focker-in-Law"), (21, 0, "2D", "Focker In-Law"), (19, 30, "XD", "Hexed")]]
p = movies.phrase_playing("Example 16", shows, "tonight")
check("Focker-in-Law at 7 and 9; Hexed at 7:30 in XD" in p, f"playing groups spellings: {p!r}")

sk = movies.Skill(None, None, None, None, [], {}, {"prefer": ["XD", "2D"], "skip": ["3D"]})
mix = [movies.Showing("t", "T", datetime(2026, 12, 2, h, 0), f, "Hexed", 5) for h, f in [(13, "3D"), (14, "2D"), (19, "XD")]]
check([s.fmt for s in sk.keep(mix)] == ["2D", "XD"], "3D left out")
check(sk.preferred_show(sk.keep(mix)).fmt == "XD", "XD preferred for pricing")

# ── Showtimes: paging, cache, budget ──────────────────────────────────────

calls = []
remaining = {"n": 50}


class FakeHttp(movies._Http):
    def __init__(self):
        super().__init__(fetch=self.fake)

    def fake(self, url, headers):
        calls.append(url)
        remaining["n"] -= 1
        self.last_headers = {"x-weekly-quota-remaining": str(remaining["n"])}
        if "/cinemas?" in url:
            return {"data": [{"id": "fdg_t", "name": "Cinemark Example Springfield 16 and XD", "lat": 40.75, "lng": -74.02},
                             {"id": "far", "name": "Far Away 12", "lat": 42.0, "lng": -76.0}], "meta": {}}
        if "cursor=" not in url:
            return {"data": [_st("2026-12-01T19:00:00", "Hexed")], "meta": {"nextCursor": "abc"}}
        return {"data": [_st("2026-12-01T21:30:00", "Hexed")], "meta": {}}


def _st(at, title):
    return {"startsAt": at, "format": "2D", "cinemaId": "fdg_t", "movie": {"title": title, "tmdbId": 5},
            "cinema": {"id": "fdg_t", "name": "Cinemark Example Springfield 16 and XD"}}


cin = movies.Cinemas("k", settings.DATA_DIR / "movies_test", (40.71, -74.0), 10 * movies.KM_PER_MI, reserve=10)
cin.http = FakeHttp()
ths = cin.theaters()
check([t.id for t in ths] == ["fdg_t"], f"theaters in the radius only: {[t.id for t in ths]}")
n = len(calls)
cin.theaters()
check(len(calls) == n, "theater list cached")
got = cin.showings("fdg_t", TODAY, TODAY)
check([s.starts.hour for s in got] == [19, 21], "showings follow the cursor")
n = len(calls)
cin.showings("fdg_t", TODAY, TODAY)
check(len(calls) == n, "a fetched day comes from disk")
remaining["n"] = 10
cin.remaining = 10
check(cin.showings("fdg_t", date(2026, 12, 3), TODAY) is None, "budget reserve: no fetch, None")

# ── Watchlist ──────────────────────────────────────────────────────────────

wl = movies.Watchlist(settings.DATA_DIR / "wl_test.json")
glass = movies.Movie(9, "Glass Orchard", theatrical=date(2026, 12, 18))


class FakeTmdb:
    def __init__(self):
        self.m = glass

    def movie(self, mid):
        return self.m


tm = FakeTmdb()
check(wl.add(glass, TODAY) and not wl.add(glass, TODAY), "add once")
check(wl.check(tm, TODAY) == [], "nothing new right after adding")
tm.m = movies.Movie(9, "Glass Orchard", theatrical=date(2026, 12, 18), digital=date(2027, 1, 20))
q = wl.check(tm, TODAY)
check(q == ["Glass Orchard now has a digital date: January 20, 2027."], f"digital date announced: {q}")
check(wl.take(TODAY) == q and wl.take(TODAY) == [], "told once")
tm.m = movies.Movie(9, "Glass Orchard", theatrical=date(2026, 12, 18), digital=date(2027, 1, 20), rent=["Apple TV"])
q = wl.check(tm, date(2027, 1, 20))
check(q == ["Glass Orchard is out on digital today. You can rent it on Apple TV."], f"out on digital: {q}")
wl.take(date(2027, 1, 20))
check(wl.names() == [], "a movie out on digital leaves the list once told")
check(wl.remove("Nothing") is None, "remove unknown")

if failed:
    print(f"\n{failed} check(s) failed")
    sys.exit(1)
print("\nAll movies checks passed")
