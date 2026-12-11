#!/usr/bin/env python3
"""Follow-ups that point back at a place (focus.py, intents/followup.py):
"how long to Lowe's" then "what time do they close", "what's their number",
"is the other one open", "how far is it". No network: the commute provider
and OSM tags are fakes.

Run: python3 tests/test_focus.py   (also works under pytest)
"""

import importlib
import sys
from datetime import date
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import answer, focus, hours, pipeline, settings, turn
from antigua_core.commute import CommuteProvider, Place, Reply
from antigua_core.intents.followup import parse_place_followup
from antigua_core.tts_text import clean_for_tts

news_skill = importlib.import_module("antigua_core.skills.news")
maps_skill = importlib.import_module("antigua_core.skills.maps")
knowledge_skill = importlib.import_module("antigua_core.skills.knowledge")

sys.path.insert(0, str(Path(__file__).parent))
from test_pipeline import make_backend

settings.SEARCH_ENABLED = False

MAIN = Place("Lowe's", 39.8, -105.4, street="Main Street", label="the Lowe's on Main Street", osm="way/1")
OTHER = Place("Lowe's", 39.9, -105.5, street="Oak Road", osm="way/2")
TAGS = {
    "way/1": {"opening_hours": "24/7", "phone": "+1 713-555-0100", "addr:housenumber": "1813",
              "addr:street": "Main Street", "addr:city": "Springfield", "website": "https://www.lowes.com/store/1"},
    "way/2": {"opening_hours": "Mo-Su 06:00-06:01"},
}


class FakeCommute:
    """Just enough of CommuteProvider: it remembers trips the real way, so
    the focus is set by the code under test."""
    _remember = CommuteProvider._remember
    _note_drive = CommuteProvider._note_drive
    drive_minutes = CommuteProvider.drive_minutes

    def __init__(self):
        self.trips = []

    def answer(self, req):
        if req.kind == "nearest":
            self._remember(MAIN, None, alts=[OTHER])
            return Reply("The closest Lowe's is on Main Street. The next closest is on Oak Road.")
        self._remember(MAIN, None)
        return Reply("It's about 9 minutes to the Lowe's on Main Street.")

    def trip_reply(self, dest, kind):
        self.trips.append(dest)
        self._remember(dest, None)
        return Reply(f"It's about 12 minutes to {dest.label}.")


def say(text):
    r = pipeline.dispatch_text(text, conversation_id="f1", quiet=True)
    return r["response"]


def setup():
    pipeline.init(make_backend(""))
    turn.B.check_addressed = None
    turn.B.commute = FakeCommute()
    knowledge_skill.last_topic.clear()
    focus.clear()


def _with_tags(fn):
    real = hours.osm_tags
    hours.osm_tags = lambda p: TAGS.get(p.osm, {})
    try:
        fn()
    finally:
        hours.osm_tags = real


def test_parse():
    thu = date(2026, 10, 15)
    want = {
        "What time do they close?": ("close", False, None),
        "and when do they close tomorrow": ("close", False, date(2026, 10, 16)),
        "So what time does it open on Sunday?": ("open", False, date(2026, 10, 18)),
        "Are they open right now?": ("open_now", False, None),
        "is the other one open": ("open_now", True, None),
        "what are their hours": ("hours", False, None),
        "What's their phone number?": ("phone", False, None),
        "what's the number there": ("phone", False, None),
        "what's the address": ("address", False, None),
        "what's their website": ("website", False, None),
        "how far is it": ("eta", False, None),
        "how long would it take to get to the other one": ("eta", True, None),
        "how long to get there": ("eta", False, None),
        "Do you know how late they're open": ("close", False, None),
        "when does Target close": None,                      # a new place, not a follow-up
        "what time is it": None,
        "is it raining": None,
        "how long is the movie": None,
    }
    for text, w in want.items():
        r = parse_place_followup(text, today=thu)
        got = None if r is None else (r.kind, r.alt, r.day)
        assert got == w, (text, got, w)


def test_spoken_details():
    assert hours.spoken_phone("+1 713-555-0100") == "7 1 3, 5 5 5, 0 1 0 0"
    assert clean_for_tts("Their number is 7 1 3, 5 5 5, 0 1 0 0.") == \
        "Their number is seven one three, five five five, zero one zero zero."
    assert hours._spoken_housenumber("1813") == "18 13"
    assert hours._spoken_housenumber("1806") == "18 oh 6"
    assert hours._spoken_housenumber("815") == "815"
    fav = Place("Mom's house", 39.8, -105.4, kind="favorite", private=True)
    assert hours.details("address", fav) == "I keep Mom's house's address private."
    real = hours.osm_tags
    hours.osm_tags = lambda p: {"addr:housenumber": "14128", "addr:street": "MAPLE-RIDGE Road"}
    try:
        assert hours.details("address", Place("X", 0, 0, osm="way/9")) == "It's at 1 4 1 2 8 Maple Ridge Road."
    finally:
        hours.osm_tags = real


def test_lowes_then_they_close():
    """The 2026-11-25 miss: directions, then "what time do they close?"."""
    setup()

    def run():
        assert say("How long would it take to get to Lowe's?") == \
            "It's about 9 minutes to the Lowe's on Main Street."
        assert say("What time do they close?") == "The Lowe's on Main Street is open twenty-four hours."
        assert say("What's their phone number?") == "Their number is 7 1 3, 5 5 5, 0 1 0 0."
        assert say("what's the address") == "It's at 18 13 Main Street in Springfield."
        assert say("what's their website") == "Their website is lowes.com."
        assert say("how far is it") == "It's about 12 minutes to the Lowe's on Main Street."
    _with_tags(run)


def test_the_other_one():
    setup()

    def run():
        say("which Lowe's is closest")
        f = focus.get("place")
        assert f.data is MAIN and f.alts == [OTHER], f
        assert "the Lowe's on Oak Road" in say("is the other one open")
        # "they" now means the one just asked about; the first is the other one.
        assert say("what's their website") == "I don't have a website for the Lowe's on Oak Road."
        assert say("how far is the other one") == "It's about 12 minutes to the Lowe's on Main Street."
    _with_tags(run)


def test_no_focus_or_expired():
    setup()
    assert focus.get() is None
    assert maps_skill.handle_place_followup(turn.Turn("What time do they close?", "f1", 0)) is None
    focus.set("place", MAIN.label, MAIN, "commute")
    focus._current.at -= settings.FOCUS_PLACE_TTL + 1
    assert focus.get() is None
    assert maps_skill.handle_place_followup(turn.Turn("What time do they close?", "f1", 0)) is None


def test_newer_subject_wins():
    """A knowledge subject asked about since the place takes "they"."""
    setup()
    focus.set("place", MAIN.label, MAIN, "commute")
    focus.set("topic", "The Beatles", object(), "knowledge")
    assert maps_skill.handle_place_followup(turn.Turn("when do they close", "f1", 0)) is None


def test_search_subject():
    setup()
    t = turn.Turn("What time do they close?", "f1", 0)
    assert answer._search_subject(t) == ""
    focus.set("place", MAIN.label, MAIN, "commute")
    assert answer._search_subject(t) == "Lowe's, Main Street"
    assert answer._search_subject(turn.Turn("best pizza in town", "f1", 0)) == ""
    fav = Place("Mom's house", 39.8, -105.4, kind="favorite", private=True, street="Elm")
    focus.set("place", "Mom's house", fav, "commute")
    assert answer._search_subject(t) == ""
    focus.set("memory", "", "took the blue pill", "memory")
    assert answer._search_subject(turn.Turn("when did I take it", "f1", 0)) == ""
    focus.set("topic", "Frida Kahlo", object(), "knowledge")
    assert answer._search_subject(turn.Turn("where is it buried", "f1", 0)) == "Frida Kahlo"

    # The router is called with the subject only when there is one.
    calls = []
    turn.B.route_search_with_llm = lambda q, **kw: calls.append((q, kw)) or None
    answer._route_search(turn.Turn("where is it buried", "f1", 0))
    answer._route_search(turn.Turn("best pizza in town", "f1", 0))
    assert calls == [("where is it buried", {"subject": "Frida Kahlo"}), ("best pizza in town", {})], calls


def test_router_prompt_subject():
    from antigua_core import router
    sent = []

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": "SEARCH: 'Lowe's Main Street hours'"}

    real = router.requests.post
    router.requests.post = lambda url, json, timeout: sent.append(json["prompt"]) or _R()
    try:
        q = router.llm_route_search("What time do they close?", ollama_host="x", model="m", timeout=1,
                                    subject="Lowe's, Main Street")
        router.llm_route_search("What time do they close?", ollama_host="x", model="m", timeout=1)
    finally:
        router.requests.post = real
    assert q == "Lowe's Main Street hours", q
    assert "just about: Lowe's, Main Street." in sent[0] and "just about" not in sent[1]


def test_no_hours_goes_to_search():
    setup()
    focus.set("place", "the Taco Stand", Place("Taco Stand", 39.8, -105.4, label="the Taco Stand"), "commute")
    assert maps_skill.handle_place_followup(turn.Turn("when do they close", "f1", 0)) is None


def test_news_follows_across_conversations():
    setup()
    items = [{"title": "Dam repairs finish early", "summary": "The county said..."}]
    news_skill.last_items["n1"] = {"items": items, "expires": 1e12}
    focus.set("news", items[0]["title"], items, "news")
    try:
        assert answer._news_stash(turn.Turn("tell me more about that", "n2", 0)) == {"items": items}
    finally:
        news_skill.last_items.pop("n1", None)


class FakeDisplay:
    takeover = None

    def __init__(self):
        self.collages = []

    def show_image_collage(self, query, images, seconds=30, groups=None):
        self.collages.append((query, images))
        self.takeover = {"kind": "image_search", "query": query, "images": images}


class FakeSearch:
    def __init__(self):
        self.queries = []

    def search_images(self, query, count=6):
        self.queries.append(query)
        return [{"id": "ABCDEF"[i], "url": f"https://pics.test/{query.replace(' ', '_')}_{i}.jpg",
                 "thumb_url": "", "title": f"{query} {i}", "source": "Test", "snippet": "",
                 "aspect_ratio": 1.0} for i in range(6)]


def _pictures_setup():
    setup()
    turn.B.pineda, turn.B.searxng = FakeDisplay(), FakeSearch()
    return turn.B.pineda, turn.B.searxng


def test_picture_phrasings():
    from antigua_core.intents.pineda import parse_pineda_request
    want = {
        "show me pictures of it": ("image_search", "it"),
        "show me a picture": ("image_search", "it"),
        "what does it look like": ("image_search", "it"),
        "show me what she looks like": ("image_search", "she"),
        "So what does that place look like?": ("image_search", "that place"),
        "show me pictures of the other one": ("image_search", "the other one"),
        "show me pictures of capybaras": ("image_search", "capybaras"),
        "what does a capybara look like": None,
    }
    for text, w in want.items():
        assert parse_pineda_request(text) == w, (text, parse_pineda_request(text))


def test_pinned_helpers():
    from antigua_core import image_search as I
    assert I.commons_url("File:Example.jpg") == "https://upload.wikimedia.org/wikipedia/commons/a/a9/Example.jpg"
    assert I.commons_url("Category:Parks") == ""
    assert I.pinned("http://x.test/a.jpg", "t", "s") is None
    pin = I.pinned("https://x.test/a.jpg", "t", "s", 400, 200)
    res = [{"id": "A", "url": "https://y.test/a.jpg"}, {"id": "B", "url": "https://y.test/b.jpg"}]
    got = I.with_pinned([pin], res)
    assert [g["id"] for g in got] == ["A", "B"] and got[0]["aspect_ratio"] == 2.0, got  # same file name: once


def test_pictures_of_the_place():
    display, search = _pictures_setup()
    lowes = Place("Lowe's", 39.8, -105.4, city="Springfield", label="the Lowe's on Main Street", osm="way/1")
    focus.set("place", lowes.label, lowes, "commute")
    real = hours.osm_tags
    hours.osm_tags = lambda p: {"wikimedia_commons": "File:Lowes store.jpg"}
    try:
        reply = say("show me pictures of it")
    finally:
        hours.osm_tags = real
    assert search.queries == ["Lowe's Springfield"], search.queries
    title, images = display.collages[-1]
    assert title == "the Lowe's on Main Street"
    assert images[0]["source"] == "OpenStreetMap" and images[0]["url"].endswith("/Lowes_store.jpg"), images[0]
    assert [i["id"] for i in images] == list("ABCDEF")
    assert reply.startswith("Here are six pictures of the Lowe's on Main Street."), reply
    assert focus.get("place") is not None            # still "they" for "when do they close"


def test_pictures_of_a_topic_and_private_places():
    display, search = _pictures_setup()

    class _Topic:
        image = {"url": "https://upload.wikimedia.org/x/Frida.jpg?utm_source=en.wikipedia.org", "width": 300, "height": 400}

    focus.set("topic", "Frida Kahlo", _Topic(), "knowledge")
    say("what does she look like")
    title, images = display.collages[-1]
    assert search.queries == ["Frida Kahlo"] and title == "Frida Kahlo"
    assert images[0]["source"] == "Wikipedia" and images[0]["aspect_ratio"] == 0.75

    fav = Place("Mom's house", 39.8, -105.4, kind="favorite", private=True)
    focus.set("place", "Mom's house", fav, "commute")
    assert say("show me a picture") == "I don't have pictures of Mom's house."
    assert len(search.queries) == 1                  # nothing searched


def test_picture_search_becomes_the_subject():
    display, search = _pictures_setup()
    say("show me pictures of the potion seller meme")
    f = focus.get()
    assert (f.kind, f.label) == ("images", "the potion seller meme"), f
    assert answer._search_subject(turn.Turn("where is it from", "f1", 0)) == "the potion seller meme"


def test_pictures_with_nothing_in_focus():
    display, search = _pictures_setup()
    say("show me pictures of her")
    assert search.queries == [] and display.collages == []


class MapDisplay(FakeDisplay):
    def __init__(self):
        super().__init__()
        self.maps = []

    def show_map(self, title, pins, route=None, start=None, seconds=60):
        self.maps.append({"title": title, "pins": pins, "route": route or [], "start": start})


class _Trip:
    seconds = 540
    points = [(39.83, -105.47), (39.812345, -105.43), (39.8, -105.4)]


class MapCommute(FakeCommute):
    HOME = Place("home", 39.83123, -105.47456, kind="home", private=True)

    class resolver:
        @staticmethod
        def resolve(dest, nearest=False):
            if "mom" in dest.lower():
                return "found", Place("Mom's house", 39.81234, -105.41678, kind="favorite", private=True)
            return "nearest", (MAIN, OTHER)

    class router:
        @staticmethod
        def route(a, b, steps=False):
            return _Trip()

    def __init__(self):
        super().__init__()
        self.last_trip = None
        home = self.HOME

        class _Places:
            @staticmethod
            def home():
                return home
        self.places = _Places()

    def answer(self, req):
        self._remember(MAIN, _Trip())
        return Reply("It's about 9 minutes to the Lowe's on Main Street.")


def _map_setup():
    setup()
    turn.B.pineda, turn.B.commute = MapDisplay(), MapCommute()
    maps_skill._lettered.places, maps_skill._lettered.until = [], 0.0
    return turn.B.pineda, turn.B.commute


def test_map_phrasings():
    from antigua_core.intents.followup import MapRequest, parse_map_request
    want = {
        "show it on the map": MapRequest(None),
        "Show me on the map.": MapRequest(None),
        "put those on a map": MapRequest(None),
        "map it": MapRequest(None),
        "show me the route": MapRequest(None, True),
        "show me the closest Lowe's on the map": MapRequest("Lowe's"),
        "where is H-E-B on the map": MapRequest("H-E-B"),
        "show me a map of Galveston": MapRequest("Galveston"),
        "show me the route to Costco": MapRequest("Costco", True),
        "show me that place on the map": MapRequest(None),
        "what's on the map": None,
        "show me pictures of maps": None,
    }
    for text, w in want.items():
        assert parse_map_request(text) == w, (text, parse_map_request(text))
    thu = date(2026, 10, 15)
    assert parse_place_followup("how long to B", thu, letters=True).letter == "B"
    assert parse_place_followup("when does bee close", thu, letters=True).letter == "B"
    assert parse_place_followup("directions to C", thu, letters=True).letter == "C"
    assert parse_place_followup("how long to B", thu) is None      # no map up: not a place


def test_map_of_the_closest_then_letters():
    display, commute = _map_setup()

    def run():
        reply = say("show me the closest Lowe's on the map")
        assert reply == ("Here they are on the map. A is the one on Main Street; "
                         "B is the one on Oak Road."), reply
        m = display.maps[-1]
        assert m["title"] == "Lowe's near you" and [p["id"] for p in m["pins"]] == ["A", "B"]
        assert m["pins"][0]["detail"] == "Main Street" and m["route"] == []
        assert say("how long to B") == "It's about 12 minutes to the Lowe's on Oak Road."
        assert say("when does A close") == "The Lowe's on Main Street is open twenty-four hours."
        # "B" is still B on the map after A became "they".
        assert say("how far is B") == "It's about 12 minutes to the Lowe's on Oak Road."
        assert say("how long to D") == "There's no D on the map."
    _with_tags(run)


def test_map_of_the_trip_with_its_route():
    display, commute = _map_setup()
    say("How long would it take to get to Lowe's?")
    assert say("show it on the map") == "Here's the route to the Lowe's on Main Street on the map."
    m = display.maps[-1]
    assert m["title"] == "Route to Lowe's" and len(m["pins"]) == 1
    assert m["pins"][0]["eta"] == "9 min"                # the drive just worked out
    assert m["route"][1] == [39.8123, -105.43]           # 4 decimals
    assert m["start"] == (39.831, -105.475)              # home ~100 m off
    assert focus.get("place").data is MAIN


def test_map_of_a_favorite_and_nothing_in_focus():
    display, commute = _map_setup()
    assert say("show it on the map") == "Which place should I put on the map?"
    say("show me Mom's house on the map")
    pin = display.maps[-1]["pins"][0]
    assert (pin["lat"], pin["lon"], pin["detail"]) == (39.812, -105.417, ""), pin


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
