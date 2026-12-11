"""The messages a chat turn sends the model: system prompt, history, the turn.

Prefix stability for Ollama's KV cache: the voice's prompt, the skills this
host covers and the household rules form a prefix that stays the same from
turn to turn, so it's evaluated once. What changes (the time, weather,
timers, alerts) sits after it, and per-turn hints ride on the user's
message, never in the system prompt.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import capabilities, household_memory, netstatus, server_common, sysinfo, turn
from . import settings as core_settings
from .skills import timers as timers_skill
from .spanish import SPANISH_STYLE

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

Message = dict[str, str]


@dataclass(frozen=True)
class ChatTurn:
    """What a chat turn brings.

    Attributes:
        transcript: What was said.
        extra_context: A skill's data for this turn; then no weather is added.
        talk: A talk turn with no data behind it: the short chat prompt, no
            weather (in its context the weather becomes a topic).
        language: "es" asks for a Spanish reply.
        turn_hint: Stage directions (persona.py, household notes), one per line.
    """

    transcript: str
    extra_context: str | None = None
    talk: bool = False
    language: str = "en"
    turn_hint: str | None = None


@dataclass(frozen=True)
class ChatPrompt:
    """How one server writes a chat turn's messages.

    Attributes:
        system_prompt: The voice speaking now's prompt, "full" or "chat" (the short talk prompt).
        weather: The weather lines for a turn that wants them, else None.
        alerts: Active weather alerts for the prompt ("" for none).
        no_think: End the user's message with /no_think (the primary's Qwen; on the
            backup's small model it caused literal meta-commentary).
        language_hints: Add the Spanish-reply and offline hints to the turn.
    """

    system_prompt: Callable[[str], str]
    weather: Callable[[str, list[Message]], list[str] | None]
    alerts: Callable[[], str]
    no_think: bool = True
    language_hints: bool = True

    def system_content(self, chat: ChatTurn, history: list[Message]) -> tuple[str, bool]:
        """The system message.

        Args:
            chat: The turn (its words decide whether weather belongs).
            history: The conversation so far (a weather follow-up counts too).

        Returns:
            (the system message, whether weather data went into it).
        """
        talk = chat.talk and core_settings.CHAT_PROMPT and chat.extra_context is None
        base = (
            self.system_prompt("chat")
            if talk
            else f"{self.system_prompt('full')}\n{capabilities.prompt_block(turn.B)}"
        )
        rules = household_memory.store().rules_block()
        prefix = f"{base}\n{rules}".strip() if rules else base

        dynamic = [f"Current date and time: {server_common.llm_now_str()}."]
        weather = None
        if chat.extra_context is not None:
            dynamic.append(chat.extra_context)
        else:
            weather = None if talk else self.weather(chat.transcript, history)
            dynamic.extend(weather or [])
            timers = timers_skill.format_active_timers()
            if timers:
                dynamic.append(timers)
        alerts = self.alerts()
        if alerts:
            dynamic.append(alerts)
        return f"{prefix}\n" + "\n".join(dynamic), bool(weather)

    def user_content(self, chat: ChatTurn) -> str:
        """The user's message: the words, then this turn's hints.

        A line next to the question is followed by the 4B model far more
        reliably than a rule in the prompt; history keeps the bare transcript.

        Args:
            chat: The turn.

        Returns:
            The message text.
        """
        hint = ""
        if self.language_hints and chat.language == "es":
            hint = f"\n(They spoke Spanish. Reply in {SPANISH_STYLE}.)"
        if chat.turn_hint:
            hint += "".join(f"\n({h})" for h in chat.turn_hint.split("\n") if h)
        if (
            self.language_hints and not netstatus.online()
        ):  # so "is the internet down?" isn't made up
            hint += f"\n({sysinfo.offline_hint()})"
        return f"{chat.transcript}{hint}{' /no_think' if self.no_think else ''}"

    def messages(self, chat: ChatTurn, history: list[Message]) -> tuple[list[Message], bool]:
        """The whole request: system message, history, this turn.

        Args:
            chat: The turn.
            history: The conversation so far (a stale system message is replaced).

        Returns:
            (the messages, whether weather data went into the system message).
        """
        system, weather = self.system_content(chat, history)
        earlier = [m for m in history if m["role"] != "system"]
        user = {"role": "user", "content": self.user_content(chat)}
        return [{"role": "system", "content": system}, *earlier, user], weather
