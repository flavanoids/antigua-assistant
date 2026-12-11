"""Shopping and to-do lists: add, read back, remove or clear.

The lists themselves live in ``turn.B.list_store`` (stores.ListStore).
"""

from __future__ import annotations

import logging

from antigua_core import spoken, turn
from antigua_core.intents.lists import (
    extract_list_query_name,
    parse_list_add_request,
    parse_list_remove_request,
)

log = logging.getLogger("antigua_core")

_LABELS = {"shopping": "shopping list", "todo": "to-do list"}


def label(name: str) -> str:
    """Say a list's name: "shopping" -> "shopping list".

    Args:
        name: The list's stored name.

    Returns:
        How the list is called in a reply.
    """
    return _LABELS.get(name, f"{name} list")


def handle_add(t: turn.Turn) -> turn.Response | None:
    """Add items: "add milk and eggs to the shopping list".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_list_add_request(t.transcript)
    if parsed is None:
        return None
    list_name, items = parsed
    added = turn.B.list_store.add(list_name, items)
    called = label(list_name)
    reply = (
        f"Added {spoken.join(added)} to your {called}."
        if added
        else f"That's already on your {called}."
    )
    log.info("List add: %s -> %s (added=%s)", list_name, items, added)
    return turn.speak(t, reply)


def handle_query(t: turn.Turn) -> turn.Response:
    """Read a list back: "what's on my shopping list".

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    list_name = extract_list_query_name(t.transcript)
    items = turn.B.list_store.read(list_name)
    called = label(list_name)
    reply = f"On your {called}: {spoken.join(items)}." if items else f"Your {called} is empty."
    log.info("List query: %s -> %d item(s)", list_name, len(items))
    return turn.speak(t, reply)


def handle_remove(t: turn.Turn) -> turn.Response | None:
    """Remove one item, or clear the list: "take milk off the list", "clear my to-do list".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_list_remove_request(t.transcript)
    if parsed is None:
        return None
    list_name, item = parsed
    called = label(list_name)
    if item is None:
        count = turn.B.list_store.clear(list_name)
        reply = (
            f"Cleared {count} item{'s' if count != 1 else ''} from your {called}."
            if count
            else f"Your {called} was already empty."
        )
    else:
        removed = turn.B.list_store.remove(list_name, item)
        reply = (
            f"Removed {removed} from your {called}."
            if removed
            else f"I don't see {item} on your {called}."
        )
    log.info("List remove: %s item=%s", list_name, item)
    return turn.speak(t, reply)
