"""Timers, alarms and reminders: set, ask about, add time, pause, change, skip, cancel, snooze.

The timers themselves live in ``turn.B.timers`` (stores.TimerManager); this
module is the voice side. It keeps the short-lived conversation state the
follow-ups need: "which one?" choices, "for what time?" questions, the timer
a conversation last talked about, and what is ringing right now.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from antigua_core import household, settings, spoken, turn
from antigua_core import presence as presence_skill
from antigua_core.classify import classify
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.timers import (
    AlarmLabelView,
    TimerRef,
    alarm_missing_time,
    is_dismiss_request,
    parse_add_time_request,
    parse_alarm_change,
    parse_alarm_request,
    parse_pause_request,
    parse_reminder_request,
    parse_skip_request,
    parse_snooze_request,
    parse_timer_cancel_request,
    parse_timer_ref,
    parse_timer_request,
    parse_timer_reset_request,
    parse_timer_status_ref,
    reminder_missing_time,
    replace_word_numbers,
    resolve_duration,
    resolve_new_time,
    timer_missing_length,
)
from antigua_core.skills.timer_words import (
    COUNT_SPOKEN,
    ORDINAL_SPOKEN,
    Row,
    base_desc,
    cap,
    day_phrase,
    describe,
    format_active_timers,
    format_remaining,
    format_set_reply,
    kind_word,
    local_time,
    ref_phrase,
    remind_when,
    round_remaining,
    spoken_alarm,
    timer_name,
    until,
)
from antigua_core.stores import TimerSpec, alarm_label, interval_s, repeat_matches

if TYPE_CHECKING:
    from datetime import date, datetime

__all__ = ["format_active_timers", "format_remaining", "format_set_reply"]

log = logging.getLogger("antigua_core")

# A reminder whose day is known but whose time isn't, waiting for "what time?":
# conv -> {message, day_phrase, expires}.
_pending_reminders = ExpiringMap("pending_reminders")
# "Which one?" for a request that matched several entries:
# conv -> {action, ids, seconds, extra, expires}.
_pending_timer_choice = ExpiringMap("pending_timer_choice")
# "Set an alarm" with no time, "set a timer" with no length:
# conv -> {kind, text, name, expires}, waiting for "for what time?".
_pending_set = ExpiringMap("pending_set")
# The entry a conversation last talked about, for "the other one" and "add a
# minute to it": conv -> {tid, expires}.
_last_timer_ref = ExpiringMap("last_timer_ref")

_ANSWER_WINDOW_S = 60  # how long a question waits for its answer
_REF_WINDOW_S = 300  # how long "it" means the timer just talked about
_SNOOZE_WINDOW_S = 900  # a bare "snooze" only means something that rang recently
_RING_CAP_S = 330  # the satellite rings at most this long (satellite.alarm_max_seconds)
_DISMISS_WINDOW_S = 30  # "stop" just after the wake word silenced it still means the alarm
_CLOSE_ENOUGH_S = 90  # "the one with 3 minutes left" matches within this
_TWO = 2
_NOTHING_SET = "You don't have any timers or alarms set."


@dataclass
class _Rang:
    """What rang last, for "snooze"."""

    label: str = ""
    at: float = 0.0
    kind: str = "alarm"
    message: str | None = None


_last_fired = _Rang()
# What is ringing on the satellite: fire id -> {fired, acked}. It rings until
# the wake word, a "stop", or its cap; the satellite's antigua/alarm_ack ends it.
_ringing: dict[str, dict[str, float | None]] = {}


def note_alarm_fired(
    label: str, kind: str = "alarm", message: str | None = None, fire_id: str = ""
) -> None:
    """Note that something rang, so "snooze" and "stop" know what (the backend's fire hook).

    Args:
        label: The entry's label.
        kind: "alarm", "timer" or "reminder".
        message: A reminder's message.
        fire_id: The satellite's id for this ring; made up when absent.
    """
    now = time.time()
    _last_fired.label, _last_fired.at, _last_fired.kind, _last_fired.message = (
        label,
        now,
        kind,
        message,
    )
    for fid in [f for f, v in _ringing.items() if now - float(v["fired"] or 0) > _RING_CAP_S]:
        del _ringing[fid]
    _ringing[fire_id or os.urandom(4).hex()] = {"fired": now, "acked": None}


def note_alarm_ack(fire_id: str) -> None:
    """Note that the satellite stopped ringing one (antigua/alarm_ack).

    Args:
        fire_id: The ring's id.
    """
    if fire_id in _ringing and _ringing[fire_id]["acked"] is None:
        _ringing[fire_id]["acked"] = time.time()


def forget_stale(now: float) -> None:
    """Drop the "that timer" references that have expired (run every turn).

    Args:
        now: The current Unix time.
    """
    _last_timer_ref.sweep(now)


def _rang_recently() -> bool:
    now = time.time()
    return any(
        now - float(v["fired"] or 0) < _RING_CAP_S
        and (v["acked"] is None or now - v["acked"] < _DISMISS_WINDOW_S)
        for v in _ringing.values()
    )


def _silence_alarms() -> None:
    settings.mqtt_publish("antigua/alarm_stop", {})
    _ringing.clear()


def _pending(store: ExpiringMap, t: turn.Turn) -> dict[str, Any] | None:
    """The question a conversation left open in ``store``, if it is still waiting."""
    entry = store.get(t.conversation_id)
    if isinstance(entry, dict) and time.time() < entry["expires"] and t.transcript:
        return entry
    return None


def _note_timer(conv_id: str, row: Row) -> None:
    _last_timer_ref[conv_id] = {"tid": row["id"], "expires": time.time() + _REF_WINDOW_S}


def _last_tid(conv_id: str) -> str | None:
    last = _last_timer_ref.get(conv_id)
    if isinstance(last, dict) and time.time() < last["expires"]:
        return str(last["tid"])
    return None


# ── Which entries a request means ────────────────────────────────────────────


def _named(row: Row, name: str) -> bool:
    hay = " ".join(filter(None, (row.get("name"), row["label"], row.get("message"))))
    return name in hay.lower().replace("-", " ")


def _at_hour(row: Row, ref: TimerRef) -> bool:
    if row.get("hour") is None or row["minute"] != ref.minute or ref.hour is None:
        return False
    return bool(row["hour"] == ref.hour if ref.meridiem else row["hour"] % 12 == ref.hour % 12)


def _on_day(row: Row, day: date) -> bool:
    """Does the entry ring on ``day``: its next fire, or a later repeat of it."""
    fire = local_time(row["fires_at"])
    if fire.date() == day:
        return True
    rep = row.get("repeat")
    if not rep or interval_s(rep) or fire.date() > day or day.isoformat() in row.get("skip", []):
        return False
    return repeat_matches(
        rep, fire.replace(year=day.year, month=day.month, day=day.day, tzinfo=None)
    )


def _select_timers(rows: list[Row], ref: TimerRef, conv_id: str = "") -> list[Row]:
    """Entries matching every filter in ``ref``, in the order they were set."""
    c = [r for r in rows if not ref.kind or r["kind"] == ref.kind]
    if ref.name:
        c = [r for r in c if _named(r, ref.name)]
    if ref.seconds is not None:
        c = [r for r in c if r["kind"] != "alarm" and abs(r.get("set_s", 0) - ref.seconds) < 1]
    if ref.hour is not None:
        c = [r for r in c if _at_hour(r, ref)]
    if ref.day is not None:
        c = [r for r in c if _on_day(r, ref.day)]
    if ref.other:
        last = _last_tid(conv_id)
        if last:
            c = [r for r in c if r["id"] != last]
    c.sort(key=lambda r: r["created_at"])
    if ref.ordinal is not None:
        c = [c[ref.ordinal]] if -len(c) <= ref.ordinal < len(c) else []
    return c


# ── "How much time is left" ──────────────────────────────────────────────────


def _no_match_reply(ref: TimerRef, active: list[Row]) -> str:
    if ref.kind and ref.day is not None and ref.name is None and ref.hour is None:
        return f"You don't have any {ref.kind}s {day_phrase(ref.day)}."
    if ref.kind and (ref.empty() or not any(r["kind"] == ref.kind for r in active)):
        return f"You don't have any {ref.kind}s set."
    if not active:
        return "You don't have any timers or alarms set."
    return f"You don't have {ref_phrase(ref)}."


def _one_status(row: Row, active: list[Row], desc: dict[str, str]) -> str:
    if row["kind"] == "alarm":
        lead = f"Your {row['name']} alarm" if row.get("name") else "Your alarm"
        return f"{lead} is set for {spoken_alarm(row)}{until(row)}."
    if row["kind"] == "reminder":
        what = f" to {row['message']}" if row.get("message") else ""
        return f"I'll remind you{what} {remind_when(row)}."
    name = cap(timer_name(row, active, desc))
    left = round_remaining(row["remaining_s"])
    return (
        f"{name} is paused with {left} left." if row.get("paused") else f"{name} has {left} left."
    )


def _many_status(rows: list[Row], active: list[Row], desc: dict[str, str]) -> str:
    rows = sorted(rows, key=lambda r: r["fires_at"])
    bits = [
        f"{timer_name(r, active, desc)} at {round_remaining(r['remaining_s'])}"
        + (", paused" if r.get("paused") else "")
        for r in rows
        if r["kind"] == "timer"
    ]
    bits += [
        f"a reminder to {r['message']} {remind_when(r)}"
        if r.get("message")
        else f"a reminder {remind_when(r)}"
        for r in rows
        if r["kind"] == "reminder"
    ]
    bits += [
        f"your {r['name']} alarm for {spoken_alarm(r)}"
        if r.get("name")
        else f"an alarm for {spoken_alarm(r)}"
        for r in rows
        if r["kind"] == "alarm"
    ]
    joined = ", ".join(bits[:-1]) + f", and {bits[-1]}" if len(bits) > 1 else bits[0]
    return f"You've got {joined}."


def format_timer_status_reply(ref: TimerRef | None = None, conv_id: str = "") -> str:
    """Answer "how much time is left", "when's my gym alarm", "how long on the second one".

    Args:
        ref: Which entries are asked about; all when None.
        conv_id: The conversation, for "the other one".

    Returns:
        The reply.
    """
    ref = ref or TimerRef()
    active = turn.B.timers.list_active()
    rows = _select_timers(active, ref, conv_id)
    if not rows:
        return _no_match_reply(ref, active)
    desc = describe(active)
    if len(rows) == 1:
        _note_timer(conv_id, rows[0])
        return _one_status(rows[0], active, desc)
    return _many_status(rows, active, desc)


def handle_timer_status(t: turn.Turn) -> turn.Response | None:
    """Answer a question about what is set.

    Args:
        t: The turn.

    Returns:
        The reply, or None for "how long on the grill" with nothing set (a
        cooking question for the model).
    """
    ref = parse_timer_status_ref(t.transcript)
    only_a_name = (
        ref.name
        and ref.seconds is None
        and ref.hour is None
        and ref.ordinal is None
        and not ref.other
        and ref.day is None
        and not kind_word(t.transcript)
    )
    if only_a_name and not _select_timers(turn.B.timers.list_active(), ref, t.conversation_id):
        # "how much time is left in the game": not one of ours; list them all
        if not turn.B.timers.list_active():
            return None
        ref = TimerRef()
    reply = format_timer_status_reply(ref, t.conversation_id)
    log.info("Timer status (ref=%s): %s", ref, reply)
    return turn.speak(t, reply)


# ── Doing it, once it is clear which ─────────────────────────────────────────


def _ask_which(
    t: turn.Turn,
    action: str,
    rows: list[Row],
    active: list[Row],
    seconds: float = 0.0,
    **extra: object,
) -> turn.Response:
    """Ask which entry is meant, and hold the candidates for the answer.

    ``extra`` rides along to the action (a change's new time, a skip's day).
    """
    rows = sorted(rows, key=lambda r: r["created_at"])
    _pending_timer_choice[t.conversation_id] = {
        "action": action,
        "ids": [r["id"] for r in rows],
        "seconds": seconds,
        "extra": extra,
        "expires": time.time() + _ANSWER_WINDOW_S,
    }
    bases = {base_desc(r) for r in rows}
    n = COUNT_SPOKEN.get(len(rows), str(len(rows)))
    if len(bases) == 1:
        base = bases.pop()
        lead = (
            f"You have {n} {base}s. "
            if base.endswith(("timer", "alarm"))
            else f"You have {n} of those. "
        )
        opts = [
            f"the {ORDINAL_SPOKEN[min(i, 5)]}, "
            + (
                f"at {spoken_alarm(r)}"
                if r["kind"] == "alarm"
                else f"with {round_remaining(r['remaining_s'])} left"
            )
            for i, r in enumerate(rows)
        ]
    else:
        desc = describe(active)
        lead = ""
        opts = [f"the {desc[r['id']]}" for r in rows]
    if action == "cancel":
        opts.append("both" if len(rows) == _TWO else "all of them")
    joined = ", ".join(opts[:-1]) + (", or " if len(opts) > _TWO else " or ") + opts[-1]
    log.info("Timer %s: %d candidates, asking which", action, len(rows))
    return turn.ask(t, f"{lead}Which one? {cap(joined)}?")


def _do_cancel(t: turn.Turn, chosen: list[Row], active: list[Row]) -> turn.Response:
    desc = describe(active)
    turn.B.timers.cancel_ids([r["id"] for r in chosen])
    if len(chosen) == 1:
        return turn.speak(t, f"Cancelled the {desc[chosen[0]['id']]}.")
    return turn.speak(
        t, "Cancelled both." if len(chosen) == _TWO else f"Cancelled all {len(chosen)}."
    )


def _do_add(t: turn.Turn, row: Row, seconds: float, active: list[Row]) -> turn.Response:
    name = cap(timer_name(row, active, describe(active)))
    if seconds < 0 and row["remaining_s"] <= -seconds + 1:
        return turn.speak(t, f"{name} only has {round_remaining(row['remaining_s'])} left.")
    remaining = turn.B.timers.add_time_id(row["id"], seconds)
    if remaining is None:
        return turn.speak(t, "That timer already finished.")
    _note_timer(t.conversation_id, row)
    log.info("Timer add: %+ds to %s", seconds, row["label"])
    done = (
        f"Added {format_remaining(seconds)}."
        if seconds > 0
        else f"Took off {format_remaining(-seconds)}."
    )
    return turn.speak(t, f"{done} {name} now has {round_remaining(remaining)} left.")


def _do_skip(t: turn.Turn, row: Row, day: date | None, active: list[Row]) -> turn.Response:
    """Sit out one day of a repeating alarm or reminder; a one-off just goes."""
    desc = describe(active)[row["id"]]
    if not row.get("repeat"):
        turn.B.timers.cancel_ids([row["id"]])
        return turn.speak(t, f"Cancelled the {desc}.")
    day = day or local_time(row["fires_at"]).date()
    nxt = turn.B.timers.skip(row["id"], day)
    if nxt is None:
        return turn.speak(t, f"I couldn't skip the {desc}.")
    when = day_phrase(day)
    poss = f"{day:%A}'s" if when.startswith("on ") else f"{when}'s"
    log.info("Skip %s on %s -> next %s", row["label"], day, local_time(nxt))
    nxt_said = spoken_alarm({"fires_at": nxt, "repeat": None})
    return turn.speak(t, f"Okay, I'll skip {poss} {desc}. The next one is {nxt_said}.")


_NAMES_A_DAY_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)


def _change_one_day(
    t: turn.Turn, row: Row, desc: str, target: datetime, day: date
) -> turn.Response:
    """Move one day of a repeating entry: skip it, and set a one-off at the new time."""
    if day != target.date():
        target = target.replace(year=day.year, month=day.month, day=day.day)
    turn.B.timers.skip(row["id"], day)
    spec = TimerSpec(
        seconds=target.timestamp() - time.time(),
        label="",
        kind=row["kind"],
        name=row.get("name"),
        duration_s=0,
        wake=row.get("wake", False),
        hour=target.hour,
        minute=target.minute,
        message=row.get("message"),
    )
    spec.label = (
        alarm_label(AlarmLabelView(spec, target)) if row["kind"] == "alarm" else row["label"]
    )
    turn.B.timers.set(spec)
    log.info("Change %s for %s only -> %s", row["label"], day, target)
    return turn.speak(
        t,
        f"Okay, just {day_phrase(day)}, your {desc} will be at "
        f"{spoken.clock(target.hour, target.minute)}.",
    )


def _changed_reply(t: turn.Turn, row: Row, new: Row | None) -> turn.Response:
    if new is None:
        return turn.speak(t, f"That {row['kind']} already went off.")
    log.info("Change %s -> %s", row["label"], new["label"])
    if new["kind"] == "reminder":
        what = f" to {new['message']}" if new.get("message") else ""
        return turn.speak(t, f"Okay, I'll remind you{what} at {spoken_alarm(new)} instead.")
    lead = f"your {new['name']} alarm" if new.get("name") else "your alarm"
    return turn.speak(t, f"Okay, {lead} is now set for {spoken_alarm(new)}.")


@dataclass(frozen=True)
class _Change:
    """A change asked for: a shift in seconds, or a new time said in words, maybe for one day."""

    new_text: str | None = None
    shift: float | None = None
    day: date | None = None


def _do_change(t: turn.Turn, row: Row, active: list[Row], change: _Change) -> turn.Response:
    """Move an entry by a shift, or to a new time ("8 AM", "tomorrow at 9")."""
    shift, day = change.shift, change.day
    desc = describe(active)[row["id"]]
    if shift:
        fires_at = row["fires_at"] + shift
        if fires_at <= time.time():
            return turn.speak(t, "That time has already passed.")
        at = local_time(fires_at)
        return _changed_reply(
            t, row, turn.B.timers.reschedule(row["id"], fires_at, at.hour, at.minute)
        )
    new_text = change.new_text or ""
    resolved = resolve_new_time(new_text, row.get("hour"), row.get("repeat"), row["fires_at"])
    if resolved is None:
        return turn.speak(t, "Sorry, I didn't catch the new time.")
    target, hour, minute, repeat = resolved
    if (
        row.get("repeat")
        and not interval_s(row["repeat"])
        and (day or _NAMES_A_DAY_RE.search(new_text))
    ):
        # "move tomorrow's alarm to 8": that one day only
        return _change_one_day(t, row, desc, target, day or target.date())
    return _changed_reply(
        t, row, turn.B.timers.reschedule(row["id"], target.timestamp(), hour, minute, repeat)
    )


def _do_pause(t: turn.Turn, row: Row, action: str, active: list[Row]) -> turn.Response:
    name = cap(timer_name(row, active, describe(active)))
    _note_timer(t.conversation_id, row)
    left = turn.B.timers.pause(row["id"]) if action == "pause" else turn.B.timers.resume(row["id"])
    if left is None:
        return turn.speak(t, "That timer already finished.")
    done = "Paused" if action == "pause" else "Resumed"
    return turn.speak(t, f"{done}. {name} has {round_remaining(left)} left.")


# ── Handlers ─────────────────────────────────────────────────────────────────


def _cancel_all(t: turn.Turn, kind: str | None, active: list[Row]) -> turn.Response:
    """Cancel every entry, or every one of a kind."""
    rows = [r for r in active if not kind or r["kind"] == kind]
    if not rows:
        return turn.speak(t, f"You don't have any {kind}s set." if kind else _NOTHING_SET)
    return _do_cancel(t, rows, active)


def handle_timer_cancel(t: turn.Turn) -> turn.Response | None:
    """Cancel one entry, all of a kind, or ask which.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_timer_cancel_request(t.transcript)
    if parsed is None:
        return None
    cancel_type, phrase = parsed
    kind = kind_word(t.transcript)
    active = turn.B.timers.list_active()
    if cancel_type == "all":
        return _cancel_all(t, kind, active)
    ref = parse_timer_ref(phrase or "", kind)
    rows = _select_timers(active, ref, t.conversation_id)
    log.info("Timer cancel: ref=%s -> %d match(es)", ref, len(rows))
    if len(rows) == 1 and ref.day is not None and rows[0].get("repeat"):
        return _do_skip(t, rows[0], ref.day, active)  # "cancel tomorrow's alarm"
    if len(rows) == 1:
        return _do_cancel(t, rows, active)
    if not rows:
        return turn.speak(
            t,
            _NOTHING_SET if not active else f"I couldn't find {ref_phrase(ref)}.",
        )
    return _ask_which(t, "cancel", rows, active)


def handle_timer_add(t: turn.Turn) -> turn.Response | None:
    """Add or take off time: "add 5 minutes to the pasta timer".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_add_time_request(t.transcript)
    if not parsed:
        return None
    seconds, phrase = parsed
    active = turn.B.timers.list_active()
    ref = parse_timer_ref(phrase)
    ref.kind = None if ref.kind == "alarm" else ref.kind
    rows = _select_timers([r for r in active if r["kind"] != "alarm"], ref, t.conversation_id)
    if not rows:
        return turn.speak(
            t,
            "You don't have a timer running."
            if ref.empty()
            else f"I couldn't find {ref_phrase(ref)}.",
        )
    if len(rows) > 1 and phrase == "it":
        # "add a minute to it": the one we were just talking about
        last = _last_tid(t.conversation_id)
        rows = [r for r in rows if r["id"] == last] or rows
    if len(rows) > 1:
        return _ask_which(t, "add", rows, active, seconds)
    return _do_add(t, rows[0], seconds, active)


def handle_timer_reset(t: turn.Turn) -> turn.Response:
    """Restart a timer from its full length.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    reset_label = parse_timer_reset_request(t.transcript)
    reset = turn.B.timers.reset(reset_label)
    if not reset:
        return turn.speak(t, "I don't have a timer to restart.")
    # "25 minutes timer" is a made-up label: just say "the timer".
    name = "timer" if re.match(r"^[\d\s]*(hour|minute|second)", reset) else reset
    log.info("Timer reset: label=%r -> %s", reset_label, reset)
    return turn.speak(t, f"Restarted the {name}.")


_CHOICE_ALL_RE = re.compile(r"\b(?:both|all|every|each)\b", re.IGNORECASE)
_CHOICE_ABORT_RE = re.compile(
    r"\b(?:never\s*mind|nevermind|forget\s+it|neither|none|no\s+thanks?|"
    r"leave\s+(?:it|them)|don'?t\s+cancel|nothing)\b",
    re.IGNORECASE,
)
_CHOICE_ROUTES = {
    "cancel": "timer_cancel",
    "add": "timer_add",
    "skip": "alarm_skip",
    "change": "alarm_change",
    "pause": "timer_pause",
    "resume": "timer_pause",
}
_QUESTION_RE = re.compile(r"\s*(?:how|what|when|which|is|are|do|does|did)\b", re.IGNORECASE)


def _is_choice_answer(text: str, route: str, action: str) -> bool:
    """Tell whether this turn answers "which one?" rather than asking something new.

    An answer routes as llm or garbage ("the first one"), as the pending
    action itself ("cancel the first one"), or as status ("the one with 3
    minutes left"); anything else, or a question, is a new request.
    """
    if route not in ("llm", "garbage", "timer_status", _CHOICE_ROUTES.get(action)):
        return False
    return not (route == "timer_status" and _QUESTION_RE.match(text))


def _chosen(text: str, action: str, rows: list[Row], conv_id: str) -> tuple[list[Row], TimerRef]:
    """The candidates an answer picks, and how it referred to them."""
    if action == "cancel" and _CHOICE_ALL_RE.search(text):
        return rows, TimerRef()
    ref = parse_timer_ref(text)
    ref.kind = None
    chosen = _select_timers(rows, ref, conv_id) if not ref.empty() else []
    if not chosen and ref.seconds is not None:
        # "the one with 3 minutes left": the closest remaining time
        wanted = ref.seconds
        near = min(rows, key=lambda r: abs(r["remaining_s"] - wanted))
        if abs(near["remaining_s"] - wanted) <= _CLOSE_ENOUGH_S:
            chosen = [near]
    return chosen, ref


def _run_choice(
    t: turn.Turn, pending: dict[str, Any], chosen: list[Row], active: list[Row]
) -> turn.Response:
    action, extra = pending["action"], pending.get("extra") or {}
    log.info("Timer choice (%s): %s", action, [r["label"] for r in chosen])
    if action == "cancel":
        return _do_cancel(t, chosen, active)
    if action == "change":
        return _do_change(t, chosen[0], active, extra["change"])
    if action == "skip":
        return _do_skip(t, chosen[0], extra.get("day"), active)
    if action in ("pause", "resume"):
        return _do_pause(t, chosen[0], action, active)
    return _do_add(t, chosen[0], pending["seconds"], active)


def _answer_choice(t: turn.Turn, pending: dict[str, Any], route: str) -> turn.Response | None:
    """Act on an answer to "which one?"; None when it turns out not to be one."""
    text, action, conv = t.transcript, pending["action"], t.conversation_id
    active = turn.B.timers.list_active()
    rows = [r for r in active if r["id"] in pending["ids"]]
    if route == "timer_cancel":
        typ, phrase = parse_timer_cancel_request(text) or ("label", "")
        if typ == "all" and not re.search(r"\bboth\b", text, re.IGNORECASE):
            rows = []  # "cancel all timers": the real thing
        text = phrase or text
    if not rows:
        return None
    chosen, ref = _chosen(text, action, rows, conv)
    if not chosen or (len(chosen) > 1 and action != "cancel"):
        if ref.empty():
            return None
        return _ask_which(
            t, action, rows, active, pending["seconds"], **(pending.get("extra") or {})
        )
    if len(chosen) > 1 and chosen != rows:
        return _ask_which(t, "cancel", chosen, active)
    return _run_choice(t, pending, chosen, active)


def handle_pending_timer_choice(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "which one?", if it is one.

    "The first one", "the pasta one", "the one with 3 minutes left", "both".
    The question is dropped unless the reply asks it again.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing is waiting or this
        is a new request.
    """
    pending = _pending(_pending_timer_choice, t)
    if pending is None:
        return None
    route = classify(t.transcript)
    if not _is_choice_answer(t.transcript, route, pending["action"]):
        reply = None
    elif _CHOICE_ABORT_RE.search(t.transcript):
        reply = turn.speak(
            t, "Okay, I'll leave them." if pending["action"] == "cancel" else "Okay, never mind."
        )
    else:
        reply = _answer_choice(t, pending, route)
    if reply is None or not reply.get("expects_reply"):
        _pending_timer_choice.pop(t.conversation_id, None)
    return reply


def handle_snooze(t: turn.Turn) -> turn.Response | None:
    """Snooze what just rang ("snooze", "five more minutes").

    Args:
        t: The turn.

    Returns:
        The reply, or None for "give me five minutes" with nothing ringing.
    """
    snooze_seconds = parse_snooze_request(t.transcript) or 300
    last = _last_fired
    recent = bool(last.label) and (time.time() - last.at) < _SNOOZE_WINDOW_S
    if not recent and not re.search(r"\bsnooze\b", t.transcript, re.IGNORECASE):
        if parse_timer_request(t.transcript) or timer_missing_length(t.transcript) is not None:
            return handle_timer_set(t)
        return None
    if recent and last.kind != "alarm":
        # A snoozed timer or reminder rings as itself again ("Reminder: ...")
        spec = TimerSpec(
            seconds=snooze_seconds,
            label=last.label,
            kind=last.kind,
            message=last.message,
            duration_s=snooze_seconds,
        )
        snooze_label = last.label
    else:
        snooze_label = f"{last.label} snooze" if recent else "snooze alarm"
        spec = TimerSpec(seconds=snooze_seconds, label=snooze_label, kind="alarm", duration_s=0)
    _silence_alarms()
    turn.B.timers.set(spec)
    log.info("Snooze: %s for %ds", snooze_label, snooze_seconds)
    return turn.speak(t, f"Snoozing for {format_remaining(snooze_seconds)}.")


def handle_timer_set(t: turn.Turn) -> turn.Response | None:
    """Set a timer, or ask for how long.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    spec = parse_timer_request(t.transcript)
    if not spec:
        name = timer_missing_length(t.transcript)
        if name is None:
            return None
        _pending_set[t.conversation_id] = {
            "kind": "timer",
            "text": t.transcript,
            "name": name,
            "expires": time.time() + _ANSWER_WINDOW_S,
        }
        return turn.ask(t, f"How long for the {name} timer?" if name else "For how long?")
    tid = turn.B.timers.set(spec)
    reply = format_set_reply(spec)
    active = turn.B.timers.list_active()
    row = next((r for r in active if r["id"] == tid), None)
    if row:
        _note_timer(t.conversation_id, row)
        twins = [r for r in active if base_desc(r) == base_desc(row)]
        if len(twins) > 1 and row["kind"] == "timer":
            # Say which one this is, so "the second one" means something later.
            reply += f" That's your {describe(active)[tid]}."
    log.info("Timer set: %s", reply)
    return turn.speak_confirmed(t, reply)


def handle_alarm_set(t: turn.Turn) -> turn.Response | None:
    """Set an alarm, or ask for what time.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    spec = parse_alarm_request(t.transcript)
    if not spec:
        if not alarm_missing_time(t.transcript):
            return None
        _pending_set[t.conversation_id] = {
            "kind": "alarm",
            "text": t.transcript,
            "name": "",
            "expires": time.time() + _ANSWER_WINDOW_S,
        }
        return turn.ask(t, "For what time?")
    turn.B.timers.set(spec)
    reply = format_set_reply(spec)
    log.info("Alarm set: %s", reply)
    return turn.speak_confirmed(t, reply)


# "...when I get home" / "when I leave work": a place, not a time.
_REMINDER_PLACE_RE = re.compile(
    r"\b(?:when|once|as\s+soon\s+as)\s+(?:i|we)(?:'m|\s+am|\s+get|\s+come|\s+arrive|\s+leave|\s+go)\b",
    re.IGNORECASE,
)


def handle_reminder_set(t: turn.Turn) -> turn.Response | None:
    """Set a reminder, or ask when.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    spec = parse_reminder_request(t.transcript)
    if spec:
        turn.B.timers.set(spec)
        reply = format_set_reply(spec)
        log.info("Reminder set: %s", reply)
        return turn.speak_confirmed(t, reply)
    partial = reminder_missing_time(t.transcript)
    if not partial:
        return None
    message, day = partial
    place = _REMINDER_PLACE_RE.search(message)
    if place:
        message = message[: place.start()].strip(" ,")
    _pending_reminders[t.conversation_id] = {
        "message": message,
        "day_phrase": day,
        "expires": time.time() + _ANSWER_WINDOW_S,
    }
    log.info("Reminder time pending for conv %s: %r %s", t.conversation_id, message, day)
    if place:
        return turn.ask(
            t,
            "I can only remind you at a time, not when you get somewhere. "
            "What time should I remind you?",
        )
    if not day:
        return turn.ask(t, "When should I remind you?")
    return turn.ask(t, f"What time {day} would you like to be reminded?")


def handle_arrival_reminder(t: turn.Turn) -> turn.Response | None:
    """Remind someone when they get home ("remind Sam to check the mail when he gets home").

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = presence_skill.parse_arrival_reminder(t.transcript, t.speaker)
    if parsed is None:
        return None
    if turn.B.arrivals is None:
        return turn.speak(t, "Reminders for when someone gets home need the main server.")
    person, message, kind = parsed
    if person is None:
        name = (household.names() or ["Sam"])[0]
        return turn.speak(
            t,
            "I don't know who's asking, so tell me who it's for. "
            f"Say, remind {name} to check the mail when they get home.",
        )
    turn.B.arrivals.add(person, message, by=t.speaker, kind=kind)
    log.info("Arrival reminder for %s (from %s): %s %s", person, t.speaker, kind, message)
    return turn.speak(t, presence_skill.set_reply(person, t.speaker, turn.B.presence))


def handle_alarm_skip(t: turn.Turn) -> turn.Response | None:
    """Skip one day of a repeating alarm or reminder ("skip tomorrow's alarm").

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_skip_request(t.transcript)
    if parsed is None:
        return None
    phrase, kind = parsed
    ref = parse_timer_ref(phrase, kind)
    active = turn.B.timers.list_active()
    rows = _select_timers([r for r in active if r["kind"] == kind], ref, t.conversation_id)
    if not rows:
        if not any(r["kind"] == kind for r in active):
            return turn.speak(t, f"You don't have any {kind}s set.")
        return turn.speak(t, f"I couldn't find {ref_phrase(ref)}.")
    if len(rows) > 1 and ref.day is None:
        rows = [min(rows, key=lambda r: r["fires_at"])]  # "skip the next alarm"
    if len(rows) > 1:
        return _ask_which(t, "skip", rows, active, day=ref.day)
    return _do_skip(t, rows[0], ref.day, active)


def handle_alarm_change(t: turn.Turn) -> turn.Response | None:
    """Move an alarm or reminder ("move my alarm to 7", "push it back 10 minutes").

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_alarm_change(t.transcript)
    if parsed is None:
        return None
    phrase, kind, new_text, shift = parsed
    active = turn.B.timers.list_active()
    ref = parse_timer_ref(phrase, kind)
    rows = _select_timers([r for r in active if r["kind"] == kind], ref, t.conversation_id)
    change = _Change(new_text, shift, ref.day)
    if not rows:
        if kind == "alarm" and new_text and not any(r["kind"] == "alarm" for r in active):
            t.transcript = f"set an alarm for {new_text}"  # nothing to change: set one
            return handle_alarm_set(t)
        if not any(r["kind"] == kind for r in active):
            return turn.speak(t, f"You don't have any {kind}s set.")
        return turn.speak(t, f"I couldn't find {ref_phrase(ref)}.")
    if len(rows) > 1:
        return _ask_which(t, "change", rows, active, change=change)
    return _do_change(t, rows[0], active, change)


def handle_timer_pause(t: turn.Turn) -> turn.Response | None:
    """Pause or resume a timer.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_pause_request(t.transcript)
    if parsed is None:
        return None
    action, phrase = parsed
    active = turn.B.timers.list_active()
    timers = [r for r in active if r["kind"] == "timer"]
    if not timers:
        return turn.speak(t, "You don't have a timer running.")
    ref = parse_timer_ref(phrase)
    ref.kind = None
    want_paused = action == "resume"
    rows = _select_timers([r for r in timers if r["paused"] == want_paused], ref, t.conversation_id)
    if not rows:
        if _select_timers(timers, ref, t.conversation_id):
            already = (
                "That timer is already paused." if action == "pause" else "That timer isn't paused."
            )
            return turn.speak(t, already)
        return turn.speak(t, f"I couldn't find {ref_phrase(ref)}.")
    if len(rows) > 1:
        last = _last_tid(t.conversation_id)
        pick = [r for r in rows if ref.empty() and r["id"] == last]
        if not pick:
            return _ask_which(t, action, rows, active)
        rows = pick
    return _do_pause(t, rows[0], action, active)


_SET_ABORT_RE = re.compile(
    r"\b(?:never\s*mind|nevermind|forget\s+it|cancel|don'?t\s+worry|skip\s+it|no\s+thanks?|nothing)\b",
    re.IGNORECASE,
)
_FILLER_RE = re.compile(
    r"^(?:um+|uh+|let'?s\s+say|make\s+it|set\s+it\s+(?:for|to)|how\s+about|maybe|at|for|to)[\s,]+",
    re.IGNORECASE,
)
_CLOCK_TIME_RE = re.compile(r"\d\s*(?::|a\.?m|p\.?m|o'?clock)", re.IGNORECASE)


def _without_filler(answer: str) -> str:
    """Strip leading "um", "let's say", "make it", "for"... until none is left."""
    prev = None
    while prev != answer:
        prev, answer = answer, _FILLER_RE.sub("", answer)
    return answer


def _spec_for_answer(pending: dict[str, Any], answer: str) -> TimerSpec | None:
    """What "for what time?" / "for how long?" was answered with."""
    if pending["kind"] == "alarm":
        if resolve_duration(answer) and not _CLOCK_TIME_RE.search(answer):
            return parse_timer_request(f"set a timer for {answer}")  # "in 20 minutes"
        return parse_alarm_request(f"{pending['text']} at {answer}")
    name = f"{pending['name']} " if pending["name"] else ""
    return parse_timer_request(f"set a {name}timer for {answer}")


def handle_pending_set(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "for what time?" / "for how long?", if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing is waiting or this
        is a new request.
    """
    pending = _pending(_pending_set, t)
    if pending is None:
        return None
    answer = replace_word_numbers(t.transcript).strip().rstrip(".?!,")
    del _pending_set[t.conversation_id]
    if _SET_ABORT_RE.search(answer):
        return turn.speak(t, "Okay, never mind.")
    spec = _spec_for_answer(pending, _without_filler(answer))
    if spec is None:
        if classify(t.transcript) not in ("llm", "garbage"):
            return None  # a new request, not an answer
        return turn.speak(
            t,
            "Sorry, I didn't catch that. Ask me again with a time."
            if pending["kind"] == "alarm"
            else "Sorry, I didn't catch how long. Ask me again.",
        )
    tid = turn.B.timers.set(spec)
    row = next((r for r in turn.B.timers.list_active() if r["id"] == tid), None)
    if row:
        _note_timer(t.conversation_id, row)
    reply = format_set_reply(spec)
    log.info("Set after asking: %s", reply)
    return turn.speak_confirmed(t, reply)


def handle_ringing(t: turn.Turn) -> turn.Response | None:
    """Silence what is ringing on "stop", "turn it off", "I'm up".

    While (or just after) something rang, these mean the alarm, not the
    music or a pending alarm.

    Args:
        t: The turn.

    Returns:
        The reply, or None when nothing rang or this isn't a dismissal.
    """
    if not (_rang_recently() and is_dismiss_request(t.transcript)):
        return None
    _silence_alarms()
    log.info("Dismissed ringing alarm: %r", t.transcript)
    return turn.speak(t, "Okay.")


_REMINDER_ABORT_RE = re.compile(
    r"\b(never\s*mind|nevermind|forget it|cancel|don'?t\s+worry|skip it|no\s+thanks?)\b",
    re.IGNORECASE,
)
_DAYPART_WORD_RE = re.compile(r"\b(morning|afternoon|evening|night|noon|midnight)\b", re.IGNORECASE)
_REMINDER_WHEN_RE = re.compile(
    r"^(?:in|after)\s|\b(?:tonight|tomorrow|today|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|minutes?|hours?)\b",
    re.IGNORECASE,
)


def _reminder_request(message: str, day: str, answer: str) -> str | None:
    """Rebuild "remind me to ..." from the stashed reminder and the time given, or None."""
    answer = re.sub(r"^(?:at|on|for|by|around|about|maybe)\s+", "", answer, flags=re.IGNORECASE)
    if _DAYPART_WORD_RE.search(answer) or _REMINDER_WHEN_RE.search(answer):
        # "tonight", "in 20 minutes", "tomorrow at 9": a whole time phrase.
        # A leading number is a clock time: "7 tonight" -> "at 7 tonight".
        at = "at " if answer[:1].isdigit() else ""
        return f"remind me to {message} {at}{answer} {day}".strip()
    if re.search(r"\d", answer):
        return f"remind me to {message} at {answer} {day}".strip()
    return None


def handle_pending_reminder(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "what time?" for a reminder, if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing is waiting or this
        isn't a time.
    """
    pending = _pending(_pending_reminders, t)
    if pending is None:
        return None
    answer = replace_word_numbers(t.transcript).strip().rstrip(".?!,")
    del _pending_reminders[t.conversation_id]
    if _REMINDER_ABORT_RE.search(answer):
        return turn.speak(t, "Okay, no reminder.")
    request = _reminder_request(pending["message"], pending["day_phrase"], answer)
    if request is None:
        return None  # not a time: route the turn normally
    spec = parse_reminder_request(request)
    if not spec:
        return turn.speak(t, "Sorry, I didn't catch a time. Ask me to set the reminder again.")
    turn.B.timers.set(spec)
    reply = format_set_reply(spec)
    log.info("Reminder set (after time prompt): %s", reply)
    return turn.speak_confirmed(t, reply)
