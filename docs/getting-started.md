# Getting started

Two ways in. Try it first if you just want to see what Antigua does; install
it when you're ready to talk to it.

## Try it (no microphone, no GPU)

You need Docker and about 8 GB of free disk. From a clone:

```bash
docker compose -f docker/compose.try.yaml up -d
python3 server/scripts/ask.py
```

The first start downloads a 4B model (a few GB), so give it a few minutes.
Then type the way you'd talk:

```
> what's the weather tomorrow
Tomorrow: cloudy, high near 50, low around 35.
> set a timer for 10 minutes
Timer set for 10 minutes.
> who wrote pride and prejudice
Jane Austen wrote Pride and Prejudice.
```

Typed turns go through exactly the same pipeline as spoken ones, minus the
speech-to-text. Everything runs on your CPU here, so a conversational answer
takes several seconds; a GPU install answers in about one.

The weather is for New York until you tell it where you are: set
`ANTIGUA_CITY="Austin, Texas"` before the first `up`, or change it later (the
config lives in a Docker volume):

```bash
docker compose -f docker/compose.try.yaml exec antigua \
  python server/scripts/setup_config.py --city "Austin, Texas" --force
docker compose -f docker/compose.try.yaml restart antigua
```

`ANTIGUA_MODEL=qwen3.5:2b` (before `up`) picks a smaller model, and
`ANTIGUA_PORT` moves the server off 9393. `docker compose -f
docker/compose.try.yaml down -v` removes everything.

## Install it

On the computer that will be the brain (Debian, Ubuntu or Raspberry Pi OS):

```bash
git clone https://github.com/flavanoids/antigua-assistant antigua
cd antigua
./install.sh
```

It asks a handful of questions (one room or the whole house, which voice,
your town, who lives there), shows the plan, and then sets everything up as
systemd services. [install.md](install.md) walks through the choices.

When it's done:

```bash
server/scripts/ask.py "what's the weather tomorrow"   # typed
./install.sh doctor                                    # what's running, what to fix
```

## Talk to it

Antigua listens through an ESPHome voice device, a Seeed reSpeaker Lite or
similar, placed away from the speaker. Flash it from `kitchen-mic/esphome`
([kitchen-mic/README.md](../kitchen-mic/README.md)), then:

```bash
./install.sh mic
```

The wake word is "Alexa". It's the best free openWakeWord model; any other
openWakeWord model can replace it (`kitchen-mic/bridge/kitchen_bridge.py`).

## Next

- [hardware.md](hardware.md): what to run it on
- [configuration.md](configuration.md): the settings worth changing
- [SKILLS.md](../SKILLS.md): everything it can do, with example phrases
- [troubleshooting.md](troubleshooting.md): when something doesn't answer
