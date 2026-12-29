"""Per-model, per-direction token pricing (#157).

Cost used to be one flat `frontier.price_per_1k_tokens` applied to every model
and both directions, so spend and savings could be wrong by an order of
magnitude across a modern model mix. Prices here are USD per 1M tokens, which
is how every provider quotes them.

The shipped table is a convenience, not a contract: list prices change, so
`pricing.models` in config always wins and unknown models fall back to the flat
rate with a `daari doctor` warning. An entry may set ``alias_of`` /
``pricing_provider`` to inherit rates from another catalog key (#2005); explicit
rate fields on that entry still override the aliased values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

# OpenAI / Anthropic / OpenRouter service_tier multipliers (#430).
# `fast` is OpenAI's 30 Jul 2026 rename of Priority (same 2× Standard) (#1527).
# `ultrafast` list is 6× Standard; GPT-6.2 promo is 3× through 2027-02-28 PT (#1519, #2375).
_SERVICE_TIER_FACTORS = {
    "flex": 0.5,
    "priority": 2.0,
    "fast": 2.0,
    "ultrafast": 6.0,
    "standard": 1.0,
    "default": 1.0,
    "auto": 1.0,
}

# Background Responses completion_window discounts vs Standard (#2377).
# OpenAI 2026-11-17: 2h −30%, 8h −40% (public beta; replaces Flex on GPT-6.2).
_BACKGROUND_COMPLETION_WINDOW_FACTORS = {
    "2h": 0.70,
    "8h": 0.60,
}

# Provider batch discounts (OpenAI Batch API, Anthropic Message Batches,
# OpenRouter batches), keyed by frontier provider (#2771).
_BATCH_FACTORS = {
    "openai": 0.5,
    "anthropic": 0.5,
    "openrouter": 0.5,
}
_BATCH_PROVIDER_HOSTS = {
    "openai.com": "openai",
    "anthropic.com": "anthropic",
    "openrouter.ai": "openrouter",
}

# OpenAI Ultrafast is only published for these Responses models (#1519, #2375).
_ULTRAFAST_MODELS = ("gpt-6.1-sol", "gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol")
# GPT-6.2 Ultrafast promo: 3× Standard until the PT calendar day of list cutover (#2375).
_ULTRAFAST_PROMO_MODELS = ("gpt-6.2-astra", "gpt-6.2-sol")
_ULTRAFAST_PROMO_FACTOR = 3.0
_ULTRAFAST_PROMO_ENDS = date(2027, 3, 1)  # list 6× from this PT day onward
# Flex wind-down: these families never take service_tier=flex. Catalog
# ``supports_flex`` overrides this; ids launched after FLEX_UNSUPPORTED_AFTER
# default to not flex-capable when the flag is unset.
_FLEX_FAMILY_PREFIXES = ("gpt-6.2", "gpt-live", "gpt-image-2.6")
FLEX_UNSUPPORTED_AFTER = date(2026, 11, 17)

# Anthropic fast mode (#1702). Opus 5.5 and Fable 5.2 are GA (no beta header);
# Opus 5 / 4.8 still need the beta. Fable 5.2: $16/$80 at speed=fast (#2204).
ANTHROPIC_FAST_MODE_BETA = "fast-mode-2026-02-01"
_ANTHROPIC_FAST_GA = frozenset({"claude-opus-5-5", "claude-fable-5-2"})
_ANTHROPIC_FAST_MODELS = (
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-fable-5-2",
    "claude-opus-5",
    "claude-opus-4.8",
    "claude-opus-4-8",
)
# 5.6 is listed so prefix match cannot inherit Opus 5 preview; fast is unpublished.
_ANTHROPIC_FAST_PREVIEW = frozenset({"claude-opus-5", "claude-opus-4.8", "claude-opus-4-8"})
# Astra-class Ultrafast supports US residency + global only; EU pin is unsupported.
_ULTRAFAST_EU_UNSUPPORTED = frozenset({"gpt-6-astra", "gpt-6.2-astra"})

# Model+speed deprecations the model-level lifecycle table cannot express (#2053).
# Seeded for Anthropic's Opus 4.8 fast-mode removal (deprecated 2026-10-30,
# removed 2026-11-30; migrate to Opus 5.5).
_DEFAULT_ANTHROPIC_SPEED_LIFECYCLE: dict[str, dict[str, Any]] = {
    "claude-opus-4-8": {
        "speed": "fast",
        "deprecated_at": "2026-10-30",
        "removed_at": "2026-11-30",
        "migrate_to": "claude-opus-5-5",
    },
    "claude-opus-4.8": {
        "speed": "fast",
        "deprecated_at": "2026-10-30",
        "removed_at": "2026-11-30",
        "migrate_to": "claude-opus-5-5",
    },
}

# OpenAI regional processing (data residency) is 1.10× for models released on
# or after 2026-03-05 when a residency pin is active (#1531, #2155, #2220).
# FedRAMP is out of scope. AU/IN/JP/CA/SG/KR/GB store in-region; processing may
# still leave the region. AE offers regional processing for a listed model subset.
_REGIONAL_PROCESSING_FACTOR = 1.10
_REGIONAL_PROCESSING_PINS = frozenset(
    {"us", "eu", "au", "in", "jp", "ca", "sg", "kr", "gb", "ae"}
)
_REGIONAL_PREMIUM_MODEL_KEYS = (
    "gpt-5.4",
    "gpt-5.5",
    "gpt-5.6",
    "gpt-6",
    "chat-latest",
)


def anthropic_speed_factor(speed: str | None) -> float:
    """2× input and output when the provider reports ``usage.speed == fast`` (#1702)."""
    if speed is None or not str(speed).strip():
        return 1.0
    if str(speed).strip().lower() == "fast":
        return 2.0
    return 1.0


def _ultrafast_as_of(
    settings: Any | None = None,
    now: date | datetime | None = None,
) -> date:
    """PT calendar day for Ultrafast promo cutover; hermetic via settings/now (#2375)."""
    if now is not None:
        if isinstance(now, datetime):
            if now.tzinfo is not None:
                from zoneinfo import ZoneInfo

                return now.astimezone(ZoneInfo("America/Los_Angeles")).date()
            return now.date()
        return now
    if settings is not None:
        models = getattr(settings, "models", None)
        override = getattr(models, "speed_lifecycle_as_of", None) if models else None
        parsed = _parse_lifecycle_day(override)
        if parsed is not None:
            return parsed
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def _entry_value(entry: object, name: str) -> Any:
    if entry is None:
        return None
    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)


def _flex_price_table(pricing: Any | None, settings: Any | None) -> object:
    if pricing is not None:
        table = getattr(pricing, "models", None)
        if table:
            return table
    if settings is not None:
        table = getattr(getattr(settings, "pricing", None), "models", None)
        if table:
            return table
    from daari.config.settings import _DEFAULT_MODEL_PRICES

    return _DEFAULT_MODEL_PRICES


def _family_blocks_flex(model: str) -> bool:
    for candidate in _model_id_candidates(model.strip()):
        lowered = candidate.lower().rstrip("*")
        for prefix in _FLEX_FAMILY_PREFIXES:
            if lowered == prefix or lowered.startswith(prefix + "-"):
                return True
    return False


def model_supports_flex(
    model: str | None,
    *,
    pricing: Any | None = None,
    settings: Any | None = None,
) -> bool:
    """True when ``service_tier=flex`` is a catalog capability for ``model``.

    An explicit ``supports_flex`` on the pricing catalog wins. Otherwise the
    GPT-6.2, GPT-Live, and gpt-image-2.6 families are not flex-capable, and
    any other id launched after 2026-11-17 defaults to not flex-capable.
    Unknown launch dates stay flex-capable so older ids keep the 0.5× factor.
    """
    if model is None or not str(model).strip():
        return True
    table = _flex_price_table(pricing, settings)
    entry = None
    key = matching_model_key(str(model), table)
    if key is not None:
        entry = table[key]
    explicit = _entry_value(entry, "supports_flex")
    if isinstance(explicit, bool):
        return explicit
    if _family_blocks_flex(str(model)):
        return False
    launched = _parse_lifecycle_day(_entry_value(entry, "launched"))
    if launched is not None and launched > FLEX_UNSUPPORTED_AFTER:
        return False
    return True


def service_tier_factor(
    tier: str | None,
    model: str | None = None,
    *,
    settings: Any | None = None,
    now: date | datetime | None = None,
    pricing: Any | None = None,
    confirmed_service_tier: str | None = None,
) -> float:
    """Multiplier for a client `service_tier`. Unknown → 1.0 + event.

    Gemini 4 Hydrogen publishes Priority at 1.8×, not the shared OpenAI 2×
    ``priority`` factor (#2359). Flex stays on the shared 0.5× only when the
    model is flex-capable and, when an upstream ``service_tier`` is present,
    that confirmed value is flex. GPT-6.2 Ultrafast is 3× Standard before
    2027-03-01 PT, then 6× (#2375).
    """
    if confirmed_service_tier is not None and str(confirmed_service_tier).strip():
        tier = confirmed_service_tier
    if tier is None or not str(tier).strip():
        return 1.0
    key = str(tier).strip().lower()
    if key == "flex" and not model_supports_flex(model, pricing=pricing, settings=settings):
        return 1.0
    if (
        key == "priority"
        and model
        and matching_model_key(model, ("gemini-4-hydrogen",)) is not None
    ):
        return 1.8
    if key == "ultrafast":
        if model and matching_model_key(model, _ULTRAFAST_PROMO_MODELS) is not None:
            if _ultrafast_as_of(settings, now) < _ULTRAFAST_PROMO_ENDS:
                return _ULTRAFAST_PROMO_FACTOR
        return _SERVICE_TIER_FACTORS["ultrafast"]
    if key in _SERVICE_TIER_FACTORS:
        return _SERVICE_TIER_FACTORS[key]
    from daari.gateway.request_log import log_gateway_event

    log_gateway_event("service_tier_ignored", {"tier": key})
    return 1.0


def background_completion_window_factor(window: str | None) -> float:
    """Multiplier for Responses ``background`` + ``completion_window`` (#2377).

    Published windows: ``2h`` → 0.70× Standard (−30%), ``8h`` → 0.60× (−40%).
    Unknown / missing → 1.0 (no discount). Callers pass the window only when
    ``background: true``.
    """
    if window is None or not str(window).strip():
        return 1.0
    key = str(window).strip().lower()
    if key in _BACKGROUND_COMPLETION_WINDOW_FACTORS:
        return _BACKGROUND_COMPLETION_WINDOW_FACTORS[key]
    from daari.gateway.request_log import log_gateway_event

    log_gateway_event("completion_window_ignored", {"completion_window": key})
    return 1.0


def normalize_completion_window(window: str | None) -> str | None:
    """Return ``2h`` / ``8h`` when recognized; else None."""
    if window is None or not str(window).strip():
        return None
    key = str(window).strip().lower()
    if key in _BACKGROUND_COMPLETION_WINDOW_FACTORS:
        return key
    return None


def batch_pricing_provider(provider: str | None, base_url: str | None = None) -> str | None:
    """Provider key with a published batch discount, or None (#2771).

    Falls back to the upstream host so custom-named pool slots still match.
    """
    key = (provider or "").strip().lower()
    if key == "claude":
        key = "anthropic"
    from urllib.parse import urlparse

    try:
        host = (urlparse(base_url or "").hostname or "").lower()
    except ValueError:
        host = ""
    for suffix, name in _BATCH_PROVIDER_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return name
    return key if key in _BATCH_FACTORS else None


def batch_factor(provider: str | None) -> float:
    """Batch-execution multiplier for ``provider``; 1.0 when none is published (#2771)."""
    key = batch_pricing_provider(provider)
    return _BATCH_FACTORS[key] if key is not None else 1.0


def ultrafast_mode_spec(model: str | None) -> dict[str, bool] | None:
    """Catalog flags for OpenAI Ultrafast, or None when the id does not publish it (#2375)."""
    matched = matching_model_key(model or "", _ULTRAFAST_MODELS) if model else None
    if matched is None:
        return None
    return {
        "supported": True,
        "eu_supported": matched not in _ULTRAFAST_EU_UNSUPPORTED,
    }


_CLAUDE_GEO_VERSION = re.compile(
    r"claude[-_](opus|sonnet|haiku|fable|mythos)[-_](\d+)(?:[-.](\d+))?", re.IGNORECASE
)


def supports_inference_geo(model: str | None) -> bool:
    """True for Claude 4.6+ ids that accept Anthropic ``inference_geo`` (#2792)."""
    match = _CLAUDE_GEO_VERSION.search(model or "")
    if match is None:
        return False
    major = int(match.group(2))
    minor = int(match.group(3) or 0)
    if minor > 99:
        minor = 0
    return (major, minor) >= (4, 6)


def regional_processing_factor(
    region_pin: str | None, model: str | None, inference_geo: str | None = None
) -> float:
    """1.10× when a residency pin is set on a post-2026-03-05 OpenAI model (#1531/#2155/#2220).

    Claude 4.6+ turns billed at ``inference_geo=us`` carry the same 1.10× (#2792).
    """
    if (inference_geo or "").strip().lower() == "us" and supports_inference_geo(model):
        return _REGIONAL_PROCESSING_FACTOR
    pin = (region_pin or "").strip().lower()
    if pin not in _REGIONAL_PROCESSING_PINS:
        return 1.0
    if not model or matching_model_key(model, _REGIONAL_PREMIUM_MODEL_KEYS) is None:
        return 1.0
    return _REGIONAL_PROCESSING_FACTOR


@dataclass(frozen=True)
class ServiceTierDecision:
    """Effective service_tier after Ultrafast model/residency gating (#1519)."""

    service_tier: str | None
    warning: str | None = None
    dropped_params: tuple[str, ...] = ()


def resolve_service_tier_for_request(
    *,
    model: str | None,
    service_tier: str | None,
    region_pin: str | None = None,
    pricing: Any | None = None,
    settings: Any | None = None,
) -> ServiceTierDecision:
    """Keep Ultrafast only for supported model + residency; else clear + warn.

    Unsupported model or EU-pinned Astra must not silently bill at 1.0× while
    still advertising ultrafast upstream — clear the tier and set a warning.
    Flex on a model that is not flex-capable degrades to standard and is
    listed in ``dropped_params`` (never forwarded as flex).
    """
    if service_tier is None or not str(service_tier).strip():
        return ServiceTierDecision(service_tier=None)
    key = str(service_tier).strip().lower()
    if key == "flex" and not model_supports_flex(
        model, pricing=pricing, settings=settings
    ):
        return ServiceTierDecision(
            service_tier="standard",
            warning="flex_unsupported_use_background",
            dropped_params=("service_tier",),
        )
    if key != "ultrafast":
        return ServiceTierDecision(service_tier=key)
    matched = matching_model_key(model or "", _ULTRAFAST_MODELS) if model else None
    if matched is None:
        return ServiceTierDecision(
            service_tier=None, warning="ultrafast_unsupported_model"
        )
    pin = (region_pin or "").strip().lower()
    if pin == "eu" and matched in _ULTRAFAST_EU_UNSUPPORTED:
        return ServiceTierDecision(
            service_tier=None, warning="ultrafast_eu_unsupported"
        )
    return ServiceTierDecision(service_tier="ultrafast")


@dataclass(frozen=True)
class AnthropicSpeedDecision:
    """Effective Anthropic ``speed`` after model and beta gating (#1702)."""

    speed: str | None
    warning: str | None = None


def resolve_anthropic_speed(
    *,
    model: str | None,
    speed: str | None,
    anthropic_beta: str | None = None,
) -> AnthropicSpeedDecision:
    """Forward ``speed: fast`` only when the model publishes fast mode.

    ``claude-opus-5-5`` and ``claude-fable-5-2`` are GA (no beta). ``claude-opus-5``
    and ``claude-opus-4.8`` need the ``fast-mode-2026-02-01`` beta header.
    Anything else is cleared so we do not advertise a speed the provider will
    reject.
    """
    if speed is None or not str(speed).strip():
        return AnthropicSpeedDecision(speed=None)
    key = str(speed).strip().lower()
    if key == "standard":
        return AnthropicSpeedDecision(speed="standard")
    if key != "fast":
        return AnthropicSpeedDecision(speed=None, warning="fast_unsupported_speed")
    matched = matching_model_key(model or "", _ANTHROPIC_FAST_MODELS) if model else None
    if matched in _ANTHROPIC_FAST_GA:
        return AnthropicSpeedDecision(speed="fast")
    if matched in _ANTHROPIC_FAST_PREVIEW:
        beta = anthropic_beta or ""
        if ANTHROPIC_FAST_MODE_BETA in beta:
            return AnthropicSpeedDecision(speed="fast")
        return AnthropicSpeedDecision(speed=None, warning="fast_mode_beta_required")
    return AnthropicSpeedDecision(speed=None, warning="fast_unsupported_model")


def anthropic_fast_mode_spec(model: str | None) -> dict[str, bool] | None:
    """Fast-mode catalog flags, or None when the id does not publish fast mode.

    ``beta_header`` is true for Opus 5 / 4.8 (need ``fast-mode-2026-02-01``)
    and false for Opus 5.5 / Fable 5.2, which are GA (#1740, #2204).
    """
    matched = matching_model_key(model or "", _ANTHROPIC_FAST_MODELS) if model else None
    if matched is None:
        return None
    if matched not in _ANTHROPIC_FAST_GA and matched not in _ANTHROPIC_FAST_PREVIEW:
        return None
    return {"supported": True, "beta_header": matched in _ANTHROPIC_FAST_PREVIEW}


@dataclass(frozen=True)
class AnthropicSpeedLifecycleDecision:
    """Outcome of a model+speed deprecation check (#2053)."""

    action: str  # allow | warn | reject | degrade
    speed: str | None
    warning: str | None = None
    reject_detail: str | None = None


def _parse_lifecycle_day(raw: object) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _speed_lifecycle_today(
    settings: Any | None,
    now: date | datetime | None,
) -> date:
    if now is not None:
        if isinstance(now, datetime):
            return now.date()
        return now
    if settings is not None:
        models = getattr(settings, "models", None)
        override = getattr(models, "speed_lifecycle_as_of", None) if models else None
        parsed = _parse_lifecycle_day(override)
        if parsed is not None:
            return parsed
    return date.today()


def merged_anthropic_speed_lifecycle(settings: Any | None = None) -> dict[str, dict[str, Any]]:
    """Stock Anthropic speed sunsets under operator ``models.speed_lifecycle`` (#2053)."""
    raw: dict[str, Any] = {}
    if settings is not None:
        raw = getattr(getattr(settings, "models", None), "speed_lifecycle", None) or {}
    if not isinstance(raw, dict):
        raw = {}
    merged: dict[str, dict[str, Any]] = {
        key: dict(value) for key, value in _DEFAULT_ANTHROPIC_SPEED_LIFECYCLE.items()
    }
    for key, value in raw.items():
        if isinstance(value, dict):
            merged[str(key)] = dict(value)
    return merged


def lookup_anthropic_speed_lifecycle(
    model: str | None,
    speed: str | None,
    settings: Any | None = None,
) -> dict[str, Any] | None:
    """Return the speed-lifecycle entry for ``model``+``speed``, or None."""
    if speed is None or str(speed).strip().lower() != "fast":
        return None
    table = merged_anthropic_speed_lifecycle(settings)
    matched = matching_model_key(model or "", table.keys()) if model else None
    if matched is None:
        return None
    entry = table.get(matched) or {}
    if str(entry.get("speed") or "").strip().lower() != "fast":
        return None
    return dict(entry)


def resolve_anthropic_speed_lifecycle(
    *,
    model: str | None,
    speed: str | None,
    settings: Any | None = None,
    now: date | datetime | None = None,
    anthropic_beta: str | None = None,
    degrade_deprecated_speed: bool | None = None,
) -> AnthropicSpeedLifecycleDecision:
    """Warn / reject / degrade ``speed=fast`` on sunset models (#2053).

    ``anthropic_beta`` is accepted for call-site symmetry with
    ``resolve_anthropic_speed``; lifecycle keys off the requested combo.
    """
    del anthropic_beta  # reserved for future beta-scoped sunsets
    entry = lookup_anthropic_speed_lifecycle(model, speed, settings)
    if entry is None:
        return AnthropicSpeedLifecycleDecision(action="allow", speed=speed)
    removed_at = _parse_lifecycle_day(entry.get("removed_at"))
    deprecated_at = _parse_lifecycle_day(entry.get("deprecated_at"))
    migrate_to = str(entry.get("migrate_to") or "").strip() or "claude-opus-5-5"
    today = _speed_lifecycle_today(settings, now)
    removed = removed_at is not None and today >= removed_at
    deprecated = deprecated_at is not None and today >= deprecated_at
    if degrade_deprecated_speed is None and settings is not None:
        models = getattr(settings, "models", None)
        degrade_deprecated_speed = bool(
            getattr(models, "degrade_deprecated_speed", False) if models else False
        )
    degrade = bool(degrade_deprecated_speed)
    removal_label = removed_at.isoformat() if removed_at else "unknown"
    if removed:
        detail = (
            f"speed=fast on {model} was removed on {removal_label}; "
            f"migrate to {migrate_to} "
            "(set models.degrade_deprecated_speed=true to strip speed and continue)"
        )
        if degrade:
            return AnthropicSpeedLifecycleDecision(
                action="degrade",
                speed=None,
                warning="deprecated_speed_degraded",
            )
        return AnthropicSpeedLifecycleDecision(
            action="reject",
            speed=None,
            reject_detail=detail,
        )
    if deprecated or removed_at is not None:
        warning = (
            f"fast_speed_deprecated:removed_at={removal_label}:migrate_to={migrate_to}"
        )
        return AnthropicSpeedLifecycleDecision(
            action="warn",
            speed="fast" if str(speed or "").strip().lower() == "fast" else speed,
            warning=warning,
        )
    return AnthropicSpeedLifecycleDecision(action="allow", speed=speed)


@dataclass(frozen=True)
class ResolvedPrice:
    input_per_1m: float
    output_per_1m: float
    cached_input_per_1m: float | None = None
    cache_write_1h_per_1m: float | None = None
    cache_write_30m_per_1m: float | None = None
    cache_write_12h_per_1m: float | None = None
    cache_write_per_1m: float | None = None
    is_fallback: bool = False
    input_threshold_tokens: int | None = None


# Image-token rates ($/1M) shared by images.py and multimodal chat/Responses
# when usage reports input_tokens_details.image_tokens (#2249 / #2428).
_IMAGE_INPUT_PER_1M: dict[str, float] = {
    "gpt-image-2.6-sunburst": 8.0,
    "gpt-image-2.6-flare": 8.0,
    "gpt-image-2.5-sunburst": 8.0,
    "gpt-image-2.5-flare": 8.0,
    "gpt-image-2": 8.0,
    "gpt-image-1.5": 8.0,
    "gpt-image-1": 8.0,
    "gpt-image-1-mini": 2.5,
}
_CACHED_IMAGE_INPUT_PER_1M: dict[str, float] = {
    "gpt-image-2.6-sunburst": 2.0,
    "gpt-image-2.6-flare": 2.0,
    "gpt-image-2.5-sunburst": 2.0,
    "gpt-image-2.5-flare": 2.0,
    "gpt-image-2": 2.0,
    "gpt-image-1.5": 2.0,
    "gpt-image-1": 2.0,
    "gpt-image-1-mini": 0.625,
}


def image_input_rate_per_1m(model: str | None, text_input_per_1m: float) -> float:
    key = matching_model_key(model or "", _IMAGE_INPUT_PER_1M) if model else None
    if key is not None:
        return float(_IMAGE_INPUT_PER_1M[key])
    return float(text_input_per_1m)


def cached_image_input_rate_per_1m(
    model: str | None, cached_text_per_1m: float | None
) -> float:
    key = matching_model_key(model or "", _CACHED_IMAGE_INPUT_PER_1M) if model else None
    if key is not None:
        return float(_CACHED_IMAGE_INPUT_PER_1M[key])
    if cached_text_per_1m is not None:
        return float(cached_text_per_1m)
    return image_input_rate_per_1m(model, 0.0)


# Decisions API reuses the chat model id but bills input-only (#1484 / #1886).
# GA prompt-cache discounts: cached reads at $0.01/1M; output stays $0.
# Chat/Responses stay on pricing.models; this overlay must not leak the other way.
_DECISIONS_MODEL_PRICES: dict[str, dict[str, float]] = {
    "gpt-6-luna": {
        "input_per_1m": 0.10,
        "output_per_1m": 0.0,
        "cached_input_per_1m": 0.01,
        "cache_write_per_1m": 0.0,
        "cache_write_1h_per_1m": 0.0,
    },
}


def is_ollama_cloud_model(model: str | None) -> bool:
    """True for Ollama cloud ids such as ``clef:cloud`` (billed on ollama.com)."""
    return (model or "").strip().endswith(":cloud")


def apply_cloud_billing_warning(
    meta: object,
    pricing: object,
    *,
    fallback_per_1k: float,
    model: str | None = None,
) -> None:
    """Warn on ``daari_meta`` when a served ``:cloud`` id has no configured price.

    Priced cloud models stay silent. Unpriced ones use the flat fallback in the
    ledger, and the warning says so instead of leaving spend at a quiet $0.
    """
    name = (model or getattr(meta, "model", None) or "").strip()
    if not is_ollama_cloud_model(name):
        return
    if not resolve_price(name, pricing, fallback_per_1k=fallback_per_1k).is_fallback:
        return
    note = (
        f"no price configured for Ollama cloud model {name!r}; "
        f"costing it at the flat ${float(fallback_per_1k)}/1k fallback. "
        "Set pricing.models to report real spend."
    )
    existing = getattr(meta, "warning", None)
    meta.warning = f"{existing}; {note}" if existing else note


def matching_model_key(model: str, keys: object) -> str | None:
    """Longest configured key that prices or describes `model`.

    Providers append dated suffixes (`claude-fable-5-1-20260901`) and wrap
    ids in a vendor prefix (`anthropic.claude-fable-5-1`, `models/gemini-3.8-flash`).
    A longer key always wins so `gpt-5.6` does not swallow `gpt-5.6-luna`.
    """
    key_list = list(keys)
    if not model or not key_list:
        return None
    matches: list[str] = []
    for candidate in _model_id_candidates(model):
        matches.extend(key for key in key_list if candidate == key or candidate.startswith(key))
    if not matches:
        return None
    return max(matches, key=len)


def _model_id_candidates(model: str) -> list[str]:
    """Id plus vendor-/path-stripped suffixes.

    ``openai.gpt-6.1-sol`` must still see ``gpt-6.1-sol`` — taking only the
    final ``.`` segment yields ``1-sol`` and misses dotted OpenAI ids.
    """
    if model.lower().endswith(":tee"):
        # OpenRouter's encrypted-inference suffix prices as the base model (#2773).
        model = model[:-4]
    candidates = [model]
    for sep in (".", "/"):
        if sep not in model:
            continue
        parts = model.split(sep)
        for i in range(1, len(parts)):
            tail = sep.join(parts[i:])
            if tail and tail not in candidates:
                candidates.append(tail)
    return candidates


def resolve_price(
    model: str | None,
    pricing: object,
    *,
    fallback_per_1k: float,
    input_tokens: int = 0,
    billing_path: str | None = None,
    now: date | datetime | None = None,
) -> ResolvedPrice:
    """Price for `model`, falling back to the flat per-1k rate when unknown.

    When the model defines ``input_threshold_tokens`` and ``input_tokens``
    reaches that threshold, the above-* rates apply to the whole request (#411).

    ``billing_path="decisions"`` uses the Decisions card for ids that OpenAI
    bills differently on ``POST /v1/decisions`` than on Chat/Responses (#1484).

    ``now`` freezes the clock for ``effective_to`` promo windows (#2297).
    """
    if (billing_path or "").strip().lower() == "decisions" and model:
        decisions_key = matching_model_key(model, _DECISIONS_MODEL_PRICES)
        if decisions_key is not None:
            return _resolved_from_entry(_DECISIONS_MODEL_PRICES[decisions_key])
    table = getattr(pricing, "models", None) or {}
    entry = None
    matched_key: str | None = None
    if model:
        matched_key = matching_model_key(model, table)
        if matched_key is not None:
            entry = table[matched_key]
    if entry is not None:
        resolved = _resolved_from_entry(
            entry,
            input_tokens=input_tokens,
            table=table,
            exclude_keys={matched_key} if matched_key else set(),
            now=now,
            model_key=matched_key,
        )
        if resolved is not None:
            return resolved
    flat_per_1m = float(fallback_per_1k) * 1000.0
    return ResolvedPrice(
        input_per_1m=flat_per_1m, output_per_1m=flat_per_1m, is_fallback=True
    )


@dataclass(frozen=True)
class CostBreakdown:
    """USD split matching Kong AI Gateway 2.3.0 input/output cost (#2182).

    ``input_usd`` covers billable input + cached-read + cache-write tokens.
    ``output_usd`` covers completion tokens. Multipliers apply to both sides.
    """

    input_usd: float
    output_usd: float

    @property
    def total(self) -> float:
        return self.input_usd + self.output_usd


def cost_breakdown(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    pricing: object,
    *,
    fallback_per_1k: float,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_ttl: str | None = None,
    service_tier: str | None = None,
    region_pin: str | None = None,
    billing_path: str | None = None,
    usage_speed: str | None = None,
    completion_window: str | None = None,
    now: date | datetime | None = None,
    confirmed_service_tier: str | None = None,
    image_tokens: int = 0,
    cached_image_tokens: int = 0,
    batch_provider: str | None = None,
    inference_geo: str | None = None,
) -> CostBreakdown:
    """Input/output USD components; ``input + output == cost_usd(...)``.

    When ``image_tokens`` / ``cached_image_tokens`` are set (multimodal /
    gpt-image usage details), those tokens leave the text bucket and bill at
    published image rates; ``service_tier`` still multiplies every component
    (#2428).
    """
    price = resolve_price(
        model,
        pricing,
        fallback_per_1k=fallback_per_1k,
        input_tokens=input_tokens,
        billing_path=billing_path,
        now=now,
    )
    write_tokens = max(0, int(cache_write_tokens))
    image_tok = max(0, int(image_tokens))
    cached_image = min(max(0, int(cached_image_tokens)), image_tok)
    billable_image = max(0, image_tok - cached_image)
    if image_tok or cached_image:
        # Multimodal split: peel image tokens out of the text bucket (#2428).
        text_tokens = max(0, int(input_tokens) - image_tok)
        text_cached = max(0, int(cached_input_tokens))
        billable_input = max(0, text_tokens - text_cached)
        input_raw = billable_input / 1_000_000 * price.input_per_1m
        if text_cached and price.cached_input_per_1m is not None:
            input_raw += text_cached / 1_000_000 * price.cached_input_per_1m
        elif text_cached:
            input_raw += text_cached / 1_000_000 * price.input_per_1m
        if billable_image:
            input_raw += billable_image / 1_000_000 * image_input_rate_per_1m(
                model, price.input_per_1m
            )
        if cached_image:
            input_raw += cached_image / 1_000_000 * cached_image_input_rate_per_1m(
                model, price.cached_input_per_1m
            )
    else:
        # Text-only path: cached_input_tokens may exceed input_tokens (Anthropic).
        billable_input = max(0, input_tokens - cached_input_tokens)
        input_raw = billable_input / 1_000_000 * price.input_per_1m
        if cached_input_tokens and price.cached_input_per_1m is not None:
            input_raw += cached_input_tokens / 1_000_000 * price.cached_input_per_1m
        elif cached_input_tokens:
            input_raw += cached_input_tokens / 1_000_000 * price.input_per_1m
    if write_tokens:
        input_raw += write_tokens / 1_000_000 * _cache_write_rate(price, cache_ttl)
    output_raw = max(0, output_tokens) / 1_000_000 * price.output_per_1m
    batch = batch_factor(batch_provider) if batch_provider else 1.0
    if batch != 1.0:
        # Batch is an exclusive pricing mode over service tier, speed, and window.
        factor = batch * regional_processing_factor(region_pin, model, inference_geo)
    else:
        factor = (
            service_tier_factor(
                service_tier,
                model,
                now=now,
                pricing=pricing,
                confirmed_service_tier=confirmed_service_tier,
            )
            * regional_processing_factor(region_pin, model, inference_geo)
            * anthropic_speed_factor(usage_speed)
            * background_completion_window_factor(completion_window)
        )
    return CostBreakdown(input_usd=input_raw * factor, output_usd=output_raw * factor)


def cost_usd(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    pricing: object,
    *,
    fallback_per_1k: float,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_ttl: str | None = None,
    service_tier: str | None = None,
    region_pin: str | None = None,
    billing_path: str | None = None,
    usage_speed: str | None = None,
    completion_window: str | None = None,
    now: date | datetime | None = None,
    confirmed_service_tier: str | None = None,
    image_tokens: int = 0,
    cached_image_tokens: int = 0,
    batch_provider: str | None = None,
    inference_geo: str | None = None,
) -> float:
    return cost_breakdown(
        model,
        input_tokens,
        output_tokens,
        pricing,
        fallback_per_1k=fallback_per_1k,
        cached_input_tokens=cached_input_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_ttl=cache_ttl,
        service_tier=service_tier,
        region_pin=region_pin,
        billing_path=billing_path,
        usage_speed=usage_speed,
        completion_window=completion_window,
        now=now,
        confirmed_service_tier=confirmed_service_tier,
        image_tokens=image_tokens,
        cached_image_tokens=cached_image_tokens,
        batch_provider=batch_provider,
        inference_geo=inference_geo,
    ).total


def multi_agent_cost_breakdown(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    agent_usage: list[dict[str, Any]],
    pricing: object,
    *,
    fallback_per_1k: float,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_ttl: str | None = None,
    service_tier: str | None = None,
    region_pin: str | None = None,
    usage_speed: str | None = None,
    completion_window: str | None = None,
    now: date | datetime | None = None,
    confirmed_service_tier: str | None = None,
    batch_provider: str | None = None,
    inference_geo: str | None = None,
) -> CostBreakdown:
    """Cost-true multi_agent split: each nested row at its declared model (#1553).

    ``input_tokens`` / ``output_tokens`` are the metered totals (parent +
    subagents, see ``openai_token_usage``). Rows that carry tokens are billed
    with ``resolve_price`` on their own ``model`` — or the parent ``model`` when
    undeclared — and the remainder (the parent's own turn, plus every cache
    dimension) stays at the parent rate. Each priced row gets ``cost_usd`` so
    ``daari_meta.agent_usage`` shows the attribution. Rows without tokens
    (provider-cost-only) are left alone.
    """
    multipliers = dict(
        service_tier=service_tier,
        region_pin=region_pin,
        usage_speed=usage_speed,
        completion_window=completion_window,
        now=now,
        confirmed_service_tier=confirmed_service_tier,
        batch_provider=batch_provider,
        inference_geo=inference_geo,
    )
    nested_in = 0
    nested_out = 0
    input_usd = 0.0
    output_usd = 0.0
    for row in agent_usage or []:
        if not isinstance(row, dict):
            continue
        row_in = row.get("input_tokens")
        row_out = row.get("output_tokens")
        if row_in is None and row_out is None:
            continue
        row_in = max(0, int(row_in or 0))
        row_out = max(0, int(row_out or 0))
        row_model = row.get("model")
        billed_model = row_model if isinstance(row_model, str) and row_model.strip() else model
        parts = cost_breakdown(
            billed_model,
            row_in,
            row_out,
            pricing,
            fallback_per_1k=fallback_per_1k,
            **multipliers,
        )
        row["cost_usd"] = parts.total
        nested_in += row_in
        nested_out += row_out
        input_usd += parts.input_usd
        output_usd += parts.output_usd
    remainder = cost_breakdown(
        model,
        max(0, int(input_tokens) - nested_in),
        max(0, int(output_tokens) - nested_out),
        pricing,
        fallback_per_1k=fallback_per_1k,
        cached_input_tokens=cached_input_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_ttl=cache_ttl,
        **multipliers,
    )
    return CostBreakdown(
        input_usd=input_usd + remainder.input_usd,
        output_usd=output_usd + remainder.output_usd,
    )


def _cache_write_rate(price: ResolvedPrice, cache_ttl: str | None) -> float:
    """TTL-keyed write rates; missing/5m keeps today's input (or cache_write_per_1m).

    OpenAI Responses ``30m`` / ``12h`` use ``cache_write_30m_per_1m`` /
    ``cache_write_12h_per_1m`` (1.25× / 2.5× input totals) (#1843). Anthropic
    ``1h`` uses ``cache_write_1h_per_1m``. ``cache_write_per_1m`` (including 0)
    overrides the non-TTL write rate so a path can bill writes at $0.
    """
    ttl = (cache_ttl or "").strip().lower()
    if ttl in {"12h", "12hr"}:
        if price.cache_write_12h_per_1m is not None:
            return float(price.cache_write_12h_per_1m)
        return float(price.input_per_1m) * 2.5
    if ttl in {"30m", "30min"}:
        if price.cache_write_30m_per_1m is not None:
            return float(price.cache_write_30m_per_1m)
        return float(price.input_per_1m) * 1.25
    if ttl in {"1h", "1hr", "60m"}:
        if price.cache_write_1h_per_1m is not None:
            return float(price.cache_write_1h_per_1m)
        # Configured models should set the field; fall back to 2× input.
        return float(price.input_per_1m) * 2.0
    if price.cache_write_per_1m is not None:
        return float(price.cache_write_per_1m)
    return float(price.input_per_1m)


_RATE_FIELDS = (
    "input_per_1m",
    "output_per_1m",
    "cached_input_per_1m",
    "cache_write_1h_per_1m",
    "cache_write_30m_per_1m",
    "cache_write_12h_per_1m",
    "cache_write_per_1m",
    "input_threshold_tokens",
    "above_input_per_1m",
    "above_output_per_1m",
    "usd_per_minute",
    "usd_per_minute_standby",
    "usd_per_page",
)


def _alias_target(entry: object) -> str | None:
    """``alias_of`` wins over ``pricing_provider`` when both are set."""
    for name in ("alias_of", "pricing_provider"):
        raw = entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            return text
    return None


def _entry_rate_dict(entry: object) -> dict[str, float | int]:
    """Copy configured rate fields; omit unset / alias-only Nones."""
    out: dict[str, float | int] = {}
    for name in _RATE_FIELDS:
        if name == "input_threshold_tokens":
            value = _optional_int_field(entry, name)
        else:
            value = _optional_field(entry, name)
        if value is not None:
            out[name] = value
    return out


def _merged_rate_entry(
    entry: object,
    *,
    table: object | None,
    exclude_keys: set[str],
) -> dict[str, float | int] | None:
    """Alias chain + explicit overrides → one rate dict (no threshold applied)."""
    merged: dict[str, float | int] = {}
    alias = _alias_target(entry)
    if alias and table is not None:
        candidates = [k for k in list(table) if k not in exclude_keys]
        target_key = matching_model_key(alias, candidates)
        if target_key is not None:
            parent = _merged_rate_entry(
                table[target_key],
                table=table,
                exclude_keys=exclude_keys | {target_key},
            )
            if parent is not None:
                merged.update(parent)
    merged.update(_entry_rate_dict(entry))
    if "input_per_1m" not in merged or "output_per_1m" not in merged:
        return None
    return merged


_pricing_window_warnings: set[str] = set()


def _parse_effective_to(raw: object) -> datetime | None:
    """Parse ISO 8601 date or datetime as UTC; date-only → start of that UTC day."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            day = date.fromisoformat(text)
            return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _pricing_now(now: date | datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)
    return datetime(now.year, now.month, now.day, tzinfo=timezone.utc)


def _entry_attr(entry: object, name: str) -> object:
    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)


def _warn_pricing_window(key: str, reason: str, detail: dict[str, Any]) -> None:
    """Emit a once-per-key warning for malformed effective_to windows (#2297)."""
    if key in _pricing_window_warnings:
        return
    _pricing_window_warnings.add(key)
    from daari.gateway.request_log import log_gateway_event

    log_gateway_event(
        "pricing_effective_to_ignored",
        {"reason": reason, **detail},
    )


def _baseline_rates_if_active(
    entry: object,
    *,
    now: date | datetime | None,
    model_key: str | None,
) -> dict[str, float | int] | None:
    """Return baseline rates when the clock is on/after ``effective_to``.

    Malformed windows (unparseable date, missing/incomplete baseline) keep the
    top-level promo rates and emit a rate-limited warning — never bill $0.
    """
    raw_to = _entry_attr(entry, "effective_to")
    if raw_to is None or (isinstance(raw_to, str) and not raw_to.strip()):
        return None
    warn_key = model_key or str(raw_to)
    boundary = _parse_effective_to(raw_to)
    if boundary is None:
        _warn_pricing_window(
            warn_key,
            "unparseable_effective_to",
            {"effective_to": str(raw_to), "model": model_key},
        )
        return None
    baseline = _entry_attr(entry, "baseline")
    if baseline is None:
        _warn_pricing_window(
            warn_key,
            "missing_baseline",
            {"effective_to": str(raw_to), "model": model_key},
        )
        return None
    rates = _entry_rate_dict(baseline)
    if "input_per_1m" not in rates or "output_per_1m" not in rates:
        _warn_pricing_window(
            warn_key,
            "incomplete_baseline",
            {"effective_to": str(raw_to), "model": model_key},
        )
        return None
    if _pricing_now(now) >= boundary:
        return rates
    return None


def _resolved_from_entry(
    entry: object,
    *,
    input_tokens: int = 0,
    table: object | None = None,
    exclude_keys: set[str] | None = None,
    now: date | datetime | None = None,
    model_key: str | None = None,
) -> ResolvedPrice | None:
    """Resolve rates, following ``alias_of`` / ``pricing_provider`` when present.

    Returns None when an alias cannot be resolved and the entry has no
    explicit input/output rates (caller falls back to the flat rate).
    """
    baseline = _baseline_rates_if_active(entry, now=now, model_key=model_key)
    if baseline is not None:
        merged: dict[str, float | int] | None = dict(baseline)
    else:
        merged = _merged_rate_entry(
            entry, table=table, exclude_keys=set(exclude_keys or ())
        )
    if merged is None:
        return None

    input_rate = float(merged["input_per_1m"])
    output_rate = float(merged["output_per_1m"])
    cached_rate = (
        float(merged["cached_input_per_1m"]) if "cached_input_per_1m" in merged else None
    )
    write_1h = (
        float(merged["cache_write_1h_per_1m"])
        if "cache_write_1h_per_1m" in merged
        else None
    )
    write_30m = (
        float(merged["cache_write_30m_per_1m"])
        if "cache_write_30m_per_1m" in merged
        else None
    )
    write_12h = (
        float(merged["cache_write_12h_per_1m"])
        if "cache_write_12h_per_1m" in merged
        else None
    )
    write_rate = (
        float(merged["cache_write_per_1m"]) if "cache_write_per_1m" in merged else None
    )
    threshold = (
        int(merged["input_threshold_tokens"])
        if "input_threshold_tokens" in merged
        else None
    )
    above_input = (
        float(merged["above_input_per_1m"]) if "above_input_per_1m" in merged else None
    )
    above_output = (
        float(merged["above_output_per_1m"]) if "above_output_per_1m" in merged else None
    )
    if (
        threshold is not None
        and threshold > 0
        and int(input_tokens) >= threshold
        and above_input is not None
    ):
        if cached_rate is not None and input_rate > 0:
            cached_rate = cached_rate * (above_input / input_rate)
        if write_1h is not None and input_rate > 0:
            write_1h = write_1h * (above_input / input_rate)
        if write_30m is not None and input_rate > 0:
            write_30m = write_30m * (above_input / input_rate)
        if write_12h is not None and input_rate > 0:
            write_12h = write_12h * (above_input / input_rate)
        if write_rate is not None and input_rate > 0:
            write_rate = write_rate * (above_input / input_rate)
        input_rate = above_input
        if above_output is not None:
            output_rate = above_output
    return ResolvedPrice(
        input_per_1m=input_rate,
        output_per_1m=output_rate,
        cached_input_per_1m=cached_rate,
        cache_write_1h_per_1m=write_1h,
        cache_write_30m_per_1m=write_30m,
        cache_write_12h_per_1m=write_12h,
        cache_write_per_1m=write_rate,
        is_fallback=False,
        input_threshold_tokens=threshold,
    )


def _configured_model_ids(settings: object) -> list[str]:
    """Model ids an operator pointed at a local or org executor."""
    found: list[str] = []

    def add(value: object) -> None:
        if isinstance(value, str) and value.strip():
            found.append(value.strip())

    models = getattr(settings, "models", None)
    for name in ("l3", "l4", "l5"):
        add(getattr(models, name, None) if models is not None else None)
    decisions = getattr(settings, "decisions", None)
    for value in getattr(decisions, "local_models", None) or []:
        add(value)
    routing = getattr(settings, "routing", None)
    org = getattr(routing, "org_pool", None) if routing is not None else None
    add(getattr(org, "model", None) if org is not None else None)
    pool = getattr(routing, "local_pool", None) if routing is not None else None
    for backend in getattr(pool, "backends", None) or []:
        if isinstance(backend, dict):
            add(backend.get("model"))
        else:
            add(getattr(backend, "model", None))
    classifier = getattr(routing, "decision_classifier", None) if routing is not None else None
    add(getattr(classifier, "model", None) if classifier is not None else None)
    mlx = getattr(settings, "mlx", None)
    for value in (getattr(mlx, "models", None) or {}).values():
        add(value)
    return found


def pricing_warnings(settings: object) -> list[str]:
    """Models that will be costed at the flat fallback rate.

    Surfaced by `daari doctor` so silently-wrong spend reporting is visible
    rather than discovered on a bill. Frontier warnings require
    ``frontier.enabled``. Ollama ``:cloud`` ids are billed on the operator's
    Ollama account even when frontier is off, so those warn whenever a
    configured tier or pool model ends with ``:cloud`` and has no price.
    """
    frontier = getattr(settings, "frontier", None)
    pricing = getattr(settings, "pricing", None)
    fallback = 0.002
    if frontier is not None:
        fallback = float(getattr(frontier, "price_per_1k_tokens", 0.002) or 0.002)
    warnings: list[str] = []
    frontier_models: list[str] = []
    if frontier is not None and getattr(frontier, "enabled", False):
        scalar = getattr(frontier, "model", None)
        if scalar:
            frontier_models.append(scalar)
        for entry in getattr(frontier, "pool", None) or []:
            name = entry.get("model") if isinstance(entry, dict) else getattr(entry, "model", None)
            if name:
                frontier_models.append(name)
    for model in dict.fromkeys(frontier_models):
        if resolve_price(model, pricing, fallback_per_1k=fallback).is_fallback:
            warnings.append(
                f"no price configured for frontier model {model!r}; "
                f"costing it at the flat ${fallback}/1k fallback. "
                "Set pricing.models to report real spend."
            )
    cloud_models = [
        model for model in _configured_model_ids(settings) if is_ollama_cloud_model(model)
    ]
    for model in dict.fromkeys(cloud_models):
        if resolve_price(model, pricing, fallback_per_1k=fallback).is_fallback:
            warnings.append(
                f"no price configured for Ollama cloud model {model!r}; "
                f"costing it at the flat ${fallback}/1k fallback. "
                "Set pricing.models to report real spend."
            )
    table = getattr(pricing, "models", None) or {}
    for key, entry in table.items():
        alias = _alias_target(entry)
        if not alias:
            continue
        candidates = [k for k in table if k != key]
        if matching_model_key(alias, candidates) is None:
            warnings.append(
                f"pricing.models[{key!r}] alias_of/pricing_provider {alias!r} "
                "is unknown; costing it at the flat fallback unless this entry "
                "sets explicit rates. Set alias_of to a shipped or configured key."
            )
    return warnings


def _field(entry: object, name: str) -> float:
    if isinstance(entry, dict):
        return entry[name]
    return getattr(entry, name)


def _optional_field(entry: object, name: str) -> float | None:
    value = entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)
    return float(value) if value is not None else None


def _optional_int_field(entry: object, name: str) -> int | None:
    value = entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)
    if value is None:
        return None
    return int(value)
