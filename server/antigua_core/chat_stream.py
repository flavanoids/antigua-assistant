"""Streaming a reply from the local model, a sentence at a time.

The pipeline starts speaking the first sentence while the rest is still
being written. Each server builds the messages (its own prompt and context)
and a ChatModel (its model, limits and timeouts); ChatStream does the rest:
sentence boundaries, a check on each sentence (invented weather, claims the
sources don't back), the turn deadline, and a reply cut off mid-sentence.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import requests

from . import turn_timing

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = logging.getLogger("antigua_core")

TROUBLE = "Sorry, I'm having a little trouble right now."

# A sentence ends at . ! or ? (and any closing quote) before a space or the
# end: "7 p.m. tonight" is not a sentence end; "7 p.m. Then" is.
_SENTENCE_END = re.compile(
    r'(?<=[.!?])(?<![AaPp]\.[Mm]\.)["\'’”)]*(?:\s|$)|(?<=[AaPp]\.[Mm]\.)(?:\s+(?=[A-Z])|$)'
)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


@dataclass(frozen=True)
class ChatModel:
    """One server's chat model and how long it may take.

    Attributes:
        host: Ollama's URL.
        model: The model name.
        num_ctx: Context length (the same everywhere, so Ollama never reloads).
        keep_alive: How long Ollama keeps it loaded ("15m", or -1).
        max_tokens: The usual reply length.
        temperature: The usual creativity.
        timeout: (connect, read) for the request; read is per chunk.
        deadline_s: Cut the reply off after this long in all; None for no limit.
    """

    host: str
    model: str
    num_ctx: int
    keep_alive: str | int
    max_tokens: int
    temperature: float
    timeout: tuple[float, float]
    deadline_s: float | None = None

    def payload(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        stream: bool = True,
    ) -> dict[str, Any]:
        """The /api/chat request for these messages.

        Args:
            messages: System, history and the user's turn.
            max_tokens: Instead of the usual length.
            temperature: Instead of the usual creativity (grounded answers run cooler).
            stream: Whether to stream.

        Returns:
            The JSON body.
        """
        return {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "think": False,
            "options": {
                "num_predict": max_tokens or self.max_tokens,
                "temperature": self.temperature if temperature is None else temperature,
                "num_ctx": self.num_ctx,
            },
            "keep_alive": self.keep_alive,
        }


class ChatStream:
    """One reply, as sentences; after iterating, ``text`` is what was kept and said.

    ``failed`` says the model couldn't be reached or broke off before saying
    anything: the apology was said instead, and nothing belongs in history.

    ``check`` sees each sentence and returns why to drop it ("weather",
    "ungrounded"), or None to keep it; the reasons are kept in ``dropped``.
    """

    def __init__(
        self,
        model: ChatModel,
        messages: list[dict[str, str]],
        *,
        check: Callable[[str], str | None] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> None:
        """Prepare the request (nothing is sent until iteration).

        Args:
            model: The server's chat model.
            messages: The conversation, system prompt first.
            check: Why to drop a sentence, or None to keep it.
            max_tokens: Instead of the usual length.
            temperature: Instead of the usual creativity.
        """
        self.model = model
        self.payload = model.payload(messages, max_tokens=max_tokens, temperature=temperature)
        self.check = check or (lambda _sentence: None)
        self.text = ""
        self.spoke = False
        self.failed = False
        self.dropped: set[str] = set()

    def __iter__(self) -> Iterator[str]:
        """Yield each sentence as soon as it's complete and passes the check."""
        started = time.time()
        try:
            resp = requests.post(
                f"{self.model.host}/api/chat",
                json=self.payload,
                timeout=self.model.timeout,
                stream=True,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            log.warning("LLM stream failed to start: %s", exc)
            self.text, self.failed = TROUBLE, True
            yield TROUBLE
            return
        buf = ""
        try:
            for chunk, done in self._chunks(resp, started):
                buf += chunk
                self.text += chunk
                buf, whole = _split(buf)
                yield from self._keep(whole)
                if done is not None:
                    buf = self._finish(buf, cut_off=done.get("done_reason") == "length")
                    yield from self._keep([buf] if buf else [])
                    buf = ""
                    break
        except Exception:  # a broken stream mid-reply: keep what was said
            log.warning("LLM stream read error", exc_info=True)
            if not self.spoke:
                self.text, self.failed = TROUBLE, True
                yield TROUBLE
                return
        yield from self._tail(buf)
        self.text = _THINK.sub("", self.text).strip()

    def _chunks(
        self, resp: requests.Response, started: float
    ) -> Iterator[tuple[str, dict[str, Any] | None]]:
        """(text, the final message or None) per streamed line, until the deadline."""
        for raw in resp.iter_lines():
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            done = data if data.get("done") else None
            if done is not None:
                _note_stats(done)
            yield data.get("message", {}).get("content", ""), done
            if self.model.deadline_s is not None and time.time() - started > self.model.deadline_s:
                log.warning(
                    "LLM stream passed its %ss deadline — cutting it off", self.model.deadline_s
                )
                return

    def _keep(self, sentences: list[str]) -> Iterator[str]:
        for sentence in sentences:
            reason = self.check(sentence)
            if reason:
                log.info("Dropped %s claim: %r", reason, sentence)
                self.dropped.add(reason)
                continue
            self.spoke = True
            yield sentence

    def _finish(self, buf: str, *, cut_off: bool) -> str:
        """The reply's last words, or "" when num_predict cut them off mid-sentence."""
        trailing = _THINK.sub("", buf).strip()
        if trailing and cut_off and self.spoke and not _SENTENCE_END.search(trailing):
            # "…y de repente me di cuenta de": end on the last whole sentence instead.
            self._drop_fragment(trailing)
            return ""
        return trailing

    def _tail(self, buf: str) -> Iterator[str]:
        """What never reached a sentence end (the deadline, or a broken stream).

        Speaking a fragment means TTS reads out "...narrow streets, but if":
        drop it, unless it is all there is, when a clipped answer beats silence.
        """
        tail = buf.strip()
        if not tail:
            return
        if _SENTENCE_END.search(tail) or not self.spoke or self.check(tail):
            yield from self._keep([tail])
        else:
            self._drop_fragment(tail)

    def _drop_fragment(self, fragment: str) -> None:
        log.info("Dropped truncated trailing fragment: %r", fragment)
        kept = self.text[: self.text.rstrip().rfind(fragment)].rstrip()
        self.text = kept or self.text


def _split(buf: str) -> tuple[str, list[str]]:
    """(what's left, the whole sentences in buf).

    A "." at the very end of what has arrived may be a decimal point ("Qwen
    3." then "5" was spoken as "3. 5"): it waits for the next token.
    """
    sentences = []
    while (m := _SENTENCE_END.search(buf)) and m.end() < len(buf):
        sentence, buf = buf[: m.end()].strip(), buf[m.end() :]
        if sentence:
            sentences.append(sentence)
    return buf, sentences


def _note_stats(done: dict[str, Any]) -> None:
    """Ollama's own numbers for the reply, on the TURN line.

    prompt_tok is the whole prompt, cached or not; prompt_s is the time spent
    on the uncached tail.
    """
    turn_timing.note("prompt_tok", done.get("prompt_eval_count", 0))
    turn_timing.note("prompt_s", f"{done.get('prompt_eval_duration', 0) / 1e9:.2f}")
    if done.get("eval_duration"):
        turn_timing.note(
            "gen_tps", f"{done.get('eval_count', 0) / (done['eval_duration'] / 1e9):.1f}"
        )
