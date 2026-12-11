#!/usr/bin/env python3
"""Antigua Voice Assistant Server — runs on the primary

Receives audio from the Pi satellite, runs STT -> LLM -> TTS pipeline,
maintains conversation context for follow-up questions, publishes results
via MQTT, and serves audio files over HTTP.
"""

import functools
import json
import logging
import os
import re
import time
import uuid
import wave
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread, Timer
from urllib.parse import parse_qs, unquote, urlparse

import paho.mqtt.client as mqtt
import requests
from antigua_core import (
    ambient,
    chat,
    conversation_state,
    echo_gate,
    energy,
    failover,
    house_now,
    household,
    household_memory,
    mqtt_routes,
    netstatus,
    phone_http,
    pipeline,
    prompts,
    server_common,
    services,
    sysinfo,
    tts_client,
    turn,
    turn_timing,
    vinyl_state,
    voice_offer,
    voice_record,
    voice_training,
    voices,
)
from antigua_core import announce as announce_mod
from antigua_core import presence as presence_mod
from antigua_core import settings as core_settings
from antigua_core import weather as weather_skill
from antigua_core.alarm_http import AlarmRoutes
from antigua_core.announce import Announcer
from antigua_core.chat_prompt import ChatPrompt, ChatTurn
from antigua_core.chat_stream import ChatModel, ChatStream
from antigua_core.classify import (
    ROUTE_ORDER,  # noqa: F401 — re-exported for tests
    classify,  # noqa: F401 — re-exported for tests
)
from antigua_core.grounding import (
    recipe_claims_ok,
    unsupported_claims,
    weather_claim_allowed,
)
from antigua_core.home_control import HomeControl
from antigua_core.http_base import AntiguaRequestHandler
from antigua_core.intents.pineda import paired_line
from antigua_core.intents.weather import wants_weather_context
from antigua_core.lazy_model import LazyModel
from antigua_core.mcp_client import TOOL_LOG, McpHub
from antigua_core.mesh import (
    MeshAuth,
    MeshIdentity,
    MeshSkillsRouter,
    MeshSync,
    MeshWorker,
    PeerRegistry,
)
from antigua_core.mesh.http_api import MeshRoutes
from antigua_core.ollama_tasks import OllamaTasks
from antigua_core.pineda import TimerMirror
from antigua_core.pineda import connect as pineda_connect
from antigua_core.presence import ArrivalReminders, Presence
from antigua_core.recipe_http import RecipeRoutes
from antigua_core.security import in_hours
from antigua_core.skills import recipe_favorites
from antigua_core.skills import voice_training as voice_training_skill
from antigua_core.skills import watch as watch_skill
from antigua_core.spanish import SPANISH_STYLE
from antigua_core.speaker_id import SpeakerProfiles
from antigua_core.stores import ConversationStore, ListStore, MemoryStore, TimerManager
from antigua_core.stt import SttSettings, Transcriber
from antigua_core.tts_client import TtsClient
from antigua_core.tts_text import clean_for_tts
from antigua_core.unprompted import Unprompted

# ── Config ──────────────────────────────────────────────────────────────────

# server.yaml is local (git-ignored); a fresh clone falls back to
# server.example.yaml. ANTIGUA_CONFIG overrides (the tests use it).
CONFIG_PATH = core_settings.local_or_example(
    os.environ.get("ANTIGUA_CONFIG") or Path(__file__).parent / "config" / "server.yaml"
)
logging.basicConfig(
    level=logging.INFO,
    # Milliseconds, like the kitchen bridge's log, so a turn's stages line up.
    format="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("antigua")




cfg = server_common.load_config(CONFIG_PATH)

if "env" in cfg and "VK_ICD_FILENAMES" in cfg["env"]:
    os.environ["VK_ICD_FILENAMES"] = cfg["env"]["VK_ICD_FILENAMES"]

# Speech to text (stt.py): GPU whisper-server first, faster-whisper on the CPU
# behind it, a language ID alongside, a second opinion over music.
STT = Transcriber(SttSettings.from_config(cfg["whisper"]))
transcribe = STT.transcribe

WAKE_WORDS = [w.lower() for w in cfg.get("assistant", {}).get("wake_words", ["alexa"])]
_DISPLAY_COMMANDS = cfg.get("assistant", {}).get("display_commands", [])

_WAKE_PREFIX_RE = (
    re.compile(
        r"^(?:(?:" + "|".join(re.escape(w) for w in WAKE_WORDS) + r")[,.\s]*)+",
        re.IGNORECASE,
    )
    if WAKE_WORDS else None
)

OLLAMA_HOST = cfg["ollama"]["host"]
OLLAMA_MODEL = cfg["ollama"]["model"]
OLLAMA_MAX_TOKENS = cfg["ollama"]["max_tokens"]
OLLAMA_TEMP = cfg["ollama"]["temperature"]

# Deep /health: 503 while Ollama doesn't answer, so the backup's watcher and
# the satellite fail over instead of every turn failing here. /api/version
# answers while a model loads or generates, so only a dead Ollama trips it.
CODE_DIGEST = failover.code_digest()


def _ollama_alive() -> bool:
    return requests.get(f"{OLLAMA_HOST}/api/version", timeout=2).ok


llm_health = failover.LlmHealth(_ollama_alive)
OLLAMA_NUM_CTX = cfg["ollama"].get("num_ctx", 8192)
# Wait this long for the first words (GPU: well under 1 s; CPU-only: raise it).
OLLAMA_READ_TIMEOUT = float(cfg["ollama"].get("read_timeout_seconds", 12))
OLLAMA_DEADLINE = float(cfg["ollama"].get("deadline_seconds", 40))
OLLAMA_KEEP_ALIVE = cfg["ollama"]["keep_alive"]
OLLAMA_INTERACTION_KEEP_ALIVE = cfg["ollama"].get("interaction_keep_alive", "15m")
# "{{persona:...}}" lines come from the voice pack speaking now (antigua_core/voices.py);
# a voice switch changes the personality with the sound. Rendered once per voice.
_PROMPT_TEMPLATES = prompts.load(cfg["ollama"]["system_prompt_file"])
voices.use_state_file(core_settings.DATA_DIR / "voice_state.json")


@functools.lru_cache(maxsize=16)
def _system_prompt(pack_id: str, kind: str = "full") -> str:
    """The prompt in the voice speaking now, cached per voice and kind (prompts.py)."""
    return prompts.system_prompt(_PROMPT_TEMPLATES, pack_id, kind)

AUDIO_OUT_DIR = Path(cfg["tts"]["output_dir"])
AUDIO_OUT_DIR.mkdir(parents=True, exist_ok=True)
_AUDIO_TMP_DIR = Path("/dev/shm") if Path("/dev/shm").is_dir() else AUDIO_OUT_DIR
STATIC_AUDIO_DIR = Path(__file__).parent / "static_audio"

REMOTE_TTS_URL = cfg.get("tts", {}).get("remote_url", "http://127.0.0.1:5500/tts")
# Tried when remote_url fails — the backup's Kokoro serves the same voice blend.
FALLBACK_TTS_URL = cfg.get("tts", {}).get("fallback_url", "")
# Delivery rate for the remote Kokoro voice (1.0 = default). Slower reads more
# naturally; the remote server clamps to a sane range.
TTS_SPEED = cfg.get("tts", {}).get("speed", 0.9)

AUDIO_TTL = cfg["server"]["audio_ttl_seconds"]

MQTT_BROKER = cfg["mqtt"]["broker"]
MQTT_PORT = cfg["mqtt"]["port"]

CONVERSATION_TTL = 300  # 5 minutes
MAX_HISTORY = 6

# Core modules read config through antigua_core.settings; must run before any
# core class is instantiated. mqtt_publish is wired up after it is defined.
core_settings.configure(cfg)


# The internet-backed skills (services.py).
PROVIDERS = services.build_providers()


# PinedaView — the kiosk screen (antigua_core/pineda.py).
# Over MCP; the standby's when this box's pineda-web is down (the kiosk's
# nginx fails over to it too).
pineda = (
    pineda_connect(core_settings.PINEDA_URL, core_settings.PINEDA_STANDBY_URL,
                   token_file=core_settings.PINEDA_TOKEN_FILE, device=core_settings.PINEDA_DEVICE)
    if core_settings.PINEDA_URL else None
)

# The cameras, the door chime and the back-door good morning (services.py).
security = services.build_security(cfg, pineda, services.SecurityHooks(
    announce=lambda text, lang="en": UNPROMPTED.security(text, lang),
    chime=lambda: UNPROMPTED.play_static("door_chime.wav"),
    morning_news=lambda: _shows_morning_news()))
if security is not None:
    security.start()

# Followed TV shows (antigua_core/shows.py): checked a few times a day; what's
# new rides on the morning greeting, or "what's new on my shows".
def _shows_morning_news() -> str:
    if not core_settings.SHOWS_ENABLED:
        return ""   # the movie watchlist's news rides with the shows' (both or neither)
    from antigua_core import shows
    _, follows = watch_skill.shows_state()
    today = shows.today_local()
    items = follows.take(today)
    films = watch_skill.movies_state()
    if films is not None:
        items += films.watchlist.take(today)
    return shows.spoken_news(items)


if core_settings.SHOWS_ENABLED:
    from antigua_core import shows as _shows_mod
    _client, _follows = watch_skill.shows_state()
    _shows_mod.Checker(_follows, _client, every_s=core_settings.SHOWS_CHECK_HOURS * 3600).start()

# Movies (antigua_core/movies.py): the watchlist and tomorrow's showtimes at
# the preferred theater, checked a few times a day. Off without a TMDB key.
if core_settings.MOVIES_ENABLED and watch_skill.movies_state() is not None:
    from antigua_core import movies as _movies_mod
    _movies_mod.Checker(watch_skill.movies_state(), every_s=core_settings.SHOWS_CHECK_HOURS * 3600).start()

# Lambdas for late binding — UNPROMPTED and
# timer_mirror are defined below.
timers = TimerManager(
    on_fire=lambda label, kind="timer", message=None: UNPROMPTED.timer_fired(label, kind, message),
    on_change=lambda: timer_mirror and timer_mirror.push(),
)
# Running timers show in the display's moon-climate mini card.
# Both pineda-webs get them, so the standby's screen has them if the kiosk
# fails over to it.
timer_mirror = (TimerMirror(
    [pineda_connect(u, token_file=core_settings.PINEDA_TOKEN_FILE)
     for u in (core_settings.PINEDA_URL, core_settings.PINEDA_STANDBY_URL) if u],
    timers.list_active) if pineda else None)


# The internet going out is said once it has been out a while (a blip isn't
# news), and its return only if the outage was said. Not overnight.
_NET_SAY_AFTER = 120
_NET_SAY_HOURS = "07:00-23:00"


def _on_net_change(state, cause, outage):
    mqtt_client.publish("antigua/net", json.dumps(netstatus.monitor.snapshot()), qos=1, retain=True)
    if state == "offline":
        Timer(_NET_SAY_AFTER, _say_net_down, args=(outage,)).start()
    elif outage and outage.get("said") and in_hours(_NET_SAY_HOURS):
        text = (f"The internet's back. It was out for "
                f"{sysinfo.duration_words(outage['end'] - outage['start'])}.")
        if UNPROMPTED.speak(text):
            log.info("Net: said %r", text)


def _say_net_down(outage):
    mon = netstatus.monitor
    if mon.state != "offline" or not mon.outages or mon.outages[-1] is not outage:
        return                                # back already, or a newer outage
    if not in_hours(_NET_SAY_HOURS):
        return
    text = (f"Heads up, the internet's out. It looks like {netstatus.CAUSES[mon.cause]}. "
            "Timers, alarms, the TV and most lights still work.")
    if UNPROMPTED.speak(text):
        outage["said"] = True
        log.info("Net: said %r", text)


memory_store = MemoryStore()
list_store = ListStore()
speaker_profiles = SpeakerProfiles()

mesh_identity = MeshIdentity()
mesh_peers = PeerRegistry()
mesh_auth = MeshAuth()
mesh_sync = MeshSync(memory_store=memory_store, list_store=list_store, node_id=mesh_identity.node_id)
mesh_worker = MeshWorker(identity=mesh_identity, peers=mesh_peers, sync=mesh_sync)
core_settings.mesh_notify_mutation = mesh_worker.notify_mutation
mesh_router = MeshSkillsRouter(
    identity=mesh_identity,
    peers=mesh_peers,
    local_dispatcher=lambda text, spk, conv: pipeline.dispatch_text(
        text, conversation_id=conv or "", speaker=spk, quiet=True
    ),
)


# The one-shot jobs (music and search routers, JSON writing): the chat's own
# model, context and keep-alive, so Ollama never reloads for them.
OLLAMA_TASKS = OllamaTasks(
    host=OLLAMA_HOST,
    model=OLLAMA_MODEL,
    num_ctx=OLLAMA_NUM_CTX,
    keep_alive=OLLAMA_INTERACTION_KEEP_ALIVE,
    router_timeout=core_settings.SEARCH_ROUTER_TIMEOUT,
    search_enabled=core_settings.SEARCH_ROUTER_ENABLED,
    music_enabled=bool(cfg.get("music", {}).get("llm_fallback", True)),
)



# faster-whisper downloads its model automatically on first use — no local
# model path to validate. The old whisper.cpp startup check is gone.


conversations = ConversationStore()
_SHADOW_LOG_LOCK = Lock()
_SHADOW_CHECK_TIMEOUT_S = 6.0   # shadow checks: nothing waits on the answer


def check_addressed(heard: str, last: str, after_wake: bool = False) -> bool:
    """Is this speech meant for Antigua? Conversation mode's guard, and the
    check after a fresh wake word on turns no skill claimed."""
    return chat.is_addressed(
        heard, last, after_wake=after_wake,
        ollama_host=OLLAMA_HOST,
        model=OLLAMA_MODEL,
        timeout=core_settings.CHAT_ADDRESSEE_TIMEOUT,
        keep_alive=OLLAMA_INTERACTION_KEEP_ALIVE,
        num_ctx=OLLAMA_NUM_CTX,
    )


def classify_memory(text: str):
    """Sorts a "remember ..." the guard's rules couldn't place; one word out."""
    if core_settings.MEMORY_CLASSIFIER != "local":
        return None
    return household_memory.ask_ollama(
        text, ollama_host=OLLAMA_HOST, model=OLLAMA_MODEL,
        timeout=core_settings.CHAT_ADDRESSEE_TIMEOUT,
        keep_alive=OLLAMA_INTERACTION_KEEP_ALIVE, num_ctx=OLLAMA_NUM_CTX)


# The address the Pi fetches reply audio from (fixed at startup).
_LOCAL_IP = server_common.address_toward(MQTT_BROKER, default="10.77.0.1")


def get_local_ip() -> str:
    """This host's address as the Pi sees it."""
    return _LOCAL_IP


def base_url() -> str:
    """This server as the Pi and Music Assistant reach it: http://<lan ip>:<port>."""
    return f"http://{get_local_ip()}:{cfg['server']['port']}"


def audio_url_for(wav: str | Path) -> str:
    """Where the satellite fetches a reply or sound file (served by GET /audio/)."""
    return f"{base_url()}/audio/{Path(wav).name}"


# ── MQTT Client ─────────────────────────────────────────────────────────────

mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="antigua-server")


def _handle_security_mqtt(topic: str, raw_payload: bytes | str) -> None:
    if security is None:
        return
    try:
        payload = json.loads(raw_payload) if isinstance(raw_payload, (bytes, str)) else raw_payload
    except (ValueError, TypeError):
        log.debug("Security MQTT: non-JSON payload on %s", topic)
        return
    if not isinstance(payload, dict):
        return

    try:
        if topic == "antigua/security/visitor":
            cam = payload.get("camera", "front_door")
            people = payload.get("people")
            if isinstance(people, str):
                people = [people]
            has_unknown = bool(payload.get("has_unknown", False))
            security.announce_visitor(cam, people=people, has_unknown=has_unknown, source="mqtt:antigua")

        elif topic == "double-take/matches":
            cam = payload.get("camera", "front_door")
            name = payload.get("name")
            is_match = payload.get("match", True)
            if is_match and name:
                security.announce_visitor(cam, people=[name], source="mqtt:double-take")
            elif not is_match or not name:
                security.announce_visitor(cam, people=[], has_unknown=True, source="mqtt:double-take")

        elif topic == "frigate/events":
            after = payload.get("after") or {}
            if after.get("label") == "person":
                cam = after.get("camera", "front_door")
                sub_label = after.get("sub_label")
                sub_labels = after.get("sub_labels") or []
                people = []
                if sub_label:
                    people.append(sub_label)
                if isinstance(sub_labels, list):
                    for sl in sub_labels:
                        if isinstance(sl, dict) and "label" in sl:
                            people.append(sl["label"])
                        elif isinstance(sl, str):
                            people.append(sl)
                security.announce_visitor(cam, people=people, source="mqtt:frigate")
    except Exception:
        log.exception("Security MQTT: failed processing %s", topic)


def _alarm_acked(payload: dict) -> None:
    echo_gate.stopped()   # the ringing clone is quiet: speaker ID trusts the mic again
    mqtt_routes.alarm_acked(payload)


def _display_paired(payload: dict) -> None:
    """A phone typed the pairing code Antigua read out (pineda-web)."""
    text = paired_line(str(payload.get("name") or ""))
    Thread(target=lambda: UNPROMPTED.speak(text) and log.info("Pineda: said %r", text),
           daemon=True, name="pair-said").start()


def _mqtt_router() -> mqtt_routes.MqttRouter:
    """What this server listens for on MQTT."""
    router = mqtt_routes.MqttRouter()
    # The wake word interrupting a reply: stop publishing what's left of it.
    router.on("antigua/stop", lambda _payload: turn.request_stop())
    router.on("antigua/alarm_ack", _alarm_acked)
    router.on("antigua/alarm_sync_request", lambda _payload: timers.publish_schedule())
    router.on("antigua/display_paired", _display_paired)
    router.on(voice_offer.ACK_TOPIC, voice_offers.on_ack)
    if security is not None:
        for topic in ("antigua/security/visitor", "double-take/matches", "frigate/events"):
            router.on(topic, lambda payload, topic=topic: _handle_security_mqtt(topic, payload))
    if music is not None:
        # Music ducking: the kitchen bridge says when someone starts and stops
        # talking (wake word / follow-up speech -> reSpeaker VAD end of speech).
        router.on("antigua/unducked", mqtt_routes.rewind_after_duck(music))
        router.on("antigua/listening",
                  lambda payload: music.on_listening(bool(payload.get("active"))))
    return router


def mqtt_connect():
    router = _mqtt_router()
    mqtt_client.on_connect = router.on_connect
    mqtt_client.on_message = router.on_message
    server_common.mqtt_connect(mqtt_client, MQTT_BROKER, MQTT_PORT)


# An alarm rings (repeats) until it's stopped or the satellite's cap.
_ALARM_RING_HOLD_S = 300


def _note_audio(topic: str, audio_url: str) -> None:
    """A cloned voice is about to play: hold the mic's echo gate (an alarm rings longer)."""
    echo_gate.note_published(audio_url, hold_s=_ALARM_RING_HOLD_S if topic == "antigua/alarm" else 0.0)


def mqtt_publish(topic, payload):
    server_common.publish_json(mqtt_client, topic, payload, on_audio=_note_audio)


# Core modules (TimerManager etc.) publish through this hook.
core_settings.mqtt_publish = mqtt_publish


# ── Translation ─────────────────────────────────────────────────────────────

_TRANSLATE_PROMPT = (
    "Translate this reply from a home voice assistant into " + SPANISH_STYLE + ", as "
    "she would say it out loud. Keep every name, title and "
    "number exactly as written. In weather, a bare number is a temperature in "
    "degrees Fahrenheit: \"It's 89\" is \"Hace 89 grados\", never a clock time. "
    "Output only the translation.\n\n{text}")

_TO_ENGLISH_PROMPT = (
    "Translate this request to a home voice assistant from Spanish into plain English, "
    "as a short spoken command or question. Keep every name, title, place and number "
    "exactly as written (\"pon Bad Bunny\" is \"play Bad Bunny\"). Output only the "
    "translation.\n\n{text}")


def _ollama_once(prompt, num_predict):
    r = requests.post(f"{OLLAMA_HOST}/api/generate", timeout=6, json={
        "model": OLLAMA_MODEL, "prompt": prompt,
        "stream": False, "think": False, "keep_alive": OLLAMA_INTERACTION_KEEP_ALIVE,
        "options": {"temperature": 0, "num_predict": num_predict, "num_ctx": OLLAMA_NUM_CTX}})
    r.raise_for_status()
    return (r.json().get("response") or "").strip().strip('"')


def translate_to_spanish(text):
    """Spanish for a skill reply spanish.py has no template for (weather,
    calc, sports...). ~0.4s on the 4B model; None on failure, and the reply
    is spoken in English instead."""
    t0 = time.time()
    try:
        out = _ollama_once(_TRANSLATE_PROMPT.format(text=text), 120)
    except Exception as e:
        log.warning("Spanish translation failed (speaking English): %s", e)
        return None
    log.info("Translated [%.2fs]: %r -> %r", time.time() - t0, text, out)
    return out or None


def translate_to_english(text):
    """English for a Spanish request no spanish.py rule knows, so the skills
    can route it ("¿cómo va a estar el clima mañana?" → the weather). None on
    failure."""
    t0 = time.time()
    try:
        out = _ollama_once(_TO_ENGLISH_PROMPT.format(text=text), 60)
    except Exception as e:
        log.warning("English translation of a Spanish request failed: %s", e)
        return None
    log.info("Request in English [%.2fs]: %r -> %r", time.time() - t0, text, out)
    return out or None


# ── Speaker ID (SpeechBrain ECAPA-TDNN) ──────────────────────────────────────
# Primary only — the backup doesn't have torch/speechbrain installed, and the
# safety property (identify_speaker absent -> always fall through to the
# disambiguation prompt) means that's a declared capability difference, not
# a bug. ~20MB model, runs CPU-only in a thread parallel to transcribe() so
# it costs approximately zero wall-clock time (see antigua_core/pipeline.py).

SPEAKER_MIN_AUDIO_S = 1.5  # below this, identification is unreliable — ask instead
# Set when torch/speechbrain turn out to be missing (as in the primary's venv as of
# 2026-09-24), so that's logged once instead of as a warning on every turn.
_speaker_deps_missing = False


def _load_speaker_model():
    from speechbrain.inference.speaker import EncoderClassifier
    return EncoderClassifier.from_hparams(
        source="speechbrain/spkrec-ecapa-voxceleb",
        savedir=str(Path(__file__).parent.parent / "models" / "spkrec-ecapa-voxceleb"),
    )


_speaker_model = LazyModel("speaker ID model (SpeechBrain ECAPA-TDNN)", _load_speaker_model)


def _learn_game_names():
    """The display's games ("Tetris Zero"), so "play Tetris" routes to them."""
    from antigua_core.intents.games import set_game_words
    try:
        names = [g["name"] for g in pineda.games_list()]
    except Exception as e:  # the display down, or an older build without games
        log.info("Games: none learned (%s)", e)
        return
    set_game_words(names)
    log.info("Games: %s", ", ".join(names) or "none")


def _warm_speaker_model():
    global _speaker_deps_missing
    try:
        _speaker_model.get()
    except ImportError as e:
        _speaker_deps_missing = True
        log.warning("Speaker ID disabled until restart — %s (needs torch, torchaudio, speechbrain)", e)
    except Exception:
        log.warning("Speaker ID model failed to preload; the first turn will retry", exc_info=True)


def _wav_duration_s(audio_path: str) -> float:
    try:
        with wave.open(audio_path, "rb") as wf:
            return wf.getnframes() / wf.getframerate()
    except Exception:
        return 0.0


def extract_speaker_embedding(audio_path: str) -> list[float] | None:
    """Return a 192-dim embedding, or None if the clip is too short to trust
    or extraction fails. Never raises — a speaker-ID failure must never take
    down the pipeline."""
    if _wav_duration_s(audio_path) < SPEAKER_MIN_AUDIO_S:
        return None
    try:
        import soundfile as sf
        import torch
        data, sr = sf.read(audio_path, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)  # stereo -> mono
        sig = torch.from_numpy(data).unsqueeze(0)
        model = _speaker_model.get()
        if sr != 16000:
            import torchaudio
            sig = torchaudio.functional.resample(sig, sr, 16000)
        emb = model.encode_batch(sig).squeeze().tolist()
        return emb
    except ImportError as e:
        global _speaker_deps_missing
        _speaker_deps_missing = True
        log.warning("Speaker ID disabled until restart — %s (needs torch, torchaudio, speechbrain)", e)
        return None
    except Exception as e:
        log.warning("Speaker embedding extraction failed: %s", e)
        return None


def analyze_voice_clip(audio_path: str) -> dict:
    """voice_training's view of one recording: seconds of speech in it
    (Silero VAD) and the speaker embedding of just that speech, so a short
    "Alexa" in a 3-second window isn't averaged with room noise.
    {"speech_s": 0.0} when there's nothing to use. Never raises."""
    try:
        import numpy as np
        import soundfile as sf
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        data, sr = sf.read(audio_path, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != 16000:
            import torch
            import torchaudio
            data = torchaudio.functional.resample(torch.from_numpy(data), sr, 16000).numpy()
            sr = 16000
        spans = get_speech_timestamps(data, VadOptions(min_silence_duration_ms=200, speech_pad_ms=120))
        speech_s = sum(s["end"] - s["start"] for s in spans) / sr
        if not spans:
            return {"speech_s": 0.0}
        voiced = np.concatenate([data[s["start"]:s["end"]] for s in spans])
        import torch
        emb = _speaker_model.get().encode_batch(torch.from_numpy(voiced).unsqueeze(0)).squeeze().tolist()
        return {"speech_s": speech_s, "embedding": emb}
    except Exception as e:
        log.warning("Voice training: clip analysis failed: %s", e)
        return {"speech_s": 0.0}


# ── "Train my voice": recording a voice to speak with (voice_record.py) ─────


def _lan_ip() -> str:
    """The address phones on the LAN reach this host at (for the QR link):
    phone.link_host if set, else the default route's address."""
    host = (cfg.get("phone") or {}).get("link_host")
    if host:
        return str(host)
    return server_common.address_toward("192.0.2.1", default="127.0.0.1")   # TEST-NET: the default route


def _voice_record_card(card):
    """The recording card on the display (the voice_training takeover):
    the QR while waiting, then "Recording X's voice"; None takes it down."""
    if pineda is None:
        return
    def go():
        try:
            if card is None:
                if pineda.takeover_kind() == "voice_training":
                    pineda.clear_takeover()
            elif pineda.takeover_kind() == "voice_training":
                pineda.update_takeover({"voice": card, "seconds": 3600})
            else:
                pineda.show_takeover(card, seconds=3600)   # Pineda's ceiling; each step renews it
        except Exception as e:  # noqa: BLE001 — the phone still works without the screen
            log.info("Voice recording: card didn't land: %s", e)
    Thread(target=go, daemon=True, name="voice-record-card").start()


voice_recorder = voice_record.Recorder(
    core_settings.DATA_DIR, publish=lambda topic, payload: mqtt_publish(topic, payload),
    analyze=lambda path: analyze_voice_clip(path),
    transcribe=lambda path, lang: transcribe(path, prefer=lang).get("text", ""),
    show_card=_voice_record_card,
    link=lambda token: f"{phone_http.link_base(cfg, _lan_ip())}/rec/{token}",
)


# A finished recording session -> its pack built, pitch-matched, then offered
# once on the kitchen speaker (voice_offer.py, 2026-12-07).
voice_offers = voice_offer.VoiceOffers(
    core_settings.DATA_DIR, core_settings.BASE_DIR, AUDIO_OUT_DIR,
    synthesize=lambda text, lang, voice: synthesize(text, lang, voice=voice),
    audio_url=audio_url_for,
    publish=lambda topic, payload: mqtt_publish(topic, payload),
    tts_base=REMOTE_TTS_URL.rsplit("/", 1)[0],
    clear_prompt=lambda: _system_prompt.cache_clear(),
    busy=lambda: voice_recorder.active() is not None,
)
voice_recorder.on_finished = voice_offers.session_finished


def identify_speaker(audio_path: str) -> str | None:
    """Backend.identify_speaker — resolve audio to an enrolled person, or
    None. Safety property: below the similarity floor (or too little audio),
    always None, never a guess. See antigua_core/speaker_id.py."""
    if _speaker_deps_missing or not speaker_profiles.enrolled_people():
        return None  # nobody enrolled (server/scripts/enroll_speaker.py): nothing could match
    embedding = extract_speaker_embedding(audio_path)
    if embedding is None:
        return None
    match = speaker_profiles.identify(embedding)
    if match is None:
        return None
    person, score = match
    end = time.time()     # the clip arrived just now; it ran for its length before that
    if echo_gate.heard_clone_of(person, end - echo_gate.wav_seconds(audio_path) - 0.5, end):
        log.info("Speaker ID: %s (similarity=%.3f) dropped: %s's cloned voice was playing",
                 person, score, person)
        return None
    log.info("Speaker ID: %s (similarity=%.3f)", person, score)
    return person


# ── LLM (Ollama) ────────────────────────────────────────────────────────────


# The chat model. A hung or reloading model must not hold the turn past the
# kitchen bridge's 60 s read timeout: past that the bridge has given up, and a
# late reply is spoken out of nowhere. 12 s bounds the wait for the first token
# (and any stall after it); 40 s bounds the whole stream.
CHAT_LLM = ChatModel(
    host=OLLAMA_HOST,
    model=OLLAMA_MODEL,
    num_ctx=OLLAMA_NUM_CTX,
    keep_alive=OLLAMA_INTERACTION_KEEP_ALIVE,
    max_tokens=OLLAMA_MAX_TOKENS,
    temperature=OLLAMA_TEMP,
    timeout=(2, OLLAMA_READ_TIMEOUT),
    deadline_s=OLLAMA_DEADLINE,
)


def _weather_lines(transcript: str, history: list[dict[str, str]]) -> list[str] | None:
    """The weather for a turn that asks about it (or follows up on it), else None."""
    if not wants_weather_context(transcript, history):
        return None
    return [weather_skill.context_for_prompt(PROVIDERS.weather_provider, transcript),
            "Answer weather questions only from the data above; if it is not there, say you don't have it."]


# How a chat turn's messages are written (chat_prompt.py).
CHAT_PROMPT = ChatPrompt(
    system_prompt=lambda kind: _system_prompt(voices.active().id, kind),
    weather=_weather_lines,
    alerts=PROVIDERS.nws_alerts_cache.format_for_prompt,
)


def ask_llm_stream(transcript, conversation_id="", extra_context=None, max_tokens_override=None,
                   temperature_override=None, grounding_context=None, grounding_mode=None,
                   language="en", turn_hint=None, talk=False):
    """Stream LLM response, yielding complete sentences as they arrive.
    talk: a talk turn with no data behind it (pipeline) — the short chat prompt.

    Caller is responsible for synthesizing and publishing each yielded sentence.
    Conversation history is saved after the last sentence is consumed.
    temperature_override drops creativity for grounded answers (search results),
    where invention is a bug, not personality.
    """
    t0 = time.time()
    history = conversations.get_messages(conversation_id) if conversation_id else []
    chat = ChatTurn(transcript, extra_context, talk=talk and not grounding_context,
                    language=language, turn_hint=turn_hint)
    messages, weather_injected = CHAT_PROMPT.messages(chat, history)
    # A turn with house_now's weather behind it has its weather claims checked
    # against the real conditions in the pipeline (claims.py), so true ones
    # ("56 and cloudy") are spoken and made-up ones still never are.
    snap = house_now.get()
    weather_injected = weather_injected or bool(
        extra_context is None and not grounding_context and snap is not None and snap.facts().temp_f is not None)

    check = _claim_check(grounding_context, grounding_mode, weather_injected=weather_injected)
    reply = ChatStream(CHAT_LLM, messages, check=check,
                       max_tokens=max_tokens_override, temperature=temperature_override)
    yield from reply
    if reply.failed:
        return
    if "ungrounded" in reply.dropped and not reply.spoke:
        # Everything the model said was invented: say so rather than go silent.
        reply.text = ("The recipe doesn't say." if grounding_mode == "recipe"
                      else "I couldn't find a clear answer for that.")
        yield reply.text
    if conversation_id and reply.text:
        conversations.remember(conversation_id, transcript, reply.text)
    log.info("LLM stream [%.2fs] %d chars", time.time() - t0, len(reply.text))


def _claim_check(
    grounding_context: str | None, grounding_mode: str | None, *, weather_injected: bool
) -> Callable[[str], str | None]:
    """Why a sentence must not be said (chat_stream.ChatStream's check), or None.

    Weather claims need the real conditions behind them (claims.py); with
    sources behind the turn, every claim must be in them, and a recipe's
    numbers must be the recipe's.
    """
    def check(sentence: str) -> str | None:
        if not weather_claim_allowed(sentence, weather_injected):
            return "invented weather"
        if grounding_context and (
                unsupported_claims(sentence, grounding_context)
                or (grounding_mode == "recipe" and not recipe_claims_ok(sentence, grounding_context))):
            return "ungrounded"
        return None
    return check



# ── TTS ─────────────────────────────────────────────────────────────────────

# Kept this long after its last use (a hit refreshes it), so fixed replies —
# timer confirmations, recipe steps, calc answers — stay instant. Bounded by
# the 7-day retention policy and by size; prune_audio evicts the oldest.
# Speech: the local TTS server, then the backup's when it's set (server.yaml tts:).
TTS = TtsClient(
    out_dir=AUDIO_OUT_DIR,
    urls=tuple(url for url in (REMOTE_TTS_URL, FALLBACK_TTS_URL) if url),
    timeout=(2, 15),
    speed=TTS_SPEED or None,
    learn_names=True,
)


def synthesize(text, lang="en", voice=None, tone=None):
    """_synthesize, noting which person's cloned voice the wav is in, so speaker
    ID doesn't take it for them while it plays (echo_gate.py)."""
    voice = voice or voices.active().id
    path = TTS.synthesize(text, lang, voice, tone)
    pack = voices.packs().get(voice)
    if path and pack is not None and pack.sound:
        echo_gate.note_file(path, pack.person)
    return path


# Said or played without being asked: alarms, alerts, chimes (house voice).
UNPROMPTED = Unprompted(synthesize=synthesize, publish=mqtt_publish, audio_url_for=audio_url_for)


# ── Full Pipeline ────────────────────────────────────────────────────────────
# run_pipeline lives in antigua_core.pipeline; this server contributes the
# Backend: whisper.cpp STT, qwen3.5:4b via Ollama, local Kokoro TTS, and the
# Roku/Govee MCP servers (the fallback on the backup runs its own copies).

TOOL_LOG.open(core_settings.DATA_DIR / "tool_calls.db")
mcp_hub = McpHub.from_config(cfg.get("mcp"), core_settings.BASE_DIR)
home = HomeControl(mcp_hub, cfg)

# Music Assistant (Apple Music) and drive times; their keys live in the
# gitignored MCP env file.
_SECRETS = services.secrets(cfg)
music = services.build_music(cfg, _SECRETS)
if music:
    # The web display's Now Playing card shows this while a play starts up.
    # Under the now-playing prefix (not a gated antigua/ display topic): it's
    # the feed the display already reads for the AirPlay speaker.
    music.progress = lambda p: mqtt_client.publish(
        f"{core_settings.NOW_PLAYING_PREFIX}/loading", json.dumps(p), qos=1)

commute = services.build_commute(_SECRETS)


# Who's home (their phones on the Wi-Fi) and reminders for when they get there.
arrivals = ArrivalReminders()


def _on_arrive(person: str) -> None:
    """Their phone just came back: say what was waiting for them, once
    they've had time to get from the driveway to the kitchen."""
    delay = float((cfg.get("presence") or {}).get("arrival_delay_seconds", 60))

    def speak():
        rows = arrivals.take(person)
        if not rows:
            return
        text = presence_mod.arrival_text(person, rows)
        wav_path = synthesize(clean_for_tts(text), voice=voices.default().id, tone="alert")
        if wav_path:
            mqtt_publish("antigua/play", {"audio_url": audio_url_for(wav_path)})
            log.info("Arrival: told %s %d reminder(s)", person, len(rows))

    if arrivals.pending(person):
        Timer(delay, speak).start()


presence = Presence(cfg, on_arrive=_on_arrive)

# Other rooms' speakers through Music Assistant ("tell the bedroom ...").
announcer = Announcer(cfg, music.ma if music else None) if (cfg.get("announce") or {}).get("rooms") else None
announce_mod.install(announcer)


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
    write_json=OLLAMA_TASKS.write_json,
    route_music_with_llm=OLLAMA_TASKS.route_music,
    identify_speaker=identify_speaker,
    voice_trainer=voice_training.Trainer(
        speaker_profiles, analyze_voice_clip, core_settings.DATA_DIR,
        household_member=household.canonical,
        cloned=lambda person: bool(voices.clones_of(person)), forget_clone=lambda person: _forget_cloned_voice(person),
        record=lambda lang, speaker: voice_recorder.begin(lang, speaker)),
    voice_offers=voice_offers,
    transcribe_careful=STT.transcribe_careful if STT.can_be_careful else None,
    translate_to_spanish=translate_to_spanish,
    translate_to_english=translate_to_english,
    static_audio_dir=STATIC_AUDIO_DIR,
    home=home,
    music=music,
    commute=commute,
    pineda=pineda,
    security=security,
    knowledge=PROVIDERS.knowledge,
    recipes=PROVIDERS.recipes,
    remember_exchange=conversations.remember,
    check_addressed=check_addressed,
    classify_memory=classify_memory,
    last_reply=lambda cid: next((m["content"] for m in reversed(conversations.get_messages(cid))
                                 if m.get("role") == "assistant"), ""),
    set_history_limit=conversations.set_max_history,
    presence=presence if presence.enabled else None,
    arrivals=arrivals,
    announcer=announcer,
    mesh_router=mesh_router,
))

run_pipeline = pipeline.run_pipeline


# ── Background Cleanup ────────────────────────────────────────────────────


# ── HTTP Server ──────────────────────────────────────────────────────────────


class AntiguaHandler(AlarmRoutes, RecipeRoutes, MeshRoutes, AntiguaRequestHandler):
    alarm_timers = timers
    audio_dirs = (_AUDIO_TMP_DIR, AUDIO_OUT_DIR, STATIC_AUDIO_DIR)
    byte_ranges = True
    upload_dir = _AUDIO_TMP_DIR
    publish = staticmethod(mqtt_publish)
    audio_url_for = staticmethod(audio_url_for)
    mesh_identity = mesh_identity
    mesh_peers = mesh_peers
    mesh_auth = mesh_auth
    mesh_sync = mesh_sync
    mesh_router = mesh_router

    def healthy(self) -> bool:
        """Healthy while the model answers (llm_health); a 503 sends the bridge to the backup."""
        return llm_health.ok()

    def recipe_show(self, rid):
        return recipe_favorites.open_from_menu(rid)

    def do_GET(self):
        parsed = urlparse(self.path)
        if ambient.serve(self, parsed.path):
            return
        if parsed.path == "/health":
            llm_ok = llm_health.ok()
            self.send_json(200 if llm_ok else 503,
                       {"status": "ok" if llm_ok else "llm_down", "model": OLLAMA_MODEL,
                        "code": CODE_DIGEST, "mcp": mcp_hub.status()})
        elif parsed.path.startswith("/audio/"):
            filepath = server_common.audio_file(parsed.path[len("/audio/"):],
                                                _AUDIO_TMP_DIR, AUDIO_OUT_DIR, STATIC_AUDIO_DIR)
            if filepath is not None:
                try:
                    data = filepath.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/ogg" if filepath.suffix == ".ogg" else "audio/wav")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    log.debug("Client disconnected while fetching audio %s", filepath.name)
            else:
                self.send_json(404, {"error": "audio not found"})
        elif parsed.path == "/memories":
            self._handle_memories()
        elif parsed.path == "/lists":
            self._handle_lists()
        elif parsed.path == "/tool_calls":
            # Every MCP tool call, newest first, with the turn that made it.
            q = parse_qs(parsed.query)
            self.send_json(200, {"calls": TOOL_LOG.recent(
                since=float(q.get("since", ["0"])[0]), limit=min(int(q.get("limit", ["50"])[0]), 500),
                conversation=q.get("conversation", [None])[0])})
        elif parsed.path == "/presence":
            self.send_json(200, {"people": presence.snapshot()})
        elif parsed.path == "/vinyl/tv":
            # The kitchen bridge asks before fingerprinting a clip.
            self.send_json(200, {"playing": home.tv_playing()})
        elif parsed.path == "/vinyl":
            self.send_json(200, {"song": vinyl_state.current()})
        elif parsed.path == "/timers":
            # Mirrored by the fallback on the backup, which rings these if this
            # box is down when they're due.
            self.send_json(200, {"timers": timers.snapshot()})
        elif self.route_alarms("GET") or self.route_recipes("GET") or self.route_mesh("GET"):
            pass
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/stt":
            self._handle_stt()
        elif parsed.path == "/pipeline":
            self._handle_pipeline()
        elif parsed.path == "/pipeline_text":
            self.handle_pipeline_text()
        elif parsed.path == "/voice_take":
            self._handle_voice_take()
        elif parsed.path == "/shadow_followup":
            self._handle_shadow_followup()
        elif parsed.path == "/handoff":
            self._handle_handoff()
        elif parsed.path == "/vinyl":
            data = self.read_json()
            if data is not None:
                vinyl_state.set_state(data)
                self.send_json(200, {"ok": True})
        elif self.route_alarms("POST") or self.route_recipes("POST") or self.route_mesh("POST"):
            pass
        else:
            self.send_json(404, {"error": "not found"})

    def do_PATCH(self):
        if not self.route_alarms("PATCH"):
            self.send_json(404, {"error": "not found"})

    def do_DELETE(self):
        if not (self.route_alarms("DELETE") or self.route_recipes("DELETE") or self.route_mesh("DELETE")):
            self.send_json(404, {"error": "not found"})

    def _handle_handoff(self):
        """The fallback, handing back what it owned while this box was down:
        alarms (replace ours), and memories/lists when it changed them."""
        data = self.read_json()
        if data is None:
            return
        if isinstance(data.get("timers"), list):
            timers.take_handoff(data["timers"])
        if isinstance(data.get("memories"), list):
            memory_store.replace(data["memories"])
        if isinstance(data.get("lists"), dict):
            list_store.replace(data["lists"])
        log.warning("Took back from the fallback: %s", ", ".join(
            k for k in ("timers", "memories", "lists") if k in data) or "nothing")
        self.send_json(200, {"ok": True})

    def _handle_memories(self):
        """Return active (non-expired) memories as JSON for the display."""
        entries = memory_store.active()
        self.send_json(200, {"memories": entries})

    def _handle_lists(self):
        """Return every named list as JSON — minimum viable surface until a
        phone-viewable page exists (out of scope for Phase 3)."""
        self.send_json(200, {"lists": list_store.all_lists()})

    def _handle_stt(self):
        audio = server_common.read_body(self, server_common.MAX_AUDIO_BYTES)
        if audio is None:
            return
        tmp = _AUDIO_TMP_DIR / f"_in_{uuid.uuid4().hex[:8]}.wav"
        tmp.write_bytes(audio)
        result = transcribe(str(tmp))
        tmp.unlink(missing_ok=True)
        self.send_json(200, result)

    def _handle_pipeline(self):
        tmp = self.save_upload()
        if tmp is None:
            return
        # LLM down: answer 503 before anything is spoken, and the kitchen
        # bridge sends the turn to the backup. It retries here with
        # X-No-Divert when the backup can't be reached either.
        if self.headers.get("X-No-Divert") != "1" and not llm_health.ok():
            tmp.unlink(missing_ok=True)
            log.warning("LLM down — diverting this turn to the backup")
            self.send_json(503, {"error": "llm unavailable", "divert": True})
            return

        conv_id = self.conversation_header()
        follow_up = self.headers.get("X-Follow-Up", "0") == "1"
        # Optional: stream reply chunks to another antigua/* topic instead of
        # the Pi's antigua/play (the kitchen bridge's reSpeaker output mode).
        play_topic = self.headers.get("X-Play-Topic", "antigua/play")
        if not play_topic.startswith("antigua/"):
            play_topic = "antigua/play"
        capture = self.headers.get("X-Voice-Capture")
        if capture:
            # A guided voice-training recording (voice_training.py): the
            # bridge's wake-word score for it rides along.
            woke = self.headers.get("X-Wake-Heard")
            result = voice_training_skill.run_capture(
                str(tmp), conv_id, capture, woke=None if woke is None else woke == "1",
                play_topic=play_topic)
            log.info("Voice capture %s: wake peak=%s frames=%s gated=%s", capture,
                     self.headers.get("X-Wake-Peak"), self.headers.get("X-Wake-Frames"),
                     self.headers.get("X-Wake-Gated"))
        else:
            result = run_pipeline(str(tmp), conversation_id=conv_id, follow_up=follow_up,
                                  play_topic=play_topic)
        tmp.unlink(missing_ok=True)
        self.respond_turn(result)

    def _handle_voice_take(self):
        """A "train my voice" take from the kitchen bridge (X-Take-Id)."""
        audio = server_common.read_body(self, server_common.MAX_AUDIO_BYTES)
        if audio is None:
            return
        take_id = self.headers.get("X-Take-Id", "")
        tmp = _AUDIO_TMP_DIR / f"_take_{uuid.uuid4().hex[:8]}.wav"
        tmp.write_bytes(audio)
        try:
            ok = voice_recorder.take_arrived(take_id, str(tmp))
        finally:
            tmp.unlink(missing_ok=True)
        self.send_json(200, {"ok": ok})

    def _handle_shadow_followup(self):
        """Shadow follow-ups (2026-11-27): the kitchen bridge sends speech it
        heard in a wake-word-only follow-up window. Transcribe it, ask whether
        it was meant for Antigua, log the verdict and answer nothing — no
        dispatch, no MQTT, no status. The log is for tuning before plain
        speech is ever allowed to open a turn there."""
        audio = server_common.read_body(self, server_common.MAX_AUDIO_BYTES)
        if audio is None:
            return
        tmp = _AUDIO_TMP_DIR / f"_shadow_{uuid.uuid4().hex[:8]}.wav"
        tmp.write_bytes(audio)
        conv = self.conversation_header()
        # Natural follow-ups, Phase 0b: the conversation's language for STT (a
        # short "sí" is what language ID gets wrong), and the follow-up's voice
        # against the person who woke her (the voice lock), both logged only.
        prefer = conversation_state.language_of(conv)
        try:
            t0 = time.time()
            stt = transcribe(str(tmp), prefer=prefer) if prefer else transcribe(str(tmp))
            heard = pipeline.strip_wake_prefix(pipeline.correct_transcript(stt["text"]))
            stt_s = time.time() - t0
            emb = None if _speaker_deps_missing else extract_speaker_embedding(str(tmp))
        finally:
            tmp.unlink(missing_ok=True)
        voices = speaker_profiles.scores(emb) if emb else {}
        woke = conversation_state.speaker_of(conv)
        last = unquote(self.headers.get("X-Last-Reply", ""))[:600]
        try:
            features = json.loads(self.headers.get("X-Shadow-Features", "") or "{}")
        except json.JSONDecodeError:
            features = {}
        t1 = time.time()
        check = dict(ollama_host=OLLAMA_HOST, model=OLLAMA_MODEL,
                     keep_alive=OLLAMA_INTERACTION_KEEP_ALIVE, num_ctx=OLLAMA_NUM_CTX)
        # Nothing waits on this answer, so the checks get time to finish (5 of
        # the first 42 timed out at 2.5 s); the two run side by side.
        with ThreadPoolExecutor(max_workers=2) as pool:
            old = pool.submit(chat.follow_up_verdict, heard, last, timeout=_SHADOW_CHECK_TIMEOUT_S, **check)
            new = pool.submit(chat.to_her_verdict, heard, last, timeout=_SHADOW_CHECK_TIMEOUT_S, **check)
            verdict, reason = old.result()
            to_her, to_her_reason = new.result()
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "conversation_id": conv,
            "last": last, "heard": heard,
            "addressed": verdict, "reason": reason,
            "to_her": to_her, "to_her_reason": to_her_reason,
            "asked": last.rstrip().endswith("?"),
            "lang": stt.get("language", "en"), "prefer": prefer,
            "woke": woke, "voices": voices,
            "same_voice": (voices.get(woke) if woke else None),
            "stt_s": round(stt_s, 2), "check_s": round(time.time() - t1, 2),
            "features": features,
        }
        log.info("Shadow follow-up: %r -> %s (%s), to her: %s, voice %s vs %s", heard,
                 {True: "YES", False: "NO", None: "?"}[verdict], reason,
                 {True: "YES", False: "NO", None: "?"}[to_her], entry["same_voice"], woke)
        try:
            with _SHADOW_LOG_LOCK, open(core_settings.DATA_DIR / "shadow_followup.jsonl", "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            log.warning("Shadow follow-up log write failed: %s", e)
        self.send_json(200, {"transcript": heard, "addressed": verdict, "reason": reason})





# ── Main ────────────────────────────────────────────────────────────────────


def _forget_cloned_voice(person: str) -> None:
    """"Remove my voice" by the person themself (voice_training.py): delete the packs
    of their cloned voice, drop it from the TTS server's memory and empty the
    audio caches, which may hold it. The backup's copy of the pack text goes at
    the next deploy_fallback (its sync deletes too)."""
    gone = voices.forget(person)
    _system_prompt.cache_clear()
    for vid in gone:
        try:
            requests.post(REMOTE_TTS_URL.rsplit("/", 1)[0] + "/voices/forget", json={"voice": vid}, timeout=5)
        except requests.RequestException as e:
            log.warning("Voices: TTS didn't take forget %s (%s); restart antigua-tts", vid, e)
    for f in AUDIO_OUT_DIR.glob("cache_*.wav"):
        f.unlink(missing_ok=True)
    log.warning("Voices: removed %s's cloned voice (%s) at their request", person, ", ".join(gone) or "none")


def _warm_voice_lines():
    """Background thread, once after a start: synthesize every voice pack's fixed
    lines (lines.yaml openers, goodbyes, warm, warm_es) into the TTS cache, so a
    voice's first chat opener or switch greeting is instant. Cached ones are skipped."""
    time.sleep(90)   # after the model warmup and the first turns' rush
    n = 0
    for pack in voices.packs().values():
        for key, lang in (("openers", "en"), ("goodbyes", "en"), ("warm", "en"), ("warm_es", "es")):
            for line in pack.lines.get(key, []):
                try:
                    synthesize(line, lang, voice=pack.id)
                    n += 1
                except Exception:
                    log.debug("voice warm failed: %s %r", pack.id, line, exc_info=True)
    if n:
        log.info("Voice packs: %d fixed lines warm across %d voices", n, len(voices.packs()))


def _preload_weather_tts():
    """Background thread: keep the home forecast (and any prewarm cities) fresh
    and pre-generate TTS for the plain 'what's the weather' answer so the most
    common query is instant. Content-addressable TTS caching does the rest."""
    while True:
        try:
            PROVIDERS.weather_provider.prewarm(core_settings.WEATHER_PREWARM_CITIES)
            if PROVIDERS.rates_provider is not None:
                PROVIDERS.rates_provider.prewarm()
            reply = weather_skill.answer("what's the weather", PROVIDERS.weather_provider)
            if reply:
                synthesize(reply)
                log.info("Pre-warmed weather TTS: %s", reply)
        except Exception:
            log.debug("weather prewarm failed", exc_info=True)
        time.sleep(core_settings.WEATHER_TTL)


# (event, headline) -> when announced. Forgotten after two days, so a process
# that runs for months doesn't keep every alert it ever saw; NWS alerts last
# hours, and a re-issue after that has a new headline anyway.
_announced_alerts: dict = {}
_ANNOUNCED_KEEP_S = 2 * 86400


def _severe_alert_watch():
    """Speak a newly-issued Severe or Extreme NWS alert for home, unprompted.

    The one case where volunteering weather is clearly right. Minor/Moderate
    advisories stay silent; each alert is announced at most once.
    """
    while True:
        try:
            if core_settings.WEATHER_SEVERE_ALERTS:
                now = time.time()
                for k in [k for k, t in _announced_alerts.items() if now - t > _ANNOUNCED_KEEP_S]:
                    del _announced_alerts[k]
                for a in PROVIDERS.nws_alerts_cache.get() or []:
                    if a.get("severity") not in ("Severe", "Extreme"):
                        continue
                    key = (a.get("event", ""), a.get("headline", ""))
                    if key in _announced_alerts:
                        continue
                    _announced_alerts[key] = now
                    msg = f"Heads up — {a.get('headline') or a.get('event')}."
                    wav = synthesize(clean_for_tts(msg), voice=voices.default().id, tone="alert")
                    if wav:
                        url = audio_url_for(wav)
                        mqtt_publish("antigua/play", {"audio_url": url})
                        log.warning("Announced severe alert: %s", a.get("event"))
        except Exception:
            log.debug("severe alert watch failed", exc_info=True)
        time.sleep(core_settings.NWS_ALERTS_TTL)


_RAIN_WATCH_POLL_S = 120          # IEM publishes a mosaic every ~5 min
_RAIN_WATCH_LOG = core_settings.DATA_DIR / "rain_watch.jsonl"


def _rain_watch():
    """Say rain is coming, or has started, unprompted (radar.RainWatch decides
    what and when; this owns hours and speaking). Each new frame with rain
    within the scan radius is logged to data/rain_watch.jsonl for tuning."""
    from antigua_core import radar as radar_skill
    watch = radar_skill.RainWatch(lead_min=core_settings.WEATHER_RAIN_ALERT_LEAD_MIN)
    last_valid = None
    while True:
        try:
            if core_settings.WEATHER_RAIN_ALERTS and netstatus.online():
                a = PROVIDERS.weather_provider.radar.refresh()
                g = a.grid if a else None
                if g is not None and g.valid != last_valid:
                    last_valid = g.valid
                    text = watch.step(g, time.time())
                    said = bool(text) and in_hours(core_settings.WEATHER_RAIN_ALERT_HOURS)
                    if text and not said:
                        log.info("Rain watch: quiet hours, not saying %r", text)
                    if said and UNPROMPTED.speak(text):
                        log.info("Rain watch: said %r", text)
                    if g.raining_here or g.nearest_mi is not None or text:
                        rnd = lambda v: None if v is None else round(v, 1)  # noqa: E731
                        with open(_RAIN_WATCH_LOG, "a") as f:
                            f.write(json.dumps({
                                "valid": g.valid.isoformat(), "here": g.raining_here,
                                "here_dbz": rnd(g.here_dbz), "nearest_mi": rnd(g.nearest_mi),
                                "arrival_min": rnd(g.arrival_min), "arrival_dbz": rnd(g.arrival_dbz),
                                "stop_min": rnd(g.stop_min),
                                "motion": [rnd(v) for v in g.motion] if g.motion else None,
                                "text": text, "said": said}) + "\n")
        except Exception:
            log.debug("rain watch failed", exc_info=True)
        time.sleep(_RAIN_WATCH_POLL_S)


_FLIGHT_WATCH_TICK_S = 20


def _flight_watch():
    """Tracked flights (antigua_core/flight_watch.py): milestones, delays and
    when to leave, spoken at any hour (user decision 2026-12-03). The tracker
    decides how often it reads FlightAware and the ADS-B feeds; this only
    speaks what it returns."""
    from antigua_core import flight_watch
    tracker = flight_watch.get()
    while True:
        try:
            if core_settings.FLIGHTS_ENABLED and tracker.active() and netstatus.online():
                for text in tracker.tick():
                    if UNPROMPTED.speak(text):
                        log.info("Flight watch: said %r", text)
        except Exception:
            log.exception("flight watch failed")
        time.sleep(_FLIGHT_WATCH_TICK_S)


def main():
    log.info("Antigua Server starting...")
    mqtt_connect()
    sweeps = (
        lambda: server_common.prune_audio(AUDIO_OUT_DIR, AUDIO_TTL, tts_client.CACHE_TTL_S, tts_client.CACHE_MAX_BYTES),
        conversations.cleanup,
        pipeline.cleanup_pending,
    )
    Thread(target=server_common.run_cleanup_loop, args=(sweeps,), daemon=True).start()

    # Restore persisted timers so they survive restarts
    timers._load()
    if timer_mirror:
        timer_mirror.push()   # the reloaded timers, or clear a list left from before a crash
        timer_mirror.keep_fresh()

    # Pre-warm caches so first request is instant
    mcp_hub.warm()
    home.warm()
    STT.warm()
    if speaker_profiles.enrolled_people():
        # The first turn after a restart paid ~1.1s for this, mid-turn.
        Thread(target=_warm_speaker_model, daemon=True).start()
    Thread(target=STT.keep_careful, args=(lambda: music is not None and music.playing(),),
           daemon=True, name="careful keeper").start()
    if pineda is not None:
        Thread(target=_learn_game_names, daemon=True).start()
    if music is not None:
        music.refresh_names()   # names STT may mishear, for re-hearing
    Thread(target=PROVIDERS.nws_alerts_cache.get, daemon=True).start()
    for _src in [s["name"] for s in core_settings.NEWS_SOURCES]:
        Thread(target=PROVIDERS.news_cache.get, args=(_src,), daemon=True).start()

    # Pre-warm weather TTS so simple weather queries are instant
    Thread(target=_preload_weather_tts, daemon=True).start()
    Thread(target=_warm_voice_lines, daemon=True, name="voice warm").start()
    voice_offers.start()

    # Speak newly-issued severe weather alerts for home, unprompted
    Thread(target=_severe_alert_watch, daemon=True).start()

    # Say rain is coming (or has started) from the radar mosaic, unprompted
    Thread(target=_rain_watch, daemon=True, name="rain watch").start()

    # Tracked flights: milestones, ETA and when to leave, unprompted
    Thread(target=_flight_watch, daemon=True, name="flight watch").start()

    # Is the internet up, and if not why (antigua_core/netstatus.py). Retained
    # on antigua/net so the display and the satellite can show it.
    # Electricity per question, measured on this box (antigua_core/energy.py).
    if energy.start():
        turn_timing.on_start = energy.on_turn_started
        turn_timing.on_finish = lambda t0, t1, route, notes: energy.on_turn_finished(
            t0, t1, route, qa=bool(notes.get("qa")))

    netstatus.monitor = netstatus.NetStatus()
    netstatus.monitor.listeners.append(_on_net_change)
    netstatus.monitor.start()

    presence.start()
    mesh_worker.start()
    # The Ask Antigua shortcut on the household's phones (LAN port + key).
    phone_http.start(cfg, lambda text, conv, person: pipeline.dispatch_text(
        text, conversation_id=conv, follow_up=True, quiet=True, speaker=person,
        source="phone"), presence if presence.enabled else None, recorder=voice_recorder)

    host = cfg["server"]["host"]
    port = cfg["server"]["port"]
    core_settings.AMBIENT_BASE_URL = base_url()   # Music Assistant's way back
    server = ThreadingHTTPServer((host, port), AntiguaHandler)
    log.info("HTTP on %s:%d", host, port)
    log.info("Whisper: %s (CPU fallback: faster-whisper %s)%s",
             STT.settings.gpu_url or "no GPU server", STT.settings.model,
             "" if STT.settings.detect_language else ", language detection off")
    log.info("Ollama:  %s", OLLAMA_MODEL)
    log.info("TTS:     %s (fallback: %s)", REMOTE_TTS_URL, FALLBACK_TTS_URL or "none")
    log.info(
        "Conversation memory: %ds TTL, %d max msgs",
        CONVERSATION_TTL,
        MAX_HISTORY,
    )
    log.info("PinedaView: %s", "enabled" if core_settings.DISPLAY_ENABLED else "disabled")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Shutting down...")
        mqtt_client.loop_stop()
        mqtt_client.disconnect()
        server.server_close()


if __name__ == "__main__":
    main()
