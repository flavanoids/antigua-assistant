"""Which MQTT topics a server listens to, and what each one does.

Each server registers its topics with a handler that takes the message's
JSON payload; the router subscribes to all of them on every (re)connect
(paho doesn't restore subscriptions) and sends each message to its handler.
A payload that isn't a JSON object is ignored, and a failing handler is
logged without taking the MQTT thread down.
"""

from __future__ import annotations

import json
import logging
from threading import Thread
from typing import TYPE_CHECKING, Any, Protocol

from .skills import timers as timers_skill

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

Payload = dict[str, Any]


class _Subscriber(Protocol):
    def subscribe(self, topics: list[tuple[str, int]]) -> object:
        """Subscribe to (topic, qos) pairs."""


class _Music(Protocol):
    def on_unducked(self, since: float) -> None:
        """The duck lifted; it had started at ``since``."""


class _Message(Protocol):
    topic: str
    payload: bytes


class MqttRouter:
    """Topic -> handler, for one server's MQTT client."""

    def __init__(self) -> None:
        """No topics yet."""
        self._handlers: dict[str, Callable[[Payload], None]] = {}

    def on(self, topic: str, handler: Callable[[Payload], None]) -> None:
        """Handle messages on topic (QoS 1).

        Args:
            topic: The MQTT topic.
            handler: Gets the payload as a dict ({} when it was empty).
        """
        self._handlers[topic] = handler

    @property
    def topics(self) -> list[str]:
        """Every topic registered, in order."""
        return list(self._handlers)

    def on_connect(self, client: _Subscriber, *_args: object) -> None:
        """Paho's on_connect: subscribe to every topic again."""
        client.subscribe([(topic, 1) for topic in self._handlers])

    def on_message(self, _client: object, _userdata: object, msg: _Message) -> None:
        """Paho's on_message: hand the payload to the topic's handler."""
        handler = self._handlers.get(msg.topic)
        if handler is None:
            return
        try:
            payload = json.loads(msg.payload) if msg.payload else {}
        except ValueError:
            log.debug("MQTT %s: payload isn't JSON", msg.topic)
            return
        if not isinstance(payload, dict):
            return
        try:
            handler(payload)
        except Exception:  # one bad message must not stop the MQTT thread
            log.exception("MQTT %s handler failed", msg.topic)


# ── handlers both servers use ──────────────────────────────────────────────


def alarm_acked(payload: Payload) -> None:
    """The satellite stopped ringing one: "stop" after it means the music again."""
    timers_skill.note_alarm_ack(str(payload.get("id", "")))


def rewind_after_duck(music: _Music) -> Callable[[Payload], None]:
    """The kitchen duck lifted: rewind a podcast that started under it (music.py)."""

    def handler(payload: Payload) -> None:
        raw = payload.get("since")
        if not isinstance(raw, (int, float, str)):
            return
        try:
            since = float(raw)
        except ValueError:
            return
        Thread(target=music.on_unducked, args=(since,), daemon=True, name="music-rewind").start()

    return handler
