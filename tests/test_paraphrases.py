#!/usr/bin/env python3
"""Ways people actually phrase a skill request (normalize.canonical_question,
the chat quality design notes, C). Add a variant here when one is
seen to miss in the log.

Run: python3 tests/test_paraphrases.py   (also works under pytest)
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core.intents.commute import parse_commute_request
from antigua_core.normalize import canonical_question

ETA = [
    "How long is it going to take me to get to the Galleria?",
    "How long's it gonna take to drive to the Galleria?",
    "How much time is it gonna take us to get over to the Galleria?",
    "how long will it take to get to the Galleria",
    "How long does it take to drive to the Galleria?",
    "how long to get to the galleria",
    "How long is it gonna be to get to the Galleria?",
]
NOT_TRIPS = [
    "How long is it going to take to boil an egg?",
    "How long is it gonna take to charge my phone?",
    "how long is it going to rain",
]


def test_eta_variants():
    for q in ETA:
        r = parse_commute_request(q)
        assert r is not None and r.kind == "eta", (q, r)
        assert r.dest.lower() == "the galleria", (q, r)


def test_not_trips():
    for q in NOT_TRIPS:
        r = parse_commute_request(q)
        assert r is None, (q, r)


def test_canonical_keeps_content():
    assert canonical_question("How long's it gonna take to get to Costco") \
        == "How long will it take to get to Costco"
    assert canonical_question("Are we going to make it to Costco?") == "will we make it to Costco?"
    assert canonical_question("what's up") == "what's up"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
