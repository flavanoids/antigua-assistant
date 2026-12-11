# Install

`./install.sh` sets up one box at a time on Debian 12/13, Ubuntu 24.04 or
newer, and Raspberry Pi OS. It shows its plan before it changes anything, logs
every command to `/tmp/antigua-install.*.log`, and can be run again: steps
that are done are skipped. Other distributions: follow
[deployment.md](deployment.md) by hand.

```bash
./install.sh              # asks what this box is
./install.sh --help       # every option
./install.sh -n server    # dry run: print the commands, change nothing
```

## Pick a layout

**One room.** One computer is the brain and the speaker: plug a speaker into
it, put the microphone across the room. Simplest, and plenty for a kitchen or
an office.

```bash
./install.sh server --single-room
```

**Whole house.** The brain sits in a closet; each room gets a Raspberry Pi
with a speaker. The boxes talk over a small WireGuard mesh
([network/README.md](../network/README.md)), so nothing else on your network
can reach Antigua's ports.

```bash
./install.sh server --whole-house        # on the brain
./install.sh satellite --server 10.77.0.1   # on each Pi
network/wg-mesh.sh                       # on the brain, once the Pis are set up
```

An optional backup box can answer when the brain is down or busy
([deployment.md](deployment.md#backup-optional)).

## What it asks

| Question | Default | Notes |
|---|---|---|
| Voice | ZONOS3 with a GPU, Kokoro without | ZONOS3 sounds more natural; it builds from source (Rust, CMake, a few minutes) and needs ~0.7 GB of VRAM beside the model. Kokoro is light and stays installed as the backup voice either way. |
| Speech recognition | whisper.cpp on the GPU, if there is one | About 0.3 s a request on the GPU, 0.7 s with faster-whisper on the CPU. |
| Web search | on | Runs SearXNG in Docker, bound to localhost. Without it, news, scores and general facts are thinner. |
| Model | `qwen3.5:4b` | Any small instruct model Ollama serves. See [performance.md](performance.md#choosing-a-model). |
| Town | (none) | Looked up with Open-Meteo's free geocoder; sets the weather point and local search. |
| Names | (none) | Who lives there, so "remember that Sam is allergic to peanuts" knows who Sam is. |

Every question has a flag (`--tts`, `--stt`, `--search`, `--model`, `--city`,
`--names`), and `--yes` takes the defaults for the rest.

## What it installs

- System packages from apt: Python, espeak-ng, ffmpeg, and build tools when
  something needs compiling. Ollama comes from ollama.com's own script (it
  asks first).
- Two Python venvs in the clone: `venv` for the server and `venv-tts` (Python
  3.12, fetched by uv when needed) for the voice.
- `server/config/server.yaml`, written from the example with your answers
  (mode 600). Edit it any time; [configuration.md](configuration.md) covers
  the settings that matter.
- Models: the Ollama model, Kokoro's files in `models/`, and, if picked,
  ZONOS3-Mini in `../zonos3` and whisper.cpp in `../whisper.cpp`.
- systemd services, each with a sandboxing drop-in
  ([security.md](security.md)): `antigua-server`, `antigua-tts`,
  `antigua-model-warmup`, plus `antigua-zonos`, `antigua-whisper`,
  `antigua-satellite` and `kitchen-bridge` when they apply.

## After

```bash
./install.sh doctor                      # checks every piece, says what to fix
server/scripts/ask.py "what time is it"  # a typed turn
tail -f logs/server.log
```

To update: `git pull`, then `sudo systemctl restart antigua-server
antigua-tts`. If `server/requirements*.txt` changed, run `./install.sh server`
again first.

To switch voices later: `sudo server/scripts/tts_engine.sh kokoro` (or
`zonos`).

## Removing it

```bash
sudo systemctl disable --now antigua-server antigua-tts antigua-zonos \
  antigua-whisper antigua-model-warmup antigua-satellite kitchen-bridge
sudo rm -r /etc/systemd/system/antigua-* /etc/systemd/system/kitchen-bridge.service
sudo systemctl daemon-reload
```

Then delete the clone (and `../zonos3`, `../whisper.cpp`). `data/` holds
memories, lists and timers; keep it if you might come back. Ollama has its own
uninstall steps on ollama.com.
