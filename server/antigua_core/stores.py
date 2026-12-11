"""Shared state stores: timers, memories, conversation history.

Moved verbatim from antigua_server.py (Phase 2, antigua_core extraction);
config globals now read from antigua_core.settings at call time.
TimerManager takes an on_fire callback — alarm audio is a backend concern.
"""

import difflib
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock, Thread

from . import settings

log = logging.getLogger("antigua_core")

# ── Timer Manager ─────────────────────────────────────────────────────────────

_WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                  "Saturday", "Sunday")


@dataclass
class TimerSpec:
    """A parsed request to set a timer, alarm, or reminder. Produced by
    classify.parse_timer_request / parse_alarm_request, consumed by
    TimerManager.set()."""

    seconds: float
    label: str
    kind: str = "timer"          # "timer" | "alarm" | "reminder"
    name: str | None = None      # user-given name ("pasta"); None = unnamed
    repeat: str | None = None    # None | "daily" | "weekdays" | "weekends"
                                 # | comma list of weekday indices, e.g. "0,2,4"
    duration_s: float | None = None   # for reset(); defaults to `seconds`
    wake: bool = False           # "wake me up …" phrasing, for label rebuilds
    hour: int | None = None      # alarm clock time, for label rebuilds on load
    minute: int = 0
    message: str | None = None   # reminder payload ("call the dentist"); spoken
                                 # on fire and echoed in the confirmation
    speak: bool = True           # False: only the display shows it (set from the phone)

    def __post_init__(self):
        if self.duration_s is None:
            self.duration_s = self.seconds


def _clock_str(hour: int, minute: int) -> str:
    return datetime(2000, 1, 1, hour, minute).strftime("%I:%M %p").lstrip("0")


def alarm_label(spec_or_entry) -> str:
    """(Re)build an alarm's spoken label from its time + target date, so a
    persisted 'alarm for 7:00 AM tomorrow' doesn't still say 'tomorrow' the
    next day."""
    e = spec_or_entry
    if e.hour is None:
        return e.label
    now = datetime.now()
    target = datetime.fromtimestamp(e.fires_at) if hasattr(e, "fires_at") else now
    suffix = ""
    if e.repeat:
        suffix = f", {repeat_phrase(e.repeat)}"
    elif hasattr(e, "fires_at"):
        if target.date() == (now + timedelta(days=1)).date():
            suffix = " tomorrow"
        elif target.date() != now.date():
            suffix = f" on {target.strftime('%A')}"
    lead = f"{e.name} " if e.name else ("wake-up " if e.wake else "")
    return f"{lead}alarm for {_clock_str(e.hour, e.minute)}{suffix}"


def interval_s(repeat: str | None) -> int | None:
    """Seconds for an interval cadence ("every:3600"), else None."""
    if repeat and repeat.startswith("every:"):
        return int(repeat.split(":", 1)[1])
    return None


def repeat_phrase(repeat: str) -> str:
    """Say a repeat rule: "every weekday", "every Monday and Friday", "every 2 hours"."""
    iv = interval_s(repeat)
    if iv:
        if iv % 3600 == 0:
            h = iv // 3600
            return "every hour" if h == 1 else f"every {h} hours"
        m = iv // 60
        return "every half hour" if m == 30 else f"every {m} minutes"
    if repeat == "daily":
        return "every day"
    if repeat == "weekdays":
        return "every weekday"
    if repeat == "weekends":
        return "every weekend"
    names = [_WEEKDAY_NAMES[int(x)] for x in repeat.split(",") if x != ""]
    if len(names) <= 2:
        return "every " + " and ".join(names)
    return "every " + ", ".join(names[:-1]) + ", and " + names[-1]


def repeat_matches(repeat: str, d: datetime) -> bool:
    """Tell whether a repeat rule rings on ``d``'s weekday (an interval always does)."""
    if interval_s(repeat):
        return True
    wd = d.weekday()
    if repeat == "daily":
        return True
    if repeat == "weekdays":
        return wd < 5
    if repeat == "weekends":
        return wd >= 5
    return wd in {int(x) for x in repeat.split(",") if x != ""}


def _next_future(repeat: str, from_ts: float, skip=()) -> float:
    """The first occurrence after from_ts that is in the future and not on a
    skipped date (ISO strings)."""
    nxt = _next_occurrence(repeat, from_ts)
    now = time.time()
    while nxt <= now or datetime.fromtimestamp(nxt).date().isoformat() in skip:
        nxt = _next_occurrence(repeat, nxt)
    return nxt


def _next_occurrence(repeat: str, from_ts: float) -> float:
    """Next fire time for a repeating alarm, keeping the same time of day."""
    iv = interval_s(repeat)
    if iv:
        return from_ts + iv
    base = datetime.fromtimestamp(from_ts)
    for step in range(1, 9):
        cand = base + timedelta(days=step)
        if repeat_matches(repeat, cand):
            return cand.timestamp()
    return (base + timedelta(days=1)).timestamp()


@dataclass
class _Entry:
    tid: str
    label: str
    kind: str
    fires_at: float
    duration_s: float
    name: str | None = None
    repeat: str | None = None
    wake: bool = False
    hour: int | None = None
    minute: int = 0
    message: str | None = None
    set_s: float = 0.0           # length as first set ("the 5 minute timer"); add_time
                                 # doesn't change it, so the name still fits after
    origin: str = "local"        # "primary": adopted by the fallback (see adopt())
    paused_left: float | None = None   # a paused timer: seconds it had left
    skip: list = field(default_factory=list)   # ISO dates a repeating alarm sits out
    created_at: float = field(default_factory=time.time)
    speak: bool = True           # False: Antigua stays quiet; the display still shows it
    thread: object = None


def _next_clock(hour: int, minute: int) -> float:
    """The next time the clock reads hour:minute — today if still ahead."""
    now = datetime.now()
    t = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (t if t > now else t + timedelta(days=1)).timestamp()


# An alarm counts as rung by the primary if it was still answering this long
# after the alarm's time (fire → pop is well under a second).
_PRIMARY_FIRE_MARGIN_S = 2.0
# A timer/alarm that came due while the server was restarting still rings on
# load if it's at most this late (a deploy at 6:59 mustn't eat a 7:00 alarm).
_MISSED_GRACE_S = 600


_REPEAT_RE = re.compile(r"^(?:daily|weekdays|weekends|[0-6](?:,[0-6])*)$")


def phone_spec(body: dict) -> TimerSpec:
    """An alarm or reminder set from the phone menu (pineda-web) → TimerSpec.

    body: kind "alarm" | "reminder"; time "HH:MM"; date "YYYY-MM-DD" (one-time,
    default the next time the clock reads that) or repeat (daily, weekdays,
    weekends or weekday indices "0,2,4", Monday = 0); name (alarms);
    message (reminders: "call mom"); speak (default True). ValueError on a
    bad body or a one-time moment already past."""
    kind = body.get("kind")
    if kind not in ("alarm", "reminder"):
        raise ValueError("kind must be alarm or reminder")
    try:
        hour, minute = (int(x) for x in str(body.get("time", "")).split(":"))
        datetime(2000, 1, 1, hour, minute)
    except ValueError:
        raise ValueError("time must be HH:MM") from None
    repeat = body.get("repeat") or None
    if repeat is not None and not _REPEAT_RE.match(repeat):
        raise ValueError("bad repeat")
    now = datetime.now()
    today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if repeat:
        fires_at = today.timestamp()
        if today <= now or not repeat_matches(repeat, today):
            fires_at = _next_future(repeat, fires_at)
    elif body.get("date"):
        try:
            day = datetime.strptime(body["date"], "%Y-%m-%d")
        except ValueError:
            raise ValueError("date must be YYYY-MM-DD") from None
        at = day.replace(hour=hour, minute=minute)
        if at <= now:
            raise ValueError("that time has already passed")
        fires_at = at.timestamp()
    else:
        fires_at = _next_clock(hour, minute)
    name = (body.get("name") or "").strip()[:40] or None
    message = (body.get("message") or "").strip()[:120] or None
    if kind == "reminder" and not message:
        raise ValueError("a reminder needs something to remind you of")
    spec = TimerSpec(
        seconds=fires_at - time.time(), label=message or "reminder", kind=kind,
        name=name if kind == "alarm" else None, repeat=repeat, hour=hour, minute=minute,
        message=message if kind == "reminder" else None, speak=bool(body.get("speak", True)),
        duration_s=0,
    )
    if kind == "alarm":
        spec.label = alarm_label(spec)
    return spec


class TimerManager:
    def __init__(self, on_fire=None, on_change=None):
        self._timers: dict[str, _Entry] = {}
        # Switched off from the phone: kept (and persisted) but not armed.
        self._off: dict[str, _Entry] = {}
        # Bumped on every real change (set, cancel, ring, switch...), not on
        # adopt/drop: the fallback compares it to know whether it has
        # anything to hand back to the primary.
        self.revision = 0
        self._lock = Lock()
        # Injected: what to do when a timer fires (synthesize + publish alarm).
        # A backend concern — the primary and fallback announce differently.
        self._on_fire = on_fire or (lambda *a, **kw: None)  # (label, kind, message)
        # Injected: after any set/cancel/fire/extend (the primary mirrors its
        # timers onto the display). Runs outside the lock; must not block.
        self._on_change = on_change or (lambda: None)

    # ── set ─────────────────────────────────────────────────────────────────

    def set(self, spec, label: str = "Timer") -> str:
        """Accepts a TimerSpec, or (seconds, label) for the legacy call form."""
        if not isinstance(spec, TimerSpec):
            spec = TimerSpec(seconds=float(spec), label=label)
        entry = _Entry(
            tid=uuid.uuid4().hex[:6],
            label=spec.label,
            kind=spec.kind,
            fires_at=time.time() + spec.seconds,
            duration_s=spec.duration_s if spec.duration_s is not None else spec.seconds,
            name=spec.name,
            repeat=spec.repeat,
            wake=spec.wake,
            hour=spec.hour,
            minute=spec.minute,
            message=spec.message,
            set_s=0.0 if spec.kind == "alarm" else float(spec.duration_s or spec.seconds),
            speak=spec.speak,
        )
        self._arm(entry)
        settings.mqtt_publish(
            "antigua/timer_set",
            {"id": entry.tid, "label": entry.label, "kind": entry.kind,
             "fires_at": entry.fires_at},
        )
        self._persist()
        return entry.tid

    def _arm(self, entry: _Entry):
        tid = entry.tid

        def _run():
            while True:
                if entry.paused_left is not None:
                    if self._timers.get(tid) is not entry:
                        return       # cancelled while paused
                    time.sleep(0.5)
                    continue
                remaining = entry.fires_at - time.time()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 1.0))
            with self._lock:
                # Identity, not just the id: switched off and on again, the
                # entry is re-armed under the same id with a new thread.
                still_active = self._timers.get(tid) is entry
                if still_active:
                    self._timers.pop(tid)
            if not still_active:
                return  # cancelled / reset / switched off before its fire time
            log.info("%s fired: %s", entry.kind.capitalize(), entry.label)
            if not entry.repeat:
                # Drop it from disk now: the fallback mirrors this file, and a
                # stale copy of a rung alarm could ring again after a failover.
                self._persist()
            if entry.speak:
                self._on_fire(entry.label, entry.kind, entry.message)
            if entry.repeat:
                today = datetime.now().date().isoformat()
                skip = [d for d in entry.skip if d >= today]
                nxt = replace(
                    entry, tid=uuid.uuid4().hex[:6],
                    fires_at=_next_future(entry.repeat, entry.fires_at, skip),
                    skip=skip, thread=None,
                )
                if nxt.kind == "alarm":
                    nxt.label = alarm_label(nxt)   # refresh "tomorrow"/day words
                self._arm(nxt)
                self._persist()

        entry.thread = Thread(target=_run, daemon=True, name=f"timer-{tid}")
        with self._lock:
            self._timers[tid] = entry
        entry.thread.start()
        log.info(
            "%s set: '%s' in %.0fs (fires %s)%s",
            entry.kind.capitalize(), entry.label,
            max(0, entry.fires_at - time.time()),
            datetime.fromtimestamp(entry.fires_at).strftime("%a %H:%M:%S"),
            f" repeating {entry.repeat}" if entry.repeat else "",
        )

    # ── query ──────────────────────────────────────────────────────────────

    def list_active(self):
        now = time.time()
        with self._lock:
            return [
                {
                    "id": e.tid,
                    "label": e.label,
                    "kind": e.kind,
                    "name": e.name,
                    "repeat": e.repeat,
                    "wake": e.wake,
                    "message": e.message,
                    "hour": e.hour,
                    "minute": e.minute,
                    "fires_at": e.fires_at,
                    "remaining_s": (e.paused_left if e.paused_left is not None
                                    else max(0, e.fires_at - now)),
                    "paused": e.paused_left is not None,
                    "set_s": e.set_s,
                    "created_at": e.created_at,
                    "skip": list(e.skip),
                    "speak": e.speak,
                    "enabled": True,
                }
                for e in sorted(self._timers.values(), key=lambda x: x.fires_at)
            ]

    def list_all(self, kinds=("alarm", "reminder")) -> list[dict]:
        """Alarms and reminders for the phone: running ones, then the ones
        switched off (with "enabled": False), each by when it goes off."""
        self._prune_off()
        with self._lock:
            off = [
                {"id": e.tid, "label": e.label, "kind": e.kind, "name": e.name,
                 "repeat": e.repeat, "message": e.message, "hour": e.hour,
                 "minute": e.minute, "fires_at": e.fires_at, "speak": e.speak,
                 "enabled": False}
                for e in self._off.values()
            ]
        rows = [t for t in self.list_active() if t["kind"] in kinds]
        rows += [t for t in off if t["kind"] in kinds]
        return sorted(rows, key=lambda t: (not t["enabled"], t["fires_at"]))

    def _prune_off(self) -> None:
        """A switched-off one-time reminder whose time has passed is gone: it
        can't come back. A one-time alarm keeps its clock time, so switching
        it back on sets it for the next time the clock reads that."""
        now = time.time()
        with self._lock:
            gone = [tid for tid, e in self._off.items()
                    if not e.repeat and e.fires_at <= now
                    and not (e.kind == "alarm" and e.hour is not None)]
            for tid in gone:
                self._off.pop(tid)
        if gone:
            self._persist()

    def set_enabled(self, tid: str, on: bool) -> dict | None:
        """Switch an alarm or reminder off (kept, not armed) or back on.
        Returns its row, or None when there's no such entry or it can't come
        back (a one-time reminder already past)."""
        with self._lock:
            if on:
                e = self._off.pop(tid, None)
            else:
                e = self._timers.pop(tid, None)
                if e is not None:
                    e.thread = None
                    self._off[tid] = e
        if e is None:
            return next((t for t in self.list_all() if t["id"] == tid), None)
        if on:
            if e.fires_at <= time.time():
                if e.repeat:
                    e.fires_at = _next_future(e.repeat, e.fires_at, e.skip)
                elif e.kind == "alarm" and e.hour is not None:
                    e.fires_at = _next_clock(e.hour, e.minute)
                else:
                    self._persist()
                    return None
            if e.kind == "alarm":
                e.label = alarm_label(e)
            self._arm(e)
        self._persist()
        return next((t for t in self.list_all() if t["id"] == tid), None)

    def find(self, substring: str) -> list[dict]:
        """Active entries whose label or name contains `substring` (case-
        insensitive). Empty substring returns all."""
        s = substring.lower().strip()
        return [
            t for t in self.list_active()
            if not s or s in t["label"].lower()
            or (t["name"] and s in t["name"].lower())
        ]

    # ── mutate ─────────────────────────────────────────────────────────────

    def cancel(self, label_substring: str) -> list[str]:
        s = label_substring.lower().strip()
        cancelled = []
        with self._lock:
            for tid, e in list(self._timers.items()):
                if not s or s in e.label.lower() or (e.name and s in e.name.lower()):
                    cancelled.append(e.label)
                    self._timers.pop(tid, None)
        if cancelled:
            log.info("Cancelled matching '%s': %s", label_substring, cancelled)
            self._persist()
        return cancelled

    def reset(self, label_substring: str = "") -> str | None:
        """Restart a timer from its original duration. Alarms can't be reset
        (their duration is meaningless); returns None for them."""
        s = label_substring.lower().strip()
        with self._lock:
            match = next(
                (e for e in sorted(self._timers.values(), key=lambda x: x.fires_at)
                 if e.kind != "alarm"
                 and (not s or s in e.label.lower() or (e.name and s in e.name.lower()))
                 and e.duration_s > 0),
                None,
            )
            spec = None
            if match:
                spec = TimerSpec(seconds=match.duration_s, label=match.label,
                                 kind=match.kind, name=match.name,
                                 duration_s=match.duration_s, message=match.message)
        if spec is None:
            return None
        self.cancel(spec.label)
        self.set(spec)
        return spec.label

    def add_time(self, label_substring: str, seconds: float) -> tuple[str, float] | None:
        """Extend a running timer. Returns (label, new_remaining_s) or None."""
        s = label_substring.lower().strip()
        with self._lock:
            e = next(
                (x for x in sorted(self._timers.values(), key=lambda x: x.fires_at)
                 if x.kind != "alarm"
                 and (not s or s in x.label.lower() or (x.name and s in x.name.lower()))),
                None,
            )
            if e is None:
                return None
            e.fires_at += seconds
            e.duration_s += seconds
            result = (e.label, max(0, e.fires_at - time.time()))
        self._persist()
        return result

    def cancel_ids(self, tids) -> list[str]:
        """Cancel specific entries (ids from list_active or list_all, on or
        off); returns their labels."""
        with self._lock:
            cancelled = [self._timers.pop(t).label for t in tids if t in self._timers]
            cancelled += [self._off.pop(t).label for t in tids if t in self._off]
        if cancelled:
            log.info("Cancelled: %s", cancelled)
            self._persist()
        return cancelled

    def add_time_id(self, tid: str, seconds: float) -> float | None:
        """Extend one running timer; returns its new remaining seconds."""
        with self._lock:
            e = self._timers.get(tid)
            if e is None:
                return None
            e.fires_at += seconds
            e.duration_s += seconds
            if e.paused_left is not None:
                e.paused_left = max(1.0, e.paused_left + seconds)
            remaining = (e.paused_left if e.paused_left is not None
                         else max(0, e.fires_at - time.time()))
        self._persist()
        return remaining

    def pause(self, tid: str) -> float | None:
        """Freeze a running timer; returns the seconds it has left."""
        with self._lock:
            e = self._timers.get(tid)
            if e is None or e.kind == "alarm":
                return None
            if e.paused_left is None:
                e.paused_left = max(1.0, e.fires_at - time.time())
            left = e.paused_left
        self._persist()
        return left

    def resume(self, tid: str) -> float | None:
        """Restart a paused timer from where it stopped; returns seconds left."""
        with self._lock:
            e = self._timers.get(tid)
            if e is None:
                return None
            if e.paused_left is not None:
                e.fires_at = time.time() + e.paused_left
                e.paused_left = None
            left = max(0, e.fires_at - time.time())
        self._persist()
        return left

    def skip(self, tid: str, day=None) -> float | None:
        """Sit out one occurrence of a repeating entry: the one on `day`
        (a date), or the next one. Returns the new next fire time."""
        with self._lock:
            e = self._timers.get(tid)
            if e is None or not e.repeat:
                return None
            nxt_day = datetime.fromtimestamp(e.fires_at).date()
            day = day or nxt_day
            if day.isoformat() not in e.skip:
                e.skip.append(day.isoformat())
            if nxt_day == day:
                e.fires_at = _next_future(e.repeat, e.fires_at, e.skip)
            e.label = alarm_label(e) if e.kind == "alarm" else e.label
            fires_at = e.fires_at
        self._persist()
        return fires_at

    def reschedule(self, tid: str, fires_at: float, hour=None, minute=0,
                   repeat=None) -> dict | None:
        """Move an alarm/reminder to a new time (same name, message, cadence
        unless `repeat` is given). Returns its new list_active row."""
        with self._lock:
            e = self._timers.get(tid)
            if e is None:
                return None
            e.fires_at, e.hour, e.minute = fires_at, hour, minute
            e.repeat = repeat if repeat is not None else e.repeat
            e.skip = []
            if e.kind == "alarm":
                e.label = alarm_label(e)
        self._persist()
        return next((r for r in self.list_active() if r["id"] == tid), None)

    def cancel_all(self, kind: str | None = None) -> list[str]:
        with self._lock:
            gone = [t for t, e in self._timers.items() if kind is None or e.kind == kind]
            cancelled = [self._timers.pop(t).label for t in gone]
            # "Cancel all my alarms" takes the switched-off ones too.
            off = [t for t, e in self._off.items() if kind is None or e.kind == kind]
            cancelled += [self._off.pop(t).label for t in off]
        if cancelled:
            log.info("Cancelled all: %s", cancelled)
            self._persist()
        return cancelled

    # ── failover (fallback adopts the primary's alarms while it's down) ─────

    def snapshot(self) -> list[dict]:
        """This box's own timers in their on-disk form (switched-off ones
        marked "off") — what's saved, and what the fallback copies so it can
        take them over if this box goes down."""
        with self._lock:
            return ([_entry_to_dict(e) for e in self._timers.values() if e.origin == "local"]
                    + [{**_entry_to_dict(e), "off": True}
                       for e in self._off.values() if e.origin == "local"])

    def export_all(self) -> list[dict]:
        """Everything here, adopted or not, on or off, in snapshot form — what
        the fallback hands back to the primary when it returns."""
        with self._lock:
            return ([_entry_to_dict(e) for e in self._timers.values()]
                    + [{**_entry_to_dict(e), "off": True} for e in self._off.values()])

    def take_handoff(self, entries: list[dict]) -> int:
        """Replace everything here with the fallback's list (primary only):
        while this box was down the fallback owned them, so what it has is
        right — alarms set, changed, switched or deleted there. One-time ones
        that came due there already rang. Returns how many are running."""
        now = time.time()
        with self._lock:
            # Their threads see they no longer own their entries and exit.
            self._timers.clear()
            self._off.clear()
        armed = 0
        for d in entries:
            e = _entry_from_dict(d, fires_at=d["fires_at"])
            if d.get("off"):
                with self._lock:
                    self._off[e.tid] = e
                continue
            if d.get("paused_left") is not None:
                e.fires_at = now + d["paused_left"]
            elif e.fires_at <= now:
                if not e.repeat:
                    continue
                e.fires_at = _next_future(e.repeat, e.fires_at, e.skip)
            if e.kind == "alarm":
                e.label = alarm_label(e)
            self._arm(e)
            armed += 1
        log.info("Took %d entr(ies) back from the fallback (%d running)", len(entries), armed)
        self._persist()
        return armed

    def adopt(self, entries: list[dict], primary_alive_until: float,
              grace_s: float = 300) -> int:
        """Arm the primary's timers here (fallback only). An entry already due
        rings now if the primary went quiet before it was due and it's at most
        grace_s late; one the primary outlived is treated as already rung.
        Adopted entries are never persisted here and are dropped by
        drop_adopted() once the primary is back."""
        now = time.time()
        armed = 0
        for d in entries:
            e = _entry_from_dict(d, fires_at=d["fires_at"])
            e.origin = "primary"
            if d.get("off"):
                with self._lock:
                    self._off[e.tid] = e   # listed here too, still off
                continue
            if e.fires_at <= now:
                rung = e.fires_at + _PRIMARY_FIRE_MARGIN_S <= primary_alive_until
                if not rung and now - e.fires_at <= grace_s:
                    # Its past fires_at rings at once; a repeat then keeps its slot.
                    log.warning("Adopting overdue %s now: %s", e.kind, e.label)
                elif e.repeat:
                    e.fires_at = _next_future(e.repeat, e.fires_at, e.skip)
                else:
                    continue
            if e.kind == "alarm":
                e.label = alarm_label(e)
            self._arm(e)
            armed += 1
        log.info("Adopted %d of the primary's timer(s)/alarm(s)", armed)
        return armed

    def drop_adopted(self) -> int:
        with self._lock:
            gone = [tid for tid, e in self._timers.items() if e.origin == "primary"]
            for tid in gone:
                self._timers.pop(tid)
            off = [tid for tid, e in self._off.items() if e.origin == "primary"]
            for tid in off:
                self._off.pop(tid)
        if gone:
            log.info("Dropped %d adopted timer(s)/alarm(s) — primary owns them again", len(gone))
        return len(gone)

    def publish_schedule(self):
        """Publish the active alarms and timers to MQTT for satellite offline backup."""
        now = time.time()
        with self._lock:
            active = [
                {
                    "id": e.tid,
                    "label": e.label,
                    "kind": e.kind,
                    "fires_at": e.fires_at,
                    "repeat": e.repeat,
                    "paused": e.paused_left is not None,
                    "message": e.message,
                }
                for e in sorted(self._timers.values(), key=lambda x: x.fires_at)
                if e.paused_left is None and e.fires_at > now - 60
            ]
        settings.mqtt_publish(
            "antigua/alarm_schedule",
            {"alarms": active, "timestamp": now, "revision": self.revision},
        )

    def _persist(self):
        try:
            settings.TIMER_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            data = self.snapshot()
            with open(settings.TIMER_STORE_PATH, "w") as f:
                json.dump(data, f)
        except Exception as e:
            log.warning("Timer persist failed: %s", e)
        self.revision += 1
        self._on_change()
        self.publish_schedule()

    def _load(self):
        if not settings.TIMER_STORE_PATH.exists():
            return
        try:
            with open(settings.TIMER_STORE_PATH) as f:
                data = json.load(f)
        except Exception as e:
            log.warning("Timer load failed: %s", e)
            return
        now = time.time()
        restored = 0
        for entry in data:
            kind = entry.get("kind", "timer")
            repeat = entry.get("repeat")
            fires_at = entry["fires_at"]
            if entry.get("off"):
                e = _entry_from_dict(entry, fires_at=fires_at)
                with self._lock:
                    self._off[e.tid] = e
                continue
            if entry.get("paused_left") is not None:
                fires_at = now + entry["paused_left"]
            elif fires_at <= now and now - fires_at <= _MISSED_GRACE_S:
                log.warning("Ringing %s missed during the restart: %s", kind, entry["label"])
            elif fires_at <= now and repeat:
                fires_at = _next_future(repeat, fires_at, entry.get("skip") or ())
            if fires_at <= now - _MISSED_GRACE_S:
                log.info("Skipping expired %s: %s", kind, entry["label"])
                continue
            e = _entry_from_dict(entry, fires_at=fires_at)
            if kind == "alarm":
                e.label = alarm_label(e)   # refresh "tomorrow"/"on Friday"
            self._arm(e)
            restored += 1
        log.info("Restored %d timer(s)/alarm(s) from disk", restored)


def _entry_to_dict(e: _Entry) -> dict:
    return {"label": e.label, "kind": e.kind, "fires_at": e.fires_at,
            "duration_s": e.duration_s, "name": e.name, "repeat": e.repeat,
            "wake": e.wake, "hour": e.hour, "minute": e.minute,
            "message": e.message, "set_s": e.set_s, "created_at": e.created_at,
            "paused_left": e.paused_left, "skip": list(e.skip), "speak": e.speak}


def _entry_from_dict(d: dict, fires_at: float) -> _Entry:
    return _Entry(
        tid=uuid.uuid4().hex[:6],
        label=d["label"], kind=d.get("kind", "timer"), fires_at=fires_at,
        duration_s=d.get("duration_s", d["fires_at"] - time.time()),
        name=d.get("name"), repeat=d.get("repeat"),
        wake=d.get("wake", False),
        hour=d.get("hour"), minute=d.get("minute", 0),
        message=d.get("message"),
        set_s=d.get("set_s", 0.0 if d.get("kind") == "alarm" else d.get("duration_s", 0.0)),
        created_at=d.get("created_at", time.time()),
        paused_left=d.get("paused_left"),
        skip=list(d.get("skip") or []),
        speak=d.get("speak", True),
    )


# ── Memory Store ─────────────────────────────────────────────────────────────


# Permanent-fact heuristics — memories matching these never expire
PERMANENT_FACT_PATTERNS = [
    re.compile(r"\b(?:allergic to|allergy|allergies)\b", re.IGNORECASE),
    re.compile(r"\bbirthday\s+(?:is|was)\b", re.IGNORECASE),
    re.compile(r"\bphone\s+(?:number|#)\b", re.IGNORECASE),
    re.compile(r"\bemail\s+(?:address|is)\b", re.IGNORECASE),
    re.compile(r"\balways\s+(?:use|take|eat|drink|wear)\b", re.IGNORECASE),
    re.compile(r"\bnever\s+(?:eat|drink|take|use|wear)\b", re.IGNORECASE),
    re.compile(r"\b(address|lives?\s+(?:at|in))\b", re.IGNORECASE),
    re.compile(
        r"\b(is|are)\s+(?:a|an)\s+(?:vegetarian|vegan|diabetic|lactose[- ]?intolerant)\b",
        re.IGNORECASE,
    ),
]

# Auto-tagging keywords for category-aware deletion
MEMORY_TAGS = {
    "medicine": [
        "medicine",
        "pill",
        "vitamin",
        "meds",
        "dose",
        "ibuprofen",
        "tylenol",
        "aspirin",
        "prescription",
    ],
    "food": [
        "ate",
        "breakfast",
        "lunch",
        "dinner",
        "snack",
        "coffee",
        "tea",
        "meal",
        "restaurant",
    ],
    "pets": ["dog", "cat", "walk", "walked", "fed", "feed", "vet", "groomer"],
    "health": [
        "doctor",
        "appointment",
        "pain",
        "headache",
        "fever",
        "sick",
        "sore",
        "hurt",
    ],
    "sleep": ["bed", "nap", "slept", "woke", "wake", "insomnia", "tired", "rested"],
    "travel": ["trip", "flight", "airport", "hotel", "drove", "driving", "car", "gas"],
}


class MemoryStore:
    """Persistent voice notepad. Entries are tagged by person + timestamp,
    stored in a JSON file, and expire after settings.MEMORY_TTL_DAYS days."""

    def __init__(self, path: Path | None = None, ttl_days: int | None = None):
        # Defaults resolved at call time, not import time — settings.configure()
        # runs after this module is imported.
        self._path = path or settings.MEMORY_STORE_PATH
        self._ttl_days = ttl_days if ttl_days is not None else settings.MEMORY_TTL_DAYS
        self._lock = Lock()
        self._entries = []  # list of dicts
        self._load()

    # ── Persistence ──────────────────────────────────────────────────────────

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text())
                self._entries = data.get("memories", [])
                self._expire()
                log.info(
                    "MemoryStore: loaded %d entries from %s",
                    len(self._entries),
                    self._path,
                )
            except Exception as e:
                log.warning("MemoryStore: load failed (%s), starting fresh", e)
                self._entries = []
        else:
            self._entries = []

    def _save(self):
        try:
            self._path.write_text(json.dumps({"memories": self._entries}, indent=2))
            settings.mesh_notify_mutation()
        except Exception as e:
            log.error("MemoryStore: save failed: %s", e)

    # Failover: the fallback reloads the primary's copy when it takes over and
    # hands back what it has when the primary returns (if it changed).
    def export(self) -> list[dict]:
        with self._lock:
            return json.loads(json.dumps(self._entries))

    def replace(self, entries: list[dict]) -> None:
        with self._lock:
            self._entries = list(entries)
            self._save()

    def reload(self) -> None:
        with self._lock:
            self._load()

    def _expire(self):
        cutoff = (datetime.now() - timedelta(days=self._ttl_days)).isoformat()
        before = len(self._entries)
        self._entries = [
            e for e in self._entries if e.get("permanent") or e["timestamp"] >= cutoff
        ]
        removed = before - len(self._entries)
        if removed:
            log.info("MemoryStore: expired %d old entries", removed)

    # ── Helpers ─────────────────────────────────────────────────────────────────

    def active(self) -> list[dict]:
        """Return all non-expired memory entries (for the display)."""
        self._expire()
        now = datetime.now().isoformat()
        return [
            {k: v for k, v in e.items() if k in ("id", "person", "raw", "timestamp", "tags", "permanent")}
            for e in self._entries
            if e.get("permanent") or e.get("expires_at", "") > now
        ]

    @staticmethod
    def _is_permanent(raw: str) -> bool:
        """Return True if the raw text looks like a permanent household fact."""
        return any(p.search(raw) for p in PERMANENT_FACT_PATTERNS)

    @staticmethod
    def _detect_tags(raw: str) -> list[str]:
        """Return auto-detected category tags for a memory entry."""
        raw_low = raw.lower()
        tags = []
        for tag, keywords in MEMORY_TAGS.items():
            if any(kw in raw_low for kw in keywords):
                tags.append(tag)
        return tags

    # ── Write ─────────────────────────────────────────────────────────────────

    def add(self, person: str, raw: str) -> dict | None:
        """Save a new memory entry. Returns the saved entry, or None if a near-duplicate
        was found within the last 2 hours."""
        now = datetime.now()
        two_hours_ago = (now - timedelta(hours=2)).isoformat()
        norm_new = re.sub(r"[^\w\s]", "", raw).lower().strip()

        with self._lock:
            for e in reversed(self._entries):
                if e["person"].lower() != person.lower():
                    continue
                if e["timestamp"] < two_hours_ago:
                    break
                norm_old = re.sub(r"[^\w\s]", "", e["raw"]).lower().strip()
                # Exact match after stripping punctuation
                if norm_old == norm_new:
                    log.info(
                        "MemoryStore: skipped exact duplicate for %s — '%s'",
                        person,
                        raw,
                    )
                    return None
                # Substring containment (one is contained in the other)
                if (
                    len(norm_old) > 5
                    and len(norm_new) > 5
                    and (norm_old in norm_new or norm_new in norm_old)
                ):
                    log.info(
                        "MemoryStore: skipped substring duplicate for %s — '%s'",
                        person,
                        raw,
                    )
                    return None
                # Loose similarity for longer phrases
                if len(norm_old) > 20 and len(norm_new) > 20:
                    similarity = difflib.SequenceMatcher(
                        None, norm_old, norm_new
                    ).ratio()
                    if similarity >= 0.85:
                        log.info(
                            "MemoryStore: skipped similar duplicate for %s — '%s' (%.0f%% match)",
                            person,
                            raw,
                            similarity * 100,
                        )
                        return None

        permanent = self._is_permanent(raw)
        tags = self._detect_tags(raw)
        entry = {
            "id": uuid.uuid4().hex[:8],
            "person": person,
            "raw": raw,
            "timestamp": now.isoformat(),
            "expires_at": (now + timedelta(days=self._ttl_days)).isoformat(),
            "permanent": permanent,
            "tags": tags,
        }
        with self._lock:
            self._entries.append(entry)
            self._save()
        log.info(
            "MemoryStore: saved for %s — %s (tags=%s, permanent=%s)",
            person,
            raw,
            tags,
            permanent,
        )
        return entry

    def delete_last(self, person: str) -> dict | None:
        """Delete the most recent entry for a person. Returns the deleted entry or None."""
        with self._lock:
            for i in range(len(self._entries) - 1, -1, -1):
                if self._entries[i]["person"].lower() == person.lower():
                    entry = self._entries.pop(i)
                    self._save()
                    log.info(
                        "MemoryStore: deleted last entry for %s — %s",
                        person,
                        entry["raw"],
                    )
                    return entry
        return None

    def delete_by_content(
        self, person: str, keyword: str, delete_all: bool = False
    ) -> list[dict]:
        """Delete entries whose raw text or tags contain keyword (case-insensitive).
        Returns the deleted entries (most recent first)."""
        keyword_low = keyword.lower()
        deleted = []
        with self._lock:
            for i in range(len(self._entries) - 1, -1, -1):
                e = self._entries[i]
                if e["person"].lower() != person.lower():
                    continue
                match = keyword_low in e["raw"].lower()
                if not match:
                    match = any(keyword_low in t for t in e.get("tags", []))
                if match:
                    deleted.append(self._entries.pop(i))
                    if not delete_all:
                        break
            if deleted:
                self._save()
                for d in deleted:
                    log.info("MemoryStore: deleted entry for %s — %s", person, d["raw"])
        return deleted

    def update_raw(self, entry_id: str, new_raw: str) -> dict | None:
        """Update the raw text of an existing entry. Returns the updated entry or None."""
        with self._lock:
            for e in self._entries:
                if e["id"] == entry_id:
                    old_raw = e["raw"]
                    e["raw"] = new_raw
                    # Re-evaluate tags since the content changed
                    e["tags"] = self._detect_tags(new_raw)
                    self._save()
                    log.info(
                        "MemoryStore: updated entry %s from '%s' to '%s'",
                        entry_id,
                        old_raw,
                        new_raw,
                    )
                    return e
        return None

    # ── Query ─────────────────────────────────────────────────────────────────

    def query_today(self, person: str | None = None) -> list:
        """Return all entries for today, optionally filtered by person."""
        today = datetime.now().date().isoformat()
        with self._lock:
            return [
                e
                for e in self._entries
                if e["timestamp"].startswith(today)
                and (person is None or e["person"].lower() == person.lower())
            ]

    def format_for_prompt(
        self,
        person: str | None = None,
        days: int = 1,
        keywords: list[str] | None = None,
    ) -> str:
        """Format recent memories as LLM context. Covers the last `days` days.
        If `keywords` are given, only entries whose raw text contains at least
        one keyword (case-insensitive) are included."""
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        keyword_set = {k.lower() for k in keywords} if keywords else None
        with self._lock:
            entries = [
                e
                for e in self._entries
                if e["timestamp"] >= cutoff
                and (person is None or e["person"].lower() == person.lower())
                and (
                    keyword_set is None
                    or any(kw in e["raw"].lower() for kw in keyword_set)
                    or any(kw in t for t in e.get("tags", []) for kw in keyword_set)
                )
            ]
        if not entries:
            who = person or "anyone"
            hint = f" matching '{', '.join(keywords)}'" if keywords else ""
            return f"No memory records found for {who} in the last {days} day{'s' if days != 1 else ''}{hint}."
        lines = ["Memory records (voice notepad):"]
        for e in sorted(entries, key=lambda x: x["timestamp"]):
            ts = datetime.fromisoformat(e["timestamp"]).strftime("%-I:%M %p")
            day = datetime.fromisoformat(e["timestamp"]).strftime("%A")
            now_day = datetime.now().strftime("%A")
            day_label = "today" if day == now_day else day
            lines.append(f"- {e['person']} at {ts} {day_label}: {e['raw']}")
        return "\n".join(lines)


# ── List Store ───────────────────────────────────────────────────────────────


class ListStore:
    """Household-shared named lists (shopping, todo, ...).

    Sibling to MemoryStore, not a mode of it: lists are shared, permanent,
    and ordered; memories are per-person, TTL'd, and tagged. Shoehorning
    lists into MemoryStore would drag the "who is this for?" disambiguation
    into a shopping list, which is exactly wrong.
    """

    def __init__(self, path: Path | None = None):
        # Resolved at call time — settings.configure() runs after import.
        self._path = path or settings.LISTS_STORE_PATH
        self._lock = Lock()
        self._lists: dict[str, list[str]] = {}
        self._load()

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text())
                self._lists = data.get("lists", {})
                log.info(
                    "ListStore: loaded %d list(s) from %s", len(self._lists), self._path
                )
            except Exception as e:
                log.warning("ListStore: load failed (%s), starting fresh", e)
                self._lists = {}
        else:
            self._lists = {}

    def _save(self):
        try:
            self._path.write_text(json.dumps({"lists": self._lists}, indent=2))
            settings.mesh_notify_mutation()
        except Exception as e:
            log.error("ListStore: save failed: %s", e)

    def replace(self, lists: dict[str, list[str]]) -> None:
        """Failover: the fallback's lists, handed back (see MemoryStore.replace)."""
        with self._lock:
            self._lists = {k: list(v) for k, v in lists.items()}
            self._save()

    def reload(self) -> None:
        with self._lock:
            self._load()

    def add(self, list_name: str, items: list[str]) -> list[str]:
        """Append items, skipping case-insensitive duplicates already present.
        Returns the items actually added (may be fewer than requested)."""
        added = []
        with self._lock:
            existing = self._lists.setdefault(list_name, [])
            existing_low = {i.lower() for i in existing}
            for item in items:
                if item.lower() not in existing_low:
                    existing.append(item)
                    existing_low.add(item.lower())
                    added.append(item)
            if added:
                self._save()
        if added:
            log.info("ListStore: added %s to %s", added, list_name)
        return added

    def read(self, list_name: str) -> list[str]:
        with self._lock:
            return list(self._lists.get(list_name, []))

    def remove(self, list_name: str, item: str) -> str | None:
        """Remove the first case-insensitive exact or substring match.
        Returns the removed item's original text, or None if nothing matched."""
        item_low = item.lower()
        with self._lock:
            existing = self._lists.get(list_name, [])
            for i, entry in enumerate(existing):
                if entry.lower() == item_low or item_low in entry.lower():
                    removed = existing.pop(i)
                    self._save()
                    log.info("ListStore: removed '%s' from %s", removed, list_name)
                    return removed
        return None

    def clear(self, list_name: str) -> int:
        """Remove every item from a list. Returns the count removed."""
        with self._lock:
            existing = self._lists.get(list_name, [])
            count = len(existing)
            if count:
                self._lists[list_name] = []
                self._save()
        if count:
            log.info("ListStore: cleared %d item(s) from %s", count, list_name)
        return count

    def all_lists(self) -> dict[str, list[str]]:
        """Return every named list (for the /lists endpoint)."""
        with self._lock:
            return {k: list(v) for k, v in self._lists.items()}


# ── Conversation Memory ────────────────────────────────────────────────────


class ConversationStore:
    """Thread-safe LRU store for conversation histories."""

    def __init__(self, ttl=None, max_hist=None):
        self._convs = OrderedDict()
        self._lock = Lock()
        # Resolved at call time — settings.configure() runs after import.
        self._ttl = ttl if ttl is not None else settings.CONVERSATION_TTL
        self._max_hist = max_hist if max_hist is not None else settings.MAX_HISTORY

    def _get_or_create_nolock(self, conv_id):
        """Must be called with self._lock already held."""
        if conv_id in self._convs:
            entry = self._convs.pop(conv_id)
            entry["last_used"] = time.time()
            self._convs[conv_id] = entry
            return entry
        entry = {"messages": [], "last_used": time.time()}
        self._convs[conv_id] = entry
        return entry

    def get_or_create(self, conv_id):
        with self._lock:
            return self._get_or_create_nolock(conv_id)

    def add_message(self, conv_id, role, content):
        with self._lock:
            entry = self._get_or_create_nolock(conv_id)
            entry["messages"].append({"role": role, "content": content})
            max_hist = entry.get("max_hist", self._max_hist)
            if len(entry["messages"]) > max_hist:
                entry["messages"] = [
                    entry["messages"][0],
                    *entry["messages"][-(max_hist - 1) :],
                ]
            entry["last_used"] = time.time()

    def remember(self, conv_id: str, transcript: str, reply: str) -> None:
        """Keep an exchange a skill answered itself, so the model sees it next turn."""
        self.add_message(conv_id, "user", transcript)
        self.add_message(conv_id, "assistant", reply)

    def set_max_history(self, conv_id, max_hist):
        """A longer (or shorter) history for one conversation — chat mode."""
        with self._lock:
            self._get_or_create_nolock(conv_id)["max_hist"] = max_hist

    def get_messages(self, conv_id):
        with self._lock:
            if conv_id in self._convs:
                return list(self._convs[conv_id]["messages"])
        return []

    def cleanup(self):
        now = time.time()
        with self._lock:
            expired = [
                cid
                for cid, e in self._convs.items()
                if now - e["last_used"] > self._ttl
            ]
            for cid in expired:
                del self._convs[cid]
            if expired:
                log.info("Cleaned %d expired conversations", len(expired))


