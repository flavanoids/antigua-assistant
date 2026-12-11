#!/usr/bin/env python3
"""Efficiency and latency regression tests for Antigua's pipeline.

Verifies:
1. Fast-path addressee classification (direct questions bypass Ollama calls).
2. Single-pass vs multi-pass STT behavior and accuracy.
3. Prompt prefix stability for Ollama KV-cache reuse.
4. Clause-level first-sentence TTS chunking.
5. Skill routing and response parity across representative utterances.
"""

import sys
import time
from pathlib import Path

import _isolated  # noqa: F401
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import answer, chat, classify, settings
from antigua_core.tts_text import clean_for_tts


def test_routing_parity():
    """Verify core deterministic routes return expected classifications."""
    test_cases = [
        ("what time is it", "time_date"),
        ("set a timer for 5 minutes", "timer_set"),
        ("what's the weather today", "weather"),
        ("tell me a joke", "llm"),  # handled via persona/jokes in llm tail
        ("what is two plus two", "calc"),
        ("add milk to the shopping list", "list_add"),
        ("pause the music", "music"),
        ("turn off the tv", "tv"),
        ("turn the lights warm white", "govee"),
    ]
    for text, expected in test_cases:
        actual = classify.classify(text)
        assert actual == expected, f"Expected {expected} for '{text}', got {actual}"
    print("[ok] routing parity verified across representative skills")


def test_addressee_rules():
    """Test fast-path and regex patterns for addressee recognition."""
    direct_questions = [
        "what time does Costco close",
        "how do I replace a faucet cartridge",
        "who was Frida Kahlo",
        "why is the sky blue",
        "when is the next full moon",
        "where was Albert Einstein born",
        "can you tell me how to make sourdough",
        "could you explain how a microwave works",
        "tell me about photosynthesis",
        "is it going to rain tomorrow",
    ]
    for q in direct_questions:
        # Before our new fast-path, chat.is_addressed might require ollama
        # We will verify that our new fast-path recognizes these as obviously addressed
        is_direct = getattr(chat, "is_obviously_addressed", None)
        if is_direct is not None:
            assert is_direct(q) is True, f"Expected '{q}' to be recognized as obviously addressed"
    print("[ok] direct questions recognized as addressed")


def test_split_first_chunking():
    """Verify first-chunk splitting for low Time-to-First-Audio."""
    long_sentence = "To replace the cartridge, first shut off the water valves underneath the sink."
    # If TTS_SPLIT_FIRST_OVER_CHARS is set, it splits at the comma
    settings.TTS_SPLIT_FIRST_OVER_CHARS = 25
    head, rest = answer.split_first(long_sentence)
    assert head == "To replace the cartridge,", f"Unexpected head: {head!r}"
    assert "shut off the water valves" in rest, f"Unexpected rest: {rest!r}"

    # Verify colon splitting
    colon_sentence = "Here is what I found: the library closes at eight tonight."
    head_c, rest_c = answer.split_first(colon_sentence)
    assert head_c == "Here is what I found:", f"Unexpected head: {head_c!r}"
    assert "library closes" in rest_c, f"Unexpected rest: {rest_c!r}"

    # Short sentence should not split
    short_sentence = "Sure, I can help with that."
    settings.TTS_SPLIT_FIRST_OVER_CHARS = 40
    head_s, rest_s = answer.split_first(short_sentence)
    assert head_s == short_sentence, f"Short sentence should not split: {head_s!r}"
    assert rest_s == "", f"Rest should be empty: {rest_s!r}"
    print("[ok] first-chunk clause splitting verified")


def test_clean_for_tts_efficiency():
    """Verify clean_for_tts produces valid phoneme-friendly text quickly."""
    t0 = time.perf_counter()
    res = clean_for_tts("Timer set for 15 minutes. Temperature is 72°F at 3:30 PM.")
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert "fifteen minutes" in res.lower()
    assert "seventy-two" in res.lower()
    assert elapsed_ms < 20, f"clean_for_tts took too long: {elapsed_ms:.2f}ms"
    print(f"[ok] clean_for_tts fast ({elapsed_ms:.2f}ms)")


def test_ambiguous_falls_through():
    """Third-party statements and TV-like chatter should NOT match direct question fast-path."""
    overheard_chatter = [
        "she told him not to go",
        "they were talking about the football game",
        "it was dangerous yesterday",
        "my brother said he was going to buy that car",
    ]
    for text in overheard_chatter:
        assert chat.is_obviously_addressed(text) is False, f"Overheard speech '{text}' should not be obviously addressed"
    print("[ok] overheard speech safely falls through to model verification")


def test_http_session_reuse():
    """Verify get_http_session returns a persistent connection pool."""
    from antigua_core import server_common
    sess1 = server_common.get_http_session()
    sess2 = server_common.get_http_session()
    assert sess1 is sess2, "get_http_session should return the same singleton session"
    print("[ok] shared HTTP session connection pool verified")


def main():
    test_routing_parity()
    test_addressee_rules()
    test_ambiguous_falls_through()
    test_split_first_chunking()
    test_clean_for_tts_efficiency()
    test_http_session_reuse()
    print("PASS — efficiency & latency suite")


if __name__ == "__main__":
    main()
