"""Thread-safe, self-expiring maps for state the pipeline keeps between turns.

A turn often leaves something behind for the next one: a question waiting for
its answer ("what time tomorrow?"), the headlines just read, the language a
conversation is in. Each kind lives in its own map, keyed by conversation id,
and each entry carries the time it stops mattering.

The server answers turns on several threads while a background loop sweeps out
expired entries. A plain dict can fail there ("dictionary changed size during
iteration") or lose a write. :class:`ExpiringMap` takes a lock for every
operation, iterates over a snapshot, and treats deleting a missing key as done,
because the sweep may have removed it a moment earlier.

Values keep the shapes the pipeline already used: a dict with an ``"expires"``
epoch time, or the expiry time itself as a float.
"""

from __future__ import annotations

import threading
import time
from collections.abc import ItemsView, Iterator, MutableMapping, ValuesView
from typing import Any, TypeVar, overload

Entry = dict[str, Any] | float
"""A stored value: a dict carrying an ``"expires"`` time, or that time itself."""

_REGISTRY: list[ExpiringMap] = []
_T = TypeVar("_T")
_MISSING = object()


def _expiry_of(value: Entry) -> float | None:
    """Return when a stored value stops mattering, or None if it never does.

    Args:
        value: A dict with an ``"expires"`` key, or the expiry time itself.

    Returns:
        The expiry as epoch seconds, or None for a value without one.
    """
    if isinstance(value, dict):
        expires = value.get("expires")
        return float(expires) if expires is not None else None
    if isinstance(value, int | float):
        return float(value)
    return None


def _expired(value: Entry, now: float) -> bool:
    """Tell whether a value's expiry has passed; one without an expiry never does.

    Args:
        value: The stored value.
        now: The time to compare against.

    Returns:
        True once the value has expired.
    """
    expires = _expiry_of(value)
    return expires is not None and now > expires


class ExpiringMap(MutableMapping[str, Entry]):
    """A lock-guarded dict whose entries :meth:`sweep` drops once they expire.

    Every map is registered on creation so :func:`sweep_all` reaches all of
    them from one place.
    """

    def __init__(self, name: str) -> None:
        """Create an empty map and register it for sweeping.

        Args:
            name: What the map holds, for logs and debugging.
        """
        self.name = name
        self._data: dict[str, Entry] = {}
        self._lock = threading.RLock()
        _REGISTRY.append(self)

    def __getitem__(self, key: str) -> Entry:
        """Return the value stored for ``key``."""
        with self._lock:
            return self._data[key]

    def __setitem__(self, key: str, value: Entry) -> None:
        """Store ``value`` for ``key``."""
        with self._lock:
            self._data[key] = value

    def __delitem__(self, key: str) -> None:
        """Remove ``key``; a key that is already gone is not an error."""
        with self._lock:
            self._data.pop(key, None)

    def __iter__(self) -> Iterator[str]:
        """Iterate over a snapshot of the keys, safe while others write."""
        with self._lock:
            return iter(list(self._data))

    def __len__(self) -> int:
        """Return the number of entries, expired ones included until swept."""
        with self._lock:
            return len(self._data)

    # The mixin versions of these read keys and values in separate steps, so a
    # key deleted in between raises KeyError. Each one here is one locked step.

    @overload
    def get(self, key: str, /) -> Entry | None: ...
    @overload
    def get(self, key: str, default: Entry | _T, /) -> Entry | _T: ...
    def get(self, key: str, default: object = None, /) -> object:
        """Return the value for ``key``, or ``default`` when there is none."""
        with self._lock:
            return self._data.get(key, default)

    @overload
    def pop(self, key: str, /) -> Entry: ...
    @overload
    def pop(self, key: str, default: Entry, /) -> Entry: ...
    @overload
    def pop(self, key: str, default: _T, /) -> Entry | _T: ...
    def pop(self, key: str, default: object = _MISSING, /) -> object:
        """Remove ``key`` and return its value, or ``default`` when given.

        Raises:
            KeyError: If ``key`` is missing and no default was given.
        """
        with self._lock:
            if default is _MISSING:
                return self._data.pop(key)
            return self._data.pop(key, default)

    def items(self) -> ItemsView[str, Entry]:
        """Return a snapshot of the entries, safe while others write."""
        with self._lock:
            return dict(self._data).items()

    def values(self) -> ValuesView[Entry]:
        """Return a snapshot of the values, safe while others write."""
        with self._lock:
            return dict(self._data).values()

    def __repr__(self) -> str:
        """Show the map's name and size."""
        return f"ExpiringMap({self.name!r}, {len(self)} entries)"

    def sweep(self, now: float | None = None) -> int:
        """Drop every entry whose expiry has passed.

        Args:
            now: The time to compare against; defaults to the current time.

        Returns:
            How many entries were dropped.
        """
        now = time.time() if now is None else now
        with self._lock:
            stale = [k for k, v in self._data.items() if _expired(v, now)]
            for key in stale:
                del self._data[key]
            return len(stale)


def sweep_all(now: float | None = None) -> int:
    """Sweep every registered map.

    Args:
        now: The time to compare against; defaults to the current time.

    Returns:
        How many entries were dropped in total.
    """
    now = time.time() if now is None else now
    return sum(m.sweep(now) for m in _REGISTRY)


# conv_id -> {"lang", "expires"}: a conversation that went Spanish stays
# Spanish on its next Spanish-leaning turn, even a short one.
languages = ExpiringMap("conv_language")
LANGUAGE_TTL = 300  # matches the model's conversation memory

# conv_id -> {"who", "expires"}: who speaker ID recognised in the
# conversation's last turn. The shadow follow-up log compares a follow-up's
# voice with it (natural follow-ups, Phase 0b: the voice lock).
speakers = ExpiringMap("conv_speaker")


def language_of(conversation_id: str) -> str | None:
    """The language a conversation went to, while it holds.

    Args:
        conversation_id: The conversation.

    Returns:
        "es" or "en", or None when it set none.
    """
    entry = languages.get(conversation_id)
    return entry.get("lang") if isinstance(entry, dict) else None


def speaker_of(conversation_id: str) -> str | None:
    """Who speaker ID recognised in a conversation's last turn, while it holds.

    Args:
        conversation_id: The conversation.

    Returns:
        Their name, or None.
    """
    entry = speakers.get(conversation_id)
    if isinstance(entry, dict) and time.time() < entry["expires"]:
        who: str | None = entry["who"]
        return who
    return None
