"""A backup server's watch on the primary: when to take over and hand back.

The backup answers health checks and speaks while the primary is up. It
copies the primary's timers each poll, takes over when the primary's
/health fails (unless every witness is unreachable too, which means this
box lost the network), and stands down once the primary is healthy again,
after handing back what changed here meanwhile (failover.handback_body).
What taking over and standing down do on this box (loading models, adopting
timers, starting watchers) is the server's, given as a StandbyRole.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from http import HTTPStatus
from threading import Lock
from typing import TYPE_CHECKING, Any, Protocol

import requests

from . import failover

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger("antigua_core")

Snapshot = dict[str, Any]


@dataclass(frozen=True)
class PrimaryLink:
    """Where the primary is and how closely to watch it.

    Attributes:
        health_url: Its /health (200 = up and its LLM answering).
        timers_url: Its timer list, copied each poll while it's up.
        handoff_url: Where changes made here are handed back.
        timers_path: The copy of its timers, adopted on taking over.
        poll_s: Seconds between checks.
        down_after: Failed checks in a row before taking over.
        up_after: Good checks in a row before standing down.
        witnesses: host:port pairs that tell a dead primary from a dead network.
    """

    health_url: str
    timers_url: str
    handoff_url: str
    timers_path: Path
    poll_s: float = 5.0
    down_after: int = 2
    up_after: int = 3
    witnesses: tuple[str, ...] = ()


class StandbyRole(Protocol):
    """What this box does when it takes over and when it stands down."""

    def take_over(self, primary_timers: Snapshot) -> Snapshot:
        """Load what's needed and adopt the primary's timers.

        Returns:
            What it holds now (failover.snapshot), to tell later what changed.
        """

    def handback(self, taken: Snapshot) -> Snapshot:
        """What changed since taking over (failover.handback_body); {} for nothing."""

    def stand_down(self, *, handed_timers: bool) -> None:
        """Release it all; handed_timers: the primary has every timer now."""


class Standby:
    """The take-over / stand-down state of one backup server."""

    def __init__(self, primary: PrimaryLink, role: StandbyRole) -> None:
        """Standing by, nothing taken.

        Args:
            primary: The primary to watch.
            role: This box's take-over and stand-down.
        """
        self.primary = primary
        self.role = role
        self._active = False
        self._lock = Lock()
        self._taken: Snapshot = {}

    @property
    def active(self) -> bool:
        """Whether this box is answering for the house."""
        return self._active

    def activate(self, reason: str) -> None:
        """Take over (once; a second call while active does nothing).

        Args:
            reason: For the log.
        """
        with self._lock:
            if self._active:
                return
            self._active = True
        log.warning("ACTIVATING fallback (%s)", reason)
        self._taken = self.role.take_over(self.load_primary_timers())

    def deactivate(self, reason: str) -> None:
        """Hand back what changed and stand down; stays active if the hand-back fails.

        Args:
            reason: For the log.
        """
        with self._lock:
            if not self._active:
                return
        handed_timers = self._hand_back()
        if handed_timers is None:
            return
        with self._lock:
            self._active = False
        log.info("Standing down (%s)", reason)
        self.role.stand_down(handed_timers=handed_timers)

    def _hand_back(self) -> bool | None:
        """Give the primary what changed here while it was down.

        Returns:
            Whether timers were handed back; None if the primary couldn't take them.
        """
        body = self.role.handback(self._taken)
        if not body:
            return False
        try:
            requests.post(self.primary.handoff_url, json=body, timeout=5).raise_for_status()
        except requests.RequestException as e:
            failure = e
        else:
            log.warning("Handed back to the primary: %s", ", ".join(body))
            return "timers" in body
        log.warning("Hand-back to the primary failed, staying active: %s", failure)
        return None

    def primary_up(self) -> bool:
        """Whether the primary's /health answers 200."""
        try:
            status: int = requests.get(self.primary.health_url, timeout=3).status_code
        except requests.RequestException:
            return False
        return status == HTTPStatus.OK

    def load_primary_timers(self) -> Snapshot:
        """The last copy of the primary's timers (none if there isn't one)."""
        try:
            snap = json.loads(self.primary.timers_path.read_text())
        except (OSError, ValueError):
            return {"timers": [], "alive_until": 0}
        return snap if isinstance(snap, dict) else {"timers": [], "alive_until": 0}

    def mirror_primary_timers(self) -> None:
        """Copy the primary's timers.

        alive_until records that it was answering now: anything due before
        this has been rung by it.
        """
        try:
            resp = requests.get(self.primary.timers_url, timeout=3)
            resp.raise_for_status()
            snap = {"timers": resp.json()["timers"], "alive_until": time.time()}
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            log.debug("Timer mirror failed: %s", e)
            return
        tmp = self.primary.timers_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snap))
        tmp.replace(self.primary.timers_path)

    def watch_loop(self) -> None:
        """Take over on our own; don't depend on the satellite noticing."""
        watch = failover.PrimaryWatch(self.primary.down_after, self.primary.up_after)
        witnesses = list(self.primary.witnesses)
        isolated = False
        while True:
            up = self.primary_up()
            if up and not self._active:
                self.mirror_primary_timers()
            verdict = watch.probe(
                up, self._active, witness=lambda: failover.any_reachable(witnesses)
            )
            if verdict == "deactivate":
                self.deactivate("primary healthy")
            elif verdict == "activate":
                isolated = False
                self.activate("primary /health down or unhealthy")
            elif verdict == "isolated" and not isolated:
                isolated = True
                log.warning(
                    "Primary unreachable, but so is every witness (%s): this box "
                    "lost the network — not taking over",
                    ", ".join(witnesses),
                )
            if up and isolated:
                isolated = False
                log.info("Network back: primary answering again")
            time.sleep(self.primary.poll_s)
