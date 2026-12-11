#!/usr/bin/env python3
"""The capability registry (antigua_core/capabilities.py) covers every skill.

Fails when a route, a turn_timing.set_route label or a pre-routing handler
has no capability, when one is claimed twice, or when a capability's example
phrase doesn't route to it. The help reply and the "can't" replies are built
from the registry, so a skill missing here is a skill she can't describe.

    python3 tests/test_capabilities.py      # also works under pytest
"""

import os
import re
import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))
os.environ["ANTIGUA_CONFIG"] = str(REPO_ROOT / "server" / "config" / "server.example.yaml")
import antigua_server as srv
from antigua_core import capabilities as caps, pipeline, settings, turn
from antigua_core.intents import utility

CORE = REPO_ROOT / "server" / "antigua_core"


def _runtime_routes():
    """Every literal turn_timing.set_route("...") label in the code."""
    found = set()
    for path in CORE.rglob("*.py"):
        found |= set(re.findall(r'set_route\("([a-z_]+)"\)', path.read_text()))
    return found


def all_routes():
    # HANDLERS plus the model's two routes, the follow-ups' labels, and labels set mid-turn.
    follow_ups = {label for _, label in pipeline._FOLLOW_UPS}
    return set(pipeline.HANDLERS) | {"llm", "memory_query"} | follow_ups | _runtime_routes()


def test_every_route_has_a_capability():
    missing = sorted(r for r in all_routes()
                     if r not in caps.INTERNAL_ROUTES and caps.for_route(r) is None)
    assert not missing, f"routes with no capability in capabilities.py: {missing}"


def test_every_pre_handler_has_a_capability():
    missing = [caps.pre_key(h) for h in pipeline.BEFORE_ROUTING if caps.for_pre_handler(caps.pre_key(h)) is None]
    assert not missing, f"BEFORE_ROUTING handlers with no capability: {missing}"


def test_no_stale_or_duplicate_entries():
    routes = all_routes()
    pre = {caps.pre_key(h) for h in pipeline.BEFORE_ROUTING}
    seen_ids, seen_routes, seen_pre = set(), set(), set()
    for c in caps.CAPABILITIES:
        assert c.id not in seen_ids, f"duplicate capability id {c.id}"
        seen_ids.add(c.id)
        assert c.does and c.examples, f"{c.id}: needs `does` and at least one example"
        for r in c.routes:
            assert r in routes, f"{c.id}: route {r!r} doesn't exist"
            assert r not in seen_routes, f"route {r!r} claimed twice"
            seen_routes.add(r)
        for h in c.pre:
            assert h in pre, f"{c.id}: pre-routing handler {h!r} doesn't exist"
            assert h not in seen_pre, f"handler {h!r} claimed twice"
            seen_pre.add(h)
        for lim in c.limits:
            assert caps.limit(lim).skill == c.id, f"{c.id}: limit {lim!r} names another skill"
        if c.needs:
            assert c.needs in turn.Backend.__dataclass_fields__, f"{c.id}: no Backend.{c.needs}"


def test_examples_route_to_their_capability():
    """Examples are what she'll suggest saying, so each must actually work.
    Pre-routing examples (session commands) are checked by their own tests."""
    settings.configure(srv.cfg)   # other suites' imports reconfigure it
    settings.SEARCH_ENABLED = True
    wrong = []
    for c in caps.CAPABILITIES:
        if not c.routes:
            continue
        for ex in c.examples:
            got = srv.classify(ex)
            if got not in c.routes:
                wrong.append(f"{c.id}: {ex!r} -> {got}")
    assert not wrong, "examples that route elsewhere:\n  " + "\n  ".join(wrong)


def test_domains_point_at_their_own_skill():
    """An example that names any skill's area must name its own skill's
    first, or a near-miss would be steered to the wrong one ("the christmas
    lights" to the Govee lights instead of the plugs)."""
    wrong = []
    for c in caps.CAPABILITIES:
        for ex in c.examples:
            hit = caps.near_miss(ex)
            if hit is not None and hit.id != c.id:
                wrong.append(f"{c.id}: {ex!r} -> {hit.id}")
    assert not wrong, "examples claimed by another skill's domain:\n  " + "\n  ".join(wrong)


def test_help_names_only_what_this_host_has():
    full = caps.help_text()
    assert "play music" in full and "answer questions" in full
    bare = turn.Backend(transcribe=None, synthesize=None, ask_llm_stream=None,
                            audio_url_base=None, memory_store=None, list_store=None,
                            timers=None, weather_cache=None, news_cache=None)
    short = caps.help_text(bare)
    assert "music" not in short and "the TV" not in short and "timers" in short


def test_limits_keep_their_replies():
    assert utility.unsupported_reply("open the garage door") == caps.limit("garage").reply
    assert utility.unsupported_reply("record a voice memo") == caps.limit("memo").reply
    assert utility.unsupported_reply("book a table for two") == "I can't do that."


def test_skills_md_matches_the_registry():
    text = (REPO_ROOT / "SKILLS.md").read_text()
    start, end = text.index(caps.MD_BEGIN), text.index(caps.MD_END) + len(caps.MD_END)
    assert text[start:end] == caps.markdown(), \
        "SKILLS.md is out of date: python3 server/antigua_core/capabilities.py SKILLS.md"


def test_prompt_block_names_what_this_host_has():
    block = caps.prompt_block()
    assert "music" in block and "smart plugs" in block and "track packages" in block
    bare = turn.Backend(transcribe=None, synthesize=None, ask_llm_stream=None,
                            audio_url_base=None, memory_store=None, list_store=None,
                            timers=None, weather_cache=None, news_cache=None)
    assert "music;" not in caps.prompt_block(bare)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
