# Security policy

Antigua runs in people's homes, listens to them and can control their
devices, so security reports get priority.

## Reporting

Please don't open a public issue. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. Include what you
found, how to reproduce it, and what an attacker gets.

You'll get an answer within a week. Fixes land on `main`; there are no
maintained release branches.

## Scope

In scope: the server, the backup server, the satellite, the mic bridge, the
installer, and the shipped systemd units and network guard.

Out of scope: the services Antigua talks to (Ollama, SearXNG, Home Assistant,
Music Assistant, ESPHome firmware), and setups that leave the guard off and put
its ports on an untrusted network.

[docs/security.md](../docs/security.md) describes the design: what's exposed,
what protects it, and the known gaps.
