"""The living room TV (Apple TV over MCP), and volume and mute for whatever is playing.

A bare "turn it up" or "mute" means the music when some is playing, else
the TV (the soundbar via HDMI-CEC); never Antigua's own voice.
"""

from __future__ import annotations

import logging

from antigua_core import turn
from antigua_core.home_control import spoken_seconds
from antigua_core.intents import utility
from antigua_core.intents.volume import parse_volume_request
from antigua_core.music_intents import MusicIntent
from antigua_core.skills import media

log = logging.getLogger("antigua_core")

_TV_NO_RESPONSE = "The Living Room TV did not respond. Check it is on and connected."
_TV_REPLIES = {
    "tv_power_on": "Turning on the Living Room TV",
    "tv_power_off": "Turning off the Living Room TV",
    "tv_mute": "Muting the Living Room TV",
    "tv_unmute": "Unmuting the Living Room TV",
    "tv_volume_up": "Turning up the Living Room TV volume",
    "tv_volume_down": "Turning down the Living Room TV volume",
    "tv_home": "Going home on the Living Room TV",
    "tv_back": "Going back on the Living Room TV",
    "tv_play": "Resuming the Living Room TV",
    "tv_pause": "Pausing the Living Room TV",
    "tv_restart": "Starting it over",
}
# Pre-rendered confirmations (the files keep their original roku_* names).
_TV_STATIC_AUDIO = {
    "Turning on the Living Room TV": "roku_power_on.wav",
    "Turning off the Living Room TV": "roku_power_off.wav",
    "Muting the Living Room TV": "roku_mute.wav",
    "Unmuting the Living Room TV": "roku_unmute.wav",
    "Turning up the Living Room TV volume": "roku_volume_up.wav",
    "Turning down the Living Room TV volume": "roku_volume_down.wav",
    "Going home on the Living Room TV": "roku_home.wav",
    "Going back on the Living Room TV": "roku_back.wav",
    _TV_NO_RESPONSE: "roku_no_response.wav",
}


def _music_playing() -> bool:
    return turn.B.music is not None and bool(turn.B.music.playing())


def _tv_ready() -> bool:
    return turn.B.home is not None and bool(turn.B.home.tv_available())


def _say(t: turn.Turn, reply: str, action: str) -> turn.Response:
    """Speak a TV reply, from its pre-rendered file when there is one."""
    return turn.speak(t, reply, action=action, static_name=_TV_STATIC_AUDIO.get(reply))


def _ok_reply(action: str, arg: str | None) -> str:
    """What to say after the TV did ``action``."""
    if action in ("tv_skip_forward", "tv_skip_back"):
        way = "ahead" if action == "tv_skip_forward" else "back"
        return f"Skipping {way} {spoken_seconds(int(arg or 0))}"
    if action == "tv_app":
        return f"Opening {turn.B.home.spoken_target(action, arg)}"
    if action == "tv_input":
        return f"Switching to {turn.B.home.spoken_target(action, arg)}"
    return _TV_REPLIES[action]


def handle(t: turn.Turn) -> turn.Response | None:
    """Control or ask about the TV: power, apps, inputs, play, skip, "what's on".

    Args:
        t: The turn.

    Returns:
        The reply, or None when no TV command is recognized (the model answers).
    """
    if not _tv_ready():
        return turn.speak(t, "I can't control the TV right now.")
    parsed = turn.B.home.parse_tv(t.transcript)
    if not parsed:
        return None
    action, arg = parsed
    result = turn.B.home.tv(action, arg)
    if result == "ok":
        reply = _ok_reply(action, arg)
    elif result == "no_app":
        reply = f"I don't see {turn.B.home.spoken_target(action, arg)} on the Living Room TV."
    elif result == "failed":
        reply = _TV_NO_RESPONSE
    else:
        reply = result  # tv_status: the sentence itself
    log.info("TV: %s %s -> %s", action, arg, result)
    return _say(t, reply, action)


def handle_volume(t: turn.Turn) -> turn.Response | None:
    """Turn whatever is playing up or down.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    vol_action = parse_volume_request(t.transcript)
    if vol_action is None:
        return None
    if _music_playing():
        return media.handle_music(t, MusicIntent("control", vol_action))
    if not _tv_ready():
        return turn.speak(t, "I can't control the TV right now.")
    action = f"tv_{vol_action}"
    result = turn.B.home.tv(action)
    log.info("Volume -> TV: %s -> %s", action, result)
    return _say(t, _TV_REPLIES[action] if result == "ok" else _TV_NO_RESPONSE, action)


def handle_volume_set(t: turn.Turn) -> turn.Response | None:
    """Set the volume of whatever is playing to a level ("volume to 30").

    Args:
        t: The turn.

    Returns:
        The reply, or None when no level was said.
    """
    level = utility.parse_volume_level(t.transcript)
    if level is None:
        return None
    if _music_playing():
        return media.handle_music(t, MusicIntent("control", "volume_set", level=level))
    if not _tv_ready():
        return turn.speak(t, "There's nothing playing to change the volume of.")
    result = turn.B.home.tv("tv_volume_set", str(level))
    log.info("Volume set -> TV: %d -> %s", level, result)
    return turn.speak(t, f"TV volume {level}." if result == "ok" else _TV_NO_RESPONSE)


def handle_mute(t: turn.Turn) -> turn.Response | None:
    """Mute or unmute: pauses the music when some is playing, else mutes the TV.

    Args:
        t: The turn.

    Returns:
        The reply (silent when the TV obeyed), or None when the request isn't one.
    """
    action = utility.parse_mute(t.transcript)
    if action is None:
        return None
    if _music_playing() and action == "mute":
        return media.handle_music(t, MusicIntent("control", "pause"))
    if not _tv_ready():
        return turn.speak(t, "There's nothing playing to mute.")
    result = turn.B.home.tv(f"tv_{action}")
    log.info("Mute -> TV: %s -> %s", action, result)
    if result != "ok":
        return turn.speak(t, _TV_NO_RESPONSE)
    return turn.resp(t, "", None, action=f"tv_{action}")
