#!/usr/bin/env python3
"""Flight tracker: FlightAware page parsing and the milestone detector."""

import json
import sys
from pathlib import Path

import _isolated  # noqa: F401
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from antigua_core import flights as F

DEN = (39.8617, -104.6732)
GEG = (47.619, -117.5352)


def _fa_page():
    """A FlightAware page shaped like the real one (trackpollBootstrap JSON),
    with ten days of history: taxi-out 12..30 min, taxi-in 6..8 min."""
    def ap(iata, coord, gate=None):
        return {"iata": iata, "icao": "K" + iata, "coord": [coord[1], coord[0]], "gate": gate,
                "terminal": None, "TZ": ":America/Denver"}

    def leg(day, status="arrived"):
        out = 1796000000 + day * 86400
        return {"flightId": f"UAL1234-{out}-airline-1p", "ident": "UAL1234", "iataIdent": "UA1234",
                "origin": ap("GEG", GEG, "B1"), "destination": ap("DEN", DEN, "B48"),
                "aircraft": {"type": "B39M"}, "flightStatus": status,
                "gateDepartureTimes": {"scheduled": out, "actual": out},
                "takeoffTimes": {"actual": out + (12 + 2 * day) * 60},
                "landingTimes": {"actual": out + 7200},
                "gateArrivalTimes": {"scheduled": out + 7500, "actual": out + 7200 + (6 + day % 3) * 60}}

    main = leg(9)
    main["atcIdent"] = "UAL1234"
    main["activityLog"] = {"flights": [leg(d) for d in range(10)]}
    return ("<script>var trackpollBootstrap = "
            + json.dumps({"flights": {main["flightId"]: main}}) + ";</script>")


def test_parse_page_leg_and_history():
    leg, legs, hist = F.parse_page(_fa_page())
    assert (leg.origin, leg.dest, leg.ident, leg.iata_ident) == ("GEG", "DEN", "UAL1234", "UA1234")
    assert leg.dest_coord == DEN and leg.aircraft == "B39M"
    assert leg.status == "arrived" and leg.dest_gate == "B48"
    assert leg.best("inn") == leg.inn["actual"]
    assert len(legs) >= 10
    assert 6 * 60 <= hist.taxi_in_med <= 8 * 60
    assert 15 * 60 <= hist.taxi_out_med <= 30 * 60


def test_parse_page_without_bootstrap():
    assert F.parse_page("<html>nothing</html>") is None


def _s(t, alt, gs, rate=0, pos=GEG, ground=False):
    return F.Sample(t=t, on_ground=ground, alt=None if ground else alt, gs=gs, rate=rate,
                    lat=pos[0], lon=pos[1])


def _lerp(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


def test_detector_full_flight():
    d = F.Detector(origin=GEG, dest=DEN, dest_elev=5400)
    got = []
    t = 0
    for gs in (0, 2, 12, 15):                       # parked, pushback, taxi
        got += d.step(_s(t := t + 60, None, gs, ground=True))
    for alt in (3000, 12000, 25000, 33000):          # climb
        got += d.step(_s(t := t + 60, alt, 300, 2500))
    for i in range(8):                               # level at 35,000 for 8 min
        got += d.step(_s(t := t + 60, 35000, 450, 0, _lerp(GEG, DEN, 0.1 + i * 0.05)))
    for i, alt in enumerate((31000, 27000, 22000, 17000, 12000)):   # top of descent
        got += d.step(_s(t := t + 60, alt, 400, -2000, _lerp(GEG, DEN, 0.6 + i * 0.07)))
    got += d.step(_s(t := t + 60, 9000, 180, -800, _lerp(GEG, DEN, 0.98)))   # near DEN, low
    for gs in (120, 30, 10, 0, 0, 0):                # rollout, taxi in, parked
        got += d.step(_s(t := t + 60, None, gs, pos=DEN, ground=True))
    assert got == ["taxiing", "took_off", "cruise", "descent", "approach", "landed", "at_gate"]


def test_detector_pushback_is_not_taxi():
    d = F.Detector(origin=GEG, dest=DEN)
    assert d.step(_s(1, None, 2, ground=True)) == []


def test_detector_gate_by_signal_loss():
    d = F.Detector(origin=GEG, dest=DEN)
    d.step(_s(1, 9000, 200, -900, _lerp(GEG, DEN, 0.99)))
    assert d.step(_s(60, None, 40, pos=DEN, ground=True)) == ["landed"]
    assert d.lost(60 + F.GATE_LOST_S - 1) == []
    assert d.lost(60 + F.GATE_LOST_S) == ["at_gate"]


def test_detector_joined_mid_flight_backfills_takeoff():
    d = F.Detector(origin=GEG, dest=DEN)
    got = d.step(_s(1, 35000, 450, 0, _lerp(GEG, DEN, 0.5)))
    assert got == ["took_off"]


def test_parse_ac_ground_and_air():
    s = F.parse_ac({"alt_baro": "ground", "gs": 10.8, "flight": "SKW522A ", "seen_pos": 0.5, "hex": "abc"}, 100)
    assert s.on_ground and s.alt is None and s.callsign == "SKW522A" and s.t == 99.5
    s = F.parse_ac({"alt_baro": 6875, "gs": 166, "baro_rate": -640, "lat": 1, "lon": 2}, 100)
    assert not s.on_ground and s.alt == 6875 and s.rate == -640


def test_same_leg_ignores_active_suffix():
    assert F.same_leg("UAL588-1796110380-airline-628p:0", "UAL588-1796110380-airline-628p")
    assert not F.same_leg("UAL588-1796110380-airline-628p", "UAL588-1796195076-airline-1p")


class _Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b = code, body

    def raise_for_status(self):
        pass

    def json(self):
        return self._b


class _Sess:
    def __init__(self, answers):
        self.headers, self.answers, self.urls = {}, answers, []

    def get(self, url, timeout=None):
        self.urls.append(url)
        return self.answers.pop(0)


def test_adsb_429_falls_over_and_rests():
    ac = {"flight": "UAL475  ", "alt_baro": 3000, "gs": 160, "hex": "a1"}
    sess = _Sess([_Resp(429), _Resp(200, {"ac": [ac], "now": 1000}),
                  _Resp(200, {"ac": [ac], "now": 1060})])
    a = F.ADSB(session=sess)
    assert a.lookup(callsign="UAL475")[0].alt == 3000 and a.last_source == "adsb.fi"
    a.lookup(callsign="UAL475")                       # adsb.lol still resting
    assert "adsb.fi" in sess.urls[-1]


def test_adsb_hex_must_keep_callsign():
    """The airframe flew on as UAL685 after landing as UAL588."""
    sess = _Sess([_Resp(200, {"ac": [{"flight": "UAL685 ", "alt_baro": 36000, "hex": "a1"}], "now": 1})])
    assert F.ADSB(session=sess).lookup(callsign="UAL588", hexid="a1") == (None, None)


# ── voice parsing ──

def test_parse_track_and_status():
    from datetime import date
    from antigua_core.intents.flights import bags_answer, bags_change, parse_flight_request as p
    fri = date(2026, 12, 4)
    r = p("track my mom's flight, Southwest 2210 tomorrow", fri)
    assert (r.kind, r.ident, r.spoken, r.day, r.who) == ("track", "SWA2210", "Southwest 2210",
                                                          date(2026, 12, 5), "your mom")
    r = p("follow flight UA 1234 on December 12th", fri)
    assert (r.ident, r.day) == ("UAL1234", date(2026, 12, 12))
    assert p("track united flight 5354 next friday", fri).day == date(2026, 12, 11)
    assert p("when does Alex's flight land", fri).aspect == "land"
    assert p("when should I leave for the airport", fri).aspect == "leave"
    assert p("what flights are you tracking", fri).kind == "list"
    assert p("stop tracking United 1234", fri).kind == "stop"
    assert p("how long is the flight to denver", fri) is None
    assert p("turn on the tree at 5", fri) is None
    assert p("meet me at 5 as 12 people come", fri) is None     # lower-case "as 12" isn't Alaska
    assert bags_answer("no just carry-ons") is False and bags_answer("yeah one bag") is True
    assert bags_answer("not sure") is None
    assert bags_change("they're only bringing carry ons") is False


# ── the tracker, on fake feeds ──

class _FakeFA:
    def __init__(self, leg):
        self.leg, self.fetches = leg, 0

    def fetch(self, ident, wait=True, min_gap=None):
        self.fetches += 1
        return self.leg, [self.leg], F.History(taxi_in_s=[480])


class _FakeADSB:
    def __init__(self):
        self.sample = None

    def lookup(self, callsign="", hexid=""):
        return (self.sample, {}) if self.sample else (None, None)


def _tracker(tmp, t0):
    from antigua_core import flight_watch as W
    leg = F.Leg(flight_id="UAL1-1-airline-1p", ident="UAL1", iata_ident="UA1", atc_ident="UAL1",
                origin="GEG", dest="DEN", origin_city="Spokane", dest_city="Denver",
                origin_coord=GEG, dest_coord=DEN, aircraft="B39M", dest_gate="B48",
                out={"scheduled": t0 + 3600}, off={"scheduled": t0 + 4500},
                on={"scheduled": t0 + 4500 + 7200}, inn={"scheduled": t0 + 4500 + 7800})
    fa, ad = _FakeFA(leg), _FakeADSB()
    tr = W.Tracker(Path(tmp) / "flights.json", "America/Chicago", home_airports=("DEN",), fa=fa, adsb=ad)
    tr.drive_fn = lambda lat, lon: 40 * 60
    return tr, fa, ad


def test_tracker_add_speaks_milestones_and_leave_alerts():
    import tempfile
    t0 = 1796300000.0
    with tempfile.TemporaryDirectory() as tmp:
        tr, fa, ad = _tracker(tmp, t0)
        f, msg = tr.add("UAL1", "United 1", None, "Alex", now=t0)
        assert "United 1 from Spokane to Denver" in msg and tr.wants_bags(f)
        tr.set_bags(f, True)
        said = []
        t = t0
        ad.sample = F.Sample(t=0, on_ground=True, alt=None, gs=0, rate=None, lat=GEG[0], lon=GEG[1])
        while t < t0 + 4 * 3600:
            t += 20
            el = t - (t0 + 3600)          # since gate-out
            if el < 0:
                pos, alt, gs, rate, gnd = GEG, None, 0, None, True
            elif el < 900:
                pos, alt, gs, rate, gnd = GEG, None, 15, None, True
            elif el < 2100:
                pos, alt, gs, rate, gnd = _lerp(GEG, DEN, (el - 900) / 7200), 35000 * (el - 900) / 1200, 400, 2000, False
            elif el < 6600:
                pos, alt, gs, rate, gnd = _lerp(GEG, DEN, (el - 900) / 7200), 35000, 450, 0, False
            elif el < 8100:
                f_ = (el - 900) / 7200
                pos, alt, gs, rate, gnd = _lerp(GEG, DEN, min(f_, 0.999)), max(6000, 35000 - (el - 6600) * 20), 300, -1500, False
            else:
                pos, alt, gs, rate, gnd = DEN, None, 0 if el > 8400 else 20, None, True
            ad.sample = F.Sample(t=t, on_ground=gnd, alt=None if gnd else int(alt), gs=gs, rate=rate,
                                 lat=pos[0], lon=pos[1])
            said += tr.tick(t)
        text = " | ".join(said)
        for bit in ("is taxiing out in Spokane", "just took off from Spokane", "cruising altitude",
                    "started down toward Denver", "about to land", "landed at Denver",
                    "Leave in about", "Time to leave for Denver now to pick up Alex", "is at the gate B48"):
            assert bit in text, (bit, said)
        assert fa.fetches <= 10, fa.fetches
        assert not tr.active()


def test_tracker_late_departure_moves_eta():
    """FlightAware's estimate goes stale; a late takeoff we saw ourselves wins."""
    import tempfile
    t0 = 1796300000.0
    with tempfile.TemporaryDirectory() as tmp:
        tr, fa, ad = _tracker(tmp, t0)
        f, _ = tr.add("UAL1", "United 1", None, "", now=t0)
        det = F.Detector(origin=GEG, dest=DEN)
        det.reached = {"taxiing": t0 + 3600 + 2400, "took_off": t0 + 3600 + 3000}
        from dataclasses import asdict
        f.det = asdict(det)
        assert tr.landing_eta(f, t0 + 7000) == t0 + 3600 + 3000 + 7200


def test_tracker_far_ahead_waits_for_listing():
    import tempfile
    from datetime import date
    t0 = 1796300000.0
    with tempfile.TemporaryDirectory() as tmp:
        tr, fa, ad = _tracker(tmp, t0)
        f, msg = tr.add("UAL1", "United 1", date(2026, 12, 20), "", now=t0)
        assert f is not None and f.leg is None and "isn't listed yet" in msg
        assert "check each day" in msg


def test_approach_allowance_shrinks_near_the_field():
    from antigua_core import flight_watch as W
    assert W.approach_allowance(0, "IAH") == 0
    assert 10 * 60 < W.approach_allowance(60, "IAH") < 13 * 60
    assert W.approach_allowance(500, "HOU") < W.approach_allowance(500, "IAH")


def run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("All flight unit tests passed successfully!")


if __name__ == "__main__":
    run()
