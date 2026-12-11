<div align="center">

<img src="docs/assets/antigua-logo.jpg" alt="Antigua" width="420">

# Antigua

**A voice assistant that runs entirely in your house.**<br>
Local speech recognition, a local language model, a local voice, and plain code for everything that acts.

[![CI](https://github.com/flavanoids/antigua-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/flavanoids/antigua-assistant/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)

[Try it](#try-it) · [Install](#install) · [What it does](#what-it-does) · [How it works](#how-it-works) · [Docs](docs/README.md)

</div>

```text
"Alexa, set a pasta timer for 9 minutes"      → Pasta timer set for nine minutes.
"Is it going to rain tomorrow?"                → Probably after 3, about a 60 percent chance.
"Play some jazz in the kitchen"                → (music starts, and dips while you talk)
"Who wrote Pride and Prejudice?"               → Jane Austen.
"¿Qué tiempo hace mañana?"                     → Mañana, nublado, máxima de 24…
```

About 0.7 seconds from the end of your sentence to the first word for skills, 1.2 seconds for conversation, on an 8 GB GPU. Nothing you say leaves the house.

## Try it

No microphone or GPU needed. With Docker:

```bash
git clone https://github.com/flavanoids/antigua-assistant antigua && cd antigua
docker compose -f docker/compose.try.yaml up -d
python3 server/scripts/ask.py "what's the weather tomorrow"
```

## Install

On Debian, Ubuntu or Raspberry Pi OS:

```bash
./install.sh            # asks a few questions, shows the plan, then sets it up
./install.sh doctor     # checks every piece and says what to fix
```

One room (one computer, a speaker and a mic) or the whole house (a Raspberry Pi per room). See [getting started](docs/getting-started.md) and [hardware](docs/hardware.md).

## What it does

| | |
|---|---|
| **Timers and alarms** | Named, recurring, snooze, "how long left on the pasta?" |
| **Weather** | "Will it freeze tonight?", "do I need a jacket?", severe alerts announced on their own |
| **Music, TV, lights** | Music Assistant on any speaker, Apple TV and Roku, Govee lights |
| **Answers** | Calculator and conversions, sports, news, TV shows, movies, recipes, web search |
| **Memory** | Shopping lists, notes, "remember that Sam is allergic to peanuts" |
| **Two languages** | Speak Spanish, get Spanish back |
| **Failover** | A second box takes over if the first goes down, same voice |

Every phrase it knows: [SKILLS.md](SKILLS.md).

## How it works

```mermaid
flowchart LR
  mic["ESPHome mic"] --> bridge["wake word + VAD"] --> stt["Whisper"]
  stt --> route{"router"}
  route -->|action| skills["skills, in code"]
  route -->|conversation| llm["Ollama"]
  skills --> tts["ZONOS3 / Kokoro"]
  llm --> tts --> spk["speaker"]
```

The language model never acts. Timers, music, the TV and everything else that changes something are parsed and run by ordinary code; the model only writes what Antigua says. A small model can't turn off your TV by misreading a sentence. Why it's built this way: [docs/decisions.md](docs/decisions.md).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md). Tests need no network, GPU or models: `pytest`.

## License

[MIT](LICENSE). Bundled voices and models keep their own licenses (ZONOS3-Mini: MIT, Kokoro: Apache-2.0).
