"""People card (profile.py) and its "show me" phrases (intents/knowledge.py)."""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import profile
from antigua_core.intents.knowledge import is_show_request, show_who_request


def test_show_who_rewrites_to_the_question():
    assert show_who_request("show me who Ada Moreno was") == "who was Ada Moreno"
    assert show_who_request("show me who was Ada Moreno") == "who was Ada Moreno"
    assert show_who_request("show us who the Example Four were") == "who were the Example Four"
    assert show_who_request("show me who she was") is None
    assert show_who_request("show me pictures of Ada Moreno") is None


def test_bare_show_after_an_answer():
    for said in ("show me", "Show me.", "show her", "put him on the screen", "let me see",
                 "show me who she was", "show it on the display"):
        assert is_show_request(said), said
    for said in ("show me pictures of her", "show me the weather", "show me a map"):
        assert not is_show_request(said), said


def test_kicker_prefers_the_description():
    assert profile.kicker("American actress and singer", ["singer", "actor"], False, None) == "Actor"
    assert profile.kicker("", ["lawyer", "politician", "writer"], True, None) == "Politician"
    assert profile.kicker("", ["lawyer", "politician"], True, 1865) == "Historical figure"
    assert profile.kicker("German-born theoretical physicist", [], True, 1955) == "Scientist"
    assert profile.kicker("Mexican painter", ["painter"], False, 1954) == "Artist"


def test_offices_read_short():
    assert profile._office("Member of the Illinois House of Representatives") == \
        "Illinois House of Representatives"
    assert profile._office("President of the United States") == "President of the U.S."


def test_genre_labels_tidied():
    assert profile._tidy("tejano music") == "tejano"
    assert profile._cap("pop, soul") == "Pop, soul"


def test_reissues_are_not_albums():
    for t in ("Fearless (Taylor's Version)", "The Vault (deluxe)", "Abbey Road (Remastered)"):
        assert profile._EDITION.search(t), t
    assert not profile._EDITION.search("Amor Prohibido")


def test_an_open_term_means_in_office_now():
    def term(start, end=None):
        q = {"P580": [{"datavalue": {"value": {"time": f"+{start}-01-03T00:00:00Z"}}}]}
        if end:
            q["P582"] = [{"datavalue": {"value": {"time": f"+{end}-01-03T00:00:00Z"}}}]
        return {"mainsnak": {"datavalue": {"value": {"id": "Q1"}}}, "qualifiers": q}
    rows = profile._offices([term(2019, 2021), term(2021, 2023), term(2025)],
                            lambda _id: "United States representative")
    assert rows == [{"title": "U.S. representative", "meta": "since 2019"}]
