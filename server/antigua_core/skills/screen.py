"""What the skills that put things on the kiosk display share."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("antigua_core")

PINEDA_DOWN = "I can't reach the display right now."

# The image searches up on the display, by conversation, plus "latest" for
# a follow-up from another conversation ("show me the second one").
image_searches: dict[str, dict[str, Any]] = {}


def image_search(conv_id: str) -> dict[str, Any] | None:
    """The image search a follow-up in ``conv_id`` is about, if one is up.

    Args:
        conv_id: The turn's conversation.

    Returns:
        That conversation's search, else the latest one, else None.
    """
    return image_searches.get(conv_id) or image_searches.get("latest")


def current_takeover(display: object | None) -> dict[str, Any] | None:
    """What the display has taken over the screen with, if anything.

    Args:
        display: The kiosk client (its ``takeover()``), a stand-in that
            holds the card as a ``takeover`` attribute, or None.

    Returns:
        {"card": ...} for the card up, or None when nothing is (or the
        display can't say).
    """
    up = getattr(display, "takeover", None)
    try:
        if callable(up):
            up = up()
    except Exception:  # a display that can't say has nothing up
        log.warning("Pineda takeover lookup failed", exc_info=True)
        return None
    if isinstance(up, dict):
        return up if "card" in up else {"card": up}
    return None
