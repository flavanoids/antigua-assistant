# Design decisions

Why Antigua is built the way it is. Each entry is a choice that looks
arbitrary without the story behind it. Keep them short and add to the list
when you make a decision that someone might otherwise undo. Dates are when the
decision was made or last revisited.

## Voice input

**Wake word: openWakeWord's built-in `alexa` model, threshold 0.75, 3
confirming frames.** It's reliable and needs no training. In an analysis of
95 turns (Sep 24–27, 2026), raising the threshold from 0.6 to 0.75 removed
most false wakes without losing any real command. Recordings that hit the
15-second cap are dropped, because those are almost always TV or
conversation. A 2026-10-08 clip session (7 clips from table, close, 20 ft
facing/turned away, and over Netflix) re-validated the pair: every take woke
except turned away at 20 ft — and that take's score profile (0.86 peak, 1
frame over) is indistinguishable from the TV near-misses, so no threshold or
gain change can recover it; only a model trained on the exact phrase
promises to. A custom "hey antigua" model is now being trained on the
primary (2026-10-08): the old blocker — no PyTorch training setup — is gone
(uv-managed CPU-only venv under `kitchen-mic/wake-word-training/`, local
only). The first run (20k synthetic samples, the documented minimum) came
out too weak — 0.48 recall, bimodal on its own training data, the user's
real voice scored 0.00 — so don't train on the minimum; a 100k-sample run
follows. Swap the model in only after it validates against real voice.

**The reSpeaker's noise floor is hot, so gain is not the pickup lever.** In
a dead-silent house the mic reads ~1500 RMS (vnr 0-4), so a
`volume_multiplier` boost would lift the floor along with the far-field
speech and eat headroom. Speech at 20 ft already peaks near full scale;
what's missing at distance is SNR and orientation, not level. Clean the
floor (XMOS noise suppression) or aim the mic, don't amplify.

**Wake word detection runs on the server, not on the mic** (2026-09-21). The
reSpeaker could run its own `micro_wake_word` model, but the bridge instead
calls `start_va` once and runs Antigua's shared model on the continuous
stream. That keeps a single wake word, a single threshold and a single code
path for every mic.

**The Pi's USB mic was retired; the reSpeaker replaced it** (2026-09-21). A
mic sitting next to the speakers heard Antigua's own replies. The reSpeaker
sits where people actually talk, and the Pi became output-only.

**Speech-triggered follow-ups are off; only the wake word continues a
conversation.** Twice (2026-09-01 and 2026-09-23), an "any speech reopens the
mic" window let Antigua hear her own reply and answer herself in a loop. Once
this switched every light on. The bridge now also mutes the mic from the
moment a recording is sent until `antigua/done`. Re-enabling speech follow-ups
needs acoustic echo cancellation for the satellite's speakers first. The
reSpeaker's `reply_output: device` mode gives its echo canceller a reference
signal.

**No Whisper `prompt`.** A prompt listing household names turned mic echo and
noise into a name, which the LLM took as being addressed.

**STT: whisper.cpp large-v3-turbo on the GPU (Vulkan)** (2026-09-25). About
0.3 s per turn, and it hears "pause" and artist names over music, which
`small.en` got wrong. faster-whisper `small.en` stays as the CPU fallback;
`medium.en` is a second opinion only for short, unmatched transcripts while
music plays.

**Single-pass STT for active Spanish conversations** (2026-11-22). When a
conversation is already in Spanish (`prefer == "es"`), audio transcribes
directly as Spanish (`probs=False`), skipping the English pass and language
detection encoder pass (~0.6 s saved).

**Local models load when they can be used, not at startup** (2026-11-28).
A RAM audit found the server at 5.1 GB: `medium.en` (~1.9 GB) was loaded at
startup for a second opinion used once that week, and 47 glibc malloc arenas
held another 0.9 GB. Every local model now goes through
`antigua_core/lazy_model.py` (`LazyModel`: load on first `get()`, optional
idle unload, `unload()`). `medium.en` is warmed while music plays and
unloaded `whisper.careful_idle_s` (600 s) after it stops; `small.en` and the
speaker-ID encoder stay loaded once used, since they're needed any turn. The
units set `MALLOC_ARENA_MAX=2`, and the cleanup loop calls `malloc_trim` every
5 minutes (~10 ms) so freed heap goes back to the OS: without it, 0.9 GB of
an unloaded `medium.en` stayed resident.

## LLM

**A small local model (4B Qwen via Ollama) that isn't trusted with actions.**
Every action (timers, TV, lights, music, lists, memories) is parsed by regex
in `classify.py` and executed in code. The LLM never calls tools, so it can't
misfire the TV. It handles conversation and questions, with search results or
headlines as context when needed.

**Deterministic skills come before the LLM.** Weather, timers, calculator,
sports, time and date answer from code with canned phrasing. The 4B model
stalled or made things up on simple questions ("do I need a jacket") that
household members expect to just work.

**`num_ctx` is 8192 on every Ollama call.** The Ollama service default of
131k spilled 22% of the model to CPU (35 instead of 65 tokens/s). Any call
with a different `num_ctx` forces a model reload, so the chat, streaming,
search router and warmup calls all pass the same value.

**The system prompt carries a coarse time ("around 3 PM, afternoon"), not the
minute.** A per-minute timestamp made the roughly 1,100-token system message
unique every turn, so Ollama re-evaluated all of it. With the hour instead,
prefill went from a 0.63 s median to 0.20 s. Exact time questions never reach
the LLM anyway.

**The system prompt pins invariant instructions at the prefix** (2026-11-22).
The base persona and household rules form an invariant token prefix that
llama.cpp/Ollama caches permanently. Volatile dynamic data (date/time, active
timers, live weather, real-time alerts) sits at the tail of the system message.
Active timer updates no longer invalidate the prefix cache across conversational
turns.

**Direct questions bypass the addressee LLM check** (2026-11-22).
When the wake word fires, common interrogatives ("what", "how", "who", "why",
"when", "where", "can you", "tell me") and polite commands match a fast-path
rule in `chat.py` and skip the ~0.4 s Ollama check. Ambiguous or third-party
chatter still falls through to the model to reject TV speech.

**The model unloads 10 minutes after the last request** (`keep_alive: 600`,
also the warmup unit's; was `-1` until 2026-11-29). The pinned-forever decision
gave way to sharing VRAM: the primary also runs ComfyUI with Qwen-Image for local
image generation, and image gen needs the whole card. A conversation's turns
land well inside the window, so only the first turn after a long idle pays the
cold reload (≈2–4 s on the 4B tier); the warmup unit still loads it at boot.
The Ollama service default (`OLLAMA_KEEP_ALIVE=10m`) backs this up for other
clients, so nothing pins the model forever by accident.

**Grounding guard.** `grounding.py` drops LLM sentences that state names or
numbers absent from the context it was given, and weather claims when no
weather data was provided. The prompt alone didn't stop the 4B model from
inventing weather in greetings.

**The system prompt forbids made-up house facts and shared memories.** The
model readily confabulated ("I remember when you…"). If you edit the persona,
keep the `WEB SEARCH RESULTS` section: without it the model refused live
questions even with results in its context.

**The persona leans toward the household member whose voice she borrows**
(user decision 2026-12-05, from a 15-question questionnaire answered as that
person). Since the cloned voice went live, the prompt and the directions
follow how that person talks: sass at the top of the scale (`persona.sass:
3`; a spoken "less sass" and the hours after 11 pm still lower it), jokes
whose delivery rotates (deadpan, a pun, absurd, a little dark) instead of
always deadpan, comfort by joke on a rough day, one line of defense when she
is actually wrong, opinions when asked, one language per reply house-wide,
and the household's own profanity as ordinary vocabulary for anyone talking
to her, never as an insult. Chat replies may run to four sentences when a
topic deserves the story; facts, timers and weather stay one line. The
wording lives in the git-ignored `server/config/system_prompt.txt`; the code
parts are `persona.STYLES`, the `chat` direction and `chat.HINT`. The joke
limits (never at anyone's expense, nobody in the house, nothing
suggestive) are unchanged. A remark that she sounds like someone needed two
more pieces: the wake-addressee gate dismissed "you sound just like him" as
third-party talk, so `chat._WAKE_PROMPT` now counts a remark on how she sounds
as addressed to her even when it names someone else; and the 4B model alone
answered it with its "didn't catch that" rule, so `persona.py` has a `voice`
direction that asks for the one-line joke.

## Voice output

**A voice is a pack: its sound and its personality in one folder** (2026-12-05,
user decision). Packs live in `/etc/antigua/voices/<id>/` and never in git. A
pack needs a consent line (`consent: {by, date}`), or it doesn't load. A
broken pack is skipped and logged, never fatal. A pack overrides only what it
sets, and the code keeps every default. That is why the backup, CI and the
public example prompt need no pack. Every voice is still Antigua, an AI: she
borrows a person's voice and humor but never claims to be them. Later phases:
switching voices for the whole house until someone switches back, voices that
own topics answering them by a silent swap (never alerts), and a separate
personality per voice (the voice packs design notes).

**Switching voices is house-wide and saved; alerts never switch** (2026-12-05,
user decision). "Switch to <name>'s voice" (or "let me talk to <name>",
"cambia a la voz de <name>") sets the voice for every reply and every room
until someone says "go back to your normal voice". The choice survives a restart
(`data/voice_state.json`, per host: the backup keeps its own). The personality
follows the sound: the system prompt is rendered for the voice speaking now.
Anything said unprompted (timers, alarms, doors, rain, severe weather,
flights, the internet, arrivals) asks for the house voice, so an alert always
sounds the same. A bare name ("let me talk to X", "put X on") is only taken
when X is a pack, and a bare "go back to normal" only while a voice is switched
in, so the music, the screen and recipes keep those words.

**A topic's owner answers for one turn; only the person removes their voice**
(2026-12-05). Topic ownership never changes the house-wide voice: the owner
speaks for that turn (a thread-local in `voices.py`, cleared when the turn
ends) and the next turn is back to whoever was switched in. Two owners: the
first by name. "Remove my voice" deletes a person's cloned voice only when said
by that person (speaker ID plus a spoken yes), the same rule as their speaker
profile; a cloned voice can't be deleted by anyone else by voice. Files outside
the pack (raw recordings, rollback copies) are not touched: an admin removes
those by hand.

**Speaker ID is gated by timing, not by score, while a clone plays**
(2026-12-05). A household member's cloned voice scores 0.38–0.48 against their
own speaker profile; their real voice scores 0.42–0.65. The ranges overlap, so
raising the floor would lose real matches without stopping false ones. The
server knows what it plays and in whose voice, so a match to person P is
dropped for a clip recorded while P's clone was audible (plus 1 s of room
tail). Dropping is the safe direction: the turn asks, as for anyone unknown.
It lives on the server rather than in the kitchen bridge because the bridge
doesn't see unprompted playback (doors, rain) and every mic goes through the
server.

**Spoken openers are placed by code, not asked of the model** (2026-12-05).
The 4B model drifted on "at most one opener": it stacked them ("Well, yeah,
so,") or opened every reply the same way. `fillers.py` adds one to a share of
conversational replies (the pack's `filler_rate`), trims a stack to its first,
and never lets two replies in a row open with one. Only chat-like turns get
them: an opener before a timer confirmation or a punchline sounds wrong. It
lower-cases the next word only for common words, so a reply starting with a
name gets no opener.

**ZONOS3-Mini is the primary's voice; Kokoro stays as its fallback and on the
backup** (2026-12-04). ZONOS3-Mini (Zyphra; MIT code, Apache-2.0 weights)
runs as `antigua-zonos` through its ggml server on the primary's GPU (Vulkan,
~0.6 GB next to the LLM). It speaks English and Spanish with one voice: the
preset Ximena embedding, whose own accent carries into English. Style comes
from its steering directions, set per language in `ZONOS_CONTROLS`: English
`expressive 2`, Spanish `expressive 2 + mood.arousal 1.5`. The Spanish level
is provisional until a native speaker reviews it. Its accent direction
(`accents_l1.spa`) was rejected because it produced artifacts on this
checkpoint. `antigua-tts` calls it first and speaks with Kokoro when it fails.
Takes are trimmed of ZONOS's 0.3–0.4 s lead silence and matched to Kokoro's
loudness. Quiet speed is about 2× Kokoro's (median 0.31 vs 0.59 s). While the
LLM is generating, the two share the GPU: median 0.70 vs 0.61 s, and the LLM
drops about 14% during synthesis. The backup stays Kokoro because it is
proven there; the drop-in that turns ZONOS3 on is installed on the primary
only. Kokoro-only features (`say` phoneme overrides, learned names) don't
apply to ZONOS3 replies. Switch or roll back with `tts_engine.sh`; details
are in `server/scripts/tts_engine.sh`.

**English uses a recorded household voice; short English takes are checked by
Whisper** (user decision 2026-12-04, later the same day). The preset's accent
was unwanted in English, and the American presets didn't suit, so English
switched to a voice cloned with ZONOS3's speaker encoder from about 2½ minutes
of phone recordings (six emotions plus free talk; each take within 0.94–0.97
cosine of their mean), at `expressive 3`. `ZONOS_VOICE_EN` points at the
embedding, which stays outside the repo. Spanish keeps Ximena. ZONOS3 runs on
past texts under five words (speech recognition heard "Done. I- I think he-"
and similar; five words and up were clean 14/14), and routing those to Kokoro
would switch voices mid-conversation. So `_zonos_short` checks each short
English take with faster-whisper `tiny` on the CPU (~0.2 s), comparing
letters with numbers collapsed (Whisper writes "eight twenty-six PM" as
"826pm"), cuts 0.2 s after the last wanted word, and retries other seeds up
to four times within 1 s, with the take length capped. Checked takes are kept
per voice and style in `tts_cache_zonos_short/`. Ten times of day all came out
in the new voice, median 0.44 s. Spanish short replies use Kokoro. The clone
scores 0.38–0.48 against the matching speaker-ID profile (floor 0.35), so the
mic must ignore Antigua's own playback before wake-free follow-ups ship.

**Spoken openers stay; only assistant tics are stripped** (user decision
2026-12-05). `clean_for_tts` used to drop every leading "Well," "So,"
"Right," and "Look," along with "Sure," "Certainly," "Of course" and "Good
question", because they sounded awkward in the fallback voice. A person
eases into an answer that way and the cloned voice says them well, so the
first three now stay and only the assistant tics go ("Look," too: it
sounds like a lecture). The chat hint lets the model open some replies like
a friend would, with "Well," "Yeah," or a short "…" to think, at most one
per reply and not in most replies, so task replies (timers, weather, the
door) stay as short as before. "Yeah," "Uh," "Hmm" and "…" were never
stripped. The short-take checker compares both sides without a leading
hesitation sound (`_heard_reply`): tiny Whisper often drops an "Uh," or
writes it as "Huh,", and a take without it is still the reply, so "Uh,
yeah, sure." keeps the household voice instead of dropping to Kokoro. A
leading opener is never spoken as a clip of its own: `_split_first` keeps
twenty characters on each side of a cut. Spanish never stripped openers.

**Kokoro TTS (fallback and backup voice) with a fixed three-voice blend:** 0.45 `af_bella` + 0.30
`af_heart` + 0.25 `ef_dora`. Bella and Heart give warmth, and Dora (Kokoro's
Latin-American Spanish voice) gives the English a light accent that matches
the name. Spanish replies flip the proportions. The blend is baked into
`kokoro_tts_server_flask.py`.

**The primary TTS runs on the primary box; the backup's copy is the
fallback** (2026-09-24). A reply took about 1.3 s locally against about 4 s on
the backup's CPU.

**"Antigua" is respelled "Antigwa" before synthesis.** Otherwise Kokoro says
the Caribbean island. Household names that it mispronounces get a `say_as`.

**Numbers are spelled out before TTS.** `calc` and other skills build their
phrasing with `num2words`, and `tests/test_calc.py` fails if any digit
survives `clean_for_tts()`.

**Clause-level splitting on the first LLM sentence** (2026-11-22).
`_split_first()` splits at the nearest clause boundary (comma, colon, semicolon,
or em-dash) when `tts.split_first_over_chars` is exceeded. The opening clause is
synthesized and sent immediately, giving low Time-to-First-Audio while the LLM
finishes the rest of the reply.

**Inbound audio buffers live in RAM (`/dev/shm`)** (2026-11-22).
Temporary audio capture files (`_in_*.wav`) are written to `/dev/shm` when
available, eliminating SSD wear and directory inode bloat on every spoken turn.

## Playback and the satellite

**PulseAudio on the Pi.** ALSA exclusive access conflicted between Antigua's
playback and shairport-sync (AirPlay). PulseAudio lets both share the DAC.

**Antigua has her own volume** (`satellite.antigua_volume_pct`), set as a
per-stream `paplay --volume`, independent of the AirPlay volume. A voice "turn
it up" never changes Antigua's level: it goes to the music player if music is
playing, otherwise to the TV.

**Alarms ring briefly** (`alarm_ring_seconds`, 5 s by default). The wake word
is unreliable while a bell plays near the mic.

**Govee alarm flashes use device scenes, not server-side pulsing.** Pulsing
brightness from the server got the cloud-only TV light bar rate-limited (HTTP
429). A scene animates on the device and costs about four cloud calls per
alarm.

**Wall-display integration is off by default** (`display.enabled`). The
display-only MQTT topics are dropped unless it's on. Playback and alarm topics
are never gated.

**Audio pre-buffering on satellite stream** (2026-11-23). `stream_and_play()` buffers
at least 8 KB (~250ms of 16 kHz audio) before spawning `paplay`, priming PulseAudio's
pipe buffer to eliminate underrun pops and clicks caused by Wi-Fi and WireGuard network
jitter.

**Atomic audio synthesis file writes** (2026-11-23). Synthesized speech WAVs are written
to `.tmp` files and atomically moved into place (`tmp_path.replace(out_path)`), ensuring
the satellite never encounters an empty or partially written audio file over HTTP.

**Bridge connection retry before fallback** (2026-11-23). On a transient `ConnectionError`
when posting a captured turn, `kitchen_bridge.py` sleeps 150ms and retries the primary
once before failing over to the backup server, preventing spurious failovers from momentary
TCP socket resets.

**Resilient MQTT reconnection** (2026-11-23). Both `server_common.py` and `antigua_satellite.py`
fall back to background reconnect daemon threads with exponential backoff if the broker is
not immediately reachable at boot, ensuring automatic recovery when the broker starts
late without blocking startup or dropping subscriptions.

## Integrations

**Home control goes through third-party MCP servers.** The Apple TV handles
power, volume, apps and playback over HDMI-CEC; the Roku handles only input
switching, which the Apple TV can't do. Govee runs through its MCP server with
LAN control where the device allows it. Intent parsing stays in `classify.py`;
MCP is just the execution layer, reached through a small stdio client
(`mcp_client.py`) with no SDK dependency.

**Voice can lock the front door, never unlock it** (security skill). The
cameras and lock go through Home Assistant, not MCP, and "unlock" is
deliberately not an action: a mishearing or the TV saying her name must never
open the door. "Unlock the door" gets an explanation; everything else
(locking, lock state, when, activity, battery) is answered from Home
Assistant and a local event log that survives HA's recorder purge.

**"Home" on the display is the held Photo Clock, not the dashboard** (user
decision 2026-11-27). "Go home" used to release clock mode, which lands on the
dashboard; the household's home view is the Photo Clock held on screen. Home
phrases now hold the clock (after taking down any card; a game saves), and the
dashboard is only ever reached by name.

**Music: Apple Music via Music Assistant**, using MA's native API rather than
its MCP plugin, whose album data lacks `album_type`. "Newest album" needs that
field to skip singles.

**Currency rates come from open.er-api.com, not Frankfurter.** Frankfurter
returned HTTP 403 from this network.

**Web search goes through a self-hosted SearXNG.** Google web results are
blocked upstream on this instance, so it uses Bing and DuckDuckGo; Google News
still works for news queries.

## Network, failover, privacy

**What goes online.** The core loop (wake, STT, LLM, TTS) is local. Skills
that need live data call the internet: weather (Open-Meteo, NWS), news (RSS,
Google News), sports (ESPN), currency (open.er-api.com), search (SearXNG to
Bing and DuckDuckGo), music (Apple Music), and Govee's cloud for some lights.
Mic audio and transcripts never leave the house.

**A WireGuard mesh plus a port guard** (2026-09). LAN devices (TVs, plugs,
bulbs) can't reach Antigua's MQTT topics, inject playback, fetch reply audio
or POST to `/pipeline`. Only the peers' `/32` addresses route over the tunnel,
so AirPlay, internet access and Docker are untouched.

**The backup box is idle until needed.** It serves TTS all the time but loads
no model and starts no MCP servers until `/activate`, which keeps a
small-memory box responsive. Timers aren't synced to it, because both servers
would fire them.

**The backup keeps the 2B model** (2026-10-03, during a PSU outage on the
primary). The backup's GPU, a 4 GB card (GTX 1650 class), holds `qwen3.5:2b` entirely.
The test used the stock `qwen3.5:4b` with the same quant and size as the
primary's uncensored 4B; it spilled 31% to CPU. The test used the fallback's
own settings: no thinking, an 8k context, 120 tokens and the real system
prompt.

| | 2B | 4B |
|---|---|---|
| Speed | ~36 tok/s | ~10 tok/s |
| First word (warm) | ~1.6 s | ~3.8 s |
| Short reply | 2–3 s | 5–8 s |

The 4B was clearly better: it answered a memory question from its context
where the 2B said "I don't know", and its jokes were the household's own
rather than stock. It was still too slow for a voice reply, so the backup
stays on 2B and accepts rougher answers during an outage.

The primary's actual model, HauhauCS Qwen3.5-4B Uncensored Q4_K_M, wasn't
tested; it wasn't pulled on the backup. It may lack the stock model's vision
weights and fit fully on the GPU, so benchmark it before writing off the 4B
for good. Loading a second model on the backup evicts the pinned 2B: re-pin
it afterwards with `keep_alive: -1`.

**Recordings and logs are kept for 7 days** (2026-09-28). The mic streams
continuously, and false wakes capture private conversation. Captures are
pruned hourly and logs rotated daily. Nothing under `data/`, `logs/` or
captures is ever committed, and the pre-commit hook enforces it.

**Recordings and transcripts are private on disk** (2026-10-16 security
review). The SQLite logs follow the 7-day rule too: `tool_calls.db` keeps
every turn's transcript, so it now keeps 7 days instead of 30. Camera and
lock events keep 30, which outlasts HA's recorder purge so "when was the
door last locked" still works. Both prune while the server runs, not only at
startup. Data directories are 700 and the services' umask is 077. The disks
aren't encrypted, by decision (2026-10-16). Converting live disks is risky,
TPM auto-unlock still opens a stolen box, and the network-bound alternative
(clevis + Tang) wasn't worth it for a home with 7-day retention. Accepted
risk: someone who takes a box can read its recent recordings, transcripts,
tokens and keys. Revisit if a box is ever rebuilt anyway.

**Services stay root, inside a sandbox** (2026-10-16). Running as root is
the household's choice for working on the code and the boxes. Instead of
service users, each unit gets `server/30-hardening.conf`, which takes away
only what none of them use: private files, read-only `/usr` `/boot` `/etc`,
a private `/tmp`, no setuid, no kernel or cgroup changes. That brought
`systemd-analyze security` from about 9.6 to 6.6.

**MQTT is protected by a per-account egress rule, not passwords**
(2026-10-16). Mosquitto stays anonymous behind the tunnel. Passwords would
live in files that the same root processes read, and would mean credential
support in every client (Antigua, pineda-web, its AirPlay bridge,
shairport-sync). The real gap was a non-root process on a peer, such as a
compromised `ollama`, publishing `antigua/play` or a fake alarm. The guard's
output chain closes exactly that: on each host only the listed accounts can
open a connection to the broker ([network/README.md](../network/README.md)).

**Nothing on the LAN in cleartext that the tunnel can carry** (2026-10-16).
The TTS fallback, the standby dashboard and Music Assistant are reached at
their wg0 addresses. Ollama listens on localhost only, since nothing off-box
uses it. Home Assistant is the remaining plain-HTTP link. Instead of HTTPS
(certificates, and it would break the remote-access tunnel), Antigua got its
own non-admin HA user, limited to the entities it uses. That bounds what a
sniffed token can do, which was the actual risk.

**A weekly drift check, quiet unless something changed** (2026-10-16). The
review's findings weren't exotic bugs but drift: a forgotten tunnel hostname,
CI red for a week, Ollama eight minor versions behind.
`server/scripts/security_check.py` watches exactly those, plus dependency
CVEs, loaded guards and new open ports. It reports only new, changed or
cleared findings, so a message always means something.

**Real config is git-ignored** (2026-09-28). Household names, location, LAN
addresses and device IDs live in local files; the tracked `*.example.*`
templates carry generic values, and a fresh clone falls back to them. A git
operation can still destroy those ignored local files: on 2026-09-28 a
branch switch plus fast-forward merge overwrote and deleted the live
`server.yaml`, `system_prompt.txt`, `satellite.yaml` and the local `PLAN*.md`
— restored from the backup's deployed copy and git history. Back the local
config up before git surgery, not after.
