"""Multi-provider L6 pool: fallback chains, weighted key rotation, breakers.

Issue #109 / Roadmap F2. Wraps one or more FrontierExecutor instances and
presents the same execute() signature the router already calls, so existing
escalation, budget, slim/compress/scrub paths are unchanged.
"""

from __future__ import annotations

import hashlib
import itertools
import os
import random
from dataclasses import dataclass, field
from typing import Any

from daari.gateway.internal import InternalRequest, InternalResponse
from daari.gateway.provider_prefs import (
    ProvisionalProvidersUnavailable,
    ZdrRetentionConflict,
    ZdrSafetyRetentionUnavailable,
    apply_provisional_policy,
    apply_safety_retention_policy,
    filter_slots_for_inference_geo,
    filter_slots_for_region,
    is_openrouter_slot,
    merge_provider_floor,
    normalize_region,
    require_region_slot,
    require_tee_slot,
    require_zdr_retention_ok,
    require_zdr_slot,
    safety_retention_dial_for,
    slot_is_verified_zdr,
    slot_supports_tee,
    with_tee,
)
from daari.observability.trace import add_step
from daari.router.breaker_redis import share_key_for
from daari.router.circuit_breaker import (
    CircuitBreaker,
    counts_as_hard_provider_failure,
    is_tenant_credential_auth_failure,
)
from daari.router.retry import RetryPolicy, is_retryable, resolve_upstream_policy, status_of
from daari.router.frontier import FrontierExecutor
from daari.security.egress_url import EgressUrlBlocked, resolve_trusted_custom_hosts
from daari.router.http_pool import pool_limits_from_settings
from daari.auth.frontier_binding import (
    FrontierBindingError,
    credential_source_for_meta,
    raise_byok_only_miss,
    raise_required_miss,
    raise_exclusive_miss,
    record_frontier_binding,
    resolve_bound_key,
)
from daari.security.secret_refs import SecretRefError, current_secret


def _pool_metrics(slots: list[ProviderSlot]) -> Any:
    """Shared Metrics sink: router stamps the same instance on every slot executor."""
    for slot in slots:
        metrics = getattr(getattr(slot, "executor", None), "metrics", None)
        if metrics is not None:
            return metrics
    return None


_KNOWN_PROVIDER_FAMILIES: tuple[tuple[str, str], ...] = (
    ("api.anthropic.com", "anthropic"),
    ("api.openai.com", "openai"),
    ("chatgpt.com/backend-api/codex", "openai"),
    ("openrouter.ai", "openrouter"),
    ("generativelanguage.googleapis.com", "google"),
    ("api.groq.com", "groq"),
    ("api.together.xyz", "together"),
    ("api.fireworks.ai", "fireworks"),
    ("api.mistral.ai", "mistral"),
    ("api.x.ai", "xai"),
    ("api.deepseek.com", "deepseek"),
)

_KNOWN_PROVIDER_PREFIXES: tuple[str, ...] = (
    "anthropic",
    "openai",
    "openrouter",
    "google",
    "gemini",
    "groq",
    "together",
    "fireworks",
    "mistral",
    "xai",
    "deepseek",
)


def _provider_family_for_slot(slot: ProviderSlot) -> str:
    """Normalize a slot to its frontier provider lab for is_byok_only skips (#2541)."""
    from urllib.parse import urlparse

    executor = getattr(slot, "executor", None)
    base = str(getattr(executor, "base_url", "") or getattr(slot, "base_url", "") or "").lower()
    for needle, family in _KNOWN_PROVIDER_FAMILIES:
        if needle in base:
            return family
    for raw in (
        getattr(executor, "provider", "") if executor is not None else "",
        getattr(slot, "id", ""),
    ):
        text = str(raw or "").strip().lower()
        for prefix in _KNOWN_PROVIDER_PREFIXES:
            if text == prefix or text.startswith(f"{prefix}-") or text.startswith(f"{prefix}_"):
                return prefix
    if base:
        host = (urlparse(base).netloc or "").strip().lower()
        if host:
            return host
    return str(getattr(slot, "id", "") or "").strip().lower() or "unknown"


def _binding_source_for_request(request: InternalRequest) -> str | None:
    return (
        getattr(request.meta, "frontier_api_key_source", None)
        or getattr(request.meta, "frontier_pool_source", None)
    )


def _binding_present(request: InternalRequest) -> bool:
    return bool(
        getattr(request.meta, "frontier_api_key", None)
        or getattr(request.meta, "frontier_pool", None)
    )


def _byok_only_active(request: InternalRequest) -> bool:
    return bool(getattr(request.meta, "frontier_is_byok_only", False)) and _binding_present(
        request
    )


def _is_required_active(request: InternalRequest) -> bool:
    """Model-scoped shared-capacity block. byok_only wins when both are set (#2552)."""
    if _byok_only_active(request):
        return False
    return bool(getattr(request.meta, "frontier_is_required", False)) and _binding_present(
        request
    )


def _slot_covered_by_required(request: InternalRequest, slot: ProviderSlot) -> bool:
    from daari.auth.frontier_binding import credential_covers_model

    model = str(getattr(getattr(slot, "executor", None), "default_model", "") or "")
    return credential_covers_model(
        getattr(request.meta, "frontier_allowed_models", None),
        model,
    )


def _note_required_block(
    request: InternalRequest,
    slot: ProviderSlot,
    family: str,
    blocked: set[str],
) -> None:
    if _slot_covered_by_required(request, slot):
        blocked.add(family)


def _slots_for_request(request: InternalRequest, slots: list[ProviderSlot]) -> list[ProviderSlot]:
    """Apply optional named frontier_pool pin from team/key BYOK (#2216)."""
    pin = getattr(request.meta, "frontier_pool", None)
    if not pin:
        return slots
    wanted = str(pin).strip()
    matched = [slot for slot in slots if slot.id == wanted]
    if not matched:
        source = getattr(request.meta, "frontier_pool_source", None)
        if getattr(request.meta, "frontier_is_exclusive", False):
            raise_exclusive_miss(
                reason=f"frontier_pool {wanted!r} is not a configured provider slot",
                source=source,
                metrics=_pool_metrics(slots),
            )
        if getattr(request.meta, "frontier_is_byok_only", False):
            raise_byok_only_miss(
                reason=f"frontier_pool {wanted!r} is not a configured provider slot",
                source=source,
                metrics=_pool_metrics(slots),
            )
        if _is_required_active(request):
            raise_required_miss(
                reason=f"frontier_pool {wanted!r} is not a configured provider slot",
                source=source,
                metrics=_pool_metrics(slots),
            )
        record_frontier_binding(
            _pool_metrics(slots),
            outcome="pin_unmatched",
            source=source,
        )
        raise FrontierBindingError(
            f"frontier_pool {wanted!r} is not a configured provider slot",
            status_code=502,
        )
    return matched


def _provisional_denied_for_slot(
    request: InternalRequest,
    slot: ProviderSlot,
    *,
    pool_allow_provisional: bool,
) -> bool:
    """True when provisional providers are disallowed for this request + slot (#2513)."""
    if not pool_allow_provisional:
        return True
    if getattr(request.meta, "allow_provisional_providers", None) is False:
        return True
    if request.provider is not None and request.provider.allow_provisional_providers is False:
        return True
    floor = getattr(slot, "provider_floor", None)
    if floor is not None and getattr(floor, "allow_provisional_providers", None) is False:
        return True
    return False


def _filter_slots_for_provisional(
    request: InternalRequest,
    slots: list[ProviderSlot],
    *,
    pool_allow_provisional: bool,
) -> list[ProviderSlot]:
    """Exclude provisional OpenRouter/marketplace slots when disallowed; fail closed (#2513)."""
    if not slots:
        return slots
    kept: list[ProviderSlot] = []
    skipped_provisional = False
    for slot in slots:
        if (
            is_openrouter_slot(slot)
            and bool(getattr(slot, "provisional", False))
            and _provisional_denied_for_slot(
                request, slot, pool_allow_provisional=pool_allow_provisional
            )
        ):
            skipped_provisional = True
            add_step(
                "frontier_skip",
                provider=slot.id,
                reason="provisional_provider",
            )
            continue
        kept.append(slot)
    if not kept and skipped_provisional:
        raise ProvisionalProvidersUnavailable()
    return kept


def _safety_retention_denied_for_slot(
    request: InternalRequest,
    slot: ProviderSlot,
    *,
    pool_allow_safety_retention_openai: bool | None = None,
    pool_allow_safety_retention_google: bool | None = None,
    pool_allow_safety_retention_other: bool | None = None,
    dial: str | None = None,
) -> bool:
    """True when the class Safety Retention dial is disallowed for this request + slot (#2540, #2553)."""
    resolved = dial or safety_retention_dial_for(request.model, slot)
    if resolved == "allow_safety_retention_openai":
        pool_dial = pool_allow_safety_retention_openai
        meta_dial = getattr(request.meta, "allow_safety_retention_openai", None)
        prefs_dial = (
            request.provider.allow_safety_retention_openai
            if request.provider is not None
            else None
        )
        floor_attr = "allow_safety_retention_openai"
    elif resolved == "allow_safety_retention_google":
        pool_dial = pool_allow_safety_retention_google
        meta_dial = getattr(request.meta, "allow_safety_retention_google", None)
        prefs_dial = (
            request.provider.allow_safety_retention_google
            if request.provider is not None
            else None
        )
        floor_attr = "allow_safety_retention_google"
    else:
        pool_dial = pool_allow_safety_retention_other
        meta_dial = getattr(request.meta, "allow_safety_retention_other", None)
        prefs_dial = (
            request.provider.allow_safety_retention_other
            if request.provider is not None
            else None
        )
        floor_attr = "allow_safety_retention_other"
    if pool_dial is False or meta_dial is False or prefs_dial is False:
        return True
    floor = getattr(slot, "provider_floor", None)
    if floor is not None and getattr(floor, floor_attr, None) is False:
        return True
    return False


def _filter_slots_for_zdr_safety_retention(
    request: InternalRequest,
    slots: list[ProviderSlot],
    *,
    pool_allow_safety_retention_openai: bool | None = None,
    pool_allow_safety_retention_google: bool | None = None,
    pool_allow_safety_retention_other: bool | None = None,
) -> list[ProviderSlot]:
    """Exclude Safety Retention slots under ZDR when the class dial denies; fail closed (#2540, #2553)."""
    prefs = request.provider
    if prefs is None or not prefs.zdr or not slots:
        return slots
    kept: list[ProviderSlot] = []
    skipped_sr = False
    skipped_dial: str | None = None
    for slot in slots:
        if not bool(getattr(slot, "safety_retention", False)):
            kept.append(slot)
            continue
        dial = safety_retention_dial_for(request.model, slot)
        if _safety_retention_denied_for_slot(
            request,
            slot,
            pool_allow_safety_retention_openai=pool_allow_safety_retention_openai,
            pool_allow_safety_retention_google=pool_allow_safety_retention_google,
            pool_allow_safety_retention_other=pool_allow_safety_retention_other,
            dial=dial,
        ):
            skipped_sr = True
            skipped_dial = dial
            reason = {
                "allow_safety_retention_openai": "zdr_safety_retention_openai",
                "allow_safety_retention_google": "zdr_safety_retention_google",
                "allow_safety_retention_other": "zdr_safety_retention_other",
            }.get(dial, "zdr_safety_retention")
            add_step(
                "frontier_skip",
                provider=slot.id,
                reason=reason,
            )
            continue
        kept.append(slot)
    if not kept and skipped_sr:
        raise ZdrSafetyRetentionUnavailable(request.model, dial=skipped_dial)
    return kept


def _request_with_slot_floor(
    request: InternalRequest,
    slot: ProviderSlot,
    *,
    pool_allow_provisional: bool = True,
    provisional_providers: tuple[str, ...] = (),
    pool_allow_safety_retention_openai: bool | None = None,
    pool_allow_safety_retention_google: bool | None = None,
    pool_allow_safety_retention_other: bool | None = None,
) -> InternalRequest:
    """Apply this slot's operator provider_floor and provisional/ZDR dials (#2418, #2513, #2540, #2553)."""
    floor = getattr(slot, "provider_floor", None)
    merged = request.provider
    if floor is not None and getattr(floor, "is_set", lambda: False)():
        merged = merge_provider_floor(
            merged,
            floor,
            provisional_providers=provisional_providers if is_openrouter_slot(slot) else (),
        )
    if is_openrouter_slot(slot):
        deny_provisional = _provisional_denied_for_slot(
            request, slot, pool_allow_provisional=pool_allow_provisional
        )
        merged = apply_provisional_policy(
            merged,
            allow_provisional=not deny_provisional,
            provisional_providers=provisional_providers,
        )
        deny_openai = _safety_retention_denied_for_slot(
            request,
            slot,
            pool_allow_safety_retention_openai=pool_allow_safety_retention_openai,
            dial="allow_safety_retention_openai",
        )
        deny_google = _safety_retention_denied_for_slot(
            request,
            slot,
            pool_allow_safety_retention_google=pool_allow_safety_retention_google,
            dial="allow_safety_retention_google",
        )
        deny_other = _safety_retention_denied_for_slot(
            request,
            slot,
            pool_allow_safety_retention_other=pool_allow_safety_retention_other,
            dial="allow_safety_retention_other",
        )
        merged = apply_safety_retention_policy(
            merged,
            allow_safety_retention_openai=False if deny_openai else None,
            allow_safety_retention_google=False if deny_google else None,
            allow_safety_retention_other=False if deny_other else None,
        )
    if merged is request.provider:
        return request
    return request.model_copy(update={"provider": merged})


def _prefs_with_floors(request: InternalRequest, slots: list[ProviderSlot]) -> Any:
    """Merge floors from candidate slots for the ZDR gate (#2418)."""
    prefs = request.provider
    for slot in slots:
        floor = getattr(slot, "provider_floor", None)
        if floor is None or not getattr(floor, "is_set", lambda: False)():
            continue
        prefs = merge_provider_floor(prefs, floor)
    return prefs


def _sieve_zdr_slots(prefs: Any, slots: list[ProviderSlot]) -> list[ProviderSlot]:
    """Keep zdr (and, under verified_zdr, Verified-ZDR-tier) slots (#2769)."""
    if prefs is None or not prefs.zdr:
        return slots
    verified = bool(getattr(prefs, "verified_zdr", False))
    add_step("zdr_enforced", verified=verified)
    if verified:
        return [slot for slot in slots if slot_is_verified_zdr(slot)]
    return [slot for slot in slots if slot.zdr]


def _sieve_tee_slots(prefs: Any, slots: list[ProviderSlot]) -> list[ProviderSlot]:
    """Keep OpenRouter and declared-TEE slots under `provider.tee` (#2773)."""
    if prefs is None or not getattr(prefs, "tee", False):
        return slots
    require_tee_slot(prefs, slots)
    add_step("tee_enforced")
    return [slot for slot in slots if slot_supports_tee(slot)]


def _request_with_gated_tee(request: InternalRequest, prefs: Any) -> InternalRequest:
    """Carry a floor-imposed `tee` onto every surviving slot's leg."""
    if prefs is None or not getattr(prefs, "tee", False):
        return request
    if request.provider is not None and request.provider.tee:
        return request
    return request.model_copy(update={"provider": with_tee(request.provider)})


def _key_for_slot(slot: ProviderSlot, request: InternalRequest) -> str | None:
    """Resolve per-attempt key; team/key BYOK overrides slot rotation (#2216)."""
    bound = getattr(request.meta, "frontier_api_key", None)
    if bound:
        metrics = getattr(slot.executor, "metrics", None)
        source = getattr(request.meta, "frontier_api_key_source", None)
        try:
            key = resolve_bound_key(bound)
        except FrontierBindingError:
            record_frontier_binding(metrics, outcome="unresolvable", source=source)
            raise
        record_frontier_binding(metrics, outcome="signed", source=source)
        return key
    return slot.pick_key()


def _tenant_credential_sent(request: InternalRequest) -> bool:
    """True when this attempt signed with ``request.meta.frontier_api_key``."""
    return bool(getattr(request.meta, "frontier_api_key", None))


def _note_slot_failure(
    slot: ProviderSlot,
    exc: BaseException,
    *,
    tenant_credential_sent: bool,
) -> None:
    """Count slot health. Tenant-credential 401/403 must not open the shared breaker."""
    if is_tenant_credential_auth_failure(exc, tenant_credential_sent=tenant_credential_sent):
        add_step(
            "frontier_auth_failed_tenant_credential",
            provider=slot.id,
            status=status_of(exc),
        )
        return
    if counts_as_hard_provider_failure(exc):
        slot.breaker.record_failure()


@dataclass
class ProviderSlot:
    id: str
    executor: FrontierExecutor
    keys: list[str]
    weight: float = 1.0
    zdr: bool = False
    verified_zdr: bool = False
    tee: bool = False
    safety_retention: bool = False
    provisional: bool = False
    region: str = ""
    provider_floor: Any = None
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    _key_cycle: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.keys:
            # Deterministic rotate order seeded by provider id so restarts
            # don't reshuffle mid-flight; weights applied at pick time.
            order = list(self.keys)
            rng = random.Random(int(hashlib.sha256(self.id.encode()).hexdigest()[:8], 16))
            rng.shuffle(order)
            self._key_cycle = itertools.cycle(order)

    def pick_key(self) -> str | None:
        # secret://oauth keys re-mint near expiry (#321); plain keys pass through.
        if not self.keys:
            return current_secret(self.executor.api_key)
        # Weighted: duplicate entries by rounded weight, then cycle.
        if self.weight <= 0:
            return current_secret(next(self._key_cycle))
        return current_secret(next(self._key_cycle))


def _slots_for_zdr_retention(
    request: InternalRequest,
    slots: list[ProviderSlot],
    *,
    authorized: tuple[str, ...] = (),
) -> list[ProviderSlot]:
    """Drop retention-required models under provider.zdr; fail if none remain (#2284)."""
    prefs = request.provider
    if prefs is None or not prefs.zdr:
        return slots
    require_zdr_retention_ok(prefs, request.model, authorized=authorized)
    kept: list[ProviderSlot] = []
    blocked: ZdrRetentionConflict | None = None
    for slot in slots:
        model = getattr(getattr(slot, "executor", None), "default_model", "") or ""
        try:
            require_zdr_retention_ok(prefs, model, authorized=authorized)
        except ZdrRetentionConflict as exc:
            blocked = exc
            add_step(
                "frontier_skip",
                provider=slot.id,
                reason="zdr_retention_required",
                model=model,
            )
            continue
        kept.append(slot)
    if not kept and blocked is not None:
        raise blocked
    return kept


@dataclass
class FrontierPool:
    """Ordered failover across providers; duck-types FrontierExecutor.execute."""

    slots: list[ProviderSlot]
    # Kept for AppContext / doctor introspection (first healthy slot's attrs).
    base_url: str = ""
    default_model: str = ""
    api_key: str | None = None
    provider: str = "pool"
    prompt_cache: bool = True
    auto_caching: bool = False
    # models.retention_authorized — expressly authorized ZDR exceptions (#2284).
    retention_authorized: tuple[str, ...] = ()
    # Operator marketplace dial: exclude provisional providers when false (#2513).
    allow_provisional_providers: bool = True
    provisional_providers: tuple[str, ...] = ()
    # Operator ZDR dials: exclude class Safety Retention endpoints when false (#2540, #2553).
    allow_safety_retention_openai: bool | None = None
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None
    _last_executor: FrontierExecutor | None = field(default=None, init=False, repr=False)
    # Credential source / slot of the most recent attempt, for stream ledger
    # rows that have no response object to carry daari_meta (#2314).
    last_credential_source: str | None = field(default=None, init=False, repr=False)
    last_frontier_slot_id: str | None = field(default=None, init=False, repr=False)

    def _note_binding(self, slot: ProviderSlot, request: InternalRequest) -> str:
        """Record which credential signs this attempt on the pool + spend context."""
        source = credential_source_for_meta(request.meta)
        self.last_credential_source = source
        self.last_frontier_slot_id = slot.id
        from daari.observability.spend import current_spend_context

        bound = current_spend_context()
        if bound is not None:
            bound.credential_source = source
            bound.frontier_slot_id = slot.id
        return source

    @property
    def last_param_compat(self) -> Any:
        """Param-compat result from the most recent stream/execute winner (#1173)."""
        exe = self._last_executor
        if exe is None and self.slots:
            exe = self.slots[0].executor
        return getattr(exe, "last_param_compat", None) if exe is not None else None

    @property
    def last_stream_usage_inference_geo(self) -> str | None:
        return getattr(self._last_executor, "last_stream_usage_inference_geo", None)

    @property
    def last_stream_forwarded_inference_geo(self) -> str | None:
        return getattr(self._last_executor, "last_stream_forwarded_inference_geo", None)

    @classmethod
    def from_single(cls, executor: FrontierExecutor) -> FrontierPool:
        key = executor.api_key or ""
        slot = ProviderSlot(
            id=executor.provider or "default",
            executor=executor,
            keys=[key] if key else [],
        )
        return cls(
            slots=[slot],
            base_url=executor.base_url,
            default_model=executor.default_model,
            api_key=executor.api_key,
            provider=executor.provider,
            prompt_cache=executor.prompt_cache,
            auto_caching=getattr(executor, "auto_caching", False),
        )

    async def execute(
        self,
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        if not self.slots:
            raise RuntimeError("no frontier providers configured")

        gated_prefs = _prefs_with_floors(request, self.slots)
        require_zdr_slot(gated_prefs, self.slots)
        slots = list(self.slots)
        slots = _sieve_zdr_slots(gated_prefs, slots)
        slots = _sieve_tee_slots(gated_prefs, slots)
        request = _request_with_gated_tee(request, gated_prefs)
        gate_request = (
            request.model_copy(update={"provider": gated_prefs})
            if gated_prefs is not request.provider
            else request
        )
        slots = _slots_for_zdr_retention(
            gate_request, slots, authorized=self.retention_authorized
        )
        slots = _filter_slots_for_zdr_safety_retention(
            gate_request,
            slots,
            pool_allow_safety_retention_openai=self.allow_safety_retention_openai,
            pool_allow_safety_retention_google=self.allow_safety_retention_google,
            pool_allow_safety_retention_other=self.allow_safety_retention_other,
        )
        region_pin = getattr(request.meta, "region_pin", None)
        require_region_slot(region_pin, slots)
        slots = filter_slots_for_region(region_pin, slots)
        inference_geo = getattr(request.meta, "inference_geo", None)
        slots = filter_slots_for_inference_geo(inference_geo, slots)
        if inference_geo == "us" and not normalize_region(region_pin):
            region_pin = "us"
        slots = _slots_for_request(request, slots)
        slots = _filter_slots_for_provisional(
            request, slots, pool_allow_provisional=self.allow_provisional_providers
        )
        from daari.auth.model_access import model_permitted

        key_patterns = getattr(request.meta, "key_model_patterns", None)
        team_patterns = getattr(request.meta, "team_model_patterns", None)
        if key_patterns is not None or team_patterns is not None:
            allowed_slots = []
            for slot in slots:
                model_name = getattr(getattr(slot, "executor", None), "default_model", "") or ""
                if model_permitted(
                    model_name,
                    key_patterns=key_patterns,
                    team_patterns=team_patterns,
                ):
                    allowed_slots.append(slot)
                else:
                    add_step(
                        "frontier_skip",
                        provider=slot.id,
                        reason="model_allowlist",
                        model=model_name,
                    )
            slots = allowed_slots

        errors: list[str] = []
        prior_refusal_cost = 0.0
        byok_only_active = _byok_only_active(request)
        required_active = _is_required_active(request)
        blocked_providers: set[str] = set()
        required_blocked: set[str] = set()
        for index, slot in enumerate(slots):
            family = _provider_family_for_slot(slot)
            if byok_only_active and family in blocked_providers:
                add_step(
                    "frontier_skip",
                    provider=slot.id,
                    reason="byok_only_provider_blocked",
                    provider_family=family,
                )
                record_frontier_binding(
                    getattr(slot.executor, "metrics", None) or _pool_metrics(self.slots),
                    outcome="byok_only_skip",
                    source=_binding_source_for_request(request),
                )
                continue
            if (
                required_active
                and family in required_blocked
                and _slot_covered_by_required(request, slot)
            ):
                add_step(
                    "frontier_skip",
                    provider=slot.id,
                    reason="is_required_provider_blocked",
                    provider_family=family,
                )
                record_frontier_binding(
                    getattr(slot.executor, "metrics", None) or _pool_metrics(self.slots),
                    outcome="is_required_skip",
                    source=_binding_source_for_request(request),
                )
                continue
            if not slot.breaker.allow():
                if byok_only_active:
                    blocked_providers.add(family)
                elif required_active:
                    _note_required_block(request, slot, family, required_blocked)
                add_step(
                    "frontier_skip",
                    provider=slot.id,
                    reason="circuit_open",
                    state=slot.breaker.state,
                )
                continue
            try:
                key = _key_for_slot(slot, request)
            except FrontierBindingError:
                # Bound credential must not fall back to the shared global key.
                raise
            except SecretRefError as exc:
                # Token refresh failed: fail closed on this provider and let
                # the next slot try rather than sending an expired credential.
                slot.breaker.record_failure()
                errors.append(f"{slot.id}:SecretRefError")
                add_step("frontier_fail", provider=slot.id, error_type="SecretRefError", error=str(exc)[:200])
                continue
            if not key:
                errors.append(f"{slot.id}:no_key")
                continue
            # Rotate the key onto the executor for this attempt.
            tenant_credential_sent = _tenant_credential_sent(request)
            slot.executor.api_key = key
            credential_source = self._note_binding(slot, request)
            from daari.router.openrouter import openrouter_base_for_region

            original_base = str(getattr(slot.executor, "base_url", "") or "")
            regional_base = openrouter_base_for_region(region_pin, original_base)
            if regional_base != original_base:
                slot.executor.base_url = regional_base
            attempt = _request_with_slot_floor(
                request,
                slot,
                pool_allow_provisional=self.allow_provisional_providers,
                provisional_providers=self.provisional_providers,
                pool_allow_safety_retention_openai=self.allow_safety_retention_openai,
                pool_allow_safety_retention_google=self.allow_safety_retention_google,
                pool_allow_safety_retention_other=self.allow_safety_retention_other,
            )
            add_step(
                "frontier_try",
                provider=slot.id,
                model=slot.executor.default_model,
                key_fingerprint=key[-4:] if len(key) >= 4 else "****",
                **({"openrouter_region_base": regional_base} if regional_base != original_base else {}),
            )
            try:
                from daari.router.deadline import RequestDeadlineExceeded, guard_upstream

                guard_upstream("L6")
                response = await slot.executor.execute(
                    attempt,
                    escalated_from=escalated_from,
                    local_confidence=local_confidence,
                )
                from daari.router.refused_leg import (
                    attempt_cost_usd,
                    is_safeguard_refusal,
                    merge_prior_attempt_cost,
                )

                # Safeguard refusal is a completed billed attempt — fall through
                # when another slot remains, carrying its cost (#2272).
                if is_safeguard_refusal(response) and index + 1 < len(slots):
                    prior_refusal_cost += attempt_cost_usd(response)
                    errors.append(f"{slot.id}:safeguard_refusal")
                    add_step(
                        "frontier_fail",
                        provider=slot.id,
                        error_type="safeguard_refusal",
                        error=(response.finish_reason or "refusal")[:200],
                        finish_reason=response.finish_reason,
                    )
                    continue
                slot.breaker.record_success()
                add_step("frontier_ok", provider=slot.id, model=response.model)
                # Surface which provider won for ledger/meta.
                response.daari_meta.provider_id = slot.id
                response.daari_meta.credential_source = credential_source
                response.daari_meta.frontier_slot_id = slot.id
                served_region = slot.region or (
                    normalize_region(region_pin)
                    if regional_base != original_base
                    else ""
                )
                if served_region:
                    response.daari_meta.region = served_region
                if prior_refusal_cost > 0:
                    merge_prior_attempt_cost(response, prior_refusal_cost)
                self._last_executor = slot.executor
                return response
            except RequestDeadlineExceeded:
                raise
            except EgressUrlBlocked:
                raise
            except Exception as exc:  # noqa: BLE001 — try next provider
                from daari.router.anthropic_messages import (
                    AdvisorModelRejected,
                    LegacyComputerToolRejected,
                )

                if isinstance(exc, (AdvisorModelRejected, LegacyComputerToolRejected)):
                    raise
                # The executor has already spent its retry budget on transient
                # failures, so reaching here means this provider is genuinely
                # unhealthy (#159). Auth failures never retry and fail over at
                # once, since another key or provider is the only way forward.
                # 429/529 stay transient overloads and do not open the circuit.
                # Tenant BYOK 401/403 is the caller's credential, not slot health.
                _note_slot_failure(
                    slot,
                    exc,
                    tenant_credential_sent=tenant_credential_sent,
                )
                errors.append(f"{slot.id}:{type(exc).__name__}")
                add_step(
                    "frontier_fail",
                    provider=slot.id,
                    error_type=type(exc).__name__,
                    error=str(exc)[:200],
                    status=status_of(exc),
                    retried=is_retryable(
                        exc,
                        failover_on_http_5xx=bool(
                            getattr(
                                getattr(slot.executor, "retry", None),
                                "failover_on_http_5xx",
                                False,
                            )
                        ),
                    ),
                    breaker=slot.breaker.state,
                )
                # Leaving a Fable/Mythos 5.2 slot: next Claude hop must strip (#2205).
                from daari.router.anthropic_messages import is_fable_mythos_52_model

                failed_model = getattr(slot.executor, "default_model", "") or ""
                if is_fable_mythos_52_model(failed_model):
                    request.meta.anthropic_prior_model = failed_model
                # Exclusive BYOK: no other providers / shared capacity (#2510).
                if getattr(request.meta, "frontier_is_exclusive", False) and (
                    tenant_credential_sent or getattr(request.meta, "frontier_pool", None)
                ):
                    raise_exclusive_miss(
                        reason=", ".join(errors) or f"{slot.id} failed",
                        source=_binding_source_for_request(request),
                        metrics=getattr(slot.executor, "metrics", None),
                    )
                if byok_only_active:
                    blocked_providers.add(family)
                elif required_active:
                    _note_required_block(request, slot, family, required_blocked)
                continue
            finally:
                if regional_base != original_base and hasattr(slot.executor, "base_url"):
                    slot.executor.base_url = original_base

        if getattr(request.meta, "frontier_is_exclusive", False) and (
            getattr(request.meta, "frontier_api_key", None)
            or getattr(request.meta, "frontier_pool", None)
        ):
            raise_exclusive_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        if byok_only_active:
            raise_byok_only_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        if required_active and required_blocked:
            raise_required_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        raise RuntimeError(
            "all frontier providers failed or open: " + (", ".join(errors) or "none tried")
        )

    async def stream(
        self,
        request: InternalRequest,
        *,
        escalated_from: str | None = None,
        local_confidence: float | None = None,
    ):
        """Relay SSE from the first healthy slot (same pick rules as execute)."""
        if not self.slots:
            raise RuntimeError("no frontier providers configured")

        gated_prefs = _prefs_with_floors(request, self.slots)
        require_zdr_slot(gated_prefs, self.slots)
        slots = list(self.slots)
        slots = _sieve_zdr_slots(gated_prefs, slots)
        slots = _sieve_tee_slots(gated_prefs, slots)
        request = _request_with_gated_tee(request, gated_prefs)
        gate_request = (
            request.model_copy(update={"provider": gated_prefs})
            if gated_prefs is not request.provider
            else request
        )
        slots = _slots_for_zdr_retention(
            gate_request, slots, authorized=self.retention_authorized
        )
        slots = _filter_slots_for_zdr_safety_retention(
            gate_request,
            slots,
            pool_allow_safety_retention_openai=self.allow_safety_retention_openai,
            pool_allow_safety_retention_google=self.allow_safety_retention_google,
            pool_allow_safety_retention_other=self.allow_safety_retention_other,
        )
        region_pin = getattr(request.meta, "region_pin", None)
        require_region_slot(region_pin, slots)
        slots = filter_slots_for_region(region_pin, slots)
        inference_geo = getattr(request.meta, "inference_geo", None)
        slots = filter_slots_for_inference_geo(inference_geo, slots)
        if inference_geo == "us" and not normalize_region(region_pin):
            region_pin = "us"
        slots = _slots_for_request(request, slots)
        slots = _filter_slots_for_provisional(
            request, slots, pool_allow_provisional=self.allow_provisional_providers
        )

        errors: list[str] = []
        byok_only_active = _byok_only_active(request)
        required_active = _is_required_active(request)
        blocked_providers: set[str] = set()
        required_blocked: set[str] = set()
        for slot in slots:
            family = _provider_family_for_slot(slot)
            if byok_only_active and family in blocked_providers:
                add_step(
                    "frontier_skip",
                    provider=slot.id,
                    reason="byok_only_provider_blocked",
                    provider_family=family,
                )
                record_frontier_binding(
                    getattr(slot.executor, "metrics", None) or _pool_metrics(self.slots),
                    outcome="byok_only_skip",
                    source=_binding_source_for_request(request),
                )
                continue
            if (
                required_active
                and family in required_blocked
                and _slot_covered_by_required(request, slot)
            ):
                add_step(
                    "frontier_skip",
                    provider=slot.id,
                    reason="is_required_provider_blocked",
                    provider_family=family,
                )
                record_frontier_binding(
                    getattr(slot.executor, "metrics", None) or _pool_metrics(self.slots),
                    outcome="is_required_skip",
                    source=_binding_source_for_request(request),
                )
                continue
            if not slot.breaker.allow():
                if byok_only_active:
                    blocked_providers.add(family)
                elif required_active:
                    _note_required_block(request, slot, family, required_blocked)
                continue
            try:
                key = _key_for_slot(slot, request)
            except FrontierBindingError:
                raise
            except SecretRefError as exc:
                slot.breaker.record_failure()
                errors.append(f"{slot.id}:SecretRefError")
                add_step(
                    "frontier_fail",
                    provider=slot.id,
                    error_type="SecretRefError",
                    error=str(exc)[:200],
                )
                continue
            if not key:
                errors.append(f"{slot.id}:no_key")
                continue
            tenant_credential_sent = _tenant_credential_sent(request)
            slot.executor.api_key = key
            self._note_binding(slot, request)
            original_base = str(getattr(slot.executor, "base_url", "") or "")
            regional_base = original_base
            if inference_geo == "us":
                from daari.router.openrouter import openrouter_base_for_region

                regional_base = openrouter_base_for_region(region_pin, original_base)
                if regional_base != original_base:
                    slot.executor.base_url = regional_base
            attempt = _request_with_slot_floor(
                request,
                slot,
                pool_allow_provisional=self.allow_provisional_providers,
                provisional_providers=self.provisional_providers,
                pool_allow_safety_retention_openai=self.allow_safety_retention_openai,
                pool_allow_safety_retention_google=self.allow_safety_retention_google,
                pool_allow_safety_retention_other=self.allow_safety_retention_other,
            )
            try:
                self._last_executor = slot.executor
                async for event in slot.executor.stream(
                    attempt,
                    escalated_from=escalated_from,
                    local_confidence=local_confidence,
                ):
                    yield event
                slot.breaker.record_success()
                return
            except EgressUrlBlocked:
                raise
            except Exception as exc:  # noqa: BLE001 — try next provider
                from daari.router.anthropic_messages import (
                    AdvisorModelRejected,
                    LegacyComputerToolRejected,
                )

                if isinstance(exc, (AdvisorModelRejected, LegacyComputerToolRejected)):
                    raise
                _note_slot_failure(
                    slot,
                    exc,
                    tenant_credential_sent=tenant_credential_sent,
                )
                errors.append(f"{slot.id}:{type(exc).__name__}")
                add_step(
                    "frontier_fail",
                    provider=slot.id,
                    error_type=type(exc).__name__,
                    error=str(exc)[:200],
                )
                from daari.router.anthropic_messages import is_fable_mythos_52_model

                failed_model = getattr(slot.executor, "default_model", "") or ""
                if is_fable_mythos_52_model(failed_model):
                    request.meta.anthropic_prior_model = failed_model
                if getattr(request.meta, "frontier_is_exclusive", False) and (
                    tenant_credential_sent or getattr(request.meta, "frontier_pool", None)
                ):
                    raise_exclusive_miss(
                        reason=", ".join(errors) or f"{slot.id} failed",
                        source=_binding_source_for_request(request),
                        metrics=getattr(slot.executor, "metrics", None),
                    )
                if byok_only_active:
                    blocked_providers.add(family)
                elif required_active:
                    _note_required_block(request, slot, family, required_blocked)
                continue
            finally:
                if regional_base != original_base and hasattr(slot.executor, "base_url"):
                    slot.executor.base_url = original_base

        if getattr(request.meta, "frontier_is_exclusive", False) and (
            getattr(request.meta, "frontier_api_key", None)
            or getattr(request.meta, "frontier_pool", None)
        ):
            raise_exclusive_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        if byok_only_active:
            raise_byok_only_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        if required_active and required_blocked:
            raise_required_miss(
                reason=", ".join(errors) or "none tried",
                source=_binding_source_for_request(request),
                metrics=_pool_metrics(self.slots),
            )
        raise RuntimeError(
            "all frontier providers failed or open: " + (", ".join(errors) or "none tried")
        )


def _global_frontier_policy(settings: Any) -> tuple[float, RetryPolicy | None]:
    upstream = getattr(settings, "upstream", None)
    retry = RetryPolicy.from_settings(upstream.retry) if upstream else None
    timeout = getattr(upstream, "frontier_timeout_seconds", 90.0) if upstream else 90.0
    return timeout, retry


def _entry_frontier_policy(settings: Any, entry: Any) -> tuple[float, RetryPolicy | None]:
    default_timeout, default_retry = _global_frontier_policy(settings)
    upstream = getattr(settings, "upstream", None)
    retry_settings = getattr(upstream, "retry", None) if upstream else None
    if (
        getattr(entry, "timeout_s", None) is None
        and getattr(entry, "retry_attempts", None) is None
        and getattr(entry, "retry_backoff_s", None) is None
    ):
        return default_timeout, default_retry
    return resolve_upstream_policy(
        retry_settings,
        default_timeout=default_timeout,
        timeout_s=getattr(entry, "timeout_s", None),
        retry_attempts=getattr(entry, "retry_attempts", None),
        retry_backoff_s=getattr(entry, "retry_backoff_s", None),
    )


def build_frontier_pool(settings: Any) -> FrontierPool:
    """Build a pool from FrontierSettings.providers, falling back to scalars."""
    from daari.router.param_compat import merged_frontier_param_compat_table

    frontier = settings.frontier
    timeout, retry = _global_frontier_policy(settings)
    compat_table = merged_frontier_param_compat_table(
        getattr(frontier, "param_compat", None) or None
    )
    trusted_hosts = resolve_trusted_custom_hosts(
        getattr(frontier, "trusted_custom_hosts", None)
    )
    providers = list(getattr(frontier, "providers", None) or [])
    if not providers:
        # Single-provider shorthand (pre-#109 config).
        key = settings.resolve_frontier_api_key()
        executor = FrontierExecutor(
            base_url=frontier.base_url.rstrip("/"),
            default_model=frontier.model,
            api_key=key,
            provider=frontier.provider,
            prompt_cache=frontier.prompt_cache,
            auto_caching=bool(getattr(frontier, "auto_caching", False)),
            thinking_binding_drop_block=bool(
                getattr(frontier, "thinking_binding_drop_block", True)
            ),
            codex_base_url=getattr(frontier, "codex_base_url", None),
            trusted_custom_hosts=trusted_hosts,
            timeout=timeout,
            retry=retry,
            pool_limits=pool_limits_from_settings(settings),
            param_compat_table=compat_table,
        )
        authorized = tuple(
            str(item).strip()
            for item in (getattr(getattr(settings, "models", None), "retention_authorized", None) or [])
            if str(item).strip()
        )
        from daari.router.openrouter import effective_provisional_providers

        pool = FrontierPool.from_single(executor)
        pool.retention_authorized = authorized
        pool.allow_provisional_providers = bool(
            getattr(frontier, "allow_provisional_providers", True)
        )
        pool.provisional_providers = effective_provisional_providers(
            getattr(frontier, "provisional_providers", None)
        )
        pool.allow_safety_retention_openai = getattr(
            frontier, "allow_safety_retention_openai", None
        )
        pool.allow_safety_retention_google = getattr(
            frontier, "allow_safety_retention_google", None
        )
        pool.allow_safety_retention_other = getattr(
            frontier, "allow_safety_retention_other", None
        )
        return pool

    slots: list[ProviderSlot] = []
    for entry in providers:
        keys = list(entry.keys or [])
        if entry.api_key_env:
            env_key = os.environ.get(entry.api_key_env)
            if env_key and env_key not in keys:
                keys.insert(0, env_key)
        # Fall back to the global resolve when a provider lists no keys.
        if not keys:
            shared = settings.resolve_frontier_api_key()
            if shared:
                keys = [shared]
        entry_timeout, entry_retry = _entry_frontier_policy(settings, entry)
        executor = FrontierExecutor(
            base_url=entry.base_url.rstrip("/"),
            default_model=entry.model,
            api_key=keys[0] if keys else None,
            provider=entry.id,
            prompt_cache=frontier.prompt_cache,
            auto_caching=bool(getattr(frontier, "auto_caching", False)),
            thinking_binding_drop_block=bool(
                getattr(frontier, "thinking_binding_drop_block", True)
            ),
            codex_base_url=getattr(frontier, "codex_base_url", None),
            trusted_custom_hosts=trusted_hosts,
            timeout=entry_timeout,
            retry=entry_retry,
            pool_limits=pool_limits_from_settings(settings),
            param_compat_table=compat_table,
        )
        slots.append(
            ProviderSlot(
                id=entry.id,
                executor=executor,
                keys=keys,
                weight=max(0.0, float(entry.weight)),
                zdr=bool(getattr(entry, "zdr", False)),
                verified_zdr=bool(getattr(entry, "verified_zdr", False)),
                tee=bool(getattr(entry, "tee", False)),
                safety_retention=bool(getattr(entry, "safety_retention", False)),
                provisional=bool(getattr(entry, "provisional", False)),
                region=str(getattr(entry, "region", "") or ""),
                provider_floor=getattr(entry, "provider_floor", None),
                breaker=CircuitBreaker(
                    failure_threshold=max(1, int(entry.failure_threshold)),
                    cooldown_seconds=max(1.0, float(entry.cooldown_seconds)),
                    share_key=share_key_for("frontier", entry.id),
                ),
            )
        )
    first = slots[0].executor if slots else None
    authorized = tuple(
        str(item).strip()
        for item in (getattr(getattr(settings, "models", None), "retention_authorized", None) or [])
        if str(item).strip()
    )
    from daari.router.openrouter import effective_provisional_providers

    return FrontierPool(
        slots=slots,
        base_url=first.base_url if first else frontier.base_url,
        default_model=first.default_model if first else frontier.model,
        api_key=first.api_key if first else None,
        provider="pool",
        prompt_cache=frontier.prompt_cache,
        auto_caching=bool(getattr(frontier, "auto_caching", False)),
        retention_authorized=authorized,
        allow_provisional_providers=bool(
            getattr(frontier, "allow_provisional_providers", True)
        ),
        provisional_providers=effective_provisional_providers(
            getattr(frontier, "provisional_providers", None)
        ),
        allow_safety_retention_openai=getattr(
            frontier, "allow_safety_retention_openai", None
        ),
        allow_safety_retention_google=getattr(
            frontier, "allow_safety_retention_google", None
        ),
        allow_safety_retention_other=getattr(
            frontier, "allow_safety_retention_other", None
        ),
    )
