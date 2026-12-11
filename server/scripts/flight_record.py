#!/usr/bin/env python3
"""Phase 0 of the flight tracker: record real flights for replay.

  pick:    flight_record.py pick UAL1720 SWA1650 ...
           one FlightAware fetch each (2 min apart); prints today's legs into
           IAH/HOU with times, ATC callsign, aircraft.
  auto:    flight_record.py auto
           finds one flight per route below leaving in the next 30 min–5 h
           (findflight page + ident pages, all through the 2-min clock) and
           records them; for an unattended run (systemd-run timer).
  record:  flight_record.py record <flight_id> [<flight_id> ...]
           adsb.lol every 30 s from 20 min before gate-out until parked, and
           FlightAware only at the plan's moments: T−45 min, after takeoff,
           at top of descent, landing + taxi-in median + 5 min, and a final
           ground-truth fetch an hour after landing (plus every 20 min if the
           flight hasn't moved 30 min after its scheduled gate-out).

Recordings: data/flight_recordings/<flight_id>.jsonl — one line per event:
{"kind": "leg"|"fa"|"adsb"|"miss"|"milestone", "t": epoch, ...}.
30 s is finer than the tracker will poll, so replays can test coarser cadences.
"""

import json
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antigua_core import flights as F  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "data" / "flight_recordings"
HOME = {"IAH", "HOU"}
CT = ZoneInfo("America/Chicago")
ADSB_EVERY = 60   # per flight; 30 s for 3 flights got adsb.lol 429s


def hm(t):
    return datetime.fromtimestamp(t, CT).strftime("%a %H:%M") if t else "—"


def pick(idents):
    fa = F.FlightAware()
    now = time.time()
    for ident in idents:
        res = fa.fetch(ident=ident)
        if not res:
            print(ident, "no page")
            continue
        main, legs, hist = res
        for lg in legs or [main]:
            so = lg.out.get("scheduled") or 0
            if lg.dest in HOME and now - 3 * 3600 < so < now + 10 * 3600:
                print(f"{lg.flight_id}  {lg.ident} atc={main.atc_ident if lg.flight_id == main.flight_id else '?'} "
                      f"{lg.origin}->{lg.dest} {lg.aircraft} out {hm(so)} in {hm(lg.inn.get('scheduled'))} "
                      f"status={lg.status!r} taxi_in_med={hist.taxi_in_med} taxi_out_med={hist.taxi_out_med}",
                      flush=True)


# (origin, dest, ident prefixes wanted): mainline into Bush, Southwest into
# Hobby, a regional into Bush (callsign ≠ ticket number).
AUTO_ROUTES = (("KDEN", "KIAH", ("UAL",)),
               ("KDEN", "KHOU", ("SWA",)),
               ("KAUS", "KIAH", ("SKW", "ASH", "GJS", "RPA", "ENY")),
               ("KMSY", "KIAH", ("SKW", "ASH", "GJS", "RPA", "ENY")))
AUTO_MAX_PAGES = 6     # ident pages tried per route (the list is not in departure order)


def auto():
    OUT.mkdir(parents=True, exist_ok=True)
    fa, adsb = F.FlightAware(), F.ADSB()
    now = time.time()
    recs, have_regional = [], False
    for o, d, prefixes in AUTO_ROUTES:
        regional = prefixes[0] != "UAL" and prefixes[0] != "SWA"
        if regional and have_regional:
            continue
        idents = [i for i in fa.route_idents(o, d) if i.startswith(prefixes)]
        print(f"{hm(time.time())} {o}->{d}: {len(idents)} candidates", flush=True)
        for ident in idents[:AUTO_MAX_PAGES]:
            res = fa.fetch(ident)
            if not res:
                continue
            main, legs, hist = res
            for lg in [main, *legs]:
                so = lg.out.get("scheduled") or 0
                if lg.dest_icao == d and now + 1800 < so < now + 5 * 3600 and not lg.cancelled:
                    if lg.flight_id != main.flight_id:
                        lg.atc_ident = lg.atc_ident or ident
                    r = Rec(lg.flight_id, fa, adsb)
                    r.leg, r.hist = lg, hist
                    r.det = F.Detector(origin=lg.origin_coord, dest=lg.dest_coord)
                    r.done_fa.add("start")
                    r.log("leg", leg=asdict(lg))
                    r.log("fa", why="start", leg=asdict(lg),
                          taxi_in_med=hist.taxi_in_med, taxi_out_med=hist.taxi_out_med)
                    recs.append(r)
                    have_regional |= regional
                    print(f"  picked {lg.flight_id} {lg.origin}->{lg.dest} {lg.aircraft} "
                          f"out {hm(so)} atc={lg.atc_ident}", flush=True)
                    break
            else:
                continue
            break
    print(f"FlightAware fetches for picking: {fa.fetches}", flush=True)
    if recs:
        _run(recs)


class Rec:
    def __init__(self, fid, fa, adsb):
        self.fid, self.fa, self.adsb = fid, fa, adsb
        self.path = OUT / (fid.replace("/", "_").replace(":", "_") + ".jsonl")
        self.leg = None
        self.hist = None
        self.det = None
        self.done_fa = set()
        self.tried = {}
        self.last_stuck_fa = 0.0
        self.landed_t = None
        self.finished = False
        self.hexid = None

    def log(self, kind, **kw):
        with open(self.path, "a") as f:
            f.write(json.dumps({"kind": kind, "t": time.time(), **kw}) + "\n")

    def fa_fetch(self, why) -> bool:
        res = self.fa.fetch_leg(self.fid, wait=False)
        if not res:
            return False
        leg, hist = res
        self.leg = leg
        self.hist = self.hist or hist
        self.hexid = leg.hexid or self.hexid
        self.log("fa", why=why, leg=asdict(leg),
                 taxi_in_med=hist.taxi_in_med, taxi_out_med=hist.taxi_out_med)
        print(f"{hm(time.time())} {leg.ident} FA[{why}] status={leg.status} "
              f"off={hm(leg.best('off'))} on={hm(leg.best('on'))} in={hm(leg.best('inn'))} gate={leg.dest_gate}",
              flush=True)
        if self.det is None:
            self.det = F.Detector(origin=leg.origin_coord, dest=leg.dest_coord)
        return True

    def tick(self):
        now = time.time()
        if self.leg is None:
            if "start" not in self.done_fa and self.fa_fetch("start"):
                self.done_fa.add("start")
                self.log("leg", leg=asdict(self.leg))
            return
        lg = self.leg
        so = lg.out.get("scheduled") or now
        r = self.det.reached

        def once(name, cond):
            # One try per moment, then at most one retry every 10 min: a page
            # that doesn't have the leg must not turn into a fetch per tick.
            if cond and name not in self.done_fa and now - self.tried.get(name, 0) > 600:
                self.tried[name] = now
                if self.fa_fetch(name):
                    self.done_fa.add(name)

        once("t-45", now >= so - 45 * 60 and not r)
        once("takeoff", "took_off" in r)
        once("descent", "descent" in r)
        if self.landed_t:
            tin = self.hist.taxi_in_med if self.hist and self.hist.taxi_in_med else 8 * 60
            once("gate", now >= self.landed_t + tin + 300)
            once("final", now >= self.landed_t + 3600)
        # Touchdown can go unseen (no receiver near the field, or rate
        # limits): the ground truth still comes 90 min after the expected gate-in.
        once("final", now >= (lg.best("inn") or so) + 90 * 60)
        if "final" in self.done_fa:
            self.finished = True
            print(f"{lg.ident} done", flush=True)
            return
        if (not r.get("took_off") and now > so + 30 * 60 and now - self.last_stuck_fa > 20 * 60
                and now - self.tried.get("stuck", 0) > 20 * 60
                and not lg.cancelled):
            self.tried["stuck"] = now
            if self.fa_fetch("stuck"):
                self.last_stuck_fa = now
        if lg.cancelled or now > (lg.inn.get("scheduled") or so) + 8 * 3600:
            self.log("end", why="cancelled" if lg.cancelled else "timeout")
            self.finished = True
            return

        if now < so - 20 * 60 or "at_gate" in r:
            return
        s, raw = self.adsb.lookup(callsign=lg.atc_ident, hexid=self.hexid or "")
        if s is None and self.hexid and lg.atc_ident:
            s, raw = self.adsb.lookup(callsign=lg.atc_ident)
        if s is None:
            self.log("miss", limited=self.adsb.limited)
            hits = self.det.lost(now)
        else:
            self.hexid = self.hexid or s.hex
            self.log("adsb", s=asdict(s), raw=raw, src=self.adsb.last_source)
            hits = self.det.step(s)
        for m in hits:
            if m == "landed":
                self.landed_t = now
            self.log("milestone", m=m, at=self.det.reached[m],
                     fa_on=lg.best("on"), fa_in=lg.best("inn"))
            print(f"{hm(now)} {lg.ident} ** {m}  (FA landing {hm(lg.best('on'))})", flush=True)


def record(fids):
    OUT.mkdir(parents=True, exist_ok=True)
    fa, adsb = F.FlightAware(), F.ADSB()
    _run([Rec(f, fa, adsb) for f in fids])


def _run(recs):
    while not all(r.finished for r in recs):
        t0 = time.time()
        for r in recs:
            if not r.finished:
                try:
                    r.tick()
                except Exception as e:  # keep recording the others
                    print(f"{r.fid} tick failed: {e!r}", flush=True)
        time.sleep(max(1, ADSB_EVERY - (time.time() - t0)))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "auto":
        auto()
    else:
        {"pick": pick, "record": record}[cmd](sys.argv[2:])
