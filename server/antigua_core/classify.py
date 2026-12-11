"""Route classification: ROUTE_ORDER and classify().

classify() walks ROUTE_ORDER and returns the first route whose parser
matches; order matters (earlier routes win). The parsers themselves live in
antigua_core/intents/, one module per skill, and are re-exported here so the
pipeline, the servers and the tests import them from one place.
Network-touching cousins live elsewhere: HomeControl.parse_tv() (configured
input labels), route_search_with_llm() (Ollama), and the format_* builders.
"""

import re

from . import household_memory, settings
from . import sports as _sports
from .music_intents import parse_music
from . import ambient, announce, capabilities, presence
from .podcast import parse_podcast

# Intent parsers live in intents/, one module per skill; callers import them
# from there. These are the ones classify itself routes with.
from .intents.commute import parse_commute_request
from .intents.calc import (
    is_calc_request,
)
from .intents.funny_sound import is_funny_sound_request
from .intents.games import parse_game_request
from .intents.climate import parse_climate_request
from .intents.live import (
    parse_air_request,
    parse_hours_request,
    parse_market_request,
)
from .intents.utility import (
    is_help_request,
    parse_ability,
    is_repeat_request,
    parse_mute,
    parse_random,
    parse_spell,
    parse_stopwatch,
    parse_volume_level,
    unsupported_reply,
)
from .intents.govee import (
    parse_govee_request,
)
from .intents.knowledge import (
    parse_knowledge_request,
    show_who_request,
)
from .intents.lists import (
    is_list_query,
    parse_list_add_request,
    parse_list_remove_request,
)
from .intents.memory import (
    _is_medicine_query,
    is_forget_request,
    is_memory_query,
    parse_forget_content,
    parse_remember_request,
)
from .intents.news import (
    extract_news_topic,
    is_news_request,
)
from .intents.recipe import (
    is_bare_recipe_request,
    parse_recipe_request,
)
from .intents.search import (
    is_local_news_query,
    is_search_request,
)
from .intents.recipe import parse_swap_question
from .recipe_subs import table_swap
from .intents.substitution import (
    is_substitution_request,
)
from .intents.time_date import (
    is_time_date_query,
)
from .intents.timers import (
    alarm_missing_time,
    parse_alarm_change,
    parse_pause_request,
    parse_skip_request,
    timer_missing_length,
    parse_add_time_request,
    parse_alarm_request,
    parse_reminder_request,
    parse_snooze_request,
    parse_timer_cancel_request,
    parse_timer_request,
    parse_timer_reset_request,
    parse_timer_status_request,
    reminder_missing_time,
)
from .intents.pineda import parse_pineda_request
from .intents.transcript import (
    detect_display_command,
    is_garbage_transcript,
)
from .intents.research import parse as parse_research_request
from .intents.outlets import parse_outlet_request
from .intents.flights import parse_flight_request
from . import flight_watch
from .intents.security import parse_security_request
from .intents.sysinfo import parse_sysinfo_request
from .intents.shows import parse as parse_show_request
from .intents.movies import parse as parse_movie_request
from .intents.tv import (
    _TV_APP_RE,
    _TV_INPUT_RE,
    _TV_NAMED,
    _TV_RE,
    _TV_SEEK_RE,
    _TV_STATUS_RE,
)
from .intents.volume import (
    parse_volume_request,
)
from .intents.weather import (
    _WEATHER_ROUTE_RE,
    _WEATHER_SIMPLE_RE,
    is_not_weather,
    is_weather_question,
)


# Every route run_pipeline can take, in the order it tests them. This is the
# only place the routing order is written down: tests/test_routing.py asserts
# fixtures against it, so a new skill that quietly steals utterances from an
# older one fails the suite instead of failing in the kitchen.
#
# Phase 2 of PLAN_polish_July27.md makes run_pipeline dispatch on classify().
# Until then classify() *mirrors* run_pipeline's branch order and the two must
# be edited together — that duplication is the whole reason this is one short
# function and not scattered through the pipeline.
ROUTE_ORDER = [
    "garbage",
    # Small fixed-phrase requests (intents/utility.py), each narrow enough to
    # go first: "start a stopwatch", "how do you spell...", "flip a coin",
    # "what can you do", "repeat that".
    "stopwatch",
    "spell",
    "random",
    "help",
    # "Are you able to play music?", "what can you do with the lights?", "do
    # you have a calendar?": answered from capabilities.py.
    "capability",
    "repeat",
    # "Tell the bedroom dinner's ready", "announce that we're leaving": needs
    # announce/tell plus a room from server.yaml's announce: block (or a bare
    # "announce ..."), so "tell me a joke" never gets here.
    "announce",
    # "Who's home?", "is Alex home yet?": ahead of knowledge, which would look
    # up "who's home" on Wikipedia.
    "presence",
    # "Remind me to take out the trash when I get home", "tell Alex to check the
    # mail when he gets home": a reminder for an arrival, not a time. Ahead of
    # memory ("tell...") and reminder_set, which would ask "what time?".
    "arrival_reminder",
    # "Is the internet down?", "why?", "how's the server?", "disk space":
    # each pattern names the internet or the server, so chat stays chat.
    # Ahead of climate/weather ("CPU temperature") and search.
    "sysinfo",
    # Cameras and the front door lock: narrow regexes (a camera or door
    # mention plus a show/lock verb), ahead of Govee so "show me the porch"
    # isn't a light; "the porch light" itself stays Govee's.
    "security",
    # The Matter plugs (Christmas lights) ahead of Govee, whose "the lights"
    # would take "turn on the lights outside"; each pattern names a plug.
    "outlets",
    # Flights: "track United 1234 on Friday" (an airline and number), "what
    # flights are you tracking"; "where's the flight", "when should I leave"
    # only while one is tracked, else they fall through.
    "flights",
    # Govee and the TV are tested before volume/media so "tv volume down"
    # reaches the TV and "tv bar lights" reach Govee; plain "turn it up" still
    # lands on volume because the TV regexes all require a TV mention.
    "govee",
    # Games on the display ("let's play Tetris", "pause the game"): before
    # the display's own commands and well before music, which would search
    # Apple Music for "Tetris". Needs a game's name or "the game", and
    # leaves "play the Tetris theme" to music.
    "game",
    # The kiosk display before the TV, whose input regex would take
    # "switch to the ocean theme"; its own regexes need a display, theme,
    # Pi, quote, phrase or photo mention, and leave "play the ... theme" alone.
    "pineda",
    "tv",
    # Bare "mute" / "unmute": the TV's own regex needs a TV mention.
    "mute",
    # TV show questions ("when's the next episode of Severance", "follow
    # Andor"): every pattern needs an episode/season/show word or a follow
    # verb, and none starts with "play", so the Apple TV and music keep
    # "play the next episode". Ahead of reminders, which would take
    # "remind me when the new season of X comes out".
    "shows",
    # Rain, white noise, fireplace… on the music speakers: before music, which
    # would search Apple Music for "rain sounds" (ambient.py).
    "ambient",
    # Before podcast/music, which would search Apple Music for "a funny sound".
    "funny_sound",
    # Music before volume so "turn the music up" drives the music player;
    # bare "turn it up" has no "music" and still lands on volume.
    # Podcasts first: "play Apple News today" isn't an Apple Music search.
    "podcast",
    "music",
    # "Volume to 3": after music, which owns "music volume 30".
    "volume_set",
    "volume",
    # "Research X", "best price on X", "Houston's weather patterns", "is X
    # worth it": several searches, answered after a one-line ack. Before the
    # thermostat and weather, which would take "climate" and "weather".
    "research",
    # Inside the house (the thermostat), and outside air: before weather,
    # whose temperature regex would answer "temperature inside" with outdoors.
    "climate",
    "air",
    # "What time does H-E-B close" — before time_date's "what time".
    "hours",
    "time_date",
    "weather",
    "display",
    "memory_household",
    "memory_pref",
    "memory_save",
    "memory_forget_content",
    "memory_forget_last",
    "medicine_query",
    "memory_query",
    # Lists come after memory so "remember that..." / "what did I say" are
    # never stolen — the regexes don't overlap, but this keeps the intent
    # ordering readable for whoever edits it next.
    "list_add",
    "list_query",
    "list_remove",
    "timer_add",
    "alarm_skip",
    "timer_cancel",
    "alarm_change",
    "timer_pause",
    "timer_reset",
    "timer_status",
    "snooze",
    "reminder_set",
    "alarm_set",
    "timer_set",
    # "How long to get to Lowe's", "how far is Mom's house" — after the timer
    # block, which owns "how long is left on the pasta timer".
    "commute",
    "sports",
    # Movies ("what's playing tonight", "is Hexed any good", "when is
    # Wicked on digital"): late, so hours ("when does Costco open"), the
    # commute and sports keep theirs; each pattern needs a movie cue.
    "movies",
    # "What's bitcoin at", "how's Apple stock": before calc ("how much is").
    "market",
    "calc",
    "news",
    # "How do I make cheesecake" — before search, which has "recipe for" and
    # "how to make" but would answer with one squashed paragraph.
    "recipe",
    "substitution",
    # "Can you set alarms?", "can you play games?": a plain "can you" no skill
    # above took as a command, about something the registry knows (the strong
    # frames go with "help" above). Same route name; ROUTE_ORDER lists it once.
    # A command nothing above can do ("text Mom", "set the thermostat to 70"):
    # an honest "I can't do that yet" instead of the model saying "Got it".
    "unsupported",
    # People, history and events — before search, which would otherwise take
    # "who was X" with a one-sentence snippet answer. Role and time-sensitive
    # questions ("who is the CEO of…", "latest…") are left to search.
    "knowledge",
    "search",
    "llm",
]


def is_capability_question(transcript: str, weak: bool = False) -> bool:
    """A question about what she can do that the registry can answer."""
    asked = parse_ability(transcript, weak=weak)
    return bool(asked) and capabilities.answer(asked[1], asked[0]) is not None


def classify(transcript: str, *, search_enabled: bool | None = None) -> str:
    """Return the route run_pipeline would take for `transcript`.

    Pure and network-free — no LLM, no SearXNG, no MCP call, no weather
    fetch — so the fixture suite can run anywhere, including on a box with the
    services down. Where a pipeline branch calls something that touches the
    network, this classifies off that branch's guard regex instead:

      * TV input switching: `_TV_INPUT_RE` rather than
        HomeControl.parse_tv(), which also needs the configured input labels.
      * Weather: `_WEATHER_SIMPLE_RE` + location guard rather than
        format_weather_response(), which reads the wttr.in cache.
      * Search: pattern layers only. The LLM router that run_pipeline falls back
        to is deliberately not consulted, so "search" here means "a regex layer
        claimed it". Anything the router *might* claim classifies as "llm".

    Two known divergences from run_pipeline, both pre-existing:

      * The memory follow-up branch (`MEMORY_FOLLOWUP_RE` + `memory.last_topic`) and
        the knowledge follow-up ("was she married?" after "who was Frida
        Kahlo") are state, not properties of the transcript, so neither is
        reachable here.
      * run_pipeline's context-injecting branches (memory_query, news, search)
        fall through rather than returning, so a transcript matching both
        memory_query and a timer would trigger both. classify() reports the
        first match. Phase 2 should resolve that ambiguity in the pipeline
        rather than teach this function to reproduce it.
    """
    if search_enabled is None:
        search_enabled = settings.SEARCH_ENABLED

    if not transcript or is_garbage_transcript(transcript):
        return "garbage"

    if parse_stopwatch(transcript):
        return "stopwatch"
    if parse_spell(transcript):
        return "spell"
    if parse_random(transcript):
        return "random"
    if is_help_request(transcript):
        return "help"
    if is_capability_question(transcript):
        return "capability"
    if is_repeat_request(transcript):
        return "repeat"
    if announce.parse(transcript):
        return "announce"
    if presence.parse_presence_query(transcript):
        return "presence"
    if presence.parse_arrival_reminder(transcript, None):
        return "arrival_reminder"

    if parse_sysinfo_request(transcript):
        return "sysinfo"
    if parse_security_request(transcript):
        return "security"
    if parse_outlet_request(transcript):
        return "outlets"
    if settings.FLIGHTS_ENABLED and (fr := parse_flight_request(transcript)) is not None and (
            fr.kind in ("track", "list", "stop") or flight_watch.has_active()):
        return "flights"
    # Govee before the TV so "tv bar" / "tv lights" aren't swallowed by the TV
    # regex; both before volume so "volume up on the tv" reaches the TV.
    if parse_govee_request(transcript):
        return "govee"
    if parse_game_request(transcript):
        return "game"
    # "Show me who Frida Kahlo was": the answer plus the people card, ahead
    # of the display's own "show me …" (pictures).
    if settings.KNOWLEDGE_ENABLED and show_who_request(transcript):
        return "knowledge"
    if parse_pineda_request(transcript):
        return "pineda"
    if (_TV_APP_RE.search(transcript) or _TV_INPUT_RE.search(transcript)
            or _TV_RE.search(transcript) or _TV_STATUS_RE.search(transcript)
            or (_TV_SEEK_RE.search(transcript) and _TV_NAMED.search(transcript))):
        return "tv"
    if parse_mute(transcript):
        return "mute"
    if settings.SHOWS_ENABLED and (r := parse_show_request(transcript)) and (
            r.title or r.kind in ("list", "news")):
        return "shows"
    # "What's playing tonight" is the movies' (bare "what's playing" stays the
    # music's), and "remind me when X is on digital" isn't a timed reminder.
    if settings.MOVIES_ENABLED and (m := parse_movie_request(transcript)) and m.kind in (
            "playing", "follow", "unfollow"):
        return "movies"

    if ambient.parse(transcript):
        return "ambient"
    if is_funny_sound_request(transcript):
        return "funny_sound"
    if parse_podcast(transcript):
        return "podcast"
    if parse_music(transcript):
        return "music"
    if parse_volume_level(transcript) is not None:
        return "volume_set"
    if parse_volume_request(transcript):
        return "volume"

    # "Research X", "best price on X", "Houston's weather patterns": ahead of
    # the thermostat and weather routes, which would take "climate" and
    # "weather" as theirs.
    if search_enabled and settings.RESEARCH_ENABLED and parse_research_request(transcript):
        return "research"
    if settings.CLIMATE_URL and parse_climate_request(transcript):
        return "climate"
    if settings.LIVE_ENABLED and parse_air_request(transcript):
        return "air"
    if settings.HOURS_ENABLED and settings.COMMUTE_ENABLED and parse_hours_request(transcript):
        return "hours"

    if is_time_date_query(transcript):
        return "time_date"

    if _WEATHER_SIMPLE_RE.search(transcript):
        # Any location — the weather skill fetches the forecast for the city
        # named ("weather in Denver") as readily as for home.
        return "weather"

    if detect_display_command(transcript):
        return "display"

    # "What time did I set my alarm for" is ours, not a memory question.
    if parse_timer_status_request(transcript) and re.search(
            r"\b(?:alarm|timer|reminder)s?\b", transcript, re.IGNORECASE):
        return "timer_status"

    if household_memory.is_household_query(transcript):
        return "memory_household"
    if household_memory.parse_lasting_pref(transcript):
        return "memory_pref"
    if parse_remember_request(transcript):
        return "memory_save"
    if parse_forget_content(transcript):
        return "memory_forget_content"
    if is_forget_request(transcript):
        return "memory_forget_last"
    if _is_medicine_query(transcript):
        return "medicine_query"
    if is_memory_query(transcript):
        return "memory_query"

    if parse_list_add_request(transcript):
        return "list_add"
    if is_list_query(transcript):
        return "list_query"
    if parse_list_remove_request(transcript):
        return "list_remove"

    # Timer block. run_pipeline computes timer/alarm up front but tests the
    # chain in this order, and only looks for an alarm when no timer matched.
    # Add (and take-off) first: "remove 2 minutes from the timer" isn't a
    # cancel. Skip before cancel: "turn off my alarm for tomorrow" sits out
    # one day of a repeating alarm. Change before reset: "reset my alarm to 7".
    if parse_add_time_request(transcript):
        return "timer_add"
    if parse_skip_request(transcript):
        return "alarm_skip"
    if parse_timer_cancel_request(transcript):
        return "timer_cancel"
    if parse_alarm_change(transcript):
        return "alarm_change"
    if parse_pause_request(transcript):
        return "timer_pause"
    if parse_timer_reset_request(transcript) is not None:
        return "timer_reset"
    if parse_timer_status_request(transcript):
        return "timer_status"
    if parse_snooze_request(transcript):
        return "snooze"
    # Reminders before alarms/timers: "remind me ... at 9" carries an action
    # phrase and should not be reduced to a bare alarm. An under-specified one
    # ("remind me ... tomorrow") also routes here — the handler asks the time.
    if parse_reminder_request(transcript) or reminder_missing_time(transcript):
        return "reminder_set"
    # No time / no length: the handler asks "for what time?" / "for how long?"
    if parse_alarm_request(transcript) or alarm_missing_time(transcript):
        return "alarm_set"
    if parse_timer_request(transcript) or timer_missing_length(transcript) is not None:
        return "timer_set"

    if settings.COMMUTE_ENABLED and parse_commute_request(transcript):
        return "commute"

    # Broader weather phrasings ("do I need an umbrella", "colder than
    # yesterday", "when's sunset") — after the imperative-shaped routes above so
    # "remind me to bring an umbrella" stays a memory.
    if (_WEATHER_ROUTE_RE.search(transcript) or is_weather_question(transcript)) \
            and not is_not_weather(transcript):
        return "weather"

    # NFL / MLB / NBA / MLS / F1 scores, results, next game, record —
    # resolve_team()/is_f1_query() are pure/offline (static alias table), so
    # this can run unconditionally before the live-event search block below,
    # claiming anything these 5 leagues can answer deterministically. A
    # sports-verb word is required alongside a team/F1 mention so a casual
    # mention ("I met a Texans fan yesterday") doesn't get claimed.
    if _sports.is_sports_query(transcript):
        return "sports"

    if settings.MOVIES_ENABLED and parse_movie_request(transcript):
        return "movies"

    if settings.LIVE_ENABLED and parse_market_request(transcript):
        return "market"

    # Arithmetic / unit / temperature conversion — deterministic, offline, and
    # answered by calc.answer(). After weather/timers/memory so "add 5 minutes"
    # and "colder than yesterday" are already claimed; a miss here falls to the
    # LLM exactly as before.
    if is_calc_request(transcript):
        return "calc"

    # Topic-form requests ("news about ukraine") are news even when the intent
    # regex misses — extract_news_topic() is the filter the RSS path applies.
    if (is_news_request(transcript) or extract_news_topic(transcript)) \
            and not is_local_news_query(transcript):
        return "news"

    if search_enabled and settings.RECIPE_ENABLED and (
            parse_recipe_request(transcript) or is_bare_recipe_request(transcript)):
        return "recipe"
    if search_enabled:
        if is_substitution_request(transcript):
            return "substitution"
    # "Can I use olive oil instead of butter?" the curated table answers,
    # search or not (recipe_subs.table_swap).
    swap = parse_swap_question(transcript)
    if swap and table_swap(*swap):
        return "substitution"
    if is_capability_question(transcript, weak=True):
        return "capability"
    if unsupported_reply(transcript):
        return "unsupported"
    if settings.KNOWLEDGE_ENABLED and parse_knowledge_request(transcript):
        return "knowledge"
    if search_enabled:
        if is_search_request(transcript):
            return "search"

    return "llm"
