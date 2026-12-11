"""TV show questions: "when's the next episode of Severance", "how many
seasons does The Bear have", "is Slow Horses renewed", "follow Andor".
Answered from TVmaze by shows.py. Plan: the movies and TV design notes.

Every pattern needs a TV word (episode, season, show, renewed, channel) or a
follow/watchlist verb, so "when does Wicked come out" — a movie — is left to
search until the movie half lands.
"""

import re
from dataclasses import dataclass

_NUM_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_ORDINALS = {w: i for i, w in enumerate(
    "zeroth first second third fourth fifth sixth seventh eighth ninth tenth".split())}

_T = r"(?P<title>.+?)"
_N = r"(?P<n>\d{1,2}|" + "|".join(_NUM_WORDS) + r")"
_OUT = (r"(?:come out|comes out|coming out|be out|out|premiere|premieres|premiering|start|starts|starting|"
        r"drop|drops|dropping|air|airs|airing|release|released|begin|begins|debut|come on|be on)")
_END = r"(?:end|ends|ending|finish|finishes|wrap up|be over)"
_EP = r"(?:episodes?|ep)"
_NEXTEP = rf"the next (?:new )?{_EP}"
_WHEN = r"(?:when(?:'s| is| does| will| do)?|what day(?:'s| is| does)?|what time(?:'s| is| does)?)"
_SEASONWORD = r"(?:the (?:new|next|newest|latest|upcoming|following) season|another season|a new season)"
_MY = r"(?:my (?:shows|tv shows|tv list|watch ?list|list of shows|followed shows))"
_IT = r"(?:it|that|this|that show|this show|the show|them|they)"

# (kind, pattern). Order matters: the first match wins.
_RULES = [
    # ── on the display ──
    ("display", rf"^(?:show|put up|pull up|bring up)(?: me| us)? (?:the )?(?:episodes|episode list|season|schedule|show) (?:of|for) {_T}(?: on the (?:screen|display|tv))?$"),
    ("display", rf"^(?:show|put|pull up|bring up)(?: me| us)? (?:the show )?{_T} on the (?:screen|display)$"),

    # ── watchlist ──
    ("list", r"^(?:what|which) (?:tv )?(?:shows|series) (?:am i|are we|do i|do we) (?:following|tracking|follow|track)$"),
    ("list", rf"^(?:what(?:'s| is) (?:on )?|read me |list |tell me ){_MY}$"),
    ("news", rf"^(?:are there |is there |any )?(?:new|any) (?:episodes?|shows) (?:of {_MY} )?(?:on )?(?:today|tonight|this week)$"),
    ("news", rf"^(?:what(?:'s| is) new|anything new) (?:on|with|from|in) {_MY}(?: today| tonight| this week)?$"),
    ("news", rf"^(?:what(?:'s| is) )?(?:on )?{_MY} (?:today|tonight|this week)$"),
    ("news", rf"^(?:do|does) (?:any of )?{_MY} have (?:a )?new episodes?(?: today| tonight| this week)?$"),
    ("unfollow", rf"^(?:stop following|unfollow|stop tracking|quit following) (?:the show )?{_T}$"),
    ("unfollow", rf"^(?:remove|take|delete) {_T} (?:off|from) {_MY}$"),
    # "track my package" / "keep track of my order" aren't shows.
    ("follow", rf"^(?:follow|track|start following|keep track of|keep an eye on) "
               rf"(?!(?:my|our|the|a|this|that) (?:packages?|parcels?|orders?|deliver\w*|shipments?|flights?)\b)"
               rf"(?:the (?:tv )?show )?{_T}(?: for me)?$"),
    ("follow", rf"^add {_T} to {_MY}$"),
    ("follow", rf"^(?:let me know|tell me|remind me|alert me|notify me|let us know|tell us) when "
               rf"(?:{_SEASONWORD}|season {_N}|(?:the )?new {_EP}|{_NEXTEP}) of {_T} {_OUT}$"),
    ("follow", rf"^(?:let me know|tell me|remind me|alert me|notify me|let us know|tell us) when "
               rf"{_T} (?:comes back|returns|is back|has (?:a )?new (?:episodes?|season)|gets (?:a )?new season)$"),

    # ── next / last episode ──
    ("next", rf"^{_WHEN} {_NEXTEP} of {_T}(?: {_OUT})?(?: next)?$"),
    ("next", rf"^{_WHEN} the next {_T} {_EP}(?: {_OUT})?$"),
    ("next", rf"^{_WHEN} (?:a |the )?new {_EP} of {_T}(?: {_OUT})?$"),
    ("next", rf"^{_WHEN} {_T}(?:'s)? next {_EP}(?: {_OUT})?$"),
    ("next", rf"^(?:is|are) there (?:a )?new {_EP} of {_T}(?: (?:out )?(?:today|tonight|this week))?$"),
    ("next", rf"^(?:is|are) there (?:a )?new {_T} {_EP}(?: (?:out )?(?:today|tonight|this week))?$"),
    ("last", rf"^(?:when|what) (?:was|is|did) the (?:last|latest|most recent|newest) {_EP} of {_T}(?: {_OUT})?$"),
    ("last", rf"^(?:when|what) (?:was|is|did) the (?:last|latest|most recent|newest) {_T} {_EP}(?: {_OUT})?$"),

    # ── seasons / episodes counts ──
    ("seasons", rf"^how many seasons (?:does|did|has|of|are there of|are there in|is there of|are in) {_T}(?: have| had| got| are there| is there| out| so far)*$"),
    ("seasons", r"^how many seasons (?:are there|is there)$"),
    ("episodes", rf"^how many {_EP} (?:(?:are|is|were) )?(?:there )?in season {_N} of {_T}$"),
    ("episodes", rf"^how many {_EP} (?:(?:are|is|were) )?(?:there )?in {_T} season {_N}$"),
    ("episodes", rf"^how many {_EP} (?:does|did|will) season {_N} of {_T} have$"),
    ("episodes", rf"^how many {_EP} (?:are|is|were) (?:there )?in {_SEASONWORD} of {_T}$"),
    ("episodes", rf"^how many {_EP} (?:does|did|has) {_T} (?:have|had|got)(?: so far)?$"),
    ("episodes", rf"^how many {_EP} (?:of|in) {_T}(?: are there| is there)?(?: so far)?$"),

    # ── season dates ──
    ("season_end", rf"^{_WHEN} (?:does|did|will|is) season {_N} of {_T} {_END}$"),
    ("season_end", rf"^{_WHEN} (?:does|did|will|is) {_T} season {_N} {_END}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) season {_N} of {_T} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) {_T} season {_N} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) the (?P<ord>{'|'.join(_ORDINALS)}) season of {_T} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) {_SEASONWORD} of {_T} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) {_T}(?:'s)? (?:new|next) season {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|will|is) {_T} (?:come back|coming back|return|returning|be back)(?: on| for (?:another|a new) season)?$"),
    ("premiered", rf"^{_WHEN} did (?:the (?:tv )?show |the series ){_T} (?:first )?{_OUT}$"),
    ("premiered", rf"^{_WHEN} did {_T} (?:first )?{_OUT} on tv$"),

    # ── status ──
    ("status", rf"^(?:is|has|was) {_T} (?:been |getting |going to (?:be |get )?)?(?:renewed|canceled|cancelled|coming back|over|ending|done|returning)(?: for (?:another|a new) season| for season {_N})?$"),
    ("status", rf"^(?:is there|will there be|are there|is there going to be|are they making) (?:going to be )?(?:another|a new|a|more) (?:season {_N}|seasons?) of {_T}$"),
    ("status", rf"^(?:is there|will there be|is there going to be) (?:a )?{_T} season {_N}$"),
    ("status", rf"^(?:is|did) {_T} (?:still (?:on|running|going|airing))$"),

    # ── where ──
    ("where", rf"^(?:what|which) (?:channel|network|streaming service|service|app|streamer) (?:is|was|does) {_T} (?:on|air on|stream on|streaming on)$"),
    ("where", rf"^(?:where|what) (?:does|did) (?:the show )?{_T} (?:air|stream)$"),
]
_RULES = [(k, re.compile(rx, re.I)) for k, rx in _RULES]

_LEAD = re.compile(r"^(?:(?:and|so|ok(?:ay)?|alright|um+|uh+|hey|antigua|well|also|oh)[,\s]+)+", re.I)
_ASK = re.compile(r"^(?:(?:do|would) you know |can you tell me |could you tell me |"
                  r"(?:can|could) you (?:please )?|please |i (?:want|wanna|need) to know |"
                  r"i wonder |any idea )", re.I)
_TITLE_TRIM = re.compile(r"^(?:the (?:tv )?(?:show|series) |tv show )|(?: the (?:tv )?(?:show|series)| tv show| show| series)$", re.I)
_PRONOUN = re.compile(rf"^{_IT}$", re.I)
_BAD_TITLE = re.compile(r"^(?:me|us|you|him|her|my|the|a|this week|today|tonight|my shows|a year|the year|"
                        r"(?:the |this |that |my )?(?:recipe|directions|instructions|steps|rules|map|route|"
                        r"plan|link|news|weather|timer|alarm|list)|along|up|through)$", re.I)


@dataclass
class ShowRequest:
    kind: str                 # next | last | seasons | episodes | season | season_end | premiered |
                              # status | where | follow | unfollow | list | news | display
    title: str | None         # None: the show in focus (or no show needed: list / news)
    season: int | str | None = None   # a number, "next", or None


def _num(s: str | None) -> int | None:
    if not s:
        return None
    s = s.lower()
    if s.isdigit():
        return int(s)
    return _NUM_WORDS.get(s, _ORDINALS.get(s))


def _norm(text: str) -> str:
    t = (text or "").strip().replace("’", "'").replace("“", '"').replace("”", '"')
    t = t.rstrip(".?!").strip()
    t = _ASK.sub("", _LEAD.sub("", t))
    return re.sub(r"\s+", " ", t)


def parse(text: str) -> ShowRequest | None:
    """The request, with title None when it points back ("is it renewed")."""
    t = _norm(text)
    if not t:
        return None
    for kind, rx in _RULES:
        m = rx.match(t)
        if not m:
            continue
        gd = m.groupdict()
        title = (gd.get("title") or "").strip(' "\'')
        title = _TITLE_TRIM.sub("", title).strip(' "\'') if title else ""
        if kind in ("list", "news"):
            return ShowRequest(kind, None)
        if title and _BAD_TITLE.match(title):
            return None
        if not title or _PRONOUN.match(title):
            title = None
        if kind == "seasons" and title is None and "of" not in t:
            title = None          # "how many seasons are there": the focus show
        season: int | str | None = _num(gd.get("n")) or _num(gd.get("ord"))
        if season is None and kind in ("season", "episodes") and re.search(
                r"\b(?:new|next|newest|latest|upcoming|following|another|come back|coming back|return|returning|be back)\b",
                t, re.I):
            season = "next" if kind == "season" else "latest"
        return ShowRequest(kind, title, season)
    return None


# Bare follow-ups while a show is in focus: "when's the next one", "is it
# renewed", "how many episodes are in season two", "follow it".
_FOLLOWUP_RULES = [
    ("display", r"^(?:show (?:me|us)|show (?:it|that|them)|let me see(?: it)?|can i see (?:it|that)|put (?:it|that) up|"
                r"show (?:me |us )?(?:it|that|that show|the show|the episodes|the season)(?: on the (?:screen|display|tv))?|"
                r"put (?:it|that) on the (?:screen|display))$"),
    ("next", r"^(?:when(?:'s| is| does| will)?|what day(?:'s| is)?) the next (?:one|episode|new episode)(?: " + _OUT + ")?$"),
    ("last", r"^(?:when|what) (?:was|is) the (?:last|latest|most recent) (?:one|episode)$"),
    ("seasons", r"^how many seasons (?:are there|is there|does it have|do they have|did it have|so far)$"),
    ("episodes", rf"^how many {_EP} (?:are|is|were) (?:there )?in season {_N}$"),
    ("episodes", rf"^how many {_EP} (?:does it have|are there|did it have)(?: so far)?$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) season {_N} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|did|will|is) {_SEASONWORD} {_OUT}$"),
    ("season", rf"^{_WHEN} (?:does|will|is) it (?:come back|coming back|return|returning|be back)$"),
    ("season_end", rf"^{_WHEN} (?:does|did|will|is) season {_N} {_END}$"),
    ("status", r"^(?:is|has|was) (?:it|that|that show|the show) (?:been |getting |going to (?:be |get )?)?(?:renewed|canceled|cancelled|coming back|over|ending|done)$"),
    ("status", rf"^(?:is there|will there be|is there going to be) (?:another|a new|a) (?:season {_N}|season)$"),
    ("where", r"^(?:what|which) (?:channel|network|streaming service|service|app) is (?:it|that) on$"),
    ("where", r"^where (?:is|does) (?:it|that) (?:on|air|stream)$"),
    ("follow", r"^(?:follow|track|keep track of) (?:it|that|that show|this show|the show)(?: for me)?$"),
    ("follow", r"^(?:let me know|tell me|remind me|notify me) when (?:it|they) (?:comes? back|returns?|(?:is|are) back|ha(?:s|ve) new episodes)$"),
    ("follow", r"^add (?:it|that|that show) to " + _MY + "$"),
    ("unfollow", r"^(?:stop following|unfollow|stop tracking) (?:it|that|that show|this show|the show)$"),
]
_FOLLOWUP_RULES = [(k, re.compile(rx, re.I)) for k, rx in _FOLLOWUP_RULES]


def parse_followup(text: str) -> ShowRequest | None:
    """Only meaningful while a show is in focus (pipeline checks that)."""
    t = _norm(text)
    for kind, rx in _FOLLOWUP_RULES:
        m = rx.match(t)
        if m:
            season: int | str | None = _num(m.groupdict().get("n"))
            if season is None and kind == "season":
                season = "next"
            return ShowRequest(kind, None, season)
    r = parse(text)
    return r if r is not None and r.title is None and r.kind not in ("list", "news") else None
