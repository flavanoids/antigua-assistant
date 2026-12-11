"""Speaker profile storage and matching — shared by both servers.

Deliberately dependency-free (no torch, no numpy): this module only stores
192-dim centroid vectors as plain lists and compares them with cosine
similarity computed by hand. The fallback server imports antigua_core.pipeline
even where it has no SpeechBrain installed, so nothing in antigua_core can
require it. The actual embedding extraction (SpeechBrain ECAPA-TDNN) lives in
antigua_server.py — a backend concern, injected via Backend.identify_speaker,
like any optional Backend capability. Today only the primary implements it; the
fallback leaves the capability absent, which is a safe no-op (see below).

Safety property (non-negotiable): identify() returns None below the
similarity threshold. Speaker ID exists to *remove* a "who is this for?"
turn when confident — it must never introduce a new failure mode. A guest,
a kid, or an unenrolled voice all resolve to None and get asked, which is
correct. Misattributing a medication memory to the wrong person is far worse
than asking.
"""

import json
import logging
import math
from pathlib import Path
from threading import Lock

from . import settings

log = logging.getLogger("antigua_core")


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _centroid(embeddings: list[list[float]]) -> list[float]:
    """Mean vector across enrollment utterances."""
    n = len(embeddings)
    dims = len(embeddings[0])
    return [sum(e[d] for e in embeddings) / n for d in range(dims)]


class SpeakerProfiles:
    """Enrolled per-person voice centroids, JSON-persisted."""

    def __init__(self, path: Path | None = None, min_similarity: float | None = None,
                 min_margin: float | None = None):
        # Resolved at call time — settings.configure() runs after import.
        self._path = path or settings.SPEAKER_PROFILES_PATH
        self._min_similarity = (
            min_similarity if min_similarity is not None else settings.SPEAKER_MIN_SIMILARITY
        )
        self._min_margin = (
            min_margin if min_margin is not None else settings.SPEAKER_MIN_MARGIN
        )
        self._lock = Lock()
        self._profiles: dict[str, list[float]] = {}  # person -> centroid
        # Per-person details from guided voice training (voice_training.py):
        # {"id", "member", "language", "created", "updated", "clips",
        # "guided_clips", "wake": {spot: [heard, tried]}}. Profiles enrolled
        # before that (enroll_speaker.py) have none.
        self._people: dict[str, dict] = {}
        # The empty room's own "voice" (natural follow-ups plan, Phase 0a): a
        # centroid of empty-kitchen clips. A clip closer to it than to the best
        # person is room noise, not that person. {"centroid", "mode", "clips",
        # "made"}; mode "log" only logs what it would reject, "on" rejects.
        # server/scripts/room_noise.py makes it and switches the mode.
        self._noise: dict = {}
        self._load()

    def _mtime(self) -> float:
        try:
            return self._path.stat().st_mtime
        except OSError:
            return 0.0

    def _fresh(self):
        """Reload when the file changed under us: an admin ran
        enroll_speaker.py (enroll/remove) while the server was up. Without
        this the server's next save would put a removed profile back."""
        if self._mtime() != self._loaded_mtime:
            self._load()

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._loaded_mtime = self._mtime()
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text())
                self._profiles = data.get("profiles", {})
                self._people = data.get("people", {})
                self._noise = data.get("room_noise", {}) or {}
                log.info(
                    "SpeakerProfiles: loaded %d profile(s) from %s",
                    len(self._profiles), self._path,
                )
            except Exception as e:
                log.warning("SpeakerProfiles: load failed (%s), starting fresh", e)
                self._profiles, self._people, self._noise = {}, {}, {}
        else:
            self._profiles, self._people, self._noise = {}, {}, {}

    def _save(self):
        try:
            data = {"profiles": self._profiles}
            if self._people:
                data["people"] = self._people
            if self._noise:
                data["room_noise"] = self._noise
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(self._path)
            self._loaded_mtime = self._mtime()
        except Exception as e:
            log.error("SpeakerProfiles: save failed: %s", e)

    def enroll(self, person: str, embeddings: list[list[float]]) -> None:
        """Store the mean of the given enrollment embeddings as person's centroid."""
        if not embeddings:
            raise ValueError("enroll() needs at least one embedding")
        centroid = _centroid(embeddings)
        with self._lock:
            self._fresh()
            self._profiles[person] = centroid
            self._save()
        log.info(
            "SpeakerProfiles: enrolled %s from %d utterance(s)", person, len(embeddings)
        )

    def identify(self, embedding: list[float]) -> tuple[str, float] | None:
        """Return (person, similarity) for the best match above the
        similarity floor that also beats the runner-up by min_margin, or None. Callers must also gate on minimum audio
        duration before extracting embedding() — a short clip and a
        low-confidence match are the same failure mode."""
        with self._lock:
            self._fresh()
            profiles = dict(self._profiles)
            noise = dict(self._noise)
        scores = sorted(
            ((cosine_similarity(embedding, c), p) for p, c in profiles.items()), reverse=True
        )
        if not scores:
            return None
        best_score, best_person = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else -1.0
        if best_score >= self._min_similarity and best_score - runner_up >= self._min_margin:
            if noise.get("centroid") and noise.get("mode", "log") != "off":
                room = cosine_similarity(embedding, noise["centroid"])
                if room >= best_score:
                    if noise.get("mode") == "on":
                        log.info("Speaker ID: %s (%.3f) rejected: closer to room noise (%.3f)",
                                 best_person, best_score, room)
                        return None
                    log.info("Speaker ID: %s (%.3f) would be rejected: closer to room noise "
                             "(%.3f; room-noise guard in log mode)", best_person, best_score, room)
            return best_person, best_score
        return None

    def scores(self, embedding: list[float]) -> dict[str, float]:
        """Similarity to every profile, and to the room ("_room"), rounded:
        for logs (the shadow follow-up log), never for decisions."""
        with self._lock:
            self._fresh()
            out = {p: round(cosine_similarity(embedding, c), 3) for p, c in self._profiles.items()}
            if self._noise.get("centroid"):
                out["_room"] = round(cosine_similarity(embedding, self._noise["centroid"]), 3)
        return out

    def room_noise(self) -> dict:
        with self._lock:
            self._fresh()
            return dict(self._noise)

    def set_room_noise(self, centroid: list[float] | None = None, mode: str | None = None,
                       **details) -> None:
        """Store the empty room's centroid and/or the guard's mode
        ("off" | "log" | "on")."""
        if mode is not None and mode not in ("off", "log", "on"):
            raise ValueError(f"room-noise mode must be off, log or on, not {mode!r}")
        with self._lock:
            self._fresh()
            if centroid is not None:
                self._noise = {"centroid": list(centroid), "mode": self._noise.get("mode", "log"),
                               **details}
            if mode is not None:
                if not self._noise.get("centroid"):
                    raise ValueError("no room-noise centroid yet")
                self._noise["mode"] = mode
            self._save()

    def enrolled_people(self) -> list[str]:
        with self._lock:
            self._fresh()
            return list(self._profiles.keys())

    def centroid(self, person: str) -> list[float] | None:
        with self._lock:
            self._fresh()
            c = self._profiles.get(person)
            return list(c) if c else None

    def person(self, person: str) -> dict | None:
        """The guided-training details for person ({} for an older profile),
        or None when there's no profile by that name."""
        with self._lock:
            self._fresh()
            if person not in self._profiles:
                return None
            return dict(self._people.get(person, {}))

    def find(self, name: str) -> str | None:
        """The stored name matching `name`, case and spacing ignored."""
        key = " ".join(name.split()).casefold()
        with self._lock:
            self._fresh()
            return next((p for p in self._profiles if p.casefold() == key), None)

    def save_person(self, person: str, centroid: list[float], details: dict) -> None:
        """Store (or replace) person's centroid and training details."""
        with self._lock:
            self._fresh()
            self._profiles[person] = list(centroid)
            self._people[person] = dict(details)
            self._save()
        log.info("SpeakerProfiles: saved %s (%s clip(s))", person, details.get("clips", "?"))

    def rename(self, old: str, new: str) -> bool:
        """Change the name a profile goes by. Its details (the household
        member it's linked to, its recordings) stay with it. False when old
        is unknown or new is already taken by someone else."""
        with self._lock:
            self._fresh()
            if old not in self._profiles or (new != old and new in self._profiles):
                return False
            self._profiles[new] = self._profiles.pop(old)
            if old in self._people:
                self._people[new] = self._people.pop(old)
            self._save()
        log.info("SpeakerProfiles: renamed %s -> %s", old, new)
        return True

    def remove(self, person: str) -> dict | None:
        """Delete person's profile; returns its details (to find its
        recordings), or None when there was none."""
        with self._lock:
            self._fresh()
            if person not in self._profiles:
                return None
            del self._profiles[person]
            details = self._people.pop(person, {})
            self._save()
        log.info("SpeakerProfiles: removed %s", person)
        return details
