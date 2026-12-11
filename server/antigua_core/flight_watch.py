"""Tracked flights: what Antigua says about them, unprompted and when asked.

A flight is added by voice ("track United 1234 on Friday"); tick() runs
every ~20 s on the primary (antigua_server._flight_watch) and returns lines
to speak: milestones with a fresh landing ETA in home time, delays, gate
changes, cancellations, and for a flight landing at a home airport the
"leave in 15 minutes" / "time to leave" pickup alerts.

How gentle (the flight tracker design notes, Phase 0 replays):
FlightAware is read at fixed moments only — when added, twice a day while
waiting, 3 h and 45 min before departure, every 20 min if it hasn't moved
30 min after its expected gate-out, once after takeoff, once at top of
descent, once after landing, once at the end. Live position (adsb.lol /
adsb.fi) every 60 s on the ground, every 2 min at cruise, every 30 s near
the destination.

ETA (replays 2026-12-03): FlightAware's estimate until the top of descent
(refreshed after takeoff, or a late departure leaves it 45 min stale); from
the top of descent distance / ground speed + an approach allowance, within
~3 min.

State is data/flights.json; it survives restarts.
"""

import json
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import flights as F

log = logging.getLogger("antigua_core")

# Spoken airport names; others use the city FlightAware gives.
AIRPORT_NAMES = {"IAH": "Bush", "HOU": "Hobby"}

# Approach allowance after distance / ground speed (Phase 0: residual 12–16
# min at 50–400 nm for Bush).
APPROACH_S = {"IAH": 14 * 60, "HOU": 12 * 60}
APPROACH_DEFAULT_S = 13 * 60
TAXI_IN_DEFAULT_S = {"IAH": 9 * 60, "HOU": 5 * 60}

# Pickup (curbside). Gate-in → off the plane → to the curb; with bags, the
# first bags reach the carousel ~20–25 min after gate-in.
WALK_S = {"IAH": 10 * 60, "HOU": 5 * 60}
BAG_WAIT_S = {"IAH": 25 * 60, "HOU": 20 * 60}
WIDE_BODY = ("B74", "B76", "B77", "B78", "A33", "A34", "A35", "A38", "MD11")
REGIONAL = ("CRJ", "E17", "E75", "E14", "E13", "E45", "E70", "DH8", "AT7", "E7", "CR")
BUFFER_S = 5 * 60
LEAVE_HEADS_UP_S = 15 * 60

FA_STUCK_EVERY_S = 20 * 60
FA_WAITING_EVERY_S = 12 * 3600
FA_RETRY_S = 10 * 60
ADSB_GROUND_S, ADSB_CRUISE_S, ADSB_NEAR_S = 60, 120, 30
NEAR_NM, NEAR_ALT = 80, 12000
GIVE_UP_AFTER_S = 3 * 3600      # past the expected gate-in with no news: stop


# Residual (actual time to landing − distance / ground speed) by distance
# out, minutes, medians from the 2026-12-03 Bush/Hobby replays: vectoring and
# slowing down cost more the farther out the plane still is.
_ALLOW_CURVE = ((0, 0.0), (10, 1.0), (25, 4.0), (50, 11.0), (100, 13.0), (200, 14.5), (300, 16.0))


def approach_allowance(d_nm: float, dest: str) -> float:
    """Seconds to add to distance / ground speed, scaled per airport."""
    pts = _ALLOW_CURVE
    if d_nm >= pts[-1][0]:
        m = pts[-1][1]
    else:
        for (d0, m0), (d1, m1) in zip(pts, pts[1:]):
            if d0 <= d_nm < d1:
                m = m0 + (m1 - m0) * (d_nm - d0) / (d1 - d0)
                break
    return m * 60 * APPROACH_S.get(dest, APPROACH_DEFAULT_S) / APPROACH_S["IAH"]


@dataclass
class Tracked:
    key: str
    ident: str                  # FlightAware ident, "UAL1234"
    spoken: str                 # "United 1234"
    who: str = ""               # "Alex" / "your mom"
    day: str = ""               # ISO date asked for (home time); "" = next one
    leg: dict | None = None     # asdict(flights.Leg)
    taxi_in_med: float | None = None
    taxi_out_med: float | None = None
    bags: bool | None = None
    det: dict | None = None     # asdict(flights.Detector)
    said: list = field(default_factory=list)       # one-time announcement keys
    fa_done: list = field(default_factory=list)
    fa_tried: dict = field(default_factory=dict)
    last_fa: float = 0.0
    next_adsb: float = 0.0
    hexid: str = ""
    last_sample: dict | None = None
    eta_said: float | None = None     # landing ETA last spoken
    gate_said: str | None = None
    delay_said_min: int = 0
    leave_by: float | None = None
    drive_s: float | None = None
    drive_at: float = 0.0
    finished: bool = False
    created: float = 0.0

    # ── views ──
    def legobj(self) -> F.Leg | None:
        if not self.leg:
            return None
        d = dict(self.leg)
        for k in ("origin_coord", "dest_coord"):
            if d.get(k):
                d[k] = tuple(d[k])
        return F.Leg(**{k: v for k, v in d.items() if k in F.Leg.__dataclass_fields__})

    def name(self) -> str:
        """"Alex's flight" / "your mom's flight" / "United 1234"."""
        return f"{self.who}'s flight" if self.who else self.spoken


def _detector(tr: Tracked, leg: F.Leg) -> F.Detector:
    if tr.det:
        d = dict(tr.det)
        for k in ("origin", "dest"):
            if d.get(k):
                d[k] = tuple(d[k])
        return F.Detector(**d)
    return F.Detector(origin=leg.origin_coord, dest=leg.dest_coord)


class Tracker:
    def __init__(self, path: Path, tz: str, home_airports=("IAH", "HOU"),
                 fa: F.FlightAware | None = None, adsb: F.ADSB | None = None):
        self.path = Path(path)
        self.tz = ZoneInfo(tz)
        self.home = tuple(home_airports)
        self.fa = fa or F.FlightAware()
        self.adsb = adsb or F.ADSB()
        self.drive_fn = None          # (lat, lon) -> seconds | None, set by the pipeline
        self._lock = threading.RLock()
        self.flights: list[Tracked] = []
        self._load()

    # ── storage ──
    def _load(self):
        try:
            raw = json.loads(self.path.read_text())
            self.flights = [Tracked(**{k: v for k, v in f.items() if k in Tracked.__dataclass_fields__})
                            for f in raw]
        except FileNotFoundError:
            self.flights = []
        except (ValueError, TypeError):
            log.warning("flights: %s unreadable, starting empty", self.path)
            self.flights = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps([asdict(f) for f in self.flights], indent=1))
        tmp.replace(self.path)

    def active(self) -> list[Tracked]:
        return [f for f in self.flights if not f.finished]

    # ── time words ──
    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.tz)

    def clock(self, ts: float, now: float | None = None) -> str:
        """"4:52 PM", "tomorrow at 4:52 PM", "Friday at 4:52 PM"."""
        t, n = self._local(ts), self._local(now or time.time())
        hm = t.strftime("%-I:%M %p")
        days = (t.date() - n.date()).days
        if days == 0:
            return hm
        if days == 1:
            return f"tomorrow at {hm}"
        if 1 < days < 7:
            return f"{t:%A} at {hm}"
        return f"{t:%A, %B} {t.day} at {hm}"

    def airport(self, iata: str, city: str = "") -> str:
        return AIRPORT_NAMES.get(iata) or city or iata

    # ── add / find / remove ──
    def add(self, ident: str, spoken: str, day: date | None, who: str,
            now: float | None = None) -> tuple[Tracked | None, str]:
        """Look the flight up now and start tracking it: (tracked, reply).
        (None, reply) when FlightAware can't be read or has no such flight."""
        now = now or time.time()
        res = self.fa.fetch(ident, wait=True, min_gap=15)
        if res is None:
            return None, ("I can't reach the flight information right now. "
                          "Try again in a few minutes.")
        main, legs, hist = res
        leg = self._pick_leg(main, legs, day, now)
        tr = Tracked(key=uuid.uuid4().hex[:8], ident=main.ident or ident, spoken=spoken, who=who,
                     day=day.isoformat() if day else "", created=now, last_fa=now)
        if leg is None:
            today = self._local(now).date()
            if day is None or day <= today:
                return None, f"I can't find {spoken} {'today' if day == today else 'coming up'}."
            if (day - today).days > 330:
                return None, f"I can't find {spoken} on that date."
            with self._lock:
                self._replace(tr)
            return tr, (f"Okay, I'll watch for {spoken} {self.day_words(day, now)}. "
                        "It isn't listed yet, so I'll check each day.")
        self._set_leg(tr, leg, hist, main)
        with self._lock:
            self._replace(tr)
        return tr, self._confirm(tr, leg, now)

    def _replace(self, tr: Tracked):
        """Tracking the same flight again replaces it (a new who/day). Ten
        finished flights are kept for the log."""
        live = [f for f in self.flights if not f.finished
                and not (f.ident == tr.ident and (f.day == tr.day or (f.leg and tr.leg
                         and F.same_leg(f.leg["flight_id"], tr.leg["flight_id"]))))]
        done = [f for f in self.flights if f.finished][-10:]
        self.flights = done + live + [tr]
        self._save()

    def day_words(self, day: date, now: float) -> str:
        today = self._local(now).date()
        k = (day - today).days
        if k == 0:
            return "today"
        if k == 1:
            return "tomorrow"
        if 1 < k < 7:
            return f"on {day:%A}"
        return f"on {day:%A, %B} {day.day}"

    def _pick_leg(self, main: F.Leg, legs: list, day: date | None, now: float) -> F.Leg | None:
        seen, cands = set(), []
        for lg in [main, *legs]:
            base = lg.flight_id.split(":", 1)[0]
            if base in seen or not lg.out.get("scheduled"):
                continue
            seen.add(base)
            out_day = self._local(lg.out["scheduled"]).date()
            in_ts = lg.best("inn") or lg.best("on") or lg.out["scheduled"] + 3 * 3600
            if day is not None:
                if out_day != day and self._local(in_ts).date() != day:
                    continue
            elif in_ts < now - 1800:
                continue
            cands.append(lg)
        if not cands:
            return None
        if day is None:
            soonest = min(self._local(c.out["scheduled"]).date() for c in cands)
            cands = [c for c in cands if self._local(c.out["scheduled"]).date() == soonest]
        home = [c for c in cands if c.dest in self.home]
        pool = home or cands
        return min(pool, key=lambda c: c.out["scheduled"])

    def _set_leg(self, tr: Tracked, leg: F.Leg, hist: F.History, main: F.Leg):
        if leg.flight_id != main.flight_id and not F.same_leg(main.flight_id, leg.flight_id):
            leg.atc_ident = (tr.leg or {}).get("atc_ident") or leg.ident
        else:
            tr.hexid = leg.hexid or tr.hexid
        tr.leg = asdict(leg)
        if hist.taxi_in_med:
            tr.taxi_in_med = hist.taxi_in_med
        if hist.taxi_out_med:
            tr.taxi_out_med = hist.taxi_out_med
        if tr.det is None:
            tr.det = asdict(F.Detector(origin=leg.origin_coord, dest=leg.dest_coord))

    def _confirm(self, tr: Tracked, leg: F.Leg, now: float) -> str:
        frm = self.airport(leg.origin, leg.origin_city)
        to = self.airport(leg.dest, leg.dest_city)
        on = leg.best("on")
        if leg.cancelled:
            return f"{tr.spoken} from {frm} is showing as cancelled. I'll keep an eye on it anyway."
        bits = f"Got it, {tr.spoken} from {frm} to {to}"
        if leg.status in ("airborne", "en route") or (leg.off.get("actual") and not leg.on.get("actual")):
            bits += f". It's in the air, landing about {self.clock(on, now)}"
        elif on:
            bits += f", leaving {self.clock(leg.best('out'), now)} and landing about {self.clock(on, now)}"
        return bits + "."

    def wants_bags(self, tr: Tracked) -> bool:
        return bool(tr.leg) and tr.leg.get("dest") in self.home and tr.bags is None

    def set_bags(self, tr: Tracked, bags: bool):
        with self._lock:
            tr.bags = bags
            tr.leave_by = None
            tr.said = [s for s in tr.said if not s.startswith("leave")]
            self._save()

    def find(self, who: str = "", ident: str = "") -> list[Tracked]:
        act = self.active()
        if ident:
            hit = [f for f in act if f.ident == ident or f.spoken.replace(" ", "") == ident]
            if hit:
                return hit
        if who:
            hit = [f for f in act if f.who.lower() == who.lower()]
            if hit:
                return hit
        return act

    def remove(self, trs: list[Tracked]):
        with self._lock:
            for tr in trs:
                tr.finished = True
                tr.said.append("removed")
            self._save()

    # ── ETA / pickup math ──
    def landing_eta(self, tr: Tracked, now: float) -> float | None:
        leg = tr.legobj()
        if leg is None:
            return None
        if leg.on.get("actual"):
            return leg.on["actual"]
        det = tr.det or {}
        reached = det.get("reached") or {}
        s = tr.last_sample
        if ("descent" in reached or "approach" in reached) and s and s.get("gs") and s.get("lat") is not None \
                and leg.dest_coord and not s.get("on_ground"):
            d = F.dist_nm((s["lat"], s["lon"]), leg.dest_coord)
            return s["t"] + d / s["gs"] * 3600 + approach_allowance(d, leg.dest)
        fa_on = leg.best("on")
        # What we saw ourselves beats a stale estimate: landing is no earlier
        # than takeoff (or the expected takeoff) + the scheduled time aloft.
        # SWA2433 2026-12-03 left 42 min late; FlightAware's estimate from
        # before then was 45 min early.
        air = ((leg.on.get("scheduled") or 0) - (leg.off.get("scheduled") or 0)) or None
        if air and 0 < air < 20 * 3600:
            took = reached.get("took_off") or leg.off.get("actual")
            if took:
                floor = took + air
            else:
                gone = reached.get("taxiing") or leg.out.get("actual")
                taxi = tr.taxi_out_med or 15 * 60
                floor = (gone + taxi if gone else max(leg.best("out") or 0, now) + taxi) + air
            if fa_on is None or floor > fa_on + 5 * 60:
                return floor
        return fa_on

    def gate_eta(self, tr: Tracked, now: float) -> float | None:
        leg = tr.legobj()
        if leg is None:
            return None
        if leg.inn.get("actual"):
            return leg.inn["actual"]
        on = self.landing_eta(tr, now)
        if on is None:
            return leg.best("inn")
        if on == leg.best("on") and leg.inn.get("estimated"):
            return leg.inn["estimated"]   # FlightAware's own numbers: keep them paired
        taxi = tr.taxi_in_med or TAXI_IN_DEFAULT_S.get(leg.dest, 8 * 60)
        return on + taxi

    def curb_eta(self, tr: Tracked, now: float) -> float | None:
        leg = tr.legobj()
        gate = self.gate_eta(tr, now)
        if leg is None or gate is None:
            return None
        t = (leg.aircraft or "").upper()
        deplane = 20 * 60 if t.startswith(WIDE_BODY) else 8 * 60 if t.startswith(REGIONAL) else 12 * 60
        walk = WALK_S.get(leg.dest, 8 * 60)
        if tr.bags:
            return gate + max(deplane + walk, BAG_WAIT_S.get(leg.dest, 25 * 60)) + 5 * 60
        return gate + deplane + walk

    def _drive(self, tr: Tracked, now: float, fresh_s: float = 900) -> float | None:
        leg = tr.legobj()
        if self.drive_fn is None or leg is None or not leg.dest_coord:
            return tr.drive_s
        if tr.drive_s is None or now - tr.drive_at > fresh_s:
            try:
                s = self.drive_fn(*leg.dest_coord)
            except Exception:  # noqa: BLE001 — keep the last drive time
                log.debug("flights: drive time failed", exc_info=True)
                s = None
            if s:
                tr.drive_s, tr.drive_at = s, now
        return tr.drive_s

    def leave_time(self, tr: Tracked, now: float) -> float | None:
        leg = tr.legobj()
        if leg is None or leg.dest not in self.home:
            return None
        curb = self.curb_eta(tr, now)
        # Live traffic is "now"; within the last hour it's the real thing,
        # before that refresh every 15 min, and pad weekday rush hours.
        drive = self._drive(tr, now, fresh_s=900)
        if curb is None or drive is None:
            return None
        leave = curb - drive - BUFFER_S
        if leave - now > 3600 and self._rush(leave):
            leave -= drive * 0.3
        return leave

    def _rush(self, ts: float) -> bool:
        t = self._local(ts)
        hm = t.hour + t.minute / 60
        return t.weekday() < 5 and (6.5 <= hm < 9 or 15.5 <= hm < 18.75)

    # ── what to say ──
    def _who_pickup(self, tr: Tracked) -> str:
        return f"to pick up {tr.who}" if tr.who else "for the pickup"

    def _eta_words(self, tr: Tracked, now: float) -> str:
        eta = self.landing_eta(tr, now)
        if eta is None:
            return ""
        still = tr.eta_said is not None and abs(eta - tr.eta_said) < 180
        tr.eta_said = eta
        return f"{'Still landing' if still else 'Landing'} about {self.clock(eta, now)}."

    def _leave_words(self, tr: Tracked, now: float) -> str:
        leave = self.leave_time(tr, now)
        if leave is None:
            return ""
        tr.leave_by = leave
        if leave <= now:
            return "You should leave now."
        return f"Leave about {self.clock(leave, now)}."

    def milestone_line(self, tr: Tracked, m: str, now: float) -> str:
        leg = tr.legobj()
        n = tr.name()
        n = n[:1].upper() + n[1:]
        frm, to = self.airport(leg.origin, leg.origin_city), self.airport(leg.dest, leg.dest_city)
        eta, leave = self._eta_words(tr, now), self._leave_words(tr, now)
        if m == "taxiing":
            return f"{n} is taxiing out in {frm}. {eta} {leave}".strip()
        if m == "took_off":
            late = ""
            sched = leg.off.get("scheduled") or (leg.out.get("scheduled") or 0) + (tr.taxi_out_med or 900)
            took = (tr.det or {}).get("reached", {}).get("took_off") or now
            mins = round((took - sched) / 60) if sched else 0
            if mins >= 15:
                late = f", {mins} minutes late"
            return f"{n} just took off from {frm}{late}. {eta} {leave}".strip()
        if m == "cruise":
            alt = (tr.last_sample or {}).get("alt")
            at = f" at {round(alt / 1000)} thousand feet" if alt else ""
            return f"{n} is at cruising altitude{at}. {eta}".strip()
        if m == "descent":
            return f"{n} has started down toward {to}. {eta} {leave}".strip()
        if m == "approach":
            return f"{n} is about to land at {to}."
        if m == "landed":
            on = leg.on.get("actual") or (tr.det or {}).get("reached", {}).get("landed") or now
            gate = f" Gate {leg.dest_gate}," if leg.dest_gate else ""
            ge = self.gate_eta(tr, now)
            tail = f"{gate} at the gate about {self.clock(ge, now)}." if ge else ""
            return f"{n} landed at {to} at {self.clock(on, now)}.{tail}".strip()
        if m == "at_gate":
            gate = f" {leg.dest_gate}" if leg.dest_gate else ""
            curb = ""
            if leg.dest in self.home:
                ce = self.curb_eta(tr, now)
                if ce:
                    curb = (f" With bags, they should be at the curb about {self.clock(ce, now)}." if tr.bags
                            else f" They should be at the curb about {self.clock(ce, now)}.")
            return f"{n} is at the gate{gate}.{curb}"
        return ""

    def status(self, tr: Tracked, aspect: str, now: float | None = None) -> str:
        now = now or time.time()
        leg = tr.legobj()
        n = tr.name()
        n = n[:1].upper() + n[1:]
        if leg is None:
            return f"{n} isn't listed yet. I'm checking each day."
        frm, to = self.airport(leg.origin, leg.origin_city), self.airport(leg.dest, leg.dest_city)
        if leg.cancelled:
            return f"{n} from {frm} is cancelled."
        reached = (tr.det or {}).get("reached") or {}
        on = self.landing_eta(tr, now)
        if aspect == "gate":
            if leg.dest_gate:
                term = f", terminal {leg.dest_terminal}" if leg.dest_terminal and not leg.dest_gate.startswith(
                    leg.dest_terminal) else ""
                return f"{n} arrives at gate {leg.dest_gate}{term} at {to}."
            return f"There's no arrival gate for {n} yet."
        if aspect == "leave":
            if leg.dest not in self.home:
                return f"{n} lands in {to}, so there's no pickup to plan. Landing about {self.clock(on, now)}."
            leave = self.leave_time(tr, now)
            if leave is None:
                return f"I can't work out the drive right now. {n} lands about {self.clock(on, now)}."
            ge, ce = self.gate_eta(tr, now), self.curb_eta(tr, now)
            when = "Leave now" if leave <= now else f"Leave about {self.clock(leave, now)}"
            bags = "with bags " if tr.bags else ""
            assume = "" if tr.bags is not None else " That's assuming carry-ons only."
            drive = f" The drive's about {round(tr.drive_s / 60)} minutes." if tr.drive_s else ""
            return (f"{when}. {n} lands about {self.clock(on, now)}, at the gate about {self.clock(ge, now)}, "
                    f"and {bags}at the curb about {self.clock(ce, now)}.{drive}{assume}")
        if aspect == "ontime":
            sched = leg.inn.get("scheduled") or leg.on.get("scheduled")
            ge = self.gate_eta(tr, now) if leg.inn.get("scheduled") else on
            if not sched or not ge:
                return f"{n} lands about {self.clock(on, now)}."
            late = round((ge - sched) / 60)
            if late >= 10:
                return f"{n} is running about {late} minutes late. It lands about {self.clock(on, now)}."
            if late <= -10:
                return f"{n} is about {-late} minutes early. It lands about {self.clock(on, now)}."
            return f"{n} is on time, landing about {self.clock(on, now)}."
        # where / land
        if "at_gate" in reached or leg.inn.get("actual"):
            return f"{n} is at the gate at {to}."
        if "landed" in reached or leg.on.get("actual"):
            ge = self.gate_eta(tr, now)
            return f"{n} has landed at {to}. At the gate about {self.clock(ge, now)}."
        if "took_off" in reached or leg.off.get("actual"):
            stage = ("about to land" if "approach" in reached else "on its way down" if "descent" in reached
                     else "in the air")
            return f"{n} is {stage}, landing at {to} about {self.clock(on, now)}."
        if "taxiing" in reached:
            return f"{n} is taxiing out in {frm}. Landing about {self.clock(on, now)}."
        out = leg.best("out")
        late = round(((leg.out.get("estimated") or 0) - (leg.out.get("scheduled") or 0)) / 60) \
            if leg.out.get("estimated") and leg.out.get("scheduled") else 0
        delay = f", about {late} minutes late," if late >= 15 else ""
        return (f"{n} from {frm} leaves {self.clock(out, now)}{delay} and lands at {to} "
                f"about {self.clock(on, now)}.")

    # ── the watch ──
    def tick(self, now: float | None = None) -> list[str]:
        now = now or time.time()
        out: list[str] = []
        with self._lock:
            for tr in self.active():
                try:
                    out += self._tick_one(tr, now)
                except Exception:
                    log.exception("flights: watch failed for %s", tr.ident)
            self._save()
        return out

    def _fa(self, tr: Tracked, why: str, now: float) -> bool:
        """Read FlightAware for this flight (shared 2-min clock; never waits)."""
        if now - tr.fa_tried.get(why, 0) < FA_RETRY_S:
            return False
        tr.fa_tried[why] = now
        res = self.fa.fetch(tr.ident, wait=False)
        if not res:
            return False
        main, legs, hist = res
        tr.last_fa = now
        cur = tr.legobj()
        leg = None
        if cur is not None:
            for lg in [main, *legs]:
                if F.same_leg(lg.flight_id, cur.flight_id):
                    leg = lg
                    break
        else:
            day = date.fromisoformat(tr.day) if tr.day else None
            leg = self._pick_leg(main, legs, day, now)
        if leg is None:
            return cur is not None   # not listed yet: try again later
        self._set_leg(tr, leg, hist, main)
        log.info("flights: %s FA[%s] status=%s on=%s in=%s gate=%s", tr.ident, why, leg.status,
                 leg.best("on"), leg.best("inn"), leg.dest_gate)
        return True

    def _once(self, tr: Tracked, key: str) -> bool:
        if key in tr.said:
            return False
        tr.said.append(key)
        return True

    def _tick_one(self, tr: Tracked, now: float) -> list[str]:
        say: list[str] = []
        leg = tr.legobj()
        if leg is None:
            if now - tr.last_fa > FA_WAITING_EVERY_S:
                tr.last_fa = now
                if self._fa(tr, "waiting", now) and tr.legobj() is not None:
                    lg = tr.legobj()
                    if lg.dest in self.home and self._once(tr, "listed"):
                        say.append(f"{tr.name()[:1].upper() + tr.name()[1:]} is listed now: "
                                   + self._confirm(tr, lg, now).removeprefix("Got it, "))
            if tr.day and date.fromisoformat(tr.day) < self._local(now).date() - timedelta(days=1):
                tr.finished = True
            return say

        det = _detector(tr, leg)
        reached = det.reached
        out_t = leg.best("out") or now
        before_fa = tr.legobj()

        # FlightAware at its moments.
        if out_t - now > 6 * 3600 and now - tr.last_fa > FA_WAITING_EVERY_S:
            self._fa(tr, f"daily-{self._local(now).date()}", now)
        if 0 < out_t - now <= 3 * 3600 and "t-3h" not in tr.fa_done and self._fa(tr, "t-3h", now):
            tr.fa_done.append("t-3h")
        if 0 < out_t - now <= 45 * 60 and "t-45" not in tr.fa_done and self._fa(tr, "t-45", now):
            tr.fa_done.append("t-45")
        if "took_off" not in reached and now > out_t + 30 * 60 and now - tr.last_fa > FA_STUCK_EVERY_S:
            self._fa(tr, f"stuck-{int(now // FA_STUCK_EVERY_S)}", now)
        # Touchdown unseen (no receiver near the field): ask FlightAware every
        # 15 min once the landing is overdue.
        if "took_off" in reached and "landed" not in reached:
            eta = self.landing_eta(tr, now)
            if eta and now > eta + 8 * 60 and now - tr.last_fa > 15 * 60:
                self._fa(tr, f"overdue-{int(now // 900)}", now)
        for m in ("took_off", "descent"):
            if m in reached and m not in tr.fa_done and self._fa(tr, m, now):
                tr.fa_done.append(m)
        if "landed" in reached and "gate" not in tr.fa_done:
            ready = reached["landed"] + (tr.taxi_in_med or 8 * 60) + 300
            if now >= ready and self._fa(tr, "gate", now):
                tr.fa_done.append("gate")
        leg = tr.legobj()

        # FlightAware news: cancelled, diverted, a late departure, gate change.
        n = tr.name()
        n = n[:1].upper() + n[1:]
        if leg.cancelled and self._once(tr, "cancelled"):
            say.append(f"{n} from {self.airport(leg.origin, leg.origin_city)} has been cancelled.")
            tr.finished = True
            return say
        if leg.diverted and self._once(tr, "diverted"):
            say.append(f"{n} has been diverted. It won't be landing at "
                       f"{self.airport(leg.dest, leg.dest_city)} as planned.")
        if "took_off" not in reached and leg.out.get("estimated") and leg.out.get("scheduled"):
            late = round((leg.out["estimated"] - leg.out["scheduled"]) / 60)
            if late >= 15 and late - tr.delay_said_min >= 15 and out_t - now < 6 * 3600:
                tr.delay_said_min = late
                say.append(f"{n} is delayed about {late} minutes. It now leaves "
                           f"{self.clock(leg.best('out'), now)} and lands about "
                           f"{self.clock(leg.best('on'), now)}. {self._leave_words(tr, now)}".strip())
        if leg.dest_gate and before_fa and before_fa.dest_gate and leg.dest_gate != before_fa.dest_gate \
                and "took_off" in reached and tr.gate_said != leg.dest_gate:
            tr.gate_said = leg.dest_gate
            say.append(f"{n} now arrives at gate {leg.dest_gate}.")

        # Live position.
        active = now >= out_t - 10 * 60 and "at_gate" not in reached
        if active and now >= tr.next_adsb:
            s, _raw = self.adsb.lookup(callsign=leg.atc_ident or tr.ident, hexid=tr.hexid)
            if s is None and tr.hexid:
                s, _raw = self.adsb.lookup(callsign=leg.atc_ident or tr.ident)
            hits = []
            if s is None:
                hits = det.lost(now)
                tr.next_adsb = now + ADSB_GROUND_S
            else:
                tr.hexid = tr.hexid or s.hex
                tr.last_sample = asdict(s)
                hits = det.step(s)
                near = (not s.on_ground and s.lat is not None and leg.dest_coord
                        and (F.dist_nm((s.lat, s.lon), leg.dest_coord) < NEAR_NM or (s.alt or 0) < NEAR_ALT)
                        and "took_off" in det.reached)
                tr.next_adsb = now + (ADSB_NEAR_S if near else ADSB_CRUISE_S if not s.on_ground
                                      else ADSB_GROUND_S)
            for m in hits:
                if self._once(tr, m):
                    say.append(self.milestone_line(tr, m, now))
        # FlightAware's actuals fill what the receivers missed.
        for m, src in (("took_off", leg.off), ("landed", leg.on), ("at_gate", leg.inn)):
            if src.get("actual") and m not in det.reached:
                det._hit(m, src["actual"], [])
                if self._once(tr, m) and now - src["actual"] < 20 * 60:
                    say.append(self.milestone_line(tr, m, now))
        tr.det = asdict(det)

        # Pickup alerts.
        if leg.dest in self.home and "at_gate" not in det.reached:
            soon = (leg.best("on") or now) - now < 4 * 3600
            if soon:
                leave = self.leave_time(tr, now)
                if leave is not None:
                    tr.leave_by = leave
                    to = self.airport(leg.dest, leg.dest_city)
                    if now >= leave - LEAVE_HEADS_UP_S and now < leave and self._once(tr, "leave-15"):
                        say.append(f"Leave in about {max(1, round((leave - now) / 60))} minutes for {to} "
                                   f"{self._who_pickup(tr)}. {n} lands about "
                                   f"{self.clock(self.landing_eta(tr, now), now)}.")
                    if ("leave-now" in tr.said and "landed" not in det.reached
                            and leave - now >= 10 * 60 and self._once(tr, "leave-later")):
                        # Said "leave now", then it slipped: say so once.
                        say.append(f"Update: {n} is running later. Leave about {self.clock(leave, now)} "
                                   "instead.")
                    if now >= leave and self._once(tr, "leave-now"):
                        drive = f" The drive's about {round(tr.drive_s / 60)} minutes." if tr.drive_s else ""
                        say.append(f"Time to leave for {to} now {self._who_pickup(tr)}.{drive}")
                        tr.said.append("leave-15")

        # Done: parked, or long past the expected gate-in with no news.
        if "at_gate" in det.reached or now > (leg.best("inn") or out_t + 6 * 3600) + GIVE_UP_AFTER_S:
            if "final" not in tr.fa_done and self._fa(tr, "final", now):
                tr.fa_done.append("final")
            tr.finished = True
        return [s for s in say if s]


_tracker: Tracker | None = None
_tracker_lock = threading.Lock()


def get() -> Tracker:
    """The one tracker (pipeline and the watch thread share it)."""
    global _tracker
    from . import settings
    with _tracker_lock:
        if _tracker is None:
            _tracker = Tracker(settings.FLIGHTS_PATH, settings.WEATHER_HOME_TZ,
                               settings.FLIGHTS_HOME_AIRPORTS)
        return _tracker


def has_active() -> bool:
    """Any flight being tracked (status questions only route when there is)."""
    from . import settings
    if not settings.FLIGHTS_ENABLED:
        return False
    if _tracker is not None:
        return bool(_tracker.active())
    try:
        return any(not f.get("finished") for f in json.loads(settings.FLIGHTS_PATH.read_text()))
    except (OSError, ValueError):
        return False
