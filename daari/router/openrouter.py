"""First-class OpenRouter L6 slot (G3 / #225)."""

from __future__ import annotations

from typing import Iterable

from daari.config.settings import FrontierProviderConfig
from daari.gateway.provider_prefs import is_openrouter_base, normalize_region

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_REFERER = "https://github.com/naveenreddyalka/daari"
OPENROUTER_TITLE = "daari"

# Documented default provisional-provider slugs excluded when
# allow_provisional_providers is false (#2513). Operators can extend this via
# frontier.provisional_providers.
PROVISIONAL_PROVIDERS: tuple[str, ...] = ()

# OpenRouter in-region routing is hostname-based (#1052).
_OPENROUTER_REGIONAL = {
    "us": "https://us.openrouter.ai/api/v1",
    "eu": "https://eu.openrouter.ai/api/v1",
}


def effective_provisional_providers(
    configured: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Merge documented provisional slugs with operator-configured entries (#2513)."""
    seen: set[str] = set()
    merged: list[str] = []
    for raw in (*PROVISIONAL_PROVIDERS, *(configured or ())):
        slug = str(raw or "").strip()
        if slug and slug not in seen:
            seen.add(slug)
            merged.append(slug)
    return tuple(merged)


def openrouter_slot(
    *,
    model: str = "openrouter/auto",
    zdr: bool = False,
    region: str = "",
    provisional: bool = False,
    safety_retention: bool = False,
) -> FrontierProviderConfig:
    """Documented default slot. BYOK via OPENROUTER_API_KEY."""
    return FrontierProviderConfig(
        id="openrouter",
        base_url=OPENROUTER_BASE_URL,
        model=model,
        api_key_env="OPENROUTER_API_KEY",
        zdr=zdr,
        region=region,
        provisional=provisional,
        safety_retention=safety_retention,
    )


def openrouter_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": OPENROUTER_REFERER,
        "X-Title": OPENROUTER_TITLE,
    }


def openrouter_base_for_region(region_pin: str | None, current_base: str) -> str:
    """Rewrite OpenRouter bases to us/eu regional hosts when pinned (#1052).

    Non-OpenRouter URLs and unpinned / non-us-eu pins are returned unchanged.
    """
    pin = normalize_region(region_pin)
    if pin not in _OPENROUTER_REGIONAL or not is_openrouter_base(current_base):
        return current_base
    return _OPENROUTER_REGIONAL[pin]


def openrouter_can_satisfy_region(region_pin: str | None, base_url: str) -> bool:
    """True when an OpenRouter slot can honor us/eu residency via host rewrite."""
    pin = normalize_region(region_pin)
    return pin in _OPENROUTER_REGIONAL and is_openrouter_base(base_url)


def live_openrouter_available() -> bool:
    import os

    return bool(os.environ.get("OPENROUTER_API_KEY"))
