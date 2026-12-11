"""The HTTP plumbing both servers' request handlers share.

A server's handler subclasses ``AntiguaRequestHandler`` (after its route
mixins: alarms, recipes, mesh) and sets where its reply audio lives and
how it judges its own health. Everything here used to be copied into each
server.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from . import ambient, pipeline, server_common

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

# What a turn's JSON reply carries, and each field's value when the turn didn't set it.
_REPLY_FIELDS: dict[str, object] = {
    "transcript": "",
    "response": "",
    "action": "",
    "stt_time": 0,
    "llm_time": 0,
    "conversation_id": "",
    "streaming": False,
    "end_conversation": False,
    "expects_reply": False,
    "chat_mode": False,
    "recipe_mode": False,
    "starts_playback": False,
    "voice_capture": None,
    "voice_train": False,
    "answer_window_s": None,
}

log = logging.getLogger("antigua_core")


class AntiguaRequestHandler(BaseHTTPRequestHandler):
    """JSON replies, JSON bodies, quiet logging, and HEAD for audio and health."""

    # Where /audio/<name> files are looked for, in order.
    audio_dirs: tuple[Path, ...] = ()
    # Whether GET /audio/ answers byte ranges (the primary's does; HEAD says so).
    byte_ranges = False
    # Where a turn's own uploaded audio is written while it runs.
    upload_dir: Path | None = None
    # The server's MQTT publish and its audio URLs (set by each server).
    publish: Callable[[str, object], None]
    audio_url_for: Callable[[str], str]

    def healthy(self) -> bool:
        """Whether /health should answer 200 (the primary checks its model).

        Returns:
            True when this server can take turns.
        """
        return True

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Log each request at debug level instead of to stderr."""
        log.debug("HTTP: %s", fmt % args)

    def send_json(self, code: int, data: object) -> None:
        """Reply with ``data`` as JSON.

        Args:
            code: The HTTP status.
            data: Anything json.dumps takes.
        """
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def read_json(self, *, empty_ok: bool = False) -> dict[str, Any] | None:
        """The request's JSON object body; on a bad one, the error is already sent.

        Args:
            empty_ok: Read an empty body as {} (the alarm routes) instead of an error.

        Returns:
            The body, or None after replying 413 (too big) or 400 (not a JSON object).
        """
        body = server_common.read_body(self, server_common.MAX_JSON_BYTES)
        if body is None:
            return None
        if empty_ok and not body:
            return {}
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self.send_json(400, {"error": "invalid JSON"})
            return None
        if not isinstance(data, dict):
            self.send_json(400, {"error": "expected a JSON object"})
            return None
        return data

    def conversation_header(self) -> str:
        """The X-Conversation-ID the satellite sent ("" for none)."""
        return self.headers.get("X-Conversation-ID", "")

    def do_HEAD(self) -> None:
        """Answer HEAD for ambient sounds, reply audio and /health; 200 for anything else."""
        path = urlparse(self.path).path
        if ambient.serve(self, path, head=True):
            return
        if path.startswith("/audio/"):
            self._head_audio(path[len("/audio/") :])
            return
        if path == "/health":
            self.send_response(200 if self.healthy() else 503)
            self.send_header("Content-Type", "application/json")
        else:
            self.send_response(200)
        self.end_headers()

    def _head_audio(self, name: str) -> None:
        filepath = server_common.audio_file(name, *self.audio_dirs)
        if filepath is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/ogg" if filepath.suffix == ".ogg" else "audio/wav")
        self.send_header("Content-Length", str(filepath.stat().st_size))
        if self.byte_ranges:
            self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def save_upload(self) -> Path | None:
        """The request's audio body, saved under upload_dir; None after a 413.

        Returns:
            The saved file; the caller deletes it when the turn is done.
        """
        audio = server_common.read_body(self, server_common.MAX_AUDIO_BYTES)
        if audio is None or self.upload_dir is None:
            return None
        path = self.upload_dir / f"_in_{uuid.uuid4().hex[:8]}.wav"
        path.write_bytes(audio)
        return path

    def respond_turn(self, result: dict[str, Any], *, quiet: bool = False, **extra: object) -> None:
        """Answer a turn: its reply as JSON and, unless quiet, on MQTT for the satellite.

        Args:
            result: What the pipeline returned.
            quiet: Skip the MQTT response and "ready" status (QA turns).
            **extra: More fields for the JSON reply (total_s for text turns).
        """
        audio_url = self.audio_url_for(result["audio_file"]) if result.get("audio_file") else ""
        if not quiet:
            self.publish(
                "antigua/response", {"text": result.get("response", ""), "audio_url": audio_url}
            )
            self.publish("antigua/status", {"state": "ready"})
        reply = {name: result.get(name, default) for name, default in _REPLY_FIELDS.items()}
        self.send_json(200, {**reply, "audio_url": audio_url, **extra})

    def handle_pipeline_text(self) -> None:
        """POST /pipeline_text: a typed turn, the same path a spoken one takes after STT.

        Silent unless the body says "quiet": false. "language": "es" runs it as
        if Whisper heard Spanish (chat_eval.py).
        """
        data = self.read_json()
        if data is None:
            return
        text = str(data.get("text") or "").strip()
        if not text:
            self.send_json(400, {"error": "empty text"})
            return
        quiet = bool(data.get("quiet", True))
        language = data.get("language")
        started = time.time()
        result = pipeline.dispatch_text(
            text,
            conversation_id=str(data.get("conversation_id") or "") or self.conversation_header(),
            follow_up=bool(data.get("follow_up", False)),
            quiet=quiet,
            **({"language": language} if language in {"en", "es"} else {}),
        )
        self.respond_turn(result, quiet=quiet, total_s=round(time.time() - started, 2))
