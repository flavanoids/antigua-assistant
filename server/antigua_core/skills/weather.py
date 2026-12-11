"""The weather at home or elsewhere ("what's the weather", "will it rain in Austin").

With a weather provider (the primary) the provider answers, and a home
forecast becomes the subject "graph that" charts next. Without one (the
offline fallback), current conditions come from the wttr.in cache.
"""

from __future__ import annotations

import logging
import re

from antigua_core import charts, focus, settings, turn, weather
from antigua_core.intents.weather import extract_weather_location, is_simple_query

log = logging.getLogger("antigua_core")

# A future timeframe needs the forecast, not current conditions: the model
# answers it from the 3-day forecast in its prompt.
_FUTURE_RE = re.compile(
    r"\b(tomorrow|tonight|this\s+(?:evening|afternoon|morning|weekend)|"
    r"later|next\s+week|weekend|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday)\b",
    re.IGNORECASE,
)


def format_current(transcript: str) -> str | None:
    """Say the current conditions at home from the wttr.in cache.

    Args:
        transcript: What was heard.

    Returns:
        The summary, or None when the question isn't about right now at home.
    """
    if not is_simple_query(transcript) or _FUTURE_RE.search(transcript):
        return None
    loc = extract_weather_location(transcript)
    if loc and loc != settings.DEFAULT_WEATHER_LOCATION:
        return None
    data = turn.B.weather_cache.get()
    if not data:
        return "Weather data is unavailable right now."
    parts = [f"Currently {data['temp_f']} degrees and {data['desc']}."]
    today = data["forecast"][0] if data.get("forecast") else None
    if today:
        parts.append(f"Today's high is {today['high_f']} with a low of {today['low_f']}.")
        if int(today.get("rain_chance", 0)) > 0:
            parts.append(f"There's a {today['rain_chance']}% chance of rain.")
    return " ".join(parts)


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a weather question.

    Args:
        t: The turn.

    Returns:
        The reply, or None for another city when there is no provider (the
        model answers).
    """
    provider = getattr(turn.B, "weather_provider", None)
    if provider is not None:
        reply = weather.answer(t.transcript, provider)
        if reply:
            log.info("Weather: %s", reply)
            if weather.extract_location_query(t.transcript) is None:  # home only
                now = weather.now_local(provider.home.tz)
                focus.note_series(charts.weather_subject(t.transcript, now), "weather")
            return turn.speak(t, reply)
    reply = format_current(t.transcript)
    if not reply:
        return None
    log.info("Weather shortcut: %s", reply)
    return turn.speak(t, reply)
