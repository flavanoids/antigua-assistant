"""Kitchen-mic bridge — runs on the primary.

Connects to the reSpeaker Lite (kitchen-mic.local) as an aioesphomeapi client,
using continuous_external_trigger: calls start_va once to bypass the device's
on-device micro_wake_word entirely, then runs Antigua's own openWakeWord
"alexa" model against the continuous PCM stream — same wake word as every
other mic in the house (Decision A, confirmed 2026-09-21). On detection, it
records the follow-up utterance using Silero VAD for endpointing (mirroring
antigua_satellite.py's WakeWordDetector + VoiceRecorder on the Pi) and POSTs
the WAV to antigua_server.py's existing /pipeline endpoint on localhost —
no changes to antigua_server.py itself, and the bridge runs in its own venv
(kitchen-mic/bridge/venv/) so it can't affect the production venv/process.

Response playback needs no code here: antigua_core/pipeline.py already
publishes every real response to MQTT topic "antigua/play", and
antigua_satellite.py (audio-output-only since 2026-09-21) already subscribes
and plays it through the Pi speakers — confirmed working end to end
2026-09-21. A connection watchdog (below) guards against the aioesphomeapi
audio stream silently going stale, mirroring the Pi's old MicStream watchdog.

Follow-up/multi-turn mode: after a response, a short window opens where
the wake word continues the same conversation_id. Plain speech opens a turn
only when the reply asked a question, a recipe is open, or chat mode is on
(see FOLLOW_UP_SPEECH_TRIGGER and expects_reply below). The tricky part is that this bridge doesn't play audio itself (the
Pi does, over MQTT antigua/play), so it has no direct signal for when
playback actually finishes. It subscribes to MQTT antigua/done — republished
by antigua_satellite.py's play-queue worker once a response's audio has
fully finished playing — and only arms the follow-up window then, so it
isn't listening for a follow-up while Antigua is still mid-sentence.

Failover (2026-09-24): if server_url refuses the connection (antigua-server
down, host up), the turn goes to fallback_server_url (the backup) instead. A
second copy of this bridge runs on the backup with standby_for_host set: it
leaves the reSpeaker alone while that host answers, takes the device over
once it stops answering, and hands it back when it returns. ESPHome lets
only one client own the voice stream, so the two copies never both listen;
the no-audio watchdog retries until the other side has let go.
"""

import asyncio
import json
import logging
import re
import socket
import time
import uuid
import wave
from collections import deque
from pathlib import Path
from urllib.parse import quote

import numpy as np
import paho.mqtt.client as mqtt
import requests
import yaml
from aioesphomeapi import APIClient
from aioesphomeapi.model import (
    MediaPlayerCommand,
    MediaPlayerState,
    VoiceAssistantEventType,
)
from openwakeword.model import Model as WakeWordModel
from openwakeword import VAD

logging.basicConfig(
    level=logging.INFO,
    # Milliseconds, so wake -> cue -> reply timing can be read off the log.
    format="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("kitchen-bridge")

HERE = Path(__file__).parent
CONFIG_PATH = HERE / "config.yaml"
CAPTURES_DIR = HERE / "captures"
CAPTURES_DIR.mkdir(exist_ok=True)

# ── Audio / detection constants — mirrors the retired mic code in antigua_satellite.py
# (same wake word, same thresholds) so kitchen behavior matches every other
# mic in the house (docs/decisions.md, 2026-09-21).
SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
WAKE_WORD = "alexa"
# 0.75 (2026-09-28): 95 kitchen turns since 09-24 — every real command scored
# >= 0.75, while 8 of 37 false wakes (TV, talk nearby) scored 0.62-0.70.
# 0.80 / 4 frames (2026-11-15): 4 confirm frames (320ms) and 0.80 threshold
# eliminate TV dialogue false triggers (all recent TV false wakes had runs of <= 3 frames).
WAKE_WORD_THRESHOLD = 0.80
WAKE_WORD_CONFIRM_FRAMES = 4
# No energy gate (removed 2026-10-01): it skipped frames under RMS 150, so in
# a quiet room openWakeWord saw "Alexa" with holes in it and every quiet frame
# reset the confirm count — a replayed "Alexa" + pause at moderate volume
# never fired. It was a Pi CPU saver; on the primary a frame costs ~1.5ms.
# Near-misses (2026-10-01): a score burst that peaks at NEAR_MISS_SCORE or
# more without waking is logged and its audio saved, so misses can be tuned
# from data — before this a missed "Alexa" left no trace at all.
NEAR_MISS_SCORE = 0.4
# Speech gate (2026-11-02): the stock "alexa" model scores dog barks/whines
# 0.8-1.0. A wake frame now also needs Silero VAD >= WAKE_VAD_GATE somewhere
# in the last ~1s (the whole word; openWakeWord's own 0.4-0.56s slice put a
# real "Alexa" at 0.71 on its 3rd confirm frame). From a week
# of captures: Whisper-labelled barks/non-speech peaked at VAD 0.02-0.47
# (28 of 35 under 0.5); real "Alexa"s 0.88-0.95, other speech >= 0.6.
# Gated bursts are logged as near-misses with "gated" so it can be retuned.
WAKE_VAD_GATE = 0.5
NEAR_MISS_AUDIO_S = 2.5
DEBOUNCE_S = 3.0
OWW_CHUNK_BYTES = 1280 * SAMPLE_WIDTH  # 80ms, matches openWakeWord's expected frame size
# openWakeWord keeps a rolling window of audio features, and the bridge stops
# feeding it while recording/muted.
# Left alone, the window still holds the last "Alexa", so the next loud sound
# of any kind scored 1.0 and re-woke Antigua — the "Oh"/"Yep" turns answered
# with "didn't catch that" (2026-09-23). Flushing silence through it clears it.
OWW_FLUSH = np.zeros(SAMPLE_RATE * 2, dtype=np.int16)

VAD_CHUNK_SAMPLES = 480  # 30ms
VAD_CHUNK_BYTES = VAD_CHUNK_SAMPLES * SAMPLE_WIDTH
# Silence that ends a command (config end_silence_ms). 800 ms (400 before
# 2026-12-04): a natural pause before the last word of a question ended
# the turn early, and fast canned answers landed the instant speech stopped.
VAD_SILENCE_LIMIT_MS = 800
VAD_SILENCE_THRESHOLD = 0.3
# What counts as the command having started (2026-09-25): a single 30ms blip
# ~0.2s after the wake word (the wake cue or the tail of "Alexa") used to
# count, so the user's natural pause after "Alexa" read as end of speech and
# the recording ended at 0.7s with only "Bye!" in it. Now speech must last
# SPEECH_START_CHUNKS frames in a row, and nothing in the first
# WAKE_TAIL_IGNORE_S of a wake-word turn counts. 1.1s (0.3s before 2026-11-02):
# the wake cue plays across the kitchen speaker for ~0.85s; ignoring only 0.3s
# let the cue itself trip VAD and set _has_speech=True, so the user's natural
# pause before speaking reached 400ms silence and cut the recording at 1.2s
# before the command was spoken.
SPEECH_START_CHUNKS = 3
WAKE_TAIL_IGNORE_S = 1.1
MAX_RECORDING_S = 15
MIN_UTTERANCE_S = 0.3
NO_SPEECH_TIMEOUT_S = 3.0  # give up if no speech at all follows the wake word/preroll
# VAD-miss fallback (2026-09-22): a wake-word turn whose VAD never crossed the
# speech threshold used to be dropped silently — "Alexa, what time is it?"
# got no reply at all. If the window had real energy, send it to STT anyway;
# an empty transcript gets the server's "didn't catch that" reply instead of
# silence. Follow-up turns still drop silently (TV-loop guard).
FALLBACK_LOUD_RMS = 250
FALLBACK_MIN_LOUD_S = 0.35  # short commands like "what time is it" are ~0.5s

WATCHDOG_CHECK_S = 5     # how often to check for a stalled stream
# No audio at all for this long -> force reconnect. 15s (30 until 2026-10-15):
# gaps that recovered on their own peaked at 8.4s over a week of logs, real
# stalls ran 30s+, and every second here is a second the kitchen is deaf.
WATCHDOG_STALL_S = 15
# Mic stream gaps (2026-10-01): wakes sometimes feel 1-2s late though the
# detector fires ~50ms after the word. A gap this long between audio packets
# means the reSpeaker's stream stalled or bunched up on Wi-Fi.
AUDIO_GAP_WARN_S = 0.3
AUDIO_GAP_LOG_EVERY_S = 10

SERVER_URL = "http://localhost:9393/pipeline"
# (connect, read). The connect timeout is what matters when a server is down:
# the backup's wg0 address blackholes rather than refusing while that box is
# off, and a bare timeout=60 (until 2026-10-15) left the mic muted and the LED
# "thinking" for a full minute per turn. The read timeout must stay above the
# server's own worst case (its LLM first-sentence deadline), or the server
# speaks a reply after the bridge has given up on the turn.
POST_TIMEOUT = (2, 60)

# Standby mode (config standby_for_host): probe that host's sshd, not
# antigua-server — a host that is up keeps its own bridge, which fails over
# per turn via fallback_server_url, so standby should only take the device
# when the whole host is gone.
STANDBY_PROBE_PORT = 22
STANDBY_POLL_S = 5
STANDBY_DOWN_AFTER = 3   # consecutive misses before taking the device
STANDBY_UP_AFTER = 2     # consecutive hits before handing it back

# Follow-up/multi-turn — mirrors antigua_satellite.py's pre-retirement constants
FOLLOW_UP_MODE = True
FOLLOW_UP_TIMEOUT_S = 8          # how long the follow-up window stays open
FOLLOW_UP_ARM_DELAY_MS = 400     # grace period after antigua/done before listening
FOLLOWUP_VAD_TRIGGER_THRESHOLD = 0.5  # speech-prob bar to open a follow-up turn
# Plain speech (no wake word) opening a follow-up turn — off since 2026-09-24.
# On the night of 2026-09-23 nearly every nonsense reply came from it: side
# conversations, a video and Antigua's own trailing audio got transcribed and
# answered. The window still accepts the wake word to continue the conversation.
FOLLOW_UP_SPEECH_TRIGGER = False
SLEEP_WORDS = frozenset(["thank you", "thanks", "stop", "stop listening", "goodbye", "that's all"])
# Safety ceiling on the playback mute in case antigua/done is ever lost.
# A flat 20s (until 2026-10-01) ran out mid-reply on long answers (knowledge,
# recipes) and unmuted the mic while Antigua was still talking — 12 times in
# a week. Now: AWAITING_REPLY_MUTE_S until the server answers (matches the
# POST timeout), then sized to the reply text.
AWAITING_REPLY_MUTE_S = 60
REPLY_MUTE_BASE_S = 10
REPLY_CHARS_PER_S = 12   # Kokoro speaks ~15; slower here so the ceiling errs long
REPLY_MUTE_MAX_S = 180
# TV-voice-hijack guard (2026-09-21): a false wake near the soundbar used to
# loop indefinitely — every response re-armed an 8s follow-up window that the
# TV's dialogue kept filling. Capping consecutive follow-up turns ends any
# such loop after at most MAX_FOLLOWUP_TURNS responses; conversation resumes
# normally with an explicit wake word.
MAX_FOLLOWUP_TURNS = 2
# Answers without the wake word (2026-10-01): when the server flags a reply
# expects_reply — a fixed skill question with a pending handler ("Which one?",
# "Do you have everything?", "Want me to play Friday's?"), never LLM text —
# the follow-up window takes plain speech. The 09-23 loops came from speech
# windows after every reply; this one only follows a question, opens after
# antigua/done (so not on Antigua's own voice), and an answer that doesn't
# get another question back closes it. MAX_ANSWER_TURNS caps a run of them.
MAX_ANSWER_TURNS = 6
# Cooking (2026-10-06): while a recipe is open the server flags every recipe
# reply expects_reply + recipe_mode, so "next"/"repeat that" right after a step
# needs no wake word. A checklist or a whole recipe runs well past 6 answers;
# this is only a backstop for a loop. A non-recipe reply closes the run anyway.
MAX_RECIPE_TURNS = 40
ANSWER_SPEECH_CHUNKS = 3  # 90ms of speech in a row opens the turn, not a blip
# Conversation mode (2026-10-04): "let's chat" — the server flags its replies
# chat_mode, and while it's on every follow-up window takes plain speech, with
# no turn cap. The server's addressee check is the guard against the TV and
# side conversations (it ends the chat silently); here the window just stays
# open longer, and the wake word may cut a reply short.
CHAT_TIMEOUT_S = 20
# Barge-in: "Alexa" while a chat reply plays on the Pi stops it. The mic hears
# that reply (no AEC for the Pi's speakers), so the bar is well above
# WAKE_WORD_THRESHOLD — her own voice must never trip it.
BARGE_IN_THRESHOLD = 0.9

# LED + user button (2026-09-23). led_state values must match the led_state
# action in esphome/kitchen-mic.yaml; the device runs the animations, the
# bridge only says which state and, while recording, how loud the voice is.
# LED_ANSWER (2026-10-06): the follow-up window takes plain speech (a skill
# question or a recipe step) — green, so it reads differently from
# LED_FOLLOWUP's dim cyan, where the wake word is still needed.
LED_IDLE, LED_LISTENING, LED_THINKING, LED_SPEAKING, LED_FOLLOWUP, LED_ERROR, LED_DND, LED_CHAT, LED_ANSWER = range(9)
# Long press toggles do-not-disturb. Off until the reSpeaker is reflashed with
# the GPIO3 pull-up (esphome/kitchen-mic.yaml, 2026-09-24): the floating pin
# fired 38 phantom long presses overnight 09-23 and left DND stuck on 06:05-09:27,
# silently ignoring every "Alexa" that morning. Flip back to True after the reflash.
BUTTON_DND_ENABLED = False
LED_LEVEL_INTERVAL_S = 0.08  # one level update per openWakeWord-sized frame
LED_LEVEL_FLOOR_DB = -50.0   # dBFS mapped to level 0; floor + span maps to 1
LED_LEVEL_SPAN_DB = 40.0

# reply_output: device — the server streams this mic's reply chunks here
# (X-Play-Topic) instead of antigua/play, and the bridge plays them on the
# reSpeaker so its AEC can cancel them.
DEVICE_REPLY_TOPIC = "antigua/kitchen_play"
DEVICE_PLAY_START_TIMEOUT_S = 5
DEVICE_PLAY_MAX_S = 120

# Shadow follow-ups (2026-11-27, config shadow_followup): in a follow-up
# window that needs the wake word, speech is still captured and sent to the
# server's /shadow_followup, which transcribes it, asks whether it was meant
# for Antigua and logs the answer (data/shadow_followup.jsonl). Nothing is
# answered, ducked or lit: this only gathers evidence for whether plain-speech
# follow-ups could come back safely (see FOLLOW_UP_SPEECH_TRIGGER).
SHADOW_SILENCE_CHUNKS = 27   # ~0.8 s under VAD_SILENCE_THRESHOLD ends a capture
SHADOW_MAX_S = 10
SHADOW_PREROLL_CHUNKS = 8    # ~240 ms before the speech run
SHADOW_HF_HZ = 2000          # speech aimed at the mic keeps more energy above this

STATE_LISTENING = "listening"
STATE_RECORDING = "recording"
STATE_FOLLOWUP = "followup"
STATE_CAPTURE = "capture"     # a guided voice-training recording (voice_training.py)
STATE_TAKE = "take"           # "train my voice": the phone's Start/Stop (voice_record.py)

# Guided voice training: after the countdown's beep has played (antigua/done),
# record a fixed window — no endpointing — and score the wake word in it the
# way live detection would, without letting it start a turn.
CAPTURE_PREROLL_S = 0.3       # someone quick starts on the beep
CAPTURE_MAX_S = 8.0           # a server asking for longer gets this
CAPTURE_LEVEL_EVERY_S = 0.1   # mic level to the display card
VOICE_LEVEL_TOPIC = "antigua/voice_level"

# "Train my voice": the server publishes start/stop on TAKE_TOPIC when the
# phone page's button is pressed; the bridge records everything in between
# (no wake word, no endpointing) and posts it to /voice_take.
TAKE_TOPIC = "antigua/voice_take"
# antigua/ask (2026-12-07, voice_offer.py): the server asks a question
# unprompted ("Your new voice is ready. Would you like to switch to it?"). The
# bridge plays it only when idle, opens the answer window without the wake
# word after it, as for a skill's question, and says on ASK_ACK_TOPIC whether
# it did, so a busy kitchen gets asked again later.
ASK_TOPIC = "antigua/ask"
ASK_ACK_TOPIC = "antigua/ask_ack"
TAKE_MAX_S = 180              # a forgotten Stop ends here


class KitchenBridge:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        # The event loop only weakly references tasks; hold fire-and-forget
        # ones here so they aren't garbage-collected mid-flight.
        self._bg_tasks: set[asyncio.Task] = set()
        self.client = APIClient(
            address=cfg["device"]["host"],
            port=cfg["device"].get("port", 6053),
            password=None,
            noise_psk=cfg["device"].get("noise_psk"),
        )
        self.oww = WakeWordModel(vad_threshold=0.0)
        self.vad = VAD()
        self.wake_vad = VAD()  # speech gate for wake frames (see WAKE_VAD_GATE)

        self.wake_threshold = float(cfg.get("wake_threshold", WAKE_WORD_THRESHOLD))
        self.confirm_frames = int(cfg.get("confirm_frames", WAKE_WORD_CONFIRM_FRAMES))

        self.state = STATE_LISTENING
        self._oww_buf = bytearray()
        self._oww_preroll = deque(maxlen=3)  # last few raw chunks, prepended on trigger
        self._confirm_count = 0
        self._recent = deque(maxlen=int(NEAR_MISS_AUDIO_S * SAMPLE_RATE / 1280))  # near-miss audio
        self._burst_peak = 0.0   # highest score in the current burst
        self._burst_run = 0      # longest run of frames >= threshold in it
        self._burst_gated = 0.0  # best score the speech gate rejected in it
        self._gap_count = 0
        self._gap_max = 0.0
        self._gap_logged_t = 0.0
        self._last_activation = 0.0

        self._vad_buf = bytearray()
        self._utterance_frames = bytearray()
        self._silent_chunks = 0
        self._max_silent_chunks = int(cfg.get("end_silence_ms", VAD_SILENCE_LIMIT_MS)) // 30
        self._has_speech = False
        self._recording_start = 0.0
        self._follow_up_turn = False
        self._max_speech_prob = 0.0
        self._preroll_bytes = 0

        self._last_audio_t = 0.0

        # Guided voice training (STATE_CAPTURE)
        self._raw_ring = deque(maxlen=int(CAPTURE_PREROLL_S * SAMPLE_RATE * SAMPLE_WIDTH / 512) + 1)
        self._capture: dict | None = None      # the server's voice_capture for the next done
        self._voice_train = False              # a training session is running: no turn caps
        self._answer_window: float | None = None
        self._cap_buf = bytearray()
        self._cap_until = 0.0
        self._cap_peak = self._cap_gated = 0.0
        self._cap_run = self._cap_best_run = 0
        self._cap_voiced = 0
        self._cap_level_at = 0.0
        self._take_id = ""
        self._take_buf = bytearray()
        self._take_until = 0.0

        # Wake cue: played on the Pi's speakers the moment the wake word fires,
        # since in external-trigger mode the device itself never knows it woke.
        self.wake_cue_url = cfg.get("wake_cue_url", "")
        # Played when conversation mode ends without a goodbye (silence, or
        # speech that wasn't for her), so it doesn't just quietly stop.
        self.chat_end_cue_url = cfg.get("chat_end_cue_url") or (
            re.sub(r"wake_cue[^\/]*\.wav", "chat_end.wav", self.wake_cue_url) if self.wake_cue_url else "")
        # "Sorry, I can't reach my server right now": a turn that failed
        # outright (no server answered, or it errored). The satellite keeps
        # cues on disk, so this still plays with antigua-server down.
        self.trouble_cue_url = cfg.get("trouble_cue_url") or (
            re.sub(r"wake_cue[^\/]*\.wav", "trouble.wav", self.wake_cue_url) if self.wake_cue_url else "")
        self.server_url = cfg.get("server_url", SERVER_URL)
        self.fallback_server_url = cfg.get("fallback_server_url", "")
        self.standby_for_host = cfg.get("standby_for_host", "")
        self.session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=5, pool_maxsize=10)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        # Follow-up window state
        self.conversation_id = ""
        self._followup_vad_buf = bytearray()
        self._followup_armed_at = 0.0
        self._followup_deadline = 0.0
        self._followup_turns = 0  # consecutive VAD-opened follow-ups, capped (see MAX_FOLLOWUP_TURNS)
        self._expect_reply = False   # last reply was a question waiting on an answer
        self._starts_playback = False  # last reply started music or a podcast
        self._recipe = False         # ...and a recipe is open (no 6-answer cap)
        self._speech_window = False  # this follow-up window takes plain speech
        self._speech_run_followup = 0
        self._chat = False           # conversation mode is on (server's chat_mode)
        self._turn = 0               # bumped per recording; a reply to an older turn
                                     # (one the wake word interrupted) is ignored

        # Mute wake-word/VAD processing while Antigua's own response is
        # playing on the Pi — mirrors antigua_satellite.py's old `_is_playing`
        # gate. The reSpeaker's on-device AEC only cancels its own speaker
        # output; it has no reference signal for audio coming out of the Pi's
        # separate speakers, so without this the mic hears its own answer and
        # re-triggers the wake word mid-playback.
        self._playing = False
        self._playing_until = 0.0  # safety deadline for the mute (see REPLY_MUTE_*)
        # The mute starts when a turn is sent, not when its reply comes back:
        # streamed LLM replies start playing on the Pi while the request is
        # still open, and an unmuted mic heard them, woke on them and answered
        # itself — on 2026-09-23 that turned every light in the house on.
        # antigua/done seen while a turn is in flight belongs to an earlier
        # reply (or the middle of this one) and must not unmute.
        self._awaiting_reply = False

        self._services = {}      # device API actions by name (start_va, led_state, ...)
        self._last_level_t = 0.0
        self._dnd = False        # long press: ignore the wake word until pressed again
        # Without the USR->D2 jumper GPIO3 reads stuck-pressed and fires a
        # phantom long_press at boot, so gestures only count once the button
        # has been seen released.
        self._button_wired = False
        self._button_key = None
        self._button_event_key = None
        self._vnr_key = None
        self._vnr = None         # latest XMOS voice-to-noise estimate (0-100)
        self._rssi_key = None
        self._rssi = None        # latest Wi-Fi RSSI (dBm)

        self._reply_on_device = cfg.get("reply_output", "pi") == "device"
        self.shadow_followup = bool(cfg.get("shadow_followup", False)) and not self.standby_for_host
        self._last_response = ""
        self._shadow_reset()
        self._media_player_key = None
        self._device_queue: asyncio.Queue = asyncio.Queue()
        self._mp_started = asyncio.Event()
        self._mp_idle = asyncio.Event()
        self._player_task = None

        self._loop = None
        self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="kitchen-bridge")
        self.mqtt.on_message = self._on_mqtt_message

        # Vinyl recognition (vinyl.py): primary only — the standby copy never
        # names records, so it never needs the proxy or shazamio.
        self.vinyl = None
        vinyl_cfg = cfg.get("vinyl") or {}
        if vinyl_cfg.get("enabled") and not self.standby_for_host:
            from vinyl import VinylListener
            base = re.sub(r"/pipeline/?$", "", self.server_url)
            self.vinyl = VinylListener(vinyl_cfg, self.mqtt, base, self._spawn, VAD)
            log.info("Vinyl recognition on (Shazam via %s)", self.vinyl.recogniser.proxy)
        # Subscribe on every (re)connect: the session is clean, so a broker
        # restart (e.g. the Pi rebooting) drops subscriptions, and paho's
        # auto-reconnect won't restore them — antigua/done would go silent.
        self.mqtt.on_connect = self._on_mqtt_connect

    def _on_mqtt_connect(self, client, userdata, flags, rc, props):
        client.subscribe("antigua/done")
        if not self.standby_for_host:
            client.subscribe(TAKE_TOPIC)
            client.subscribe(ASK_TOPIC)
        if self.vinyl is not None:
            for topic in self.vinyl.subscribe_topics:
                client.subscribe(topic)
        if self._reply_on_device:
            client.subscribe(DEVICE_REPLY_TOPIC)

    def _connect_mqtt(self):
        mqtt_cfg = self.cfg.get("mqtt", {})
        host = mqtt_cfg.get("broker", "localhost")
        port = mqtt_cfg.get("port", 1883)
        self.mqtt.connect(host, port, keepalive=60)
        self.mqtt.loop_start()
        log.info(f"MQTT connected to {host}:{port}, watching antigua/done")

    def _on_mqtt_message(self, client, userdata, msg):
        if self.vinyl is not None and msg.topic.startswith(self.vinyl.prefix + "/"):
            topic, payload = msg.topic, bytes(msg.payload)
            if not msg.retain:  # a retained play state is from the last session
                self._loop.call_soon_threadsafe(self.vinyl.on_mqtt, topic, payload)
            return
        if msg.topic == TAKE_TOPIC:
            try:
                cmd = json.loads(msg.payload)
            except ValueError:
                return
            if not msg.retain and isinstance(cmd, dict):
                self._loop.call_soon_threadsafe(self._on_take, cmd)
            return
        if msg.topic == ASK_TOPIC:
            try:
                cmd = json.loads(msg.payload)
            except ValueError:
                return
            if not msg.retain and isinstance(cmd, dict):
                self._loop.call_soon_threadsafe(self._on_ask, cmd)
            return
        if msg.topic == "antigua/done":
            if not self._reply_on_device:
                self._loop.call_soon_threadsafe(self._on_playback_done)
        elif msg.topic == DEVICE_REPLY_TOPIC:
            url = json.loads(msg.payload).get("audio_url", "")
            if url:
                self._loop.call_soon_threadsafe(self._device_queue.put_nowait, url)

    def _on_playback_done(self):
        if self._awaiting_reply:
            return
        self._playing = False
        if self.state == STATE_TAKE:
            return                          # recording a take: nothing to arm
        if self._capture is not None and self.state != STATE_RECORDING:
            self._start_capture()
            return
        if FOLLOW_UP_MODE and self.state != STATE_RECORDING:
            self._arm_followup()

    def _arm_followup(self):
        if not self.conversation_id:
            self._led_idle()
            return  # nothing to follow up on (e.g. woken but no response sent yet)
        if self._chat:
            self._speech_window, cap = True, None
        elif self._expect_reply:
            cap = MAX_RECIPE_TURNS if self._recipe else MAX_ANSWER_TURNS
            # A voice-training session asks a dozen short questions ("ready?").
            self._speech_window = self._voice_train or self._followup_turns < cap
        else:
            self._speech_window = FOLLOW_UP_SPEECH_TRIGGER and self._followup_turns < MAX_FOLLOWUP_TURNS
            cap = MAX_FOLLOWUP_TURNS
        if (self._expect_reply or FOLLOW_UP_SPEECH_TRIGGER) and not self._speech_window:
            log.info(f"=== FOLLOW-UP CAP ({cap}) REACHED — WAKE WORD REQUIRED TO CONTINUE ===")
        self._speech_run_followup = 0
        self._shadow_reset()
        now = time.time()
        self.state = STATE_FOLLOWUP
        self._followup_vad_buf.clear()
        self._oww_buf.clear()
        self._oww_preroll.clear()
        self._confirm_count = 0
        self._followup_armed_at = now + FOLLOW_UP_ARM_DELAY_MS / 1000
        timeout = CHAT_TIMEOUT_S if self._chat else FOLLOW_UP_TIMEOUT_S
        if self._speech_window and self._answer_window:
            timeout = self._answer_window  # "say ready when you're there": time to walk
        self._followup_deadline = now + FOLLOW_UP_ARM_DELAY_MS / 1000 + timeout
        how = ("chatting, no wake word needed" if self._chat
               else "answer, no wake word needed" if self._speech_window else "wake word")
        log.info(f"=== FOLLOW-UP WINDOW OPEN ({timeout}s, {how}) ===")
        if not (self._chat or self._speech_window) or self._starts_playback:
            # Only the wake word can open the next turn, and it ducks again
            # itself — so restore the music now, not 8s later ("Playing X"
            # then a near-silent wait read as "it's not playing"). After a
            # reply that started playback, restore it even with the window
            # open: follow-up speech ducks again when recording starts.
            self._publish_listening(False)
        self._led(LED_CHAT if self._chat else LED_ANSWER if self._speech_window else LED_FOLLOWUP)

    def _end_conversation(self):
        # Deliberately does NOT touch self._playing — a sleep word or a
        # garbage-triggered end can still have a response playing out loud
        # (e.g. "No problem"), and un-muting early would let the mic hear
        # that and misfire a new wake word mid-sentence. Only antigua/done
        # (or the safety timeout) clears the mute.
        self.state = STATE_LISTENING
        self.conversation_id = ""
        if self._chat:
            self._chat = False
            log.info("=== CONVERSATION MODE ENDED ===")
            self._cue(self.chat_end_cue_url)
        self._followup_turns = 0
        self._expect_reply = self._recipe = self._speech_window = False
        self._capture, self._voice_train, self._answer_window = None, False, None
        self._oww_buf.clear()
        self._oww_preroll.clear()
        self._confirm_count = 0
        self._followup_vad_buf.clear()
        if self._playing:
            self._led(LED_SPEAKING)
        else:
            self._led_idle()

    # ── LED / button ────────────────────────────────────────────────────────

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _led(self, state: int):
        if svc := self._services.get("led_state"):
            self._spawn(self._call_action(svc, {"state": state}))

    def _led_idle(self):
        self._led(LED_DND if self._dnd else LED_IDLE)
        # Music stays ducked for the whole exchange (reply + follow-up
        # window), not just while recording; every path back to idle lands
        # here, so this is where it's restored.
        self._publish_listening(False)

    def _led_voice_level(self, data: bytes):
        now = time.time()
        svc = self._services.get("led_level")
        if not svc or now - self._last_level_t < LED_LEVEL_INTERVAL_S:
            return
        self._last_level_t = now
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        db = 20 * np.log10(np.sqrt(np.mean(samples ** 2)) / 32768 + 1e-9)
        level = float(np.clip((db - LED_LEVEL_FLOOR_DB) / LED_LEVEL_SPAN_DB, 0.0, 1.0))
        self._spawn(self._call_action(svc, {"level": level}))

    async def _call_action(self, svc, data: dict):
        try:
            await self.client.execute_service(svc, data)
        except Exception as e:
            log.debug(f"{svc.name} failed: {e}")

    # ── reSpeaker reply output (reply_output: device) ───────────────────────

    async def _device_player(self):
        """Play queued reply chunks on the reSpeaker one at a time; when the
        queue drains, that's the equivalent of the Pi's antigua/done."""
        while True:
            url = await self._device_queue.get()
            self._mp_started.clear()
            self._mp_idle.clear()
            self.client.media_player_command(self._media_player_key, media_url=url, announcement=True)
            try:
                await asyncio.wait_for(self._mp_started.wait(), DEVICE_PLAY_START_TIMEOUT_S)
                await asyncio.wait_for(self._mp_idle.wait(), DEVICE_PLAY_MAX_S)
            except TimeoutError:
                log.warning(f"reSpeaker playback didn't start/finish: {url}")
            if self._device_queue.empty():
                self._on_playback_done()

    def _stop_device_playback(self):
        while not self._device_queue.empty():
            self._device_queue.get_nowait()
        self.client.media_player_command(self._media_player_key, command=MediaPlayerCommand.STOP)
        self._playing = False

    def _play_reply(self, url: str):
        if self._reply_on_device:
            self._device_queue.put_nowait(url)
        else:
            self.mqtt.publish("antigua/play", json.dumps({"audio_url": url}), qos=1)

    def _on_device_state(self, state):
        if state.key == self._media_player_key:
            if state.state in (MediaPlayerState.ANNOUNCING, MediaPlayerState.PLAYING):
                self._mp_started.set()
            elif state.state == MediaPlayerState.IDLE:
                self._mp_idle.set()
        elif state.key == self._vnr_key:
            self._vnr = state.state
        elif state.key == self._rssi_key:
            self._rssi = state.state
        elif state.key == self._button_key:
            if not state.state and not self._button_wired:
                self._button_wired = True
                log.info("User button released — button gestures enabled")
        elif state.key == self._button_event_key and self._button_wired:
            self._on_button(state.event_type)

    def _on_button(self, gesture: str):
        log.info(f"Button: {gesture}")
        if gesture == "single_press":
            # Push-to-talk: same as hearing the wake word, even in DND.
            if self.state != STATE_RECORDING and not self._playing:
                self._start_recording(follow_up_turn=False)
        elif gesture == "long_press":
            if not BUTTON_DND_ENABLED:
                log.info("Long press ignored — button DND disabled (see BUTTON_DND_ENABLED)")
                return
            self._dnd = not self._dnd
            if not self._dnd:
                self._reset_wake_word()
            log.info(f"Do-not-disturb {'ON — wake word ignored' if self._dnd else 'OFF'}")
            if self.state != STATE_RECORDING:
                self._end_conversation()

    async def connect(self):
        await self.client.connect(login=True)
        info = await self.client.device_info()
        log.info(f"Connected to {info.name} (esphome {info.esphome_version})")

    async def handle_start(self, conversation_id, flags, audio_settings, wake_word_phrase):
        self.client.send_voice_assistant_event(VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START, {})
        return 0

    async def handle_audio(self, data: bytes, data2=None):
        now = time.time()
        if self._last_audio_t:
            self._note_gap(now, now - self._last_audio_t)
        self._last_audio_t = now
        self._raw_ring.append(data)
        if self.state == STATE_TAKE:
            self._take_buf.extend(data)
            if now >= self._take_until:
                log.info("Voice take %s hit its time limit", self._take_id)
                self._end_take()
            return
        if self.state == STATE_CAPTURE:
            self._feed_capture(data)
            return
        if self.vinyl is not None:
            # Muted while she's talking (Pi speakers) or recording a turn.
            self.vinyl.feed(data, muted=(self._playing and not self._reply_on_device)
                            or self.state == STATE_RECORDING)
        # With replies on the reSpeaker its AEC cancels them, so keep listening
        # (the wake word interrupts); on the Pi's speakers the mic must be muted.
        if self._playing and not self._reply_on_device and self.state != STATE_RECORDING:
            if now > self._playing_until:
                log.warning("Playing-mute safety timeout — no antigua/done seen, unmuting")
                self._playing = False
                if self.state == STATE_LISTENING:
                    self._led_idle()
            else:
                if self._chat:
                    self._feed_wake_word(data, barge_in=True)
                return  # muted: avoid the mic re-triggering on Antigua's own voice
        if self.state == STATE_LISTENING:
            self._feed_wake_word(data)  # still runs in DND, so ignored wakes get logged
        elif self.state == STATE_RECORDING:
            self._feed_recording(data)
        else:
            self._feed_followup(data)

    async def handle_stop(self, abort: bool):
        self.client.send_voice_assistant_event(VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END, {})
        # continuous_external_trigger: the device shouldn't stop on its own, but
        # if it ever does (reconnect, internal timeout), immediately re-arm so
        # the stream never silently goes dead.
        log.warning(f"Device-side pipeline stop (abort={abort}) — re-arming start_va")
        await self._start_va()

    def _note_gap(self, now: float, gap: float):
        if gap < AUDIO_GAP_WARN_S:
            return
        self._gap_count += 1
        self._gap_max = max(self._gap_max, gap)
        if now - self._gap_logged_t >= AUDIO_GAP_LOG_EVERY_S:
            rssi = f", rssi={self._rssi:.0f}dBm" if self._rssi is not None else ""
            log.warning(f"Mic audio gap: {self._gap_count} gap(s) >= {AUDIO_GAP_WARN_S * 1000:.0f}ms, "
                        f"longest {self._gap_max * 1000:.0f}ms{rssi}")
            self._gap_count, self._gap_max, self._gap_logged_t = 0, 0.0, now

    def _mute_for(self, seconds: float):
        self._playing = True
        self._playing_until = time.time() + seconds

    def _end_burst(self):
        """Score fell back under NEAR_MISS_SCORE without a wake: log the burst
        and keep its audio so missed "Alexa"s can be found and tuned for."""
        if self._burst_peak >= NEAR_MISS_SCORE:
            path = CAPTURES_DIR / f"nearmiss_{int(time.time() * 1000)}.wav"
            self._write_wav(path, b"".join(self._recent))
            vnr = f", vnr={self._vnr:.0f}" if self._vnr is not None else ""
            rssi = f", rssi={self._rssi:.0f}dBm" if self._rssi is not None else ""
            gated = (f", gated (no speech) at {self._burst_gated:.2f}"
                     if self._burst_gated else "")
            log.info(f"Wake near-miss: peak={self._burst_peak:.2f}, "
                     f"{self._burst_run} frame(s) >= {self.wake_threshold:.2f}{gated}{vnr}{rssi} -> {path.name}")
        self._burst_peak, self._burst_run, self._burst_gated = 0.0, 0, 0.0

    def _feed_wake_word(self, data: bytes, barge_in: bool = False):
        threshold = BARGE_IN_THRESHOLD if barge_in else self.wake_threshold
        self._oww_buf.extend(data)
        while len(self._oww_buf) >= OWW_CHUNK_BYTES:
            chunk = bytes(self._oww_buf[:OWW_CHUNK_BYTES])
            del self._oww_buf[:OWW_CHUNK_BYTES]
            self._oww_preroll.append(chunk)
            self._recent.append(chunk)

            samples = np.frombuffer(chunk, dtype=np.int16)
            try:
                prediction = self.oww.predict(samples)
            except Exception as e:
                log.warning(f"openWakeWord predict error: {e}")
                continue

            score = prediction.get(WAKE_WORD, 0.0)
            self.wake_vad(samples)
            speech = max(list(self.wake_vad.prediction_buffer)[-12:] or [0.0])
            gated = score >= threshold and speech < WAKE_VAD_GATE
            if gated and not barge_in:
                self._burst_gated = max(self._burst_gated, score)

            if score >= threshold and not gated:
                self._confirm_count += 1
            else:
                self._confirm_count = 0
            if barge_in:
                pass  # her own voice: near-misses here say nothing about missed wakes
            elif score >= NEAR_MISS_SCORE:
                self._burst_peak = max(self._burst_peak, score)
                self._burst_run = max(self._burst_run, self._confirm_count)
            elif self._burst_peak:
                self._end_burst()

            if self._confirm_count >= self.confirm_frames:
                now = time.time()
                if now - self._last_activation < DEBOUNCE_S:
                    self._confirm_count = 0
                    continue
                self._last_activation = now
                if self._dnd:
                    log.info(f"Wake word '{WAKE_WORD}' heard (score={score:.2f}) but ignored — do-not-disturb is ON")
                    self._reset_wake_word()
                    return
                was_followup = self.state == STATE_FOLLOWUP
                vnr = f", vnr={self._vnr:.0f}" if self._vnr is not None else ""
                rssi = f", rssi={self._rssi:.0f}dBm" if self._rssi is not None else ""
                log.info(f"Wake word '{WAKE_WORD}' detected (score={score:.2f}, speech={speech:.2f}{vnr}{rssi})"
                         + (" [continuation]" if was_followup else ""))
                if not barge_in:  # full wake audio, for tuning the model/gate (7-day prune)
                    self._write_wav(CAPTURES_DIR / f"wake_{int(time.time() * 1000)}.wav",
                                    b"".join(self._recent))
                if barge_in:
                    self._interrupt_reply()
                self._start_recording(follow_up_turn=False)
                return  # remaining bytes in _oww_buf get reprocessed next call

    def _feed_followup(self, data: bytes):
        now = time.time()
        if now >= self._followup_deadline:
            if self._shadow_capturing:
                self._shadow_send()
            log.info("=== FOLLOW-UP WINDOW TIMED OUT — ENDING CONVERSATION ===")
            self._end_conversation()
            return
        if now < self._followup_armed_at:
            return  # grace period right after antigua/done, ignore playback tail

        # Wake word still works as an explicit continuation trigger.
        self._feed_wake_word(data)
        if self.state != STATE_FOLLOWUP:
            if self._shadow_capturing:
                log.info("Shadow follow-up: wake word during capture — dropped (real turn)")
            self._shadow_reset()
            return  # wake word fired _start_recording already
        if not self._speech_window:
            if self.shadow_followup and not self._chat:
                self._feed_shadow(data)
            return  # speech can't open a turn

        self._followup_vad_buf.extend(data)
        while len(self._followup_vad_buf) >= VAD_CHUNK_BYTES:
            chunk = bytes(self._followup_vad_buf[:VAD_CHUNK_BYTES])
            del self._followup_vad_buf[:VAD_CHUNK_BYTES]
            samples = np.frombuffer(chunk, dtype=np.int16)
            speech_prob = float(self.vad.predict(samples, frame_size=VAD_CHUNK_SAMPLES))
            self._speech_run_followup = (self._speech_run_followup + 1
                                         if speech_prob > FOLLOWUP_VAD_TRIGGER_THRESHOLD else 0)
            if self._speech_run_followup >= ANSWER_SPEECH_CHUNKS:
                log.info(f"=== FOLLOW-UP SPEECH DETECTED (p={speech_prob:.2f}) ===")
                self._start_recording(follow_up_turn=True)
                return

    # ── Shadow follow-ups (log only, see SHADOW_*) ──────────────────────────

    def _shadow_reset(self):
        self._shadow_buf = bytearray()
        self._shadow_pre = deque(maxlen=SHADOW_PREROLL_CHUNKS)
        self._shadow_frames = bytearray()
        self._shadow_capturing = False
        self._shadow_run = self._shadow_silent = 0
        self._shadow_probs = []
        self._shadow_onset = 0.0

    def _feed_shadow(self, data: bytes):
        self._shadow_buf.extend(data)
        while len(self._shadow_buf) >= VAD_CHUNK_BYTES:
            chunk = bytes(self._shadow_buf[:VAD_CHUNK_BYTES])
            del self._shadow_buf[:VAD_CHUNK_BYTES]
            p = float(self.vad.predict(np.frombuffer(chunk, dtype=np.int16), frame_size=VAD_CHUNK_SAMPLES))
            if not self._shadow_capturing:
                self._shadow_pre.append(chunk)
                self._shadow_run = self._shadow_run + 1 if p > FOLLOWUP_VAD_TRIGGER_THRESHOLD else 0
                if self._shadow_run >= ANSWER_SPEECH_CHUNKS:
                    self._shadow_capturing = True
                    self._shadow_onset = time.time() - self._followup_armed_at
                    self._shadow_frames = bytearray(b"".join(self._shadow_pre))
                    self._shadow_probs = [p]
                continue
            self._shadow_frames.extend(chunk)
            self._shadow_probs.append(p)
            self._shadow_silent = self._shadow_silent + 1 if p < VAD_SILENCE_THRESHOLD else 0
            if (self._shadow_silent >= SHADOW_SILENCE_CHUNKS
                    or len(self._shadow_frames) >= SHADOW_MAX_S * SAMPLE_RATE * SAMPLE_WIDTH):
                self._shadow_send()
                return

    @staticmethod
    def _shadow_features(raw: bytes) -> dict:
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
        spec = np.abs(np.fft.rfft(x)) ** 2 if x.size else np.zeros(1)
        freqs = np.fft.rfftfreq(x.size, 1 / SAMPLE_RATE) if x.size else np.zeros(1)
        band = spec[freqs >= 100].sum()
        hf = spec[freqs >= SHADOW_HF_HZ].sum()
        return {
            "rms_dbfs": round(float(20 * np.log10(max(rms, 1e-6))), 1),
            "peak_dbfs": round(float(20 * np.log10(max(float(np.abs(x).max()) if x.size else 0.0, 1e-6))), 1),
            "hf_ratio": round(float(hf / band) if band > 0 else 0.0, 3),
        }

    def _shadow_send(self):
        raw = bytes(self._shadow_frames)
        probs, onset = self._shadow_probs, self._shadow_onset
        self._shadow_reset()
        duration = len(raw) / (SAMPLE_RATE * SAMPLE_WIDTH)
        if duration < MIN_UTTERANCE_S:
            return
        features = self._shadow_features(raw)
        features.update({
            "duration_s": round(duration, 2),
            "onset_s": round(onset, 2),
            "speech_frac": round(sum(p > FOLLOWUP_VAD_TRIGGER_THRESHOLD for p in probs) / max(len(probs), 1), 2),
            "vnr": self._vnr,
            "music_playing": self._starts_playback,
        })
        path = CAPTURES_DIR / f"shadow_{int(time.time() * 1000)}.wav"
        self._write_wav(path, raw)
        log.info(f"Shadow follow-up: {duration:.1f}s captured -> {path.name} {features}")
        self._spawn(self._shadow_post(path, features, self.conversation_id, self._last_response))

    async def _shadow_post(self, path: Path, features: dict, conv_id: str, last: str):
        url = re.sub(r"/pipeline/?$", "", self.server_url) + "/shadow_followup"
        headers = {
            "Content-Type": "audio/wav",
            "X-Conversation-ID": conv_id,
            "X-Last-Reply": quote(last[:600]),
            "X-Shadow-Features": json.dumps(features),
        }
        try:
            resp = await asyncio.to_thread(self.session.post, url, data=path.read_bytes(),
                                           headers=headers, timeout=POST_TIMEOUT)
            resp.raise_for_status()
            r = resp.json()
            log.info(f"Shadow follow-up verdict: {r.get('transcript')!r} -> {r.get('addressed')} ({r.get('reason')})")
        except Exception as e:
            log.warning(f"Shadow follow-up post failed: {e}")

    # ── "Train my voice" takes (STATE_TAKE) ─────────────────────────────────

    def _on_take(self, cmd: dict):
        action, take_id = cmd.get("action"), str(cmd.get("id") or "")[:32]
        if action == "start" and take_id:
            if self.state == STATE_TAKE:
                self._end_take(discard=True)
            self.state = STATE_TAKE
            self._turn += 1                 # a turn in flight is abandoned
            self._playing = self._awaiting_reply = False
            self._take_id = take_id
            self._take_buf = bytearray(b"".join(self._raw_ring))
            self._take_until = time.time() + max(5.0, min(float(cmd.get("max_s") or 90), TAKE_MAX_S))
            self._publish_listening(True)   # ducks any music
            self._led(LED_LISTENING)
            log.info(f"=== VOICE TAKE {take_id} (up to {self._take_until - time.time():.0f}s) ===")
        elif action == "stop" and self.state == STATE_TAKE and take_id == self._take_id:
            self._end_take(discard=bool(cmd.get("discard")))

    def _on_ask(self, cmd: dict):
        ask_id, url = str(cmd.get("id") or "")[:48], str(cmd.get("audio_url") or "")
        why = ("no audio" if not url
               else "do not disturb" if self._dnd
               else f"busy ({self.state})" if self.state != STATE_LISTENING
               else "playing" if self._playing or self._awaiting_reply
               else "")
        self.mqtt.publish(ASK_ACK_TOPIC, json.dumps({"id": ask_id, "accepted": not why, "why": why}), qos=1)
        if why:
            log.info(f"Ask {ask_id}: not now ({why})")
            return
        self.conversation_id = str(cmd.get("conversation_id") or ask_id)
        self._followup_turns = 0
        self._expect_reply, self._recipe, self._chat = True, False, False
        self._capture, self._voice_train = None, False
        self._answer_window = cmd.get("answer_window_s") or None
        self._starts_playback = False
        self._last_response = str(cmd.get("text") or "")
        self._mute_for(min(REPLY_MUTE_MAX_S, REPLY_MUTE_BASE_S + len(self._last_response) / REPLY_CHARS_PER_S))
        self._led(LED_SPEAKING)
        log.info(f"=== ASK {ask_id}: {self._last_response!r} ===")
        self._play_reply(url)

    def _end_take(self, discard: bool = False):
        raw, take_id = bytes(self._take_buf), self._take_id
        self._take_buf, self._take_id = bytearray(), ""
        self.state = STATE_LISTENING
        self._reset_wake_word()
        self._oww_buf.clear()
        self._last_activation = time.time()   # a passage saying "Alexa" can't wake her
        self._publish_listening(False)
        self._led_idle()
        if discard or not raw:
            log.info(f"Voice take {take_id} discarded")
            return
        path = CAPTURES_DIR / f"take_{int(time.time() * 1000)}.wav"
        self._write_wav(path, raw)
        log.info(f"Voice take {take_id}: {len(raw) / (SAMPLE_RATE * SAMPLE_WIDTH):.1f}s -> {path.name}")
        self._spawn(self._post_take(path, take_id))

    async def _post_take(self, path: Path, take_id: str):
        url = re.sub(r"/pipeline/?$", "", self.server_url) + "/voice_take"
        try:
            resp = await asyncio.to_thread(self.session.post, url, data=path.read_bytes(),
                                           headers={"Content-Type": "audio/wav", "X-Take-Id": take_id},
                                           timeout=POST_TIMEOUT)
            resp.raise_for_status()
            path.unlink(missing_ok=True)    # the server keeps its own copy
        except Exception as e:
            log.warning(f"Voice take post failed ({path.name} kept): {e}")

    # ── Guided voice training (STATE_CAPTURE) ───────────────────────────────

    def _start_capture(self):
        cap = self._capture
        self._capture = None
        seconds = max(1.0, min(float(cap.get("seconds") or 2.5), CAPTURE_MAX_S))
        self.state = STATE_CAPTURE
        self._turn += 1
        self._reset_wake_word()
        self._cap_step, self._cap_kind, self._cap_end_cue = cap["step"], cap.get("kind", ""), cap.get("end_cue", "")
        self._cap_buf = bytearray(b"".join(self._raw_ring))   # pre-roll: started on the beep
        self._cap_until = time.time() + seconds
        self._cap_peak = self._cap_gated = 0.0
        self._cap_run = self._cap_best_run = self._cap_voiced = 0
        self._cap_level_at = 0.0
        self._publish_listening(True)
        self._led(LED_LISTENING)
        log.info(f"=== VOICE CAPTURE {self._cap_step} ({self._cap_kind}, {seconds:.1f}s) ===")

    def _feed_capture(self, data: bytes):
        """Record, and run the wake model exactly as _feed_wake_word does —
        same threshold, speech gate and confirm frames — to report whether
        this "Alexa" would have woken her. It never starts a turn here."""
        self._cap_buf.extend(data)
        self._oww_buf.extend(data)
        while len(self._oww_buf) >= OWW_CHUNK_BYTES:
            chunk = bytes(self._oww_buf[:OWW_CHUNK_BYTES])
            del self._oww_buf[:OWW_CHUNK_BYTES]
            samples = np.frombuffer(chunk, dtype=np.int16)
            try:
                score = self.oww.predict(samples).get(WAKE_WORD, 0.0)
            except Exception as e:
                log.warning(f"openWakeWord predict error: {e}")
                continue
            self.wake_vad(samples)
            speech = max(list(self.wake_vad.prediction_buffer)[-12:] or [0.0])
            self._cap_voiced += speech >= WAKE_VAD_GATE
            gated = score >= self.wake_threshold and speech < WAKE_VAD_GATE
            self._cap_peak = max(self._cap_peak, score)
            if gated:
                self._cap_gated = max(self._cap_gated, score)
            self._cap_run = self._cap_run + 1 if score >= self.wake_threshold and not gated else 0
            self._cap_best_run = max(self._cap_best_run, self._cap_run)
        self._led_voice_level(data)
        now = time.time()
        if now - self._cap_level_at >= CAPTURE_LEVEL_EVERY_S:
            self._cap_level_at = now
            rms = float(np.sqrt(np.mean(np.frombuffer(data, dtype=np.int16).astype(np.float32) ** 2)))
            self.mqtt.publish(VOICE_LEVEL_TOPIC, json.dumps({
                "step": self._cap_step, "level": round(min(1.0, rms / 6000), 3),
                "voiced_s": round(self._cap_voiced * 0.08, 2),
                "left_s": round(max(0.0, self._cap_until - now), 2)}))
        if now >= self._cap_until:
            self._finish_capture()

    def _finish_capture(self):
        woke = self._cap_best_run >= self.confirm_frames
        log.info(f"Voice capture {self._cap_step}: wake peak={self._cap_peak:.2f}, "
                 f"{self._cap_best_run} frame(s) >= {self.wake_threshold:.2f}"
                 + (f", gated at {self._cap_gated:.2f}" if self._cap_gated else "")
                 + f" -> {'heard' if woke else 'missed'}")
        self._cue(self._cap_end_cue)
        self.mqtt.publish(VOICE_LEVEL_TOPIC, json.dumps({"step": self._cap_step, "done": True,
                                                         "woke": woke}))
        self._reset_wake_word()
        self._last_activation = time.time()   # the "Alexa" just said can't wake her
        path = CAPTURES_DIR / f"train_{int(time.time() * 1000)}.wav"
        self._write_wav(path, bytes(self._cap_buf))
        self._cap_buf = bytearray()
        self.state = STATE_LISTENING   # as _finish_recording: the reply's done arms what's next
        self._oww_buf.clear()
        self._led(LED_THINKING)
        if not self._reply_on_device:
            self._awaiting_reply = True
            self._mute_for(AWAITING_REPLY_MUTE_S)
        headers = {"X-Voice-Capture": self._cap_step, "X-Wake-Heard": "1" if woke else "0",
                   "X-Wake-Peak": f"{self._cap_peak:.3f}", "X-Wake-Frames": str(self._cap_best_run),
                   "X-Wake-Gated": f"{self._cap_gated:.3f}"}
        self._spawn(self._send_to_server(path, follow_up_turn=True, extra_headers=headers))

    def _interrupt_reply(self):
        """The wake word over a chat reply: stop it on the Pi and stop the
        server publishing the rest. The turn in flight, if any, is abandoned
        (_turn moves on when the new recording starts)."""
        log.info("=== WAKE WORD OVER REPLY — INTERRUPTING ===")
        self.mqtt.publish("antigua/stop", json.dumps({"source": "kitchen-bridge"}), qos=1)
        self._playing = self._awaiting_reply = False

    def _cue(self, url: str):
        if not url:
            return
        if self._reply_on_device:
            self.client.media_player_command(self._media_player_key, media_url=url, announcement=True)
        else:
            self.mqtt.publish("antigua/cue", json.dumps({"audio_url": url}), qos=1)

    def _reset_wake_word(self):
        self.oww.predict(OWW_FLUSH)
        self.oww.reset()
        self._confirm_count = 0
        self._burst_peak, self._burst_run, self._burst_gated = 0.0, 0, 0.0
        self._recent.clear()
        self.wake_vad.reset_states()
        self.wake_vad.prediction_buffer.clear()

    def _publish_listening(self, active: bool):
        # antigua-server ducks any playing music while this is true, so the
        # user doesn't have to talk over it, and restores it when false.
        # True at each recording start; false only once the bridge is idle.
        self.mqtt.publish("antigua/listening", json.dumps({"active": active}), qos=1)

    def _start_recording(self, follow_up_turn: bool):
        self.state = STATE_RECORDING
        self._turn += 1
        self._publish_listening(True)
        self._reset_wake_word()
        self._follow_up_turn = follow_up_turn
        if follow_up_turn:
            self._followup_turns += 1
        else:
            self._followup_turns = 0  # explicit wake word resets the cap
        self._confirm_count = 0
        self._utterance_frames = bytearray()
        for chunk in self._oww_preroll:
            self._utterance_frames.extend(chunk)  # ~240ms preroll so the command isn't clipped
        self._preroll_bytes = len(self._utterance_frames)
        self._oww_preroll.clear()
        self._vad_buf = bytearray()
        self._silent_chunks = 0
        self._speech_run = 0
        # An answer turn opens on ANSWER_SPEECH_CHUNKS of speech already, so a
        # short "yes" mostly spent opening it isn't dropped as no-speech.
        self._has_speech = follow_up_turn
        self._max_speech_prob = 0.0
        self._recording_start = time.time()
        self.vad.reset_states()
        self._led(LED_LISTENING)
        if self._reply_on_device and self._playing:
            log.info("Interrupting reply on the reSpeaker")
            self._stop_device_playback()
        if not follow_up_turn:
            self._cue(self.wake_cue_url)

    def _feed_recording(self, data: bytes):
        self._utterance_frames.extend(data)
        self._led_voice_level(data)
        self._vad_buf.extend(data)

        elapsed = time.time() - self._recording_start
        if elapsed >= MAX_RECORDING_S:
            # Nobody talks to Antigua for 15s straight: every capture that hit
            # the cap (6 of 6, 09-24..09-27) was TV or conversation after a
            # false wake. Drop it unsent and unsaved; real commands ran <= 7s.
            log.info(f"Max recording ({MAX_RECORDING_S}s) reached — overheard speech, discarding")
            self._abort_recording()
            return

        while len(self._vad_buf) >= VAD_CHUNK_BYTES:
            vad_chunk = bytes(self._vad_buf[:VAD_CHUNK_BYTES])
            del self._vad_buf[:VAD_CHUNK_BYTES]
            samples = np.frombuffer(vad_chunk, dtype=np.int16)
            speech_prob = float(self.vad.predict(samples, frame_size=VAD_CHUNK_SAMPLES))
            self._max_speech_prob = max(self._max_speech_prob, speech_prob)
            elapsed = time.time() - self._recording_start
            in_wake_tail = not self._follow_up_turn and elapsed < WAKE_TAIL_IGNORE_S
            if speech_prob > VAD_SILENCE_THRESHOLD and not in_wake_tail:
                self._speech_run += 1
                if self._speech_run >= SPEECH_START_CHUNKS:
                    self._has_speech = True
                self._silent_chunks = 0
            else:
                self._speech_run = 0
                if self._has_speech:
                    self._silent_chunks += 1

            # Silence only ends the recording once real speech has actually
            # been seen — a bare wake word is often followed by a brief
            # natural pause before the command, which used to get read as
            # "done talking" and clipped the whole command.
            if self._has_speech and self._silent_chunks >= self._max_silent_chunks:
                log.info(f"Silence after {elapsed:.1f}s")
                self._finish_recording()
                return
            elif not self._has_speech and elapsed >= NO_SPEECH_TIMEOUT_S:
                loud_s = self._loud_seconds(self._utterance_frames[self._preroll_bytes:])
                missed = CAPTURES_DIR / f"missed_{int(time.time())}.wav"
                self._write_wav(missed, bytes(self._utterance_frames))
                log.info(f"No speech within {NO_SPEECH_TIMEOUT_S:.0f}s "
                         f"(max vad={self._max_speech_prob:.2f}, loud={loud_s:.1f}s) -> {missed}")
                if not self._follow_up_turn and loud_s >= FALLBACK_MIN_LOUD_S:
                    log.info("VAD missed but audio was loud — sending to STT anyway")
                    self._finish_recording()
                else:
                    self._abort_recording()
                return

    @staticmethod
    def _loud_seconds(raw: bytes) -> float:
        samples = np.frombuffer(bytes(raw), dtype=np.int16)
        n = len(samples) // VAD_CHUNK_SAMPLES
        if not n:
            return 0.0
        frames = samples[: n * VAD_CHUNK_SAMPLES].reshape(n, VAD_CHUNK_SAMPLES).astype(np.float32)
        rms = np.sqrt(np.mean(frames ** 2, axis=1))
        return int(np.sum(rms >= FALLBACK_LOUD_RMS)) * VAD_CHUNK_SAMPLES / SAMPLE_RATE

    @staticmethod
    def _write_wav(path: Path, raw: bytes):
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(SAMPLE_WIDTH)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(raw)

    def _abort_recording(self):
        """No speech ever detected in this recording window — discard without
        POSTing to the server (mirrors antigua_satellite.py's old behavior)."""
        follow_up_turn = self._follow_up_turn
        self.state = STATE_LISTENING
        self._oww_buf.clear()
        self._utterance_frames = bytearray()
        if follow_up_turn:
            self._end_conversation()
        else:
            self._led_idle()

    def _finish_recording(self):
        follow_up_turn = self._follow_up_turn
        self.state = STATE_LISTENING
        self._oww_buf.clear()
        raw = bytes(self._utterance_frames)
        self._utterance_frames = bytearray()

        duration_s = len(raw) / (SAMPLE_RATE * SAMPLE_WIDTH)
        if duration_s < MIN_UTTERANCE_S:
            log.info(f"Utterance too short ({duration_s:.2f}s) — discarding")
            if follow_up_turn:
                self._end_conversation()
            else:
                self._led_idle()
            return

        out_path = CAPTURES_DIR / f"utterance_{int(time.time())}.wav"
        self._write_wav(out_path, raw)
        log.info(f"Recorded {duration_s:.1f}s -> {out_path}")
        self._led(LED_THINKING)
        if not self._reply_on_device:
            self._awaiting_reply = True
            self._mute_for(AWAITING_REPLY_MUTE_S)

        self._spawn(self._send_to_server(out_path, follow_up_turn))

    async def _send_to_server(self, wav_path: Path, follow_up_turn: bool = False,
                              extra_headers: dict | None = None):
        turn = self._turn
        self._expect_reply = self._recipe = False
        self._capture = None
        if not self.conversation_id:
            self.conversation_id = uuid.uuid4().hex
        conv_id = self.conversation_id
        headers = {
            "Content-Type": "audio/wav",
            "X-Conversation-ID": conv_id,
            "X-Follow-Up": "1" if follow_up_turn else "0",
        }
        if self._reply_on_device:
            headers["X-Play-Topic"] = DEVICE_REPLY_TOPIC
        # A training recording only means something to the primary (the
        # backup has no voice training): never divert it.
        fallback = "" if extra_headers else self.fallback_server_url
        headers.update(extra_headers or {})
        try:
            audio = wav_path.read_bytes()
            try:
                resp = await asyncio.to_thread(
                    self.session.post, self.server_url, data=audio, headers=headers, timeout=POST_TIMEOUT,
                )
            except requests.ConnectionError:
                # Fast retry on primary once in case of a transient connection reset
                # before diverting to fallback
                if fallback:
                    log.warning(f"{self.server_url} connection error — retrying once in 150ms before fallback")
                    await asyncio.sleep(0.15)
                    try:
                        resp = await asyncio.to_thread(
                            self.session.post, self.server_url, data=audio, headers=headers, timeout=POST_TIMEOUT,
                        )
                    except requests.ConnectionError:
                        log.warning(f"{self.server_url} still unreachable — sending turn to fallback")
                        resp = await asyncio.to_thread(
                            self.session.post, fallback, data=audio, headers=headers,
                            timeout=POST_TIMEOUT,
                        )
                else:
                    raise
            else:
                # 503 = the primary's LLM is down and nothing was spoken yet
                # (antigua_server.py). The backup takes it; if the backup
                # can't be reached, the primary answers anyway (skills work).
                if resp.status_code == 503 and fallback:
                    log.warning("Primary's LLM is down — sending turn to fallback")
                    try:
                        resp = await asyncio.to_thread(
                            self.session.post, fallback, data=audio, headers=headers,
                            timeout=POST_TIMEOUT,
                        )
                    except requests.ConnectionError:
                        log.warning("Fallback unreachable too — primary answers without its LLM")
                        resp = await asyncio.to_thread(
                            self.session.post, self.server_url, data=audio,
                            headers={**headers, "X-No-Divert": "1"}, timeout=POST_TIMEOUT,
                        )
            resp.raise_for_status()
            result = resp.json()
            transcript = result.get("transcript", "")
            response_text = result.get("response", "")
            log.info(f"Transcript: {transcript!r}")
            log.info(f"Response:   {response_text!r}")
            self._last_response = response_text
            if turn != self._turn:
                log.info("Reply belongs to an interrupted turn — ignoring it")
                return
            audio_url = result.get("audio_url", "")
            self._expect_reply = bool(result.get("expects_reply"))
            self._starts_playback = bool(result.get("starts_playback"))
            self._recipe = bool(result.get("recipe_mode"))
            cap = result.get("voice_capture")
            self._capture = cap if isinstance(cap, dict) and cap.get("step") else None
            self._voice_train = bool(result.get("voice_train"))
            self._answer_window = result.get("answer_window_s") or None
            training = result.get("action") == "voice_training"
            was_chat, self._chat = self._chat, bool(result.get("chat_mode"))
            if self._chat and not was_chat:
                log.info("=== CONVERSATION MODE ON ===")

            self._awaiting_reply = False
            if response_text and (audio_url or result.get("streaming")):
                # Mute wake-word/VAD until antigua/done confirms the Pi has
                # finished playing this — see _is_playing note in __init__.
                self._mute_for(min(REPLY_MUTE_MAX_S,
                                   REPLY_MUTE_BASE_S + len(response_text) / REPLY_CHARS_PER_S))
            elif not self._reply_on_device:
                self._playing = False  # nothing will play, so no antigua/done is coming

            if not transcript.strip() and not training:
                self._led(LED_ERROR)  # device flashes, then drops back to idle
            elif self._playing:
                self._led(LED_SPEAKING)
            else:
                self._led_idle()

            if audio_url:
                log.info(f"Audio URL:  {audio_url}")
                if not result.get("streaming"):
                    # Deterministic (non-LLM) handlers — time, weather, timers,
                    # sleep-word confirmations, etc. — return a ready audio_url
                    # synchronously instead of publishing chunks over MQTT like
                    # the streaming LLM path does. The bridge has to publish it
                    # itself or the Pi never hears about it (this was the actual
                    # cause of "no response" on deterministic answers).
                    self._play_reply(audio_url)

            if result.get("end_conversation"):
                # VAD-opened follow-up window caught background noise — server
                # says end silently, same as antigua_satellite.py's old behavior.
                log.info("=== FOLLOW-UP FALSE TRIGGER — ENDING SILENTLY ===")
                self._chat = was_chat  # so _end_conversation sounds the chat-end cue
                self._end_conversation()
                return

            # In a chat "thanks, that's sweet" is conversation, not goodbye —
            # the server decides when a chat is over.
            clean = transcript.lower().strip().rstrip(".,!?")
            if not was_chat and not training and (clean in SLEEP_WORDS or any(clean.endswith(w) for w in SLEEP_WORDS)):
                log.info(f"Sleep word detected in {transcript!r} — ending conversation")
                self._end_conversation()
                return

            self.conversation_id = result.get("conversation_id", conv_id)
            # Don't arm the follow-up window yet — antigua/done (published once
            # the Pi finishes playing this response) does that, so we're not
            # listening for a follow-up while Antigua is still talking.
        except Exception as e:
            log.error(f"Pipeline request failed: {e}")
            if turn != self._turn:
                return
            self._awaiting_reply = False
            if not self._reply_on_device:
                self._playing = False
            self._end_conversation()
            self._led(LED_ERROR)
            # Silence read as "she ignored me"; say the turn was lost.
            self._cue(self.trouble_cue_url)

    async def _start_va(self):
        start_va = self._services.get("start_va")
        if not start_va:
            log.error("start_va service not found on device")
            return
        await self.client.execute_service(start_va, {})
        log.info("start_va called — continuous external trigger armed")

    async def run(self):
        self._loop = asyncio.get_running_loop()
        self._connect_mqtt()
        await self.connect()
        entities, services = await self.client.list_entities_services()
        self._services = {s.name: s for s in services}
        by_id = {e.object_id: e.key for e in entities}
        self._button_key = by_id.get("user_button")
        self._button_event_key = by_id.get("button_press")
        self._vnr_key = by_id.get("voice-to-noise_ratio")
        self._rssi_key = by_id.get("wi-fi_signal") or by_id.get("wifi_signal") or by_id.get("wifi_rssi")
        self._media_player_key = by_id.get("media_player")
        if self._reply_on_device:
            if self._media_player_key is None:
                raise RuntimeError("reply_output: device, but the reSpeaker has no media_player entity")
            self._player_task = asyncio.create_task(self._device_player())
            log.info("Replies play on the reSpeaker (AEC active, no playback mute)")
        if "led_state" not in self._services:
            log.warning("Device firmware has no led_state action — LED control disabled until reflashed")
        self.client.subscribe_states(self._on_device_state)
        self.client.subscribe_voice_assistant(
            handle_start=self.handle_start,
            handle_stop=self.handle_stop,
            handle_audio=self.handle_audio,
        )
        await self._start_va()
        self._led_idle()
        log.info(f"Listening for '{WAKE_WORD}' (threshold={self.wake_threshold:.2f}, confirm_frames={self.confirm_frames})...")

        self._last_audio_t = time.time()  # grace period starts now, not at connect()
        up_hits = 0
        while True:
            await asyncio.sleep(WATCHDOG_CHECK_S)
            if self.standby_for_host:
                up_hits = up_hits + 1 if await asyncio.to_thread(_host_up, self.standby_for_host) else 0
                if up_hits >= STANDBY_UP_AFTER:
                    log.info(f"{self.standby_for_host} is back — handing the reSpeaker back")
                    return
            silence = time.time() - self._last_audio_t
            if silence > WATCHDOG_STALL_S:
                raise RuntimeError(
                    f"No audio from device for {silence:.0f}s — stream likely stalled"
                )


def _host_up(host: str) -> bool:
    try:
        socket.create_connection((host, STANDBY_PROBE_PORT), timeout=2).close()
        return True
    except OSError:
        return False


async def _wait_until_host_down(host: str):
    log.info(f"Standby: leaving the reSpeaker to {host} until it stops answering")
    misses = 0
    while misses < STANDBY_DOWN_AFTER:
        await asyncio.sleep(STANDBY_POLL_S)
        misses = 0 if await asyncio.to_thread(_host_up, host) else misses + 1
    log.warning(f"Standby: {host} unreachable — taking over the reSpeaker")


async def _teardown(bridge):
    if bridge._player_task:
        bridge._player_task.cancel()
    try:
        bridge.session.close()
    except Exception:
        pass
    try:
        await bridge.client.disconnect()
    except Exception:
        pass
    try:
        bridge.mqtt.loop_stop()
        bridge.mqtt.disconnect()
    except Exception:
        pass


async def main():
    if not CONFIG_PATH.exists():
        raise SystemExit(f"{CONFIG_PATH} not found — copy config.example.yaml first.")
    cfg = yaml.safe_load(CONFIG_PATH.read_text())
    standby_for = cfg.get("standby_for_host", "")
    while True:
        if standby_for:
            await _wait_until_host_down(standby_for)
        bridge = None
        try:
            bridge = KitchenBridge(cfg)
            await bridge.run()  # returns only when a standby hands the device back
        except Exception as e:
            log.error(f"Bridge crashed: {e} — reconnecting in 5s")
            await asyncio.sleep(5)
        finally:
            if bridge is not None:
                await _teardown(bridge)


if __name__ == "__main__":
    asyncio.run(main())
