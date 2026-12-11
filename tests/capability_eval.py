#!/usr/bin/env python3
"""Capability scorecard: does Antigua know what she can and can't do?

Runs every phrase in fixtures/capability_eval.yaml through dispatch_text with
the test suite's stubbed Backend (no network, no model: the stub LLM says
"Okay."), notes which skill claimed it (a pre-routing handler or the
classified route), and scores it:

  ok             the right skill, or the right "can't"
  false_refusal  she said "can't" to something she can do
  model_guess    it fell through to the language model, which has no list of
                 her skills and guesses
  generic_cant   a correct refusal, but the generic "I can't do that yet"
                 where a specific reason exists
  suggested      not done, but told how to ask the skill it belongs to (no
                 refusal; the Phase 2 safety net)
  acted          a "can you ...?" question that was carried out instead of
                 answered (fine for "can you play music"; not an answer)
  misroute       another skill took it (for not_ability: answered as a
                 question about her abilities when it wasn't one)

Not a pass/fail test (the name keeps pytest away): it's the baseline the
self-knowledge phases are measured against.

    TZ=UTC venv/bin/python tests/capability_eval.py            # table + totals
    TZ=UTC venv/bin/python tests/capability_eval.py --misses   # only the misses
    TZ=UTC venv/bin/python tests/capability_eval.py --json out.json
"""

import argparse
import json
import logging
import os
import sys
from collections import Counter
from pathlib import Path

import yaml

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))
os.environ["ANTIGUA_CONFIG"] = str(REPO_ROOT / "server" / "config" / "server.example.yaml")
logging.disable(logging.WARNING)
import antigua_server  # noqa: F401  — configures settings from the example config
from antigua_core import capabilities as caps, pipeline, settings, turn_timing

sys.path.insert(0, str(Path(__file__).parent))
from test_pipeline import make_backend

FIXTURE = Path(__file__).parent / "fixtures" / "capability_eval.yaml"
KINDS = ("can", "cant", "ask_yes", "ask_no", "not_ability")
GENERIC = "I can't do that."
SUGGESTS = "I'm not sure how to do that one."


def _instrument():
    """Record the route and the pre-routing handler that answered."""
    seen = {}
    real_set_route = turn_timing.set_route

    def set_route(route):
        seen["route"] = route
        real_set_route(route)

    turn_timing.set_route = set_route

    def wrap(fn):
        def inner(t):
            result = fn(t)
            if result is not None:
                seen["pre"] = caps.pre_key(fn)
            return result
        inner.__name__ = fn.__name__
        return inner

    pipeline.BEFORE_ROUTING = tuple(wrap(h) for h in pipeline.BEFORE_ROUTING)
    return seen


def run_case(seen, say):
    seen.clear()
    pipeline.init(make_backend(""))
    try:
        reply = pipeline.dispatch_text(say, conversation_id=os.urandom(4).hex(), quiet=True).get("response", "")
    except Exception as e:  # a stub the handler didn't expect; the route is what we score
        reply = f"<{type(e).__name__}>"
    pre = seen.get("pre")
    route = seen.get("route")
    cap = caps.for_pre_handler(pre) if pre else caps.for_route(route or "")
    return (pre or route or "-"), (cap.id if cap else None), reply


def _limit_reply(lim_id):
    return GENERIC if lim_id == "generic" else caps.limit(lim_id).reply


def score(kind, want, route, skill, reply):
    if kind == "not_ability":   # anything but a capability answer
        return "misroute" if route == "capability" else "ok"
    refused = route == "unsupported"
    if refused and reply.startswith(SUGGESTS):
        return "suggested" if kind in ("can", "ask_yes") else "misroute"
    if route == "llm":
        return "model_guess"
    if kind == "can":
        return "ok" if skill == want else "false_refusal" if refused else "misroute"
    if kind == "ask_yes":
        if route == "capability":
            return "ok"
        return "acted" if skill == want else "false_refusal" if refused else "misroute"
    # cant / ask_no
    if route == "capability" or (refused and reply == _limit_reply(want)):
        return "ok"
    return "generic_cant" if refused else "misroute"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--misses", action="store_true", help="only print cases that aren't ok")
    ap.add_argument("--json", help="write per-case results here")
    args = ap.parse_args()

    settings.SEARCH_ENABLED = True
    seen = _instrument()
    rows = []
    for case in yaml.safe_load(FIXTURE.read_text())["cases"]:
        kind = next(k for k in KINDS if k in case)
        route, skill, reply = run_case(seen, case["say"])
        outcome = score(kind, case[kind], route, skill, reply)
        rows.append({"say": case["say"], "kind": kind, "want": case[kind], "route": route,
                     "skill": skill, "outcome": outcome, "reply": reply})

    for r in rows:
        if args.misses and r["outcome"] == "ok":
            continue
        print(f"{r['outcome']:13} {r['kind']:7} {r['want']:11} {r['route']:22} {r['say']}")

    print()
    by_kind = {k: Counter(r["outcome"] for r in rows if r["kind"] == k) for k in KINDS}
    for k in KINDS:
        n = sum(by_kind[k].values())
        print(f"{k:8} {by_kind[k]['ok']:3}/{n:<3} ok   " +
              "  ".join(f"{o}={c}" for o, c in sorted(by_kind[k].items()) if o != "ok"))
    total = Counter(r["outcome"] for r in rows)
    print(f"{'all':8} {total['ok']:3}/{len(rows):<3} ok   " +
          "  ".join(f"{o}={c}" for o, c in sorted(total.items()) if o != "ok"))
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
