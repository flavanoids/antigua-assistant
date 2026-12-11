# Security

What Antigua exposes, what protects it, how that's checked, and what's still
open. Written for a security review. Setup steps are in
[deployment.md](deployment.md).

## What it is

A household voice assistant on the LAN: a primary server (speech to text, the
language model, skills, text to speech) and a backup that takes over when the
primary is down, with Raspberry Pi satellites (microphone and speaker) talking
to them. It reads web pages and public APIs to answer, and controls the
household's lights, TV, music and thermostat through Home Assistant, Govee and
Music Assistant.

The people it serves are trusted; the network is semi-trusted (guests and
smart devices share the Wi-Fi); everything from the internet is untrusted,
including the web pages and search results it reads aloud.

## Network surface

| Port | Service | Who can reach it |
|---|---|---|
| 9393 | the primary's API (satellites, the dashboard, pipeline_text) | loopback and the WireGuard mesh (`wg0`) only: `network/antigua-guard.nft` drops everything else |
| 9394 | the backup's API | the same, on the backup |
| 9395 | the phone endpoint (iOS shortcut, recording links) | loopback when `phone.host` is 127.0.0.1: phones come in over HTTPS through the local proxy at `phone.public_url`, which forwards their address. The household key in `X-Antigua-Key` (compared in constant time) and a LAN-address check still apply |
| 11434 | Ollama | loopback and `wg0` (no authentication, so never the LAN) |
| 5500 / 5510 | text to speech (Kokoro, ZONOS) | loopback on the primary; loopback and `wg0` on the backup |
| 1883 | MQTT to the kiosk | outbound only, from the listed service accounts; MQTT has no passwords, so the guard's output chain keeps other local users off it |

The mesh is WireGuard (`network/wg-mesh.sh`); hosts trust each other.
Nothing is exposed to the internet.

## Untrusted input

- **Web content.** Pages fetched because of what someone asked (recipes,
  how-tos) go through `net.get_untrusted()`: the address and every redirect
  must resolve to a public IP, so a page can't point the server at the LAN
  (SSRF). Every request has a timeout, and redirects are capped at 5.
- **Prompt injection.** Text from the web or from household members is never
  taken as an instruction. The household memory refuses injection shapes
  outright ("ignore previous instructions", role changes) and logs them. The
  reply guard drops read-backs of the prompt, and `clean.py` screens replies.
- **Speech.** Skills that change things (lights, timers, music) act only on
  parsed intents with fixed parameters. There is no shell or code execution
  from speech. The calculator evaluates a parsed arithmetic tree with no
  builtins.
- **Secrets** live in `/etc/antigua` (mode 700, root), outside the
  repository, and are never logged or spoken. Voice recordings, transcripts
  and voice models are never committed (`.githooks/pre-commit` refuses them,
  along with personal details).

## Process sandbox

Every service gets `server/30-hardening.conf`. New files are private
(`UMask=0077`), `/usr`, `/boot` and `/etc` are read-only, `/tmp` is private,
and the services can't use setuid or change the kernel, clock or cgroups.

The two servers that take network input and fetch from the web
(`antigua-server`, `antigua-fallback`) also get
`server/35-server-hardening.conf`:

- no capabilities at all;
- the whole filesystem read-only except their checkout, the voice packs and
  the model cache;
- no devices;
- IPv4, IPv6, Unix and netlink sockets only;
- systemd's `@system-service` system calls only (anything else fails with
  `EPERM`).

They still run as uid 0 because every file they use is root's, but without
capabilities that uid can't override file permissions, load kernel modules,
reconfigure the network, trace other processes or mount. Restarting the TTS
after a voice change goes through systemd's D-Bus API, which still allows it.

`systemd-analyze security antigua-server` rates it 2.2 ("OK"). A backup whose
checkout sits inside a private home directory keeps one capability,
`CAP_DAC_READ_SEARCH`, to traverse it (`deploy_fallback.sh` adds it only
there).

## How it's checked

In CI (`.github/workflows/ci.yml`) on every push:

- `ruff` (bug rules on everything, a strict tier, and a ratchet to the full
  rule set: `lint-baseline.json` only goes down);
- `mypy --strict` on the typed core modules (`[tool.mypy]` in
  `pyproject.toml`);
- `server/scripts/suppressions.py`: no new inline `noqa` or `type: ignore`,
  so a finding can't be silenced out of review;
- the test suites on Python 3.11 and 3.13, plus the satellite on emulated
  Raspberry Pi OS;
- `pip-audit --strict` on every requirements file.

On the hosts, `server/scripts/security_check.py` runs weekly. It checks
pip-audit on every installed venv, pinned versions, tunnel hostnames, the
guards being loaded, new LAN listeners and CI status, and sends an alert when
something changes.

## Known open items

- Without `phone.public_url` and `phone.host: 127.0.0.1` the phone endpoint is
  plain HTTP on the LAN, and the key crosses the local network in clear.
- The servers run as uid 0 (with no capabilities) rather than as a dedicated
  account. A separate account needs the checkout, the caches and the voice
  packs re-owned on both hosts.
- Untrusted fetches have no response-size cap; a huge page costs memory and time
  until the timeout.
- `security_check.py` alerts go through a notifier that must actually deliver
  them; check the notifier when alerts go quiet.
- Venvs on the Raspberry Pi satellites lag their requirement files (pip-audit
  findings in `certifi`, `aiohttp`, `pyjwt`, `cryptography`); updating them
  is a separate, deliberate change on the Pi.
