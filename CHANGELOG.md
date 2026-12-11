# Changelog

New entries go at the top, under Unreleased.

## Unreleased

## 2026-12: first public release

The first release of this repository. Antigua had been running in one house
for months before it; this is that code with the household taken out.

- **Voice pipeline.** Wake word on an ESPHome mic, Whisper speech-to-text
  (whisper.cpp on the GPU, faster-whisper on the CPU), a small local model
  through Ollama, and ZONOS3 or Kokoro speech. About 0.7 s from the end of
  speech to the first word for skills, 1.2 s for conversation, on an 8 GB GPU.
- **Skills that run in code, not in the model.** Timers and alarms, weather
  and severe-weather alerts, lists, notes and household memory, calculator and
  conversions, sports, TV shows and movies, news and podcasts, web search,
  recipes with step timers, directions, music, the TV and lights. The model
  only writes the reply.
- **English and Spanish.** Speak Spanish and it answers in Spanish.
- **Failover.** A backup box answers when the main one is down, with the same
  voice.
- **Install.** `./install.sh` for one room or the whole house, `./install.sh
  doctor` to check it, and `docker/compose.try.yaml` to try it without any
  hardware.
