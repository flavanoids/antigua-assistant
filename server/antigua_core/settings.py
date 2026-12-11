"""Runtime settings shared by antigua_core modules.

Each server (primary and fallback) calls configure(cfg) at startup with its
parsed server.yaml. Core modules read these attributes at call time (never at
import time), so configure() may run after imports.

mqtt_publish is a hook: the server assigns its own publisher so core modules
can emit events without importing server code. Default is a no-op, which is
also what the tests want — the routing suite runs with every service down.
"""

import copy
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("antigua_core")

# Repo root (server/antigua_core/ -> repo)
BASE_DIR = Path(__file__).parent.parent.parent
# Runtime state (memories, lists, timers, caches). ANTIGUA_DATA_DIR moves it
# all at once; the test suites point it at a temp dir so they never touch the
# live files.
DATA_DIR = Path(os.environ.get("ANTIGUA_DATA_DIR") or BASE_DIR / "data")


def local_or_example(path) -> Path:
    """Return path, or its tracked `.example` sibling when the local file is
    missing (a fresh clone). server.yaml -> server.example.yaml,
    system_prompt.txt -> system_prompt.example.txt. Real household values live
    only in the git-ignored local files."""
    path = Path(path)
    if path.exists():
        return path
    example = path.with_name(f"{path.stem}.example{path.suffix}")
    if example.exists():
        log.warning("%s not found — using %s", path.name, example.name)
        return example
    return path

# ── Weather ──────────────────────────────────────────────────────────────────
# Neutral placeholders (New York City); the real home point comes from
# server.yaml's weather: block.
DEFAULT_WEATHER_LOCATION = "10001"
WEATHER_TTL = 900
NWS_LAT = 40.713
NWS_LON = -74.006
NWS_ALERTS_TTL = 600
# Open-Meteo home point + spoken-answer tuning knobs.
WEATHER_HOME_LAT = 40.713
WEATHER_HOME_LON = -74.006
WEATHER_HOME_TZ = "America/New_York"
WEATHER_TIMEOUT = 4                 # fail fast rather than stall TTS
WEATHER_RAIN_LIKELY_PCT = 50       # >= this: "yes / likely"
WEATHER_RAIN_SLIGHT_PCT = 20       # >= this: "maybe / slight chance"
WEATHER_JACKET_BELOW_F = 58        # feels-like below this: suggest a jacket
WEATHER_NOTABLE_WIND_MPH = 20      # only mention wind unprompted above this
WEATHER_PREWARM_CITIES: list = []
WEATHER_SEVERE_ALERTS = True       # speak new Severe/Extreme NWS alerts unprompted
WEATHER_RAIN_ALERTS = True         # say rain is coming / has started (radar.RainWatch)
WEATHER_RAIN_ALERT_HOURS = "07:00-22:00"
WEATHER_RAIN_ALERT_LEAD_MIN = 30   # heads-up when rain is due within this

# ── Calc (currency conversion) ──────────────────────────────────────────────
CALC_CURRENCY_ENABLED = True
CALC_CURRENCY_TTL = 21600          # ECB publishes once per business day
CALC_CURRENCY_BASE = "USD"         # prewarmed table; other bases fetched on demand
CALC_CURRENCY_TIMEOUT = 4

# ── Sports scores ────────────────────────────────────────────────────────────
SPORTS_ENABLED = True
SPORTS_LIVE_TTL = 60               # scoreboard cache — live games move fast
SPORTS_TEAM_TTL = 300              # team record/schedule cache
SPORTS_F1_TTL = 300                # F1 scoreboard cache
SPORTS_TIMEOUT = 4                 # fail fast rather than stall TTS

# ── TV shows (TVmaze, no key; antigua_core/shows.py) ───────────────────────
SHOWS_ENABLED = True
SHOWS_TTL = 21600                  # show/season/next-episode cache
SHOWS_TIMEOUT = 5
SHOWS_FOLLOWS_PATH = DATA_DIR / "shows_followed.json"
SHOWS_CHECK_HOURS = 6              # followed shows re-checked this often

# ── Movies (preferences only until the movie half lands) ────────────────────
# Theaters, radius and the typical price table, straight from server.yaml's
# movies: block. See the movies and TV design notes.
MOVIES: dict = {}
MOVIES_ENABLED = True               # off by itself without a TMDB key in MEDIA_ENV_FILE
MEDIA_ENV_FILE = Path("/etc/antigua/media.env")   # TMDB_READ_TOKEN, OMDB_API_KEY, API_CINEMA_KEY
MOVIES_WATCHLIST_PATH = DATA_DIR / "movies_watchlist.json"

# ── Flights ─────────────────────────────────────────────────────────────────
# "Track United 1234 on Friday": spoken milestones, landing ETA and, for a
# flight landing at a home airport, when to leave. server.yaml flights:
# block. See the flight tracker design notes.
FLIGHTS_ENABLED = True
# Talk turns use the short chat prompt (prompts.py); False = the full prompt, as before.
CHAT_PROMPT = False   # on after the Phase 3 blind A/B (server.yaml ollama.chat_prompt)
FLIGHTS_HOME_AIRPORTS = ("IAH", "HOU")
FLIGHTS_PATH = DATA_DIR / "flights.json"

# ── Commute (drive times from home; antigua_core/commute.py) ────────────────
COMMUTE_ENABLED = True
# Home + favorites (people's houses, work). Git-ignored and chmod 600 — the
# tracked places.example.yaml is only a template and is never read.
COMMUTE_PLACES_PATH = BASE_DIR / "server" / "config" / "places.yaml"
COMMUTE_PHOTON_URL = "https://photon.komoot.io"
COMMUTE_OSRM_URL = "https://router.project-osrm.org"   # used when there's no TomTom key
COMMUTE_TRANSTAR = True            # Houston TranStar speeds + incidents on the route
COMMUTE_SEARCH_RADIUS_KM = 35      # businesses farther than this aren't "near you"
COMMUTE_UNUSUAL_MIN_MINUTES = 5    # slower than usual by at least this much...
COMMUTE_UNUSUAL_PCT = 20           # ...and by at least this share of the usual time
COMMUTE_TIMEOUT = 5
COMMUTE_AREA_RADIUS_KM = 12        # "how's traffic" covers this far around home
COMMUTE_ROAD_ALIASES: dict = {}    # spoken -> OSM road name, e.g. {"the beltway": "sam houston"}

# ── LocalSend (LAN file and direction delivery; antigua_core/localsend.py) ─────
LOCALSEND_ENABLED = True
LOCALSEND_TARGET_IP = ""             # fixed IP of the phone; or...
LOCALSEND_TARGET_ALIAS = ""          # ...its name in the LocalSend app, found by multicast
LOCALSEND_INTERFACE = ""             # LAN address to multicast from; "" = the default route's
LOCALSEND_PORT = 53317               # default LocalSend v2 port
LOCALSEND_ALIAS = "Antigua"          # how Antigua appears on the phone
LOCALSEND_TIMEOUT = 4
LOCALSEND_ACCEPT_TIMEOUT = 120       # wait this long for Accept when Quick Save is off
LOCALSEND_AUTO_SEND = True           # directions to a store also go to the phone when it answers
# Phone route-map basemap: USGS National Map (public domain, US only, no key). "" = plain.
COMMUTE_MAP_TILES = "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}"
COMMUTE_MAP_ATTRIBUTION = "USGS The National Map"

# ── Follow-up focus (focus.py): what "they" / "it" means in the next turn ───
FOCUS_PLACE_TTL = 600              # "when do they close" up to 10 min after the place

# ── Knowledge (people, history, events — Wikipedia + Wikidata) ─────────────
KNOWLEDGE_ENABLED = True
KNOWLEDGE_TIMEOUT = 4              # fail fast rather than stall TTS
KNOWLEDGE_TOPIC_TTL = 900          # follow-ups ("was she married?") within 15 min
KNOWLEDGE_MAX_TOKENS = 220         # overview budget
KNOWLEDGE_FOLLOWUP_MAX_TOKENS = 130
KNOWLEDGE_OVERVIEW_SENTENCES = "3 to 4"
KNOWLEDGE_LEAD_CHARS = 1800        # article lead given to the overview
KNOWLEDGE_PASSAGE_CHARS = 700      # per passage given to a follow-up
KNOWLEDGE_CONTEXT_CHARS = 2400     # all passages for one follow-up
KNOWLEDGE_FACTS_WAIT = 2.0         # how long a follow-up waits on Wikidata

# ── Recipes (real recipes from the web, read step by step) ────────────────────
RECIPE_ENABLED = True              # also needs search (SearXNG) enabled
RECIPE_CANDIDATES = 10             # result pages fetched per dish
RECIPE_FETCH_TIMEOUT = 5           # per page; all pages are fetched in parallel
RECIPE_CACHE_DAYS = 14             # parsed recipes kept per dish
RECIPE_SESSION_TTL = 4 * 3600      # a cooking session survives a long bake
RECIPE_ANSWER_TTL = 600            # bare "yes"/"no" answers a question this recent
RECIPE_QA_MAX_TOKENS = 110         # grounded answer to a free-form cooking question

# ── Inside the house, store hours, markets, air ─────────────────────────────
CLIMATE_URL = None                 # the AC controller's ac-data-server; None = no indoor answers
CLIMATE_TIMEOUT = 3
CLIMATE_WINDOWS_SCRIPT = None      # the controller's windows.py (same host); None = no windows mode
HOURS_ENABLED = True               # store hours from OpenStreetMap; needs commute (the resolver)
HOURS_OSM_API = "https://api.openstreetmap.org/api/0.6"
HOURS_TIMEOUT = 4
LIVE_ENABLED = True                # stock/crypto prices, air quality, pollen
SYSINFO_PEERS = []                 # [{name, host, port}] other boxes "is everything running" checks
CHAT_MODEL = ""                    # the Ollama tag chat runs on; "what model are you" (sysinfo.py)
CHAT_OLLAMA = "http://localhost:11434"
SERVER_ROLE = "main"               # "backup" on the fallback box (antigua_fallback_server.py)
ENERGY_PRICE_PER_KWH = 0.12        # dollars; "what did that cost" (energy.py)
ENERGY_WALL_FACTOR = 1.18          # CPU+GPU readings -> wall: memory, drives, fans, PSU loss (estimate 2026-11-30)
LIVE_TIMEOUT = 4

# ── News ─────────────────────────────────────────────────────────────────────
NEWS_TTL = 1200
NEWS_MAX_TOKENS = 150
NEWS_SOURCES = []
NEWS_MAX_ITEMS = 5

# ── Persona ──────────────────────────────────────────────────────────────────
PERSONA_SASS = 2   # 0 warm .. 3 sharp; how much edge casual chat gets (persona.py)

# ── Search ───────────────────────────────────────────────────────────────────
SEARCH_ENABLED = False
SEARCH_URL = "http://localhost:8080"
SEARCH_RESULT_COUNT = 3
SEARCH_LIVE_RESULT_COUNT = 6
SEARCH_HOME_CITY = ""
SEARCH_CACHE_TTL = 900
SEARCH_ROUTER_ENABLED = True
SEARCH_ROUTER_TIMEOUT = 3
# Several searches and pages per question, answered after a one-line ack
# (research.py): "find the best price on X", "Houston's weather patterns".
RESEARCH_ENABLED = True
# Start the search router alongside the wake addressee check instead of after
# it (its answer is dropped if the speech wasn't for her). Only a win when
# Ollama serves two requests at once (OLLAMA_NUM_PARALLEL >= 2).
SEARCH_ROUTER_PARALLEL = False
# A first LLM sentence longer than this is spoken in two parts, split at a
# comma, so audio starts sooner (Kokoro on the CPU takes ~1s per 100 chars).
# 0 = off: whole sentences only, for continuous intonation.
TTS_SPLIT_FIRST_OVER_CHARS = 0
SEARCH_MAX_TOKENS_LONG = 220
SEARCH_MAX_TOKENS = 120
SEARCH_TIMEOUT = 4
# No Bing for web results: through SearXNG it answers with unrelated pages
# ("fix a running toilet" -> Microsoft account pages; 2026-10-07, on both
# SearXNG 2026.8.13 and 2026.10.7). Bing News is fine. SearXNG skips an
# engine while it's suspended (DuckDuckGo's CAPTCHA, Brave's rate limit).
SEARCH_ENGINES = "google,duckduckgo,brave"
SEARCH_NEWS_ENGINES = "google news,bing news,duckduckgo news,google"
# Fallback for when SearXNG comes back empty: its one working web engine
# scrapes Google from the home IP and gets rate-limited. Parallel's Search
# API (https://docs.parallel.ai), "fast" mode ~0.7 s, with a key
# (server.yaml search.parallel_api_key, or PARALLEL_API_KEY); without one,
# Parallel's free public MCP endpoint (no key, no SLA, unknown rate limit),
# unless search.parallel_keyless is false.
PARALLEL_URL = "https://api.parallel.ai/v1/search"
PARALLEL_MCP_URL = "https://search.parallel.ai/mcp"
PARALLEL_API_KEY = ""
PARALLEL_KEYLESS = True
PARALLEL_MODE = "fast"

# ── Memory / conversation / timers ──────────────────────────────────────────
MEMORY_TTL_DAYS = 14
MEMORY_STORE_PATH = DATA_DIR / "memories.json"
# Household memory (household_memory.py): the hand-editable file of facts,
# preferences, learned recipes and pending behavior requests, and the log of
# every decision about it. memory.classifier: "local" asks the Ollama model
# to sort a "remember ..." the rules can't place; "rules" never asks.
HOUSEHOLD_MEMORY_PATH = DATA_DIR / "household_memory.yaml"
MEMORY_LOG_PATH = DATA_DIR / "memory_log.jsonl"
MEMORY_CLASSIFIER = "local"
# Household members, from server.yaml's household: block. Each is
# {"name": ..., "nicknames": [...], "misheard_as": [...], "say_as": ...}:
#   nicknames   — also accepted as this person ("kat" -> "Katherine")
#   misheard_as — STT outputs rewritten to the name before routing
#                 (case-sensitive, whole word: Whisper hears "Sean" as "Shawn")
#   say_as      — respelling for TTS when Kokoro mispronounces the name
# Memories are stored per member; with nobody configured Antigua still asks
# "who is this for?" but can't resolve an answer.
HOUSEHOLD: list = []
CONVERSATION_TTL = 300
MAX_HISTORY = 6
# Conversation mode ("let's chat", chat.py): more turns of history, and how
# long the addressee check may take before the chat ends instead.
CHAT_MAX_HISTORY = 20
CHAT_ADDRESSEE_TIMEOUT = 2.5
TIMER_STORE_PATH = DATA_DIR / "timers.json"
LISTS_STORE_PATH = DATA_DIR / "lists.json"
SPEAKER_PROFILES_PATH = DATA_DIR / "speaker_profiles.json"
# Kitchen far-field clips score ~0.55 against their own speaker's centroid
# (2026-10-06, 85 captures), so 0.75 rejected nearly everything. A low floor
# plus a lead over the runner-up: 0.35/0.10 made zero leave-one-out errors.
SPEAKER_MIN_SIMILARITY = 0.35  # cosine similarity floor — see speaker_id.py
SPEAKER_MIN_MARGIN = 0.10      # best must beat the runner-up by this much

# ── Music (Music Assistant + Apple Music) ───────────────────────────────────
# Spoken speaker name → Music Assistant player name, from server.yaml's
# music.speakers. Keys double as the words music_intents.py listens for after
# "on/in the …".
MUSIC_SPEAKERS: dict = {}
MUSIC_DEFAULT_PLAYER = ""
PODCASTS: dict | None = None  # podcast.DEFAULT_SHOWS when unset
# server.yaml's ambient: block (ambient.py): enabled, dir, extra/changed
# sounds. AMBIENT_BASE_URL is where Music Assistant fetches the streams: this
# server, set at startup.
AMBIENT: dict | None = None
AMBIENT_BASE_URL = "http://127.0.0.1:8000"

# ── Assistant ────────────────────────────────────────────────────────────────
DISPLAY_ENABLED = False  # optional wall display; see server_common.DISPLAY_TOPICS
WAKE_WORDS = ["alexa"]
DISPLAY_COMMANDS = []

# PinedaView, from server.yaml's pineda: block (antigua_core/pineda.py).
PINEDA_URL = None             # e.g. http://127.0.0.1:8090; None = skill off
PINEDA_STANDBY_URL = None     # the standby box's pineda-web: alarms are mirrored there too
PINEDA_TOKEN_FILE = "/etc/antigua/pineda-mcp.env"  # PINEDA_MCP_TOKEN=... for pineda-web's /mcp
PINEDA_PROFILE = "default"    # the kiosk's profile — its theme wins over the global one
PINEDA_DEVICE = None          # the kiosk's device id, for "this photo"; None = latest screen
PINEDA_REBOOT_DELAY_S = 10    # the kiosk plays the "rebooting" reply first
PINEDA_KIOSK_NAME = "the display"  # what replies call the kiosk: "Reboot the display?"
# MQTT topic prefix of the AirPlay now-playing feed (shairport-sync's
# mqtt.topic): the display's Now Playing card reads it, music start-up
# progress and vinyl matches are published under it.
NOW_PLAYING_PREFIX = "shairport"
PINEDA_RECIPE_SECONDS = 120   # the full-screen recipe card comes down by itself after this
WAKE_PREFIX_RE = None  # built by configure() from WAKE_WORDS


# Pristine defaults, so configure() is idempotent: each call starts from these,
# not from whatever an earlier call left behind (tests configure repeatedly).
_DEFAULTS = copy.deepcopy({k: v for k, v in globals().items() if k.isupper()})


def mqtt_publish(topic: str, payload: dict[str, object]) -> None:
    """Publish ``payload`` as JSON on ``topic``; the server installs the real one at startup."""


def mesh_notify_mutation():  # replaced by the server at startup when mesh is active
    pass


def configure(cfg: dict, *, mqtt_publish_fn=None, mesh_notify_mutation_fn=None):
    """Populate settings from a parsed server.yaml. Mirrors the defaults the
    primary server has always used, so an absent key changes nothing."""
    g = globals()
    g.update(copy.deepcopy(_DEFAULTS))
    if mqtt_publish_fn is not None:
        g["mqtt_publish"] = mqtt_publish_fn
    if mesh_notify_mutation_fn is not None:
        g["mesh_notify_mutation"] = mesh_notify_mutation_fn

    w = cfg.get("weather", {})
    g["DEFAULT_WEATHER_LOCATION"] = w.get("location", DEFAULT_WEATHER_LOCATION)
    g["WEATHER_TTL"] = w.get("ttl_seconds", WEATHER_TTL)
    g["NWS_LAT"] = w.get("nws_lat", NWS_LAT)
    g["NWS_LON"] = w.get("nws_lon", NWS_LON)
    g["NWS_ALERTS_TTL"] = w.get("alerts_ttl_seconds", NWS_ALERTS_TTL)
    g["WEATHER_HOME_LAT"] = w.get("home_lat", w.get("nws_lat", WEATHER_HOME_LAT))
    g["WEATHER_HOME_LON"] = w.get("home_lon", w.get("nws_lon", WEATHER_HOME_LON))
    g["WEATHER_HOME_TZ"] = w.get("home_tz", WEATHER_HOME_TZ)
    g["WEATHER_TIMEOUT"] = w.get("timeout_seconds", WEATHER_TIMEOUT)
    g["WEATHER_PREWARM_CITIES"] = w.get("prewarm_cities", [])
    g["WEATHER_SEVERE_ALERTS"] = w.get("severe_alerts", WEATHER_SEVERE_ALERTS)
    g["WEATHER_RAIN_ALERTS"] = w.get("rain_alerts", WEATHER_RAIN_ALERTS)
    g["WEATHER_RAIN_ALERT_HOURS"] = w.get("rain_alert_hours", WEATHER_RAIN_ALERT_HOURS)
    g["WEATHER_RAIN_ALERT_LEAD_MIN"] = w.get("rain_alert_lead_minutes", WEATHER_RAIN_ALERT_LEAD_MIN)
    _wp = w.get("phrasing", {})
    g["WEATHER_RAIN_LIKELY_PCT"] = _wp.get("rain_likely_pct", WEATHER_RAIN_LIKELY_PCT)
    g["WEATHER_RAIN_SLIGHT_PCT"] = _wp.get("rain_slight_pct", WEATHER_RAIN_SLIGHT_PCT)
    g["WEATHER_JACKET_BELOW_F"] = _wp.get("jacket_below_f", WEATHER_JACKET_BELOW_F)
    g["WEATHER_NOTABLE_WIND_MPH"] = _wp.get("notable_wind_mph", WEATHER_NOTABLE_WIND_MPH)

    cc = cfg.get("calc", {}).get("currency", {})
    g["CALC_CURRENCY_ENABLED"] = cc.get("enabled", CALC_CURRENCY_ENABLED)
    g["CALC_CURRENCY_TTL"] = cc.get("ttl_seconds", CALC_CURRENCY_TTL)
    g["CALC_CURRENCY_BASE"] = cc.get("base", CALC_CURRENCY_BASE)
    g["CALC_CURRENCY_TIMEOUT"] = cc.get("timeout_seconds", CALC_CURRENCY_TIMEOUT)

    sp = cfg.get("sports", {})
    g["SPORTS_ENABLED"] = sp.get("enabled", SPORTS_ENABLED)
    g["SPORTS_LIVE_TTL"] = sp.get("live_ttl_seconds", SPORTS_LIVE_TTL)
    g["SPORTS_TEAM_TTL"] = sp.get("team_ttl_seconds", SPORTS_TEAM_TTL)
    g["SPORTS_F1_TTL"] = sp.get("f1_ttl_seconds", SPORTS_F1_TTL)
    g["SPORTS_TIMEOUT"] = sp.get("timeout_seconds", SPORTS_TIMEOUT)

    sh = cfg.get("shows", {})
    g["SHOWS_ENABLED"] = sh.get("enabled", SHOWS_ENABLED)
    g["SHOWS_TTL"] = sh.get("ttl_seconds", SHOWS_TTL)
    g["SHOWS_TIMEOUT"] = sh.get("timeout_seconds", SHOWS_TIMEOUT)
    g["SHOWS_CHECK_HOURS"] = sh.get("check_hours", SHOWS_CHECK_HOURS)
    g["SHOWS_FOLLOWS_PATH"] = DATA_DIR / "shows_followed.json"
    g["MOVIES"] = dict(cfg.get("movies") or {})
    g["MOVIES_ENABLED"] = g["MOVIES"].get("enabled", MOVIES_ENABLED)
    if g["MOVIES"].get("env_file"):
        g["MEDIA_ENV_FILE"] = Path(g["MOVIES"]["env_file"])
    g["MOVIES_WATCHLIST_PATH"] = DATA_DIR / "movies_watchlist.json"
    fl = cfg.get("flights") or {}
    g["FLIGHTS_ENABLED"] = fl.get("enabled", FLIGHTS_ENABLED)
    g["FLIGHTS_HOME_AIRPORTS"] = tuple(fl.get("home_airports") or FLIGHTS_HOME_AIRPORTS)
    g["FLIGHTS_PATH"] = DATA_DIR / "flights.json"

    co = cfg.get("commute", {})
    g["COMMUTE_ENABLED"] = co.get("enabled", COMMUTE_ENABLED)
    if co.get("places_file"):
        g["COMMUTE_PLACES_PATH"] = BASE_DIR / co["places_file"]
    g["COMMUTE_PHOTON_URL"] = co.get("photon_url", COMMUTE_PHOTON_URL)
    g["COMMUTE_OSRM_URL"] = co.get("osrm_url", COMMUTE_OSRM_URL)
    g["COMMUTE_TRANSTAR"] = co.get("transtar", COMMUTE_TRANSTAR)
    g["COMMUTE_SEARCH_RADIUS_KM"] = co.get("search_radius_km", COMMUTE_SEARCH_RADIUS_KM)
    g["COMMUTE_UNUSUAL_MIN_MINUTES"] = co.get("unusual_min_minutes", COMMUTE_UNUSUAL_MIN_MINUTES)
    g["COMMUTE_UNUSUAL_PCT"] = co.get("unusual_pct", COMMUTE_UNUSUAL_PCT)
    g["COMMUTE_TIMEOUT"] = co.get("timeout_seconds", COMMUTE_TIMEOUT)
    g["COMMUTE_AREA_RADIUS_KM"] = co.get("area_radius_km", COMMUTE_AREA_RADIUS_KM)
    g["COMMUTE_ROAD_ALIASES"] = co.get("road_aliases", {})

    ls = cfg.get("localsend", {})
    g["LOCALSEND_ENABLED"] = ls.get("enabled", LOCALSEND_ENABLED)
    g["LOCALSEND_TARGET_IP"] = ls.get("target_ip", LOCALSEND_TARGET_IP) or ""
    g["LOCALSEND_TARGET_ALIAS"] = ls.get("target_alias", LOCALSEND_TARGET_ALIAS) or ""
    g["LOCALSEND_INTERFACE"] = ls.get("interface", LOCALSEND_INTERFACE) or ""
    g["LOCALSEND_PORT"] = ls.get("port", LOCALSEND_PORT)
    g["LOCALSEND_ALIAS"] = ls.get("alias", LOCALSEND_ALIAS)
    g["LOCALSEND_TIMEOUT"] = ls.get("timeout_seconds", LOCALSEND_TIMEOUT)
    g["LOCALSEND_ACCEPT_TIMEOUT"] = ls.get("accept_timeout_seconds", LOCALSEND_ACCEPT_TIMEOUT)
    g["LOCALSEND_AUTO_SEND"] = ls.get("auto_send", LOCALSEND_AUTO_SEND)
    g["COMMUTE_MAP_TILES"] = co.get("map_tiles", COMMUTE_MAP_TILES) or ""
    g["COMMUTE_MAP_ATTRIBUTION"] = co.get("map_attribution", COMMUTE_MAP_ATTRIBUTION)

    cl = cfg.get("climate", {})
    g["CLIMATE_URL"] = cl.get("url", CLIMATE_URL)
    g["CLIMATE_TIMEOUT"] = cl.get("timeout_seconds", CLIMATE_TIMEOUT)
    g["CLIMATE_WINDOWS_SCRIPT"] = cl.get("windows_script", CLIMATE_WINDOWS_SCRIPT)
    ho = cfg.get("hours", {})
    g["HOURS_ENABLED"] = ho.get("enabled", HOURS_ENABLED)
    g["HOURS_OSM_API"] = ho.get("osm_api", HOURS_OSM_API)
    g["HOURS_TIMEOUT"] = ho.get("timeout_seconds", HOURS_TIMEOUT)
    lv = cfg.get("live", {})
    g["LIVE_ENABLED"] = lv.get("enabled", LIVE_ENABLED)
    g["LIVE_TIMEOUT"] = lv.get("timeout_seconds", LIVE_TIMEOUT)
    g["SYSINFO_PEERS"] = cfg.get("sysinfo", {}).get("peers", SYSINFO_PEERS)
    g["CHAT_MODEL"] = (cfg.get("ollama") or {}).get("model", CHAT_MODEL)
    g["CHAT_OLLAMA"] = (cfg.get("ollama") or {}).get("host", CHAT_OLLAMA)
    g["CHAT_PROMPT"] = (cfg.get("ollama") or {}).get("chat_prompt", CHAT_PROMPT)
    en = cfg.get("energy") or {}
    g["ENERGY_PRICE_PER_KWH"] = float(en.get("price_per_kwh", ENERGY_PRICE_PER_KWH))
    g["ENERGY_WALL_FACTOR"] = float(en.get("wall_factor", ENERGY_WALL_FACTOR))

    g["FOCUS_PLACE_TTL"] = cfg.get("focus", {}).get("place_ttl_seconds", FOCUS_PLACE_TTL)

    k = cfg.get("knowledge", {})
    g["KNOWLEDGE_ENABLED"] = k.get("enabled", KNOWLEDGE_ENABLED)
    g["KNOWLEDGE_TIMEOUT"] = k.get("timeout_seconds", KNOWLEDGE_TIMEOUT)
    g["KNOWLEDGE_TOPIC_TTL"] = k.get("topic_ttl_seconds", KNOWLEDGE_TOPIC_TTL)
    g["KNOWLEDGE_MAX_TOKENS"] = k.get("max_tokens", KNOWLEDGE_MAX_TOKENS)
    g["KNOWLEDGE_FOLLOWUP_MAX_TOKENS"] = k.get("max_tokens_followup", KNOWLEDGE_FOLLOWUP_MAX_TOKENS)
    g["KNOWLEDGE_OVERVIEW_SENTENCES"] = k.get("overview_sentences", KNOWLEDGE_OVERVIEW_SENTENCES)
    g["KNOWLEDGE_LEAD_CHARS"] = k.get("lead_chars", KNOWLEDGE_LEAD_CHARS)
    g["KNOWLEDGE_PASSAGE_CHARS"] = k.get("passage_chars", KNOWLEDGE_PASSAGE_CHARS)
    g["KNOWLEDGE_CONTEXT_CHARS"] = k.get("context_chars", KNOWLEDGE_CONTEXT_CHARS)
    g["KNOWLEDGE_FACTS_WAIT"] = k.get("facts_wait_seconds", KNOWLEDGE_FACTS_WAIT)

    rc = cfg.get("recipes", {})
    g["RECIPE_ENABLED"] = rc.get("enabled", RECIPE_ENABLED)
    g["RECIPE_CANDIDATES"] = rc.get("candidates", RECIPE_CANDIDATES)
    g["RECIPE_FETCH_TIMEOUT"] = rc.get("fetch_timeout_seconds", RECIPE_FETCH_TIMEOUT)
    g["RECIPE_CACHE_DAYS"] = rc.get("cache_days", RECIPE_CACHE_DAYS)
    g["RECIPE_SESSION_TTL"] = rc.get("session_ttl_seconds", RECIPE_SESSION_TTL)
    g["RECIPE_ANSWER_TTL"] = rc.get("answer_ttl_seconds", RECIPE_ANSWER_TTL)
    g["RECIPE_QA_MAX_TOKENS"] = rc.get("qa_max_tokens", RECIPE_QA_MAX_TOKENS)

    n = cfg.get("news", {})
    g["NEWS_TTL"] = n.get("ttl_seconds", NEWS_TTL)
    g["NEWS_MAX_TOKENS"] = n.get("max_tokens_news", NEWS_MAX_TOKENS)
    g["NEWS_SOURCES"] = n.get("sources", NEWS_SOURCES)
    g["NEWS_MAX_ITEMS"] = n.get("max_headlines", NEWS_MAX_ITEMS)

    g["TTS_SPLIT_FIRST_OVER_CHARS"] = int((cfg.get("tts") or {}).get("split_first_over_chars", 0) or 0)

    s = cfg.get("search", {})
    g["SEARCH_ENABLED"] = s.get("enabled", SEARCH_ENABLED)
    g["SEARCH_URL"] = s.get("url", SEARCH_URL)
    g["SEARCH_RESULT_COUNT"] = s.get("result_count", SEARCH_RESULT_COUNT)
    g["SEARCH_LIVE_RESULT_COUNT"] = s.get("live_result_count", SEARCH_LIVE_RESULT_COUNT)
    g["SEARCH_HOME_CITY"] = s.get("home_city", SEARCH_HOME_CITY)
    g["SEARCH_CACHE_TTL"] = s.get("cache_ttl_seconds", SEARCH_CACHE_TTL)
    g["SEARCH_ROUTER_ENABLED"] = s.get("router_enabled", SEARCH_ROUTER_ENABLED)
    g["SEARCH_ROUTER_TIMEOUT"] = s.get("router_timeout_seconds", SEARCH_ROUTER_TIMEOUT)
    g["SEARCH_ROUTER_PARALLEL"] = bool(s.get("router_parallel", SEARCH_ROUTER_PARALLEL))
    g["RESEARCH_ENABLED"] = bool(s.get("research_enabled", RESEARCH_ENABLED))
    g["SEARCH_MAX_TOKENS_LONG"] = s.get("max_tokens_search_long", SEARCH_MAX_TOKENS_LONG)
    g["SEARCH_MAX_TOKENS"] = s.get("max_tokens_search", SEARCH_MAX_TOKENS)
    g["SEARCH_TIMEOUT"] = s.get("timeout_seconds", SEARCH_TIMEOUT)
    g["SEARCH_ENGINES"] = s.get("engines", SEARCH_ENGINES)
    g["SEARCH_NEWS_ENGINES"] = s.get("news_engines", SEARCH_NEWS_ENGINES)
    g["PARALLEL_API_KEY"] = s.get("parallel_api_key") or os.environ.get("PARALLEL_API_KEY", "")
    g["PARALLEL_MODE"] = s.get("parallel_mode", PARALLEL_MODE)
    g["PARALLEL_KEYLESS"] = bool(s.get("parallel_keyless", PARALLEL_KEYLESS))

    m = cfg.get("memory", {})
    g["MEMORY_TTL_DAYS"] = m.get("ttl_days", MEMORY_TTL_DAYS)
    # storage_path is relative to the repo root; ANTIGUA_DATA_DIR overrides it.
    g["MEMORY_STORE_PATH"] = (
        DATA_DIR / "memories.json" if os.environ.get("ANTIGUA_DATA_DIR")
        else BASE_DIR / m.get("storage_path", "data/memories.json")
    )
    g["HOUSEHOLD_MEMORY_PATH"] = DATA_DIR / "household_memory.yaml"
    g["MEMORY_LOG_PATH"] = DATA_DIR / "memory_log.jsonl"
    g["MEMORY_CLASSIFIER"] = m.get("classifier", MEMORY_CLASSIFIER)
    # household: replaces the older memory.users list of bare names.
    g["HOUSEHOLD"] = [
        {"name": p} if isinstance(p, str) else dict(p)
        for p in cfg.get("household", m.get("users", HOUSEHOLD))
    ]

    mu = cfg.get("music", {})
    if mu.get("speakers"):
        g["MUSIC_SPEAKERS"] = {k.lower(): v for k, v in mu["speakers"].items()}
    g["MUSIC_DEFAULT_PLAYER"] = mu.get("default_player", MUSIC_DEFAULT_PLAYER)

    g["PODCASTS"] = cfg.get("podcasts")
    g["AMBIENT"] = cfg.get("ambient")

    g["PERSONA_SASS"] = int((cfg.get("persona") or {}).get("sass", PERSONA_SASS))

    g["DISPLAY_ENABLED"] = bool(cfg.get("display", {}).get("enabled", False))

    # PinedaView (the kiosk screen). No url = no display skill.
    pw = cfg.get("pineda") or {}
    g["PINEDA_URL"] = pw.get("url")
    g["PINEDA_STANDBY_URL"] = pw.get("standby_url")
    g["PINEDA_TOKEN_FILE"] = pw.get("token_file", g["PINEDA_TOKEN_FILE"])
    g["PINEDA_PROFILE"] = pw.get("profile", PINEDA_PROFILE)
    g["PINEDA_DEVICE"] = pw.get("device")
    g["PINEDA_REBOOT_DELAY_S"] = pw.get("reboot_delay_seconds", PINEDA_REBOOT_DELAY_S)
    g["PINEDA_KIOSK_NAME"] = pw.get("kiosk_name", PINEDA_KIOSK_NAME)
    g["NOW_PLAYING_PREFIX"] = (cfg.get("mqtt") or {}).get("now_playing_prefix", NOW_PLAYING_PREFIX)
    g["PINEDA_RECIPE_SECONDS"] = pw.get("recipe_seconds", PINEDA_RECIPE_SECONDS)

    a = cfg.get("assistant", {})
    g["WAKE_WORDS"] = [x.lower() for x in a.get("wake_words", WAKE_WORDS)]
    g["DISPLAY_COMMANDS"] = a.get("display_commands", DISPLAY_COMMANDS)
    g["WAKE_PREFIX_RE"] = (
        re.compile(
            r"^(?:(?:" + "|".join(re.escape(w) for w in g["WAKE_WORDS"]) + r")[,.\s]*)+",
            re.IGNORECASE,
        )
        if g["WAKE_WORDS"] else None
    )
