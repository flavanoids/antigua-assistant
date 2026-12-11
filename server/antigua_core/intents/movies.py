"""Movie questions: showtimes ("what's playing tonight at the Cinemark",
"what time is Wicked playing Saturday"), ticket prices, reviews, release and
digital dates, where to stream, cast, director, runtime, rating, an actor's
movies, what's coming out, and the movie watchlist. Answered by movies.py.
Plan: the movies and TV design notes.

Every pattern carries a movie cue (playing, showtimes, tickets, reviews, come
out, cast, directed, the movie) so a title alone never routes here. TV
questions ("next episode", "season 3") are intents/shows.py's and come first.
"""

import re
from dataclasses import dataclass

from .shows import _norm

_T = r"(?P<title>.+?)"
_P = r"(?P<person>[a-z][\w'.\- ]+?)"
_WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_DAYW = (rf"(?P<day>today|tonight|tomorrow(?: night| afternoon| morning)?|this weekend|this (?:afternoon|evening)|"
         rf"right now|now|later|(?:this |on |next )?{_WEEKDAY}(?: night| afternoon| morning)?)")
_THEATER = r"(?:at|in) (?:the )?(?P<theater>[\w'&*.\- ]+?)"
# A day and/or a theater, either order, both optional.
_TAIL = rf"(?: {_DAYW})?(?: {_THEATER})?(?: {_DAYW.replace('?P<day>', '?P<day2>')})?"
_PLACE = r"(?: (?:nearby|near (?:me|us|here|home)|around here|in town|in theaters?|at the movies))?"
_CH = (r"(?P<ch>theaters?|the theaters?|digital|streaming|dvd|blu-?ray|disc|video on demand|vod|rent|netflix|"
       r"disney(?: plus|\+)?|max|hbo(?: max)?|hulu|prime(?: video)?|amazon(?: prime)?|apple tv(?: plus|\+)?|"
       r"peacock|paramount(?: plus|\+)?|home)")
_OUT = (r"(?:come out|comes out|coming out|came out|release|released|releasing|open|opens|opening|opened|"
        r"premiere|premieres|premiered|be out|out|hit theaters|hits theaters|arrive|arrives|drop|drops|land|lands)")
_WIN = (r"(?P<win>this week(?:end)?|next week(?:end)?|this month|next month|soon|this friday|friday|today|tomorrow|"
        r"in (?:january|february|march|april|may|june|july|august|september|october|november|december))")
_MY = r"(?:my (?:movie )?(?:watch ?list|movie list|list of movies))"
_IT = r"(?:it|that|this|that movie|this movie|the movie|that one|that film|the film)"

_RULES = [
    # ── watchlist ──
    ("unfollow", rf"^(?:remove|take|delete) {_T} (?:off|from) {_MY}$"),
    ("unfollow", rf"^stop (?:watching|waiting) for {_T}$"),
    ("follow", rf"^(?:let me know|tell me|remind me|notify me|alert me|let us know|tell us) when {_T} "
               rf"(?:comes out|is out|gets released|is released|hits|comes|goes|is|gets) ?(?:on|to|in|out on)? ?{_CH}?$"),
    ("follow", rf"^add (?:the movie )?{_T} to {_MY}$"),

    # ── showtimes / what's playing ──
    ("playing", rf"^what (?:movies|films) are (?:playing|showing|on)(?: (?:in theaters|at the movies))?{_PLACE}{_TAIL}{_PLACE}$"),
    ("playing", rf"^what(?:'s| is) (?:playing|showing|on) (?:in theaters|at the (?:movies|theaters?)){_PLACE}{_TAIL}{_PLACE}$"),
    # Bare "what's playing" is the music's; a day, a theater or "nearby" makes it movies.
    ("playing", rf"^what(?:'s| is) (?:playing|showing) {_DAYW.replace('right now|now|later|', '')}(?: {_THEATER})?{_PLACE}$"),
    ("playing", rf"^what(?:'s| is) (?:playing|showing) {_THEATER}(?: {_DAYW})?$"),
    ("playing", rf"^what(?:'s| is) (?:playing|showing) (?:nearby|near (?:me|us|here|home)|around here|in town|in theaters?|at the movies)(?: {_DAYW})?$"),
    ("playing", rf"^(?:what are |any |give me )?(?:the )?(?:movie )?showtimes{_PLACE}{_TAIL}{_PLACE}$"),
    ("playing", rf"^what(?:'s| is) at the movies{_TAIL}$"),
    ("showtimes", rf"^(?:what are |when are |give me |tell me )?(?:the )?(?:movie )?(?:showtimes|times) (?:for|of) {_T}{_PLACE}{_TAIL}{_PLACE}$"),
    ("showtimes", rf"^(?:what time|when) (?:is|does) {_T} (?:playing|showing|on|play|show|start){_PLACE}{_TAIL}{_PLACE}$"),
    ("showtimes", rf"^(?:what time|when) can (?:i|we) (?:see|watch|catch) {_T}{_PLACE}{_TAIL}{_PLACE}$"),
    ("showtimes", rf"^(?:is|are) {_T} (?:still )?(?:playing|showing|in theaters)(?: anywhere)?{_PLACE}{_TAIL}{_PLACE}$"),
    ("showtimes", rf"^where(?:'s| is) {_T} (?:playing|showing){_PLACE}{_TAIL}{_PLACE}$"),

    # ── tickets ──
    ("price", rf"^how much (?:are|is|do|does|would) (?:a |the )?(?:movie )?tickets?(?: cost| be| run)?(?: (?:at|for) (?:the )?(?P<theater>[\w'&*.\- ]+?))?(?: {_DAYW})?$"),
    ("price", r"^(?:what(?:'s| is| are) )?(?:the )?(?:movie )?ticket prices?(?: (?:at|for) (?:the )?(?P<theater>[\w'&*.\- ]+?))?$"),
    ("price", rf"^how much (?:is it|does it cost|would it cost|are tickets) to (?:see|watch) {_T}(?: (?:at|in) (?:the )?(?P<theater>[\w'&*.\- ]+?))?(?: {_DAYW})?$"),
    ("price", r"^how much (?:is|does) (?:a )?movie (?:cost )?(?:at (?:the )?(?P<theater>[\w'&*.\- ]+?))?$"),

    # ── reviews ──
    ("review", rf"^(?:is|was) {_T} (?:any good|good|worth (?:seeing|watching)|worth a watch|bad)$"),
    ("review", rf"^how (?:good|bad) (?:is|was) {_T}$"),
    ("review", rf"^what(?:'s| is| are) (?:the )?(?:rotten tomatoes|imdb|metacritic|critics?'?|audience|movie)? ?"
               rf"(?:score|rating|reviews?|ratings)(?: for| of| on) {_T}$"),
    ("review", rf"^(?:what did|how did) (?:the )?(?:critics|people|reviewers|audiences) (?:think of|like|rate|say about) {_T}$"),
    ("review", rf"^(?:reviews?|ratings?) (?:for|of) {_T}$"),
    ("review", rf"^how(?:'s| is| was) {_T} (?:reviewed|doing with critics)$"),
    ("review", rf"^(?:did|do) (?:the )?(?:critics|people|reviewers) like {_T}$"),

    # ── release / digital / where ──
    ("release", rf"^(?:when|what day) (?:does|did|will|is|do) {_T} {_OUT}(?: (?:in|on|to) {_CH})?(?: here| in the us)?$"),
    ("release", rf"^(?:when|what day) (?:does|will|is|do) {_T} (?:come|coming|go|going|hit|hitting|get|be|land|landing) (?:out )?(?:to|on|in) {_CH}$"),
    ("release", rf"^when can (?:i|we) (?:stream|rent|buy|watch|see) {_T} (?:at home|online|on (?:digital|streaming|tv)|on {_CH})$"),
    ("release", rf"^when can (?:i|we) (?:stream|rent|buy) {_T}$"),
    ("release", rf"^when(?:'s| is| will) {_T} (?:be )?(?:on|out on|coming to|available on|going to) {_CH}$"),
    ("release", rf"^(?:is|has) {_T} (?:out|come out|been released)(?: (?:on|in) {_CH})?(?: yet)?$"),
    ("release", rf"^what(?:'s| is) the (?:(?P<ch2>digital|streaming|dvd|theatrical) )?release date (?:for|of) {_T}$"),
    ("release", rf"^when (?:does|did) {_T} (?:come out|release) (?:in theaters|on digital)$"),
    ("stream", rf"^where can (?:i|we) (?:watch|stream|rent|buy|see) (?:the movie )?{_T}(?: at home| online)?$"),
    ("stream", rf"^(?:is|was) {_T} (?:streaming )?on {_CH}(?: yet)?$"),
    ("stream", rf"^(?:is|was) {_T} streaming(?: anywhere)?(?: yet)?$"),
    ("stream", rf"^(?:what|which) (?:streaming )?(?:service|app) (?:is|has) {_T}(?: on| streaming)?$"),

    # ── cast / crew / facts ──
    ("role", rf"^who (?:plays|played|is playing|voices|voiced) (?P<role>.+?) in {_T}$"),
    ("cast", rf"^who(?:'s| is| are| was| were) (?:in|starring in|the stars of) (?:the movie )?{_T}$"),
    ("cast", rf"^who (?:stars|starred|acts|acted|is starring|plays|played) in (?:the movie )?{_T}$"),
    ("cast", rf"^who(?:'s| is| was) (?:in )?the cast (?:of|in|for) {_T}$"),
    ("cast", rf"^(?:what(?:'s| is) the |the )?cast (?:of|for) {_T}$"),
    ("director", rf"^who (?:directed|made) (?:the movie )?{_T}$"),
    ("director", rf"^who(?:'s| is| was) the director (?:of|for) {_T}$"),
    ("runtime", rf"^how long is the (?:movie|film) {_T}$"),
    ("runtime", rf"^how long is {_T},? the (?:movie|film)$"),
    ("runtime", rf"^how long is {_T} (?:movie|film)$"),
    ("runtime", rf"^what(?:'s| is) the (?:runtime|run time|running time|length) (?:of|for) {_T}$"),
    ("runtime", rf"^how many minutes is {_T}$"),
    ("rated", rf"^what(?:'s| is) (?:the movie )?{_T} rated$"),
    ("rated", rf"^what(?:'s| is) the (?:mpaa |age )?rating (?:for|of) (?:the movie )?{_T}$"),

    # ── people ──
    ("person", rf"^what (?:movies|films|else) (?:has|was|is|did) {_P} (?:been )?(?:in|starred in|acted in|directed|made|done)$"),
    ("person", rf"^what (?:movies|films) (?:has|did|was) {_P} (?:star|act|appear|been) in$"),
    ("person", rf"^(?:what|which) (?:movies|films) (?:did|has) {_P} (?:direct|directed|make|made|do|done)$"),
    ("person", rf"^what(?:'s| is| has) {_P} (?:been )?in(?: lately| recently)?$"),
    ("person", rf"^what(?:'s| is) {_P}(?:'s|s'?) (?:next|new|newest|latest|upcoming) (?:movie|film)$"),

    # ── what's coming / what's out ──
    ("digital_new", rf"^what(?:'s| is) (?:new|coming out|out|coming) (?:on|to) (?:digital|streaming|rent|demand)(?: {_WIN})?$"),
    ("digital_new", rf"^what (?:movies|films) (?:are )?(?:coming|came|come|went|going) (?:out )?(?:to|on) (?:digital|streaming)(?: {_WIN})?$"),
    ("upcoming", rf"^what (?:movies|films) (?:are |come |)(?:coming out|out|opening|releasing|coming to theaters|come out|coming)(?: in theaters)?(?: {_WIN})?$"),
    ("upcoming", rf"^what(?:'s| is) (?:coming out|opening|coming to theaters|new in theaters)(?: in theaters)?(?: {_WIN})?$"),
    ("upcoming", rf"^(?:what are (?:the |some )?|any |tell me (?:the |some )?)?(?:new|upcoming) (?:movies|releases|films)(?: in theaters)?(?: {_WIN})?$"),
    ("upcoming", rf"^(?:what are )?(?:the )?(?:big |new )?(?:movies|films) (?:coming out|opening) {_WIN}$"),
    ("now_playing", r"^what (?:movies|films) are (?:out|in theaters)(?: right now| now| at the moment)?$"),
    ("now_playing", r"^what(?:'s| is) (?:out|new|good|popular) (?:in theaters|at the movies)(?: right now| now)?$"),
]
_RULES = [(k, re.compile(rx, re.I)) for k, rx in _RULES]

_BAD = re.compile(r"^(?:it|that|this|them|they|me|us|you|the|a|on|up|out|music|the music|the song|this song|"
                  r"the tv|tv|the game|the weather|the news|the radio|my alarm|the alarm|the timer|"
                  r"(?:the |my |our )?(?:kitchen|living room|house|home|garage|car|backyard|yard|bedroom|office|"
                  r"bathroom|den|driveway|front yard|room|pool|store|mail)|"
                  r"the (?:first|second|third|last|new|original|old|latest|next|other)(?: (?:one|movie|film|part))?|the (?:new |next |latest )?(?:season|episode)\b.*|.*\b(?:game|match|race|stock|price|weather)$)$", re.I)
_TITLE_TRIM = re.compile(r"^(?:the (?:movie|film) |movie )|(?: the (?:movie|film)| movie| film)$", re.I)
# A theater phrase that's really a place word.
_NEARBY = re.compile(r"^(?:movies|theaters?|cinema|nearby|near me|town|home)$", re.I)


@dataclass
class MovieRequest:
    kind: str                 # see _RULES; list/news live in intents/shows.py
    title: str | None = None  # None: the movie in focus (or none needed)
    day: str | None = None    # the spoken day word: "tonight", "saturday"
    theater: str | None = None  # the spoken theater: "tinseltown", "the cinemark"
    channel: str | None = None  # "digital", "theaters", "netflix"
    person: str | None = None
    role: str | None = None
    window: str | None = None  # "this weekend", "next month"
    nearby: bool = False      # "nearby", "around here": every theater, not just the preferred
    display: bool = False     # "show me ...": also put it on the display


def _clean_title(title: str | None) -> str | None:
    if not title:
        return None
    t = _TITLE_TRIM.sub("", title.strip(' "\'')).strip(' "\'')
    return t or None


_SHOW = re.compile(r"^(?:(?:can|could) you )?(?:show|pull up|put up|bring up)(?: me| us)? (?=\S)", re.I)


def parse(text: str) -> MovieRequest | None:
    """The request; "show me ..." in front of one also puts it on the display."""
    t = _norm(text)
    m = _SHOW.match(t)
    if m:
        r = _parse(t[m.end():])
        if r is not None:
            r.display = True
        return r
    return _parse(t)


def _parse(t: str) -> MovieRequest | None:
    if not t:
        return None
    for kind, rx in _RULES:
        m = rx.match(t)
        if not m:
            continue
        gd = {k: v for k, v in m.groupdict().items() if v}
        title = _clean_title(gd.get("title"))
        if title and _BAD.match(title):
            if kind in ("playing", "upcoming", "now_playing", "digital_new", "price"):
                title = None
            else:
                return None
        if title and re.fullmatch(_IT, title, re.I):
            title = None
        theater = gd.get("theater")
        nearby = bool(re.search(r"\b(?:nearby|near (?:me|us|here|home)|around here|in town)\b", t, re.I))
        if theater and _NEARBY.match(theater):
            theater, nearby = None, nearby or theater.lower() not in ("movies", "theater", "theaters", "cinema")
        person = gd.get("person")
        if person and _BAD.match(person):
            return None
        ch = gd.get("ch") or gd.get("ch2")
        return MovieRequest(kind, title, (gd.get("day") or gd.get("day2") or "").lower() or None,
                            theater, ch.lower() if ch else None, person, gd.get("role"),
                            (gd.get("win") or "").lower() or None, nearby)
    return None


# While a movie is in focus: "who's in it", "is it any good", "when's it on
# digital", "what time is it playing tomorrow", "add it to my watchlist".
_IT_R = r"(?:it|that|that one|that movie|the movie|this movie|that film)"
_FOLLOWUP = [
    ("cast", rf"^who(?:'s| is| are) in {_IT_R}$"),
    ("cast", rf"^who (?:stars|starred|acts) in {_IT_R}$"),
    ("cast", r"^who(?:'s| is) (?:in )?the cast$"),
    ("role", rf"^who (?:plays|played|voices) (?P<role>(?:(?! in ).)+?)(?: in {_IT_R})?$"),
    ("director", rf"^who (?:directed|made) {_IT_R}$"),
    ("review", rf"^(?:is|was) {_IT_R} (?:any good|good|worth (?:seeing|watching)|worth a watch)$"),
    ("review", rf"^(?:what(?:'s| is| are) (?:the |its )?)?(?:rotten tomatoes |imdb |critics? )?(?:score|rating|reviews?|ratings)(?: for {_IT_R})?$"),
    ("review", rf"^how(?:'s| is| was) {_IT_R} (?:reviewed|rated by critics)$"),
    ("review", r"^(?:did|do) (?:the )?(?:critics|people) like it$"),
    ("runtime", rf"^how long is {_IT_R}$"),
    ("rated", rf"^what(?:'s| is) {_IT_R} rated$"),
    ("release", rf"^when (?:does|did|will|is) {_IT_R} {_OUT}(?: (?:in|on|to) {_CH})?$"),
    ("release", rf"^when (?:does|will|is) {_IT_R} (?:come|coming|go|going|hit|be) (?:out )?(?:to|on|in) {_CH}$"),
    ("release", rf"^when(?:'s| is) {_IT_R} (?:on|out on|coming to) {_CH}$"),
    ("release", rf"^when can (?:i|we) (?:stream|rent|buy|watch) {_IT_R}(?: at home| online)?$"),
    ("release", rf"^(?:is|has) {_IT_R} (?:out|come out)(?: (?:on|in) {_CH})?(?: yet)?$"),
    ("stream", rf"^where can (?:i|we) (?:watch|stream|rent|buy|see) {_IT_R}(?: at home| online)?$"),
    ("stream", rf"^(?:is|was) {_IT_R} streaming(?: anywhere)?(?: yet)?$"),
    ("showtimes", rf"^(?:what time|when) (?:is|does) {_IT_R} (?:playing|showing|on|play|show)(?: {_DAYW})?(?: {_THEATER})?$"),
    ("showtimes", rf"^(?:is|are) {_IT_R} (?:still )?(?:playing|showing|in theaters)(?: {_DAYW})?(?: {_THEATER})?{_PLACE}$"),
    ("showtimes", rf"^(?:what are )?(?:the )?showtimes(?: for {_IT_R})?(?: {_DAYW})?(?: {_THEATER})?$"),
    ("showtimes", rf"^(?:what about|and|how about) {_DAYW}$"),
    ("price", rf"^how much (?:are|is) (?:the )?tickets?(?: for {_IT_R})?$"),
    ("follow", rf"^(?:let me know|tell me|remind me|notify me) when {_IT_R} (?:comes out|is out|is|hits|comes|goes)(?: on| to| in)? ?{_CH}?$"),
    ("follow", rf"^add {_IT_R} to {_MY}$"),
]
_FOLLOWUP = [(k, re.compile(rx, re.I)) for k, rx in _FOLLOWUP]


def parse_followup(text: str) -> MovieRequest | None:
    t = _norm(text)
    for kind, rx in _FOLLOWUP:
        m = rx.match(t)
        if m:
            gd = {k: v for k, v in m.groupdict().items() if v}
            theater = gd.get("theater")
            if theater and _NEARBY.match(theater):
                theater = None
            return MovieRequest(kind, None, (gd.get("day") or "").lower() or None, theater,
                                (gd.get("ch") or "").lower() or None, role=gd.get("role"))
    r = parse(text)
    return r if r is not None and r.title is None and r.kind not in (
        "playing", "upcoming", "now_playing", "digital_new", "price", "person") else None
