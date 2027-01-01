"""OpenRouter-shaped `provider` object (G2 / #224)."""

from __future__ import annotations

from typing import Any, Iterable, Literal

from pydantic import BaseModel, model_validator


class ProviderPreferences(BaseModel):
    """Client routing constraints Cursor already sends to OpenRouter."""

    order: list[str] | None = None
    only: list[str] | None = None
    ignore: list[str] | None = None
    sort: Literal["price", "throughput", "latency"] | None = None
    zdr: bool = False
    # Restrict OpenRouter legs to Verified-ZDR-tier slots; implies zdr (#2769).
    verified_zdr: bool = False
    # Encrypted inference inside a Trusted Execution Environment (#2773).
    tee: bool = False
    data_collection: Literal["allow", "deny"] | None = None
    max_price: dict[str, Any] | None = None
    allow_fallbacks: bool | None = None
    allow_provisional_providers: bool | None = None
    allow_safety_retention_openai: bool | None = None
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None

    @model_validator(mode="after")
    def _verified_implies_zdr(self) -> ProviderPreferences:
        if self.verified_zdr and not self.zdr:
            self.zdr = True
        return self


class VerifiedZdrConflict(ValueError):
    """`verified_zdr: true` sent alongside an explicit `zdr: false` (#2769)."""

    def __init__(self) -> None:
        super().__init__("provider.verified_zdr implies provider.zdr; zdr: false conflicts")


class ProvisionalProvidersUnavailable(Exception):
    """`allow_provisional_providers: false` set, but only provisional slots match (#2513)."""

    def __init__(self) -> None:
        super().__init__(
            "all matching OpenRouter / marketplace L6 slots are provisional "
            "and allow_provisional_providers is false; refusing to drop the constraint"
        )


class ZdrUnavailable(Exception):
    """`zdr: true` was requested but no L6 slot declares zero-data-retention."""

    def __init__(self, *, verified: bool = False) -> None:
        self.verified = verified
        label = "verified_zdr" if verified else "zdr"
        super().__init__(
            f"no configured L6 provider declares {label}; refusing to drop the constraint"
        )


class TeeUnavailable(Exception):
    """`tee: true` was requested but no L6 slot can honor it (#2773)."""

    def __init__(self) -> None:
        super().__init__(
            "no configured L6 provider is OpenRouter or declares tee; "
            "refusing to drop the constraint"
        )


class ZdrSafetyRetentionUnavailable(Exception):
    """`zdr: true` + a Safety Retention dial false left only Safety Retention slots (#2540, #2553)."""

    def __init__(self, model: str | None = None, *, dial: str | None = None) -> None:
        self.model = model
        self.dial = dial or "allow_safety_retention_openai"
        suffix = f" for {model!r}" if model else ""
        class_label = {
            "allow_safety_retention_openai": "OpenAI",
            "allow_safety_retention_google": "Google",
            "allow_safety_retention_other": "non-OpenAI/Google",
        }.get(self.dial, "provider")
        super().__init__(
            f"only Safety Retention {class_label} endpoint(s) match under provider.zdr{suffix} "
            f"and {self.dial} is false; refusing to drop the ZDR constraint"
        )


class ZdrRetentionConflict(Exception):
    """`zdr: true` requested for a model Anthropic requires 30-day retention on (#2284)."""

    def __init__(self, model: str) -> None:
        self.model = model
        super().__init__(
            f"model {model!r} requires Anthropic 30-day data retention and is not "
            "available under zero data retention unless expressly authorized; "
            "refusing provider.zdr (set models.retention_authorized to override)"
        )


class RegionUnavailable(Exception):
    """region_pin set but no L6 slot declares a matching region (#466)."""

    def __init__(self, pin: str) -> None:
        self.pin = pin
        super().__init__(
            f"no configured L6 provider declares region={pin!r}; "
            "refusing to route out of the pinned region"
        )


def parse_provider(raw: Any) -> ProviderPreferences | None:
    if not raw or not isinstance(raw, dict):
        return None
    if raw.get("verified_zdr") is True and raw.get("zdr") is False:
        raise VerifiedZdrConflict()
    prefs = ProviderPreferences.model_validate(raw)
    if prefs.model_dump(exclude_defaults=True) == {}:
        return None
    return prefs


def as_openrouter_payload(prefs: ProviderPreferences) -> dict[str, Any]:
    # verified_zdr is a daari-side slot sieve; OpenRouter only sees zdr.
    return prefs.model_dump(
        exclude_none=True, exclude_defaults=True, exclude={"verified_zdr"}
    ) | ({"zdr": True} if prefs.zdr else {})


def apply_modality_provider(
    prefs: ProviderPreferences | None,
    *,
    base_url: str,
    slot_provider: str = "",
) -> tuple[dict[str, Any] | None, list[str]]:
    """Forward OpenRouter ``provider`` prefs on marketplace modality legs (#2429).

    Returns ``(payload_fragment_or_None, dropped_param_names)``. Non-marketplace
    slots strip honestly via ``dropped_params`` — never a silent drop.
    """
    if prefs is None:
        return None, []
    if (slot_provider or "").strip().lower() == "openrouter" or is_openrouter_base(base_url):
        return as_openrouter_payload(prefs), []
    return None, ["provider"]


def merge_provider_floor(
    client: ProviderPreferences | None,
    floor: Any,
    *,
    provisional_providers: Iterable[str] | None = None,
) -> ProviderPreferences | None:
    """Merge operator ``provider_floor`` under client prefs (#2418, #2513).

    Floor is a baseline: client may tighten (``zdr: true``, narrower ``only``,
    extra ``ignore``, ``allow_provisional_providers: false``) but cannot weaken
    (``zdr: false`` / ``data_collection: allow`` / ``allow_provisional_providers:
    true`` lose to the floor; ``only`` intersects).
    """
    if floor is None or not getattr(floor, "is_set", lambda: False)():
        return client

    floor_verified = bool(getattr(floor, "verified_zdr", None) is True)
    floor_tee = getattr(floor, "tee", None) is True
    floor_zdr = floor_verified or bool(getattr(floor, "zdr", None) is True)
    floor_dc = getattr(floor, "data_collection", None)
    floor_only = list(getattr(floor, "only", None) or []) or None
    floor_ignore = list(getattr(floor, "ignore", None) or []) or None
    floor_allow_provisional = getattr(floor, "allow_provisional_providers", None)
    deny_provisional = floor_allow_provisional is False
    floor_allow_sr = getattr(floor, "allow_safety_retention_openai", None)
    deny_sr = floor_allow_sr is False
    floor_allow_sr_google = getattr(floor, "allow_safety_retention_google", None)
    deny_sr_google = floor_allow_sr_google is False
    floor_allow_sr_other = getattr(floor, "allow_safety_retention_other", None)
    deny_sr_other = floor_allow_sr_other is False
    prov_ignore = (
        [str(item).strip() for item in (provisional_providers or ()) if str(item).strip()]
        if deny_provisional
        else []
    )

    if client is None:
        merged_ignore: list[str] = []
        seen: set[str] = set()
        for item in list(floor_ignore or []) + prov_ignore:
            if item not in seen:
                seen.add(item)
                merged_ignore.append(item)
        return ProviderPreferences(
            zdr=floor_zdr,
            verified_zdr=floor_verified,
            tee=floor_tee,
            data_collection=floor_dc if floor_dc in ("allow", "deny") else None,
            only=floor_only,
            ignore=merged_ignore or None,
            allow_provisional_providers=False if deny_provisional else None,
            allow_safety_retention_openai=False if deny_sr else None,
            allow_safety_retention_google=False if deny_sr_google else None,
            allow_safety_retention_other=False if deny_sr_other else None,
        )

    zdr = True if floor_zdr else bool(client.zdr)
    verified_zdr = True if floor_verified else bool(client.verified_zdr)
    if floor_dc == "deny":
        data_collection: Literal["allow", "deny"] | None = "deny"
    else:
        data_collection = client.data_collection

    if deny_provisional:
        allow_provisional: bool | None = False
    else:
        allow_provisional = client.allow_provisional_providers

    if deny_sr:
        allow_sr: bool | None = False
    else:
        allow_sr = client.allow_safety_retention_openai
    if deny_sr_google:
        allow_sr_google: bool | None = False
    else:
        allow_sr_google = client.allow_safety_retention_google
    if deny_sr_other:
        allow_sr_other: bool | None = False
    else:
        allow_sr_other = client.allow_safety_retention_other

    only: list[str] | None
    if floor_only is not None and client.only is not None:
        floor_set = set(floor_only)
        only = [item for item in client.only if item in floor_set]
    elif floor_only is not None:
        only = list(floor_only)
    else:
        only = list(client.only) if client.only is not None else None

    ignore: list[str] | None
    if floor_ignore is not None or prov_ignore or client.ignore is not None:
        seen = set()
        merged_ignore = []
        for item in list(floor_ignore or []) + prov_ignore + list(client.ignore or []):
            if item not in seen:
                seen.add(item)
                merged_ignore.append(item)
        ignore = merged_ignore or None
    else:
        ignore = None

    return client.model_copy(
        update={
            "zdr": zdr,
            "verified_zdr": verified_zdr,
            "tee": floor_tee or bool(client.tee),
            "data_collection": data_collection,
            "only": only,
            "ignore": ignore,
            "allow_provisional_providers": allow_provisional,
            "allow_safety_retention_openai": allow_sr,
            "allow_safety_retention_google": allow_sr_google,
            "allow_safety_retention_other": allow_sr_other,
        }
    )


def apply_provisional_policy(
    prefs: ProviderPreferences | None,
    *,
    allow_provisional: bool,
    provisional_providers: Iterable[str] = (),
) -> ProviderPreferences | None:
    """Enforce ``allow_provisional_providers=False`` floor on marketplace prefs (#2513)."""
    deny = (not allow_provisional) or (
        prefs is not None and prefs.allow_provisional_providers is False
    )
    if not deny:
        return prefs
    prov_ignore = [
        str(item).strip() for item in provisional_providers if str(item).strip()
    ]
    if prefs is None:
        return ProviderPreferences(
            allow_provisional_providers=False,
            ignore=prov_ignore or None,
        )
    merged_ignore: list[str] | None
    if prov_ignore or prefs.ignore is not None:
        seen: set[str] = set()
        combined: list[str] = []
        for item in prov_ignore + list(prefs.ignore or []):
            if item not in seen:
                seen.add(item)
                combined.append(item)
        merged_ignore = combined or None
    else:
        merged_ignore = None
    return prefs.model_copy(
        update={
            "allow_provisional_providers": False,
            "ignore": merged_ignore,
        }
    )


def is_openrouter_base(url: str) -> bool:
    return "openrouter.ai" in (url or "").lower()


def is_openrouter_slot(slot: Any) -> bool:
    """True when an L6 slot targets OpenRouter / marketplace routing."""
    slot_id = str(getattr(slot, "id", "") or "").strip().lower()
    if slot_id == "openrouter":
        return True
    executor = getattr(slot, "executor", None)
    if executor is not None:
        if str(getattr(executor, "provider", "") or "").strip().lower() == "openrouter":
            return True
        if is_openrouter_base(str(getattr(executor, "base_url", "") or "")):
            return True
    return is_openrouter_base(str(getattr(slot, "base_url", "") or ""))


def configured_frontier_slots(settings: Any) -> list[Any]:
    frontier = settings.frontier
    providers = list(getattr(frontier, "providers", None) or [])
    if providers:
        return providers
    from daari.config.settings import FrontierProviderConfig

    return [
        FrontierProviderConfig(
            id=frontier.provider,
            base_url=frontier.base_url,
            model=frontier.model,
            zdr=False,
        )
    ]


def require_zdr_slot(prefs: ProviderPreferences | None, slots: list[Any]) -> None:
    if prefs is None or not prefs.zdr:
        return
    if not any(bool(getattr(slot, "zdr", False)) for slot in slots):
        raise ZdrUnavailable()
    if prefs.verified_zdr and not any(slot_is_verified_zdr(slot) for slot in slots):
        raise ZdrUnavailable(verified=True)


TEE_SUFFIX = ":tee"


def has_tee_suffix(model: str | None) -> bool:
    return (model or "").strip().lower().endswith(TEE_SUFFIX)


def with_tee(prefs: ProviderPreferences | None) -> ProviderPreferences:
    if prefs is None:
        return ProviderPreferences(tee=True)
    if prefs.tee:
        return prefs
    return prefs.model_copy(update={"tee": True})


def slot_supports_tee(slot: Any) -> bool:
    return bool(getattr(slot, "tee", False)) or is_openrouter_slot(slot)


def require_tee_slot(prefs: ProviderPreferences | None, slots: list[Any]) -> None:
    if prefs is None or not prefs.tee:
        return
    if not any(slot_supports_tee(slot) for slot in slots):
        raise TeeUnavailable()


def modality_tee_targets(
    prefs: ProviderPreferences | None, model: str | None, targets: list[Any], settings: Any
) -> tuple[ProviderPreferences | None, list[Any]]:
    """Keep only TEE-capable L6 targets when ``tee`` is requested or floored."""
    slots = configured_frontier_slots(settings)
    floored = any(
        getattr(getattr(slot, "provider_floor", None), "tee", None) is True for slot in slots
    )
    if floored or has_tee_suffix(model):
        prefs = with_tee(prefs)
    if prefs is None or not prefs.tee:
        return prefs, targets
    declared = {str(slot.id) for slot in slots if getattr(slot, "tee", False)}
    capable = [
        target
        for target in targets
        if target.slot_id in declared
        or (target.slot_id or "").lower() == "openrouter"
        or is_openrouter_base(target.base_url)
    ]
    if not capable:
        raise TeeUnavailable()
    return prefs, capable


def modality_tee_model(model: str, target: Any) -> str:
    """Only OpenRouter understands the ``:tee`` suffix."""
    if has_tee_suffix(model) and not (
        (target.slot_id or "").lower() == "openrouter" or is_openrouter_base(target.base_url)
    ):
        return model.strip()[: -len(TEE_SUFFIX)]
    return model


def slot_is_verified_zdr(slot: Any) -> bool:
    return bool(getattr(slot, "zdr", False)) and bool(getattr(slot, "verified_zdr", False))


def effective_data_policy(settings: Any) -> dict[str, Any]:
    """Data policy every L6 leg enforces regardless of client prefs (#2769).

    A dial counts only when every configured frontier slot's ``provider_floor``
    enforces it; local-only deployments never leave the box, so they satisfy
    both ``zdr`` and ``verified_zdr``.
    """
    dials = (
        "allow_safety_retention_openai",
        "allow_safety_retention_google",
        "allow_safety_retention_other",
    )
    frontier = getattr(settings, "frontier", None)
    if frontier is None or not bool(getattr(frontier, "enabled", False)):
        return {"zdr": True, "verified_zdr": True, "local_only": True} | {
            dial: None for dial in dials
        }
    slots = configured_frontier_slots(settings)
    floors = [getattr(slot, "provider_floor", None) for slot in slots]

    def enforced(attr: str, *, slot_flag: str) -> bool:
        if not slots:
            return False
        for slot, floor in zip(slots, floors):
            if not bool(getattr(slot, slot_flag, False)):
                return False
            if floor is None:
                return False
            if getattr(floor, attr, None) is not True and not (
                attr == "zdr" and getattr(floor, "verified_zdr", None) is True
            ):
                return False
        return True

    zdr = enforced("zdr", slot_flag="zdr")
    verified = zdr and enforced("verified_zdr", slot_flag="verified_zdr")
    policy: dict[str, Any] = {"zdr": zdr, "verified_zdr": verified, "local_only": False}
    for dial in dials:
        pool_val = getattr(frontier, dial, None)
        denied = pool_val is False or (
            bool(slots)
            and all(floor is not None and getattr(floor, dial, None) is False for floor in floors)
        )
        policy[dial] = False if denied else pool_val
    return policy


def _is_openai_model_id(model: str | None) -> bool:
    blob = (model or "").strip().lower()
    return blob.startswith("openai/") or blob.startswith("openai.")


def _is_google_model_id(model: str | None) -> bool:
    blob = (model or "").strip().lower()
    return blob.startswith("google/") or blob.startswith("google.")


def _is_google_host(url: str) -> bool:
    base = (url or "").lower()
    return (
        "generativelanguage.googleapis.com" in base
        or "aiplatform.googleapis.com" in base
    )


def is_openai_target(model: str | None, slot: Any | None = None) -> bool:
    """True when the request model or slot targets an openai/* or OpenAI-hosted endpoint (#2540)."""
    if _is_openai_model_id(model):
        return True
    if slot is None:
        return False
    slot_id = str(getattr(slot, "id", "") or "").strip().lower()
    if slot_id == "openai":
        return True
    executor = getattr(slot, "executor", None)
    if executor is not None:
        if _is_openai_model_id(str(getattr(executor, "default_model", "") or "")):
            return True
        if str(getattr(executor, "provider", "") or "").strip().lower() == "openai":
            return True
        exec_base = str(getattr(executor, "base_url", "") or "").lower()
        if "api.openai.com" in exec_base or "chatgpt.com/backend-api/codex" in exec_base:
            return True
    if _is_openai_model_id(str(getattr(slot, "model", "") or "")):
        return True
    base = str(getattr(slot, "base_url", "") or "").lower()
    return "api.openai.com" in base or "chatgpt.com/backend-api/codex" in base


def is_google_target(model: str | None, slot: Any | None = None) -> bool:
    """True when the request model or slot targets a google/* or Google-hosted endpoint (#2553)."""
    if _is_google_model_id(model):
        return True
    if slot is None:
        return False
    slot_id = str(getattr(slot, "id", "") or "").strip().lower()
    if slot_id in {"google", "gemini"}:
        return True
    executor = getattr(slot, "executor", None)
    if executor is not None:
        if _is_google_model_id(str(getattr(executor, "default_model", "") or "")):
            return True
        provider = str(getattr(executor, "provider", "") or "").strip().lower()
        if provider in {"google", "gemini"}:
            return True
        if _is_google_host(str(getattr(executor, "base_url", "") or "")):
            return True
    if _is_google_model_id(str(getattr(slot, "model", "") or "")):
        return True
    return _is_google_host(str(getattr(slot, "base_url", "") or ""))


def is_other_target(model: str | None, slot: Any | None = None) -> bool:
    """True when the target is neither OpenAI- nor Google-class (#2553)."""
    return not is_openai_target(model, slot) and not is_google_target(model, slot)


def _dial_denied(
    *,
    prefs: ProviderPreferences | None,
    floor: Any,
    pool_dial: bool | None,
    meta_dial: bool | None,
    prefs_attr: str,
    floor_attr: str,
) -> bool:
    if pool_dial is False or meta_dial is False:
        return True
    if prefs is not None and getattr(prefs, prefs_attr, None) is False:
        return True
    if floor is not None and getattr(floor, floor_attr, None) is False:
        return True
    return False


def safety_retention_dial_for(model: str | None, slot: Any | None = None) -> str:
    """Named OpenRouter Safety Retention dial for this model/slot class (#2540, #2553)."""
    if is_openai_target(model, slot):
        return "allow_safety_retention_openai"
    if is_google_target(model, slot):
        return "allow_safety_retention_google"
    return "allow_safety_retention_other"


def apply_safety_retention_policy(
    prefs: ProviderPreferences | None,
    *,
    allow_safety_retention_openai: bool | None = None,
    allow_safety_retention_google: bool | None = None,
    allow_safety_retention_other: bool | None = None,
) -> ProviderPreferences | None:
    """Propagate Safety Retention dial=false on ZDR OpenRouter legs (#2540, #2553)."""
    if prefs is None or not prefs.zdr:
        return prefs
    updates: dict[str, bool] = {}
    for attr, pool_val in (
        ("allow_safety_retention_openai", allow_safety_retention_openai),
        ("allow_safety_retention_google", allow_safety_retention_google),
        ("allow_safety_retention_other", allow_safety_retention_other),
    ):
        deny = pool_val is False or getattr(prefs, attr, None) is False
        if deny and getattr(prefs, attr, None) is not False:
            updates[attr] = False
    if not updates:
        return prefs
    return prefs.model_copy(update=updates)


def require_zdr_safety_retention_ok(
    prefs: ProviderPreferences | None,
    slots: list[Any],
    *,
    model: str | None = None,
    pool_allow_safety_retention_openai: bool | None = None,
    meta_allow_safety_retention_openai: bool | None = None,
    pool_allow_safety_retention_google: bool | None = None,
    meta_allow_safety_retention_google: bool | None = None,
    pool_allow_safety_retention_other: bool | None = None,
    meta_allow_safety_retention_other: bool | None = None,
) -> None:
    """Fail closed when ZDR + a Safety Retention dial=false leaves only SR slots (#2540, #2553)."""
    if prefs is None or not prefs.zdr:
        return
    zdr_slots = [slot for slot in slots if bool(getattr(slot, "zdr", False))]
    if not zdr_slots:
        return
    kept = 0
    skipped_sr = False
    skipped_dial: str | None = None
    for slot in zdr_slots:
        if not bool(getattr(slot, "safety_retention", False)):
            kept += 1
            continue
        floor = getattr(slot, "provider_floor", None)
        dial = safety_retention_dial_for(model, slot)
        if dial == "allow_safety_retention_openai":
            deny = _dial_denied(
                prefs=prefs,
                floor=floor,
                pool_dial=pool_allow_safety_retention_openai,
                meta_dial=meta_allow_safety_retention_openai,
                prefs_attr="allow_safety_retention_openai",
                floor_attr="allow_safety_retention_openai",
            )
        elif dial == "allow_safety_retention_google":
            deny = _dial_denied(
                prefs=prefs,
                floor=floor,
                pool_dial=pool_allow_safety_retention_google,
                meta_dial=meta_allow_safety_retention_google,
                prefs_attr="allow_safety_retention_google",
                floor_attr="allow_safety_retention_google",
            )
        else:
            deny = _dial_denied(
                prefs=prefs,
                floor=floor,
                pool_dial=pool_allow_safety_retention_other,
                meta_dial=meta_allow_safety_retention_other,
                prefs_attr="allow_safety_retention_other",
                floor_attr="allow_safety_retention_other",
            )
        if deny:
            skipped_sr = True
            skipped_dial = dial
            continue
        kept += 1
    if kept == 0 and skipped_sr:
        raise ZdrSafetyRetentionUnavailable(model, dial=skipped_dial)


def require_zdr_retention_ok(
    prefs: ProviderPreferences | None,
    model: str | None,
    *,
    authorized: Iterable[str] | None = None,
) -> None:
    """Fail closed when ``provider.zdr`` targets a retention-required model (#2284)."""
    if prefs is None or not prefs.zdr:
        return
    if not model or not str(model).strip():
        return
    from daari.router.capabilities import is_retention_required_model
    from daari.pricing import matching_model_key

    blob = str(model).strip()
    if not is_retention_required_model(blob):
        return
    allow = tuple(str(item).strip() for item in (authorized or ()) if str(item).strip())
    if allow and matching_model_key(blob, allow) is not None:
        return
    raise ZdrRetentionConflict(blob)


def note_zdr_retention_conflict(metrics: Any | None, exc: BaseException) -> None:
    """Bump ``rejects[zdr_retention_required]`` when converting a retention refuse (#2441)."""
    if not isinstance(exc, ZdrRetentionConflict):
        return
    if metrics is not None and hasattr(metrics, "record_reject"):
        metrics.record_reject("zdr_retention_required")


def normalize_region(value: str | None) -> str:
    return (value or "").strip().lower()


def require_region_slot(region_pin: str | None, slots: list[Any]) -> None:
    pin = normalize_region(region_pin)
    if not pin:
        return
    if any(_slot_satisfies_region(slot, pin) for slot in slots):
        return
    raise RegionUnavailable(pin)


def filter_slots_for_region(region_pin: str | None, slots: list[Any]) -> list[Any]:
    pin = normalize_region(region_pin)
    if not pin:
        return list(slots)
    return [slot for slot in slots if _slot_satisfies_region(slot, pin)]


def slot_forwards_inference_geo(slot: Any) -> bool:
    """True when this slot can honor ``inference_geo`` on the wire (#2792)."""
    from daari.pricing import supports_inference_geo
    from daari.router.anthropic_messages import is_claude_api_compatible

    executor = getattr(slot, "executor", None) or slot
    provider = str(getattr(executor, "provider", "") or "")
    base = str(getattr(executor, "base_url", "") or "")
    model = str(getattr(executor, "default_model", "") or "")
    return is_claude_api_compatible(provider, base) and supports_inference_geo(model)


def filter_slots_for_inference_geo(inference_geo: str | None, slots: list[Any]) -> list[Any]:
    """Keep slots that can satisfy ``inference_geo=us``; fail closed otherwise (#2792)."""
    if inference_geo != "us":
        return slots
    kept = [
        slot
        for slot in slots
        if slot_forwards_inference_geo(slot) or _slot_satisfies_region(slot, "us")
    ]
    if not kept:
        raise RegionUnavailable("us")
    return kept


def _slot_satisfies_region(slot: Any, pin: str) -> bool:
    if normalize_region(getattr(slot, "region", "")) == pin:
        return True
    # OpenRouter in-region routing is hostname-based (#1052): a global
    # openrouter.ai slot can honor us/eu pins by rewriting the base URL.
    from daari.router.openrouter import openrouter_can_satisfy_region

    base = ""
    executor = getattr(slot, "executor", None)
    if executor is not None:
        base = str(getattr(executor, "base_url", "") or "")
    if not base:
        base = str(getattr(slot, "base_url", "") or "")
    return openrouter_can_satisfy_region(pin, base)


def usage_cost_and_cache(
    data: dict[str, Any],
) -> tuple[float | None, int | None, int]:
    """Return (reported_cost, cache_read_tokens, cache_write_tokens).

    OpenAI/OpenRouter: ``prompt_tokens_details.cached_tokens`` is cache read.
    Anthropic: ``cache_read_input_tokens`` / ``cache_creation_input_tokens``.
    Multi-agent (#1500): when nested agent costs exist and top-level ``usage.cost``
    already covers them, keep the aggregated cost; otherwise sum parent + nested.
    Compaction (#2831): when ``usage.iterations`` cache dims exceed top-level
    counters, add the difference so catalog billing sees the summarization pass.
    """
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    cost_raw = usage.get("cost")
    cost = float(cost_raw) if isinstance(cost_raw, (int, float)) else None
    try:
        from daari.observability.tokens import iteration_usage_totals, nested_agent_usages

        agents = nested_agent_usages(data)
        iterations = iteration_usage_totals(data)
    except Exception:
        agents = []
        iterations = None
    nested_costs = [float(a["cost"]) for a in agents if isinstance(a.get("cost"), (int, float))]
    if nested_costs:
        nested_sum = sum(nested_costs)
        if cost is not None and cost + 1e-12 >= nested_sum:
            pass  # aggregated top-level already includes subagents
        else:
            cost = (cost or 0.0) + nested_sum
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    input_details = usage.get("input_tokens_details")
    input_details = input_details if isinstance(input_details, dict) else {}
    cached_raw = (
        details.get("cached_tokens")
        or input_details.get("cached_tokens")
        or usage.get("cached_tokens")
        or usage.get("cache_read_input_tokens")
    )
    cached = int(cached_raw) if isinstance(cached_raw, (int, float)) and cached_raw >= 0 else None
    write_raw = (
        usage.get("cache_creation_input_tokens")
        or usage.get("cache_write_tokens")
        or input_details.get("cache_write_tokens")
    )
    write = int(write_raw) if isinstance(write_raw, (int, float)) and write_raw >= 0 else 0
    if iterations is not None:
        _iter_in, _iter_out, iter_cached, iter_write = iterations
        top_cached = cached or 0
        if iter_cached > top_cached:
            cached = top_cached + (iter_cached - top_cached)
        if iter_write > write:
            write = write + (iter_write - write)
    return cost, cached, write


WEB_SEARCH_USD = 0.01

# Responses output item type → pricing.server_tools key (#2197).
_OUTPUT_ITEM_TOOL_KEYS: dict[str, str] = {
    "web_search_call": "web_search",
    "web_fetch_call": "web_fetch",
    "file_search_call": "file_search",
    "code_interpreter_call": "code_execution",
    "code_execution_call": "code_execution",
}

# Anthropic usage.server_tool_use field → pricing.server_tools key.
_ANTHROPIC_TOOL_REQUEST_KEYS: dict[str, str] = {
    "web_search_requests": "web_search",
    "web_fetch_requests": "web_fetch",
    "file_search_requests": "file_search",
    "code_execution_requests": "code_execution",
}


def _positive_int(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def _count_web_search_items(output: list[Any]) -> int:
    """Billable web_search_call items: search / missing action only (#1770)."""
    item_count = 0
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "web_search_call":
            continue
        action = item.get("action")
        if action is None:
            item_count += 1
            continue
        if not isinstance(action, dict):
            continue
        action_type = action.get("type")
        if action_type in {None, "", "search"}:
            item_count += 1
    return item_count


def count_server_tool_usage(data: dict[str, Any]) -> dict[str, int]:
    """Count billable server-side tool calls from Responses + Anthropic shapes.

    For web_search, when both Responses items and Anthropic
    ``web_search_requests`` are present, bill the larger count (#1770). Other
    tools use the same max-not-sum rule when both shapes appear.
    """
    item_counts: dict[str, int] = {}
    output = data.get("output")
    if isinstance(output, list):
        web_items = _count_web_search_items(output)
        if web_items:
            item_counts["web_search"] = web_items
        for item in output:
            if not isinstance(item, dict):
                continue
            key = _OUTPUT_ITEM_TOOL_KEYS.get(str(item.get("type") or ""))
            if key is None or key == "web_search":
                continue
            item_counts[key] = item_counts.get(key, 0) + 1

    request_counts: dict[str, int] = {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    server = usage.get("server_tool_use")
    server = server if isinstance(server, dict) else {}
    for field, key in _ANTHROPIC_TOOL_REQUEST_KEYS.items():
        n = _positive_int(server.get(field))
        if n:
            request_counts[key] = n

    keys = set(item_counts) | set(request_counts)
    return {key: max(item_counts.get(key, 0), request_counts.get(key, 0)) for key in keys}


def resolve_server_tool_prices(pricing: Any = None) -> dict[str, float]:
    """Shipped defaults merged with ``pricing.server_tools`` (operator wins)."""
    from daari.config.settings import _DEFAULT_SERVER_TOOL_PRICES

    prices = {str(k): float(v) for k, v in _DEFAULT_SERVER_TOOL_PRICES.items()}
    configured = getattr(pricing, "server_tools", None) if pricing is not None else None
    if isinstance(configured, dict):
        for key, value in configured.items():
            try:
                prices[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
    return prices


def server_tool_fees(
    data: dict[str, Any],
    *,
    pricing: Any = None,
) -> tuple[float, dict[str, int]]:
    """Return (total_usd, tool_usage) for server-side tools (#2197).

    Fees sit outside service-tier / region / speed multipliers. Unknown or
    unpriced tool types contribute $0. ``tool_usage`` omits zero counts.
    """
    usage = count_server_tool_usage(data)
    if not usage:
        return 0.0, {}
    prices = resolve_server_tool_prices(pricing)
    total = 0.0
    for tool, count in usage.items():
        total += count * float(prices.get(tool, 0.0) or 0.0)
    return total, usage


def web_search_fee_usd(data: dict[str, Any], *, pricing: Any = None) -> float:
    """Bill Responses web_search_call and Anthropic web_search_requests once.

    Web-search only (legacy helper). ``open_page`` / ``find_in_page`` are not
    searches. When both shapes are present, bill the larger count (#1770).
    Prefer :func:`server_tool_fees` for multi-tool billing (#2197).
    """
    usage = count_server_tool_usage(data)
    count = int(usage.get("web_search", 0) or 0)
    if count <= 0:
        return 0.0
    prices = resolve_server_tool_prices(pricing)
    return count * float(prices.get("web_search", WEB_SEARCH_USD) or WEB_SEARCH_USD)
