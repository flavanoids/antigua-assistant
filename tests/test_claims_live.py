#!/usr/bin/env python3
"""Grounded chat Phase 2: claims.py checks chat replies as they stream. A
made-up first sentence is asked again once; a later one is dropped; true
weather is spoken. Stubbed backend, no services.

Run: python3 tests/test_claims_live.py   (also works under pytest)
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent))

from antigua_core import claims, house_now, pipeline, settings
from test_pipeline import make_backend


def _run(replies, text, conv):
    settings.SEARCH_ENABLED = False
    be = make_backend("")
    seen = []

    def ask_llm_stream(_transcript, **kw):
        seen.append(kw.get("turn_hint"))
        yield from replies[min(len(seen), len(replies)) - 1]

    be.ask_llm_stream = ask_llm_stream
    pipeline.init(be)
    snap = house_now.install(house_now.Sources(
        weather=lambda: (56, "cloudy", "Outside it's 56°F and cloudy, high 57, low 46.")))
    snap.refresh()
    return pipeline.dispatch_text(text, conversation_id=conv, quiet=True), seen


def test_first_sentence_asked_again():
    """A made-up first sentence is never spoken: one more ask, with the hint."""
    r, seen = _run([["You look tired, sit down.", "Want tea?"], ["Doing fine, honestly."]],
                   "how are you doing", "cl1")
    assert r["response"] == "Doing fine, honestly.", r
    assert len(seen) == 2 and claims.RETRY_HINT in (seen[1] or ""), seen


def test_later_sentence_dropped_true_weather_kept():
    """A made-up later sentence is dropped; the true weather is said."""
    r, seen = _run([["Doing fine, honestly.", "I just checked the oven for you.",
                     "It's 56 and cloudy, so soup weather."]], "how are you doing", "cl2")
    assert r["response"] == "Doing fine, honestly. It's 56 and cloudy, so soup weather.", r
    assert len(seen) == 1


if __name__ == "__main__":
    test_first_sentence_asked_again()
    test_later_sentence_dropped_true_weather_kept()
    print("PASS")
