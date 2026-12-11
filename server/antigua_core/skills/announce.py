"""Announcements on the other rooms' speakers: "tell everyone dinner's ready"."""

from __future__ import annotations

from pathlib import Path

from antigua_core import announce as announce_skill
from antigua_core import settings, turn


def _rooms(t: turn.Turn, announcer: announce_skill.Announcer, asked: list[str] | None) -> list[str]:
    """Pick where it plays.

    The rooms named, else everywhere from the phone, else the default
    rooms; said in the kitchen, never back into the kitchen.
    """
    rooms = asked
    if rooms is None:
        rooms = announcer.everywhere if t.source == "phone" else announcer.default
    if t.source != "phone":
        rooms = [r for r in rooms if announcer.rooms.get(r) != announce_skill.KITCHEN] or rooms
    return rooms


def _play_in_kitchen(url: str) -> None:
    settings.mqtt_publish("antigua/play", {"audio_url": url})


def handle(t: turn.Turn) -> turn.Response | None:
    """Say a message in other rooms, in the house voice.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = announce_skill.parse(t.transcript)
    if parsed is None:
        return None
    announcer = turn.B.announcer
    if announcer is None:
        return turn.speak(t, "I can't make announcements from here.")
    asked, message = parsed
    rooms = _rooms(t, announcer, asked)
    if t.quiet and t.source != "phone":
        return turn.speak(t, announce_skill.reply(rooms, []))  # a QA dry run stays silent
    wav = turn.B.synthesize(announce_skill.spoken_message(message, t.speaker))
    if not wav:
        return turn.speak(t, "Sorry, I couldn't make the announcement.")
    url = f"{turn.B.audio_url_base()}/audio/{Path(wav).name}"
    done, failed = announcer.announce(rooms, url, kitchen_play=_play_in_kitchen)
    return turn.speak(t, announce_skill.reply(done, failed))
