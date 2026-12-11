"""The Ask Antigua shortcut's door: a small HTTP listener for household devices.

Antigua's own port only answers over wg0, so this is a separate one with a
single job: POST /ask {"text": "...", "device": "Alex's iPhone"} runs the turn
the way a spoken one runs after STT and answers {"reply": ..., ...}; the phone
says or shows the reply itself, nothing plays in the kitchen
(docs/ios_shortcut.md).

Two locks on it: the caller must be on the LAN, wg0 or this host, and must send
the household key (X-Antigua-Key) from phone.key_file, which the shortcut
carries. Without a key file the listener doesn't start.

HTTPS: phones reach it through Caddy on this host (phone.public_url), so the
key never crosses the Wi-Fi in clear, and the listener itself binds loopback
(phone.host). Behind that proxy the peer is 127.0.0.1; the phone's own address
is the last X-Forwarded-For entry, which Caddy writes and only a local process
could forge.

Who's asking: the phone's MAC (from its address) against household devices,
else a household name in the device name ("Alex's iPhone"). That's the speaker
for "remind me", memories and announcements.
"""

import hmac
import ipaddress
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Protocol
from urllib.parse import urlparse

from . import household, server_common

log = logging.getLogger("antigua_core")

MAX_TEXT_CHARS = 500
MIN_KEY_CHARS = 16
DEFAULT_PORT = 9395
DEFAULT_KEY_FILE = "/etc/antigua/phone.key"
EVERY_INTERFACE = ""  # socket's spelling of 0.0.0.0; the default before phone.host existed

Dispatch = Callable[[str, str, str | None], Mapping[str, Any]]


class PersonByAddress(Protocol):
    """presence.Presence, as far as this door needs it."""

    def person_for_ip(self, ip: str) -> str | None:
        """The household member whose device has this address, if any."""


class RecordingPages(Protocol):
    """voice_record.Recorder, as far as this door needs it."""

    def handle(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        """Answer one /rec/... request: (status, content type, body)."""


def read_key(path: str | Path) -> str | None:
    """The household key in `path`, or None when it is missing or too short."""
    try:
        key = Path(path).read_text().strip()
    except OSError:
        return None
    return key if len(key) >= MIN_KEY_CHARS else None


def allowed_client(ip: str) -> bool:
    """True for a LAN, wg0, link-local or loopback address."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


def client_ip(peer: str, forwarded_for: str | None) -> str:
    """The caller's address: the peer, or behind the local proxy the address it forwarded."""
    try:
        local = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        local = False
    if local and forwarded_for:
        return forwarded_for.rsplit(",", 1)[-1].strip()
    return peer


def person_from_device(name: str) -> str | None:
    """'Alex's iPhone' -> 'Alex'; None unless exactly one household name is in it."""
    if not name:
        return None
    found = {household.canonical(m.group(1)) for m in household.people()["query"].finditer(name)}
    found.discard(None)
    return found.pop() if len(found) == 1 else None


@dataclass(frozen=True)
class Door:
    """What one phone listener answers with.

    dispatch(text, conversation_id, speaker) is the pipeline's turn. recorder
    serves the /rec/... pages ("train my voice"): LAN-only, no key, the one-time
    token in the link is the key.
    """

    key: str
    dispatch: Dispatch
    presence: PersonByAddress | None = None
    recorder: RecordingPages | None = None


class PhoneHandler(BaseHTTPRequestHandler):
    """The phone door's requests; make_handler() binds a Door to it."""

    server_version = "Antigua"
    sys_version = ""
    door: Door

    @property
    def caller(self) -> str:
        """The phone's address, through the local proxy when there is one."""
        return client_ip(self.client_address[0], self.headers.get("X-Forwarded-For"))

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Access lines go to debug, under the phone's own address."""
        log.debug("phone %s - %s", self.caller, fmt % args)

    def send_json(self, code: int, data: object) -> None:
        """Answer with a JSON body."""
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _gate(self) -> bool:
        ip = self.caller
        if not allowed_client(ip):
            log.warning("phone: refused %s (not on the LAN)", ip)
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "LAN only"})
            return False
        sent = self.headers.get("X-Antigua-Key", "")
        if not hmac.compare_digest(sent.encode(), self.door.key.encode()):
            log.warning("phone: bad key from %s", ip)
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "wrong or missing X-Antigua-Key"})
            return False
        return True

    def _rec(self, method: str) -> bool:
        path = urlparse(self.path).path
        recorder = self.door.recorder
        if recorder is None or not path.startswith("/rec/"):
            return False
        if not allowed_client(self.caller):
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "LAN only"})
            return True
        body = b""
        if method == "POST":
            read = server_common.read_body(self, server_common.MAX_JSON_BYTES)
            if read is None:
                return True
            body = read
        try:
            code, ctype, out = recorder.handle(method, path, body)
        except Exception:
            log.exception("phone: voice recording page failed")
            code, ctype, out = HTTPStatus.INTERNAL_SERVER_ERROR, "text/plain", b"error"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        cache = "max-age=86400" if path.startswith("/rec/font/") else "no-store"
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(out)
        return True

    def do_GET(self) -> None:
        """The recording pages and /health."""
        if self._rec("GET"):
            return
        if urlparse(self.path).path == "/health":
            self.send_json(HTTPStatus.OK, {"ok": True})
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        """POST /ask (key needed) and the recording pages' uploads."""
        if self._rec("POST"):
            return
        if urlparse(self.path).path != "/ask":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        data = self._ask_body() if self._gate() else None
        if data is not None:
            self._answer(data)

    def _ask_body(self) -> dict[str, Any] | None:
        body = server_common.read_body(self, server_common.MAX_JSON_BYTES)
        if body is None:
            return None
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
            return None
        if not isinstance(data, dict):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "expected an object"})
            return None
        return data

    def _answer(self, data: dict[str, Any]) -> None:
        text = re.sub(r"\s+", " ", str(data.get("text") or "")).strip()[:MAX_TEXT_CHARS]
        if not text:
            self.send_json(
                HTTPStatus.OK, {"reply": "What would you like to ask?", "expects_reply": True}
            )
            return
        ip = self.caller
        device = str(data.get("device") or "")[:80]
        presence = self.door.presence
        by_address = presence.person_for_ip(ip) if presence is not None else None
        person = by_address or person_from_device(device)
        conv = "phone-" + (person or re.sub(r"[^A-Za-z0-9]+", "-", device) or ip).lower()
        log.info("phone: %s (%s, %s) asks %r", person or "someone", device or "?", ip, text)
        try:
            result = self.door.dispatch(text, conv, person)
        except Exception:  # the phone gets an answer either way
            log.exception("phone: turn failed")
            self.send_json(
                HTTPStatus.OK,
                {"reply": "Sorry, something went wrong on my end.", "expects_reply": False},
            )
            return
        reply = str(result.get("response") or "").strip() or "Sorry, I didn't catch that."
        self.send_json(
            HTTPStatus.OK,
            {
                "reply": reply,
                "expects_reply": bool(result.get("expects_reply")),
                "person": person,
                "action": result.get("action", ""),
            },
        )


def make_handler(
    key: str,
    dispatch: Dispatch,
    presence: PersonByAddress | None = None,
    recorder: RecordingPages | None = None,
) -> type[BaseHTTPRequestHandler]:
    """A PhoneHandler class bound to this key and these backends (see Door)."""
    door = Door(key, dispatch, presence, recorder)
    return type("PhoneHandler", (PhoneHandler,), {"door": door})


def link_base(cfg: Mapping[str, Any], lan_host: str) -> str:
    """Where a phone opens this door: phone.public_url, else plain http on the LAN address."""
    p = cfg.get("phone") or {}
    public = str(p.get("public_url") or "").rstrip("/")
    return public or f"http://{lan_host}:{int(p.get('port', DEFAULT_PORT))}"


def start(
    cfg: Mapping[str, Any],
    dispatch: Dispatch,
    presence: PersonByAddress | None = None,
    recorder: RecordingPages | None = None,
) -> ThreadingHTTPServer | None:
    """Start the phone door in a thread; None when it is off or has no key."""
    p = cfg.get("phone") or {}
    if not p or not p.get("enabled", True):
        return None
    key_file = p.get("key_file", DEFAULT_KEY_FILE)
    key = read_key(key_file)
    if key is None:
        log.warning(
            "phone: no key in %s (%d+ characters) — Ask Antigua is off", key_file, MIN_KEY_CHARS
        )
        return None
    host, port = str(p.get("host", EVERY_INTERFACE)), int(p.get("port", DEFAULT_PORT))
    server = ThreadingHTTPServer((host, port), make_handler(key, dispatch, presence, recorder))
    server.daemon_threads = True
    Thread(target=server.serve_forever, name="phone-http", daemon=True).start()
    log.info("phone: Ask Antigua on %s:%d", host or "*", port)
    return server
