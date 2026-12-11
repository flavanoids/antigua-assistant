# Architecture

How Antigua is put together: which box does what, what happens during one
spoken turn, and how the pieces talk to each other. For setup, see
[deployment.md](deployment.md). For why things are the way they are, see
[decisions.md](decisions.md).

## Roles

Antigua runs on three machines plus a Wi-Fi microphone. Code and docs refer
to them by role.

| Role | Hardware | Runs |
|---|---|---|
| **Primary** | x86 box with an 8 GB mid-range GPU (RX 6600 XT / RTX 3060 class) | STT, LLM, TTS, the pipeline, the kitchen-mic bridge, SearXNG, Music Assistant, MCP servers |
| **Satellite** | Raspberry Pi 4 + HiFiBerry DAC+ | Mosquitto (MQTT), reply/alarm playback, AirPlay (shairport-sync), primary health checks |
| **Backup** | small x86 box, CPU only | Backup TTS (always on); a complete fallback pipeline and a standby mic bridge that only start when the primary is down |
| **Local / Mac** | Apple Silicon Mac (`antigua-mac`) | Standalone STT, LLM, TTS, mic/speaker, macOS Shortcuts/Reminders; pairs via [Mesh Federation](mesh.md) |
| **Kitchen mic** | Seeed reSpeaker Lite (ESP32-S3, XMOS) running ESPHome | Streams microphone audio; LED ring and button driven by the bridge |

```text
 reSpeaker Lite ──ESPHome API (Noise-encrypted)──► kitchen bridge ─┐
 (kitchen mic)                                     (primary)        │ POST /pipeline (WAV)
                                                                    ▼
             ┌─────────────────────────── primary ─────────────────────────────┐
             │ whisper.cpp server :8178 (GPU) ─► antigua_server :9393          │
             │ Ollama 127.0.0.1:11434 (GPU) ◄──── antigua_core.pipeline        │
             │ TTS :5500 (ZONOS3 :5510 GPU, Kokoro fallback) ◄─ (skills, routing)│
             │ SearXNG :8080 · Music Assistant :8095 · MCP servers (stdio)     │
             └──────────────────────────────┬──────────────────────────────────┘
                                            │ MQTT antigua/play {audio_url}
                                            ▼
             satellite: Mosquitto :1883 ─► antigua_satellite ─► paplay ─► speakers
                        shairport-sync (AirPlay) shares the same output

             backup: Kokoro TTS :5500 (used when the primary's TTS fails)
                     antigua_fallback :9394 + standby bridge (idle until takeover)
```

All Antigua traffic between the three machines runs over a WireGuard mesh, and
a firewall guard keeps Antigua's ports off the LAN. See
[network/README.md](../network/README.md).

## One turn, start to finish

1. **Wake.** The kitchen bridge keeps a continuous audio stream from the
   reSpeaker and runs openWakeWord's `alexa` model on it. When the wake word
   fires, it publishes `antigua/cue` (the satellite plays a short chime) and
   `antigua/listening` (music ducks).
2. **Record.** Silero VAD finds the end of the command. The mic stays muted
   from the moment the recording is sent until the satellite reports
   `antigua/done`, so Antigua never hears herself.
3. **Transcribe.** `antigua_server` sends the WAV to whisper.cpp
   (large-v3-turbo, Vulkan, ~0.3 s). If that server is down, faster-whisper
   `small.en` runs on the CPU. A short transcript that matches no skill while
   music plays gets a second opinion from `medium.en`, which is loaded only
   while music plays (and dropped 10 minutes after it stops, ~1.9 GB).
   Spanish detection
   (`whisper.detect_language`) costs a second Whisper pass, ~0.3 s; with it
   off every turn is English, and a household `reply_language` preference
   still answers in Spanish. With it on, Spanish is used only when the
   detector is confident (`server/antigua_core/spanish.py`).
4. **Correct.** `classify.correct_transcript()` fixes known mishearings
   ("tired" → "timer", "routers" → "reuters", household names from
   `household.misheard_as`).
5. **Route.** `classify.classify()` walks `ROUTE_ORDER` and picks the first
   skill whose parser matches. Timers, weather, calculator, sports, lists,
   memory, music, TV, lights and volume are all **deterministic**: regex
   parsing, then canned phrasing, with no LLM involved. Anything unmatched goes
   to the `llm` route. When a question sounds like it needs fresh facts, a
   quick LLM router call decides whether to web-search first.
6. **Answer.**
   - Skill routes build the reply in code, sometimes calling an MCP server
     (Apple TV, Roku, Govee) or Music Assistant.
   - The LLM route streams from Ollama (4B Qwen, `num_ctx` 8192, pinned in
     VRAM). The prompt includes the current daypart, local weather, and any
     search results or headlines. `grounding.py` drops sentences that assert
     names or numbers missing from the provided context, and weather claims
     when no weather data was given.
   - `clean.py` keeps chat replies clean around the uncensored model, and
     never says so. Come-ons and bare innuendo bait ("make it bigger" with no
     picture up) get a line from a small bank and never reach the model. On
     ungrounded replies each streamed sentence is screened before TTS: a
     suggestive first sentence becomes "Probably heard you wrong…", and a
     later one ends the reply there. A dropped reply isn't saved to history.
7. **Speak.** `tts_text.clean_for_tts()` turns numbers, units, dates and
   abbreviations into words and fixes pronunciations. The TTS (ZONOS3 on the
   primary's GPU, Kokoro when that fails; see Voice output in decisions.md) synthesizes the first sentence of an LLM reply on its own, so
   audio starts early, and the rest as one utterance, so the intonation stays
   continuous. If the primary TTS fails, the backup box's copy is used.
   Results are cached by content hash for an hour.
8. **Play.** Each WAV URL goes out on `antigua/play` as soon as it's ready.
   The satellite fetches the WAVs over the tunnel, plays them in order with
   `paplay`, and publishes `antigua/done` when the queue drains.
9. **Follow up.** For 8 seconds after `antigua/done`, saying the wake word
   again continues the same conversation (5-minute context, last 6 messages).
   Plain speech alone does not reopen the mic; that caused echo loops (see
   [decisions.md](decisions.md)).

Timers, alarms and reminders are the exception to request/response. They fire
from the server, which publishes `antigua/alarm`. The satellite speaks the
announcement and rings once (a soft chime for a reminder). With
`repeat_timers` / `repeat_alarms` on, it rings again every 30 s until the wake
word, a spoken "stop" (`antigua/alarm_stop`) or a 5-minute cap. A
Govee light scene can flash while it rings. One that came due while the server
was restarting still rings when it comes back up (if under 10 minutes late).

## Routes

`ROUTE_ORDER` in `server/antigua_core/classify.py` is the source of truth.
Order matters, because earlier routes win. For example, "turn the music up"
must reach `music` before `volume`. Each route has a handler in
`pipeline.HANDLERS` and fixtures in `tests/fixtures/routing.yaml`.

```text
garbage · stopwatch · spell · random · help · repeat · security · govee · pineda
tv · mute · funny_sound · podcast · music · volume_set · volume · climate · air
hours · time_date · weather · display
memory_save · memory_forget_content · memory_forget_last · medicine_query
memory_query · list_add · list_query · list_remove · timer_add · alarm_skip
timer_cancel · alarm_change · timer_pause · timer_reset · timer_status · snooze
reminder_set · alarm_set · timer_set
commute · sports · market · calc · news · recipe · substitution · unsupported
knowledge · search · llm
```

Per-skill details live in [ANTIGUA_SKILLS/](../ANTIGUA_SKILLS/README.md). The
user-facing list of things you can say is [SKILLS.md](../SKILLS.md).

## Code map

| Path | What it is |
|---|---|
| `server/antigua.py` | Entry point on both hosts: `--role main` (default) or `--role backup` starts the matching server below |
| `server/antigua_server.py` | Primary server: config, STT/LLM/TTS backends, HTTP endpoints, MQTT, background warmers |
| `server/antigua_fallback_server.py` | Backup server: same pipeline with CPU STT, its own small model (`fallback.model`) and local TTS; speaks only until it takes over (`antigua_core/standby.py`) |
| `server/antigua_core/` | Shared by both servers. `pipeline.py` (turn handling), `classify.py` (`ROUTE_ORDER` and `classify()`), `intents/` (one parser module per skill, re-exported by `classify.py`), `settings.py` (config), `server_common.py` (helpers both servers use), `household.py`, `clean.py` (clean replies), `stores.py` (memories, lists, timers, conversations), `caches.py` (weather, news, search), `tts_text.py`, `grounding.py`, `weather.py`, `sports.py`, `calc.py`, `music.py`, `home_control.py`, `mcp_client.py`, `spanish.py`, `speaker_id.py`, `localsend.py` + `phone_cards.py` + `routemap.py` (route cards, maps, recipes and lists to a phone over LocalSend) |
| `server/kokoro_tts_server_flask.py` | TTS HTTP server (`POST /tts` → WAV): Kokoro, fronted on the primary by ZONOS3 when `ZONOS_URL` is set; the Kokoro blend and `ZONOS_CONTROLS` live here |
| `server/scripts/tts_engine.sh` | Switches the primary between ZONOS3 and plain Kokoro (`status`/`zonos`/`kokoro`) |
| `antigua_satellite.py` | Satellite on the Pi: playback queue, alarms, ducking, failover watcher |
| `kitchen-mic/bridge/kitchen_bridge.py` | reSpeaker ↔ Antigua bridge: wake word, VAD, LEDs, button, failover |
| `kitchen-mic/esphome/` | ESPHome config for the reSpeaker |
| `network/` | WireGuard mesh and port guard |
| `server/config/*.example.*`, `config/satellite.yaml.example` | Config templates; the real files are git-ignored |
| `tests/` | Network-free test suites; each runs standalone (`python3 tests/test_x.py`) |

## HTTP endpoints

Primary, on port 9393:

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Model and MCP server status; the satellite polls this to detect failover |
| GET | `/audio/<file>.wav` | Reply audio, kept for `server.audio_ttl_seconds` |
| GET | `/memories`, `/lists`, `/timers` | Current state (JSON) |
| POST | `/pipeline` | WAV in → full turn (the bridge uses this) |
| POST | `/pipeline_text` | Text in → full turn, skipping STT |
| POST | `/stt` | WAV in → transcript |

Backup, on port 9394: `/health`, `/memories`, `/lists`, `/pipeline`,
`/activate`, `/deactivate`.

TTS, on port 5500: `GET /health` (`front` names ZONOS3 when it leads); `POST /tts` with
`{"text", "speed"?, "lang"?: "en"|"es"}` returns mono WAV: 44.1 kHz from ZONOS3
(`X-Engine: zonos`), 24 kHz from Kokoro. zonos3-server listens on 127.0.0.1:5510 (primary only).

## MQTT topics

The broker is Mosquitto on the satellite. The ✱ topics are published only when
`display.enabled` is true; they feed an optional wall display.

| Topic | From → to | Payload | Purpose |
|---|---|---|---|
| `antigua/play` | server, bridge → satellite | `{"audio_url"}` | Play a reply sentence or cue |
| `antigua/done` | satellite → bridge | `{"state": "complete"}` | Playback finished: unmute the mic, open the follow-up window |
| `antigua/cue` | bridge → satellite | `{"audio_url"}` | Wake chime |
| `antigua/listening` | bridge → satellite, server | `{"active"}` | Duck or restore music during a turn |
| `antigua/alarm` | server → satellite | `{"text", "audio_url", "label", "kind", "id"}` | Ring a timer, alarm or reminder |
| `antigua/alarm_stop` | server → satellite | `{}` | "Stop" / snooze: silence whatever is ringing |
| `antigua/alarm_ack` | satellite → server | `{"label", "id"}` | Ringing ended |
| `antigua/kitchen_play` | bridge | `{"audio_url"}` | Replies for the reSpeaker's own speaker (`reply_output: device`) |
| `antigua/status` ✱ | server, satellite | `{"state"}` | Pipeline state; also `fallback_active` / `primary_restored` |
| `antigua/transcript` ✱ | server | `{"text", …}` | What was heard |
| `antigua/response` ✱ | server | `{"text", "audio_url"}` | What was said |
| `antigua/wake`, `antigua/audio_level` ✱ | satellite | | Display animation |
| `antigua/memory`, `antigua/command`, `antigua/timer_set` ✱ | server | | Display cards |

## Failover

Two independent paths:

- **ZONOS3 fails** (down, an error, over 6 s, or silence): the primary's own
  Kokoro speaks that reply; nothing else changes.
- **The primary's TTS fails** (the process is up but Kokoro is unreachable):
  `synthesize()` retries on `tts.fallback_url` (the backup's Kokoro, same voice
  blend). `server/scripts/health_alerts.py` alerts if this keeps happening.
  It also alerts (Telegram, every 5 min from cron) when antigua-server,
  whisper.cpp, the loaded voice model, the kitchen bridge, the Pi's
  satellite or the backup stop answering.
- **The primary is down.**
  1. The backup polls the primary's `/health` itself every 5 s and takes
     over after 2 misses (~10 s): it loads its 2B model and starts its MCP
     servers. The satellite is a second, slower path: it polls every 20 s
     and POSTs `/activate` after 3 misses in a row (one Wi-Fi blip is not an
     outage). Drill 2026-10-15: primary stopped 57 s, backup active in 8 s,
     a spoken turn answered by it in 1.1 s, back on the primary 11 s after
     it returned, timers and lists intact.
  2. The backup's standby bridge sees the primary stop answering and takes
     over the reSpeaker. ESPHome allows only one client, so the two bridges
     never listen at the same time.
  3. If only `antigua-server` is down (the host is up), the primary's bridge
     sends turns straight to the backup's `/pipeline` (2 s connect timeout).
     If neither answers, the satellite plays `trouble.wav` ("Sorry, I can't
     reach my server right now"), which it caches at startup.
  4. When the primary returns (2 good checks in a row), the satellite sends
     `/deactivate`, and the standby bridge lets go.

Memories, lists and the household file are copied to the backup every 5
minutes by a cron `rsync` on the primary (errors in `logs/fallback_sync.log`). Timers are not synced, because both servers would fire them.
The backup runs the same internet-backed skills as the primary (Open-Meteo
weather, currency, sports, recipes) and its own SearXNG, so search and recipes
keep working. Its display skill talks to the standby pineda-web on the same
box, which is the server the kiosk fails over to (PinedaView,
docs/OPERATIONS.md#standby-server). What the backup can't do: Music
Assistant needs the primary box up; speaker ID, Spanish, the security skill
(cameras and the front door lock need the primary's Home Assistant) and the
careful second STT pass are primary-only; and its 2B model is a weaker
talker than the primary's.

## PinedaView Integration & Voice-Guided Image Search

Antigua communicates with the PinedaView kiosk (`pineda-web`) via an internal MCP client (`server/antigua_core/pineda.py`) targeting `http://127.0.0.1:8090/mcp/` (and standby failover at `http://10.77.0.3:8090/mcp/`).

- **Keyless Image Search**: When users ask *"Show me pictures of [query]"*, Antigua queries the local SearXNG engine (`categories=images`), returning rich image metadata (thumbnails, high-res direct URLs, source domains, snippets, and aspect ratios) without requiring proprietary Google API keys.
- **Ranking** (`server/antigua_core/image_search.py`): SearXNG returns its image engines interleaved, not ranked. Results are re-scored by query-term overlap with the title and page URL plus a per-engine prior (Google first, Wikimedia Commons last), with penalties for stock-photo sites, social/video thumbnails and small images; SVGs, banners (aspect outside 0.31–3.2), sub-200px images and duplicates (same file name at another size) are dropped, and no site gets more than two tiles. Titles lose site names, emoji and boilerplate. Local cues ("downtown", "near me") pin the query to `search.home_city`.
- **Interlocking Bento Mosaic**: Antigua calls `P.show_image_collage(query, images, seconds=120)`. Pineda mounts an `ImageSearchTakeover` card packed via CSS Grid dense packing with prominent letter badges (`[A]`, `[B]`, `[C]`, etc.).
- **Screen as Single Source of Truth**: On follow-up questions (*"tell me more about picture B"* / *"what is the second picture"*), Antigua queries `P.takeover()` first to inspect the live screen state. This ensures robust grounding across conversational turns, random turn IDs, and restarts.
- **Comparisons**: "X vs Y" ("versus", "compared to/with") is split by `image_search.split_comparison` and searched as two queries at once (`search_image_comparison`, three per side, the second side skipping the first's pictures); the card's `groups` ([{label, ids}]) has the display lay them out as two labelled columns.
- **Full screen and navigation**: a collage is up for 30 s (`_IMAGE_SECONDS`), and every picture opened, or the return to the grid, sends `seconds: 30` so it gets fresh time. Asking about a picture, or "show me A" / "make A bigger" / "blow up B" / "zoom in on C" (letters, numbers, and STT spellings like "bee"), sets `highlight` (`parse_image_nav` also tries the last sentence alone, for STT lead-ins like "What's up? Show me A."): the display zooms that picture out of its tile to full screen, whole. While a collage is up, `_handle_image_nav` (before the recipe session and music, so the bare words are the collage's only then) steps "next" / "previous" (wrapping) and takes "go back" / "no, go back" / "smaller" / "zoom out" back to the grid (`highlight: null`).
- **Graceful Session Auto-Restore**: If the 120-second kiosk timer has expired back to the dashboard, a 5-minute in-memory session cache restores the collage with the requested tile spotlighted.
- **Conversational Parsing**: Handles letters (`A`-`H`), digits (`1`-`8`), number words (`one`, `two`), ordinals (`first`, `second`), polite variations (*"can you show me photos of cats please"*), and clean dismissal (*"stop the display"*, *"go back to normal"*).

### Display modes, home, and games

- **Home is the held Photo Clock, never the dashboard** (`_handle_clock_mode`, `intents/pineda.py`). "Go home" / "home" / "home screen" takes down any full-screen card (a game saves first: "Saved your game. Back home.") and holds the display's Clock only view, which is the Photo Clock. "Clock mode" does the same without the home wording. The dashboard comes up only when asked for by name ("back to the dashboard", "show me the dashboard", "exit clock mode"). Status's `takeover.kind` (`P.takeover_kind()`) tells a game from other cards.
- **Games** (`intents/games.py`, `_handle_game`, PinedaView ADR 0051): "let's play Tetris" (`game_play`, from the save; "a new game of …" fresh), "pause/resume/exit the game" (`game_control`; resume counts 3-2-1 on screen). While a game is up, a bare "pause", "resume" or "quit" is the game's (`_handle_game_bare`, before routing); otherwise they keep their music meaning. Game names are learned from `games_list` at startup. Starting a game pauses the music. The satellite ducks Chromium (the game's sound) on the wake word like AirPlay.
- **The game controller** (PinedaView ADR 0052) works the display itself (media through Music Assistant, photos, a games menu); Antigua isn't involved, and the display talks to Music Assistant with a copy of Antigua's token.

## Data and retention

| Data | Where | Kept |
|---|---|---|
| Memories | `data/memories.json` | 14 days (`memory.ttl_days`) unless marked permanent |
| Lists, timers | `data/lists.json`, `data/timers.json` | Until removed; timers survive restarts |
| Speaker profiles (voiceprints) | `data/speaker_profiles.json` | Until re-enrolled |
| Speaker enrollment clips | `audio_in/speakers/<name>/` | None kept: deleted 2026-10-16. Biometric; delete them once `enroll_speaker.py` has built the profile |
| Mic captures | `kitchen-mic/bridge/captures/` | 7 days (`captures-prune.timer`) |
| Logs (they contain transcripts) | `logs/` | 7 days; rotated daily with 50 MB maxsize ceiling (`antigua.logrotate`) |
| MCP tool-call log (holds the turn's transcript) | `data/tool_calls.db` | 7 days, pruned at startup and hourly |
| Camera and lock events | `data/security_events.db` | 30 days, pruned at startup and daily |
| Reply audio | `audio_out/` | Minutes; the TTS cache 7 days from last use, capped at 200 MB |

## Logging Strategy & Observability

Antigua uses modular, decoupled logging across its daemons (`antigua-server`, `antigua-tts`, `antigua-whisper`, and `kitchen-bridge`):
- **Decoupled Log Streams**: Each subsystem writes to its own log under `logs/<service>.log` with `UMask=0077` and private file modes.
- **Size-Bounded Retention**: `/etc/logrotate.d/antigua` rotates daily and enforces a `maxsize 50M` ceiling with `rotate 6` and `maxage 7`. This prevents rapid speech loops, reconnect storms, or model errors from overflowing `/` or `/home`.
- **Cross-Service Traceability with PinedaView**: When Antigua calls PinedaView (`POST http://127.0.0.1:8090/mcp/`), it forwards W3C trace metadata in `_meta.traceparent`. Pineda's `mcp_audit.db` logs this trace, matching spoken turns to visual card and camera actions.
- **Health Monitoring & Alerts**: `server/scripts/health_alerts.py` runs every 5 minutes from cron, ensuring local Kokoro TTS, whisper.cpp, Ollama, mic bridge, and satellite audio playback remain healthy, while verifying `/tmp` and `/` remain below 80% capacity.

Nothing in `data/`, `logs/` or `captures/` is ever committed. The pre-commit
hook enforces this. On disk all of it is private: the directories are 700,
and the services run with `UMask=0077` (`server/30-hardening.conf`), so
nothing they write is readable by other accounts. The disks themselves
aren't encrypted, so someone who takes a box can read it.
