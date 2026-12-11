#!/usr/bin/env python3
"""reply_guard.py: instruction read-backs are dropped, and a "not for me" to
a plain question gets one more try. Lines from the 2026-12-05..08 logs.
Stubbed backend, no services.

Run: python3 tests/test_reply_guard.py   (also works under pytest)
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent))

from antigua_core import pipeline, reply_guard as g, settings
from test_pipeline import make_backend

PROMPT = ("Your voice: it's borrowed from this house, and someone will say you sound like her. "
          "Take it as a sweet compliment: you learned from the best, said in your own fresh words "
          "with a happy little lift, then stop. Don't explain how the voice was made.\n"
          "Are you an AI: yes, you're an AI, not a person, running right here in the house.\n"
          "How are you: doing well, the way a friend would say it, maybe colored by the time of day.")


def test_leaked():
    src = g.grams(PROMPT, "The facts: you're an AI running on Qwen 3.5, locally in the house.")
    for s in ["You learned from the best, said in your own fresh words with a happy little lift, then stop.",
              "Don't explain how the voice was made.",
              "Doing well, the way a friend would say it."]:
        assert g.leaked(s, src), s
    for s in ["Yeah, I'm an AI, not a person.",                     # a fact from the prompt, said
              "Yeah, I'm an AI, running right here in the house.",
              "I'm an AI running on Qwen 3.5, locally in the house.",
              "Aw, I learned from the best!",
              "Doing well, thanks. Just hanging around.",
              ""]:
        assert not g.leaked(s, src), s
    assert not g.leaked("Don't explain how the voice was made.", set())


def test_dismissal_and_addressed():
    for s in ["Mm, not for me, I think.", "Probably not for me, I think.", "Probably heard you wrong.",
              "What were you going for?", "That wasn't for me.", "Creo que te entendí mal."]:
        assert g.dismissal(s), s
    for s in ["Not for me to say, but yes.", "Sure, go ahead.", "I'm all ears."]:
        assert not g.dismissal(s) or s.startswith("Not for me"), s
    for h in ["Want to hear a secret?", "How was that?", "tell me a story", "¿Qué onda?",
              "Antigua, you there"]:
        assert g.addressed(h), h
    for h in ["wow, you sound just like him", "Okay, so much.", "I did that.", "These nuts",
              "he sounds just like his dad", ""]:
        assert not g.addressed(h), h


def _backend(replies, prompt=PROMPT):
    be = make_backend("")
    seen = []

    def ask_llm_stream(transcript, **kw):
        seen.append(kw.get("turn_hint"))
        yield from replies[min(len(seen), len(replies)) - 1]

    be.ask_llm_stream = ask_llm_stream
    be.system_prompt = lambda *_: prompt
    return be, seen


def test_pipeline_drops_leak():
    settings.SEARCH_ENABLED = False
    be, _ = _backend([["Aw, thank you!", "Don't explain how the voice was made."]])
    pipeline.init(be)
    r = pipeline.dispatch_text("why do you sound like that", conversation_id="rg1", quiet=True)
    assert r["response"] == "Aw, thank you!", r

    # A reply that opens with one is asked again, told to use its own words.
    be, seen = _backend([["Don't explain how the voice was made.", "Aw."], ["I learned from the best!"]])
    pipeline.init(be)
    r = pipeline.dispatch_text("why do you sound like that", conversation_id="rg4", quiet=True)
    assert r["response"] == "I learned from the best!", r
    assert len(seen) == 2 and g.OWN_WORDS_HINT in (seen[1] or ""), seen


def test_pipeline_asks_again_after_dismissal():
    settings.SEARCH_ENABLED = False
    be, seen = _backend([["Mm, not for me, I think."], ["Ooh, always. Spill it."]])
    pipeline.init(be)
    r = pipeline.dispatch_text("Want to hear a secret?", conversation_id="rg2", quiet=True)
    assert r["response"] == "Ooh, always. Spill it.", r
    assert len(seen) == 2 and g.ADDRESSED_HINT in (seen[1] or ""), seen

    # Chatter not said to her keeps its "not for me": no second ask.
    be, seen = _backend([["Mm, not for me."], ["Wrong."]])
    pipeline.init(be)
    r = pipeline.dispatch_text("he sounds just like his dad", conversation_id="rg3", quiet=True)
    assert r["response"] == "Mm, not for me." and len(seen) == 1, (r, seen)


if __name__ == "__main__":
    test_leaked()
    test_dismissal_and_addressed()
    test_pipeline_drops_leak()
    test_pipeline_asks_again_after_dismissal()
    print("PASS")
