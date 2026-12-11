#!/usr/bin/env bash
# Antigua installer, for Debian 12/13, Ubuntu 24.04+ and Raspberry Pi OS.
#
#   ./install.sh                   ask what this box is, then set it up
#   ./install.sh server [options]  the brain: model, speech, voice, search
#   ./install.sh satellite --server ADDRESS   a speaker (Raspberry Pi)
#   ./install.sh doctor            check what's running and what to fix
#
# Run it from the clone, as a user with sudo. It shows the plan before it
# changes anything, and it's safe to run again: finished steps are skipped.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="$(mktemp /tmp/antigua-install.XXXXXX.log)"
DRY_RUN=0 YES=0
ROLE="" ROOM="" BROKER="" TTS="" STT="" SEARCH="" MODEL="" CITY="" NAMES="" SERVER="" MIC_HOST="" MIC_KEY=""
ZONOS_DIR="${ZONOS_DIR:-$(dirname "$ROOT")/zonos3}"
WHISPER_DIR="${WHISPER_DIR:-$(dirname "$ROOT")/whisper.cpp}"
KOKORO_URL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"

# ── output ───────────────────────────────────────────────────────────────────
if [ -t 1 ]; then B=$'\e[1m' D=$'\e[2m' G=$'\e[32m' Y=$'\e[33m' R=$'\e[31m' N=$'\e[0m'; else B='' D='' G='' Y='' R='' N=''; fi
say()   { printf '%s\n' "$*"; }
title() { printf '\n%s%s%s\n' "$B" "$*" "$N"; }
ok()    { printf '  %s✓%s %s\n' "$G" "$N" "$*"; }
warn()  { printf '  %s!%s %s\n' "$Y" "$N" "$*"; }
die()   { printf '%s✗ %s%s\n' "$R" "$*" "$N" >&2; printf '  Log: %s\n' "$LOG" >&2; exit 1; }
have()  { command -v "$1" >/dev/null 2>&1; }

# run "what it does" cmd...: logged, or only printed with --dry-run.
run() {
  local what="$1"; shift
  if [ "$DRY_RUN" -eq 1 ]; then printf '  %s+ %s%s\n' "$D" "$*" "$N"; return 0; fi
  printf '  … %s' "$what"
  if "$@" >>"$LOG" 2>&1; then printf '\r  %s✓%s %s\n' "$G" "$N" "$what"
  else printf '\r  %s✗%s %s\n' "$R" "$N" "$what"; tail -15 "$LOG" >&2; die "$what failed"; fi
}

ask() {   # ask VAR "question" default
  local __v="$1" q="$2" def="${3:-}" a
  if [ -n "${!__v}" ]; then return; fi
  if [ "$YES" -eq 1 ] || [ ! -t 0 ]; then printf -v "$__v" '%s' "$def"; return; fi
  read -r -p "  $q${def:+ [$def]}: " a || true
  printf -v "$__v" '%s' "${a:-$def}"
}

ask_yn() {   # ask_yn "question" y|n
  local a
  if [ "$YES" -eq 1 ] || [ ! -t 0 ]; then [ "$2" = y ]; return; fi
  read -r -p "  $1 [$( [ "$2" = y ] && echo Y/n || echo y/N )] " a || true
  a="${a:-$2}"; [[ "$a" =~ ^[Yy] ]]
}

choose() {   # choose VAR "question" "value|description" ...
  local __v="$1" q="$2"; shift 2
  if [ -n "${!__v}" ]; then return; fi
  local i=1 o pick
  if [ "$YES" -eq 1 ] || [ ! -t 0 ]; then printf -v "$__v" '%s' "${1%%|*}"; return; fi
  say "  $q"
  for o in "$@"; do printf '    %d) %s%s%s  %s\n' "$i" "$B" "${o%%|*}" "$N" "${o#*|}"; i=$((i + 1)); done
  read -r -p "  Choose [1]: " pick || true
  pick="${pick:-1}"
  [[ "$pick" =~ ^[0-9]+$ ]] && [ "$pick" -ge 1 ] && [ "$pick" -le $# ] || die "No such choice: $pick"
  o="${!pick}"; printf -v "$__v" '%s' "${o%%|*}"
}

# ── this machine ─────────────────────────────────────────────────────────────
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"
has_systemd() { [ -d /run/systemd/system ]; }
gpu_kind() {
  if have nvidia-smi && nvidia-smi -L >/dev/null 2>&1; then echo nvidia
  elif ls /dev/dri/renderD* >/dev/null 2>&1; then echo vulkan
  else echo none; fi
}

preflight() {
  have apt-get || die "This installer knows apt (Debian, Ubuntu, Raspberry Pi OS). Elsewhere, follow docs/install.md by hand."
  [ -f "$ROOT/server/config/server.example.yaml" ] || die "Run it from the Antigua clone: ./install.sh"
  if [ -n "$SUDO" ] && [ "$DRY_RUN" -eq 0 ]; then
    have sudo || die "Needs sudo (or run as root)."
    sudo -v || die "Needs sudo."
  fi
}

apt_install() {
  local missing=() p
  for p in "$@"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
  [ ${#missing[@]} -eq 0 ] && { ok "System packages already here"; return; }
  run "apt-get update" $SUDO apt-get update -qq
  run "Install ${missing[*]}" $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${missing[@]}"
}

venv() {   # venv DIR requirements...
  local dir="$1"; shift
  [ -x "$dir/bin/python" ] || run "Python venv ${dir#"$ROOT"/}" python3 -m venv "$dir"
  local args=() r; for r in "$@"; do args+=(-r "$r"); done
  run "Python packages for ${dir#"$ROOT"/}" "$dir/bin/pip" install -q --upgrade pip "${args[@]}"
}

# render_unit SRC DEST: fill the placeholders, install it as root.
install_unit() {
  local src="$1" dest="$2" tmp
  if [ "$DRY_RUN" -eq 1 ]; then printf '  %s+ render %s > %s%s\n' "$D" "$src" "$dest" "$N"; return; fi
  tmp="$(mktemp)"
  "$ROOT/venv/bin/python" "$ROOT/server/scripts/render_unit.py" \
    --zonos-dir "$ZONOS_DIR" --whisper-dir "$WHISPER_DIR" "$ROOT/$src" >"$tmp"
  $SUDO install -D -m 644 "$tmp" "$dest"; rm -f "$tmp"
  ok "Unit $(basename "$dest")"
}

enable_units() {
  if ! has_systemd; then warn "No systemd here (a container?): units written, not started"; return; fi
  run "systemctl daemon-reload" $SUDO systemctl daemon-reload
  run "Start $*" $SUDO systemctl enable --now "$@"
}

# ── server ───────────────────────────────────────────────────────────────────
server_questions() {
  title "A few questions"
  choose ROOM "How will you use it?" \
    "single|one room: this computer is the brain and the speaker" \
    "house|whole house: this is the brain; speakers are Raspberry Pis"
  local gpu; gpu="$(gpu_kind)"
  local zonos="zonos|ZONOS3: natural, expressive (builds from source, ~1 GB, best with a GPU)"
  local kokoro="kokoro|Kokoro: lighter, quick on any CPU"
  if [ "$gpu" = none ]; then choose TTS "Antigua's voice? (no GPU found)" "$kokoro" "$zonos"
  else choose TTS "Antigua's voice?" "$zonos" "$kokoro"; fi
  if [ "$gpu" = none ]; then STT="${STT:-cpu}"; else
    choose STT "Speech recognition?" \
      "gpu|whisper.cpp on the $gpu GPU (~0.3 s a request; builds from source)" \
      "cpu|faster-whisper on the CPU (~0.7 s; nothing to build)"
  fi
  choose SEARCH "Web search for news, scores and facts? (runs SearXNG in Docker)" \
    "on|yes" "off|no"
  if [ "$ROOM" = house ]; then
    say "  Speakers reach the brain over a WireGuard mesh (network/README.md):"
    say "  this box is 10.77.0.1, the first speaker 10.77.0.2."
    ask BROKER "The first speaker's address (its MQTT broker)" "10.77.0.2"
  fi
  ask MODEL "Ollama model" "qwen3.5:4b"
  ask CITY "Your town, for weather and local search (e.g. Austin, Texas)" ""
  ask NAMES "First names of the people at home, comma-separated" ""
}

server_plan() {
  title "Plan"
  say "  • system packages: Python, espeak-ng, ffmpeg$( [ "$ROOM" = single ] && echo ", Mosquitto, PulseAudio tools" )"
  say "  • Python venvs in $ROOT (venv, venv-tts)"
  say "  • server/config/server.yaml for ${CITY:-the example town (New York)}"
  if have ollama; then say "  • Ollama is here; pull $MODEL"; else say "  • install Ollama (ollama.com's script), pull $MODEL"; fi
  say "  • voice: Kokoro model files$( [ "$TTS" = zonos ] && echo ", then ZONOS3-Mini built in $ZONOS_DIR" )"
  [ "$STT" = gpu ] && say "  • whisper.cpp built in $WHISPER_DIR (large-v3-turbo, ~0.9 GB)"
  [ "$SEARCH" = on ] && say "  • SearXNG in Docker on 127.0.0.1:8080"
  say "  • systemd services: antigua-server, antigua-tts$( [ "$TTS" = zonos ] && echo ", antigua-zonos" )$( [ "$STT" = gpu ] && echo ", antigua-whisper" )$( [ "$ROOM" = single ] && echo ", antigua-satellite" )"
  ask_yn "Go ahead?" y || die "Cancelled; nothing changed."
}

install_ollama() {
  title "Language model"
  if ! have ollama; then
    say "  Ollama's own installer: https://ollama.com/install.sh"
    ask_yn "Run it?" y || die "Install Ollama yourself, then run this again."
    run "Install Ollama" sh -c 'curl -fsSL https://ollama.com/install.sh | sh'
  else ok "Ollama $(ollama --version 2>/dev/null | awk '{print $NF}')"; fi
  if [ "$DRY_RUN" -eq 0 ]; then
    local i; for i in $(seq 1 30); do curl -sf localhost:11434/api/tags >/dev/null && break; sleep 1; done
  fi
  run "Pull $MODEL (a few GB the first time)" ollama pull "$MODEL"
}

install_voice() {
  title "Voice"
  mkdir -p "$ROOT/models"
  local f; for f in kokoro-v1.0.onnx voices-v1.0.bin; do
    if [ -s "$ROOT/models/$f" ]; then ok "models/$f"
    else run "Download $f" curl -fsSL -o "$ROOT/models/$f" "$KOKORO_URL/$f"; fi
  done
  [ "$TTS" = zonos ] || return 0
  if [ ! -d "$ZONOS_DIR/.git" ]; then
    run "Clone ZONOS3-Mini" git clone -q https://github.com/Zyphra/ZONOS3-Mini "$ZONOS_DIR"
  fi
  run "ZONOS submodules" git -C "$ZONOS_DIR" submodule update -q --init servers/ggml/ggml third_party/zyphra-textnorm
  rust_toolchain
  local flags=(-DCMAKE_BUILD_TYPE=Release)
  case "$(gpu_kind)" in nvidia) flags+=(-DGGML_CUDA=ON) ;; vulkan) flags+=(-DGGML_VULKAN=ON) ;; esac
  run "Configure ZONOS (${flags[*]:1})" cmake -S "$ZONOS_DIR/servers/ggml" -B "$ZONOS_DIR/servers/ggml/build" "${flags[@]}"
  run "Build ZONOS (several minutes)" cmake --build "$ZONOS_DIR/servers/ggml/build" -j "$(nproc)"
  run "Download ZONOS models (~1 GB)" "$ROOT/venv/bin/hf" download Zyphra/ZONOS3-Mini \
    gguf/backbone-ptq.gguf gguf/zac-keep2.gguf gguf/spk-encoder.gguf gguf/steer.gguf \
    --local-dir "$ZONOS_DIR/servers/ggml"
  run "Download ZONOS stock voices" "$ROOT/venv/bin/hf" download Zyphra/ZONOS3-Mini \
    --include 'gguf/voices/*' --local-dir "$ZONOS_DIR/servers/ggml"
}

# ZONOS's text normaliser is Rust and needs rustc 1.88+; distro Rust is often
# older, so take rustup's minimal toolchain (in ~/.cargo) when it is.
rust_toolchain() {
  [ -d "$HOME/.cargo/bin" ] && export PATH="$HOME/.cargo/bin:$PATH"
  local v; v="$(rustc --version 2>/dev/null | awk '{print $2}' || true)"
  if [ -n "$v" ] && [ "$(printf '%s\n1.88.0\n' "$v" | sort -V | head -1)" = 1.88.0 ]; then ok "Rust $v"; return; fi
  run "Rust toolchain (rustup, minimal)" sh -c 'curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path'
  export PATH="$HOME/.cargo/bin:$PATH"
}

install_whisper() {
  [ "$STT" = gpu ] || return 0
  title "Speech recognition"
  [ -d "$WHISPER_DIR/.git" ] || run "Clone whisper.cpp" git clone -q --depth 1 https://github.com/ggml-org/whisper.cpp "$WHISPER_DIR"
  local flag=-DGGML_VULKAN=ON; [ "$(gpu_kind)" = nvidia ] && flag=-DGGML_CUDA=ON
  run "Configure whisper.cpp ($flag)" cmake -S "$WHISPER_DIR" -B "$WHISPER_DIR/build" "$flag" -DCMAKE_BUILD_TYPE=Release
  run "Build whisper.cpp" cmake --build "$WHISPER_DIR/build" -j "$(nproc)" --target whisper-server
  [ -s "$WHISPER_DIR/models/ggml-large-v3-turbo-q8_0.bin" ] \
    || run "Download large-v3-turbo" bash "$WHISPER_DIR/models/download-ggml-model.sh" large-v3-turbo-q8_0
}

install_search() {
  [ "$SEARCH" = on ] || return 0
  title "Web search"
  have docker || die "Search needs Docker: https://docs.docker.com/engine/install/ (or rerun with --search off)"
  local s="$ROOT/searxng/searxng/settings.yml"
  if [ ! -f "$s" ]; then
    run "SearXNG settings" sh -c "sed 's/CHANGE_ME/$(openssl rand -hex 32)/' '$s.example' > '$s'"
  fi
  run "Start SearXNG" $SUDO docker compose -f "$ROOT/searxng/docker-compose.yml" up -d
}

install_server() {
  preflight
  server_questions
  server_plan
  title "Packages"
  local pkgs=(python3-venv python3-dev git curl ca-certificates openssl espeak-ng ffmpeg build-essential)
  [ "$ROOM" = single ] && pkgs+=(mosquitto pulseaudio-utils)
  [ "$TTS" = zonos ] || [ "$STT" = gpu ] && pkgs+=(cmake)
  { [ "$TTS" = zonos ] || [ "$STT" = gpu ]; } && [ "$(gpu_kind)" = vulkan ] && pkgs+=(libvulkan-dev glslc)
  apt_install "${pkgs[@]}"
  venv "$ROOT/venv" "$ROOT/server/requirements.txt"
  [ "$TTS" = zonos ] && run "Hugging Face downloader" "$ROOT/venv/bin/pip" install -q huggingface_hub
  # Kokoro's own English pronunciation (misaki) and ZONOS's take check need
  # Python 3.12 (misaki has no 3.13 build): uv fetches one when the system's differs.
  [ -x "$ROOT/venv/bin/uv" ] || run "uv" "$ROOT/venv/bin/pip" install -q uv
  [ -x "$ROOT/venv-tts/bin/python" ] || run "Python 3.12 venv venv-tts" "$ROOT/venv/bin/uv" venv -q -p 3.12 "$ROOT/venv-tts"
  run "Python packages for venv-tts" env VIRTUAL_ENV="$ROOT/venv-tts" "$ROOT/venv/bin/uv" pip install -q \
    -r "$ROOT/server/requirements-tts-g2p.txt"

  title "Config"
  local cfg=(--model "$MODEL" --broker "${BROKER:-localhost}" --search "$SEARCH")
  [ -n "$CITY" ] && cfg+=(--city "$CITY")
  [ -n "$NAMES" ] && cfg+=(--names "$NAMES")
  [ "$(gpu_kind)" = none ] && cfg+=(--cpu-llm)
  run "server/config/server.yaml" "$ROOT/venv/bin/python" "$ROOT/server/scripts/setup_config.py" "${cfg[@]}"
  local p="$ROOT/server/config/system_prompt.txt"
  [ -f "$p" ] || run "system_prompt.txt" cp "$ROOT/server/config/system_prompt.example.txt" "$p"
  mkdir -p "$ROOT/logs" "$ROOT/data"; chmod 700 "$ROOT/logs" "$ROOT/data"

  install_ollama
  install_voice
  install_whisper
  install_search

  title "Services"
  local units=(antigua-server antigua-tts)
  install_unit server/antigua-server.service /etc/systemd/system/antigua-server.service
  install_unit server/antigua-tts.service /etc/systemd/system/antigua-tts.service
  install_unit server/antigua-model-warmup.service /etc/systemd/system/antigua-model-warmup.service
  units+=(antigua-model-warmup)
  if [ "$TTS" = zonos ]; then
    install_unit server/antigua-zonos.service /etc/systemd/system/antigua-zonos.service
    if [ "$(gpu_kind)" = none ] && [ "$DRY_RUN" -eq 0 ]; then
      $SUDO sed -i 's/ --gpu / --cpu /; s/--batch 2/--batch 1/' /etc/systemd/system/antigua-zonos.service
      warn "ZONOS on the CPU: replies start a second or two later than on a GPU"
    fi
    install_unit server/config/50-zonos.conf.example /etc/systemd/system/antigua-tts.service.d/50-zonos.conf
    units+=(antigua-zonos)
  fi
  if [ "$STT" = gpu ]; then
    install_unit server/antigua-whisper.service /etc/systemd/system/antigua-whisper.service
    units+=(antigua-whisper)
  fi
  local u; for u in "${units[@]}"; do
    [ "$DRY_RUN" -eq 1 ] || $SUDO install -D -m 644 "$ROOT/server/30-hardening.conf" "/etc/systemd/system/$u.service.d/30-hardening.conf"
  done
  install_unit server/35-server-hardening.conf /etc/systemd/system/antigua-server.service.d/35-server-hardening.conf
  enable_units "${units[@]}"

  if [ "$ROOM" = single ]; then SERVER=127.0.0.1; install_satellite_here; fi
  setup_mic
  finish server
}

# ── microphone (ESPHome voice device) ────────────────────────────────────────
setup_mic() {
  title "Microphone"
  local c="$ROOT/kitchen-mic/bridge/config.yaml"
  if [ -f "$c" ]; then ok "kitchen-mic/bridge/config.yaml already set up"; return; fi
  say "  Antigua listens through an ESPHome voice device (a reSpeaker Lite or similar),"
  say "  flashed from kitchen-mic/esphome. Skip this until you have one; you can type"
  say "  to it meanwhile: server/scripts/ask.py"
  ask MIC_HOST "Device address (blank to skip)" ""
  [ -n "$MIC_HOST" ] || { warn "No microphone yet: run ./install.sh mic when it's flashed"; return; }
  ask MIC_KEY "Its api_encryption_key (from kitchen-mic/esphome/secrets.yaml)" ""
  venv "$ROOT/kitchen-mic/bridge/venv" "$ROOT/kitchen-mic/bridge/requirements.txt"
  if [ "$DRY_RUN" -eq 0 ]; then
    sed -e "s|host: \"kitchen-mic.local\"|host: \"$MIC_HOST\"|" \
        -e "s|PASTE_api_encryption_key_FROM_secrets.yaml|$MIC_KEY|" \
        -e "s|broker: \"10.77.0.2\"|broker: \"${BROKER:-localhost}\"|" \
        -e "s|http://10.77.0.1:9393|http://127.0.0.1:9393|" \
        -e "s|^fallback_server_url:.*|fallback_server_url: \"\"|" \
        -e "s|^continuous_external_trigger: false|continuous_external_trigger: true|" \
        "$ROOT/kitchen-mic/bridge/config.example.yaml" >"$c"
    chmod 600 "$c"
  fi
  install_unit kitchen-mic/bridge/kitchen-bridge.service /etc/systemd/system/kitchen-bridge.service
  enable_units kitchen-bridge
}

# ── satellite (speaker) ──────────────────────────────────────────────────────
install_satellite_here() {
  title "Speaker"
  apt_install python3-venv mosquitto pulseaudio-utils
  venv "$ROOT/venv" "$ROOT/requirements-satellite.txt"
  local c="$ROOT/config/satellite.yaml"
  if [ ! -f "$c" ]; then
    if [ "$DRY_RUN" -eq 0 ]; then
      # @DEFAULT_SINK@: whatever speaker the desktop uses (pactl list short sinks to pick one).
      sed -e "s|host: \"10.77.0.1\".*|host: \"$SERVER\"|" -e "s|fallback_host: \"10.77.0.3\".*|fallback_host: \"\"|" \
          -e "s|  # output_device: .*|  output_device: \"@DEFAULT_SINK@\"|" \
        "$ROOT/config/satellite.yaml.example" >"$c"
      chmod 600 "$c"
    fi
    ok "config/satellite.yaml (server $SERVER)"
  fi
  local user="${SUDO_USER:-$(id -un)}"
  if [ "$DRY_RUN" -eq 1 ]; then printf '  %s+ render antigua-satellite.service for %s%s\n' "$D" "$user" "$N"
  else
    local tmp; tmp="$(mktemp)"
    "$ROOT/venv/bin/python" "$ROOT/server/scripts/render_unit.py" --user "$user" "$ROOT/antigua-satellite.service" >"$tmp"
    $SUDO install -D -m 644 "$tmp" /etc/systemd/system/antigua-satellite.service; rm -f "$tmp"
    ok "Unit antigua-satellite.service (plays as $user)"
  fi
  if [ "$SERVER" != 127.0.0.1 ] && [ ! -f /etc/mosquitto/conf.d/antigua.conf ]; then
    # The brain connects to this broker. No passwords: network/wg-mesh.sh's
    # guard keeps everything but the mesh and this box's own accounts out.
    run "Mosquitto listens for the server" $SUDO sh -c \
      'printf "listener 1883 0.0.0.0\nallow_anonymous true\n" > /etc/mosquitto/conf.d/antigua.conf'
    warn "MQTT is open to the LAN until you run network/wg-mesh.sh from the server"
  fi
  enable_units mosquitto antigua-satellite
}

install_satellite() {
  preflight
  title "Speaker setup"
  ask SERVER "The server's address (10.77.0.1 once the WireGuard mesh is up)" "10.77.0.1"
  [ -n "$SERVER" ] || die "Needs the server's address: ./install.sh satellite --server 192.168.1.10"
  title "Plan"
  say "  • Mosquitto, PulseAudio tools and a Python venv here"
  say "  • config/satellite.yaml pointing at $SERVER:9393"
  say "  • the antigua-satellite service, playing through your user's audio"
  ask_yn "Go ahead?" y || die "Cancelled; nothing changed."
  install_satellite_here
  finish satellite
}

# ── the end ──────────────────────────────────────────────────────────────────
finish() {
  title "Done"
  if [ "$1" = server ]; then
    say "  Try it:   $ROOT/server/scripts/ask.py \"what's the weather tomorrow\""
    say "  Check:    ./install.sh doctor"
    say "  Logs:     tail -f $ROOT/logs/server.log"
    say "  Settings: $ROOT/server/config/server.yaml (docs/configuration.md)"
  else
    say "  Check:    ./install.sh doctor --satellite"
    say "  Logs:     journalctl -u antigua-satellite -f"
  fi
  say "  Install log: $LOG"
}

doctor() {
  local py="$ROOT/venv/bin/python"; [ -x "$py" ] || py=python3
  exec "$py" "$ROOT/server/scripts/doctor.py" "$@"
}

usage() {
  sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'
Options (asked when left out):
  --single-room | --whole-house   this box is also the speaker, or speakers are Pis
  --tts zonos|kokoro              voice (default zonos)
  --stt gpu|cpu                   speech recognition (default gpu when there is one)
  --search on|off                 SearXNG web search in Docker (default on)
  --model NAME                    Ollama model (default qwen3.5:4b)
  --city "Town, State"            for weather and local search
  --names "Sam,Ana"               the household
  --server ADDRESS                satellite: the Antigua server
  --mic HOST --mic-key KEY        the ESPHome microphone
  -y, --yes                       take the defaults, ask nothing
  -n, --dry-run                   show what would run, change nothing
EOF
}

main() {
  local args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      server|satellite|doctor|mic) ROLE="$1" ;;
      --single-room) ROOM=single ;;
      --whole-house) ROOM=house ;;
      --tts) TTS="$2"; shift ;;
      --stt) STT="$2"; shift ;;
      --search) SEARCH="$2"; shift ;;
      --model) MODEL="$2"; shift ;;
      --city) CITY="$2"; shift ;;
      --names) NAMES="$2"; shift ;;
      --server) SERVER="$2"; shift ;;
      --mic) MIC_HOST="$2"; shift ;;
      --mic-key) MIC_KEY="$2"; shift ;;
      -y|--yes) YES=1 ;;
      -n|--dry-run) DRY_RUN=1 ;;
      -h|--help) usage; exit 0 ;;
      --satellite) args+=("$1") ;;
      *) die "Unknown option $1 (see ./install.sh --help)" ;;
    esac
    shift
  done
  case "$TTS" in ""|zonos|kokoro) ;; *) die "--tts is zonos or kokoro" ;; esac
  case "$STT" in ""|gpu|cpu) ;; *) die "--stt is gpu or cpu" ;; esac
  case "$SEARCH" in ""|on|off) ;; *) die "--search is on or off" ;; esac
  if [ -z "$ROLE" ]; then
    title "Antigua setup"
    choose ROLE "What is this computer?" \
      "server|the brain (a desktop or mini PC, ideally with a GPU)" \
      "satellite|a speaker (a Raspberry Pi in another room)" \
      "doctor|already set up: check it"
  fi
  case "$ROLE" in
    server) install_server ;;
    satellite) install_satellite ;;
    mic) preflight; setup_mic ;;
    doctor) doctor "${args[@]}" ;;
  esac
}

main "$@"
