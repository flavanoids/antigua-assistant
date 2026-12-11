#!/usr/bin/env python3
"""The services both servers build from server.yaml (antigua_core.services).

Run: python3 tests/test_services.py   (also works under pytest)
"""

import importlib
import sys
import tempfile
from pathlib import Path

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
services = importlib.import_module("antigua_core.services")


def main() -> None:
    """Run the suite."""
    # The settings decide which optional skills exist.
    settings.SPORTS_ENABLED = False
    settings.KNOWLEDGE_ENABLED = True
    settings.RECIPE_ENABLED = True
    settings.SEARCH_ENABLED = False
    providers = services.build_providers()
    assert providers.sports_provider is None
    assert providers.knowledge is not None
    assert providers.recipes is None  # recipes need search
    assert providers.weather_provider is not None

    # Music needs its token and not being turned off; drive times their setting.
    assert services.build_music({}, {}) is None
    assert (
        services.build_music({"music": {"enabled": False}}, {"MUSIC_ASSISTANT_TOKEN": "t"}) is None
    )
    settings.COMMUTE_ENABLED = False
    assert services.build_commute({}) is None

    # The cameras need Home Assistant and a readable token.
    said: list[tuple[str, str]] = []
    hooks = services.SecurityHooks(
        announce=lambda text, lang="en": said.append((text, lang)), chime=lambda: None
    )
    assert services.build_security({}, None, hooks) is None
    with tempfile.TemporaryDirectory() as tmp:
        token = Path(tmp) / "ha.env"
        sec_cfg = {"ha_url": "http://127.0.0.1:9", "token_file": str(token)}
        assert services.build_security({"security": sec_cfg}, None, hooks) is None
        token.write_text("HA_TOKEN=abc\n")
        assert services.build_security({"security": sec_cfg}, None, hooks) is not None
    print("PASS — services suite")


def test_services() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
