"""Flight tracking requests: "track United 1234 on Friday", "track Alex's
flight, Southwest 2210", "where's the flight", "when should I leave",
"what flights are you tracking", "stop tracking Alex's flight".

Returns a FlightRequest or None. No LLM; the airline must be named (a name
or its two-letter code) so "flight 1234" alone isn't guessed at.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

# spoken name -> (IATA, ICAO, how it's said back)
AIRLINES = {
    "united": ("UA", "UAL", "United"), "united airlines": ("UA", "UAL", "United"),
    "american": ("AA", "AAL", "American"), "american airlines": ("AA", "AAL", "American"),
    "delta": ("DL", "DAL", "Delta"),
    "southwest": ("WN", "SWA", "Southwest"),
    "spirit": ("NK", "NKS", "Spirit"),
    "frontier": ("F9", "FFT", "Frontier"),
    "alaska": ("AS", "ASA", "Alaska"), "alaska airlines": ("AS", "ASA", "Alaska"),
    "jetblue": ("B6", "JBU", "JetBlue"), "jet blue": ("B6", "JBU", "JetBlue"),
    "allegiant": ("G4", "AAY", "Allegiant"),
    "sun country": ("SY", "SCX", "Sun Country"),
    "breeze": ("MX", "MXY", "Breeze"),
    "hawaiian": ("HA", "HAL", "Hawaiian"),
    "aeromexico": ("AM", "AMX", "Aeroméxico"), "aero mexico": ("AM", "AMX", "Aeroméxico"),
    "volaris": ("Y4", "VOI", "Volaris"),
    "viva aerobus": ("VB", "VIV", "Viva Aerobus"),
    "air canada": ("AC", "ACA", "Air Canada"),
    "westjet": ("WS", "WJA", "WestJet"),
    "british airways": ("BA", "BAW", "British Airways"),
    "lufthansa": ("LH", "DLH", "Lufthansa"),
    "air france": ("AF", "AFR", "Air France"),
    "klm": ("KL", "KLM", "KLM"),
    "emirates": ("EK", "UAE", "Emirates"),
    "qatar": ("QR", "QTR", "Qatar"), "qatar airways": ("QR", "QTR", "Qatar"),
    "turkish": ("TK", "THY", "Turkish"), "turkish airlines": ("TK", "THY", "Turkish"),
    "copa": ("CM", "CMP", "Copa"),
    "avianca": ("AV", "AVA", "Avianca"),
}
_BY_IATA = {v[0]: v for v in AIRLINES.values()}

_NAME_RE = "|".join(sorted((re.escape(k) for k in AIRLINES), key=len, reverse=True))
# "United 1234", "united flight 1234", "UA 1234", "U A 1234", "UA1234", "flight UA 1234"
_FLIGHT_RE = re.compile(
    rf"\b(?P<name>{_NAME_RE})\s+(?:airlines?\s+)?(?:flight\s+)?(?:number\s+)?(?P<n1>\d{{1,4}})\b",
    re.IGNORECASE)
# Codes only as capitals ("UA 1234", "U A 1234"): lower-case "as 12" / "am 7"
# are words, not Alaska or Aeroméxico.
_CODE_RE = re.compile(r"\b(?P<code>[A-Z]\s?[A-Z0-9])\s?(?P<n2>\d{1,4})\b")

_TRACK_RE = re.compile(r"\b(?:track|follow|watch|keep\s+(?:an\s+)?eye\s+on|monitor)\b", re.I)
_STOP_RE = re.compile(r"\b(?:stop|quit|cancel|don'?t)\s+(?:tracking|following|watching|monitoring)\b"
                      r"|\b(?:forget|remove|delete)\s+.*\bflight\b", re.I)
_LIST_RE = re.compile(r"\bwhat\s+flights?\s+(?:are\s+you|you're|you\s+are)\s+(?:tracking|following|watching)"
                      r"|\b(?:which|any)\s+flights?\s+(?:are\s+you|you're)\s+(?:tracking|following|watching)"
                      r"|\b(?:list|tracked)\s+(?:the\s+)?flights\b", re.I)
_WHO_RE = re.compile(r"\b(?:(?P<my>my|our)\s+)?(?P<who>[a-z]+)(?:'s|s')\s+flight\b", re.I)
_NOT_WHO = {"the", "this", "that", "their", "his", "her", "its", "today", "tomorrow", "tonight",
            "friday", "saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "next",
            "last", "morning", "evening", "afternoon", "night", "week", "day"}

_FLIGHT_WORD = r"(?:(?:the|their|his|her|[a-z]+(?:'s|s'))\s+)?(?:flight|plane)"
_STATUS = [
    ("leave", re.compile(r"\bwhen\s+(?:should|do|can|must)\s+(?:i|we)\s+(?:need\s+to\s+)?(?:leave|head\s+out|go)\b"
                         r"(?=.*\b(?:airport|pick|flight|plane|get\s+(?:them|him|her))\b)"
                         r"|\bwhen\s+(?:should|do)\s+(?:i|we)\s+(?:need\s+to\s+)?leave\b\s*\??$"
                         r"|\bwhat\s+time\s+(?:should|do)\s+(?:i|we)\s+(?:need\s+to\s+)?leave\b", re.I)),
    ("gate", re.compile(rf"\bwhat\s+gate\b|\bwhich\s+gate\b|\bgate\s+(?:is|does)\s+{_FLIGHT_WORD}", re.I)),
    ("land", re.compile(rf"\bwhen\s+(?:does|will|is)\s+{_FLIGHT_WORD}\s+(?:land|get\s+in|arrive|due)"
                        r"|\bwhen\s+(?:do|does|will)\s+(?:they|he|she)\s+(?:land|get\s+in|arrive)\b", re.I)),
    ("ontime", re.compile(rf"\bis\s+{_FLIGHT_WORD}\s+(?:on\s+time|late|delayed|early|running\s+late)"
                          rf"|\bis\s+{_FLIGHT_WORD}\s+(?:still\s+)?(?:on\s+schedule)", re.I)),
    ("where", re.compile(rf"\bwhere(?:'s|\s+is)\s+{_FLIGHT_WORD}\b|\bhow'?s\s+{_FLIGHT_WORD}\s+(?:doing|going)"
                         rf"|\b(?:any\s+)?(?:update|news)\s+on\s+{_FLIGHT_WORD}"
                         rf"|\bhas\s+{_FLIGHT_WORD}\s+(?:taken\s+off|left|landed|departed)", re.I)),
]

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"]
_DATE_RE = re.compile(
    r"\b(?P<rel>today|tonight|tomorrow)\b"
    r"|\b(?:on\s+|this\s+|next\s+)?(?P<wd>" + "|".join(_WEEKDAYS) + r")\b"
    r"|\b(?P<mon>" + "|".join(_MONTHS) + r")\s+(?P<md>\d{1,2})(?:st|nd|rd|th)?\b"
    r"|\bthe\s+(?P<dom>\d{1,2})(?:st|nd|rd|th)\b", re.I)


@dataclass
class FlightRequest:
    kind: str                 # "track" | "stop" | "list" | "status" | "bags"
    iata: str = ""            # "UA"
    icao: str = ""            # "UAL"
    airline: str = ""         # "United"
    number: str = ""          # "1234"
    day: date | None = None
    who: str = ""             # "Alex" / "your mom"; "" = none named
    aspect: str = ""          # status: where | land | leave | gate | ontime

    @property
    def ident(self) -> str:
        return f"{self.icao}{self.number}"

    @property
    def spoken(self) -> str:
        return f"{self.airline} {self.number}"


def _flight(t: str):
    m = _FLIGHT_RE.search(t)
    if m:
        iata, icao, said = AIRLINES[re.sub(r"\s+", " ", m.group("name").lower())]
        return iata, icao, said, str(int(m.group("n1")))
    for m in _CODE_RE.finditer(t):
        code = m.group("code").replace(" ", "")
        if code in _BY_IATA:
            iata, icao, said = _BY_IATA[code]
            return iata, icao, said, str(int(m.group("n2")))
    return None


def _who(t: str) -> str:
    m = _WHO_RE.search(t)
    if not m or m.group("who").lower() in _NOT_WHO:
        return ""
    w = m.group("who")
    if m.group("my"):
        return f"your {w.lower()}"
    return w[:1].upper() + w[1:]


def parse_day(t: str, today: date) -> date | None:
    m = _DATE_RE.search(t)
    if not m:
        return None
    if m.group("rel"):
        return today + timedelta(days=1 if m.group("rel").lower() == "tomorrow" else 0)
    if m.group("wd"):
        ahead = (_WEEKDAYS.index(m.group("wd").lower()) - today.weekday()) % 7
        if m.group(0).lower().startswith("next ") and ahead == 0:
            ahead = 7
        return today + timedelta(days=ahead)
    if m.group("mon"):
        mon, d = _MONTHS.index(m.group("mon").lower()) + 1, int(m.group("md"))
        try:
            day = date(today.year, mon, d)
            return day if day >= today - timedelta(days=1) else date(today.year + 1, mon, d)
        except ValueError:
            return None
    d = int(m.group("dom"))
    for k in range(0, 62):
        day = today + timedelta(days=k)
        if day.day == d:
            return day
    return None


def parse_flight_request(transcript: str, today: date | None = None) -> FlightRequest | None:
    if not transcript or not re.search(r"\b(?:flights?|plane|airport|gate|land|leave|bags?|carry)\b|\d", transcript, re.I):
        return None
    t = transcript.strip()
    today = today or datetime.now().date()
    if _LIST_RE.search(t):
        return FlightRequest("list")
    f = _flight(t)
    if _STOP_RE.search(t) and (f or re.search(r"\bflights?\b", t, re.I)):
        r = FlightRequest("stop", who=_who(t))
        if f:
            r.iata, r.icao, r.airline, r.number = f
        return r
    if bags_change(t) is not None:
        return FlightRequest("bags", who=_who(t), aspect="yes" if bags_change(t) else "no")
    if f and (_TRACK_RE.search(t) or re.search(r"\b(?:let\s+me\s+know|tell\s+(?:me|us))\b.*\b(?:lands?|flight)\b", t, re.I)):
        iata, icao, said, num = f
        return FlightRequest("track", iata, icao, said, num, parse_day(t, today), _who(t))
    for aspect, rx in _STATUS:
        if rx.search(t):
            r = FlightRequest("status", who=_who(t), aspect=aspect)
            if f:
                r.iata, r.icao, r.airline, r.number = f
            return r
    return None


_YES = re.compile(r"\b(?:yes|yeah|yep|yup|sure|they\s+are|they\s+do|checked|checking|a\s+bag|bags|suitcases?)\b", re.I)
_NO = re.compile(r"\b(?:no|nope|nah|not\s+checking|carry[\s-]*ons?|just\s+a\s+backpack|only\s+carry|no\s+bags)\b", re.I)


def bags_answer(text: str) -> bool | None:
    """"Are they checking bags?" → True / False / None (not an answer)."""
    if not text or re.search(r"\b(?:not\s+sure|don'?t\s+know|no\s+idea|maybe|i\s+think\s+so\?)\b", text, re.I):
        return None
    no, yes = _NO.search(text), _YES.search(text)
    if no and (not yes or no.start() <= yes.start() or re.search(r"\bcarry[\s-]*on", text, re.I)):
        return False
    return True if yes else None


_BAGS_CHANGE = re.compile(
    r"\b(?:they(?:'re|\s+are)|(?:he|she)(?:'s|\s+is))\s+(?:(?P<yes>checking|bringing)\s+(?:a\s+)?bags?|"
    r"(?P<no>only\s+(?:bringing\s+)?carry[\s-]*ons?|not\s+checking\s+(?:any\s+)?bags?))\b", re.I)


def bags_change(text: str) -> bool | None:
    """"They're only bringing carry-ons" / "they're checking bags" later on."""
    m = _BAGS_CHANGE.search(text or "")
    if not m:
        return None
    return bool(m.group("yes"))
