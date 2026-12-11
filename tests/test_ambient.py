#!/usr/bin/env python3
"""Ambient sounds ("make rain sounds") and household shortcuts ("play
classic for the dogs"): parsing, routing next to music, the shortcut file,
the endless stream, and the pipeline turns with a fake music player.

No network and no speakers: Music Assistant is a stub, the loop file is a
second of generated noise.

Run: python3 tests/test_ambient.py   (also works under pytest)
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import ambient, pipeline, settings, shortcuts, turn
from antigua_core.classify import classify

settings.MUSIC_SPEAKERS = {"kitchen": "Airplaypi", "living room": "Living Room"}
failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}: got {got!r}, want {want!r}")


def req(text):
    r = ambient.parse(text)
    return r and (r.kind, r.key, r.speaker, r.seconds)


# ── parsing ─────────────────────────────────────────────────────────────────

PLAYS = {
    "make rain sounds": ("play", "rain", None, None),
    "Antigua, can you play some rain sounds please": ("play", "rain", None, None),
    "play the sound of rain": ("play", "rain", None, None),
    "play white noise": ("play", "white_noise", None, None),
    "play brown noise in the living room": ("play", "brown_noise", "living room", None),
    "put on fireplace sounds for an hour": ("play", "fireplace", None, 3600.0),
    "play ocean sounds for 30 minutes in the kitchen": ("play", "ocean", "kitchen", 1800.0),
    "play thunderstorm sounds in the living room for two hours": ("play", "thunderstorm", "living room", 7200.0),
    "make it sound like it's raining": ("play", "rain", None, None),
    "make it sound like we're at the beach": ("play", "beach", None, None),
    "play coffee shop sounds": ("play", "coffee_shop", None, None),
    "play coffee shop ambience": ("play", "coffee_shop", None, None),
    "play forest noises": ("play", "forest", None, None),
    "play night sounds": ("play", "night", None, None),
    "play city sounds.": ("play", "city", None, None),
    "I want to hear the sound of the ocean": ("play", "ocean", None, None),
    "play fan noise": ("play", "fan", None, None),
    "what sounds can you play": ("list", "", None, None),
    "what kind of sleep sounds do you have": ("list", "", None, None),
    "stop the rain sounds": ("stop", "rain", None, None),
    "turn off the white noise": ("stop", "white_noise", None, None),
    "play rain on a tent sounds": ("play", "rain_tent", None, None),
    "make it sound like we're camping in the rain": ("play", "rain_tent", None, None),
    "play library sounds": ("play", "library", None, None),
    "make it sound like we're in a library": ("play", "library", None, None),
    "play jungle night sounds": ("play", "jungle_night", None, None),
    "play the sounds of the jungle at night": ("play", "jungle_night", None, None),
    "play fireplace with rain sounds": ("play", "fireplace_rain", None, None),
    "play cozy cabin sounds": ("play", "fireplace_rain", None, None),
    "play calming music for the dogs": ("play", "dog_calm", None, None),
    "put on some relaxing music for the dogs in the living room": ("play", "dog_calm", "living room", None),
    "play dog calming music for two hours": ("play", "dog_calm", None, 7200.0),
    "play brown noise everywhere": ("play", "brown_noise", "*", None),
}
for text, want in PLAYS.items():
    check(text, req(text), want)

# Songs and other skills keep their words.
check("label sounds", ambient.catalog()["rain"].label, "Rain sounds")
check("label noise", ambient.catalog()["brown_noise"].label, "Brown noise")
check("label music", ambient.catalog()["dog_calm"].label, "Calming music for dogs")

for text in ["play the library", "play jungle", "play music for the dogs", "play Rain", "play Thunderstruck", "play Ocean Eyes", "play the song Fireplace",
             "play City of Stars", "make it rain", "play whale sounds", "stop", "play a funny sound",
             "play Sounds of Silence", "play the sound of music", "play night fever"]:
    check(f"not ambient: {text}", req(text), None)

# ── routing next to neighbours ─────────────────────────────────────────────

for text, route in {"make rain sounds": "ambient", "play white noise": "ambient",
                    "play rain sounds in the living room": "ambient",
                    "play Rain by the Beatles": "music", "play Ocean Eyes": "music",
                    "play a funny sound": "funny_sound", "play whale sounds": "music",
                    "play calming music for the dogs": "ambient", "play Jungle by Drake": "music"}.items():
    check(f"route {text}", classify(text), route)

# ── catalogue overrides from server.yaml ───────────────────────────────────

settings.AMBIENT = {"sounds": {"rain": {"names": ["drizzle"]},
                               "dishwasher": {"title": "Dishwasher", "names": ["dishwasher"], "search": "x"}}}
check("override names", req("play drizzle sounds"), ("play", "rain", None, None))
check("override drops old names", req("play rainfall sounds"), None)
check("added sound", req("play dishwasher sounds"), ("play", "dishwasher", None, None))
settings.AMBIENT = {"enabled": False}
check("disabled", req("make rain sounds"), None)
settings.AMBIENT = None

# ── shortcuts ──────────────────────────────────────────────────────────────

items = shortcuts._parse({"shortcuts": [
    {"say": ["play classic for the dogs", "Play classical for the dogs!"],
     "play": "apple_music://playlist/pl.x", "shuffle": True, "volume": 30},
    {"say": "bedtime sounds", "do": "play rain sounds for an hour"},
    {"say": "dogs in the den", "do": "play rain sounds", "speaker": "living room"},
    {"say": "broken"},                                   # no do/play: skipped
]})
check("parsed", len(items), 3)
m = shortcuts.match("Hey Antigua, play classic for the dogs please.", items)
check("play match", m and (m.shortcut.play, m.shortcut.shuffle, m.speaker, m.shortcut.volume),
      ("apple_music://playlist/pl.x", True, None, 30))
check("volume clamped / optional", [shortcuts._volume(v) for v in (150, "30", None, "loud")], [100, 30, None, None])
m = shortcuts.match("play classical for the dogs in the living room", items)
check("spoken speaker", m and m.speaker, "living room")
check("not inside a sentence", shortcuts.match("don't play classic for the dogs", items), None)
check("do command", shortcuts.command(shortcuts.match("bedtime sounds", items)), "play rain sounds for an hour")
check("do + own speaker", shortcuts.command(shortcuts.match("dogs in the den", items)),
      "play rain sounds on the living room")
check("do + spoken speaker", shortcuts.command(shortcuts.match("bedtime sounds in the kitchen", items)),
      "play rain sounds for an hour on the kitchen")


# ── files, the stream, and pipeline turns ─────────────────────────────────

class FakeMusic:
    def __init__(self):
        self.calls = []

    def play_url(self, url, speaker=None, title="", rewind=True):
        self.calls.append(("url", url, speaker, title, rewind))
        return " on the living room" if speaker == "living room" else ""

    def sleep_in(self, secs, speaker=None):
        self.calls.append(("sleep", secs, speaker))

    def play_uri(self, uri, speaker=None, shuffle=False, volume=None):
        self.calls.append(("uri", uri, speaker, shuffle, volume))
        return "Playing Some Playlist on shuffle."

    def playing(self):
        return False

    def handle(self, intent, rehear=None):
        self.calls.append(("handle", intent.kind, intent.action))
        return ""


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    settings.AMBIENT = {"dir": str(tmp)}
    check("missing file", ambient.file_for("rain"), None)
    check("bad key", ambient.file_for("../etc"), None)
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=1:c=pink",
                        "-c:a", "libopus", str(tmp / "rain.ogg")], check=True)

        class Sink:
            def __init__(self, limit):
                self.n, self.limit = 0, limit

            def write(self, b):
                self.n += len(b)
                if self.n > self.limit:
                    raise BrokenPipeError

            def flush(self):
                pass

        sink = Sink(200_000)          # ~8 s of 192k MP3: past several loops of the 1 s file
        ambient.stream(sink, tmp / "rain.ogg")
        check("stream loops past the file", sink.n > 200_000, True)
    else:
        (tmp / "rain.ogg").write_bytes(b"x")
    check("available", [s.key for s in ambient.available()], ["rain"])

    fake = FakeMusic()

    def synth(text, lang="en"):
        (tmp / "o.wav").write_bytes(b"RIFF")
        return str(tmp / "o.wav")

    be = turn.Backend(
        transcribe=lambda p: {"text": "", "time_s": 0.0, "confidence": 1.0},
        synthesize=synth, ask_llm_stream=lambda *a, **k: iter(["Okay."]),
        audio_url_base=lambda: "http://test:0", memory_store=None, list_store=None,
        timers=None, weather_cache=None, news_cache=None, searxng=None)
    be.music = fake
    pipeline.init(be)

    def say(text):
        return pipeline.dispatch_text(text, quiet=True)

    r = say("play rain sounds in the living room for an hour")
    check("ambient reply", r.get("response"), "Rain sounds on the living room for an hour.")
    check("ambient calls", fake.calls[:2], [
        ("url", f"{settings.AMBIENT_BASE_URL}/ambient/rain.mp3", "living room", "Rain sounds", False),
        ("sleep", 3600.0, "living room")])
    r = say("make thunderstorm sounds")
    check("not downloaded", r.get("response", "").startswith("I don't have thunderstorm sounds downloaded yet."), True)
    r = say("what sounds can you play")
    check("list", r.get("response", "").startswith("I can play rain."), True)

    sc = tmp / "shortcuts.yaml"
    sc.write_text("shortcuts:\n  - say: play classic for the dogs\n    play: apple_music://playlist/pl.x\n"
                  "    shuffle: true\n    volume: 30\n  - say: bedtime sounds\n    do: play rain sounds\n")
    shortcuts.path = lambda: sc
    fake.calls.clear()
    r = say("play classic for the dogs")
    check("shortcut play", (fake.calls, r.get("response")),
          ([("uri", "apple_music://playlist/pl.x", None, True, 30)], "Playing Some Playlist on shuffle."))
    fake.calls.clear()
    r = say("bedtime sounds")
    check("shortcut do", fake.calls[0][:2], ("url", f"{settings.AMBIENT_BASE_URL}/ambient/rain.mp3"))

if failures:
    print("\n".join(failures))
    sys.exit(1)
print(f"ambient + shortcuts: all checks passed ({len(PLAYS)} phrasings)")
