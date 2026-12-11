#!/usr/bin/env python3
"""prompts.py: her values and personality (core_prompt) open both the full
and the short chat prompt (grounded chat, Phase 3). Checks the tracked
.example files, which is what a fresh clone and CI get.

Run: python3 tests/test_prompts.py   (also works under pytest)
"""

import re
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import prompts

CONFIG = Path(__file__).parent.parent / "server" / "config"
SLOTS = {"character", "voice_remark", "defense", "rough_day", "speaking", "humor", "language", "spanish"}


def _examples() -> dict[str, str]:
    """Load from a copy holding only the .example files (what CI sees)."""
    with tempfile.TemporaryDirectory() as d:
        for name in ("system_prompt", "core_prompt", "chat_prompt"):
            shutil.copy(CONFIG / f"{name}.example.txt", Path(d) / f"{name}.example.txt")
        return prompts.load(Path(d) / "system_prompt.txt")


def test_core_in_both():
    """Values and every persona slot reach both prompts; no {{core}} left."""
    t = _examples()
    for kind in prompts.KINDS:
        assert "{{core}}" not in t[kind]
        assert set(re.findall(r"\{\{persona:(\w+)\}\}", t[kind])) == SLOTS, kind
        for value in ("Honesty first", "Everything you say is clean", "not certain",
                      "flawed premise", "casual Mexican Spanish"):
            assert value in t[kind], (kind, value)


def test_chat_is_short_and_has_no_task_rules():
    """The chat prompt drops lookups, news and skills, and stays well under the full one."""
    t = _examples()
    for section in ("NEWS", "THINGS YOU JUST LOOKED UP", "YOUR SKILLS", "FACTUAL ANSWERS"):
        assert section not in t["chat"], section
    assert len(t["chat"].split()) < 0.7 * len(t["full"].split())   # rendered for a voice: ~1,550 vs ~2,850 words


def test_examples_are_public():
    """Tracked prompt files carry placeholder names only: none of this house's
    names, city or postcode (from the local server.yaml, when there is one)."""
    cfg = yaml.safe_load((CONFIG / "server.yaml").read_text()) if (CONFIG / "server.yaml").exists() else {}
    local = [str(p.get("name")) for p in (cfg.get("household") or []) if isinstance(p, dict) and p.get("name")]
    local += [str(v) for v in ((cfg.get("weather") or {}).get("location"), (cfg.get("search") or {}).get("home_city"))
              if v and str(v) != "10001"]
    for name in ("system_prompt", "core_prompt", "chat_prompt"):
        text = (CONFIG / f"{name}.example.txt").read_text()
        for value in local:
            assert not re.search(rf"\b{re.escape(value)}\b", text, re.I), name


def test_chat_falls_back_to_full():
    """A checkout without a chat prompt uses the full one for talk turns too."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "system_prompt.txt").write_text("{{core}}\nTASKS")
        (Path(d) / "core_prompt.txt").write_text("CORE")
        t = prompts.load(Path(d) / "system_prompt.txt")
        assert t["full"] == t["chat"] == "CORE\nTASKS"


if __name__ == "__main__":
    test_core_in_both()
    test_chat_is_short_and_has_no_task_rules()
    test_examples_are_public()
    test_chat_falls_back_to_full()
    print("PASS")
