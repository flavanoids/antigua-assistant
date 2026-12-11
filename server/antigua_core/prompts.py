"""The system prompt templates (grounded chat, Phase 3).

Her values and personality live once, in config/core_prompt.txt; the full
prompt (system_prompt.txt: core + tasks, skills, lookups) and the short chat
prompt (chat_prompt.txt: core + a few conversation rules) both start with it
through a "{{core}}" line, so an edit to who she is reaches both. Talk turns
with no data behind them get the chat prompt: half the words, so less for a
4B model to repeat back or turn into a topic.

Each file is the local one, else its tracked .example (settings.local_or_example).
"""

from __future__ import annotations

from pathlib import Path

from . import settings, voices
from .settings import local_or_example

KINDS = ("full", "chat")


def load(system_prompt_file: str | Path) -> dict[str, str]:
    """{"full": …, "chat": …} templates with {{core}} filled; chat falls back
    to full when this checkout has no chat prompt."""
    full_path = Path(system_prompt_file)
    core_path = local_or_example(full_path.with_name("core_prompt.txt"))
    core = core_path.read_text().strip() if core_path.exists() else ""

    def fill(path: Path) -> str:
        return path.read_text().replace("{{core}}", core)

    out = {"full": fill(local_or_example(full_path))}
    chat_path = local_or_example(full_path.with_name("chat_prompt.txt"))
    out["chat"] = fill(chat_path) if chat_path.exists() else out["full"]
    return out


def system_prompt(templates: dict[str, str], pack_id: str, kind: str = "full") -> str:
    """The prompt in the voice speaking now: personality follows a switch (voices.py).

    Args:
        templates: The loaded templates (``load``).
        pack_id: The voice pack speaking.
        kind: "full", or "chat" for the short talk prompt (when it's turned on).

    Returns:
        The rendered prompt.
    """
    if kind == "chat" and not settings.CHAT_PROMPT:
        kind = "full"
    pack = voices.packs().get(pack_id) or voices.default()
    prompt: str = voices.render_prompt(templates[kind], pack)
    return prompt.strip()
