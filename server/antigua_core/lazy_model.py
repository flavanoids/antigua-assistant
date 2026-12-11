"""A model that loads when first needed and can be dropped when idle.

Each local model (faster-whisper, the speaker-ID encoder, ...) used to keep its
own global, lock and loader, and loaded at startup whether or not it was ever
used: medium.en alone held ~1.9 GB for a second opinion asked about once a
week. LazyModel is that pattern once, plus an optional idle timeout:

    careful = LazyModel("faster-whisper medium.en", lambda: WhisperModel(...),
                        idle_s=600)
    careful.get().transcribe(...)   # loads on first call, then reuses
    careful.warm()                  # load now in the background, mark used
    careful.sweep()                 # unload if unused for idle_s
    careful.unload()                # drop it now (e.g. standing down)

Thread-safe. A caller still holding the model when sweep() drops it keeps a
working reference; the memory is freed when that call returns.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import logging
import threading
import time
from collections.abc import Callable
from typing import Generic, TypeVar

log = logging.getLogger("antigua")

T = TypeVar("T")


def trim_heap() -> None:
    """Hand freed heap back to the OS. glibc keeps most of a dropped model
    otherwise (medium.en: 0.9 GB of 1.9 GB stayed resident without this)."""
    try:
        ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass                            # not glibc (musl, macOS): nothing to do


class LazyModel(Generic[T]):
    def __init__(self, name: str, load: Callable[[], T], idle_s: float | None = None):
        self.name = name
        self._load = load
        self.idle_s = idle_s            # None: once loaded, kept for good
        self._model: T | None = None
        self._last_used = 0.0
        self._lock = threading.Lock()   # held while loading, so one load at a time

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def get(self) -> T:
        """The model, loading it first if needed (raises what the loader raises)."""
        with self._lock:
            if self._model is None:
                t0 = time.monotonic()
                log.info("Loading %s...", self.name)
                self._model = self._load()
                log.info("%s ready (%.1fs)", self.name, time.monotonic() - t0)
            self._last_used = time.monotonic()
            return self._model

    def touch(self) -> None:
        """Count as used now, without loading: postpones the idle unload."""
        self._last_used = time.monotonic()

    def warm(self) -> None:
        """Load in a background thread if not loaded yet, and count as used.
        Failures are logged; the next get() tries again."""
        self.touch()
        if self._model is None and not self._lock.locked():
            threading.Thread(target=self._warm, daemon=True, name=f"warm {self.name}").start()

    def _warm(self) -> None:
        try:
            self.get()
        except Exception:
            log.warning("%s failed to load", self.name, exc_info=True)

    def sweep(self, now: float | None = None) -> bool:
        """Unload when idle for idle_s; True if it was unloaded."""
        if self.idle_s is None or self._model is None:
            return False
        if (now if now is not None else time.monotonic()) - self._last_used < self.idle_s:
            return False
        if not self.unload(wait=False):
            return False                # loading right now: not idle
        log.info("Unloaded %s (idle %ds)", self.name, int(self.idle_s))
        return True

    def unload(self, wait: bool = True) -> bool:
        """Drop the model now; it loads again on the next get(). With
        wait=False, gives up (False) instead of waiting out a load."""
        if not self._lock.acquire(blocking=wait):
            return False
        try:
            had, self._model = self._model is not None, None
        finally:
            self._lock.release()
        if had:
            gc.collect()
            trim_heap()
        return True
