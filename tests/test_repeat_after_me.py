#!/usr/bin/env python3
""""Repeat after me" (intents/repeat.py, the chat quality design notes F).

Run: python3 tests/test_repeat_after_me.py   (also works under pytest)
"""

import importlib
import sys
from pathlib import Path

import _isolated  # noqa: F401

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent))

from antigua_core import pipeline, settings
from antigua_core.intents.repeat import parse_repeat

repeat_after_me = importlib.import_module("antigua_core.skills.repeat_after_me")
from test_pipeline import make_backend


def test_parse():
    assert parse_repeat("Can you repeat after me?") == ""
    assert parse_repeat("repeat after me please") == ""
    assert parse_repeat("Repeat after me: pineapples are just spiky apples.") == "pineapples are just spiky apples"
    assert parse_repeat("say after me, hello world") == "hello world"
    assert parse_repeat("repeat that") is None
    assert parse_repeat("what did you say") is None


def test_two_turns():
    settings.SEARCH_ENABLED = False
    pipeline.init(make_backend(""))
    r = pipeline.dispatch_text("can you repeat after me", conversation_id="rep", quiet=True)
    assert r["expects_reply"] is True, r
    r = pipeline.dispatch_text("The quick brown fox jumps over the lazy dog.", conversation_id="rep", quiet=True)
    assert r["response"] == "The quick brown fox jumps over the lazy dog.", r
    # Only once: the next line is an ordinary turn again.
    assert "rep" not in repeat_after_me._pending_repeat


def test_say_that_again_still_works():
    pipeline.init(make_backend(""))
    r = pipeline.dispatch_text("repeat that", conversation_id="rep2", quiet=True)
    assert r["response"] == "I haven't said anything lately.", r


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
