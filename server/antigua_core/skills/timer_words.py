"""How timers, alarms and reminders are said: lengths, times, names, which one.

Everything here turns a timer row (``TimerManager.list_active()``) or a
spec into words; nothing here changes a timer. ``timers.py`` uses these to
answer, and the servers put :func:`format_active_timers` in the model's
context.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from antigua_core import spoken, turn
from antigua_core.stores import interval_s, repeat_phrase

if TYPE_CHECKING:
    from antigua_core.intents.timers import TimerRef
    from antigua_core.stores import TimerSpec

Row = dict[str, Any]
"""One active timer, alarm or reminder, as TimerManager.list_active() gives it."""

ORDINAL_SPOKEN = ("first", "second", "third", "fourth", "fifth", "sixth")
COUNT_SPOKEN = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}

_HOUR = 3600
_MINUTE = 60
_DAY = 86400
_A_WEEK = 7
_EXACT_BELOW_S = 90  # under a minute and a half, time left is said to the second


def local_time(ts: float) -> datetime:
    """Return a Unix time as the server's local wall-clock time."""
    return datetime.fromtimestamp(ts, tz=UTC).astimezone()


def today() -> date:
    """Return the server's local date."""
    return datetime.now(tz=UTC).astimezone().date()


def cap(text: str) -> str:
    """Capitalize the first letter only ("your pasta timer" -> "Your pasta timer")."""
    return f"{text[:1].upper()}{text[1:]}"


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}{'s' if n != 1 else ''}"


def format_remaining(seconds: float) -> str:
    """Say a length exactly: "1 hour 5 minutes", "3 minutes 20 seconds".

    Args:
        seconds: The length.

    Returns:
        The length as said, to the second below a minute.
    """
    s = int(seconds)
    if s >= _HOUR:
        h, rem = divmod(s, _HOUR)
        m = rem // _MINUTE
        return _plural(h, "hour") + (f" {_plural(m, 'minute')}" if m else "")
    if s >= _MINUTE:
        m, sec = divmod(s, _MINUTE)
        return _plural(m, "minute") + (f" {_plural(sec, 'second')}" if sec else "")
    return _plural(s, "second")


def round_remaining(seconds: float) -> str:
    """Say time left rounded up to the minute, so a timer doesn't say "14 minutes 59 seconds".

    Args:
        seconds: Time left.

    Returns:
        The time as said; exact under 90 seconds.
    """
    s = round(seconds)
    if s < _EXACT_BELOW_S:
        return format_remaining(s)
    mins = (s + _MINUTE - 1) // _MINUTE
    if mins < _MINUTE:
        return _plural(mins, "minute")
    h, m = divmod(mins, _MINUTE)
    return _plural(h, "hour") + (f" {_plural(m, 'minute')}" if m else "")


def spoken_alarm(entry: Row | TimerSpec) -> str:
    """Say when an alarm rings: "7 AM tomorrow", "7:30 AM every weekday".

    Args:
        entry: An active row, or a spec about to be set.

    Returns:
        The time as said.
    """
    if isinstance(entry, dict):
        fires_at = entry["fires_at"]
        repeat = entry.get("repeat")
    else:
        fires_at = time.time() + entry.seconds
        repeat = entry.repeat
    at = local_time(fires_at)
    base = spoken.clock(at.hour, at.minute)
    if repeat:
        return f"{base} {repeat_phrase(repeat)}"
    now = today()
    if at.date() == now + timedelta(days=1):
        if base == "midnight" and fires_at - time.time() < _DAY:
            return "midnight tonight"
        return f"{base} tomorrow"
    if at.date() != now:
        return f"{base} on {at:%A}"
    return base


def format_set_reply(spec: TimerSpec) -> str:
    """Confirm a newly set timer, alarm or reminder.

    Args:
        spec: What was set.

    Returns:
        The confirmation.
    """
    if spec.kind == "alarm":
        lead = f"{cap(spec.name)} alarm" if spec.name else "Alarm"
        return f"{lead} set for {spoken_alarm(spec)}."
    if spec.kind == "reminder":
        to = f" to {spec.message}" if spec.message else ""
        if interval_s(spec.repeat):
            return f"Okay, I'll remind you{to} {repeat_phrase(spec.repeat or '')}."
        when = (
            f"at {spoken_alarm(spec)}"
            if spec.hour is not None
            else f"in {format_remaining(spec.seconds)}"
        )
        return f"Okay, I'll remind you{to} {when}."
    if spec.name:
        return f"{cap(spec.name)} timer set for {format_remaining(spec.seconds)}."
    return f"Timer set for {format_remaining(spec.seconds)}."


def _active_line(row: Row) -> str:
    if row["kind"] == "alarm":
        return f"{row['label']} ({spoken_alarm(row)})"
    if row["kind"] == "reminder":
        when = (
            spoken_alarm(row)
            if row.get("hour") is not None
            else f"in {format_remaining(row['remaining_s'])}"
        )
        return f"reminder to {row['message'] or 'something'} ({when})"
    paused = " (paused)" if row.get("paused") else ""
    return f"{row['label']}: {format_remaining(row['remaining_s'])} left{paused}"


def format_active_timers() -> str:
    """List what is set, for the model's context.

    Returns:
        "Active: ..." or "No active timers or alarms."
    """
    active = turn.B.timers.list_active()
    if not active:
        return "No active timers or alarms."
    return "Active: " + "; ".join(_active_line(r) for r in active) + "."


def length_phrase(seconds: float) -> str:
    """Say a set length as an adjective: "5-minute", "1 hour 30 minute".

    Args:
        seconds: The length.

    Returns:
        The adjective.
    """
    w = format_remaining(seconds).split()
    pairs = [(w[i], w[i + 1].rstrip("s")) for i in range(0, len(w) - 1, 2)]
    if len(pairs) == 1:
        return f"{pairs[0][0]}-{pairs[0][1]}"
    return " ".join(f"{n} {u}" for n, u in pairs)


def base_desc(row: Row) -> str:
    """Name an entry without telling twins apart: "pasta timer", "7 AM alarm".

    Args:
        row: The entry.

    Returns:
        Its name.
    """
    if row["kind"] == "alarm":
        if row.get("name"):
            return f"{row['name']} alarm"
        return (
            f"{spoken.clock(row['hour'], row['minute'])} alarm"
            if row.get("hour") is not None
            else "alarm"
        )
    if row["kind"] == "reminder":
        return f"reminder to {row['message']}" if row.get("message") else "reminder"
    if row.get("name"):
        return f"{row['name']} timer"
    return f"{length_phrase(row['set_s'])} timer" if row.get("set_s") else "timer"


def describe(rows: list[Row]) -> dict[str, str]:
    """Name every entry so no two share a name.

    Twins get an ordinal in the order they were set ("second 5-minute timer").

    Args:
        rows: The entries.

    Returns:
        id -> name.
    """
    groups: dict[str, list[Row]] = {}
    for r in sorted(rows, key=lambda r: r["created_at"]):
        groups.setdefault(base_desc(r), []).append(r)
    out = {}
    for base, rs in groups.items():
        for i, r in enumerate(rs):
            out[r["id"]] = base if len(rs) == 1 else f"{ORDINAL_SPOKEN[min(i, 5)]} {base}"
    return out


def timer_name(row: Row, active: list[Row], desc: dict[str, str]) -> str:
    """Say "your timer" when it's the only unnamed timer running, else "your <name>".

    Args:
        row: The entry.
        active: Everything set.
        desc: Names from :func:`describe`.

    Returns:
        The name with "your".
    """
    timers = sum(1 for x in active if x["kind"] == "timer")
    if row["kind"] == "timer" and not row.get("name") and timers == 1:
        return "your timer"
    return f"your {desc[row['id']]}"


def day_phrase(day: date) -> str:
    """Say a date relative to today: "today", "tomorrow", "on Friday".

    Args:
        day: The date.

    Returns:
        The phrase.
    """
    now = today()
    if day == now:
        return "today"
    if day == now + timedelta(days=1):
        return "tomorrow"
    return f"on {day:%A}" if (day - now).days < _A_WEEK else f"on {day:%A, %B} {day.day}"


def ref_phrase(ref: TimerRef) -> str:
    """Say back what was asked for: "a 5-minute timer", "an 8 AM alarm".

    Args:
        ref: The parsed reference.

    Returns:
        The phrase, with its article.
    """
    bits = ["other"] if ref.other else []
    if ref.ordinal is not None:
        bits.append("last" if ref.ordinal < 0 else ORDINAL_SPOKEN[min(ref.ordinal, 5)])
    if ref.hour is not None:
        minute = ref.minute or 0
        bits.append(
            spoken.clock(ref.hour, minute)
            if ref.meridiem
            else f"{ref.hour}" + (f":{minute:02d}" if minute else "")
        )
    if ref.name:
        bits.append(ref.name)
    if ref.seconds:
        bits.append(length_phrase(ref.seconds))
    bits.append(ref.kind or "timer, alarm, or reminder")
    if ref.day is not None:
        bits.append(day_phrase(ref.day))
    phrase = " ".join(bits)
    return ("an " if re.match(r"(?:[aeiou]|8|11 |11:|18)", phrase) else "a ") + phrase


def remind_when(row: Row) -> str:
    """Say when a reminder goes off next.

    Args:
        row: The reminder.

    Returns:
        "every hour, next in 20 minutes", "at 3 PM", "in 10 minutes".
    """
    if interval_s(row.get("repeat")):
        return f"{repeat_phrase(row['repeat'])}, next in {round_remaining(row['remaining_s'])}"
    if row.get("hour") is not None:
        return f"at {spoken_alarm(row)}"
    return f"in {round_remaining(row['remaining_s'])}"


def until(row: Row) -> str:
    """Return ", 9 hours from now" for an alarm within a day, else ""."""
    return f", {round_remaining(row['remaining_s'])} from now" if row["remaining_s"] < _DAY else ""


def kind_word(text: str) -> str | None:
    """Return the one entry kind a request names ("timer", "alarm", "reminder"), if exactly one."""
    kinds = set(re.findall(r"\b(timer|alarm|reminder)s?\b", text.lower()))
    return kinds.pop() if len(kinds) == 1 else None
