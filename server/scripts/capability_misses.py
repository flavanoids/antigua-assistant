#!/usr/bin/env python3
"""Daily digest of where Antigua didn't know what she can do (docs/
2026-12-02_capability_awareness_plan.md, Phase 5). Reads server.log and lists:

  unsupported  "I can't ..." replies to commands no skill claimed
  near_miss    commands reworded onto a skill ("Start playing music.")
  suggested    "I'm not sure how to do that one. For ..." (a skill missed it)
  capability   "can you ...?" answered from capabilities.py
  model_cant   the model saying it can't / doesn't have something

The first three and the last are the ones to read: each is a phrasing a
skill's pattern should learn, or a capability the model doesn't know about.
Add the good ones to tests/fixtures/capability_eval.yaml.

  capability_misses.py                        # logs/server.log, the report
  capability_misses.py logs/server.log.1      # yesterday's (rotated daily)
  capability_misses.py --send                 # also send the counts by Telegram

The report (with what was said) stays local; --send sends only the counts,
so household speech never leaves the house. Root's crontab, after the
daily rotation:
  55 23 * * * /usr/bin/python3 <repo>/server/scripts/capability_misses.py --send \
      >> <repo>/logs/capability_misses.log 2>&1
"""

import argparse
import gzip
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))

STT = re.compile(r"STT \[[\d.]+s\]: (.*)")
LLM = re.compile(r"LLM stream \[[\d.]+s\]: (.*)")
TURN = re.compile(r"TURN route=(\S+)")
TAGGED = [
    ("unsupported", re.compile(r"Unsupported: (.*)")),
    ("near_miss", re.compile(r"Near miss: (.*)")),
    ("capability", re.compile(r"Capability: (.*)")),
]
SUGGESTS = "I'm not sure how to do that one."
MODEL_CANT = re.compile(
    r"\b(?:I\s+can'?t|I\s+cannot|I\s+don'?t\s+have|I'?m\s+not\s+able|I'?m\s+unable|"
    r"I\s+have\s+no\s+way)\b", re.I)
ORDER = ("unsupported", "suggested", "near_miss", "capability", "model_cant")


def _lines(path):
    with (gzip.open(path, "rt") if str(path).endswith(".gz") else open(path)) as f:
        yield from f


def scan(lines):
    """Entries per kind. A turn's lines are held until its TURN line, and
    dropped when that marks it qa=1 (a /pipeline_text probe, not the house)."""
    found = {k: [] for k in ORDER}
    turn = []
    heard = said = None
    for line in lines:
        if m := STT.search(line):
            heard, said, turn = m.group(1), None, []
            continue
        if m := LLM.search(line):
            said = m.group(1)
            continue
        for kind, rx in TAGGED:
            if m := rx.search(line):
                entry = m.group(1)
                if kind == "unsupported" and SUGGESTS in entry:
                    kind = "suggested"
                turn.append((kind, entry))
                break
        else:
            m = TURN.search(line)
            if not m:
                continue
            if m.group(1) == "llm" and said and MODEL_CANT.search(said):
                turn.append(("model_cant", f"{heard!r} -> {said!r}"))
            if not re.search(r"\bqa=1\b", line):
                for kind, entry in turn:
                    found[kind].append(entry)
            heard = said = None
            turn = []
    return found


def report(found, source):
    out = [f"capability misses {date.today()} ({source})"]
    for kind in ORDER:
        items = Counter(found[kind])
        out.append(f"\n{kind}: {sum(items.values())}")
        out += [f"  {n}x {text}" if n > 1 else f"  {text}" for text, n in items.most_common(25)]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="*", default=[str(REPO / "logs" / "server.log")])
    ap.add_argument("--send", action="store_true", help="send the counts by Telegram (hermes)")
    args = ap.parse_args()
    found = {k: [] for k in ORDER}
    for path in args.logs:
        for kind, items in scan(_lines(path)).items():
            found[kind] += items
    print(report(found, ", ".join(Path(p).name for p in args.logs)))
    if args.send and any(found[k] for k in ("unsupported", "suggested", "model_cant")):
        from health_alerts import send
        counts = ", ".join(f"{k} {len(found[k])}" for k in ORDER if found[k])
        send(f"Antigua capability misses today: {counts}. Details in logs/capability_misses.log.")


if __name__ == "__main__":
    main()
