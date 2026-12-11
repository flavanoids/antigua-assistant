#!/usr/bin/env python3
"""Tests for the TV shows skill (TVmaze): intent parsing, routing, picking
the right show, phrasing, and followed-show news.

No network — Client gets a fake fetch serving canned TVmaze JSON.

Run: python3 tests/test_shows.py   (also works under pytest)
"""

import sys
from datetime import date, datetime, timezone
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import settings

settings.configure({"weather": {"home_tz": "America/Chicago"}})

from antigua_core import shows
from antigua_core.classify import classify
from antigua_core.intents.shows import parse, parse_followup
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
    ("When's the next episode of Severance?", "next", "Severance", None),
    ("when is the next Severance episode coming out", "next", "Severance", None),
    ("is there a new episode of Survivor tonight", "next", "Survivor", None),
    ("when was the last episode of Succession", "last", "Succession", None),
    ("how many seasons does The Bear have", "seasons", "The Bear", None),
    ("how many seasons of the office are there", "seasons", "the office", None),
    ("how many episodes are in season two of Severance", "episodes", "Severance", 2),
    ("how many episodes in Andor season 1", "episodes", "Andor", 1),
    ("how many episodes does Andor have", "episodes", "Andor", None),
    ("when does season 3 of Severance come out", "season", "Severance", 3),
    ("when does the new season of The Last of Us come out", "season", "The Last of Us", "next"),
    ("when does Slow Horses come back", "season", "Slow Horses", "next"),
    ("when did season 2 of Severance end", "season_end", "Severance", 2),
    ("when did the show Lost first air", "premiered", "Lost", None),
    ("is Severance renewed", "status", "Severance", None),
    ("is there going to be a season 3 of Andor", "status", "Andor", 3),
    ("what channel is Survivor on", "where", "Survivor", None),
    ("follow Severance", "follow", "Severance", None),
    ("let me know when the new season of The Bear comes out", "follow", "The Bear", None),
    ("tell me when Andor comes back", "follow", "Andor", None),
    ("add Severance to my watchlist", "follow", "Severance", None),
    ("stop following Severance", "unfollow", "Severance", None),
    ("what shows am I following", "list", None, None),
    ("what's on my watchlist", "list", None, None),
    ("any new episodes today", "news", None, None),
    ("what's new on my shows", "news", None, None),
]

for text, kind, title, season in PARSE:
    r = parse(text)
    check(r is not None and (r.kind, r.title, r.season) == (kind, title, season),
          f"parse({text!r}) -> {r}")

for text in ["when does Wicked come out", "when did Titanic come out", "play the next episode of Severance",
             "follow me", "follow the recipe", "what's for dinner", "how many seasons are in a year",
             "turn on the tv", "remind me to take out the trash"]:
    r = parse(text)
    check(r is None or r.title is None and r.kind not in ("list", "news"), f"parse({text!r}) declines -> {r}")

FOLLOWUP = [
    ("when's the next one", "next", None),
    ("is it renewed", "status", None),
    ("how many seasons are there", "seasons", None),
    ("follow it", "follow", None),
    ("when does season 3 come out", "season", 3),
    ("when does it come back", "season", "next"),
    ("how many episodes are in season 2", "episodes", 2),
    ("stop following it", "unfollow", None),
]
for text, kind, season in FOLLOWUP:
    r = parse_followup(text)
    check(r is not None and (r.kind, r.title, r.season) == (kind, None, season), f"parse_followup({text!r}) -> {r}")
check(parse_followup("follow Severance") is None, "parse_followup leaves a named show to the route")

# ── classify() ──────────────────────────────────────────────────────────────

for text in ["when's the next episode of Severance", "how many seasons does The Bear have",
             "follow Survivor", "what shows am I following", "is Slow Horses renewed",
             "remind me when the next episode of Severance comes out"]:
    check(classify(text) == "shows", f"routes shows: {text!r} ({classify(text)})")
for text in ["play the next episode of Severance", "turn on the tv", "set a timer for 5 minutes",
             "when does Wicked come out", "is it renewed", "what's the weather", "skip this episode"]:
    check(classify(text) != "shows", f"not shows ({classify(text)}): {text!r}")

# ── pick() ──────────────────────────────────────────────────────────────────


def _net(name, code):
    return {"name": name, "country": {"code": code}}


OFFICE = [
    {"score": 1.19, "show": {"id": 1292, "name": "The Office", "network": _net("BBC Two", "GB")}},
    {"score": 1.18, "show": {"id": 526, "name": "The Office", "network": _net("NBC", "US")}},
    {"score": 1.10, "show": {"id": 69044, "name": "The Office", "webChannel": {"name": "Prime Video", "country": None}}},
]
check(shows.pick("the office", OFFICE)["id"] == 526, "pick: exact name on a US network wins")
check(shows.pick("Office", OFFICE)["id"] == 526, "pick: 'the' is optional")
check(shows.pick("Severence", [{"score": 0.9, "show": {"id": 1, "name": "Severance"}}])["id"] == 1,
      "pick: a near spelling is taken")
check(shows.pick("Hard Fork", [{"score": 0.5, "show": {"id": 2, "name": "Fork in the Road"}}]) is None,
      "pick: a loose match is not")

# ── Phrasing ────────────────────────────────────────────────────────────────

TODAY = date(2026, 12, 1)            # a Tuesday
NOW = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)


def show_json(**kw):
    j = {"id": 44933, "name": "Severance", "status": "Running", "premiered": "2022-02-18", "ended": None,
         "network": None, "webChannel": {"name": "Apple TV", "country": None},
         "_embedded": {"seasons": [
             {"id": 1, "number": 1, "premiereDate": "2022-02-18", "endDate": "2022-04-08", "episodeOrder": 9},
             {"id": 2, "number": 2, "premiereDate": "2025-01-17", "endDate": "2025-03-21", "episodeOrder": 10},
             {"id": 3, "number": 3, "premiereDate": None, "endDate": None, "episodeOrder": None}],
             "previousepisode": {"season": 2, "number": 10, "name": "Cold Harbor", "airdate": "2025-03-21",
                                 "airtime": "", "airstamp": "2025-03-21T12:00:00+00:00"}}}
    j.update({k: v for k, v in kw.items() if k != "_embedded"})
    j["_embedded"].update(kw.get("_embedded", {}))
    return j


sev = shows.Show.from_json(show_json())
P = [
    (shows.phrase_next(sev, TODAY), "no date yet"),
    (shows.phrase_seasons(sev, TODAY), "2 seasons so far, and season 3 is on the way"),
    (shows.phrase_season(sev, TODAY, 3), "confirmed, but there's no release date"),
    (shows.phrase_season(sev, TODAY, 2), "came out January 17, 2025, and ended March 21, 2025"),
    (shows.phrase_season(sev, TODAY, 2, end=True), "ended March 21, 2025"),
    (shows.phrase_season(sev, TODAY, 7), "no word on a season 7"),
    (shows.phrase_status(sev, TODAY), "renewed for season 3"),
    (shows.phrase_where(sev), "on Apple TV"),
    (shows.phrase_last(sev, TODAY), 'season 2, episode 10, "Cold Harbor", March 21, 2025'),
    (shows.phrase_episodes(sev, TODAY, 2, None), "Season 2 of Severance has 10 episodes"),
]

surv = shows.Show.from_json(show_json(
    id=7, name="Survivor", network=_net("CBS", "US"), webChannel=None,
    _embedded={"seasons": [{"id": 51, "number": 51, "premiereDate": "2026-09-23", "endDate": None, "episodeOrder": 13}],
               "nextepisode": {"season": 51, "number": 11, "name": "", "airdate": "2026-12-02",
                               "airtime": "20:00", "airstamp": "2026-12-03T01:00:00+00:00"}}))
P += [
    (shows.phrase_next(surv, TODAY), "season 51, episode 11, which airs tomorrow at 7 PM on CBS"),
    (shows.phrase_status(surv, TODAY), "airing now"),
]

ended = shows.Show.from_json(show_json(
    name="The Office", status="Ended", premiered="2005-03-24", ended="2013-05-16",
    _embedded={"seasons": [{"id": i, "number": i, "premiereDate": f"{2004 + i}-09-01", "endDate": None,
                            "episodeOrder": 20} for i in range(1, 10)], "previousepisode": None}))
P += [
    (shows.phrase_seasons(ended, TODAY), "ran for 9 seasons, from 2005 to 2013"),
    (shows.phrase_status(ended, TODAY), "No. The Office has ended"),
    (shows.phrase_next(ended, TODAY), "has ended"),
]

dated = shows.Show.from_json(show_json(_embedded={"seasons": [
    {"id": 1, "number": 1, "premiereDate": "2022-02-18", "endDate": "2022-04-08", "episodeOrder": 9},
    {"id": 3, "number": 2, "premiereDate": "2027-01-15", "endDate": None, "episodeOrder": 8}]}))
P += [
    (shows.phrase_season(dated, TODAY, "next"), "Season 2 of Severance comes out January 15, 2027 on Apple TV"),
    (shows.phrase_status(dated, TODAY), "coming back. Season 2 starts January 15, 2027"),
    (shows.phrase_episodes(dated, TODAY, 2, None), "set for 8 episodes"),
]

for reply, want in P:
    check(want in reply, f"phrase {want!r} in {reply!r}")
    spoken = clean_for_tts(reply)
    check(not any(c.isdigit() for c in spoken), f"speakable: {spoken!r}")

check(shows.spoken_day(date(2026, 12, 4), TODAY) == "Friday", "spoken_day: this week is a weekday")
check(shows.spoken_day(date(2026, 12, 20), TODAY) == "Sunday, December 20", "spoken_day: later this year")

# ── Client + followed shows ────────────────────────────────────────────────

state = {"sev": show_json()}
calls = []


def fake_fetch(url):
    calls.append(url)
    if "/search/shows" in url:
        return [{"score": 1.0, "show": {"id": 44933, "name": "Severance"}}]
    if "/shows/44933" in url:
        return state["sev"]
    raise OSError("offline")


client = shows.Client(ttl=0, fetch=fake_fetch)
follows = shows.Follows()
check(client.find("severance").name == "Severance", "client.find resolves through search")

req = parse("follow Severance")
reply = shows.answer(req, client.find("Severance"), client, follows, now=NOW)
check("following Severance" in reply, f"follow: {reply!r}")
reply = shows.answer(req, client.find("Severance"), client, follows, now=NOW)
check("already following" in reply, f"follow twice: {reply!r}")
check(follows.check(client, TODAY) == [], "nothing new right after following")

# Season 3 gets a date, then its premiere day comes.
state["sev"] = show_json(_embedded={"seasons": [
    {"id": 1, "number": 1, "premiereDate": "2022-02-18", "endDate": "2022-04-08", "episodeOrder": 9},
    {"id": 2, "number": 2, "premiereDate": "2025-01-17", "endDate": "2025-03-21", "episodeOrder": 10},
    {"id": 3, "number": 3, "premiereDate": "2027-01-15", "endDate": None, "episodeOrder": 10},
    {"id": 4, "number": 4, "premiereDate": None, "endDate": None, "episodeOrder": None}]})
queued = follows.check(client, TODAY)
check(any("now has a date: January 15, 2027" in q for q in queued), f"date announced: {queued}")
check(any("renewed for season 4" in q for q in queued), f"renewal announced: {queued}")
check(not any("renewed for season 3" in q for q in queued), "a renewal with its date is one line")
check(follows.check(client, TODAY) == [], "each news item is queued once")
news = shows.spoken_news(follows.take(TODAY))
check("January 15" in news, f"morning news: {news!r}")
check(follows.take(TODAY) == [], "news is told once")

premiere_day = date(2027, 1, 15)
state["sev"]["_embedded"]["nextepisode"] = {"season": 3, "number": 1, "name": "", "airdate": "2027-01-15",
                                            "airtime": "", "airstamp": "2027-01-15T08:00:00+00:00"}
queued = follows.check(client, premiere_day)
check(queued == ["Season 3 of Severance premieres today on Apple TV."], f"premiere day: {queued}")
check(follows.take(date(2027, 1, 16)) == [], "a premiere-day notice expires after the day")

check(shows.answer(parse("what shows am I following"), None, client, follows, now=NOW)
      == "You're following Severance.", "list")
check("stopped following Severance" in shows.answer(parse("stop following Severance"),
                                                    client.find("Severance"), client, follows, now=NOW), "unfollow")
check("not following any" in shows.answer(parse("what shows am I following"), None, client, follows, now=NOW),
      "list after unfollow")

# TVmaze down: the cached copy is served.
cached = shows.Client(ttl=0, fetch=fake_fetch)
cached.show(44933)
cached._fetch = lambda url: (_ for _ in ()).throw(OSError("down"))
check(cached.show(44933) is not None, "stale copy served when TVmaze is down")
check(shows.Client(ttl=0, fetch=cached._fetch).show(1) is None, "no copy and no network: None")

# ── The display's card ─────────────────────────────────────────────────────

for text in ["show me the episodes of Survivor", "show Survivor on the screen", "pull up the season of Severance"]:
    r = parse(text)
    check(r is not None and r.kind == "display" and r.title, f"display: {text!r} -> {r}")
    check(classify(text) == "shows", f"routes shows: {text!r} ({classify(text)})")
for text in ["show me", "show it on the screen", "can I see it", "put it up", "show me the episodes"]:
    r = parse_followup(text)
    check(r is not None and r.kind == "display", f"display follow-up: {text!r} -> {r}")

eps = [shows.Episode(51, n, f"Ep {n}", date(2026, 11, 25) + __import__("datetime").timedelta(days=7 * (n - 10)),
                     None, True, 90) for n in (10, 11, 12)]
card = shows.tv_card(surv, TODAY, eps, following=True)
check(card["kind"] == "tv_show" and card["title"] == "Survivor", "card kind/title")
check(card["headline"] == {"label": "Next episode", "big": "Tomorrow, 7 PM", "detail": "Episode 11"},
      f"card headline: {card['headline']}")
check([e["state"] for e in card["episodes"]] == ["aired", "next", "upcoming"], f"card states: {card['episodes']}")
check(card["subtitle"] == "CBS · Wednesdays at 7 PM · Season 51 of 51", f"card subtitle: {card['subtitle']!r}")
check(card["images"] == [] and card["hint"] == "stop following", "card: no poster, following hint")
ended_card = shows.tv_card(ended, TODAY)
check(ended_card["headline"]["big"] == "2005 to 2013" and ended_card["episodes"] == [], f"ended card: {ended_card['headline']}")
sev_card = shows.tv_card(sev, TODAY)
check(sev_card["headline"] == {"label": "Season 3", "big": "No date yet", "detail": "Renewed"}, f"renewed card: {sev_card['headline']}")
check(shows.card_season(surv, TODAY).number == 51, "card lists the next episode's season")

if failed:
    print(f"\n{failed} check(s) failed")
    sys.exit(1)
print("\nAll shows checks passed")
