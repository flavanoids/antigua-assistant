# Configuration

Everything server-side lives in one file, `server/config/server.yaml`. The
installer writes it from
[`server.example.yaml`](../server/config/server.example.yaml), which documents
every key in comments; this page is the map. Restart after editing:
`sudo systemctl restart antigua-server`.

Secrets never go in server.yaml. Keys and tokens live in small env files that
only root can read (`server/config/mcp.env`, `/etc/antigua/*.env`); each
section below says which.

## The ones to set first

| Key | What it does |
|---|---|
| `household` | The people who live there. Memories, reminders and "who's home" are per person. `nicknames`, `say_as` (pronunciation) and `misheard_as` (common Whisper mistakes) are optional. |
| `weather.home_lat`, `home_lon`, `nws_lat`, `nws_lon` | The weather point. `setup_config.py --city` fills all four. NWS alerts are US-only; elsewhere the forecast still works (Open-Meteo). |
| `search.home_city` | Disambiguates local teams and "near me" searches. |
| `ollama.model` | The language model. Swap it with `server/scripts/use_model.sh`, which pulls, warms and restarts in one go. |
| `persona.sass` | 0 warm, 1 dry, 2 sassy, 3 sharp. Only colours casual chat and jokes. |
| `assistant.wake_words` | Words that count as addressing Antigua mid-sentence. The wake word itself is set in the mic bridge. |

## Core

| Section | Purpose |
|---|---|
| `mqtt` | The broker the speakers and the mic bridge use. `localhost` for one room; the first Pi's mesh address for a whole house. |
| `whisper` | Speech-to-text: the whisper.cpp server (`gpu_url`), the faster-whisper fallback model, Spanish detection. |
| `ollama` | Model, context size, token limits, keep-alive, and `read_timeout_seconds` (raise it on a CPU-only box). |
| `tts` | The voice server and an optional backup one. The voice itself (ZONOS3 or Kokoro) is picked by `server/scripts/tts_engine.sh`, not here. |
| `server` | Bind address and port (9393). |
| `memory` | How long short-term memories last and how "remember …" requests are sorted. |
| `fallback` | Only read on a backup box: its own model and which primary it watches. |

## Skills

Each skill has its own section and is on unless it needs something you don't
have. The skill's README in [`ANTIGUA_SKILLS/`](../ANTIGUA_SKILLS) has the
details.

| Section | Needs |
|---|---|
| `weather`, `shows`, `sports`, `calc`, `knowledge`, `recipes`, `news` | Nothing; free public APIs and feeds. |
| `search` | SearXNG (`./install.sh server --search on`). |
| `movies` | A free TMDB read token in `/etc/antigua/media.env`; without it the skill is off. |
| `commute` | Nothing for routes (OSRM); a TomTom key adds live traffic. Saved places go in `server/config/places.yaml`. |
| `music`, `ambient`, `podcasts`, `announce` | [Music Assistant](https://music-assistant.io) (`server/music/docker-compose.yml`) and a long-lived token in `mcp.env`. |
| `mcp`, `living_room_tv`, `govee` | MCP servers for Roku, Apple TV and Govee lights (`server/mcp/setup.sh`); keys in `mcp.env`. |
| `security`, `morning` | Home Assistant, with a token for a non-admin user in `/etc/antigua/ha.env`. Cameras, door sensors, the lock's state. |
| `pineda`, `display` | A [PinedaView](https://github.com/flavanoids/PinedaView) screen: timers, pictures, maps and charts appear on it. |
| `presence` | Phone MAC addresses under each `household` member; ARP scans on the LAN. |
| `phone` | The iPhone shortcut and voice-training pages ([ios_shortcut.md](ios_shortcut.md)). |
| `localsend` | Sending routes and files to a phone with LocalSend. |
| `climate`, `energy`, `sysinfo` | Optional local services: an AC controller's data API, power readings, other boxes to check on. |

To turn a skill off, set its `enabled: false` (or remove its section where it
has no `enabled` key).

## Other files

| File | Holds |
|---|---|
| `server/config/system_prompt.txt` | The persona the model gets. Keep it short; every turn pays for it. |
| `server/config/stances.yaml` | Optional opinions Antigua may share when asked. Example: `stances.example.yaml`. |
| `server/config/shortcuts.yaml` | Your own phrases mapped to actions ("movie night" → dim the lights, start a playlist). Example: `shortcuts.example.yaml`. |
| `config/satellite.yaml` | On each speaker: the server's address, volume, audio device. |
| `kitchen-mic/bridge/config.yaml` | The mic: device address, encryption key, where turns go. |
| `voices/` | Voice packs: a voice plus its personality. Start from [`voices/_template`](../voices/_template). |
