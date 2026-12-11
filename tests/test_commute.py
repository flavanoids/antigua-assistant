#!/usr/bin/env python3
"""Commute skill: parsing, picking the right store, "which one?", TranStar
route matching, and the spoken replies. No network: Photon, the router and
TranStar are fakes fed from canned data.

Run: python3 tests/test_commute.py   (also works under pytest)
"""

import importlib.util
import logging
import os
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
_ = _isolated
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import settings

_tmp = Path(tempfile.mkdtemp())
PLACES = _tmp / "places.yaml"
PLACES.write_text("""
home: {lat: 39.83, lon: -105.47}
favorites:
  - name: Mom's house
    aliases: [mom, mom and dad's]
    lat: 39.81234
    lon: -105.41678
  - name: work
    aliases: [the office]
    lat: 39.76
    lon: -105.37
""")
os.chmod(PLACES, 0o600)
settings.configure({"commute": {"places_file": str(PLACES)}, "search": {"home_city": "Houston"}})

from antigua_core import commute as C
from antigua_core import transtar as T
from antigua_core.intents.commute import parse_commute_request as parse
from antigua_core.tts_text import clean_for_tts

FAILS = []


def check(name, got, want):
    if got != want:
        FAILS.append(f"{name}: got {got!r}, want {want!r}")


# ── Parsing ──────────────────────────────────────────────────────────────────

PARSE = {
    "How long to get to Lowe's on Elm": ("Lowe's on Elm", "eta"),
    "how long to drive to HEB Oak Hill": ("HEB Oak Hill", "eta"),
    "How long to Mel's Diner?": ("Mel's Diner", "eta"),
    "how long does it take to get to mom's house": ("mom's house", "eta"),
    "how long will it take me to get over to the Galleria right now": ("the Galleria", "eta"),
    "how long of a drive is it to Galveston": ("Galveston", "eta"),
    "how long is the drive to work": ("work", "eta"),
    "what's my ETA to the office": ("the office", "eta"),
    "what's the drive time to Costco": ("Costco", "eta"),
    "how far is Mel's Diner from here": ("Mel's Diner", "distance"),
    "how far away is mom's": ("mom's", "distance"),
    "how far is it to Austin": ("Austin", "distance"),
    "how's traffic to work": ("work", "traffic"),
    "what's the traffic like on the way to the airport": ("the airport", "traffic"),
    "is there any traffic getting to H-E-B": ("H-E-B", "traffic"),
    "What's traffic look like going to Westgate Mall": ("Westgate Mall", "traffic"),
    "Is traffic bad heading the The Galleria right now?": ("the Galleria", "traffic"),
    "is it bad going to the Galleria": ("the Galleria", "traffic"),
    "How long to The POST": ("The POST", "eta"),
    "Which Lowe's is closest?": ("Lowe's", "nearest"),
    "where is the nearest gas station": ("gas station", "nearest"),
    "what is the closest Lowe's to me": ("Lowe's", "nearest"),
    "closest Home Depot": ("Home Depot", "nearest"),
    "If I leave now for Micro Center, will I make it before they close?": ("Micro Center", "closing_check"),
    "will I make it to Costco before they close": ("Costco", "closing_check"),
    "can I get to Target before they close": ("Target", "closing_check"),
    "how's traffic to downtown compared to normal": ("downtown", "comparison"),
    "is traffic to work worse than normal": ("work", "comparison"),
    "send directions to my phone": ("", "send_directions"),
    "send this to my phone": ("", "send_directions"),
    "send directions to Lowe's to my phone": ("Lowe's", "send_directions"),
    "beam the route to Micro Center to localsend": ("Micro Center", "send_directions"),
}
NOT_TRIPS = [
    "how long to boil an egg", "how long to bake chicken thighs", "how long to cook rice",
    "how long is left on the pasta timer", "how long until my gym alarm",
    "how long till christmas", "how far is the moon", "how long to get rid of a cold",
    "how far is it from Houston to Dallas", "how long would it take to walk to the park",
    "how long to charge my phone", "what's the weather", "how long on the second one",
]

PARSE.update({
    "how's traffic": ("", "area"),
    "how bad is traffic right now": ("", "area"),
    "is there traffic on I-10 right now": ("I-10", "area"),
    "any wrecks on 610": ("610", "area"),
    "how's the traffic on 290 this morning": ("290", "area"),
    "what's traffic looking like": ("", "area"),
    "is traffic bad on 290": ("290", "area"),
})
for q, want in PARSE.items():
    r = parse(q)
    check(f"parse {q!r}", (r.dest, r.kind) if r else None, want)
for q in NOT_TRIPS:
    check(f"not a trip {q!r}", parse(q), None)


# ── Picking the place ────────────────────────────────────────────────────────

def P(name, lat, lon, street="", district="", value="", key="shop", city="Houston"):
    return C.Place(name, lat, lon, kind="poi" if key != "place" else "place", street=street,
                   district=district, city=city, osm_value=value)


DINER = [P("Mel's Diner", 39.7619, -105.3925, "Midtown Boulevard", "Midtown", "restaurant"),
        P("Mel's Diner", 39.7840, -105.5600, "West Sam Houston Parkway North", "Downtown", "restaurant"),
        P("Mel's Diner", 40.1600, -105.4600, "Lake Front Circle", "Town Center", "restaurant")]
LOWES = [P("Lowe's", 39.8103, -105.4279, "North Loop Road", "Riverside"),
         P("Lowe's", 39.7820, -105.5300, "West Freeway", "Westgate"),
         P("Lowe's", 39.6900, -105.4700, "Beechnut Street", "Braeswood")]
HEB = [P("H-E-B", 39.8090, -105.4100, "Elm Street", "Riverside", "supermarket"),
       P("H-E-B", 39.7840, -105.5310, "West Freeway", "Westgate", "supermarket"),
       P("H-E-B", 39.8150, -105.5150, "Kempwood Drive", "Spring Branch North", "supermarket"),
       P("H-E-B Fuel", 39.7855, -105.5323, "Oak Hill Road", "Westgate", "fuel", "amenity"),
       P("H-E-B Pharmacy", 39.8090, -105.4100, "Elm Street", "Riverside", "pharmacy", "amenity")]
STREETS = {"elm": [P("Elm Boulevard", 39.8064, -105.4293, key="highway"),
                    P("Elm Boulevard", 39.8279, -105.4296, key="highway")]}
def L(name, lat, lon, value, street="", district="", key="amenity"):
    p = P(name, lat, lon, street, district, value, key)
    if key == "place":
        p.kind = "place"
    return p


MORE = {
    "post": [L("The Post", 39.79, -105.36, "biergarten", "North Main Street", "Riverside")],
    "posthouston": [L("POST Houston", 39.766, -105.364, "arts_centre", "Franklin Street", "Downtown")],
    "hobbyairport": [L("Red Carpet Inn Hobby Airport", 39.70, -105.35, "motel", "Brays Bayou Greenway"),
                     L("William P. Hobby Airport", 39.65, -105.28, "aerodrome", "Monroe Road")],
    "hobbyairporthouston": [],
    "minutemaidpark": [L("Daikin Park", 39.757, -105.355, "stadium", "Crawford Street", "Downtown")],
    "minutemaidparkhouston": [],
    "medicalcenter": [L("Medical Center RV Resort", 39.69, -105.40, "caravan_site"),
                      L("Courtyard Houston Medical Center", 39.70, -105.40, "hotel", "Main Street")],
    "medicalcenterhouston": [L("Texas Medical Center", 39.707, -105.398, "quarter", key="place")],
    "galleria": [], "galleriahouston": [L("The Galleria", 39.738, -105.464, "mall", "Westheimer Road", "Uptown"),
                                        L("The Houston Galleria", 39.7381, -105.4632, "mall", "Westheimer Road")],
    "cheesecakefactory": [L("The Cheesecake Factory", 39.74, -105.46, "restaurant", "Westheimer Road", "Uptown"),
                          L("The Cheesecake Factory", 39.78, -105.54, "restaurant", "Westgate Way")],
}


for lst in STREETS.values():
    for s in lst:
        s.kind = "other"


class FakePhoton:
    def __init__(self):
        self.queries = []

    def search(self, q, near, *, local=True, limit=15):
        self.queries.append(q)
        n = C._norm(q)
        if n == "melsdiner":
            return DINER
        if n == "lowes":
            return LOWES
        if n == "heb":
            return HEB
        if n == "heboakhill":
            return [HEB[3]]
        if n == "galveston":
            return [P("Galveston", 39.30, -104.80, key="place")] if not local else [
                P("Galveston Bay/Harbor", 39.70, -105.30, value="harbour")]
        return MORE.get(n, []) if n in MORE else STREETS.get(n, [])

    def geocode(self, address, near=None):
        return None


places = C.Places(PLACES)
resolver = C.Resolver(FakePhoton(), places)


def resolved(dest):
    status, val = resolver.resolve(dest)
    if status == "found":
        return status, val.label
    if status == "ask":
        return status, [p.street for p in val[1]]
    return status, val


check("diner asks", resolved("Mel's Diner"),
      ("ask", ["West Sam Houston Parkway North", "Midtown Boulevard"]))
check("diner in Midtown", resolved("Mel's Diner in Midtown"),
      ("found", "the Mel's Diner on Midtown Boulevard"))
check("diner Midtown (no 'in')", resolved("Mel's Diner Midtown"),
      ("found", "the Mel's Diner on Midtown Boulevard"))
check("Lowe's nearest", resolved("Lowe's"), ("found", "the Lowe's on North Loop Road in Riverside"))
check("Lowe's on Elm", resolved("Lowe's on Elm"), ("found", "the Lowe's on North Loop Road in Riverside"))
check("HEB Oak Hill", resolved("HEB Oak Hill"), ("found", "the H-E-B on West Freeway in Westgate"))
check("H-E-B on Kempwood", resolved("the H-E-B on Kempwood"),
      ("found", "the H-E-B on Kempwood Drive in Spring Branch North"))
check("favorite", resolved("my mom's house"), ("found", "Mom's house"))
check("favorite alias", resolved("mom and dad's"), ("found", "Mom's house"))
check("favorite bare", resolved("Mom"), ("found", "Mom's house"))
check("work alias", resolved("the office"), ("found", "work"))
check("home", resolved("home"), ("home", None))
check("city", resolved("Galveston"), ("found", "Galveston"))
check("nothing", resolved("Zzyzx Bakery"), ("none", None))
check("same name, different places: ask", resolved("The POST"), ("ask", ["North Main Street", "Franklin Street"]))
check("airport by its short name", resolved("Hobby Airport"), ("found", "William P. Hobby Airport"))
check("renamed landmark", resolved("Minute Maid Park"), ("found", "Daikin Park"))
check("district over RV resort", resolved("the medical center"), ("found", "Texas Medical Center"))
check("one mall, two names", resolved("the Galleria"), ("found", "the Galleria"))
check("town over a harbor", resolved("Galveston"), ("found", "Galveston"))
check("The-names", resolved("the Cheesecake Factory"), ("ask", ["Westgate Way", "Westheimer Road"]))
_, (_, cf) = resolver.resolve("the Cheesecake Factory")
check("The-names ask", C.ask_text("The Cheesecake Factory", cf).split(":")[0],
      "There are two Cheesecake Factories near you")
check("The-names label", cf[1].label, "the Cheesecake Factory on Westheimer Road in Uptown")
_, (_, post) = resolver.resolve("The POST")
check("different-names ask", C.ask_text(None, post),
      "Do you mean The Post on North Main Street in Riverside or POST Houston on Franklin Street in Downtown?")
check("answer by kind", C.pick_answer("the biergarten", post, resolver.aliases), 0)
check("answer by name", C.pick_answer("POST Houston", post, resolver.aliases), 1)
status, tgt = resolver.resolve("Lowe's on Beechnut")
check("qualifier hit", tgt.label, "the Lowe's on Beechnut Street in Braeswood")
status, tgt = resolver.resolve("Lowe's on Zzyzx")
check("qualifier miss: closest + note", (tgt.label, tgt.note),
      ("the Lowe's on North Loop Road in Riverside",
       "I couldn't find a Lowe's on Zzyzx, so here's the closest one."))
check("Lowe's on Elm resolves without asking Photon about Boulevard",
      any("boulevard" in q.lower() for q in resolver.photon.queries), False)

_, (_, diner_opts) = resolver.resolve("Mel's Diner")
A = resolver.aliases
for answer, want in {
    "the Midtown one": 1, "Midtown": 1, "the one by the beltway": 0,
    "the one near BW8 and I-10": 0, "Downtown": 0, "downtown": 0,
    "the closer one": 0, "the second one": 1, "never mind": "cancel",
    "the one on I-10": None, "what's the weather like tomorrow in Austin Texas please": None,
}.items():
    check(f"answer {answer!r}", C.pick_answer(answer, diner_opts, A), want)

check("ask text", C.ask_text("Mel's Diner", diner_opts),
      "There are two Mel's Diners near you: one on West Sam Houston Parkway North in Downtown, "
      "and one on Midtown Boulevard. Which one?")
_, (_, heb_opts) = resolver.resolve("H-E-B")
check("ask among close ones only", C.ask_text("H-E-B", heb_opts),
      "There are two H-E-Bs near you: one on Kempwood Drive in Spring Branch North, and one on "
      "Elm Street in Riverside. Which one?")
check("ask three", C.ask_text("H-E-B", HEB[:3]).startswith("There are a few H-E-Bs near you: on "), True)


# ── TranStar ─────────────────────────────────────────────────────────────────

# A route due east along lat 39.78 from -105.50 to -105.40 (~8.5 km). Coordinates
# throughout are Houston's shifted +10/-10 degrees, so no real place is in here.
ROUTE = [(39.78, -105.50 + i * 0.001) for i in range(101)]
FREEWAY_JS = """
SpeedSegments[0] = new SpeedSegment("39.7801 39.7801","-105.49 -105.45","0.004 0.004","0.001 0.001","EB",22,"8 minutes 0 seconds","2.40","ML","1","2","IH-45 North Eastbound from Airline to Crosstimbers","150.00","300");
SpeedSegments[1] = new SpeedSegment("39.7798 39.7798","-105.45 -105.49","0.004 0.004","0.001 0.001","WB",20,"9 minutes 0 seconds","2.40","ML","2","1","IH-45 North Westbound from Crosstimbers to Airline","80.00","400");
SpeedSegments[2] = new SpeedSegment("39.7801 39.7801","-105.45 -105.41","0.004 0.004","0.001 0.001","EB",-1,"Not Available","2.40","ML","2","3","IH-45 North Eastbound from Crosstimbers to TC Jester","-100.50","-218");
SpeedSegments[3] = new SpeedSegment("39.7801 39.7801","-105.45 -105.41","0.004 0.004","0.001 0.001","EB",50,"3 minutes 0 seconds","2.40","ML","9","8","IH-45 North Managed Lanes Eastbound from Crosstimbers to TC Jester","0","20");
SpeedSegments[4] = new SpeedSegment("39.90 39.90","-105.49 -105.45","0.004 0.004","0.001 0.001","EB",60,"2 minutes 0 seconds","2.40","ML","5","6","US-290 Eastbound far away","90.00","100");
"""
STREET_JS = ('btSegs[0]=new btSeg("39.78 39.78","-105.44 -105.42",".0023 .0023",".001 .001","EB","15","300",'
             '"Main from 5th to 9th","ML","10/2/2026 6:18:45 PM","1.2","#FF0000","n","50");'
             'btSegs[1]=new btSeg("39.78 39.78","-105.44 -105.42",".0023 .0023",".001 .001","EB","30","100",'
             '"Main from 5th to 9th (hist)","ML","10/2/2026 6:18:45 PM","1.2","#FF0000","y","50");')
segs = T.parse_freeway(FREEWAY_JS) + T.parse_streets(STREET_JS)
check("freeway parse skips N/A + managed lanes", [s.name for s in segs if s.kind == "freeway"],
      ["IH-45 North Eastbound from Airline to Crosstimbers", "IH-45 North Westbound from Crosstimbers to Airline",
       "US-290 Eastbound far away"])
check("street parse skips historical fill", len([s for s in segs if s.kind == "street"]), 1)
check("travel time", segs[0].travel_s, 480)
check("excess vs usual", round(segs[0].excess_s), 288)   # 480 s at 150% over usual -> 192 usual

incs = T.parse_incidents('{"incidents": ['
                         '{"id":"1","location":"IH-45 North Eastbound At Crosstimbers Rd","dir":"Eastbound",'
                         '"desc":"Accident","lanes":"Left Lane","status":"Verified","lat":"39.7802","lng":"-105.452"},'
                         '{"id":"2","location":"IH-45 North Westbound At Crosstimbers Rd","dir":"Westbound",'
                         '"desc":"Stall","lanes":"Right Shoulder","status":"Verified","lat":"39.7797","lng":"-105.452"},'
                         '{"id":"3","location":"IH-45 North Eastbound At Airline","dir":"Eastbound",'
                         '"desc":"Accident","lanes":"","status":"Cleared","lat":"39.78","lng":"-105.49"}]}')
check("cleared incidents dropped", len(incs), 2)
rt = T.match_route(ROUTE, segs, incs)
check("on-route segments", sorted(s.name for s, _ in rt.segments),
      ["IH-45 North Eastbound from Airline to Crosstimbers", "Main from 5th to 9th"])
check("incident direction", [i.location for i in rt.incidents], ["IH-45 North Eastbound At Crosstimbers Rd"])
check("spoken incident", T.spoken_incident(rt.incidents[0]),
      "an accident on I-45 North eastbound at Crosstimbers Road, blocking lanes")
check("spoken 610", T.spoken_road("IH-610 West Loop Southbound At N Post Oak Rd"),
      "the 610 West Loop Southbound at North Post Oak Road")

from datetime import datetime
hpd = T.parse_hpd('{"incidents": [{"location":"4759 W FUQUA ST @ 14699 BUXLEY ST","desc":"Major Accident",'
                  '"time":"Today at 6:13 PM","lat":"39.6","lng":"-105.4","display":"True"},'
                  '{"location":"1 MAIN ST","desc":"Minor Accident","time":"Today at 3:00 PM",'
                  '"lat":"39.6","lng":"-105.4","display":"True"}]}', now=datetime(2026, 10, 2, 18, 30))
check("hpd keeps recent only", len(hpd), 1)
check("hpd spoken", T.spoken_incident(hpd[0]), "a major accident on West Fuqua Street at Buxley Street")

const_inc = T.Incident("freeway", "IH-45 North Eastbound At Crosstimbers Rd", "Construction", "Right Lane", "Eastbound", 39.81, -105.42)
check("spoken construction", T.spoken_incident(const_inc),
      "construction with lane closures on I-45 North eastbound at Crosstimbers Road")
check("construction notable", C._notable(const_inc), True)


# ── Trips and replies ────────────────────────────────────────────────────────

def trip_for(source, seconds, usual=None, traffic=None, meters=9600):
    return C.combine(C.Route(seconds, meters, ROUTE, usual, source), traffic)


normal = trip_for("tomtom", 900, 880, T.RouteTraffic([], [], 0))
check("tomtom normal", C.phrase_trip(normal, "the Lowe's on North Loop Road", "eta"),
      "It's about 15 minutes to the Lowe's on North Loop Road. Traffic looks normal.")
slow = trip_for("tomtom", 1500, 1400, rt)    # TranStar covers the route: its excess wins
check("transtar trusted", round(slow.excess_s), round(rt.excess_s))
check("unusual phrasing", C.phrase_trip(slow, "work", "eta"),
      "It's about 25 minutes to work. That's about 6 minutes more than usual. Traffic's slow on "
      "I-45 North eastbound from Airline to Crosstimbers and there's an accident on I-45 North eastbound "
      "at Crosstimbers Road, blocking lanes.")
tt_only = trip_for("tomtom", 2400, 1500, T.RouteTraffic([], [], 0))
check("tomtom excess without transtar", round(tt_only.excess_s), 900)
check("traffic kind", C.phrase_trip(tt_only, "the airport", "traffic").split(". ")[0],
      "Traffic to the airport looks heavier than usual")
osrm = trip_for("osrm", 600, None, None)
check("osrm no traffic", C.phrase_trip(osrm, "Mom's house", "distance"),
      "Mom's house is about 6 miles away, about 10 minutes by car. That's without live traffic.")
inc_only = trip_for("osrm", 600, None, T.RouteTraffic([], rt.incidents, 0))
check("incident without speeds", C.phrase_trip(inc_only, "work", "eta"),
      "It's about 10 minutes to work. I don't have live speeds for that route, but there's an "
      "accident on I-45 North eastbound at Crosstimbers Road, blocking lanes.")
osrm_ts = trip_for("osrm", 600, None, rt)
check("osrm + transtar delay", round(osrm_ts.seconds), round(600 + rt.freeway_delay_s
                                                            + sum(s.excess_s * c for s, c in rt.segments
                                                                  if s.kind == "street")))
check("minutes", [C.spoken_minutes(s) for s in (20, 61, 3600, 3720, 4500, 7500)],
      ["a minute", "a minute", "an hour", "an hour", "an hour and 15 minutes", "2 hours and 5 minutes"])

for text in (C.phrase_trip(slow, "work", "eta"), C.ask_text("Mel's Diner", diner_opts)):
    check(f"tts-clean {text[:30]!r}", bool(clean_for_tts(text).strip()), True)


# ── "How's traffic" ──────────────────────────────────────────────────────────

class FakeTranStar:
    def __init__(self, segs, incs):
        self.data = (segs, incs)

    def fetch_all(self):
        return self.data

    def along(self, pts):
        return T.match_route(pts, *self.data)


for road, want in {
    "": "I-45 North eastbound from Airline to Crosstimbers is running about 5 minutes slower than usual "
        "and there's an accident on I-45 North eastbound at Crosstimbers Road, blocking lanes.",
    "I-45": "I-45 North eastbound from Airline to Crosstimbers is running about 5 minutes slower than usual "
            "and there's an accident on I-45 North eastbound at Crosstimbers Road, blocking lanes.",
    "the beltway": "I don't see the beltway in the traffic data.",
    "Main": "Traffic on Main looks normal.",   # 100 s over usual: under the 2-minute bar
}.items():
    pv = C.CommuteProvider(places=C.Places(PLACES), photon=FakePhoton(), router=object(),
                           transtar=FakeTranStar(segs, incs))
    pv.places._home = C.Place("home", 39.79, -105.46, kind="home")
    pv.places._reload = lambda: None
    check(f"area {road!r}", pv.area_report(road).text, want)
check("road pattern beltway", bool(C.road_pattern("the beltway").search("West Sam Houston Tollway Southbound")), True)
check("road pattern number", bool(C.road_pattern("interstate 45").search("IH-45 North Eastbound")), True)
check("road pattern no partial number", bool(C.road_pattern("I-10").search("IH-610 West Loop")), False)


# ── Privacy ──────────────────────────────────────────────────────────────────

class FakeRouter:
    def __init__(self):
        self.sent = []

    def route(self, a, b, steps=False):
        self.sent.append((C._send_point(a), C._send_point(b)))
        return C.Route(700, 5000, ROUTE, 690, "tomtom",
                       [("Head north on Elm Blvd", 800), ("Turn right onto W 12th St", 4200),
                        ("Arrive at <Lowe's>", 0)] if steps else [])


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


cap = Capture()
logging.getLogger("antigua_core").addHandler(cap)
logging.getLogger("antigua_core").setLevel(logging.INFO)
router = FakeRouter()
provider = C.CommuteProvider(places=places, photon=FakePhoton(), router=router,
                             transtar=type("NoTraffic", (), {"along": lambda self, pts: None})())
reply = provider.answer(parse("how long to get to mom's house"))
check("favorite reply names only", reply.text, "It's about 12 minutes to Mom's house. Traffic looks normal.")
check("favorite sent rounded", router.sent[-1][1], (39.812, -105.417))
check("home sent rounded", router.sent[-1][0], (39.83, -105.47))
check("no coordinates logged", [ln for ln in cap.lines if "39.81" in ln or "95.41" in ln], [])

ask = provider.answer(parse("how long to Mel's Diner"))
check("ask pending", bool(ask.pending), True)
check("choose", provider.choose(ask.pending, "the Midtown one").text.split(".")[0],
      "It's about 12 minutes to the Mel's Diner on Midtown Boulevard")
again = provider.choose(ask.pending, "the one on I-10")
check("re-ask once", (again.text.startswith("Sorry, which one? The one on"), bool(again.pending)), (True, True))
check("then give up", provider.choose(again.pending, "the one on I-10"), None)
check("cancel", provider.choose(ask.pending, "never mind").text, "Okay.")

# ── Nearest Store Resolution ────────────────────────────────────────────────
status_near, (n1, n2) = resolver.resolve("Lowe's", nearest=True)
check("nearest status", status_near, "nearest")
check("nearest top is Riverside", n1.district, "Riverside")
check("nearest runner-up is Westgate", n2.district, "Westgate")

nearest_ans = provider.answer(parse("Which Lowe's is closest?"))
check("nearest reply start", nearest_ans.text.startswith("The closest Lowe's is on North Loop Road in Riverside"), True)
check("nearest includes runner up", "The next closest is on West Freeway in Westgate" in nearest_ans.text, True)

# ── Store Hours & Closing Check ─────────────────────────────────────────────
from antigua_core import hours as H
orig_hours = H.opening_hours
try:
    H.opening_hours = lambda p: "Mo-Su 08:00-21:00"  # open 8am to 9pm (1260 mins)
    # 8:20 PM: 12 min drive -> arrives 8:32 PM -> 28 mins to spare (ample)
    r_ample = provider.closing_reply(n1, now=datetime(2026, 11, 24, 20, 20))
    check("closing ample starts", r_ample.text.startswith("Yes, you'll make it."), True)
    check("closing ample spare", "with about 28 minutes to spare" in r_ample.text, True)

    # 8:45 PM: 12 min drive -> arrives 8:57 PM -> 3 mins to spare (tight)
    r_tight = provider.closing_reply(n1, now=datetime(2026, 11, 24, 20, 45))
    check("closing tight starts", r_tight.text.startswith("It'll be close."), True)
    check("closing tight spare", "just 3 minutes before they close" in r_tight.text, True)

    # 8:55 PM: 12 min drive -> arrives 9:07 PM -> won't make it
    r_late = provider.closing_reply(n1, now=datetime(2026, 11, 24, 20, 55))
    check("closing late starts", r_late.text.startswith("You probably won't make it."), True)
    check("closing late minutes", "closes in 5 minutes" in r_late.text, True)

    # 9:15 PM: already closed
    r_closed = provider.closing_reply(n1, now=datetime(2026, 11, 24, 21, 15))
    check("closing closed", "is already closed today" in r_closed.text, True)

    # 2 AM: not open yet today
    r_early = provider.closing_reply(n1, now=datetime(2026, 11, 24, 2, 0))
    check("closing before opening", r_early.text.endswith("isn't open yet. It opens at 8 AM, and the drive is about 12 minutes."), True)
finally:
    H.opening_hours = orig_hours

# ── Baseline Traffic Comparisons ────────────────────────────────────────────
trip_norm = C.Trip(seconds=900, miles=10.0, live=True, excess_s=0, usual_s=900)
c_norm = C.phrase_trip(trip_norm, "downtown", "comparison")
check("comparison normal", c_norm,
      "Your drive to downtown is about 15 minutes, which is typical for this time of day. Traffic looks normal.")

trip_unusual = C.Trip(seconds=1920, miles=10.0, live=True, excess_s=840, usual_s=1080)
c_unusual = C.phrase_trip(trip_unusual, "downtown", "comparison")
check("comparison unusual", c_unusual,
      "Your drive to downtown usually takes about 18 minutes, but right now it's running 32 minutes — about 14 minutes slower than usual.")

answer_comp = provider.answer(parse("how's traffic to work compared to normal"))
check("comparison provider answer", "typical for this time of day" in answer_comp.text or "looks normal" in answer_comp.text, True)

# ── Universal Navigation Links & HTML Route Card ────────────────────────────
urls = C.navigation_urls(n1)
check("apple nav url", "maps.apple.com" in urls["apple"] and str(n1.lat) in urls["apple"], True)
check("google nav url", "google.com/maps" in urls["google"] and str(n1.lat) in urls["google"], True)
check("geo uri", urls["geo"].startswith("geo:"), True)

route_card = C.render_route_card(n1, trip_norm)
check("route card doctype", "<!DOCTYPE html>" in route_card, True)
check("route card name", "Lowe's" in route_card, True)
check("route card buttons", "Apple Maps" in route_card and "Google Maps" in route_card, True)

url_file = C.render_url_shortcut(n1)
check("url file shortcut", "[InternetShortcut]" in url_file and "google.com/maps" in url_file, True)

# ── LocalSend Delivery Triggers ─────────────────────────────────────────────
settings.LOCALSEND_ENABLED = True
settings.LOCALSEND_TARGET_IP = "192.168.1.100"
settings.LOCALSEND_AUTO_SEND = False
settings.COMMUTE_MAP_TILES = ""        # no tile fetches in tests
sent_mock = []
provider.send_directions = lambda dest, trip=None: (sent_mock.append((dest, trip)), True)[1]

# 1. Bare "send directions to my phone" using provider.last_trip (set by previous 'work' query)
r_send = provider.answer(parse("send directions to my phone"))
check("send directions reply", r_send.text, "I'm sending directions to work to your phone.")
check("send directions called", len(sent_mock), 1)
check("send directions place", sent_mock[-1][0].name, "work")

# 2. With explicit destination
r_send_dest = provider.answer(parse("send directions to Lowe's to my phone"))
check("send directions dest reply", "I'm sending directions to" in r_send_dest.text, True)
check("send directions dest called", len(sent_mock), 2)

# 3. Phone not answering / not set up / stale last trip
provider.send_directions = lambda dest, trip=None: False
check("send unreachable", provider.answer(parse("send this to my phone")).text,
      "I can't reach your phone. Open LocalSend on it and ask me again.")
settings.LOCALSEND_TARGET_IP = ""
check("send not set up", provider.answer(parse("send this to my phone")).text,
      "Sending to your phone isn't set up yet.")
settings.LOCALSEND_TARGET_IP = "192.168.1.100"
provider.last_trip_at -= 7200
check("send stale trip", provider.answer(parse("send this to my phone")).text,
      "Where would you like directions to?")
del provider.send_directions

# ── Route card details (4.1): steps, phone, closing countdown, escaping ─────
osrm = C.parse_osrm({"code": "Ok", "routes": [{"duration": 600, "distance": 5000,
    "geometry": {"coordinates": [[-105.4, 39.8], [-105.41, 39.81]]},
    "legs": [{"steps": [
        {"maneuver": {"type": "depart"}, "name": "Elm Boulevard", "distance": 800},
        {"maneuver": {"type": "turn", "modifier": "right"}, "name": "West 12th Street", "distance": 4000},
        {"maneuver": {"type": "new name"}, "name": "", "distance": 100},
        {"maneuver": {"type": "on ramp", "modifier": "right"}, "name": "", "ref": "I 610", "distance": 90},
        {"maneuver": {"type": "off ramp", "modifier": "right"}, "name": "", "exits": "8B",
         "destinations": "I 69: Victoria", "distance": 300},
        {"maneuver": {"type": "arrive", "modifier": "left"}, "name": "", "distance": 0}]}]}]})
check("osrm steps", [t for t, _ in osrm.steps],
      ["Start on Elm Boulevard", "Turn right onto West 12th Street", "Take the ramp onto I 610",
       "Take exit 8B toward Victoria", "Arrive at the destination on the left"])
tt = C.parse_tomtom({"routes": [{"summary": {"travelTimeInSeconds": 600, "lengthInMeters": 5000},
    "legs": [], "guidance": {"instructions": [
        {"message": "Leave from Elm Blvd", "routeOffsetInMeters": 0},
        {"message": "Turn right onto W 12th St", "routeOffsetInMeters": 800},
        {"message": "You have arrived", "routeOffsetInMeters": 5000}]}}]})
check("tomtom steps", tt.steps, [("Leave from Elm Blvd", 800), ("Turn right onto W 12th St", 4200),
                                 ("You have arrived", 0)])
check("tomtom no guidance", C.parse_tomtom({"routes": [{"summary": {"travelTimeInSeconds": 1,
      "lengthInMeters": 1}, "legs": []}]}).steps, [])

week = H.parse_opening_hours("Mo-Su 08:00-21:00")
t12 = C.Trip(seconds=720, miles=5.0, live=True, excess_s=0, usual_s=720)
check("closing line spare", C.closing_line(week, t12, datetime(2026, 11, 24, 20, 20)),
      "Closes at 9 PM (in 40 minutes) · you'd arrive with 28 minutes to spare")
check("closing line tight", "only 3 minutes to spare" in C.closing_line(week, t12, datetime(2026, 11, 24, 20, 45)), True)
check("closing line late", C.closing_line(week, t12, datetime(2026, 11, 24, 20, 55)).endswith("before you'd get there"), True)
check("closing line closed", C.closing_line(week, t12, datetime(2026, 11, 24, 21, 15)).startswith("Closed now · opens at 8 AM"), True)

t_steps = C.Trip(seconds=720, miles=5.0, live=True, excess_s=0, usual_s=720,
                 steps=[("Turn right onto <script>", 4200)])
card = C.render_route_card(n1, t_steps, "Today, Lowe's is open 8 to 9.", "+1 713-555-0100",
                           "Closes at 9 PM", datetime(2026, 11, 24, 20, 20))
check("card steps", "Turn right onto &lt;script&gt;" in card and "<script>" not in card, True)
check("card step distance", "2.6 mi" in card, True)
check("card phone", 'href="tel:+17135550100"' in card, True)
check("card closing", "Closes at 9 PM" in card, True)
check("card launch", "Launch in Maps" in card and 'href="geo:' in card, True)
check("card as of", "as of 8:20 pm" in card, True)

import antigua_core.localsend as LS
orig_tags = H.osm_tags
H.osm_tags = lambda p: {"opening_hours": "Mo-Su 08:00-21:00", "phone": "+1 713-555-0100;+1 713-555-0199"}
try:
    real = C.CommuteProvider(places=places, photon=FakePhoton(), router=router, transtar=None)
    lowes = C.Place("Lowe's", 39.82, -105.42, osm="node/1", street="North Loop Road", label="the Lowe's")
    files = real.directions_files(lowes, trip_norm, now=datetime(2026, 11, 24, 20, 20))
    html_out = files[0].content.decode()
    names = [f.filename for f in files]
    check("files card first", names[0], "directions_lowe_s.html")
    check("files url last", names[-1], "open_lowe_s_maps.url")
    check("files reroute for steps", "Turn right onto W 12th St" in html_out, True)
    check("files phone first only", "713-555-0100" in html_out and "0199" not in html_out, True)
    check("files closing", "you'd arrive with" in html_out, True)
    have_pil = importlib.util.find_spec("PIL") is not None
    if have_pil:
        check("files map png", names[1], "map_lowe_s.png")
        check("files map is png", files[1].content[:8], b"\x89PNG\r\n\x1a\n")
        check("card embeds map", 'src="data:image/png;base64,' in html_out, True)
    else:
        check("no pillow no map", len(files), 2)
    priv = C.Place("Mom's house", 39.8, -105.4, kind="favorite", private=True, osm="node/2",
                   street="Secret Lane", housenumber="12")
    priv_html = real.directions_files(priv, trip_norm)[0].content.decode()
    check("private card hides address", "Secret Lane" not in priv_html and "713" not in priv_html, True)

    # Auto-send (4.3): a store trip goes to the phone when it answers, once per 30 min.
    delivered = []
    orig_deliver, orig_resolve = LS.deliver, LS.LocalSendClient.resolve
    LS.deliver = lambda build, what, client=None: (delivered.append((what, client.resolve())), True)[1]
    LS.LocalSendClient.resolve = lambda self, timeout=1.5: "192.168.1.100"
    settings.LOCALSEND_AUTO_SEND = True
    try:
        r_auto = real.answer(parse("how long to get to Lowe's on Elm"))
        check("auto send phrase", r_auto.text.endswith("I'm sending the route and map to your phone."), True)
        check("auto send delivered", delivered, [("route card", "192.168.1.100")])
        r_again = real.answer(parse("how long to get to Lowe's on Elm"))
        check("auto send once", "phone" in r_again.text, False)
        r_fav = real.answer(parse("how long to get to mom's house"))
        check("auto send skips favorites", "phone" in r_fav.text, False)
        r_traffic = real.answer(parse("how's traffic to work"))
        check("auto send skips traffic", "phone" in r_traffic.text, False)
        real._auto_sent.clear()
        LS.LocalSendClient.resolve = lambda self, timeout=1.5: ""
        r_away = real.answer(parse("how long to get to Lowe's on Elm"))
        check("auto send phone away", "phone" in r_away.text, False)
        check("auto send nothing more", len(delivered), 1)
        settings.LOCALSEND_AUTO_SEND = False
        LS.LocalSendClient.resolve = lambda self, timeout=1.5: "192.168.1.100"
        check("auto send off", "phone" in real.answer(parse("how long to get to Lowe's on Elm")).text, False)
    finally:
        LS.deliver, LS.LocalSendClient.resolve = orig_deliver, orig_resolve
finally:
    H.osm_tags = orig_tags

# ── Route map (4.2) ─────────────────────────────────────────────────────────
from antigua_core import routemap as RM
check("map zoom close", RM.fit_zoom([(39.80, -105.40), (39.81, -105.41)]) >= 14, True)
check("map zoom far", RM.fit_zoom([(39.0, -105.0), (40.0, -104.0)]) <= 9, True)
route_pts = [(39.80, -105.40), (39.80, -105.39), (39.80, -105.38), (39.81, -105.38)]
long_seg = T.Segment("freeway", "x", [(39.80, -105.391), (39.80, -105.36)], 20, 60, 80, 30)   # runs past the turn
runs = RM.colored_runs(route_pts, [(long_seg, 0.5)])
check("map runs follow the route", [(r, c) for r, c in runs], [([(39.80, -105.39), (39.80, -105.38)], RM.RED)])
check("map runs none", RM.colored_runs(route_pts, []), [])
check("map colors", (RM.speed_color(0), RM.speed_color(20), RM.speed_color(80)), (RM.GREEN, RM.ORANGE, RM.RED))
if importlib.util.find_spec("PIL") is not None:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (200, 220, 200)).save(buf, "PNG")
    tile_png = buf.getvalue()

    class TileSession:
        headers = {}

        def __init__(self, ctype):
            self.ctype, self.urls = ctype, []

        def get(self, url, timeout=None):
            self.urls.append(url)
            return type("R", (), {"content": tile_png, "headers": {"Content-Type": self.ctype},
                                  "raise_for_status": lambda self: None})()

    settings.COMMUTE_MAP_TILES = "https://tiles.test/{z}/{x}/{y}.png"
    ts = TileSession("image/png")
    seg = T.Segment("freeway", "x", [(39.805, -105.405), (39.81, -105.41)], 20, 60, 80, 30)
    png = RM.render([(39.80, -105.40), (39.81, -105.41)], [(seg, 1.0)], session=ts)
    img = Image.open(io.BytesIO(png))
    check("map size", img.size, (RM.W, RM.H))
    check("map fetched tiles", bool(ts.urls) and all(u.startswith("https://tiles.test/") for u in ts.urls), True)
    n = len(ts.urls)
    RM.render([(39.80, -105.40), (39.81, -105.41)], session=ts)
    check("map tiles cached", len(ts.urls), n)
    settings.COMMUTE_MAP_TILES = "https://blocked.test/{z}/{x}/{y}"
    bad = TileSession("text/html")
    check("map non-image tiles skipped", RM.render([(39.80, -105.40), (39.81, -105.41)], session=bad)[:4], b"\x89PNG")
    settings.COMMUTE_MAP_TILES = ""
    check("map one point", RM.render([(39.8, -105.4)]), None)

if FAILS:
    print(f"FAIL ({len(FAILS)}):")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("ok: commute")
