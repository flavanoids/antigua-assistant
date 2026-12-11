"""Role questions against recorded Wikidata/Wikipedia answers: the real
lookup path (exact title, popular pick, search, the statements, office
history), offline. A request that isn't in the recording fails the test —
nothing here reaches the network. Refresh: tests/refresh_wikidata_fixture.py.
"""

import json
import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import knowledge, roles

_REC = json.loads((Path(__file__).parent / "fixtures" / "wikidata_roles.json").read_text())


def _key(url, params):
    return url + "?" + json.dumps(params, sort_keys=True, default=str)


class _Replay(knowledge.WikiKnowledge):
    def __init__(self):
        super().__init__(timeout=1)
        self.missed = []

    def _get(self, url, params):
        k = _key(url, params)
        if k not in _REC["responses"]:
            self.missed.append(k)
            raise RuntimeError(f"not recorded: {k[:160]}")
        return _REC["responses"][k]

    def _load_facts(self, topic):
        topic.facts_ready.set()


def test_recorded_questions_get_the_recorded_holders():
    wk = _Replay()
    r = roles.Roles(wk)
    r._cache = {}
    r._cache_put = lambda *a: None  # every question goes the whole way
    for question, names in _REC["expected"].items():
        ans = r.resolve(roles.parse(question))
        got = [h.name for h in ans.people] if ans else None
        assert got == names, (question, got, names)
    assert not wk.missed, wk.missed[:3]


def test_what_the_recording_says():
    e = _REC["expected"]
    assert e["who was the president of Guatemala in 1993"][-1] == "Ramiro de León Carpio"
    assert e["who was the first president of Mexico"] == ["Guadalupe Victoria"]
    assert e["who is Obama's wife"] == ["Michelle Obama"]
    assert "Harry Styles" in e["who are the members of One Direction"]
    assert e["who was the prime minister of the UK in 1990"] == ["Margaret Thatcher", "John Major"]
    assert e["who is the lead singer of Kneecap"] is None


def test_which_one_is_shown_for_a_year():
    wk = _Replay()
    r = roles.Roles(wk)
    r._cache, r._cache_put = {}, (lambda *a: None)
    ans = r.resolve(roles.parse("show me the president of Guatemala in 1993"))
    assert ans.main().name == "Ramiro de León Carpio"   # most of 1993
    assert ans.kicker() == "President of Guatemala, 1993"
    ans = r.resolve(roles.parse("who was the prime minister of the UK in 1990"))
    assert ans.main().name == "Margaret Thatcher"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
