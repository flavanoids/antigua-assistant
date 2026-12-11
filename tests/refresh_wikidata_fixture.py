"""Save the Wikidata/Wikipedia answers test_roles_replay.py replays.

    venv/bin/python tests/refresh_wikidata_fixture.py

Re-run when Wikidata changes in a way the tests should follow (a new CEO);
the replay test then checks against what was recorded, offline.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import knowledge, roles
from antigua_core import settings

QUESTIONS = [
    "who was the president of Guatemala in 1993",
    "who was the first president of Mexico",
    "who is Obama's wife",
    "who are the members of One Direction",
    "who is the CEO of Microsoft",
    "who was the prime minister of the UK in 1990",
    "who wrote Dune",
    "who is the head coach of the Dallas Cowboys",
    "who is the screenwriter of Jaws",   # no common role: found by the property's name
    "who is the lead singer of Kneecap",  # nothing in Wikidata: None
]


def slim(out):
    """Only what the code reads: no references or statement ids, no
    qualifiers but start/end, and article text cut short."""
    if isinstance(out, dict):
        out = {k: slim(v) for k, v in out.items()
               if k not in ("references", "hash", "id" if "mainsnak" in out else "_", "qualifiers-order",
                            "lastrevid", "modified", "pageid", "ns", "type" if "mainsnak" in out else "_")}
        if isinstance(out.get("claims"), dict):  # only item-valued claims are read
            out["claims"] = {p: v for p, v in out["claims"].items()
                             if v and v[0].get("mainsnak", {}).get("datatype") == "wikibase-item"}
        if "qualifiers" in out:
            out["qualifiers"] = {k: v for k, v in out["qualifiers"].items() if k in ("P580", "P582")}
        if "value" in out:  # a value: SPARQL binding or datavalue
            for k in ("type", "datatype", "xml:lang", "entity-type", "numeric-id", "timezone",
                      "before", "after", "calendarmodel"):
                out.pop(k, None)
        if isinstance(out.get("value"), dict):
            for k in ("entity-type", "numeric-id", "timezone", "before", "after", "calendarmodel"):
                out["value"].pop(k, None)
        if isinstance(out.get("extract"), str):
            out["extract"] = out["extract"][:1500]
        return out
    if isinstance(out, list):
        return [slim(v) for v in out]
    return out


def key(url: str, params: dict) -> str:
    return url + "?" + json.dumps(params, sort_keys=True, default=str)


class Recording(knowledge.WikiKnowledge):
    def __init__(self):
        super().__init__(timeout=20)
        self.seen: dict = {}

    def _get(self, url, params):
        out = super()._get(url, params)
        self.seen[key(url, params)] = slim(out)
        return out

    def _load_facts(self, topic):  # not needed for roles; keeps the file small
        topic.facts_ready.set()


if __name__ == "__main__":
    settings.DATA_DIR = Path(__import__("tempfile").mkdtemp())  # no role cache from the live data dir
    wk = Recording()
    r = roles.Roles(wk)
    r._cache = {}
    r._cache_put = lambda *a: None
    expected = {}
    for q in QUESTIONS:
        ans = r._resolve(roles.parse(q))
        expected[q] = [h.name for h in ans.people] if ans else None
        print(q, "->", expected[q])
    (HERE / "wikidata_roles.json").write_text(json.dumps({"responses": wk.seen, "expected": expected},
                                                separators=(",", ":"), ensure_ascii=False))
    print(len(wk.seen), "responses")
