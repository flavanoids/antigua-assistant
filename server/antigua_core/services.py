"""The services both servers build the same way from server.yaml.

The internet-backed skills (weather, rates, sports, news, search, knowledge,
recipes), Music Assistant, drive times and the Home Assistant cameras need
nothing from the primary's GPU, so the backup builds the same ones when it
stands in. What differs by host (the display, timers, models) stays in each
server. Call after settings.configure(cfg).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import calc_currency, morning
from . import security as security_skill
from . import settings as core_settings
from . import sports as sports_skill
from . import weather as weather_skill
from .caches import NewsCache, NWSAlertsCache, SearXNGSkill, WeatherCache
from .commute import CommuteProvider
from .knowledge import WikiKnowledge
from .mcp_client import read_env_file
from .music import MusicControl
from .recipe import RecipeFinder

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class Providers:
    """The internet-backed skills, named after the turn.Backend fields they fill.

    Attributes:
        weather_cache: wttr.in, for weather lines in the chat prompt.
        weather_provider: Open-Meteo: spoken answers for any place and time.
        rates_provider: ECB reference rates for currency sums; None when off.
        sports_provider: ESPN scores; None when off.
        news_cache: Headlines from the configured sources.
        nws_alerts_cache: Active National Weather Service alerts.
        searxng: Web search through the local SearXNG.
        knowledge: Wikipedia and Wikidata; None when off.
        recipes: Real recipes from recipe sites; None when off or without search.
    """

    weather_cache: WeatherCache
    weather_provider: weather_skill.WeatherProvider
    rates_provider: calc_currency.RatesProvider | None
    sports_provider: sports_skill.SportsProvider | None
    news_cache: NewsCache
    nws_alerts_cache: NWSAlertsCache
    searxng: SearXNGSkill
    knowledge: WikiKnowledge | None
    recipes: RecipeFinder | None


def build_providers() -> Providers:
    """The skills the settings turn on."""
    home = weather_skill.Location(
        lat=core_settings.WEATHER_HOME_LAT,
        lon=core_settings.WEATHER_HOME_LON,
        tz=core_settings.WEATHER_HOME_TZ,
        kind="home",
    )
    recipes_on = core_settings.RECIPE_ENABLED and core_settings.SEARCH_ENABLED
    return Providers(
        weather_cache=WeatherCache(),
        weather_provider=weather_skill.WeatherProvider(home=home),
        rates_provider=(
            calc_currency.RatesProvider() if core_settings.CALC_CURRENCY_ENABLED else None
        ),
        sports_provider=sports_skill.SportsProvider() if core_settings.SPORTS_ENABLED else None,
        news_cache=NewsCache(),
        nws_alerts_cache=NWSAlertsCache(),
        searxng=SearXNGSkill(),
        knowledge=WikiKnowledge() if core_settings.KNOWLEDGE_ENABLED else None,
        recipes=RecipeFinder(core_settings.RECIPE_CACHE_DAYS) if recipes_on else None,
    )


def secrets(cfg: dict[str, Any]) -> dict[str, str]:
    """The gitignored env file with the MCP servers' and services' keys."""
    path = (cfg.get("mcp") or {}).get("env_file", "server/config/mcp.env")
    env: dict[str, str] = read_env_file(core_settings.BASE_DIR / path)
    return env


def build_music(cfg: dict[str, Any], env: dict[str, str]) -> MusicControl | None:
    """Music Assistant (Apple Music); None without its token or when turned off."""
    token = env.get("MUSIC_ASSISTANT_TOKEN")
    if not token or not (cfg.get("music") or {}).get("enabled", True):
        return None
    return MusicControl(cfg, token)


def build_commute(env: dict[str, str]) -> CommuteProvider | None:
    """Drive times from home.

    places.yaml (home + favorites), Photon for places, TomTom (TOMTOM_API_KEY)
    or else OSRM for routes, and Houston TranStar for live traffic.
    """
    if not core_settings.COMMUTE_ENABLED:
        return None
    return CommuteProvider(env.get("TOMTOM_API_KEY"))


@dataclass(frozen=True)
class SecurityHooks:
    """How the cameras and the door speak.

    Attributes:
        announce: Say a line in the kitchen (text, language).
        chime: Play the door chime.
        morning_news: What rides on the back-door good morning, if anything.
    """

    announce: Callable[..., object]
    chime: Callable[[], object]
    morning_news: Callable[[], str] | None = None


def build_security(
    cfg: dict[str, Any], pineda: object, hooks: SecurityHooks
) -> security_skill.Security | None:
    """The Eufy cameras, the door chime and the back-door good morning.

    All through Home Assistant (security.py); the token stays in a root-only
    env file. Not started here: the primary starts it at once, the backup
    only while standing in, so the two never both announce.

    Args:
        cfg: server.yaml.
        pineda: The display, for camera views; None without one.
        hooks: How it speaks.

    Returns:
        The security watcher, or None without Home Assistant or its token.
    """
    sec_cfg = cfg.get("security") or {}
    if not sec_cfg.get("ha_url"):
        return None
    token = security_skill.read_token(sec_cfg.get("token_file", "/etc/antigua/ha.env"))
    if not token:
        return None
    security = security_skill.Security(
        security_skill.HomeAssistant(sec_cfg["ha_url"], token),
        security_skill.Config.from_dict(sec_cfg),
        security_skill.EventLog(core_settings.DATA_DIR / "security_events.db"),
        pineda=pineda,
        announce=hooks.announce,
        chime=hooks.chime,
    )
    # Weekday "good morning" when the first trip out the back door comes back
    # in (morning.py); rides the same Home Assistant connection.
    if (cfg.get("morning") or {}).get("door"):

        def say(text: str) -> None:
            hooks.announce(text, "en")

        greeting = morning.MorningGreeting(
            morning.Config.from_dict(cfg["morning"]),
            announce=say,
            extra=hooks.morning_news,
        )
        security.listen(greeting.cfg.door, greeting.on_state)
    return security
