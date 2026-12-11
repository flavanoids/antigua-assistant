"""Weather routing: which turns are about weather, and another city if named."""

import re

from .. import settings


_WEATHER_CITY_RE = re.compile(
    r"(?:weather|temperature|forecast|rain|snow|hot|cold|humid)\s+"
    r"(?:in|for|at)\s+([A-Za-z][A-Za-z\s]{1,30}?)(?:\?|$|,|\s+today|\s+tomorrow)",
    re.IGNORECASE,
)




# Deliberately broader than _WEATHER_SIMPLE_RE (which triggers the weather
# skill). This only decides whether to hand the model the forecast, and
# over-injecting is harmless — weather_claim_allowed() is what stops it
# talking about weather nobody asked about.
WEATHER_TOPIC_RE = re.compile(
    r"\b(?:weather|forecast|radar|temperature|degrees|hot|cold|warm|chilly|freezing|"
    r"rain|raining|rainy|snow|storm|humid|humidity|sunny|cloudy|windy|"
    r"umbrella|jacket|sunscreen|outside|outdoors|heat)\b",
    re.IGNORECASE,
)


def wants_weather_context(transcript: str, messages: list) -> bool:
    """Should this turn carry the weather block?

    Injecting the forecast into every turn made the model volunteer it
    constantly — "I had a rough day" came back with the humidity reading. The
    data outweighed any instruction telling it to keep quiet, so it is left out
    unless the turn is plausibly about weather. Recent history counts, so a
    follow-up like "what about tomorrow?" still has the forecast to work from.
    """
    if WEATHER_TOPIC_RE.search(transcript) or _WEATHER_CITY_RE.search(transcript):
        return True
    recent = [m.get("content", "") for m in messages if m.get("role") == "user"][-2:]
    return any(WEATHER_TOPIC_RE.search(m) for m in recent)


def extract_weather_location(text: str) -> str | None:
    """Return a non-default location string if user asked about another city."""
    m = _WEATHER_CITY_RE.search(text)
    if m:
        city = m.group(1).strip()
        # The home city means "here" — answered from the home forecast.
        if city.lower() not in (
            settings.SEARCH_HOME_CITY.lower() or "here",
            "here",
            "outside",
            "there",
            "today",
            "tomorrow",
        ):
            return city
    return None

# Simple weather queries that bypass the LLM entirely
_WEATHER_SIMPLE_RE = re.compile(
    r"\b(what(?:'s|\s+is)\s+(?:the\s+)?weather|"
    r"how'?s?\s+(?:the\s+)?weather|"
    r"what(?:'s|\s+is)\s+(?:the\s+)?temperature|"
    r"how\s+(?:hot|cold|warm)\s+(?:is\s+it|outside)|"
    r"will\s+it\s+rain|"
    r"is\s+it\s+going\s+to\s+rain|"
    r"what(?:'s|\s+is)\s+(?:the\s+)?forecast)\b",
    re.IGNORECASE,
)


def is_simple_query(transcript: str) -> bool:
    """Tell whether this asks about the weather right now ("what's the weather").

    Args:
        transcript: What was heard.

    Returns:
        True for a plain current-weather question.
    """
    return bool(_WEATHER_SIMPLE_RE.search(transcript))

# Broader weather routing gate: any phrasing the deterministic weather skill can
# answer (weather.classify_weather_intent selects which phrase_*() handles it).
# Deliberately question-shaped, and checked LATE in classify() so imperatives
# ("remind me to grab an umbrella") are claimed by memory/timers first.
_WEATHER_ROUTE_RE = re.compile(
    r"\b(weather|forecast|radar|"
    r"(?:how\s+(?:hot|cold|warm|humid|windy)|what.*(?:temperature|degrees))|"
    r"is\s+it\s+(?:cold|chilly|hot|freezing|windy|humid|nice)\s+(?:out|outside|today)|"
    r"is\s+(?:it|there|that)\s+(?:going\s+to|gonna)\s+(?:rain|snow|storm)|"
    r"(?:will|is)\s+it\s+(?:rain|snow|drizzle|pour)\w*|"
    r"(?:what\s+time|when)\s+(?:is|will|does|did)?\s*(?:the\s+)?(?:rain|it)\s+(?:going\s+to\s+|gonna\s+)?(?:start|begin|stop|end|clear\s*up|let\s*up)|"
    r"(?:what\s+time|when)\s+(?:will\s+it|does\s+it|is\s+it\s+going\s+to)\s+clear\s*up|"
    r"is\s+(?:any\s+)?rain\s+(?:coming|heading|near\s*by|close\s*by|around|approaching|on\s+the\s+way)|"
    r"(?:rain|storm)\w*\s+(?:coming|heading|approaching)\s*(?:our\s+way|towards?\s+us|soon)?|"
    r"(?:will|is)\s+(?:that|the|this|a)\s+storm\s+(?:going\s+to\s+)?hit\s+us|"
    r"(?:storm|rain)\w*.*(?:going\s+to\s+)?hit\s+us|"
    r"chance\s+of\s+(?:rain|showers|snow|storms|thunderstorms)|"
    r"(?:any|more)\s+(?:rain|snow|storms)\b|"
    r"raining|snowing|"
    r"do\s+i\s+need\s+(?:an?\s+)?(?:umbrella|jacket|coat|raincoat)|"
    r"need\s+(?:an?\s+)?umbrella|"
    r"(?:when(?:'s| is)?\s+)?(?:sunset|sunrise|sun\s+set|sun\s+rise)|"
    r"when\s+(?:will\s+it|does\s+it)\s+get\s+dark|"
    r"(?:warmer|colder|cooler|hotter)\s+than\s+yesterday)\b",
    re.IGNORECASE,
)


# Natural forecast questions the route above misses: "is it going to get cold
# tomorrow", "when's the next time it's going to rain", "what's the low
# tonight", "should I wear a jacket". Question-shaped on purpose (same reason
# as above), and never about things indoors or in the kitchen.
_DOW_ALT = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_TEMP_ADJ = (r"(?:cold|colder|chilly|chillier|cool|cooler|hot|hotter|warm|warmer|freezing|frosty|"
             r"nippy|rainy|wet|windy|humid|muggy|sticky)")
_WEATHER_QUESTION_RE = re.compile(
    r"\b(?:"
    # is it going to get cold / will tomorrow be warmer / is Sunday going to be nice out
    r"(?:is|will|was|are)\s+(?:it|tomorrow|tonight|today|the\s+weekend|this\s+weekend|"
    + _DOW_ALT + r")\s+"
    r"(?:(?:going\s+to|gonna|supposed\s+to)\s+)?(?:be\s+|get\s+|stay\s+|turn\s+)?(?:\w+\s+)?"
    r"(?:" + _TEMP_ADJ + r"\b|(?:nice|beautiful)"
    r"(?:\s+(?:out|outside|tomorrow|today|tonight|this|on|weather)\b|\s*[?.!]?\s*$))|"
    r"(?:is|will)\s+it\s+(?:(?:going\s+to|gonna|supposed\s+to)\s+)?"
    r"(?:freeze|frost|rain|snow|storm|warm\s+up|cool\s+(?:down|off))|"
    r"supposed\s+to\s+(?:rain|snow|storm|freeze|be\s+" + _TEMP_ADJ + r"|get\s+" + _TEMP_ADJ + r")|"
    # when's it gonna get cold / when will it warm up / when does it stop being cold
    r"(?:when|what\s+time|what\s+day)\b[^.?]*\bit\b[^.?]*\b(?:" + _TEMP_ADJ
    + r"|warm\s+up|cool\s+(?:down|off)|freez\w*|frost|rain\w*|snow\w*)\b|"
    r"(?:when|what\s+time)\b[^.?]*\bthe\s+(?:cold(?:\s+front)?|cool\s+front|front|heat|freeze|"
    r"heat\s+wave|cold\s+snap)\s+(?:get|arrive|come|hit|roll|move|end|break|start)|"
    r"next\s+(?:time|chance)\b.{0,25}\b(?:rain\w*|snow\w*|storm\w*|freez\w*|frost)|"
    # what's the low tonight / tomorrow's high / how low will it get
    r"(?:the|tonight'?s|tomorrow'?s|today'?s)\s+(?:low|high)s?\s+(?:tonight|tomorrow|today|this|on|for)|"
    r"(?:tonight'?s|tomorrow'?s|today'?s)\s+(?:low|high)s?|"
    r"how\s+(?:low|chilly|cool|cold|hot|warm)\s+(?:is\s+it|will\s+it|does\s+it|it'?s|it'?ll|are\s+we)|"
    r"(?:coldest|warmest|hottest|chilliest)\s+(?:day|night|morning|it|so\s+far)|"
    # jacket / coat / sweater / shorts
    r"(?:do|will|should|would)\s+(?:i|we|you|they|the\s+kids)\s+(?:need|want|wear|bring|take|grab)\s+"
    r"(?:an?\s+|my\s+|a\s+light\s+)?(?:jacket|coat|sweater|hoodie|sweatshirt|layers?|shorts|umbrella|raincoat)|"
    r"(?:will|is)\s+there\s+(?:be\s+|going\s+to\s+be\s+)?(?:a|any)\s+(?:hard\s+)?(?:freeze|frost|rain|storms?)|"
    r"(?:cover|protect|bring\s+in)\s+(?:the|my|our)\s+plants|drip\s+(?:the|my|our)\s+(?:faucets?|pipes)|"
    r"how\s+long\b[^.?]*\b(?:cold|chill\w*|freez\w*|heat|hot|rain\w*)\b|"
    r"stay\s+(?:cold|chilly|hot|warm)|how\s+many\s+degrees|"
    r"feel\s+like\s+(?:out|outside|tonight|tomorrow|this)|"
    r"^\s*(?:any\s+)?(?:rain|snow|storms?)\s+(?:tonight|tomorrow|today|this\s+\w+|on\s+\w+day)\s*[?.!]?\s*$|"
    r"(?:jacket|coat|sweater|shorts|hoodie)\s+weather|warm\s+enough\s+(?:for|to)|"
    # what's tomorrow going to be like / what's it like out / how's tomorrow looking
    r"what(?:'s|\s+is|\s+will)\s+(?:(?:tomorrow|tonight|the\s+weekend)\s+(?:going\s+to\s+|gonna\s+)?"
    r"(?:be\s+)?(?:look\s+)?like|it\s+(?:going\s+to\s+|gonna\s+)?(?:be\s+)?(?:look\s+)?like\s+"
    r"(?:out|outside|tomorrow|tonight|today|this|on))|"
    r"how(?:'s|\s+is|\s+does)\s+(?:tomorrow|tonight|today|the\s+weekend|this\s+weekend|"
    + _DOW_ALT + r")\s+look"
    r")",
    re.IGNORECASE,
)
# Hot, cold and "tomorrow" about something other than the sky.
_NOT_WEATHER_RE = re.compile(
    r"\b(?:inside|in\s+here|in\s+the\s+house|upstairs|downstairs|bedroom|kitchen|oven|fridge|"
    r"freezer|pool|water|coffee|tea|soup|food|cpu|gpu|computer|server|garage|bath|"
    r"calendar|schedule|agenda|meeting|appointment|plans|traffic|commute|medicine|price|stock)\b",
    re.IGNORECASE,
)


def is_weather_question(transcript: str) -> bool:
    """A natural forecast question that the stricter route regex doesn't cover.

    Args:
        transcript: What was heard.

    Returns:
        True for questions like "is it going to get cold tomorrow".
    """
    return bool(_WEATHER_QUESTION_RE.search(transcript)) and not is_not_weather(transcript)


def is_not_weather(transcript: str) -> bool:
    """The oven, the pool, the calendar: hot/cold/tomorrow words that aren't the forecast.

    Args:
        transcript: What was heard.

    Returns:
        True when the question is about something indoors or on the schedule.
    """
    return bool(_NOT_WEATHER_RE.search(transcript))
