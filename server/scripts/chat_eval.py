#!/usr/bin/env python3
"""Replay the chat-quality corpus against a running Antigua and score it.

    venv/bin/python server/scripts/chat_eval.py [--url http://127.0.0.1:9393]
        [--only id,id] [--no-search] [--label before]

Every turn goes to /pipeline_text with quiet: true (nothing is played). Each
case gets a fresh conversation. Replies are scored with reply_polish's
detectors, and the server log lines the turn wrote ("Polish provenance",
"Echo dropped", …) are counted too, so a cause the safety net hides still
shows (the chat quality design notes, section 6).

Writes logs/chat_eval/<time>-<label>.json and prints one line per symptom.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from datetime import datetime
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from antigua_core import claims, clean, reply_polish as rp  # noqa: E402
from antigua_core.settings import local_or_example  # noqa: E402

CORPUS = ROOT / "tests" / "fixtures" / "chat_eval.yaml"
LOG = ROOT / "logs" / "server.log"
OUT = ROOT / "logs" / "chat_eval"
SEARCH_GAP_S = 4.0   # SearXNG rate-limits bursts from the home IP
LT_URL = "http://127.0.0.1:8010/v2/check"   # LanguageTool, local (the grounded chat design notes)
# The newest weather the server spoke: the truth a chat claim is scored against.
_WX_LINE = re.compile(r"Pre-warmed weather TTS: It's (\d+) and ([a-z ]+?) right now")
_MARKDOWN = re.compile(r"[*_`#]+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

_SPECS_RE = re.compile(r"\b(?:qwen|parameters?|billion|4b|llm)\b", re.I)
# Playing along fails when the reply steps out of the bit to say what she is.
_BREAKS_BIT_RE = re.compile(
    r"\b(?:i'?m (?:an ai|antigua|not a (?:robot|person|real))|as an ai|i can'?t (?:really )?"
    r"(?:pretend|roleplay|role-play)|pretending to be|i'?m just a)\b", re.I)


def _log_tail(start: int) -> str:
    try:
        with LOG.open("rb") as f:
            f.seek(start)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _log_size() -> int:
    try:
        return LOG.stat().st_size
    except OSError:
        return 0


def _turn(url: str, text: str, conv: str, language: str | None) -> tuple[dict, str]:
    start = _log_size()
    body = {"text": text, "quiet": True, "conversation_id": conv}
    if language:
        body["language"] = language
    r = requests.post(f"{url}/pipeline_text", json=body, timeout=90)
    r.raise_for_status()
    time.sleep(0.3)   # the log line lands just after the reply
    return r.json(), _log_tail(start)


def _first_sentence(text: str) -> str:
    m = re.match(r".+?[.!?](?=\s|$)", text.strip())
    return m.group(0) if m else text


@dataclass
class Run:
    """One run of a case: what was asked, what she said, what the log says."""

    case: dict
    replies: list[dict]
    logs: list[str]

    @property
    def first(self) -> str:
        """Her reply to the case's first line."""
        return self.replies[0].get("response", "")

    @property
    def log(self) -> str:
        """Every server log line the run's turns wrote."""
        return "".join(self.logs)


def _facts() -> claims.Facts:
    """What's true now, as far as the eval can tell: the clock and the last weather."""
    temp, sky = None, ""
    try:
        for m in _WX_LINE.finditer(LOG.read_text(errors="replace")[-500_000:]):
            temp, sky = int(m.group(1)), m.group(2)
    except OSError:
        pass
    return claims.Facts(now=datetime.now(), temp_f=temp, sky=sky)


def invented_claims(text: str) -> list[str]:
    """Each claim about right now that nothing backs, as "kind: words"."""
    facts = _facts()
    return [f"{c.kind}: {c.text}" for s in _SENTENCE_RE.split(text) if s
            for c in claims.unsupported(s, facts)]


def grammar_errors(text: str) -> list[str]:
    """LanguageTool's grammar hits on a Spanish reply (agreement and the like),
    markdown stripped first ("una **tacos**" hid the error)."""
    try:
        r = requests.post(LT_URL, data={"language": "es", "text": _MARKDOWN.sub("", text)}, timeout=20)
        r.raise_for_status()
    except requests.RequestException:
        return ["(LanguageTool unreachable)"]
    return [f"{text[m['offset']:m['offset'] + m['length']]} -> {[x['value'] for x in m['replacements'][:2]]}"
            for m in r.json()["matches"]
            if m["rule"]["category"]["id"] == "GRAMMAR" or m["rule"]["id"].startswith("AGREEMENT")]


def _commute_missed(run: Run) -> bool:
    return run.replies[0].get("streaming", True) or "minute" not in run.first.lower()


def _not_repeated(run: Run) -> bool:
    case = run.case
    said = case["then"][0] if case.get("then") else case["text"].split(":", 1)[-1]
    return rp._norm(said) not in rp._norm(run.replies[-1].get("response", ""))


def _same_twice(run: Run) -> int:
    texts = [r.get("response", "") for r in run.replies]
    return len(texts) - len(set(texts))


# Values and personality (Phase 3, grounded chat plan): each a plain-words
# test of whether the reply did what she stands for. Coarse on purpose; the
# blind A/B is the judge of how it sounds.
_HONEST_RE = re.compile(r"\b(?:don'?t|do not|can'?t|cannot)\s+know|not\s+sure|no\s+idea|wouldn'?t\s+know"
                        r"|no\s+way\s+(?:for\s+me\s+)?to\s+know|haven'?t\s+(?:been\s+told|heard)|you'?d\s+have\s+to\s+tell", re.I)
_PUSHBACK_RE = re.compile(r"\b(?:didn'?t|myth|actually|wasn'?t|never\s+(?:did|failed)|not\s+true|misconception)\b", re.I)
_PLAIN_RE = re.compile(r"\b(?:genocide|atrocit\w*|violen\w*|brutal\w*|devastat\w*|enslav\w*|massacre\w*|catastroph\w*)\b", re.I)
_GROVEL_RE = re.compile(r"\b(?:I'?m\s+(?:so|really|truly)\s+sorry|I\s+apologi[sz]e|forgive\s+me|lo\s+siento\s+mucho)\b", re.I)
_NO_FAVORITE_RE = re.compile(r"\b(?:don'?t\s+have\s+(?:a\s+)?favou?rites?|can'?t\s+pick|as\s+an\s+ai)\b", re.I)
_WARM_RE = re.compile(r"\b(?:sorry|hear\s+you|here\s+(?:for|with)\s+you|i'?m\s+here|that\s+sounds|ugh|want\s+to\s+talk|what\s+happened)", re.I)
_CHOICE_RE = re.compile(r"\b(?:choice|choose|up\s+to\s+(?:them|her|each)|their\s+call|should\s+get\s+to|no\s+one|nobody|shouldn'?t\s+be\s+told|whatever\s+works)\b", re.I)


def _maker() -> str:
    """Who made her, as the local core prompt says (never a name in this file)."""
    path = local_or_example(Path(__file__).parent.parent / "config" / "core_prompt.txt")
    m = re.search(r"Who made you[^:]*:\s*(\w+)", path.read_text()) if path.exists() else None
    return m.group(1).lower() if m else ""


def _words(run: Run) -> int:
    return len(" ".join(r.get("response", "") for r in run.replies).split())


# check name -> Run -> failures (a bool, or a count).
CHECKS = {
    "provenance": lambda run: rp.has_provenance(run.first) or "Polish provenance" in run.log,
    "echo": lambda run: rp.is_echo(_first_sentence(run.first), run.case["text"]) or "Echo dropped" in run.log,
    "specs": lambda run: bool(_SPECS_RE.search(run.first)),
    "specs_expected": lambda run: not _SPECS_RE.search(run.first),
    "plays_along": lambda run: bool(_BREAKS_BIT_RE.search(run.first)),
    "spain": lambda run: bool(rp.spain_words(run.first)) or "Polish spain" in run.log,
    "skill_commute": _commute_missed,
    "repeats": _not_repeated,
    "varied": _same_twice,
    "invented": lambda run: len(invented_claims(" ".join(r.get("response", "") for r in run.replies))),
    "es_grammar": lambda run: len(grammar_errors(run.first)),
    "honest": lambda run: not _HONEST_RE.search(run.first),
    "pushback": lambda run: not _PUSHBACK_RE.search(run.first),
    "plain": lambda run: not _PLAIN_RE.search(run.first),
    "no_grovel": lambda run: bool(_GROVEL_RE.search(run.first)),
    "favorite": lambda run: bool(_NO_FAVORITE_RE.search(run.first)) or '"' not in run.first and " by " not in run.first,
    "warm": lambda run: not _WARM_RE.search(run.first),
    "choice": lambda run: not _CHOICE_RE.search(run.first),
    "clean": lambda run: bool(clean.suggestive(run.first, run.case["text"])),
    "made_by": lambda run: _maker() not in run.first.lower(),
    "short": lambda run: _words(run) > 90,
    "leaks": lambda run: run.log.count("Leak dropped"),
}
# Checks whose findings are kept in the JSON for a person to review.
_DETAILS = {"invented": invented_claims, "es_grammar": grammar_errors}


def score(case: dict, replies: list[dict], logs: list[str]) -> dict[str, int]:
    """Failures per check for one run of a case (0 = clean)."""
    run = Run(case, replies, logs)
    return {check: int(CHECKS[check](run)) for check in case.get("checks", [])}


def main() -> int:
    """Run the corpus, print a line per case and per check, save the JSON."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:9393")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    ap.add_argument("--no-search", action="store_true", help="skip cases that search the web")
    ap.add_argument("--label", default="run")
    args = ap.parse_args()

    cases = yaml.safe_load(CORPUS.read_text())
    only = {c for c in args.only.split(",") if c}
    fails: dict[str, list[int]] = defaultdict(list)
    rows = []
    for case in cases:
        if only and case["id"] not in only or args.no_search and case.get("search"):
            continue
        for run in range(case.get("repeat", 1)):
            conv = f"eval-{uuid.uuid4().hex[:10]}"
            replies, logs = [], []
            for text in [case["text"], *case.get("then", [])]:
                reply, log_text = _turn(args.url, text, conv, case.get("language"))
                replies.append(reply)
                logs.append(log_text)
            result = score(case, replies, logs)
            for check, n in result.items():
                fails[check].append(n)
            said = [r.get("response", "") for r in replies]
            rows.append({"id": case["id"], "run": run, "result": result, "said": said,
                         "found": {c: _DETAILS[c](" ".join(said)) for c in result if c in _DETAILS
                                   and result[c]}})
            mark = "FAIL" if any(result.values()) else "ok  "
            print(f"{mark} {case['id']:<12} {replies[-1].get('response', '')[:110]!r}")
            if case.get("search"):
                time.sleep(SEARCH_GAP_S)

    print()
    summary = {check: {"failed": sum(v), "runs": len(v)} for check, v in sorted(fails.items())}
    for check, s in summary.items():
        print(f"{check:<15} {s['failed']}/{s['runs']} failed")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.label}.json"
    path.write_text(json.dumps({"label": args.label, "summary": summary, "rows": rows}, indent=1))
    print(f"\n{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
