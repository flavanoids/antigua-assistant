# Hardware

Antigua runs on hardware you probably have, plus a microphone. Nothing here is
a sponsored pick; these are the parts it was built and measured on, and the
classes that should behave the same.

## The brain

A desktop or mini PC running Linux, on all the time.

| | Works | Good | Notes |
|---|---|---|---|
| GPU | none (slow), 4 GB | 8 GB, from the last ~5 years | The model and speech-to-text both fit on 8 GB. AMD, NVIDIA and Intel Arc all work (Vulkan or CUDA). |
| CPU | 4 cores | 6+ performance cores | Kokoro, the backup voice, runs here. |
| RAM | 8 GB | 16 GB | |
| Disk | 20 GB free | 40 GB | Models: ~3 GB LLM, ~1 GB ZONOS3, ~0.9 GB Whisper. |

What each tier feels like, measured: [performance.md](performance.md). In
short, about 0.7 s to answer a skill and 1.2 s for conversation on an 8 GB
card; 2.5 s and 4.5 s on a 4 GB one. CPU-only works for trying it, not for
living with.

## The microphone

An ESPHome voice device that streams audio over Wi-Fi. Built and tuned on the
**Seeed reSpeaker Lite** (ESP32-S3 with an XMOS front end, about $30 with the
ESP32 board), whose config is in
[`kitchen-mic/esphome`](../kitchen-mic/esphome). Other ESPHome voice
satellites should work with their own device YAML; the bridge only needs the
`start_va` action and the audio stream.

Put it where people talk and away from the speaker. A mic next to the speaker
hears Antigua's own replies, which is why this project moved off a USB mic.

## The speaker

**One room:** any speaker the brain can play to through PulseAudio or
PipeWire.

**Whole house:** a Raspberry Pi 4 or 5 per room (a 3B+ is fine for audio only)
with a DAC HAT or a USB speaker. It plays replies, rings timers and alarms, and
can be an AirPlay target at the same time (shairport-sync). The same Pi can
drive a [PinedaView](https://github.com/flavanoids/PinedaView) screen.

## Optional

- **A backup box.** Any small PC; it keeps timers, alarms and skills working
  while the brain is down or busy, with a smaller model on its CPU.
- **A screen.** Timers, pictures, maps, charts and camera feeds show up on a
  PinedaView display.
- **Home Assistant, Music Assistant, a Roku or Apple TV, Govee lights.** Each
  unlocks a skill; none are required.
