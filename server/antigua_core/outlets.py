"""The Matter smart plugs (the Christmas lights), through Home Assistant.

intents/outlets.py parses; this module calls HA with the same non-admin token
as security.py (its entity allow-list grants the nine switch.* entities).

A delayed on/off ("turn off the tree in 30 minutes") runs on a plain
threading.Timer: it's lost if the server restarts. A newer command for the
same plug cancels the pending one.
"""

from __future__ import annotations

import logging
import threading

from .intents import outlets as intent

log = logging.getLogger("antigua.outlets")


class Outlets:
    def __init__(self, ha) -> None:
        self.ha = ha
        self._pending: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def learn(self) -> None:
        """Let the parser match plugs the curated list doesn't name."""
        try:
            states = self.ha.states()
        except Exception as e:  # noqa: BLE001 — curated names still work
            log.warning("Outlets: can't list switches: %s", e)
            return
        names = {eid: (s.get("attributes") or {}).get("friendly_name", "")
                 for eid, s in states.items() if eid.startswith("switch.")}
        intent.learn(names)
        log.debug("Outlets: %d switches reachable", len(names))

    def _cancel(self, ids) -> None:
        with self._lock:
            for eid in ids:
                t = self._pending.pop(eid, None)
                if t:
                    t.cancel()

    def set(self, ids: list[str], on: bool) -> None:
        """One HA call for the group; raises security.SecurityError."""
        self._cancel(ids)
        self.ha.call("switch", "turn_on" if on else "turn_off", ids)

    def later(self, ids: list[str], on: bool, delay_s: int) -> None:
        self._cancel(ids)

        def fire():
            with self._lock:
                for eid in ids:
                    if self._pending.get(eid) is t:
                        del self._pending[eid]
            try:
                self.ha.call("switch", "turn_on" if on else "turn_off", ids)
                log.info("Outlets: delayed %s %s", "on" if on else "off", ids)
            except Exception as e:  # noqa: BLE001 — a timer thread must not die loudly
                log.warning("Outlets: delayed %s failed: %s", ids, e)

        t = threading.Timer(delay_s, fire)
        t.daemon = True
        with self._lock:
            for eid in ids:
                self._pending[eid] = t
        t.start()

    def states(self, ids: list[str]) -> dict[str, str]:
        """{entity_id: "on" | "off" | "unavailable" ...}"""
        all_states = self.ha.states()
        return {eid: (all_states.get(eid) or {}).get("state", "unavailable") for eid in ids}
