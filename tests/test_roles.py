"""Who holds a role, and who was just mentioned (roles.py): no network."""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import roles
from antigua_core.roles import Holder, parse


def test_role_questions():
    a = parse("show me the president of Guatemala in 1993")
    assert (a.role, a.thing, a.year, a.show) == ("president", "Guatemala", 1993, True)
    a = parse("show me who the president of France is")
    assert (a.role, a.thing, a.show) == ("president", "France", True)
    a = parse("who was the first president of Mexico")
    assert (a.role, a.thing, a.ordinal) == ("president", "Mexico", "first")
    a = parse("who's the member of the Example Four")
    assert (a.role, a.thing) == ("member", "Example Four")
    a = parse("who is Ada Moreno's husband")
    assert (a.role, a.thing) == ("husband", "Ada Moreno")
    a = parse("who wrote Dune")
    assert (a.role, a.thing) == ("author", "Dune")
    a = parse("pull up the CEO of Anthropic on the screen")
    assert (a.role, a.thing, a.show) == ("ceo", "Anthropic", True)


def test_not_role_questions():
    for said in ("who is Ada Moreno", "who are the Example Four", "show me pictures of Paris",
                 "show me the weather in Paris", "what is the capital of France",
                 "who is the weeknd", "set a timer for ten minutes"):
        assert parse(said) is None, said


def test_show_a_name():
    assert roles.parse_show_name("show me Harry") == "Harry"
    assert roles.parse_show_name("pull up Zayn Malik on the screen") == "Zayn Malik"
    assert roles.parse_show_name("show me Ramiro de León Carpio") == "Ramiro de León Carpio"
    for said in ("show me the weather", "show me pictures of cats", "show me him",
                 "show me something funny", "show me how"):
        assert roles.parse_show_name(said) is None, said


def test_who_was_mentioned():
    roles.forget()
    roles.note_reply("The band had five members: Niall Horan, Liam Payne, Harry Styles, "
                     "Louis Tomlinson, and Zayn Malik.")
    assert roles.recall("Harry")[0][0] == "Harry Styles"
    assert roles.recall("malik")[0][0] == "Zayn Malik"
    roles.note("Harry Example", "Q1")
    assert roles.recall("Harry")[0] == ("Harry Example", "Q1")   # newest first
    assert roles.recall("Nobody") == []


def test_names_in_an_answer():
    got = roles.names_in("In 1993 Jorge Serrano Elías was followed by Ramiro de León Carpio, "
                         "after The United Nations spoke.")
    assert "Jorge Serrano Elías" in got and "Ramiro de León Carpio" in got
    assert not any(n.startswith("The ") for n in got)
    assert roles.names_in("It was Niall Horan. They split.") == ["Niall Horan"]
    assert "Tom B. Brown" in roles.names_in("Founders include Tom B. Brown and others.")


def _h(start="", end=""):
    return Holder("Q1", start=start, end=end)


def test_who_held_it_in_a_year():
    a = parse("who was the president of Guatemala in 1993")
    serrano = Holder("Q1", start="+1991-01-14T00:00:00Z", end="+1993-06-01T00:00:00Z")
    espina = Holder("Q2", start="+1993-06-01T00:00:00Z", end="+1993-06-05T00:00:00Z")
    leon = Holder("Q3", start="+1993-06-06T00:00:00Z", end="+1996-01-14T00:00:00Z")
    arzu = Holder("Q4", start="+1996-01-14T00:00:00Z", end="+2000-01-14T00:00:00Z")
    got = roles._pick([(h, "normal") for h in (arzu, leon, serrano, espina)], a)
    assert [h.qid for h in got] == ["Q1", "Q2", "Q3"]
    ans = roles.Answer(a, "Guatemala", "Q774", "head of state", got, "president of Guatemala")
    assert ans.main().qid == "Q3"                         # most of 1993
    assert "6 June 1993 to 14 January 1996" in ans.context()
    assert ans.kicker() == "President of Guatemala, 1993"
    a = parse("who is the CEO of Anthropic")
    assert roles.Answer(a, "Anthropic", "Q1", "ceo", [Holder("Q2")]).kicker() == "CEO of Anthropic"
    a = parse("who are the members of the Example Four")
    assert roles.Answer(a, "Example Four", "Q1", "has part", [Holder("Q2")], group=True).kicker() == ""


def test_current_first_and_previous():
    old = Holder("Q1", start="+2011-08-24T00:00:00Z", end="+2020-01-01T00:00:00Z")
    new = Holder("Q2", start="+2020-01-01T00:00:00Z")
    found = [(old, "normal"), (new, "normal")]
    assert [h.qid for h in roles._pick(found, parse("who is the CEO of Example"))] == ["Q2"]
    assert [h.qid for h in roles._pick(found, parse("who was the first CEO of Example"))] == ["Q1"]
    assert [h.qid for h in roles._pick(found, parse("who was the previous CEO of Example"))] == ["Q1"]
    # A band that split: nobody current, so everyone.
    split = [(Holder("Q5", start="+2010-00-00T00:00:00Z", end="+2016-00-00T00:00:00Z"), "normal"),
             (Holder("Q6", start="+2010-00-00T00:00:00Z", end="+2015-00-00T00:00:00Z"), "normal")]
    assert len(roles._pick(split, parse("who are the members of Example"))) == 2


def test_answers_are_kept():
    class Wk:
        def __init__(self):
            self.calls = 0

        def qid_of(self, title):
            self.calls += 1
            return "Q1"

        def _get(self, url, params):
            self.calls += 1
            if params.get("action") == "wbgetclaims":
                return {"claims": {params["property"]: [
                    {"mainsnak": {"datavalue": {"value": {"id": "Q2"}}}, "rank": "preferred"}]}}
            return {"entities": {i: {"id": i, "labels": {"en": {"value": f"Name {i}"}}}
                                 for i in params["ids"].split("|")}}
    wk = Wk()
    r = roles.Roles(wk)
    a = r.resolve(parse("who is the CEO of Example"))
    assert [h.name for h in a.people] == ["Name Q2"]
    used = wk.calls
    b = roles.Roles(wk).resolve(parse("show me the CEO of Example"))  # a new process: from disk
    assert wk.calls == used and b.people[0].name == "Name Q2" and b.ask.show


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
