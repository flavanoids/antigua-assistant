#!/usr/bin/env python3
"""Antigua Voice Assistant Satellite — runs on the satellite Pi

Audio-output only: TTS/alarm playback (paplay), AirPlay (shairport-sync),
and MQTT. Voice input (wake word + STT capture) was retired from this file
2026-09-21 — it now comes from the kitchen-mic reSpeaker Lite bridge running
on the primary (kitchen-mic/bridge/kitchen_bridge.py), which does its own wake
detection against Antigua's shared "alexa" openWakeWord model and POSTs
straight to /pipeline. See kitchen-mic/README.md.
"""

import io
import json
import logging
import math
import os
import queue
import re
import signal
import struct
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from threading import Event, Lock, Thread, Timer

import paho.mqtt.client as mqtt
import requests

_satellite_session = requests.Session()
_sat_adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=20)
_satellite_session.mount("http://", _sat_adapter)
_satellite_session.mount("https://", _sat_adapter)

# ── Config ──────────────────────────────────────────────────────────────────

CONFIG_PATH = Path(__file__).parent / "config" / "satellite.yaml"
AUDIO_DIR = Path(__file__).parent / "audio"
CUE_CACHE_DIR = AUDIO_DIR / "cues"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("antigua-sat")

# Defaults — real hosts come from config/satellite.yaml
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 9393
MQTT_BROKER = "localhost"
MQTT_PORT = 1883
ALARM_SOUND = Path(__file__).parent / "audio_in" / "alarm_clock.ogg"
# PulseAudio sink Antigua and shairport-sync share (satellite.output_device).
# This default is a HiFiBerry DAC+ on a Pi; `pactl list short sinks` lists yours.
_PA_SINK = "alsa_output.platform-soc_sound.stereo-fallback"
ANTIGUA_VOLUME_PCT = 70          # Antigua's own speaking level (0-100). Per-stream
                                 # volume, independent of the shairport-sync / AirPlay
                                 # sink volume that iOS controls.
ALARM_VOLUME_PCT = 75            # Alarm ring level (0-100).


def current_volume_pct(kind: str = "speech") -> int:
    """Current volume percentage (0-100) for kind (speech vs alarm)."""
    if kind == "alarm":
        return max(0, min(100, ALARM_VOLUME_PCT))
    return max(0, min(100, ANTIGUA_VOLUME_PCT))


def _antigua_vol_args(kind: str = "speech"):
    """paplay args so Antigua speaks at current_volume_pct() of full scale as a
    per-stream (sink-input) volume. Does NOT change the sink volume that
    shairport-sync / AirPlay uses."""
    pct = current_volume_pct(kind=kind)
    return ["--volume", str(round(65536 * pct / 100))]


# PinedaView integration — Antigua pushes its state (wake / listening /
# speaking / transcript / audio level) to the Pi's card display over MQTT.
# Off by default; set display.enabled: true in satellite.yaml to turn it on.
# Functional MQTT (antigua/play, antigua/alarm, alarm_ack, shairport-sync's own topics) is
# never gated by this. antigua/done used to be display-only too, but the
# kitchen-mic bridge now subscribes to it as a real playback-finished signal
# (arms its follow-up window / un-mutes the mic), so it can't be gated behind
# display.enabled anymore.
DISPLAY_ENABLED = False
_DISPLAY_TOPICS = frozenset({
    "antigua/wake", "antigua/status", "antigua/response",
    "antigua/audio_level",
})

# Fallback server — activated when the primary goes offline
FALLBACK_HOST = "127.0.0.1"
FALLBACK_PORT = 9394
_HEALTH_CHECK_INTERVAL = 20      # seconds between primary probes
_FALLBACK_NOTIFY_TIMEOUT = 5     # seconds to wait for /activate or /deactivate

_primary_up = True               # optimistic: assume primary is up at boot
_server_lock = Lock()
# One missed probe is not an outage: on 2026-10-15 two Wi-Fi blips (a /health
# that answers in <1ms timing out at 3s) each told the backup to load its
# model and start its MCP servers. Like the standby bridge, the satellite now
# fails over after FAILOVER_MISSES misses in a row (~1 min) and restores
# after RESTORE_HITS answers in a row.
FAILOVER_MISSES = 3
RESTORE_HITS = 2


class PrimaryWatch:
    """Debounces /health probe results into up/down transitions."""

    def __init__(self, misses=FAILOVER_MISSES, hits=RESTORE_HITS):
        self.up, self._need_down, self._need_up, self._run = True, misses, hits, 0

    def probe(self, ok: bool) -> str | None:
        """Feed one probe result; "down" or "up" on a transition, else None."""
        if ok == self.up:
            self._run = 0
            return None
        self._run += 1
        if self._run < (self._need_up if ok else self._need_down):
            return None
        self.up, self._run = ok, 0
        return "up" if ok else "down"


def load_config():
    global SERVER_HOST, SERVER_PORT, MQTT_BROKER, MQTT_PORT
    global ANTIGUA_VOLUME_PCT, ALARM_VOLUME_PCT
    global DISPLAY_ENABLED, _PA_SINK
    global FALLBACK_HOST, FALLBACK_PORT, _HEALTH_CHECK_INTERVAL

    if not CONFIG_PATH.exists():
        return

    import yaml
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)

    if "server" in cfg:
        SERVER_HOST = cfg["server"].get("host", SERVER_HOST)
        SERVER_PORT = cfg["server"].get("port", SERVER_PORT)
        FALLBACK_HOST = cfg["server"].get("fallback_host", FALLBACK_HOST)
        FALLBACK_PORT = cfg["server"].get("fallback_port", FALLBACK_PORT)
        _HEALTH_CHECK_INTERVAL = cfg["server"].get("health_check_interval", _HEALTH_CHECK_INTERVAL)
    if "mqtt" in cfg:
        MQTT_BROKER = cfg["mqtt"].get("broker", MQTT_BROKER)
        MQTT_PORT = cfg["mqtt"].get("port", MQTT_PORT)
    if "display" in cfg:
        DISPLAY_ENABLED = cfg["display"].get("enabled", DISPLAY_ENABLED)
    if "satellite" in cfg:
        s = cfg["satellite"]
        ANTIGUA_VOLUME_PCT = s.get("antigua_volume_pct", ANTIGUA_VOLUME_PCT)
        ALARM_VOLUME_PCT = s.get("alarm_volume_pct", ALARM_VOLUME_PCT)
        _PA_SINK = s.get("output_device", _PA_SINK)
        global _ALARM_RING_S, _ALARM_REPEAT_S, _ALARM_MAX_S, _REPEAT_TIMERS, _REPEAT_ALARMS
        _ALARM_RING_S = float(s.get("alarm_ring_seconds", _ALARM_RING_S))
        _ALARM_REPEAT_S = float(s.get("alarm_repeat_seconds", _ALARM_REPEAT_S))
        _ALARM_MAX_S = float(s.get("alarm_max_seconds", _ALARM_MAX_S))
        _REPEAT_TIMERS = bool(s.get("repeat_timers", _REPEAT_TIMERS))
        _REPEAT_ALARMS = bool(s.get("repeat_alarms", _REPEAT_ALARMS))


# ── MQTT ─────────────────────────────────────────────────────────────────────

mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="antigua-satellite")


def _on_mqtt_message(client, userdata, msg):
    if msg.topic == "antigua/play":
        try:
            data = json.loads(msg.payload)
            audio_url = data.get("audio_url", "")
            if audio_url:
                _play_queue.put(audio_url)
        except Exception as e:
            log.error(f"antigua/play error: {e}")

    elif msg.topic == "antigua/cue":
        # UI cues (e.g. the kitchen bridge's wake chime) bypass the serial
        # play queue: they must sound the instant they're published, not
        # after whatever is queued, and they don't emit antigua/done.
        try:
            audio_url = json.loads(msg.payload).get("audio_url", "")
            if audio_url:
                Thread(target=_play_cue, args=(audio_url,), daemon=True).start()
        except Exception as e:
            log.error(f"antigua/cue error: {e}")

    elif msg.topic == "antigua/stop":
        # The kitchen bridge heard the wake word mid-reply: cut it off.
        _stop_alarms("antigua/stop")
        stop_playback()

    elif msg.topic == "antigua/alarm_stop":
        # "Stop" / "I'm up" / a snooze, said to the server.
        _stop_alarms("antigua/alarm_stop")

    elif msg.topic == "antigua/listening":
        try:
            active = bool(json.loads(msg.payload).get("active"))
            if active:
                _stop_alarms("wake word")   # someone's talking to Antigua: quiet
            Thread(target=_set_duck, args=(active,), daemon=True).start()
        except Exception as e:
            log.error(f"antigua/listening error: {e}")

    elif msg.topic == "antigua/alarm_schedule":
        try:
            data = json.loads(msg.payload)
            _alarm_store.update_schedule(data.get("alarms", []))
        except Exception as e:
            log.error(f"antigua/alarm_schedule error: {e}")

    elif msg.topic == "antigua/alarm":
        try:
            data = json.loads(msg.payload)
            audio_url = data.get("audio_url", "")
            label = data.get("label", "timer")
            aid = data.get("id", "")
            _alarm_store.mark_server_handled(aid, label)
            # Multiple concurrent alarms are supported; each gets its own thread
            Thread(target=_alarm_loop,
                   args=(audio_url, label, data.get("kind", "timer"), aid),
                   daemon=True).start()
        except Exception as e:
            log.error(f"antigua/alarm error: {e}")


def _on_mqtt_connect(client, userdata, flags, rc, props):
    # Subscribe on every (re)connect: the session is clean, so a broker
    # restart drops subscriptions and paho's auto-reconnect won't restore
    # them — the satellite would stay up but never play anything again.
    for topic in ("antigua/play", "antigua/alarm", "antigua/cue", "antigua/listening", "antigua/stop",
                  "antigua/alarm_stop", "antigua/alarm_schedule"):
        client.subscribe(topic)
    try:
        mqtt_publish("antigua/alarm_sync_request", {})
    except Exception:
        pass


def mqtt_connect():
    mqtt_client.on_message = _on_mqtt_message
    mqtt_client.on_connect = _on_mqtt_connect

    def _connect_loop():
        backoff = 2
        while running:
            try:
                mqtt_client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
                mqtt_client.loop_start()
                log.info(f"MQTT connected to {MQTT_BROKER}:{MQTT_PORT} (reconnected in background)")
                return
            except Exception as e:
                log.warning(f"MQTT connect to {MQTT_BROKER}:{MQTT_PORT} failed ({e}); retrying in {backoff}s...")
                time.sleep(backoff)
                backoff = min(backoff * 1.5, 30)

    try:
        mqtt_client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
        mqtt_client.loop_start()
        log.info(f"MQTT connected to {MQTT_BROKER}:{MQTT_PORT}")
    except Exception as e:
        log.warning(f"MQTT initial connect to {MQTT_BROKER}:{MQTT_PORT} failed ({e}); starting background retry")
        Thread(target=_connect_loop, daemon=True, name="mqtt-sat-connect").start()


def mqtt_publish(topic: str, payload: dict):
    # PinedaView state topics are suppressed unless display.enabled is set.
    if topic in _DISPLAY_TOPICS and not DISPLAY_ENABLED:
        return
    mqtt_client.publish(topic, json.dumps(payload), qos=1)


# ── Music ducking ───────────────────────────────────────────────────────────
# While the kitchen mic hears a command (MQTT antigua/listening, true from the
# wake word until the bridge goes idle), turn the AirPlay stream down right
# here in PulseAudio: ~50ms. Ducking through Music Assistant + RAOP took
# ~1.5s, so the start of every command was buried in music ("Pause" was
# transcribed "Follow us"). Shairport applies the AirPlay/MA volume inside
# itself and leaves its sink-input at 100%, so this doesn't fight MA's level.
# Chromium too: the kiosk's games play their sound through the same
# speakers (PinedaView ADR 0051); its other media is muted.
DUCK_APPS = ("Shairport Sync", "Chromium")
# PulseAudio volume is cubic: 10% was -60 dB, so a song or podcast started
# mid-conversation played unheard until the duck lifted and seemed to "cut in"
# (2026-10-22). 30% is about -31 dB: still well under a spoken command.
DUCK_PCT = 30            # % of the stream's level while ducked
DUCK_SAFETY_S = 60       # restore anyway if the "stopped" message is lost

_duck_lock = Lock()
_duck_restore = None     # stream volume % to restore; None = not ducked
_duck_since = None       # epoch the current duck began; sent with antigua/unducked
_duck_timer = None


def _duck_inputs():
    """[(sink-input index, volume %)] for every stream DUCK_APPS names."""
    out = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True,
                         text=True, timeout=3).stdout
    found, idx, vol = [], None, None
    for line in out.splitlines():
        m = re.match(r"Sink Input #(\d+)", line)
        if m:
            idx, vol = m.group(1), None
            continue
        m = re.match(r"\s*Volume: .*?/\s*(\d+)%", line)
        if m:
            vol = int(m.group(1))
        elif idx and any(f'application.name = "{app}"' in line for app in DUCK_APPS):
            found.append((idx, vol))
    return found


def _set_duck(active: bool):
    global _duck_restore, _duck_since, _duck_timer
    with _duck_lock:
        try:
            inputs = _duck_inputs()
            since = None
            if active:
                if _duck_restore is None:
                    _duck_restore = max((v for _, v in inputs if v), default=100)
                    _duck_since = time.time()
                level = f"{round(_duck_restore * DUCK_PCT / 100)}%"
                if _duck_timer:
                    _duck_timer.cancel()
                _duck_timer = Timer(DUCK_SAFETY_S, _set_duck, args=(False,))
                _duck_timer.daemon = True
                _duck_timer.start()
            elif _duck_restore is not None:
                # Every current stream, not just the ones ducked: a new song
                # can start a new stream mid-duck, and module-stream-restore
                # hands it the ducked level.
                level, _duck_restore = f"{_duck_restore}%", None
                since, _duck_since = _duck_since, None
                if _duck_timer:
                    _duck_timer.cancel()
                    _duck_timer = None
            else:
                return
            for idx, _ in inputs:
                subprocess.run(["pactl", "set-sink-input-volume", idx, level], timeout=3)
            log.info(f"Music {'ducked' if active else 'restored'} to {level} ({len(inputs)} stream(s))")
            if since is not None:
                # The server rewinds a podcast that started while this duck
                # muffled it, so it's heard from the top.
                mqtt_publish("antigua/unducked", {"since": since})
        except Exception as e:
            log.warning(f"Music duck failed: {e}")


# ── Audio Playback ──────────────────────────────────────────────────────────

# Serial play queue — MQTT antigua/play chunks are enqueued here and played one at a time
_play_queue: queue.Queue = queue.Queue()
_current_proc = None  # the reply chunk's paplay, so antigua/stop can end it
_stop_count = 0       # bumped per stop, so a cut-off chunk isn't retried


def stop_playback():
    """Drop queued reply chunks and stop the one playing. The worker then
    finds the queue empty and publishes antigua/done as usual."""
    global _stop_count
    _stop_count += 1
    dropped = 0
    while True:
        try:
            _play_queue.get_nowait()
            _play_queue.task_done()
            dropped += 1
        except queue.Empty:
            break
    proc = _current_proc
    if proc is not None and proc.poll() is None:
        proc.terminate()
    log.info(f"Playback stopped (dropped {dropped} queued chunk(s))")


# The chunks of one reply play through ONE paplay stream: a new paplay per
# chunk, plus the 0.18 s breath that used to sit between them, made each seam
# about 0.3 s of silence on top of the clips' own trimmed edges (measured
# 2026-12-06), which sounded like hesitation. Within a stream the chunks are
# joined by REPLY_JOIN_GAP_S of silence, so a seam sounds like a sentence break.
REPLY_JOIN_GAP_S = 0.10
# How long past the stream's audio a next chunk may still arrive and join it.
REPLY_JOIN_GRACE_S = 0.05


class _ReplyStream:
    """One paplay --raw process that the chunks of a reply are written into."""

    def __init__(self, rate: int, fmt: str, channels: int):
        self.params = (rate, fmt, channels)
        width = {"u8": 1, "s16le": 2, "s24le": 3, "s32le": 4}.get(fmt, 2)
        self.bytes_per_s = rate * channels * width
        self.frame = channels * width
        self.ends_at = 0.0   # time.monotonic() when the audio written so far has played
        global _current_proc
        self.proc = subprocess.Popen(
            ["paplay", "--device", _PA_SINK, *_antigua_vol_args(),
             "--rate", str(rate), "--format", fmt, "--channels", str(channels), "--raw"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        _current_proc = self.proc

    def alive(self) -> bool:
        return self.proc.poll() is None

    def write(self, data: bytes) -> bool:
        """False once paplay is gone (antigua/stop ended it)."""
        if not self.alive():
            return False
        try:
            self.proc.stdin.write(data)
        except (BrokenPipeError, ValueError):
            return False
        self.ends_at = max(self.ends_at, time.monotonic()) + len(data) / self.bytes_per_s
        return True

    def gap(self, seconds: float) -> bool:
        n = int(seconds * self.bytes_per_s) // self.frame * self.frame
        fill = b"\x80" if self.params[1] == "u8" else b"\x00"
        return self.write(fill * n)

    def close(self):
        """Let the audio written so far play out, then end the stream."""
        try:
            self.proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        self.proc.wait()
        if self.proc.returncode not in (0, -15):   # -15: stopped by antigua/stop
            stderr = self.proc.stderr.read().decode() if self.proc.stderr else ""
            log.error(f"paplay streaming failed: {stderr}")


def _next_chunk(stream) -> str | None:
    """The next queued chunk: waited for while the open stream still has audio
    to play (the server sends the rest of a reply while its start plays), not
    waited for at all without one."""
    try:
        if stream is None or not stream.alive():
            return _play_queue.get_nowait()
        wait = stream.ends_at - time.monotonic() + REPLY_JOIN_GRACE_S
        return _play_queue.get(timeout=max(wait, 0.0)) if wait > 0 else _play_queue.get_nowait()
    except queue.Empty:
        return None


def _play_queue_worker():
    while True:
        audio_url = _play_queue.get()
        stream = None
        try:
            while True:
                try:
                    if audio_url:
                        stream = stream_and_play(audio_url, stream)
                except Exception as e:
                    log.error(f"Play queue worker error: {e}")
                finally:
                    _play_queue.task_done()
                audio_url = _next_chunk(stream)
                if audio_url is None:
                    break
        finally:
            if stream is not None:
                stream.close()
            # Queue drained — the response has fully finished playing.
            # Lets downstream mics (e.g. the kitchen bridge) know when
            # it's safe to open a follow-up listening window.
            mqtt_publish("antigua/done", {"state": "complete"})


Thread(target=_play_queue_worker, daemon=True, name="play-queue").start()

# ── Beep synthesis ───────────────────────────────────────────────────────────

def _play_beep(tones, volume=0.25, kind="speech"):
    """Play a sequence of (freq_hz, duration_ms) tones inline via aplay.
    Use freq=0 for silence gaps.
    """
    sr = 16000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        for freq, dur_ms in tones:
            n = int(sr * dur_ms / 1000)
            for i in range(n):
                if freq:
                    val = int(32767 * volume * math.sin(2 * math.pi * freq * i / sr))
                else:
                    val = 0
                wf.writeframes(struct.pack("<h", val))
    with tempfile.NamedTemporaryFile(suffix=".wav", dir="/tmp", delete=False) as f:
        f.write(buf.getvalue())
        tmp = f.name
    subprocess.run(
        ["paplay", "--device", _PA_SINK, *_antigua_vol_args(kind=kind), tmp],
        capture_output=True
    )
    try:
        os.unlink(tmp)
    except OSError:
        pass


def beep_alarm():
    """Three-pulse alarm pattern — non-obnoxious but attention-getting."""
    _play_beep([(880, 180), (0, 120), (880, 180), (0, 120), (880, 180)], kind="alarm")


# ── Satellite Local Alarm Store & Offline Fallback ───────────────────────────
LOCAL_ALARMS_FILE = Path(__file__).parent / "data" / "satellite_alarms.json"
OFFLINE_ALARM_GRACE_S = 5.0  # seconds past fires_at to wait for server before ringing locally


class SatelliteAlarmStore:
    """Local cache of upcoming alarms and timers on the Pi.

    Updated via MQTT topic 'antigua/alarm_schedule'. If the primary server
    misses an alarm by > grace_seconds (server crashed, rebooting, or network
    is down), the satellite sounds the alarm locally so the user still wakes up.
    """

    def __init__(self, path: Path | None = None, grace_seconds: float = OFFLINE_ALARM_GRACE_S):
        self.path = path if path is not None else LOCAL_ALARMS_FILE
        self.grace_seconds = grace_seconds
        self._lock = Lock()
        self._alarms: dict[str, dict] = {}
        self._handled_ids: set[str] = set()
        self._load()

    def update_schedule(self, alarms_list: list[dict]):
        with self._lock:
            new_alarms = {}
            for a in alarms_list:
                aid = a.get("id")
                if not aid:
                    continue
                new_alarms[aid] = a
            # Drop handled IDs that no longer appear in the schedule
            self._handled_ids = {aid for aid in self._handled_ids if aid in new_alarms}
            self._alarms = new_alarms
            self._save()

    def mark_server_handled(self, aid: str, label: str = ""):
        """Called when server fires antigua/alarm. Cancels offline fallback for this alarm."""
        with self._lock:
            if aid:
                self._handled_ids.add(aid)
                self._alarms.pop(aid, None)
            if label:
                to_drop = [k for k, v in self._alarms.items() if v.get("label") == label]
                for k in to_drop:
                    self._handled_ids.add(k)
                    self._alarms.pop(k, None)
            self._save()

    def check_due_offline(self, now: float | None = None) -> list[dict]:
        """Return alarms that are due for offline firing (past fires_at + grace_seconds
        and not yet handled). Marks them as handled so they don't fire repeatedly."""
        t = now if now is not None else time.time()
        due = []
        with self._lock:
            for aid, a in list(self._alarms.items()):
                if aid in self._handled_ids:
                    continue
                fires_at = a.get("fires_at", 0)
                if fires_at <= 0:
                    continue
                if t >= fires_at + self.grace_seconds:
                    # Ignore stale alarms (> 10 minutes late, e.g. Pi booted after long power outage)
                    if t - fires_at <= 600:
                        due.append(dict(a))
                    self._handled_ids.add(aid)
                    self._alarms.pop(aid, None)
            if due:
                self._save()
        return due

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "w") as f:
                json.dump(list(self._alarms.values()), f)
        except Exception as e:
            log.warning(f"Failed to save satellite alarms: {e}")

    def _load(self):
        if not self.path.exists():
            return
        try:
            with open(self.path) as f:
                data = json.load(f)
            now = time.time()
            with self._lock:
                for a in data:
                    aid = a.get("id")
                    if aid and a.get("fires_at", 0) > now - 600:
                        self._alarms[aid] = a
            log.info(f"Loaded {len(self._alarms)} scheduled alarm(s) into local backup store")
        except Exception as e:
            log.warning(f"Failed to load satellite alarms: {e}")


_alarm_store = SatelliteAlarmStore()


def _offline_alarm_watchdog():
    while True:
        try:
            due = _alarm_store.check_due_offline()
            for a in due:
                label = a.get("label", "alarm")
                aid = a.get("id", "")
                kind = a.get("kind", "alarm")
                log.warning(
                    f"Offline alarm watchdog: server missed {kind} '{label}' (id={aid}) "
                    f"by >{_alarm_store.grace_seconds:.0f}s — triggering standalone alarm!"
                )
                Thread(target=_alarm_loop, args=("", label, kind, aid), daemon=True).start()
        except Exception as e:
            log.error(f"Offline alarm watchdog error: {e}")
        time.sleep(1.0)


Thread(target=_offline_alarm_watchdog, daemon=True, name="alarm-watchdog").start()


# ── Alarm loop ───────────────────────────────────────────────────────────────

_alarm_stops: dict[str, Event] = {}
_alarm_ringing_labels: set[str] = set()


# Each ring is the spoken line plus a short bell (a soft chime first, and no
# bell, for a reminder). By default, alarms and timers ring once and finish.
# If repeat is enabled, rings repeat every _ALARM_REPEAT_S until the wake word,
# "stop", or _ALARM_MAX_S. The mic sits next to the speaker, so the
# bell stays short: the quiet between rings is when the wake word gets heard.
_ALARM_RING_S = 8.0
_ALARM_REPEAT_S = 30.0
_ALARM_MAX_S = 300.0
_REPEAT_TIMERS = False
_REPEAT_ALARMS = False


def _alarm_sound_path() -> Path:
    if ALARM_SOUND.exists():
        return ALARM_SOUND
    for p in (CUE_CACHE_DIR / "alarm_clock.wav",
              CUE_CACHE_DIR / "alarm_clock.ogg",
              Path(__file__).parent / "audio_in" / "alarm_clock.wav",
              Path(__file__).parent / "audio_in" / "alarm_clock.ogg",
              Path(__file__).parent / "server" / "static_audio" / "alarm_clock.wav",
              Path(__file__).parent / "server" / "static_audio" / "alarm_clock.ogg"):
        if p.exists():
            return p
    return ALARM_SOUND


def _stop_alarms(reason: str):
    if _alarm_stops:
        log.info(f"Silencing {len(_alarm_stops)} ringing alarm(s): {reason}")
    for ev in list(_alarm_stops.values()):
        ev.set()


def _play_chime():
    """Two soft rising tones: a reminder, not an alarm."""
    _play_beep([(660, 140), (0, 60), (988, 260)], volume=0.15, kind="alarm")


def _play_until(cmd, stop_event: Event, limit_s: float | None = None) -> bool:
    """Run a paplay, killing it on stop_event (or after limit_s).
    Returns True if playback ran, False if process failed to start or failed immediately."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except Exception as exc:
        log.warning(f"Failed to launch {' '.join(cmd[:3])}: {exc}")
        return False
    end = time.time() + limit_s if limit_s else None
    while proc.poll() is None and not stop_event.is_set() and (end is None or time.time() < end):
        stop_event.wait(timeout=0.1)
    if proc.poll() is None:
        proc.terminate()
        return True
    if proc.returncode not in (0, -15):
        err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
        log.warning(f"Playback command failed (rc={proc.returncode}): {err.strip()}")
        return False
    return True


def _alarm_loop(audio_url: str, label: str, kind: str = "timer", fire_id: str = ""):
    key = fire_id or label
    if key in _alarm_stops:
        log.info(f"Alarm {key} is already ringing, ignoring duplicate trigger")
        return
    stop_event = Event()
    _alarm_stops[key] = stop_event
    _alarm_ringing_labels.add(label)
    repeats = _REPEAT_TIMERS if kind == "timer" else _REPEAT_ALARMS
    log.info(f"Alarm ringing: {label} ({kind})" + (
             f" — every {_ALARM_REPEAT_S:.0f}s for up to {_ALARM_MAX_S:.0f}s, "
             "until the wake word or 'stop'" if repeats else ""))

    speech = None
    if audio_url:
        try:
            resp = _satellite_session.get(audio_url, timeout=(3, 15))
            resp.raise_for_status()
            with tempfile.NamedTemporaryFile(suffix=".wav", dir="/tmp", delete=False) as f:
                f.write(resp.content)
                speech = f.name
        except Exception as e:
            log.error(f"Alarm audio download failed: {e}")

    started = time.time()
    rings = 0
    while not stop_event.is_set():
        rings += 1
        if kind == "reminder":
            _play_chime()
        if speech and not stop_event.is_set():
            _play_until(["paplay", "--device", _PA_SINK, *_antigua_vol_args(kind="alarm"), speech], stop_event)
        if kind != "reminder" and not stop_event.is_set():
            alarm_file = _alarm_sound_path()
            played = False
            if alarm_file.exists():
                played = _play_until(["paplay", "--device", _PA_SINK, *_antigua_vol_args(kind="alarm"), str(alarm_file)], stop_event,
                                     _ALARM_RING_S)
            if not played and not stop_event.is_set():
                beep_alarm()
        next_at = started + rings * _ALARM_REPEAT_S
        if not repeats or next_at - started >= _ALARM_MAX_S:
            break
        stop_event.wait(timeout=max(0.0, next_at - time.time()))

    if speech:
        Path(speech).unlink(missing_ok=True)
    _alarm_ringing_labels.discard(label)
    if _alarm_stops.get(key) is stop_event:
        _alarm_stops.pop(key, None)
    log.info(f"Alarm stopped: {label} after {rings} ring(s)"
             + (" (silenced)" if stop_event.is_set() else " (done)" if not repeats else " (cap reached)"))
    mqtt_publish("antigua/alarm_ack", {"label": label, "id": fire_id})


def play_audio(wav_path: str, blocking: bool = True):
    """Play a WAV file through the DAC+."""
    if not wav_path or not Path(wav_path).exists():
        log.warning(f"Cannot play audio: file not found ({wav_path})")
        return

    # Use paplay (PulseAudio) to avoid ALSA device-busy conflicts with shairport-sync
    cmd = ["paplay", "--device", _PA_SINK, *_antigua_vol_args(), wav_path]
    log.info(f"Playing: {wav_path}")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    if blocking:
        global _current_proc
        _current_proc = proc
        proc.wait()
        if proc.returncode == -15:
            return  # stopped (antigua/stop)
        if proc.returncode != 0:
            log.error(f"paplay failed: {proc.stderr.read().decode()}")
    else:
        return proc


# ── Server Communication ────────────────────────────────────────────────────

def _probe_primary() -> bool:
    try:
        r = _satellite_session.get(f"http://{SERVER_HOST}:{SERVER_PORT}/health", timeout=3)
        return r.status_code == 200
    except Exception:
        return False


def _health_check_loop():
    global _primary_up
    watch = PrimaryWatch()
    while running:
        time.sleep(_HEALTH_CHECK_INTERVAL)
        ok = _probe_primary()
        change = watch.probe(ok)
        if not ok and change is None and watch.up:
            log.info("Primary missed a health check — not failing over yet")
        with _server_lock:
            _primary_up = watch.up

        if change == "down":
            log.warning("Primary offline — activating the backup's fallback server")
            mqtt_publish("antigua/status", {"state": "fallback_active"})
            try:
                _satellite_session.post(
                    f"http://{FALLBACK_HOST}:{FALLBACK_PORT}/activate",
                    timeout=_FALLBACK_NOTIFY_TIMEOUT,
                )
                log.info("Fallback /activate sent — its model is loading")
            except Exception as e:
                log.warning("Could not notify fallback server: %s", e)

        elif change == "up":
            log.info("Primary restored — deactivating the fallback server")
            mqtt_publish("antigua/status", {"state": "primary_restored"})
            try:
                _satellite_session.post(
                    f"http://{FALLBACK_HOST}:{FALLBACK_PORT}/deactivate",
                    timeout=_FALLBACK_NOTIFY_TIMEOUT,
                )
            except Exception as e:
                log.warning("Could not notify fallback server of restore: %s", e)


def _parse_wav_header(data: bytes):
    """Parse a WAV header and return (rate, fmt_str, channels, pcm_offset) or None."""
    import struct
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    # Find fmt chunk
    fmt_offset = None
    fmt_size = 0
    i = 12
    while i < len(data) - 8:
        chunk_id = data[i:i + 4]
        chunk_size = struct.unpack("<I", data[i + 4:i + 8])[0]
        if chunk_id == b"fmt ":
            fmt_offset = i + 8
            fmt_size = chunk_size
            break
        i += 8 + chunk_size
        if i % 2:
            i += 1
    if fmt_offset is None or fmt_size < 16:
        return None
    nchannels = struct.unpack("<H", data[fmt_offset + 2:fmt_offset + 4])[0]
    rate = struct.unpack("<I", data[fmt_offset + 4:fmt_offset + 8])[0]
    bits = struct.unpack("<H", data[fmt_offset + 14:fmt_offset + 16])[0]
    # Find data chunk
    pcm_offset = None
    i = 12
    while i < len(data) - 8:
        chunk_id = data[i:i + 4]
        chunk_size = struct.unpack("<I", data[i + 4:i + 8])[0]
        if chunk_id == b"data":
            pcm_offset = i + 8
            break
        i += 8 + chunk_size
        if i % 2:
            i += 1
    if pcm_offset is None:
        return None
    fmt_str = {8: "u8", 16: "s16le", 24: "s24le", 32: "s32le"}.get(bits, "s16le")
    return rate, fmt_str, nchannels, pcm_offset


def stream_and_play(audio_url: str, stream: "_ReplyStream | None" = None):
    """Stream a WAV into paplay without saving it to disk: the header is
    parsed, then raw PCM is piped in as it arrives, so playback starts while
    bytes are still coming. stream: the reply's open paplay, joined when the
    format matches. Returns the stream left open (None if there isn't one);
    the caller closes it when the reply is over.
    """
    log.info(f"Streaming response audio: {audio_url}")
    stops = _stop_count
    try:
        resp = _satellite_session.get(audio_url, stream=True, timeout=(3, 15))
        resp.raise_for_status()

        # Read enough to parse the WAV header and pre-buffer ~8 KB to prime
        # PulseAudio's pipe buffer and ride out Wi-Fi jitter.
        buf = b""
        for chunk in resp.iter_content(1024):
            buf += chunk
            if len(buf) >= 8192:
                break

        parsed = _parse_wav_header(buf)
        if parsed is None:
            log.warning("Could not parse WAV header, falling back to download-and-play")
            if stream is not None:
                stream.close()
            download_and_play(audio_url)
            return None

        rate, fmt_str, nchannels, pcm_offset = parsed
        if stream is not None and (not stream.alive() or stream.params != (rate, fmt_str, nchannels)):
            stream.close()   # another engine's format (a Kokoro fallback chunk): a new stream
            stream = None
        if stream is None:
            stream = _ReplyStream(rate, fmt_str, nchannels)
        elif not stream.gap(REPLY_JOIN_GAP_S):
            return stream

        if not stream.write(buf[pcm_offset:]):
            return stream
        for chunk in resp.iter_content(chunk_size=4096):
            if not stream.write(chunk):
                break  # stopped (antigua/stop)
        return stream
    except Exception as e:
        if _stop_count != stops:
            return stream  # cut off by antigua/stop (broken pipe), not a failure
        log.error(f"Streaming playback error: {e}")
        if stream is not None:
            stream.close()
        try:
            download_and_play(audio_url)
        except Exception as e2:
            log.error(f"Fallback download-and-play also failed: {e2}")
        return None


# Cues fetched at startup rather than on first use: trouble.wav is played
# when a turn failed, which is exactly when the server may not answer, and
# chat_end.wav would otherwise go silent while the primary is switched off.
_PRECACHED_CUES = ("wake_cue.wav", "trouble.wav", "chat_end.wav", "alarm_clock.wav", "alarm_clock.ogg")


def _cache_cue(audio_url: str, force: bool = False) -> Path:
    path = CUE_CACHE_DIR / Path(audio_url).name
    if not path.exists() or force:
        resp = _satellite_session.get(audio_url, timeout=(3, 10))
        resp.raise_for_status()
        CUE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(resp.content)
        tmp.replace(path)
    return path


def _precache_cues():
    for name in _PRECACHED_CUES:
        url = f"http://{SERVER_HOST}:{SERVER_PORT}/audio/{name}"
        path = CUE_CACHE_DIR / name
        try:
            force = False
            if path.exists():
                head = _satellite_session.head(url, timeout=3)
                if head.status_code == 200:
                    remote_size = int(head.headers.get("Content-Length") or 0)
                    if remote_size and path.stat().st_size != remote_size:
                        force = True
            _cache_cue(url, force=force)
        except Exception as e:
            log.warning(f"Could not pre-cache cue {name}: {e}")


def _play_cue(audio_url: str):
    """Play a short UI cue from a local cache — fetched from the server once,
    then never over HTTP again, so it can't be delayed by the network."""
    try:
        path = _cache_cue(audio_url)
    except Exception as e:
        log.error(f"Cue {audio_url} unavailable: {e}")
        return
    play_audio(str(path), blocking=False)


def download_and_play(audio_url: str):
    """Download audio from URL and play it through speakers."""
    if not audio_url:
        log.warning("No audio URL in response")
        return

    log.info(f"Downloading response audio: {audio_url}")
    try:
        resp = _satellite_session.get(audio_url, timeout=(3, 15))
        resp.raise_for_status()
    except Exception as e:
        log.error(f"Failed to download audio: {e}")
        return

    with tempfile.NamedTemporaryFile(suffix=".wav", dir="/tmp", delete=False) as f:
        f.write(resp.content)
        tmp_path = f.name

    play_audio(tmp_path, blocking=True)

    try:
        Path(tmp_path).unlink()
    except OSError:
        pass


# ── Main Satellite Loop ────────────────────────────────────────────────────

running = True


def signal_handler(sig, frame):
    global running
    log.info("Shutting down...")
    running = False


def main():
    load_config()
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    Thread(target=_precache_cues, daemon=True).start()

    # Background health check: probes primary every 20s, triggers failover/restore
    Thread(target=_health_check_loop, daemon=True).start()
    log.info("Failover health check started (primary=%s:%d, fallback=%s:%d, interval=%ds)",
             SERVER_HOST, SERVER_PORT, FALLBACK_HOST, FALLBACK_PORT, _HEALTH_CHECK_INTERVAL)

    log.info("=== Antigua Satellite Starting (audio output only — voice input via kitchen-mic bridge) ===")

    # Set a known-good volume on the PulseAudio sink before AirPlay connects.
    # iOS volume control (via shairport-sync PA backend) will adjust this once a
    # session starts; this just ensures a predictable level on boot.
    subprocess.run(
        ["pactl", "set-sink-volume", _PA_SINK, "70%"],
        capture_output=True,
    )
    log.info("Volume initialized to 70% on PA sink")
    # A crash mid-duck would leave module-stream-restore holding the ducked
    # level for every future AirPlay stream; start from full.
    global _duck_restore
    _duck_restore = 100
    _set_duck(False)

    log.info(f"Server:            http://{SERVER_HOST}:{SERVER_PORT}")
    log.info(f"PinedaView:     {'enabled' if DISPLAY_ENABLED else 'disabled'}")

    mqtt_connect()
    mqtt_publish("antigua/status", {"state": "ready", "satellite": "online"})
    log.info("Satellite ready — playback, AirPlay, and alarms only. "
             "Wake word + STT now handled by the kitchen-mic bridge on the primary.")

    try:
        while running:
            time.sleep(1)
    except Exception as e:
        log.error(f"Fatal error: {e}", exc_info=True)
    finally:
        mqtt_publish("antigua/status", {"state": "offline"})
        mqtt_client.loop_stop()
        mqtt_client.disconnect()
        log.info("Satellite shut down.")


if __name__ == "__main__":
    main()
