"""What Antigua can and can't do, written down once.

Before this, five places described her skills and none of them agreed: the
"what can you do" sentence, the system prompt, the "can't do that yet"
patterns, SKILLS.md and ANTIGUA_SKILLS/. This module is the one list. The
help reply and the "can't" replies are built from it, and
tests/test_capabilities.py fails when a route or a pre-routing handler has no
entry here, so a new skill can't ship without saying what it is.

Each Capability says:
  routes    the classify() routes (and turn_timing.set_route labels) it owns
  pre       pipeline.BEFORE_ROUTING handlers it owns, by function name
  does      what it does, as a verb phrase that follows "I can"
  examples  phrases that work; the test checks each one routes here
  limits    ids of LIMITS entries in its area (what it can't do)
  where     "" = wherever she hears you; else where it lives ("the kitchen display")
  needs     the pipeline.Backend field it runs on; None = always there
  overview  (verb, object) for "what can you do"; objects sharing a verb are
            joined ("play music, podcasts and games"); () = left out of it
  domain    words that put a request in its area. A command no skill claimed
            that names one isn't refused: see near_miss()
  act       whether a near-miss she can reword is run (True: playing music,
            switching a plug, a card on the display) or only gets the phrasing
            to say (False: locks, announcements, memory)

Nothing here is a regex the router uses: routing stays in classify.py and the
intents. The one exception is LIMITS, the patterns behind the honest "can't"
(they used to be utility._CANT and keep its order and wording).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Capability:
    id: str
    name: str
    does: str
    routes: tuple[str, ...] = ()
    pre: tuple[str, ...] = ()  # pre-routing handlers, as pre_key() names them
    examples: tuple[str, ...] = ()
    limits: tuple[str, ...] = ()
    where: str = ""
    needs: str | None = None
    overview: tuple[str, str] = ()
    domain: re.Pattern | None = None
    act: bool = True


@dataclass(frozen=True)
class Limit:
    """Something she can't do, and the sentence she says about it.

    `pattern` is tested against requests no skill claimed (see
    utility.unsupported_reply). `skill` is the capability it belongs to, or
    None for things outside every skill (email, calls, buying)."""
    id: str
    pattern: re.Pattern
    reply: str
    skill: str | None = None


CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        "timers", "Timers, alarms and reminders",
        "set, check, pause and cancel timers, alarms and reminders",
        routes=("timer_set", "timer_add", "timer_cancel", "timer_pause", "timer_reset",
                "timer_status", "alarm_set", "alarm_change", "alarm_skip", "snooze",
                "reminder_set"),
        pre=("timers.handle_ringing", "timers.handle_pending_reminder", "timers.handle_pending_set",
             "timers.handle_pending_timer_choice"),
        examples=("set a timer for 10 minutes", "set an alarm for 6:30 tomorrow",
                  "remind me to call the vet at 3 pm", "how much time is left on the timer"),
        overview=("set", "timers, alarms and reminders"),
        domain=re.compile(r"\b(?:timers?|alarms?|reminders?|wake\s+me)\b", re.I)),
    Capability(
        "music", "Music",
        "play artists, albums, songs and playlists, skip and change the volume, and "
        "tell you what song or record is playing",
        routes=("music", "volume", "volume_set", "mute"),
        pre=("media.handle_music_correction",),
        examples=("play some Norah Jones", "next song", "turn it down", "what song is this"),
        needs="music",
        overview=("play", "music"),
        domain=re.compile(r"\b(?:music|songs?|playlists?|albums?|artists?|tunes|radio)\b", re.I)),
    Capability(
        "podcast", "Podcasts",
        "play the day's news podcast episode",
        routes=("podcast",),
        pre=("media.handle_pending_podcast",),
        examples=("play Up First",),
        needs="music",
        overview=("play", "podcasts"),
        domain=re.compile(r"\bpodcasts?\b", re.I)),
    Capability(
        "ambient", "Ambient sounds",
        "play rain, thunderstorms, ocean waves, a fireplace, forest, night, jungle, city, library or "
        "coffee shop sounds, white, pink and brown noise, or calming music for dogs, nonstop until "
        "you stop them or for a set time",
        routes=("ambient",),
        examples=("make rain sounds", "play white noise for an hour"),
        needs="music",
        overview=("play", "rain and other relaxing sounds"),
        domain=re.compile(r"\b(?:white|pink|brown)\s+noise\b|\b(?:rain|ocean|fireplace|nature|sleep|ambient)\s+sounds?\b", re.I)),
    Capability(
        "news", "News headlines",
        "read you the top headlines, by topic or source, and more on a story",
        routes=("news",),
        examples=("what's the news", "any tech news"),
        overview=("tell you", "the news"),
        domain=re.compile(r"\b(?:news|headlines?)\b", re.I)),
    Capability(
        "weather", "Weather",
        "tell you the weather and forecast here or in any city, when rain is coming (and say so on its own), and show the radar",
        routes=("weather",),
        examples=("what's the weather", "will it rain tomorrow", "what's the weather in Denver"),
        needs="weather_provider",
        overview=("tell you", "the weather"),
        domain=re.compile(r"\b(?:weather|forecast|rain(?:ing)?|radar)\b", re.I)),
    Capability(
        "air", "Air quality and pollen",
        "tell you the air quality and pollen here",
        routes=("air",),
        examples=("what's the air quality",),
        domain=re.compile(r"\b(?:air\s+quality|pollen)\b", re.I)),
    Capability(
        "climate", "Thermostat readings",
        "read the thermostat: the temperature and humidity inside, the setpoint and what the AC "
        "is doing, and switch windows-open mode on and off",
        routes=("climate",),
        examples=("what's the temperature inside", "is the AC on", "I'm gonna open the windows"),
        limits=("thermostat",),
        domain=re.compile(r"\b(?:indoor\s+temperature|humidity|windows?\s+(?:open\s+)?mode)\b", re.I)),
    Capability(
        "time_date", "Time and date",
        "tell you the time anywhere, the date, sunrise and sunset, holidays, and how long until a day",
        routes=("time_date",),
        examples=("what time is it in Tokyo", "how many days until Christmas")),
    Capability(
        "calc", "Math and conversions",
        "do math, unit conversions, tips and currency",
        routes=("calc",),
        examples=("what's 15 percent of 80", "how many cups in a gallon"),
        domain=re.compile(r"\b(?:math|conversions?|convert|currency|exchange\s+rates?)\b", re.I)),
    Capability(
        "commute", "Drive times, directions and places",
        "tell you drive times and traffic from home, put directions on the display, and give "
        "a place's address or phone number",
        routes=("commute", "map", "place_followup"),
        pre=("commute.handle_pending",),
        examples=("how far is the airport", "how's traffic to downtown"),
        needs="commute",
        overview=("tell you", "drive times"),
        domain=re.compile(r"\b(?:traffic|directions|drive\s+times?|commute)\b", re.I)),
    Capability(
        "hours", "Store hours",
        "tell you whether a store or restaurant is open, and its hours",
        routes=("hours",),
        examples=("is the store open", "when does Costco close"),
        domain=re.compile(r"\b(?:store\s+hours|opening\s+hours|business\s+hours)\b", re.I)),
    Capability(
        "market", "Markets",
        "tell you stock, index and crypto prices",
        routes=("market",),
        examples=("how's the S&P", "what's bitcoin at"),
        domain=re.compile(r"\b(?:stocks?|stock\s+market|crypto|bitcoin)\b", re.I)),
    Capability(
        "sports", "Sports",
        "tell you scores and schedules",
        routes=("sports",),
        examples=("did the Astros win", "is the Astros game on"),
        needs="sports_provider",
        overview=("tell you", "scores"),
        domain=re.compile(r"\b(?:sports|scores?)\b", re.I)),
    Capability(
        "movies", "Movies",
        "tell you showtimes nearby, estimate ticket prices, give reviews, and show movie cards on the display",
        routes=("movies", "movie_followup"),
        examples=("what's playing at the movies",),
        overview=("tell you", "showtimes"),
        domain=re.compile(r"\b(?:movies?|showtimes?|cinema|theaters?)\b", re.I)),
    Capability(
        "shows", "TV shows",
        "tell you when a show's next episode is and where it's streaming, and follow shows for you",
        routes=("shows", "show_followup"),
        examples=("when is the next episode of Severance",),
        domain=re.compile(r"\b(?:tv\s+shows?|episodes?|series)\b", re.I)),
    Capability(
        "tv", "Living room TV",
        "turn the living room TV on and off, switch inputs, change the volume, tell you what's on, and skip or rewind",
        routes=("tv",),
        examples=("turn off the TV",),
        needs="home",
        overview=("control", "the TV"),
        domain=re.compile(r"\b(?:tv|television|apple\s+tv|roku)\b", re.I)),
    Capability(
        "lights", "Lights",
        "turn the lights on and off, dim them, and set colors and scenes",
        routes=("govee",),
        examples=("dim the lights",),
        needs="home",
        overview=("control", "the lights"),
        domain=re.compile(r"(?<!christmas\s)(?<!holiday\s)(?<!yard\s)(?<!outside\s)\blights?\b|\blamps?\b", re.I)),
    Capability(
        "outlets", "Smart plugs",
        "turn the smart plugs on and off: the Christmas tree, the garlands and the yard lights",
        routes=("outlets",),
        examples=("turn on the christmas lights",),
        overview=("control", "the Christmas lights"),
        domain=re.compile(r"\b(?:outlets?|plugs?|garlands?|christmas\s+(?:lights?|tree)|holiday\s+lights?)\b", re.I)),
    Capability(
        "flights", "Flight tracking",
        "track a flight by its number, even days ahead, and call out taxiing, takeoff, "
        "descent and landing with the landing time, and when to leave for a pickup at Bush or Hobby",
        routes=("flights",),
        pre=("flights.handle_pending_bags",),
        examples=("track United 1234 on Friday", "what flights are you tracking"),
        overview=("track", "flights"),
        domain=re.compile(r"\b(?:flights?|plane|land(?:s|ing)?|pick\s+(?:them|him|her)\s+up)\b", re.I)),
    Capability(
        "voice_training", "Recognizing your voice",
        "learn to recognize someone's voice in a three-minute guided session, so she knows who's "
        "talking and hears them better from across the room; improve it, rename it or remove it; "
        "and record someone's voice so she can speak in it (a QR code on the display opens a "
        "guided reading on their phone, at the kitchen mic)",
        pre=("voice_training.handle",),
        examples=("improve voice recognition", "who am I", "train my voice"),
        needs="voice_trainer",
        overview=("learn", "your voice"),
        domain=re.compile(r"\b(?:my\s+voice|voice\s+(?:training|profiles?)|recogni[sz]e\s+(?:me|my))\b", re.I)),
    Capability(
        "voice_switch", "Switching voices",
        "speak in another household member's recorded voice, with that person's sense of humour, "
        "for the whole house from then on (it becomes the house voice); "
        "say which voices there are and whose this is. A newly recorded voice is offered once it's ready",
        pre=("voices.handle_offer", "voices.handle_switch"),
        examples=("what voices do you have", "go back to your normal voice"),
        overview=("switch", "voices"),
        domain=re.compile(r"\b(?:voices|(?:whose|switch|change|normal|usual)\s+(?:your\s+)?voice)\b", re.I)),
    Capability(
        "security", "Cameras and the front door",
        "show the cameras on the display, tell you who's at the door, and lock the front door",
        routes=("security",),
        examples=("show the front door camera", "lock the front door"),
        limits=("garage",),
        needs="security",
        overview=("show you", "the cameras"),
        domain=re.compile(r"\b(?:cameras?|doorbell|front\s+door|(?:un)?locks?)\b", re.I),
        act=False),
    Capability(
        "display", "The kitchen display",
        "put pictures, the photo clock, people, charts and the dashboard on the kitchen display, "
        "and turn the screen",
        routes=("pineda", "display", "chart"),
        pre=("display.handle_screen_turn", "display.handle_pair_code",
             "display.handle_clock_mode", "images.handle_nav",
             "display.handle_pending_reboot"),
        examples=("show me pictures of puppies",),
        limits=("memo",),
        where="the kitchen display",
        needs="pineda",
        overview=("control", "the kitchen display"),
        domain=re.compile(r"\b(?:display|screen|photo\s+clock|pictures?|photos?)\b", re.I)),
    Capability(
        "games", "Games",
        "play Tetris on the kitchen display, one or two players, with the controller",
        routes=("game",),
        pre=("games.handle_bare",),
        examples=("play tetris",),
        where="the kitchen display",
        needs="pineda",
        overview=("play", "games"),
        domain=re.compile(r"\btetris\b|\b(?:play|start|launch|open)\s+(?:a\s+|some\s+|the\s+)?(?:video\s+)?games?\b", re.I)),
    Capability(
        "recipes", "Recipes and cooking",
        "find real recipes, read them step by step, scale them, keep favorites, suggest "
        "substitutions, and walk you through how-to guides",
        routes=("recipe", "substitution"),
        pre=("recipe.handle_display", "recipe_favorites.handle_box", "recipe.handle_dish",
             "recipe.handle_pick", "howto.handle", "recipe.handle_session"),
        examples=("how do I make cheesecake", "what can I use instead of buttermilk"),
        overview=("read you", "recipes step by step"),
        domain=re.compile(r"\b(?:recipes?|cook(?:ing)?|bake|baking)\b", re.I)),
    Capability(
        "phone", "Sending to your phone",
        "send a recipe or a list to your phone",
        pre=("send_to_phone.handle",),
        examples=("send my grocery list to my phone",),
        domain=re.compile(r"\b(?:to|on)\s+(?:my|your|his|her|their)\s+phone\b|\blocalsend\b", re.I)),
    Capability(
        "lists", "Lists",
        "keep shopping and to-do lists, and read them back",
        routes=("list_add", "list_query", "list_remove"),
        examples=("add milk to the shopping list", "take eggs off the grocery list"),
        overview=("keep", "shopping lists"),
        domain=re.compile(r"\blists?\b", re.I)),
    Capability(
        "memory", "Household memory",
        "remember facts, preferences and when someone last did something, and forget them when you ask",
        routes=("memory_household", "memory_pref", "memory_save", "memory_forget_content",
                "memory_forget_last", "medicine_query", "memory_query"),
        pre=("memory.handle_pending",),
        examples=("remember the wifi password is fish",),
        overview=("remember", "things for you"),
        domain=re.compile(r"\bremember\b", re.I),
        act=False),
    Capability(
        "presence", "Who's home",
        "tell you who's home, and remind someone of something when they get home",
        routes=("presence", "arrival_reminder"),
        examples=("who's home",),
        needs="presence",
        domain=re.compile(r"\bwho(?:\'s|\s+is)\s+home\b", re.I)),
    Capability(
        "announce", "Announcements",
        "say a message on another room's speaker",
        routes=("announce",),
        examples=("announce dinner is ready",),
        domain=re.compile(r"\bannounce\b", re.I),
        act=False),
    Capability(
        "knowledge", "People, history and events",
        "answer questions about people, places, history and events, tell you who holds a role, "
        "and show a person's card on the display",
        routes=("knowledge", "role", "age", "profile_display"),
        examples=("who was Ada Lovelace",),
        needs="knowledge"),
    Capability(
        "search", "Questions",
        "answer questions from a live web search",
        routes=("search",),
        examples=("who is the CEO of Apple",),
        needs="searxng",
        overview=("answer", "questions")),
    Capability(
        "research", "Research",
        "take on a bigger question, look into it, and come back with the answer",
        routes=("research",),
        examples=("research the best time to plant tomatoes",),
        domain=re.compile(r"\bresearch\b", re.I)),
    Capability(
        "sysinfo", "About herself",
        "tell you what I run on, how the servers are doing, and how much power my answers use",
        routes=("sysinfo",),
        examples=("what model are you", "how much power have you used")),
    Capability(
        "odds", "The stopwatch, spelling and dice",
        "run a stopwatch, spell words, flip a coin, roll dice and pick random numbers",
        routes=("stopwatch", "spell", "random"),
        examples=("start a stopwatch", "flip a coin", "how do you spell necessary"),
        domain=re.compile(r"\bstop\s?watch\b", re.I)),
    Capability(
        "repeat", "Repeat after me",
        "say back exactly what you say, after \"repeat after me\"",
        pre=("repeat_after_me.handle", "repeat_after_me.handle_pending"),
        examples=("repeat after me", "repeat after me: good morning, sunshine")),
    Capability(
        "funny_sound", "Funny sounds",
        "play a funny sound",
        routes=("funny_sound",),
        examples=("make a funny sound",)),
    Capability(
        "conversation", "Conversation",
        "chat, tell jokes, and keep a back-and-forth going without the wake word",
        routes=("llm",),
        examples=("tell me a joke",)),
)

# Routes that are about the conversation itself, not a skill.
INTERNAL_ROUTES = frozenset({"garbage", "help", "capability", "repeat", "unsupported"})


# The patterns behind "I can't ...", tested in this order, against commands
# no skill claimed. Wording kept from utility._CANT (tests pin it).
LIMITS: tuple[Limit, ...] = (
    Limit("calendar", re.compile(r"\b(?:calendar|meeting|appointment)s?\b", re.I),
          "I can't see your calendar."),
    Limit("email", re.compile(r"\b(?:e-?mails?|inbox)\b", re.I),
          "I can't read or send email."),
    Limit("messages", re.compile(
        r"^(?:please\s+)?(?:text|message|call|phone|facetime|dial|ring)\s+(?!it\b|that\b|this\b|me\b)\w|"
        r"\bsend\s+(?:a\s+)?(?:text|message)\b|\b(?:phone\s+calls?|text\s+messages?|make\s+calls?)\b", re.I),
          "I can't send messages or make calls."),
    Limit("thermostat", re.compile(
        r"\b(?:thermostat|air\s+conditioning|the\s+a\.?c\.?|the\s+heat(?:er|ing)?)\b", re.I),
          "I can't change the thermostat. The AC controller sets it on its own every half hour.",
          skill="climate"),
    Limit("buying", re.compile(r"\b(?:order|buy|purchase)\s+(?!to\b|of\b|by\b)\w", re.I),
          "I can't order or buy things."),
    Limit("garage", re.compile(r"\bgarage\b(?!\s+(?:camera|cam)\b)", re.I),
          "I can't open or close the garage door.", skill="security"),
    Limit("packages", re.compile(r"\b(?:packages?|parcels?|shipments?|deliver(?:y|ies))\b", re.I),
          "I can't track packages."),
    Limit("memo", re.compile(r"\b(?:voice\s+)?memos?\b", re.I),
          "I can't record memos by voice. They're on the kitchen display, under Memos.",
          skill="display"),
)


# ── Lookups ──────────────────────────────────────────────────────────────────

_BY_ID = {c.id: c for c in CAPABILITIES}
_BY_ROUTE = {r: c for c in CAPABILITIES for r in c.routes}
_BY_PRE = {h: c for c in CAPABILITIES for h in c.pre}
_LIMITS_BY_ID = {lim.id: lim for lim in LIMITS}


def get(cap_id: str) -> Capability:
    return _BY_ID[cap_id]


def for_route(route: str) -> Capability | None:
    return _BY_ROUTE.get(route)


def pre_key(handler: Callable[..., object]) -> str:
    """Name a pre-routing handler the way ``Capability.pre`` does: "recipe.handle_pick".

    Args:
        handler: The handler function.

    Returns:
        Its module's last name and its own name.
    """
    return f"{handler.__module__.rsplit('.', 1)[-1]}.{handler.__name__}"


def for_pre_handler(name: str) -> Capability | None:
    return _BY_PRE.get(name)


def limit(limit_id: str) -> Limit:
    return _LIMITS_BY_ID[limit_id]


def near_miss(text: str) -> Capability | None:
    """The capability whose area a request names ("start playing music",
    "can you set alarms"), or None. Only asked about commands no skill
    claimed, so a match means the skill missed this phrasing."""
    for c in CAPABILITIES:
        if c.domain is not None and c.domain.search(text):
            return c
    return None


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2}


def suggestion(cap: Capability, text: str) -> str:
    """What to say instead of "I can't": how to ask this skill, using the
    example closest to what was said. It doesn't claim the exact request
    works ("turn on the bedroom TV" when there's one TV), only the skill."""
    said = _words(text)
    example = max(cap.examples, key=lambda e: len(_words(e) & said))
    name = cap.name[0].lower() + cap.name[1:] if cap.name[1:2].islower() else cap.name
    return f"I'm not sure how to do that one. For {name}, you can say: {example}."


def limit_for(text: str) -> Limit | None:
    for lim in LIMITS:
        if lim.pattern.search(text):
            return lim
    return None


def answer(target: str, kind: str = "yes_no", backend=None) -> str | None:
    """Answer "can you <target>?" from the registry, or None when it doesn't
    know (the model takes it, with the capability list in its prompt).

    kind "yes_no": "are you able to play music" -> "Yes, I can ...".
    kind "what":   "what can you do with music" -> "I can ...".
    kind "have":   "do you have a calendar": only a LIMITS entry answers it,
                   so "do you have a favorite song" stays conversation.
    """
    lim = limit_for(target)
    if lim is not None:
        return f"No, {lim.reply}" if kind != "what" else lim.reply
    if kind == "have":
        return None
    cap = near_miss(target)
    if cap is None:
        return None
    if not available(cap, backend):
        return "Not from this server. That one needs the main server."
    said = _words(target)
    example = max(cap.examples, key=lambda e: len(_words(e) & said))
    lead = "I can" if kind == "what" else "Yes, I can"
    return f"{lead} {cap.does}. Just say: {example}."


# The model never sees a request a skill handled, so what it needs is the list
# of what the skills cover (so it neither refuses those nor claims to have
# done them) and what nobody can do. Built once per host from what it has; the
# same text every turn keeps Ollama's prefix cache warm.
def prompt_block(backend=None) -> str:
    names = [c.name[0].lower() + c.name[1:] if c.name[1:2].islower() else c.name
             for c in CAPABILITIES
             if c.id not in _NOT_IN_PROMPT and available(c, backend)]
    cant = sorted({lim.reply.removeprefix("I can't ").split(".")[0] for lim in LIMITS})
    return (
        "YOUR SKILLS\n"
        "Code handles these before you see a request: " + "; ".join(names) + ".\n"
        "If you're asked to do or show one of these (play, set, turn on, show me...), it was "
        "NOT done: never say it's done or that you can't. In one sentence, ask them to say it "
        "again plainly (\"play\" and an artist, \"show me\" and what to show). \"Show me\" and "
        "just a name: ask if they mean the movie (\"show me reviews for\" it) or the person "
        "(\"who is\" them). Questions you answer as usual, and you yourself can chat, explain, "
        "tell jokes and stories, and write short poems.\n"
        "Nobody here can " + "; ".join(cant) + ".")


# Left out of the prompt's list: the model itself, or too small to matter there.
_NOT_IN_PROMPT = {"conversation", "search", "sysinfo", "odds", "funny_sound"}


def available(cap: Capability, backend) -> bool:
    """Whether this host can run it: its Backend field is set (or it needs none)."""
    return cap.needs is None or backend is None or getattr(backend, cap.needs, None) is not None


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def help_text(backend=None) -> str:
    """The spoken "what can you do": every overview this host can back up,
    objects grouped under their verb in first-seen order."""
    groups: dict[str, list[str]] = {}
    for c in CAPABILITIES:
        if c.overview and available(c, backend):
            verb, obj = c.overview
            groups.setdefault(verb, []).append(obj)
    if not groups:
        return "I can answer questions. Just ask."
    clauses = [f"{verb} {_join(objs)}" for verb, objs in groups.items()]
    body = clauses[0] if len(clauses) == 1 else ", ".join(clauses[:-1]) + ", and " + clauses[-1]
    return f"I can {body}. Just ask."


# ── SKILLS.md ────────────────────────────────────────────────────────────────

MD_BEGIN = "<!-- capabilities:begin (generated: python3 server/antigua_core/capabilities.py) -->"
MD_END = "<!-- capabilities:end -->"


def markdown() -> str:
    """The "At a glance" table in SKILLS.md; test_capabilities.py fails when
    the file's copy differs, so the doc can't drift from the registry again."""
    rows = ["| Skill | What it does | Try | Limits |", "|---|---|---|---|"]
    for c in CAPABILITIES:
        does = c.does[0].upper() + c.does[1:]
        cant = " ".join(limit(lim).reply for lim in c.limits)
        rows.append(f"| {c.name} | {does}. | \"{c.examples[0]}\" | {cant} |")
    outside = " ".join(lim.reply for lim in LIMITS if lim.skill is None)
    return "\n".join([MD_BEGIN, "## At a glance", "", *rows, "",
                      f"Outside every skill: {outside}", MD_END])


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else None
    if path is None:
        print(markdown())
    else:   # rewrite the generated block in place
        from pathlib import Path
        text = Path(path).read_text()
        start, end = text.index(MD_BEGIN), text.index(MD_END) + len(MD_END)
        Path(path).write_text(text[:start] + markdown() + text[end:])
