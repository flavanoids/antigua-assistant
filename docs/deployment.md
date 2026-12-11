# Deployment by hand

Most people should run `./install.sh` ([install.md](install.md)); it does the
steps below for one box. This page is the long form: every role, every unit,
and the parts the installer leaves to you (the mesh, the backup box, home
control, music).

How to stand up each role, from a fresh clone. Read
[architecture.md](architecture.md) first for what the roles are. Paths below
assume the repo is cloned to `$ANTIGUA` on each box (the author uses a home
directory; `/opt/antigua` works too).

Real config never goes in git. Each component has a tracked template; copy it,
fill it in, and the copy is git-ignored:

| Template | Copy to | Holds |
|---|---|---|
| `server/config/server.example.yaml` | `server/config/server.yaml` | Everything server-side: household, location, model, TTS URLs, devices, music, news, search |
| `server/config/system_prompt.example.txt` | `server/config/system_prompt.txt` | Antigua's persona |
| `config/satellite.yaml.example` | `config/satellite.yaml` | Satellite: server hosts, volume |
| `kitchen-mic/bridge/config.example.yaml` | `kitchen-mic/bridge/config.yaml` | Bridge: device, MQTT, failover |
| `kitchen-mic/esphome/secrets.yaml.example` | `kitchen-mic/esphome/secrets.yaml` | Wi-Fi and API key for the reSpeaker |
| `server/scripts/deploy.env.example` | `server/scripts/deploy.env` | Backup host and paths for `deploy_fallback.sh` |
| `network/hosts.conf.example` | `network/hosts.conf` | Host table for `wg-mesh.sh` |
| `searxng/searxng/settings.yml.example` | `searxng/searxng/settings.yml` | SearXNG settings and its `secret_key` |
| — | `server/config/mcp.env` | Secrets: `GOVEE_API_KEY`, `MUSIC_ASSISTANT_TOKEN` (chmod 600) |
| — | `server/music/.env` | `MA_DATA_DIR` for Music Assistant |

If `server.yaml` or `system_prompt.txt` is missing, the servers log a warning
and use the example file, so a fresh clone starts, but with placeholder values.

Enable the repo's pre-commit hook in every clone you commit from:

```bash
git config core.hooksPath .githooks
# optional: extended regexes for your own names/IPs/paths, one per line
$EDITOR .githooks/private-patterns
```

## Systemd units

Units under `server/`, `kitchen-mic/bridge/` and `network/` contain
placeholders (`@ANTIGUA_DIR@`, `@WHISPER_DIR@`, `@OLLAMA_MODEL@`). Render and
install them with:

```bash
server/scripts/render_unit.py server/antigua-server.service \
    | sudo tee /etc/systemd/system/antigua-server.service >/dev/null
sudo systemctl daemon-reload && sudo systemctl enable --now antigua-server
```

`--dir` overrides the repo path and `--whisper-dir` the whisper.cpp path
(default: `whisper.cpp` next to the repo).

Every Antigua service also gets the sandbox drop-in `server/30-hardening.conf`:
private new files (`UMask=0077`), read-only `/usr` `/boot` `/etc`, a private
`/tmp`, no setuid, no kernel or cgroup changes. The services still run as root
(the satellite as its user). Install it per unit:

```bash
for u in antigua-server antigua-tts antigua-whisper antigua-zonos kitchen-bridge; do   # primary
    sudo install -D -m 644 server/30-hardening.conf /etc/systemd/system/$u.service.d/30-hardening.conf
done
server/scripts/render_unit.py server/35-server-hardening.conf \
    | sudo tee /etc/systemd/system/antigua-server.service.d/35-server-hardening.conf >/dev/null
sudo systemctl daemon-reload   # then restart them
```

The server, which takes requests from the LAN and fetches from the web, also
gets `server/35-server-hardening.conf`: no capabilities at all (it stays uid
0, but can't override file permissions, touch the kernel or the network
config), the whole filesystem read-only except its checkout,
`/etc/antigua/voices` and `/root/.cache`, no devices, and only the usual
system-service system calls and socket families. `systemd-analyze security
antigua-server` rates it 2.2 (was 6.6). If a feature that writes somewhere
new fails with "Read-only file system", add that path to `ReadWritePaths=`.

On the Pi it's `antigua-satellite`. `deploy_fallback.sh` installs both on the
backup. Keep the data private too:
`chmod -R go-rwx data logs audio_in audio_out kitchen-mic/bridge/captures`,
and `chmod 600` the configs that hold secrets (`server/config/server.yaml`,
`kitchen-mic/bridge/config.yaml`, `config/satellite.yaml`).

## Primary

Needs a GPU that Ollama and whisper.cpp (Vulkan) can use. The author runs an
8 GB mid-range card (RX 6600 XT / RTX 3060 class); see
[performance](performance.md) for what each GPU tier gets you.

1. **Python.**
   `python3 -m venv venv && venv/bin/pip install -r server/requirements.txt -r server/requirements-tts.txt`.
   Also install `espeak-ng` (the Kokoro phonemizer) and, for music and search,
   Docker.
2. **Config.** Copy `server.example.yaml` and `system_prompt.example.txt` as
   above. At minimum, set `household`, the `weather` home point and
   `search.home_city`; `mqtt.broker` is the satellite's address.
3. **LLM.** Install [Ollama](https://ollama.com), then
   `ollama pull <ollama.model>`. Install `antigua-model-warmup.service` so the
   model is in VRAM before the first request.
4. **STT.** Build whisper.cpp with Vulkan next to the repo
   (`cmake -B build -DGGML_VULKAN=ON && cmake --build build -j`), download
   `large-v3-turbo-q8_0` (`bash models/download-ggml-model.sh large-v3-turbo-q8_0`),
   and install `antigua-whisper.service`. Without it, the server falls back to
   faster-whisper on the CPU.
5. **TTS.** Put `kokoro-v1.0.onnx` and `voices-v1.0.bin` (from the
   [kokoro-onnx releases](https://github.com/thewh1teagle/kokoro-onnx/releases))
   in `models/`. For Kokoro's own English pronunciation (misaki) instead of
   espeak, build the TTS venv on Python 3.12 (misaki has no 3.13 build):
   `uv venv -p 3.12 venv-tts && VIRTUAL_ENV=$PWD/venv-tts uv pip install -r server/requirements-tts-g2p.txt`.
   Then install `antigua-tts.service`, which runs from `venv-tts`; pointed at
   the main venv instead, the server falls back to espeak. Set its CPU
   threads in a drop-in, `/etc/systemd/system/antigua-tts.service.d/40-cpu.conf`
   (`[Service]` + `Environment=KOKORO_THREADS=<n>`): one per performance core.
   On a hybrid Intel CPU also pin it there with `CPUAffinity=`. The author's
   6-P-core desktop CPU uses 6 and `CPUAffinity=0 2 4 6 8 10` (0.40→0.34 s for a short
   reply); the 4-core backup uses 4 (1.16→0.78 s). Check it with
   `curl -X POST localhost:5500/tts -H 'Content-Type: application/json' -d '{"text":"hi"}' -o /tmp/t.wav`.

   **Optional: ZONOS3 voice (primary only, needs ~0.7 GB of VRAM beside the LLM).**
   Clone [Zyphra/ZONOS3-Mini](https://github.com/Zyphra/ZONOS3-Mini) next to the
   repo as `zonos3` (with `--recurse-submodules`; the build needs Rust), then
   build its ggml server with Vulkan:
   `cd zonos3/servers/ggml && cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON && cmake --build build -j`.
   Fetch the models into `servers/ggml`:
   `hf download Zyphra/ZONOS3-Mini gguf/backbone-ptq.gguf gguf/zac-keep2.gguf gguf/spk-encoder.gguf gguf/steer.gguf --local-dir .`
   and `hf download Zyphra/ZONOS3-Mini --include 'gguf/voices/*' --local-dir .`.
   Install `antigua-zonos.service` and the drop-in
   `server/config/50-zonos.conf.example` (as
   `/etc/systemd/system/antigua-tts.service.d/50-zonos.conf`), both through
   `render_unit.py`. Then `systemctl daemon-reload` and restart `antigua-tts`.
   For a separate English voice set `ZONOS_VOICE_EN` to another embedding
   (a preset, or one cloned from recordings with the zonos3 server's
   `POST /v2/speakers`); short English replies then need `faster-whisper` in
   `venv-tts` (in `requirements-tts-g2p.txt`), or they fall back to Kokoro.
   Kokoro stays installed: it answers whenever ZONOS3 can't. Check with
   `server/scripts/tts_engine.sh status`. Leave the drop-in off the backup.
   Switch voices or roll back with `server/scripts/tts_engine.sh zonos|kokoro`.
6. **Search** (optional). Copy `searxng/searxng/settings.yml.example` to
   `settings.yml` and set `secret_key`, run `cd searxng && docker compose up -d`, then set
   `search.enabled: true`. See [the search skill](../ANTIGUA_SKILLS/search/README.md).
   The image is pinned to a dated build. To update, pick a tag a few days old
   from Docker Hub (they're rolling daily builds), change it in
   `searxng/docker-compose.yml`, `docker compose pull && docker compose up -d`,
   and re-run `deploy_fallback.sh` so the backup matches.
7. **Home control** (optional). Run `server/mcp/setup.sh`, put secrets in
   `mcp.env`, and pair the Apple TV. See [server/mcp/README.md](../server/mcp/README.md)
   and [the TV skill](../ANTIGUA_SKILLS/living_room_tv/README.md).
8. **Music** (optional). Create `server/music/.env`, then
   `docker compose -f server/music/docker-compose.yml up -d`. See
   [the music skill](../ANTIGUA_SKILLS/music/README.md).
9. **Server.** Install `antigua-server.service`. `curl localhost:9393/health`
   shows the model and MCP status.
10. **Retention.** Install `server/antigua.logrotate` as
    `/etc/logrotate.d/antigua` (render it like a unit; includes a `maxsize 50M`
    safety ceiling and 7-day retention), plus
    `kitchen-mic/bridge/captures-prune.{service,timer}`.

## Kitchen mic (reSpeaker Lite)

1. Copy `kitchen-mic/esphome/secrets.yaml.example` to `secrets.yaml` and fill
   it in. Generate the API key with the command in that file.
2. Flash the device: `esphome run kitchen-mic/esphome/kitchen-mic.yaml` (USB
   the first time, OTA after that).
3. On the primary, set up the bridge:

   ```bash
   cd kitchen-mic/bridge
   python3 -m venv venv && venv/bin/pip install -r requirements.txt
   cp config.example.yaml config.yaml   # noise_psk = the api_encryption_key
   ```

   Set `continuous_external_trigger: true`, the MQTT broker (the satellite)
   and `wake_cue_url`.
4. Install `kitchen-mic/bridge/kitchen-bridge.service`. The bridge log shows
   `Listening for 'alexa'...` once it's connected.

**Rotating the Noise key** (if it ever leaks; done 2026-10-16). The device and
both bridges must change together, or the mic drops until they match:

1. Back up `secrets.yaml` and the bridge's `config.yaml`. Put a new key in
   `api_encryption_key` (`python3 -c 'import os,base64;print(base64.b64encode(os.urandom(32)).decode())'`).
2. `esphome compile`, then `esphome upload --device kitchen-mic.local`. OTA
   uses `ota_password`, not the API key, so it works across the change.
3. Put the same key in `noise_psk` in `kitchen-mic/bridge/config.yaml` and
   restart `kitchen-bridge`. Wait for `Connected to kitchen-mic`.
4. Update the backup's standby bridge too (re-run `deploy_fallback.sh`, which
   regenerates its config from this one).

If you back out before flashing, restore the old `secrets.yaml` *and*
`esphome compile` again. Otherwise the cached `firmware.bin` still carries
the unused key, and a later bare `esphome upload` would flash it.

More detail: [kitchen-mic/README.md](../kitchen-mic/README.md).

## Satellite (Raspberry Pi)

Needs PulseAudio (`paplay`), Mosquitto and, for AirPlay, shairport-sync using
its PulseAudio backend.

1. Clone the repo, then
   `python3 -m venv venv && venv/bin/pip install -r requirements-satellite.txt`.
2. Copy `config/satellite.yaml.example` to `config/satellite.yaml` and set
   `server.host` / `fallback_host` (the WireGuard addresses once the mesh is
   up).
3. Optional: put an alarm bell at `audio_in/alarm_clock.ogg`. Without one,
   alarms speak but don't ring.
4. If you aren't using a HiFiBerry DAC+, set `satellite.output_device` to
   your PulseAudio sink (`pactl list short sinks`).
5. Install the unit as the desktop user, so `paplay` reaches that user's
   PulseAudio:
   `server/scripts/render_unit.py antigua-satellite.service | sudo tee /etc/systemd/system/antigua-satellite.service`
   (`--user` picks a different user).

To update, pull the repo on the Pi and `sudo systemctl restart antigua-satellite`.

## Backup (optional)

Everything is pushed from the primary:

```bash
cp server/scripts/deploy.env.example server/scripts/deploy.env   # fill in
server/scripts/deploy_fallback.sh
```

This mirrors `antigua_core`, the fallback server, config, MCP venvs and the
standby bridge to `FALLBACK_DIR`, renders the units with that path, and
restarts them. Code ships from a git commit (`--ref <rev>`, default `HEAD`),
never the working tree, so uncommitted edits stay on the primary. Config,
secrets and data still come from the checkout. After a code-only change,
`deploy_fallback.sh --core-only` syncs `antigua_core` and the fallback
server, restarts `antigua-fallback` and checks that the backup's `/health`
reports the expected `code` hash. `health_alerts.py` raises a `drift` alert
when the two servers' hashes differ. On the primary, add a cron job that copies memories and lists every
5 minutes:

```cron
*/5 * * * * [ -e /etc/antigua/gpu_lent ] || rsync -az $ANTIGUA/data/memories.json $ANTIGUA/data/lists.json <backup>:<FALLBACK_DIR>/data/
```

The flag check keeps the copy from overwriting what the backup changed while
the primary's GPU is lent out (below).

Then point `tts.fallback_url` (on the primary) and `server.fallback_host` (on
the satellite) at the backup, using its wg0 address once the mesh is up.

**When the backup takes over.** The primary's `/health` answers 503 while
its Ollama doesn't (two failed probes, 5 s apart), not only when the process
is gone. The backup's watcher takes over after two missed checks, but only
if a witness (`fallback.witnesses`, default the MQTT broker on the Pi) still
answers. If none does, the backup lost the network itself and stays idle. While
the LLM is down, the primary answers `/pipeline` with 503 before saying anything,
and the kitchen bridge sends that turn to the backup. If the backup can't be
reached, it resends the turn to the primary with `X-No-Divert: 1`, and skills
still answer.

### Lending the primary's GPU

To free the primary's GPU for other work (self-hosted coding models), run
the whole of Antigua on the backup for a while. It's the normal failover,
started by hand; Ollama stays up on the primary for whatever else uses it.

```bash
sudo server/scripts/gpu_lend.sh status            # who answers, who has the mic, VRAM, display build
sudo server/scripts/gpu_lend.sh lend [--music]    # Antigua moves to the backup (and Music Assistant)
sudo server/scripts/gpu_lend.sh reclaim           # everything comes back, then a report on the lend
```

Before anything moves, `lend` checks that the backup is healthy and has its
`fallback.model`. `reclaim` waits until enough VRAM is free. It also brings
back household memory, music and the display, warns if the display builds
differ, and prints the spoken-turn stats for the lend. The table and commands
below are what the script does, for doing it by hand.

| Piece | During the lend | Why |
|---|---|---|
| `/etc/antigua/gpu_lent` (primary) | exists | `health_alerts.py` skips the TTS, server, whisper and voice-model checks, and the cron copy above skips, so the backup's memories and lists aren't overwritten |
| `antigua-server`, `antigua-whisper`, `antigua-tts`, `antigua-model-warmup` (primary) | stopped and disabled | frees the VRAM; disabled so a reboot can't take it back mid-lend |
| `40-gpu-lent.conf` drop-in on those four and `kitchen-bridge` (primary) | `ConditionPathExists=!/etc/antigua/gpu_lent` | nothing can start them while the flag exists, not even a dependency or a manual start; inert without the flag, so it can stay installed |
| The voice model in the primary's Ollama | unloaded (`keep_alive: 0`) | it's pinned, so stopping the server alone doesn't free it |
| `kitchen-bridge` (primary) | stopped and disabled | the backup's bridge owns the reSpeaker instead, so the primary can reboot without taking the mic |
| `kitchen-bridge-standby` (backup) | `standby_for_host: ''` | it no longer hands the mic back while the primary is up; `deploy_fallback.sh` renders it so while the flag exists |
| `antigua-fallback` (backup) | active | the watcher takes over after `PRIMARY_DOWN_AFTER` missed `/health` checks, loads its model whole on the GPU (the Modelfile pins `num_gpu`), and renders the waiting-cue clips |
| `pineda-web`, `pineda-standby-sync` (primary, if the display runs there) | stopped, same drop-in | the kiosk fails over to the standby pineda-web; anything saved there is pulled back at the end |
| Music Assistant (optional) | moved to the backup | music and ducking stay on the box that's speaking; `music.url` in both `server.yaml` files follows it |

Lend, on the primary:

```bash
sudo touch /etc/antigua/gpu_lent
sudo systemctl disable antigua-model-warmup antigua-server antigua-whisper antigua-tts
sudo systemctl stop antigua-server antigua-whisper antigua-tts
curl -s localhost:11434/api/generate -d '{"model":"<voice model>","keep_alive":0}'
sudo systemctl disable --now kitchen-bridge
server/scripts/deploy_fallback.sh   # re-renders the backup's bridge to own the mic, restarts it
```

Take it back, on the primary, once the coding models are out of VRAM:

```bash
sudo rm /etc/antigua/gpu_lent       # first: the drop-ins refuse to start anything while it exists
sudo systemctl enable --now antigua-tts antigua-whisper antigua-model-warmup antigua-server
# wait for "Handed back to the primary" (or nothing to hand back) in the backup's log
server/scripts/deploy_fallback.sh   # the backup's bridge back to standby: it lets go of the mic
sudo systemctl enable --now kitchen-bridge
```

The backup hands back timers, memories and lists through `/handoff` when
`/health` answers again, then stands down. It hands back what it holds in
memory, so a cron copy landing between removing the flag and the hand-back
does no harm. Household memory needs no hand-back: the backup opens it
read-only, so it can't learn anything new there.

Then bring back the rest, in this order:

1. If Music Assistant moved, run `docker compose down` on the backup, copy its
   data dir back, start the primary's container, and set `music.url` back
   before `antigua-server` starts. That saves a restart.
2. Run `systemctl enable pineda-web`, then `systemctl start pineda-standby-sync`.
   It pulls anything saved on the standby and restarts pineda-web. The
   kiosk fails back after 3 healthy checks.
3. Display deploys made during the lend landed on the standby only. Compare
   the `assets/index-*.js` names that `curl -s <host>:8090/` returns on both
   boxes. If they differ, install the standby's build on the primary.
4. Optional: remove the `40-gpu-lent.conf` drop-ins. Keep the cron's flag
   guard; it's harmless.

With nothing to hand back, the backup's log has only "Standing down
(primary healthy)", with no "Handed back" line.

**What the lend costs (first lend, 6 days in 2026-10).** The backup ran with
no crashes, but replies were noticeably slower. These are median first-audio
times for spoken turns:

| Turn type | On the backup | On the primary |
|---|---|---|
| Chat | 4.45 s (p90 6.9 s) | 1.24 s |
| Skills | 2.54 s | 0.69 s |

The gap comes mostly from two things. Speech-to-text took 1.8 s with small.en
on the CPU, against 0.3 s for large-v3-turbo on the GPU. The 4B also ran at
24 tok/s on the backup's 4 GB GPU, against 72 tok/s on the primary.

Ollama stays up during a lend, so any other local client can evict the voice
model, which is pinned. Point coding tools at cloud models once the GPU is
back with Antigua.

## Network

LocalSend delivery (`ANTIGUA_SKILLS/localsend/README.md`) needs the primary
and the backup on the phone's LAN. Discovery is UDP multicast
224.0.0.167:53317 and the transfer is a TCP request out to the phone.
`antigua-guard` filters only Antigua's own TCP ports, so neither is blocked.

Once all three boxes work over the LAN, move Antigua's traffic onto the
WireGuard mesh:

```bash
cp network/hosts.conf.example network/hosts.conf   # fill in
GUARD_MODE=observe network/wg-mesh.sh             # log LAN hits first
network/wg-mesh.sh                                # then enforce
```

Then switch the configs to the `wg0` addresses. See
[network/README.md](../network/README.md).

## Releasing

The services run from the repository's main checkout, on a branch named
`live`. The git-ignored state lives there too: config, data, models, voice
caches and the venvs. Day-to-day work happens in a second worktree on
`development`, so a half-finished edit never goes live with a restart:

```bash
git worktree add ../Antigua-dev development   # once
```

A tested commit goes live with `server/scripts/release.sh`. It fast-forwards
`live`, tags the release (`release-YYYYMMDD-HHMMSS`), restarts what changed
(`antigua-server`, plus `kitchen-bridge` or `antigua-tts` when their code
changed) and waits for `/health`. It refuses to run when the live checkout
has local edits, and the pre-commit hook refuses commits on `live`.

| Task | Command |
|---|---|
| Release `development` | `server/scripts/release.sh` (or `release.sh <ref>`) |
| Undo the last release | `server/scripts/release.sh --rollback` |
| What is live | `server/scripts/release.sh --status` |
| Routing check before a release | `server/scripts/route_snapshot.py`: routes every request in the server logs through `classify()` only (nothing runs) and fails if one now routes differently. `--record` takes a new snapshot; it stays in `data/` because it is household speech |

The backup box still updates from the live checkout with
`deploy_fallback.sh`, as below.

## Operating it

| Task | Command |
|---|---|
| Logs | `tail -f logs/server.log`, `logs/kitchen-bridge.log`, `logs/tts_server.log`, `logs/whisper_server.log`; on the Pi, `journalctl -fu antigua-satellite` |
| Check log sizes & disk | `ls -lh logs/*.log && df -h / /tmp` |
| Force log rotation | `sudo logrotate -f /etc/logrotate.d/antigua` |
| Put a code change live | `server/scripts/release.sh` (see [Releasing](#releasing)) |
| Ask without speaking | `curl -X POST localhost:9393/pipeline_text -d '{"text":"tell me a fun fact"}'` (the full turn, skills included; silent unless `"quiet": false`) |
| Run a full turn out loud | `curl -X POST localhost:9393/pipeline_text -d '{"text":"what is 12 times 13","quiet":false}'` (skills included; the reply plays on the speakers) |
| Turn timing | `server/scripts/turn_stats.py logs/server.log logs/server.log.1` — median/p90 first audio and total per chat/skills (`--by-route` per route), stage medians, waiting-cue rate; pipe the backup's log in with `-`. On the backup the TURN lines also carry `prompt_s`, `gen_tps`, `host` and `load` |
| Run the tests | `for t in tests/test_*.py; do venv/bin/python $t || echo "FAIL $t"; done` |
| Lint | `ruff check .`, then `server/scripts/lint_ratchet.py`: the target standard (`ruff-target.toml`), where `lint-baseline.json` holds each file's remaining findings and may only go down (`--update` after fixing some) |
| Inline suppressions | `server/scripts/suppressions.py`: every `# noqa` / `# type: ignore` per file against `suppressions-baseline.json`, which may only go down (`--update` after removing some); in CI and the pre-commit hook |
| Types | `mypy` from the repository root (with `types-requests`): `--strict` on the modules listed under `[tool.mypy]` in `pyproject.toml`; new or rewritten modules join the list |
| Alerts | `server/scripts/health_alerts.py` from cron every 5 min: TTS fallback use, disk space. It sends through a `hermes send` command; swap in your own notifier |
| Security drift | `server/scripts/security_check.py` from cron Mondays 9:00, same notifier, quiet unless something changed: pip-audit on every venv, Ollama/Music Assistant behind a minor release, SearXNG pin over 60 days old, a public tunnel hostname added or pointed at the dashboard, a guard not loaded, a new LAN listener on the primary, red CI on `main`. `--dry-run` prints without sending. State: `data/security_check_state.json` (delete it to re-baseline) |
