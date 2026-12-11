#!/usr/bin/env python3
"""Antigua Fallback Server — runs on the backup box

Pipeline server activated when the primary is offline. Runs the same
antigua_core pipeline as the primary — classify(), every skill route, the
memory/timer/news/search stack — with a smaller backend injected:

  - STT:  faster-whisper small.en (CPU) instead of whisper.cpp
  - LLM:  antigua-4b-text, fallback.model, whole on the backup's GPU (Vulkan) —
          think=False, NO /no_think suffix (causes artifacts), streamed and
          split by sentence. ~0.55s to the first token warm, 24 tok/s.
  - No speaker ID.
  - TTS:  http://localhost:5500/tts (same box, no LAN hop)
  - Data: <deploy dir>/data/
  - Port: 9394 | Extra endpoints: POST /activate, POST /deactivate

While the primary is up this box is TTS-only: nothing is loaded here. A
watcher polls the primary's /health and activates on its own (STT + LLM
warm and pinned) after PRIMARY_DOWN_AFTER misses, then releases both once
the primary is back. It also mirrors the primary's /timers while it's up,
rings those alarms while it's down (TimerManager.adopt), and drops them
when it returns — the primary skips anything that came due meanwhile. The satellite's /activate and /deactivate still work
as hints. Deploy with server/scripts/deploy_fallback.sh.

Roku TV and Govee lights work here too: this box runs its own copies of the
MCP servers (server/mcp/venv, same `mcp:` block in server.yaml), started on
activation and stopped on stand-down so they don't sit idle beside TTS.

Declared capability differences (not drift — the fallback genuinely cannot
do these):
  - SearXNG lives on the primary; searches work when only the antigua-server
    process is down, and degrade to LLM-only answers when the box is.
"""

import functools
import logging
import os
import socket
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlparse

import paho.mqtt.client as mqtt
import requests
from antigua_core import (
    ambient,
    energy,
    failover,
    household_memory,
    mqtt_routes,
    pipeline,
    prompts,
    server_common,
    services,
    standby,
    tts_client,
    turn,
    turn_timing,
    voices,
)
from antigua_core import settings as core_settings
from antigua_core.alarm_http import AlarmRoutes
from antigua_core.chat_prompt import ChatPrompt, ChatTurn
from antigua_core.chat_stream import ChatModel, ChatStream
from antigua_core.home_control import HomeControl
from antigua_core.http_base import AntiguaRequestHandler
from antigua_core.intents.weather import extract_weather_location
from antigua_core.mcp_client import TOOL_LOG, McpHub
from antigua_core.ollama_tasks import OllamaTasks
from antigua_core.pineda import TimerMirror
from antigua_core.pineda import connect as pineda_connect
from antigua_core.stores import ConversationStore, ListStore, MemoryStore, TimerManager
from antigua_core.stt import SttSettings, Transcriber
from antigua_core.tts_client import TtsClient
from antigua_core.unprompted import Unprompted

# ── Config ──────────────────────────────────────────────────────────────────

# Shared config (server.yaml deployed from the primary alongside this file)
CONFIG_PATH = core_settings.local_or_example(Path(__file__).parent / "config" / "server.yaml")

logging.basicConfig(
    level=logging.INFO,
    # Milliseconds, like the kitchen bridge's log, so a turn's stages line up.
    format="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",   # dated: gpu_lend.sh reclaim counts only the lend's turns
)
log = logging.getLogger("antigua-fallback")




cfg = server_common.load_config(CONFIG_PATH)

# ── Fallback-specific overrides (ignore whatever server.yaml says for these) ──

FALLBACK_PORT = 9394
# fallback.model in server.yaml (server/scripts/use_model.sh --fallback sets
# it): a pinned copy of a model whose Modelfile sets num_gpu 99 and num_ctx, so
# every request (gates, routers, chat) keeps it whole on a small GPU. Ollama's
# default split ran the 4B at 9.7 tok/s on a 4 GB card instead of 24.
_FB = cfg.get("fallback") or {}
OLLAMA_MODEL = _FB.get("model") or "antigua-4b-text"
OLLAMA_NUM_CTX = int(_FB.get("num_ctx") or 8192)
FW_MODEL = "small.en"
# The backup GPU's runtime PM: amdgpu suspends it after 5 s idle, and waking it
# stalls the next request ~2 s. "on" while standing in, "auto" after.
GPU_PM_CONTROL = Path(_FB.get("gpu_pm_path") or "/sys/bus/pci/devices/0000:01:00.0/power/control")
REMOTE_TTS_URL = "http://localhost:5500/tts"          # same box on the backup
PRIMARY_HOST = _FB.get("primary_host") or "10.77.0.1"   # the primary over wg0
PRIMARY_HEALTH_URL = f"http://{PRIMARY_HOST}:9393/health"
PRIMARY_TIMERS_URL = f"http://{PRIMARY_HOST}:9393/timers"
PRIMARY_HANDOFF_URL = f"http://{PRIMARY_HOST}:9393/handoff"
PRIMARY_POLL_S = 5
PRIMARY_DOWN_AFTER = 2        # consecutive misses before taking over
PRIMARY_UP_AFTER = 3          # consecutive hits before standing down
# Code this process runs, on /health: health_alerts.py compares it with the
# primary's and alerts when the backup is out of date.
CODE_DIGEST = failover.code_digest()

FALLBACK_BASE = core_settings.BASE_DIR   # deploy_fallback.sh mirrors the repo layout
AUDIO_OUT_DIR = FALLBACK_BASE / "audio_out"
AUDIO_OUT_DIR.mkdir(parents=True, exist_ok=True)
_AUDIO_TMP_DIR = Path("/dev/shm") if Path("/dev/shm").is_dir() else AUDIO_OUT_DIR
STATIC_AUDIO_DIR = Path(__file__).parent / "static_audio"   # wake cue etc.

OLLAMA_HOST = cfg.get("ollama", {}).get("host", "http://localhost:11434")
OLLAMA_MAX_TOKENS = cfg.get("ollama", {}).get("max_tokens", 65)
OLLAMA_TEMP = cfg.get("ollama", {}).get("temperature", 0.4)
OLLAMA_KEEP_ALIVE = -1       # pinned while active; standing down unloads it
# (connect, first token): this box is slower than the primary, but the turn
# must still end inside the kitchen bridge's 60 s.
CHAT_LLM = ChatModel(
    host=OLLAMA_HOST,
    model=OLLAMA_MODEL,
    num_ctx=OLLAMA_NUM_CTX,
    keep_alive=OLLAMA_KEEP_ALIVE,
    max_tokens=OLLAMA_MAX_TOKENS,
    temperature=OLLAMA_TEMP,
    timeout=(2, 40),
)

_PROMPT_TEMPLATES = prompts.load(Path(__file__).parent / "config" / "system_prompt.txt")
voices.use_state_file(core_settings.DATA_DIR / "voice_state.json")


@functools.lru_cache(maxsize=16)
def _system_prompt(pack_id: str, kind: str = "full") -> str:
    """The prompt in the voice speaking now, cached per voice and kind (prompts.py)."""
    return prompts.system_prompt(_PROMPT_TEMPLATES, pack_id, kind)

AUDIO_TTL = cfg["server"].get("audio_ttl_seconds", 300)

MQTT_BROKER = cfg["mqtt"]["broker"]
MQTT_PORT_NUM = cfg["mqtt"]["port"]
# Before taking over on its own, the backup checks one of these still answers
# ("host:port"). If none does, it's this box that lost the network, not the
# primary (2026-11-08 and 11-15, ~05:15): stay idle. Default: the MQTT broker
# on the Pi, which every turn needs anyway. [] turns the check off.
WITNESSES = _FB.get("witnesses", [f"{MQTT_BROKER}:{MQTT_PORT_NUM}"])

SEARCH_ROUTER_TIMEOUT = cfg.get("search", {}).get("router_timeout_seconds", 3)
# Off here: a cold router prompt costs ~3s on this box (it timed out at the
# 3s limit in testing) and evicts the cached system prompt. Explicit
# "search for…" phrasing still routes through the regex layers.
SEARCH_ROUTER_ENABLED = False
NEWS_SOURCES = cfg.get("news", {}).get("sources", [])

# Core settings from the shared yaml, then the paths and URLs that differ here.
core_settings.configure(cfg)
core_settings.CHAT_MODEL = OLLAMA_MODEL      # "what model are you" names this box's model
core_settings.SERVER_ROLE = "backup"
core_settings.MEMORY_STORE_PATH = FALLBACK_BASE / "data" / "memories.json"
core_settings.TIMER_STORE_PATH = FALLBACK_BASE / "data" / "timers.json"
core_settings.LISTS_STORE_PATH = FALLBACK_BASE / "data" / "lists.json"
# Last copy of the primary's timers/alarms, refreshed every poll while it's up
# and adopted on takeover. On disk so a restart mid-outage still has them.
PRIMARY_TIMERS_PATH = FALLBACK_BASE / "data" / "primary_timers.json"
# The primary's SearXNG dies with it, so this box runs its own
# (searxng/docker-compose.yml, installed by deploy_fallback.sh) on the same
# localhost:8080 server.yaml names. Search and recipes stay up in an outage.
core_settings.SEARCH_URL = "http://localhost:8080"

# ── MQTT ─────────────────────────────────────────────────────────────────────

mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="antigua-fallback")


def mqtt_connect():
    router = mqtt_routes.MqttRouter()
    router.on("antigua/alarm_ack", mqtt_routes.alarm_acked)
    if music is not None:
        router.on("antigua/unducked", mqtt_routes.rewind_after_duck(music))
    mqtt_client.on_connect = router.on_connect
    mqtt_client.on_message = router.on_message
    server_common.mqtt_connect(mqtt_client, MQTT_BROKER, MQTT_PORT_NUM)


def mqtt_publish(topic, payload):
    server_common.publish_json(mqtt_client, topic, payload)


core_settings.mqtt_publish = mqtt_publish

# ── Core store / cache instances ─────────────────────────────────────────────

# The same internet-backed skills as the primary: none of them need its GPU.
PROVIDERS = services.build_providers()
# pineda.url is localhost:8090 on both boxes: each runs a pineda-web, and the
# kiosk fails over to this one's when the primary is down.
pineda = (pineda_connect(core_settings.PINEDA_URL, token_file=core_settings.PINEDA_TOKEN_FILE,
                         device=core_settings.PINEDA_DEVICE)
          if core_settings.PINEDA_URL else None)
conversations = ConversationStore()
memory_store = MemoryStore()
list_store = ListStore()
timers = TimerManager(
    on_fire=lambda label, kind="timer", message=None: UNPROMPTED.timer_fired(label, kind, message),
    on_change=lambda: timer_mirror and timer_mirror.push(),
)
# While standing in, the alarms go to both pineda-webs: this box's (the kiosk's
# while the primary box is down) and the primary's (when only Antigua is down there).
timer_mirror = (TimerMirror(
    [pineda, pineda_connect(f"http://{PRIMARY_HOST}:8090", token_file=core_settings.PINEDA_TOKEN_FILE)],
    timers.list_active,
    in_charge=lambda: STANDBY.active) if pineda else None)

# The Eufy cameras, the door chime and the back-door good morning, as on the
# primary (antigua_core/security.py), but only while standing in: started on
# activation and stopped on stand-down, so the two never both announce.
security = services.build_security(cfg, pineda, services.SecurityHooks(
    announce=lambda text, lang="en": UNPROMPTED.security(text, lang),
    chime=lambda: UNPROMPTED.play_static("door_chime.wav")))


# ── STT (faster-whisper) ─────────────────────────────────────────────────────

# small.en, not tiny: 2.0 s for a 5.7 s clip on this CPU, and the bigger
# model for the far-field kitchen mic (2026-10-25). English only, faster-
# whisper's default beam (5), near-silent guesses and subtitle phantoms dropped.
STT = Transcriber(SttSettings(
    language="en",
    prompt=cfg.get("whisper", {}).get("prompt") or "",
    model=FW_MODEL,
    beam=5,
    drop_noise=True,
))
transcribe = STT.transcribe


# ── LLM (Ollama, small fallback model) ─────────────────────────────────────────

_llm_warm = False


def _build_messages(transcript, conversation_id="", extra_context=None, talk=False, turn_hint=None):
    history = conversations.get_messages(conversation_id) if conversation_id else []
    log.info("LLM context: conv=%s history=%d msgs", conversation_id or "new", len(history))
    chat = ChatTurn(transcript, extra_context, talk=talk, turn_hint=turn_hint)
    messages, _weather = CHAT_PROMPT.messages(chat, history)
    return messages


def _weather_lines(transcript, _history):
    """Local weather on every non-talk turn: the small model has nothing else to go on."""
    return [PROVIDERS.weather_cache.format_for_prompt(extract_weather_location(transcript)),
            ("You have access to current weather and 3-day forecast data shown above. "
             "If asked about another city's weather, say you only have local data unless one is provided.")]


# How a chat turn's messages are written (chat_prompt.py): no /no_think (on
# this small model it caused literal meta-commentary) and no language hints.
CHAT_PROMPT = ChatPrompt(
    system_prompt=lambda kind: _system_prompt(voices.active().id, kind),
    weather=_weather_lines,
    alerts=PROVIDERS.nws_alerts_cache.format_for_prompt,
    no_think=False,
    language_hints=False,
)



# The one-shot jobs (music and search routers, JSON writing): the chat's own
# model, pinned while active, so Ollama never loads another.
OLLAMA_TASKS = OllamaTasks(
    host=OLLAMA_HOST,
    model=OLLAMA_MODEL,
    num_ctx=OLLAMA_NUM_CTX,
    keep_alive=OLLAMA_KEEP_ALIVE,
    router_timeout=SEARCH_ROUTER_TIMEOUT,
    search_enabled=SEARCH_ROUTER_ENABLED,
    music_enabled=bool(cfg.get("music", {}).get("llm_fallback", True)),
)


def _remember(conversation_id, transcript, reply):
    if conversation_id:
        conversations.remember(conversation_id, transcript, reply)


def prime_llm():
    """Evaluate the real system prompt once so the first turn after takeover
    reuses its KV prefix (~1.9k tokens, ~4s cold here) — also fills the
    weather cache the prompt pulls from."""
    global _primed_system
    messages = _build_messages("Hello")
    requests.post(f"{OLLAMA_HOST}/api/chat", json=CHAT_LLM.payload(messages, max_tokens=1, stream=False),
                  timeout=60).raise_for_status()
    _primed_system = messages[0]["content"]


# The system message changes with the hour, the weather, timers and alerts;
# the first chat after that re-reads all of it (~174 tok/s here: 5 s for the
# 500 tokens after the weather line). Re-priming in the background moves that
# off the next turn. Never within a couple of minutes of a chat turn: priming
# replaces the cache that conversation's follow-ups would reuse.
_primed_system = ""
_last_chat_at = 0.0
REPRIME_QUIET_S = 120


def _reprime_if_stale():
    if (_llm_warm and time.time() - _last_chat_at > REPRIME_QUIET_S
            and CHAT_PROMPT.system_content(ChatTurn("Hello"), [])[0] != _primed_system):
        t0 = time.time()
        prime_llm()
        log.info("Re-primed the LLM prompt cache (%.1fs)", time.time() - t0)




def ask_llm_stream(transcript, conversation_id="", extra_context=None,
                   max_tokens_override=None, temperature_override=None,
                   grounding_context=None, grounding_mode=None, language="en",
                   turn_hint=None, talk=False):
    """Stream from Ollama and yield whole sentences as they complete, so the
    pipeline starts TTS on the first sentence while the rest generates.
    Grounding context is folded into the prompt; the small model gets no
    separate grounding pass. `grounding_mode` is accepted for signature
    parity and ignored: there is never a recipe session here."""
    global _last_chat_at
    t0 = _last_chat_at = time.time()
    messages = _build_messages(transcript, conversation_id, extra_context or grounding_context,
                               talk=talk and not grounding_context, turn_hint=turn_hint)
    reply = ChatStream(CHAT_LLM, messages, max_tokens=max_tokens_override, temperature=temperature_override)
    yield from reply
    if reply.failed:
        return
    log.info("LLM stream [%.2fs] %d chars", time.time() - t0, len(reply.text))
    _remember(conversation_id, transcript, reply.text)


# ── TTS ──────────────────────────────────────────────────────────────────────


# As on the primary: replies are cached by content, so fixed ones (TV, timer
# and music confirmations) skip Kokoro, which is 2.4x slower here. A hit
# refreshes the file; prune_audio drops it a week after its last use.
# Speech from this box's own TTS server, on CPU: slower, so a longer wait.
TTS = TtsClient(out_dir=AUDIO_OUT_DIR, urls=(REMOTE_TTS_URL,), timeout=20)
synthesize = TTS.synthesize


# Jellyfin shares this box: a slow turn under a transcode shows as high load.
turn_timing.extras = lambda: {"host": socket.gethostname(), "load": f"{os.getloadavg()[0]:.1f}"}
# Electricity per question, measured on this box (antigua_core/energy.py).
if energy.start():
    turn_timing.on_start = energy.on_turn_started
    turn_timing.on_finish = lambda t0, t1, route, notes: energy.on_turn_finished(
        t0, t1, route, qa=bool(notes.get("qa")))


# ── Network helpers ───────────────────────────────────────────────────────────


def get_local_ip() -> str:
    """This host's address as the Pi sees it, asked each time (wg0 may come up late)."""
    return server_common.address_toward(MQTT_BROKER, default="10.77.0.3")


def base_url() -> str:
    """This server as the Pi and Music Assistant reach it: http://<lan ip>:<port>."""
    return f"http://{get_local_ip()}:{FALLBACK_PORT}"


def audio_url_for(wav: str | Path) -> str:
    """Where the satellite fetches a reply or sound file (served by GET /audio/)."""
    return f"{base_url()}/audio/{Path(wav).name}"


# Said or played without being asked: alarms, alerts, chimes (house voice).
UNPROMPTED = Unprompted(synthesize=synthesize, publish=mqtt_publish, audio_url_for=audio_url_for)



# ── Pipeline (shared core, fallback backend) ─────────────────────────────────

TOOL_LOG.open(core_settings.DATA_DIR / "tool_calls.db")
mcp_hub = McpHub.from_config(cfg.get("mcp"), core_settings.BASE_DIR)

# Music Assistant (Apple Music) and drive times; their keys live in the
# gitignored MCP env file.
_SECRETS = services.secrets(cfg)
music = services.build_music(cfg, _SECRETS)

commute = services.build_commute(_SECRETS)


# The primary owns the household memory file; here it's only read.
household_memory.set_store(household_memory.HouseholdMemory(read_only=True))

pipeline.init(turn.Backend(
    transcribe=transcribe,
    synthesize=synthesize,
    ask_llm_stream=ask_llm_stream,
    system_prompt=lambda kind="full": _system_prompt(voices.active().id, kind),
    audio_url_base=base_url,
    memory_store=memory_store,
    list_store=list_store,
    timers=timers,
    weather_cache=PROVIDERS.weather_cache,
    weather_provider=PROVIDERS.weather_provider,
    rates_provider=PROVIDERS.rates_provider,
    sports_provider=PROVIDERS.sports_provider,
    news_cache=PROVIDERS.news_cache,
    searxng=PROVIDERS.searxng,
    route_search_with_llm=OLLAMA_TASKS.route_search,
    route_music_with_llm=OLLAMA_TASKS.route_music,
    home=HomeControl(mcp_hub, cfg),
    music=music,
    commute=commute,
    pineda=pineda,
    security=security,
    knowledge=PROVIDERS.knowledge,
    recipes=PROVIDERS.recipes,
    remember_exchange=conversations.remember,
    write_json=OLLAMA_TASKS.write_json,
    static_audio_dir=STATIC_AUDIO_DIR,
))

run_pipeline = pipeline.run_pipeline



# ── HTTP Server ───────────────────────────────────────────────────────────────


class FallbackHandler(AlarmRoutes, AntiguaRequestHandler):
    alarm_timers = timers
    audio_dirs = (AUDIO_OUT_DIR, STATIC_AUDIO_DIR)
    upload_dir = _AUDIO_TMP_DIR
    publish = staticmethod(mqtt_publish)
    audio_url_for = staticmethod(audio_url_for)


    def alarms_ready(self) -> bool:
        return STANDBY.active   # otherwise the primary has them

    def do_GET(self):
        parsed = urlparse(self.path)
        if ambient.serve(self, parsed.path):
            return
        if parsed.path == "/health":
            self.send_json(200, {
                "status": "ok",
                "model": OLLAMA_MODEL,
                "mode": "fallback",
                "llm_warm": _llm_warm,
                "active": STANDBY.active,
                "code": CODE_DIGEST,
                "mcp": mcp_hub.status(),
            })
        elif parsed.path.startswith("/audio/"):
            filepath = server_common.audio_file(parsed.path[len("/audio/"):],
                                                AUDIO_OUT_DIR, STATIC_AUDIO_DIR)
            if filepath is not None:
                data = filepath.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/ogg" if filepath.suffix == ".ogg" else "audio/wav")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_json(404, {"error": "audio not found"})
        elif parsed.path == "/memories":
            self.send_json(200, {"memories": memory_store.active()})
        elif parsed.path == "/lists":
            self.send_json(200, {"lists": list_store.all_lists()})
        elif self.route_alarms("GET"):
            pass
        else:
            self.send_json(404, {"error": "not found"})

    def do_PATCH(self):
        if not self.route_alarms("PATCH"):
            self.send_json(404, {"error": "not found"})

    def do_DELETE(self):
        if not self.route_alarms("DELETE"):
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/pipeline":
            self._handle_pipeline()
        elif parsed.path == "/pipeline_text":
            self.handle_pipeline_text()
        elif parsed.path == "/activate":
            self._handle_activate()
        elif parsed.path == "/deactivate":
            self._handle_deactivate()
        elif self.route_alarms("POST"):
            pass
        else:
            self.send_json(404, {"error": "not found"})

    def _handle_pipeline(self):
        # A turn can beat the watcher here (e.g. the primary bridge fails over
        # the moment antigua-server dies). Mark us active so the watcher is
        # the one that later unloads whatever this request loads.
        Thread(target=STANDBY.activate, args=("pipeline request",), daemon=True).start()
        tmp = self.save_upload()
        if tmp is None:
            return
        follow_up = self.headers.get("X-Follow-Up", "0") == "1"
        result = run_pipeline(str(tmp), conversation_id=self.conversation_header(), follow_up=follow_up)
        tmp.unlink(missing_ok=True)
        self.respond_turn(result)

    def _handle_activate(self):
        Thread(target=STANDBY.activate, args=("satellite",), daemon=True).start()
        self.send_json(200, {"status": "activating"})

    def _handle_deactivate(self):
        Thread(target=STANDBY.deactivate, args=("satellite",), daemon=True).start()
        self.send_json(200, {"status": "deactivating"})


# ── Activation (primary down → load STT + LLM; primary back → release) ──────

def _ollama_load(keep_alive):
    """keep_alive=-1 loads and pins the model; 0 unloads it."""
    requests.post(
        f"{OLLAMA_HOST}/api/generate",
        json={"model": OLLAMA_MODEL, "prompt": "", "keep_alive": keep_alive,
              "options": {"num_ctx": OLLAMA_NUM_CTX}},
        timeout=60,
    ).raise_for_status()


def _hold_gpu_awake(awake: bool):
    try:
        GPU_PM_CONTROL.write_text("on" if awake else "auto")
    except OSError as e:
        log.warning("GPU runtime PM %s: %s", GPU_PM_CONTROL, e)


def _prewarm_skills():
    """The home forecast and exchange rates, so the first questions after a
    takeover don't wait on Open-Meteo / the ECB."""
    try:
        PROVIDERS.weather_provider.prewarm(core_settings.WEATHER_PREWARM_CITIES)
        if PROVIDERS.rates_provider is not None:
            PROVIDERS.rates_provider.prewarm()
    except Exception as e:
        log.warning("Skill prewarm failed: %s", e)


class _BackupRole:
    """What this box does on taking over from the primary and on handing back."""

    def take_over(self, primary_timers: dict) -> dict:
        global _llm_warm
        log.warning("Loading STT + %s", OLLAMA_MODEL)
        mqtt_publish("antigua/status", {"state": "fallback_active"})
        # The primary's latest memories and lists (copied here by its cron), not
        # whatever this process loaded at boot.
        memory_store.reload()
        list_store.reload()
        timers.adopt(primary_timers["timers"], primary_alive_until=primary_timers["alive_until"])
        taken = failover.snapshot(timers.revision, memory_store.export(), list_store.all_lists())
        if timer_mirror:
            timer_mirror.push()
        mcp_hub.warm()
        turn.B.home.warm()
        if security is not None:
            security.start()
        if music is not None:
            music.refresh_names()   # names STT may mishear, for re-hearing
        Thread(target=_prewarm_skills, daemon=True, name="prewarm").start()
        _hold_gpu_awake(True)
        try:
            STT.warm()
            _ollama_load(-1)
            prime_llm()
            _llm_warm = True
            log.info("Fallback ready: STT + LLM warm")
        except Exception as e:
            log.warning("Fallback warm-up failed (will load on first request): %s", e)
        return taken

    def handback(self, taken: dict) -> dict:
        """The whole alarm list if it changed here (set, changed, rung or
        deleted by voice or the phone), and memories and lists if those did."""
        return failover.handback_body(taken, timers.revision, timers.export_all,
                                      memory_store.export(), list_store.all_lists())

    def stand_down(self, *, handed_timers: bool) -> None:
        global _llm_warm
        if handed_timers:
            # The primary has them all now, including ones set here; keeping
            # them would ring them twice.
            timers.cancel_all()
        log.info("Releasing STT + LLM, back to TTS-only")
        mqtt_publish("antigua/status", {"state": "primary_restored"})
        timers.drop_adopted()
        mcp_hub.close()
        if security is not None:
            security.stop()
        try:
            _ollama_load(0)
        except Exception as e:
            log.warning("LLM unload failed: %s", e)
        _hold_gpu_awake(False)
        _llm_warm = False
        STT.unload()


STANDBY = standby.Standby(
    standby.PrimaryLink(
        health_url=PRIMARY_HEALTH_URL, timers_url=PRIMARY_TIMERS_URL,
        handoff_url=PRIMARY_HANDOFF_URL, timers_path=PRIMARY_TIMERS_PATH,
        poll_s=PRIMARY_POLL_S, down_after=PRIMARY_DOWN_AFTER, up_after=PRIMARY_UP_AFTER,
        witnesses=tuple(WITNESSES)),
    _BackupRole(),
)


# ── Main ──────────────────────────────────────────────────────────────────────


def main():
    log.info("Antigua Fallback Server starting (port %d, model %s)...", FALLBACK_PORT, OLLAMA_MODEL)
    mqtt_connect()
    sweeps = (
        lambda: server_common.prune_audio(AUDIO_OUT_DIR, AUDIO_TTL, tts_client.CACHE_TTL_S, tts_client.CACHE_MAX_BYTES),
        conversations.cleanup,
        pipeline.cleanup_pending,
        _reprime_if_stale,
    )
    Thread(target=server_common.run_cleanup_loop, args=(sweeps,), daemon=True).start()

    timers._load()
    if timer_mirror:
        timer_mirror.keep_fresh()

    Thread(target=PROVIDERS.nws_alerts_cache.get, daemon=True).start()
    for src in [s["name"] for s in NEWS_SOURCES]:
        Thread(target=PROVIDERS.news_cache.get, args=(src,), daemon=True).start()

    Thread(target=STANDBY.watch_loop, daemon=True, name="primary-watch").start()

    core_settings.AMBIENT_BASE_URL = base_url()
    server = ThreadingHTTPServer(("0.0.0.0", FALLBACK_PORT), FallbackHandler)
    log.info("HTTP on 0.0.0.0:%d", FALLBACK_PORT)
    log.info("Mode:    TTS-only until %s is down", PRIMARY_HEALTH_URL)
    log.info("STT:     faster-whisper %s (CPU)", FW_MODEL)
    log.info("Ollama:  %s @ %s", OLLAMA_MODEL, OLLAMA_HOST)
    log.info("TTS:     %s", REMOTE_TTS_URL)
    log.info("Memory:  %s", core_settings.MEMORY_STORE_PATH)
    log.info("Search:  %s (local SearXNG)", core_settings.SEARCH_URL)
    log.info("Code:    %s; takeover witnesses: %s", CODE_DIGEST, ", ".join(WITNESSES) or "none")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Shutting down...")
        mqtt_client.loop_stop()
        mqtt_client.disconnect()
        server.server_close()


if __name__ == "__main__":
    main()
