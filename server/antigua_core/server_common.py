"""Pieces both servers (primary and fallback) need outside the pipeline.

These used to be copied into each server and drifted: the fallback lost the
snoozed-alarm wording, the display-topic gate and the MQTT connect retries.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import socket
import time
from bisect import bisect_right
from datetime import datetime
from threading import Thread
from typing import TYPE_CHECKING, Any, Protocol

import requests
import yaml

from . import settings
from .lazy_model import trim_heap

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from email.message import Message
    from io import BufferedIOBase
    from pathlib import Path
    from typing import Any

log = logging.getLogger("antigua_core")


@functools.cache
def get_http_session() -> requests.Session:
    """One connection-pooled requests.Session for skills' HTTP calls.

    Reusing TCP/TLS connections saves the DNS lookup and handshake each time.
    """
    return requests.Session()


# Display-only MQTT topics, for the optional wall display. They're dropped
# unless display.enabled is set; playback and alarm topics are never gated.
DISPLAY_TOPICS = frozenset(
    {
        "antigua/status",
        "antigua/response",
        "antigua/transcript",
        "antigua/memory",
        "antigua/command",
        "antigua/timer_set",
    }
)


def display_allows(topic: str) -> bool:
    """Whether a message on topic goes out (display topics only when the display is on)."""
    return settings.DISPLAY_ENABLED or topic not in DISPLAY_TOPICS


class MqttClient(Protocol):
    """The parts of a paho client the servers use."""

    def connect(self, host: str, port: int, keepalive: int) -> object:
        """Connect to the broker."""

    def loop_start(self) -> object:
        """Run the network loop in paho's own thread."""

    def publish(self, topic: str, payload: str, qos: int) -> object:
        """Send one message."""


class JsonHandler(Protocol):
    """A request handler that can read its body and answer JSON (http_base)."""

    headers: Message
    rfile: BufferedIOBase

    def send_json(self, code: int, data: object) -> None:
        """Reply with data as JSON."""


def _try_connect(client: MqttClient, host: str, port: int) -> bool:
    try:
        client.connect(host, port, keepalive=60)
        client.loop_start()
    except Exception:  # paho raises socket, DNS and protocol errors alike; retry them all
        log.debug("MQTT connect to %s:%d failed", host, port, exc_info=True)
        return False
    return True


def mqtt_connect(
    client: MqttClient, host: str, port: int, attempts: int = 5, delay: float = 3.0
) -> bool:
    """Connect and start the network loop, retrying a few times at startup.

    The broker's host may still be booting. paho reconnects on its own once
    the first connect succeeds; if every attempt here fails, a background
    thread keeps trying (backing off to 30 s) so a late broker is still found.

    Args:
        client: The paho client.
        host: The broker.
        port: Its port.
        attempts: Tries before handing over to the background thread.
        delay: Seconds between tries (and the first background wait).

    Returns:
        True when connected now; False when the background thread took over.
    """
    for attempt in range(1, attempts + 1):
        if _try_connect(client, host, port):
            log.info("MQTT connected to %s:%d", host, port)
            return True
        log.warning("MQTT connect attempt %d/%d failed", attempt, attempts)
        if attempt < attempts:
            time.sleep(delay)

    def background_reconnect() -> None:
        backoff = delay
        while True:
            time.sleep(backoff)
            if _try_connect(client, host, port):
                log.info("MQTT connected (background reconnect) to %s:%d", host, port)
                return
            backoff = min(backoff * 1.5, 30.0)

    Thread(target=background_reconnect, daemon=True, name="mqtt-reconnect").start()
    log.warning(
        "MQTT connect failed after %d attempts — continuing with background reconnect", attempts
    )
    return False


# Where each daypart begins (hour); before the first it's "late night".
_DAYPART_STARTS = (5, 8, 12, 17, 21)
_DAYPARTS = ("late night", "early morning", "morning", "afternoon", "evening", "night")


def llm_now_str(now: datetime | None = None) -> str:
    """Coarse 'now' for the LLM system prompt: the date and a daypart.

    Exact time and date questions are answered by the time_date skill before
    they reach the LLM. Minute precision made the ~1100-token system message
    unique on every request, which defeated Ollama's prompt-prefix cache and
    cost 0.4-0.6 s of re-evaluation per turn; the hour changes 24x a day.
    """
    now = now or datetime.now().astimezone()
    part = _DAYPARTS[bisect_right(_DAYPART_STARTS, now.hour)]
    return f"{now.strftime('%A, %B %d, %Y')}, around {now.strftime('%-I %p')} ({part})"


def timer_fire_text(label: str, kind: str, message: str | None = None) -> str:
    """What Antigua says when a timer, alarm or reminder rings."""
    if kind == "alarm":
        if "snooze" in label:
            return "Time to get up."
        # A named alarm ("gym alarm for 6:00 AM", see alarm_label) says its name.
        named = re.match(r"(.+?) alarm for ", label)
        if named and named.group(1) != "wake-up":
            return f"Your {named.group(1)} alarm is going off."
        return (
            "Good morning, your alarm is going off."
            if "wake" in label
            else "Your alarm is going off."
        )
    if kind == "reminder":
        return f"Reminder: {message}." if message else "Here's your reminder."
    return f"Your {label} is done."


def audio_file(name: str, *dirs: Path) -> Path | None:
    """The audio file a GET /audio/<name> asks for, from the first dir that has it.

    Only a bare "<name>.wav" or "<name>.ogg" in one of `dirs` is ever served:
    "../x", "a/b.wav" and "/etc/x" (pathlib's `dir / "/etc/x"` IS "/etc/x") are
    refused, since the servers run as root.
    """
    if (
        not name
        or "/" in name
        or "\\" in name
        or name.startswith(".")
        or not name.endswith((".wav", ".ogg"))
    ):
        return None
    for d in dirs:
        p = d / name
        if p.is_file():
            return p
    return None


# Request body caps. A spoken command is a few seconds of 16 kHz mono WAV
# (~32 KB/s), so 32 MB is minutes of headroom; JSON bodies are tiny.
MAX_AUDIO_BYTES = 32 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024


def read_body(handler: JsonHandler, limit: int) -> bytes | None:
    """A request's body, or None after answering 413 to a bad Content-Length.

    A garbled, negative or over-`limit` length is refused. rfile.read(-1) would block until
    the client hangs up, and an unchecked length lets any caller make the
    server buffer as much as it likes. No header means an empty body.
    """
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if not 0 <= length <= limit:
        handler.send_json(413, {"error": f"body must be 0-{limit} bytes"})
        return None
    body: bytes = handler.rfile.read(length)
    return body


def prune_audio(audio_dir: Path, ttl: float, cache_ttl: float = 0, cache_max_bytes: int = 0) -> int:
    """Delete reply WAVs older than ttl seconds; returns the count.

    Content-cached cache_*.wav files live cache_ttl longer: synthesize() never reuses one older than
    that, and skipping them once grew audio_out to 11 GB. A cache hit touches
    its file, so mtime is last use; past cache_max_bytes (0 = no cap) the
    least recently used cache files go first.
    """
    now = time.time()
    removed = 0
    cached = []
    for f in audio_dir.glob("*.wav"):
        try:
            st = f.stat()
        except FileNotFoundError:
            continue
        is_cache = f.name.startswith("cache_")
        if now - st.st_mtime > (ttl + cache_ttl if is_cache else ttl):
            f.unlink(missing_ok=True)
            removed += 1
        elif is_cache:
            cached.append((st.st_mtime, st.st_size, f))
    if cache_max_bytes:
        total = sum(size for _, size, _ in cached)
        for _, size, f in sorted(cached, key=lambda c: c[0]):
            if total <= cache_max_bytes:
                break
            f.unlink(missing_ok=True)
            total -= size
            removed += 1
    return removed


_CLEANUP_EVERY_S = 60
_TRIM_EVERY = 5  # minutes between heap trims (~10 ms each)


def run_cleanup_loop(sweeps: Sequence[Callable[[], object]]) -> None:
    """Run each sweep once a minute, forever; a failing sweep is logged and the rest go on.

    Every few minutes the freed heap is handed back to the system too
    (lazy_model.trim_heap) instead of being kept.

    Args:
        sweeps: The server's cleanups (old audio, conversations, pending state).
    """
    minute = 0
    while True:
        time.sleep(_CLEANUP_EVERY_S)
        minute += 1
        if minute % _TRIM_EVERY == 0:
            trim_heap()
        for sweep in sweeps:
            try:
                sweep()
            except Exception:  # one sweep failing must not stop the others
                log.exception("Cleanup error in %s", getattr(sweep, "__name__", sweep))


def load_config(path: Path) -> dict[str, Any]:
    """The server's YAML config (server.yaml, else its tracked example).

    Args:
        path: The file to read.

    Returns:
        The parsed config.
    """
    with path.open() as f:
        cfg: dict[str, Any] = yaml.safe_load(f)
    return cfg


def publish_json(
    client: MqttClient,
    topic: str,
    payload: object,
    *,
    on_audio: Callable[[str, str], None] | None = None,
) -> None:
    """Publish payload as JSON (QoS 1), unless it's a display topic and the display is off.

    A failed publish is logged, never raised: a turn must not die on MQTT.

    Args:
        client: The paho MQTT client.
        topic: Where to publish.
        payload: Anything json.dumps takes.
        on_audio: Called with (topic, audio_url) just before a payload that
            carries audio goes out (the primary's echo gate).
    """
    if not display_allows(topic):
        return
    if on_audio is not None and isinstance(payload, dict) and payload.get("audio_url"):
        on_audio(topic, payload["audio_url"])
    try:
        client.publish(topic, json.dumps(payload), qos=1)
    except (OSError, ValueError):
        log.warning("MQTT publish to %s failed", topic, exc_info=True)


def address_toward(host: str, default: str) -> str:
    """This machine's address on the route to host (the Pi fetches our audio from it).

    No packet is sent: connecting a UDP socket only picks the route. Over
    WireGuard this is the wg0 address (network/README.md).

    Args:
        host: The Pi's MQTT broker.
        default: The address to use when there's no route yet.

    Returns:
        An IPv4 address.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 80))
            ip: str = s.getsockname()[0]
    except OSError:
        return default
    return ip
