"""Small one-shot jobs for the local model, shared by both servers.

The music router restates a request no pattern knew ("throw on some
Ne-Yo"), the search router decides whether a question needs the web, and
``write_json`` writes structured answers (how-to guides, research plans).
Each server builds one ``OllamaTasks`` with its own model and keep-alive,
so these calls never make Ollama load a different model.
"""

from __future__ import annotations

from dataclasses import dataclass

import requests

from .music_router import llm_route_music
from .router import llm_route_search

_JSON_TEMPERATURE = 0.2
_JSON_MAX_TOKENS = 1200  # a guide or a research plan is a few hundred tokens
_JSON_TIMEOUT_S = 90


@dataclass(frozen=True)
class OllamaTasks:
    """The model, and how to call it, for one server's one-shot jobs."""

    host: str
    model: str
    num_ctx: int
    keep_alive: str | int  # "15m", or -1 to keep it loaded
    router_timeout: float
    search_enabled: bool = True
    music_enabled: bool = True

    def route_music(self, transcript: str) -> str | None:
        """Restate a music request no pattern knew as a command parse_music understands.

        Args:
            transcript: What was said.

        Returns:
            The command, or None when it isn't music (or the model failed).
        """
        return llm_route_music(
            transcript,
            ollama_host=self.host,
            model=self.model,
            timeout=self.router_timeout,
            keep_alive=self.keep_alive,
            num_ctx=self.num_ctx,
            enabled=self.music_enabled,
        )

    def route_search(self, transcript: str, subject: str = "") -> str | None:
        """Ask the model whether this needs the web.

        Args:
            transcript: The question.
            subject: What "they" / "it" means, when the question leans back on it.

        Returns:
            A search query (a router.Research for research), or None.
        """
        query: str | None = llm_route_search(
            transcript,
            ollama_host=self.host,
            model=self.model,
            timeout=self.router_timeout,
            keep_alive=self.keep_alive,
            num_ctx=self.num_ctx,
            enabled=self.search_enabled,
            subject=subject,
        )
        return query

    def write_json(self, prompt: str) -> str:
        """One non-streamed answer in JSON mode, from the same loaded model as the chat.

        Args:
            prompt: What to write.

        Returns:
            The JSON text ("" when the model gave none).

        Raises:
            requests.HTTPError: Ollama answered with an error.
        """
        resp = requests.post(
            f"{self.host}/api/generate",
            json={
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "think": False,
                "format": "json",
                "options": {
                    "temperature": _JSON_TEMPERATURE,
                    "num_predict": _JSON_MAX_TOKENS,
                    "num_ctx": self.num_ctx,
                },
                "keep_alive": self.keep_alive,
            },
            timeout=_JSON_TIMEOUT_S,
        )
        resp.raise_for_status()
        text: str = resp.json().get("response") or ""
        return text
