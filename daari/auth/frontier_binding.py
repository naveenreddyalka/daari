"""Per-team / per-key frontier credential binding (team BYOK, #2216).

Opt-in: unbound tenants keep the global frontier key. Bound tenants sign L6
with their own credential (plain or ``secret://``) or pin a named pool slot.
"""

from __future__ import annotations

from typing import Any

from daari.security.secret_refs import REDACTED, SecretRefError, is_secret_ref, resolve_secret_ref

_UNSET = object()


class FrontierBindingError(RuntimeError):
    """Bound frontier credential missing, empty, or unresolvable — fail closed."""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def coerce_binding_value(raw: Any) -> str | None:
    """None clears; non-empty stripped string keeps; blank raises."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("frontier_api_key must be a string or null")
    text = raw.strip()
    if not text:
        raise ValueError("frontier_api_key must be non-empty when set")
    return text


def coerce_pool_name(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("frontier_pool must be a string or null")
    text = raw.strip()
    if not text:
        raise ValueError("frontier_pool must be non-empty when set")
    return text


def coerce_is_exclusive(raw: Any) -> bool:
    """Truthy exclusive dial; default False. Rejects non-bool non-null junk."""
    if raw is None or raw is False:
        return False
    if raw is True:
        return True
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in {"", "0", "false", "no", "off"}:
            return False
        if text in {"1", "true", "yes", "on"}:
            return True
    raise ValueError("frontier_is_exclusive must be a boolean")


def coerce_is_byok_only(raw: Any) -> bool:
    """Truthy provider-scoped BYOK-only dial (#2541); default False."""
    return _coerce_bool_dial(raw, "frontier_is_byok_only")


def coerce_is_required(raw: Any) -> bool:
    """Truthy model-scoped BYOK-required dial (#2552); default False."""
    return _coerce_bool_dial(raw, "frontier_is_required")


def _coerce_bool_dial(raw: Any, name: str) -> bool:
    if raw is None or raw is False:
        return False
    if raw is True:
        return True
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in {"", "0", "false", "no", "off"}:
            return False
        if text in {"1", "true", "yes", "on"}:
            return True
    raise ValueError(f"{name} must be a boolean")


def coerce_frontier_allowed_models(raw: Any) -> tuple[str, ...] | None:
    """None clears coverage to unrestricted. A list is an explicit model set."""
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        return (text,) if text else None
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    raise ValueError("frontier_allowed_models must be a list of strings or null")


def binding_from_meta(metadata: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if not isinstance(metadata, dict):
        return None, None
    key = metadata.get("frontier_api_key")
    pool = metadata.get("frontier_pool")
    key_out = str(key).strip() if isinstance(key, str) and str(key).strip() else None
    pool_out = str(pool).strip() if isinstance(pool, str) and str(pool).strip() else None
    return key_out, pool_out


def exclusive_from_meta(metadata: dict[str, Any] | None) -> bool:
    """OpenRouter-shaped ``is_exclusive`` dial on a team/key binding (#2510)."""
    if not isinstance(metadata, dict):
        return False
    try:
        return coerce_is_exclusive(metadata.get("frontier_is_exclusive"))
    except ValueError:
        return False


def byok_only_from_meta(metadata: dict[str, Any] | None) -> bool:
    """OpenRouter-shaped ``is_byok_only`` dial on a team/key binding (#2541)."""
    if not isinstance(metadata, dict):
        return False
    try:
        return coerce_is_byok_only(metadata.get("frontier_is_byok_only"))
    except ValueError:
        return False


def required_from_meta(metadata: dict[str, Any] | None) -> bool:
    """OpenRouter-shaped ``is_required`` dial on a team/key binding (#2552)."""
    if not isinstance(metadata, dict):
        return False
    try:
        return coerce_is_required(metadata.get("frontier_is_required"))
    except ValueError:
        return False


def allowed_models_from_meta(metadata: dict[str, Any] | None) -> tuple[str, ...] | None:
    """Explicit BYOK coverage list. Missing/null means unrestricted (#2552)."""
    if not isinstance(metadata, dict) or "frontier_allowed_models" not in metadata:
        return None
    try:
        return coerce_frontier_allowed_models(metadata.get("frontier_allowed_models"))
    except ValueError:
        return None


def credential_covers_model(patterns: Any, model: str) -> bool:
    """True when ``model`` is inside BYOK coverage. None patterns cover every model."""
    if patterns is None:
        return True
    name = (model or "").strip()
    if not name:
        return True
    from daari.auth.model_access import pattern_matches

    return any(pattern_matches(name, str(pattern)) for pattern in patterns)


def resolve_coverage_patterns(
    *,
    explicit: Any = None,
    access: Any = None,
) -> list[str] | None:
    """BYOK ``frontier_allowed_models`` wins; else the binding layer's allowlist.

    None means unrestricted (``is_required`` applies to every model).
    """
    chosen = explicit if explicit is not None else access
    if chosen is None:
        return None
    return [str(item) for item in chosen]


def write_binding_to_meta(
    metadata: dict[str, Any],
    *,
    frontier_api_key: str | None | object = _UNSET,
    frontier_pool: str | None | object = _UNSET,
    frontier_is_exclusive: bool | object = _UNSET,
    frontier_is_byok_only: bool | object = _UNSET,
    frontier_is_required: bool | object = _UNSET,
    frontier_allowed_models: Any = _UNSET,
    unset_sentinel: object | None = None,
) -> dict[str, Any]:
    """Mutate and return metadata. Pass ``unset_sentinel`` / ``_UNSET`` to leave a side alone."""
    meta = dict(metadata)
    sentinel = _UNSET if unset_sentinel is None else unset_sentinel
    if frontier_api_key is not sentinel:
        value = coerce_binding_value(frontier_api_key)
        if value is None:
            meta.pop("frontier_api_key", None)
        else:
            meta["frontier_api_key"] = value
    if frontier_pool is not sentinel:
        pool = coerce_pool_name(frontier_pool)
        if pool is None:
            meta.pop("frontier_pool", None)
        else:
            meta["frontier_pool"] = pool
    if frontier_is_exclusive is not sentinel:
        if coerce_is_exclusive(frontier_is_exclusive):
            meta["frontier_is_exclusive"] = True
        else:
            meta.pop("frontier_is_exclusive", None)
    if frontier_is_byok_only is not sentinel:
        if coerce_is_byok_only(frontier_is_byok_only):
            _require_serving_binding(meta, "frontier_is_byok_only")
            meta["frontier_is_byok_only"] = True
        else:
            meta.pop("frontier_is_byok_only", None)
    if frontier_is_required is not sentinel:
        if coerce_is_required(frontier_is_required):
            _require_serving_binding(meta, "frontier_is_required")
            meta["frontier_is_required"] = True
        else:
            meta.pop("frontier_is_required", None)
    if frontier_allowed_models is not sentinel:
        models = coerce_frontier_allowed_models(frontier_allowed_models)
        if models is None:
            meta.pop("frontier_allowed_models", None)
        else:
            _require_serving_binding(meta, "frontier_allowed_models")
            meta["frontier_allowed_models"] = list(models)
    _drop_orphan_byok_dials(meta)
    return meta


def _require_serving_binding(meta: dict[str, Any], name: str) -> None:
    key_bound, pool_bound = binding_from_meta(meta)
    if not (key_bound or pool_bound):
        raise ValueError(f"{name} requires a bound frontier_api_key or frontier_pool")
    if meta.get("frontier_fallback_only") is True:
        raise ValueError(f"{name} cannot be combined with fallback-only credentials")


def _drop_orphan_byok_dials(meta: dict[str, Any]) -> None:
    """Clear provider dials when the credential and pool pin are both gone."""
    key_bound, pool_bound = binding_from_meta(meta)
    if key_bound or pool_bound:
        return
    meta.pop("frontier_is_byok_only", None)
    meta.pop("frontier_is_required", None)
    meta.pop("frontier_allowed_models", None)


def effective_exclusive(
    *,
    key_api_key: str | None = None,
    key_pool: str | None = None,
    key_exclusive: bool = False,
    team_api_key: str | None = None,
    team_pool: str | None = None,
    team_exclusive: bool = False,
) -> bool:
    """Exclusive dial follows the layer that supplies the effective binding (#2510)."""
    if key_api_key or key_pool:
        return bool(key_exclusive)
    if team_api_key or team_pool:
        return bool(team_exclusive)
    return False


def effective_byok_only(
    *,
    key_api_key: str | None = None,
    key_pool: str | None = None,
    key_byok_only: bool = False,
    team_api_key: str | None = None,
    team_pool: str | None = None,
    team_byok_only: bool = False,
) -> bool:
    """Provider-scoped BYOK-only dial follows the layer supplying the binding (#2541)."""
    if key_api_key or key_pool:
        return bool(key_byok_only)
    if team_api_key or team_pool:
        return bool(team_byok_only)
    return False


def effective_required(
    *,
    key_api_key: str | None = None,
    key_pool: str | None = None,
    key_required: bool = False,
    team_api_key: str | None = None,
    team_pool: str | None = None,
    team_required: bool = False,
) -> bool:
    """Model-scoped is_required dial follows the layer supplying the binding (#2552).

    Interaction with sibling dials (OpenRouter precedence): ``frontier_is_exclusive``
    fails closed with no provider fallthrough. When both ``frontier_is_byok_only``
    and ``frontier_is_required`` are true, byok-only wins and blocks shared capacity
    for the whole provider family. ``is_required`` alone skips shared slots only for
    models the credential covers (``frontier_allowed_models``, else the binding
    layer's ``allowed_models``; unset means every model).
    """
    if key_api_key or key_pool:
        return bool(key_required)
    if team_api_key or team_pool:
        return bool(team_required)
    return False


def raise_exclusive_miss(
    *,
    reason: str,
    source: str | None = None,
    metrics: Any = None,
) -> None:
    """Fail closed when an exclusive BYOK binding cannot serve the request."""
    record_frontier_binding(metrics, outcome="exclusive_miss", source=source)
    raise FrontierBindingError(
        f"exclusive frontier credential cannot serve this request: {reason}",
        status_code=404,
    )


def raise_byok_only_miss(
    *,
    reason: str,
    source: str | None = None,
    metrics: Any = None,
) -> None:
    """Fail closed when byok_only blocked shared capacity and no unrelated provider remained (#2541)."""
    record_frontier_binding(metrics, outcome="byok_only_miss", source=source)
    raise FrontierBindingError(
        f"byok_only frontier credential cannot serve this request (shared capacity blocked): {reason}",
        status_code=404,
    )


def raise_required_miss(
    *,
    reason: str,
    source: str | None = None,
    metrics: Any = None,
) -> None:
    """Fail closed when is_required blocked shared capacity for a covered model (#2552)."""
    record_frontier_binding(metrics, outcome="is_required_miss", source=source)
    raise FrontierBindingError(
        "is_required frontier credential cannot serve this request "
        f"(shared capacity blocked for covered models): {reason}",
        status_code=404,
    )

def redact_binding_value(raw: str | None) -> str | None:
    """Admin reads never echo the credential — only a redaction marker when bound."""
    if raw is None or not str(raw).strip():
        return None
    return REDACTED


def resolve_bound_key(raw: str | None) -> str:
    """Resolve a binding to the upstream credential. Fail closed on empty/ref errors."""
    if raw is None or not str(raw).strip():
        raise FrontierBindingError("frontier binding is empty", status_code=502)
    text = str(raw).strip()
    try:
        if is_secret_ref(text):
            value = resolve_secret_ref(text)
        else:
            value = text
    except SecretRefError as exc:
        raise FrontierBindingError(
            f"frontier binding unresolvable: {exc}", status_code=502
        ) from exc
    if not value or not str(value).strip():
        raise FrontierBindingError("frontier binding resolved empty", status_code=502)
    return str(value).strip()


def effective_binding(
    *,
    key_api_key: str | None = None,
    key_pool: str | None = None,
    team_api_key: str | None = None,
    team_pool: str | None = None,
) -> tuple[str | None, str | None]:
    """Key binding wins over team; either side may supply only a pool pin."""
    api_key = key_api_key or team_api_key
    pool = key_pool or team_pool
    return api_key, pool


def binding_source(key_value: str | None, team_value: str | None) -> str | None:
    """Which layer supplied one side of the effective binding (same precedence)."""
    if key_value:
        return "key"
    if team_value:
        return "team"
    return None


def record_frontier_binding(metrics: Any, *, outcome: str, source: str | None) -> None:
    """Count a binding outcome where the binding is consumed (#2316).

    No-op without a Metrics sink so pool/door code paths never fail on
    observability. Global-key traffic must not call this.
    """
    if metrics is None or not hasattr(metrics, "record_frontier_binding"):
        return
    metrics.record_frontier_binding(outcome=outcome, source=source)
CREDENTIAL_SOURCE_GLOBAL = "global"
CREDENTIAL_SOURCE_TEAM = "team"
CREDENTIAL_SOURCE_KEY = "key"


def binding_credential_source(
    *,
    key_api_key: str | None = None,
    team_api_key: str | None = None,
) -> str | None:
    """Which credential signs L6 for this binding (#2314); None when unbound.

    Mirrors ``effective_binding`` precedence: key over team. A pool pin alone
    still signs with the slot's shared (global) key, so it is not a source.
    """
    if key_api_key:
        return CREDENTIAL_SOURCE_KEY
    if team_api_key:
        return CREDENTIAL_SOURCE_TEAM
    return None


def credential_source_for_meta(meta: Any) -> str:
    """``global`` | ``team`` | ``key`` for the request about to hit L6 (#2314).

    A bound ``frontier_api_key`` without a recorded origin is attributed to the
    key, the most specific scope that can set it directly.
    """
    explicit = getattr(meta, "frontier_credential_source", None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if getattr(meta, "frontier_api_key", None):
        return CREDENTIAL_SOURCE_KEY
    return CREDENTIAL_SOURCE_GLOBAL
