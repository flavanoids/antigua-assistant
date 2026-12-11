"""Things a server says or plays without being asked: alarms, alerts, sounds.

Always in the house voice with the alert tone, whoever's voice is switched
in, so an alert always sounds the same. Both servers build one Unprompted
from their own speech, MQTT and audio URLs.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from threading import Thread
from typing import TYPE_CHECKING

from . import server_common, turn, voices
from .skills import timers as timers_skill

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")


@dataclass(frozen=True)
class Unprompted:
    """Speaks and plays on the satellite unprompted.

    Attributes:
        synthesize: (text, lang, voice=, tone=) -> WAV path, "" on failure.
        publish: The server's MQTT publish.
        audio_url_for: Where the satellite fetches a file from.
    """

    synthesize: Callable[..., str]
    publish: Callable[[str, object], None]
    audio_url_for: Callable[[str], str]

    def speak(self, text: str, lang: str = "en") -> bool:
        """Say text now (doors, rain, flights, the internet).

        Args:
            text: What to say.
            lang: "en" or "es".

        Returns:
            Whether it was synthesized and sent.
        """
        wav = self.synthesize(text, lang, voice=voices.default().id, tone="alert")
        if wav:
            self.publish("antigua/play", {"audio_url": self.audio_url_for(wav)})
        return bool(wav)

    def play_static(self, name: str) -> None:
        """Play a sound from static_audio (chimes, beeps)."""
        self.publish("antigua/play", {"audio_url": self.audio_url_for(name)})

    def security(self, text: str, lang: str = "en") -> None:
        """A security event worth saying out loud (security.py)."""
        if self.speak(text, lang):
            log.info("Security: announced %r", text)

    def timer_fired(self, label: str, kind: str = "timer", message: str | None = None) -> None:
        """Ring a timer, alarm or reminder.

        The satellite rings it until the wake word, "stop", or its cap, then
        publishes antigua/alarm_ack with this ring's id. Lights flash too
        when the house has them.

        Args:
            label: The timer's name.
            kind: timer | alarm | reminder.
            message: A reminder's text.
        """
        fire_id = uuid.uuid4().hex[:8]
        timers_skill.note_alarm_fired(label, kind, message, fire_id)  # for "snooze" / "stop"
        home = turn.B.home if turn.B is not None else None
        if home is not None:
            Thread(target=home.govee_flash, args=(kind,), daemon=True).start()
        text = server_common.timer_fire_text(label, kind, message)
        wav = self.synthesize(text, voice=voices.default().id, tone="alert")
        if wav:
            self.publish(
                "antigua/alarm",
                {
                    "text": text,
                    "audio_url": self.audio_url_for(wav),
                    "label": label,
                    "kind": kind,
                    "id": fire_id,
                },
            )
