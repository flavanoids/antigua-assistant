# Troubleshooting

Start with the doctor. It checks every piece and prints the next step for
anything that isn't right:

```bash
./install.sh doctor              # the brain
./install.sh doctor --satellite  # a speaker Pi
```

Then the logs: `logs/server.log` for the server (every turn is there, with
timings), and `journalctl -u <service>` for the rest.

## It doesn't hear me

- **No chime on the wake word.** Check the bridge is connected:
  `journalctl -u kitchen-bridge -n 30` should end with `Listening for
  'alexa'`. If it keeps reconnecting, the device address or `noise_psk` in
  `kitchen-mic/bridge/config.yaml` is wrong.
- **Chime, then nothing.** The turn reached the server; look at the end of
  `logs/server.log`. An `STT` line with odd text means it misheard; add the
  mistake to `household.misheard_as` or speak closer.
- **It answers the TV.** Move the mic away from the TV and speaker. The wake
  model has a speech gate, but distance helps most.

## It hears me but says nothing

- `systemctl status antigua-tts`: is the voice server up? `./install.sh
  doctor` says which voice is answering.
- On a speaker Pi: `journalctl -u antigua-satellite -n 30`. "Connection
  refused" means MQTT: is Mosquitto running there, and does
  `mqtt.broker` in server.yaml point at it?
- `paplay` errors mean the audio device: set `satellite.output_device` in
  `config/satellite.yaml` to a name from `pactl list short sinks`.

## "Sorry, I'm having a little trouble right now"

The model didn't answer in time. `ollama ps` shows whether it's loaded and how
much is on the GPU; anything under 100% GPU is slow. Lower `ollama.num_ctx`, or
pick a smaller model. On a CPU-only box set `ollama.read_timeout_seconds: 90`.

## It's slow

`server/scripts/turn_stats.py logs/server.log` breaks recent turns down by
stage. Compare with [performance.md](performance.md). The usual causes: the
model spilling to the CPU, speech-to-text on the CPU, or another program using
the GPU.

## Search answers are thin

`curl -s 'localhost:8080/search?q=test&format=json' | head -c 200` should
return JSON. A 403 means `json` is missing from `search.formats` in
`searxng/searxng/settings.yml`. SearXNG queries real search engines from your
IP; if it suddenly returns nothing, an engine has rate-limited you, and it
usually clears within the hour.

## Still stuck

Open an issue with the doctor's output and the last 50 lines of
`logs/server.log`. Read them first: they include what people said to it.
