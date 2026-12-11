"""IdP claim → virtual-key policy sync (issue #176)."""

from __future__ import annotations

from typing import Any

from daari.auth.virtual_keys import BudgetWindow, VirtualKey, VirtualKeyStore
from daari.enterprise.audit import AuditLog
from daari.enterprise.config import SsoKeyPolicy, SsoSettings

DEFAULT_CLAIM = "__default__"


class UnmappedSsoPolicy(Exception):
    """No key_mappings hit and deny_unmapped is set (or no default)."""


def claim_values(claims: dict[str, Any], mapping_claim: str) -> list[str]:
    raw = claims.get(mapping_claim)
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    value = str(raw).strip()
    return [value] if value else []


def resolve_policy(
    claims: dict[str, Any], sso: SsoSettings
) -> tuple[str | None, SsoKeyPolicy | None]:
    mappings = sso.key_mappings or {}
    for value in claim_values(claims, sso.mapping_claim):
        if value in mappings:
            return value, mappings[value]
    if sso.default_policy is not None:
        return DEFAULT_CLAIM, sso.default_policy
    if mappings or sso.deny_unmapped:
        return None, None
    return DEFAULT_CLAIM, SsoKeyPolicy()


def _windows(policy: SsoKeyPolicy) -> list[BudgetWindow]:
    out: list[BudgetWindow] = []
    for item in policy.budget_windows or []:
        if not isinstance(item, dict):
            continue
        duration = str(item.get("duration") or "").strip()
        try:
            max_usd = float(item.get("max_usd") or 0)
        except (TypeError, ValueError):
            continue
        try:
            max_requests = int(item.get("max_requests") or 0)
        except (TypeError, ValueError):
            max_requests = 0
        if not duration or (max_usd <= 0 and max_requests <= 0):
            continue
        rollover = bool(item.get("rollover") or False)
        try:
            cap = float(item.get("rollover_cap_multiple") or 2.0)
        except (TypeError, ValueError):
            cap = 2.0
        if cap <= 1.0:
            cap = 2.0
        out.append(
            BudgetWindow(
                duration,
                max_usd,
                rollover=rollover,
                rollover_cap_multiple=cap,
                max_requests=max(0, max_requests),
            )
        )
    return out


def _metadata(sso: SsoSettings, claim_value: str, policy: SsoKeyPolicy) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "mapping_claim": sso.mapping_claim,
        "claim_value": claim_value,
        "boundary_profile": policy.boundary_profile,
        "allow_team_override": True,
    }
    profile = str(policy.guardrail_profile or "").strip()
    if profile:
        meta["guardrail_profile"] = profile
    return meta


def _sync_sso_team_membership(
    store: VirtualKeyStore, *, subject: str, policy: SsoKeyPolicy
) -> None:
    """Re-validate IdP policy team entitlement on mint/refresh (#1107)."""
    team_name = (policy.team or "").strip()
    subjects = [subject, f"sso:{subject}"]
    if not team_name:
        for sub in subjects:
            store.set_team_memberships(sub, [])
        return
    team = store.get_team(name=team_name) or store.get_team(team_name)
    if team is None:
        for sub in subjects:
            store.set_team_memberships(sub, [])
        return
    for sub in subjects:
        store.set_team_memberships(sub, [team.team_id])


def find_sso_key(store: VirtualKeyStore, subject: str) -> VirtualKey | None:
    client_id = f"sso:{subject}"
    for key in store.list():
        # Expired SSO keys are treated as absent so the next login remints (#331).
        if key.client_id == client_id and not key.revoked and not key.is_expired():
            return key
    return None


def subject_client_ids(subject: str) -> tuple[str, str]:
    """Bare IdP subject and ``sso:<subject>`` client_id forms (#2145)."""
    sub = (subject or "").strip()
    if sub.startswith("sso:"):
        bare = sub[4:]
        return bare, sub
    return sub, f"sso:{sub}"


def revoke_subject_keys(
    store: VirtualKeyStore,
    *,
    subject: str,
    audit: AuditLog,
    actor: str,
    role: str,
) -> dict[str, Any]:
    """Revoke every live key for an IdP subject and clear team entitlements (#2145).

    Matches ``client_id`` of ``<subject>`` or ``sso:<subject>``. Idempotent: a
    second call revokes 0. Emits one ``keys.revoke_subject`` audit row per key
    and a summary gateway event.
    """
    bare, sso_id = subject_client_ids(subject)
    if not bare:
        return {"revoked": 0, "key_ids": []}
    wanted = {bare, sso_id}
    revoked_ids: list[str] = []
    for key in store.list():
        if key.revoked:
            continue
        if (key.client_id or "") not in wanted:
            continue
        if store.revoke(key.key_id):
            revoked_ids.append(key.key_id)
            audit.record(
                actor=actor,
                role=role,
                action="keys.revoke_subject",
                detail={
                    "key_id": key.key_id,
                    "subject": bare,
                    "client_id": key.client_id,
                },
            )
    for sub in (bare, sso_id):
        store.set_team_memberships(sub, [])
    try:
        from daari.gateway.request_log import log_gateway_event

        log_gateway_event(
            "keys.revoke_subject",
            {
                "subject": bare,
                "revoked": len(revoked_ids),
                "key_ids": revoked_ids,
                "actor": actor,
            },
        )
    except Exception:
        pass
    return {"revoked": len(revoked_ids), "key_ids": revoked_ids}


def sync_sso_virtual_key(
    store: VirtualKeyStore,
    *,
    subject: str,
    claims: dict[str, Any],
    sso: SsoSettings,
    audit: AuditLog,
    role: str,
) -> dict[str, Any]:
    claim_value, policy = resolve_policy(claims, sso)
    current = set(claim_values(claims, sso.mapping_claim))
    existing = find_sso_key(store, subject)

    if existing is not None:
        stored = (existing.metadata or {}).get("claim_value")
        if stored and stored != DEFAULT_CLAIM and stored not in current:
            store.revoke(existing.key_id)
            audit.record(
                actor=subject,
                role=role,
                action="sso.revoke_virtual_key",
                detail={
                    "key_id": existing.key_id,
                    "mapping_claim": sso.mapping_claim,
                    "claim_value": stored,
                },
            )
            existing = None

    if policy is None:
        if existing is not None:
            store.revoke(existing.key_id)
            audit.record(
                actor=subject,
                role=role,
                action="sso.revoke_virtual_key",
                detail={
                    "key_id": existing.key_id,
                    "mapping_claim": sso.mapping_claim,
                    "claim_value": (existing.metadata or {}).get("claim_value"),
                },
            )
        raise UnmappedSsoPolicy(f"no SSO key policy for {sso.mapping_claim}={list(current)}")

    meta = _metadata(sso, claim_value or DEFAULT_CLAIM, policy)
    if existing is None:
        created = store.create(
            name=f"sso:{subject}",
            client_id=f"sso:{subject}",
            daily_budget_usd=policy.daily_budget_usd,
            monthly_budget_usd=policy.monthly_budget_usd,
            rpm=policy.rpm,
            tpm=policy.tpm,
            tier_cap=policy.tier_cap,
            team=policy.team,
            budget_windows=_windows(policy) or None,
            metadata=meta,
            expires_at=policy.key_ttl,
            creator_user_id=subject,
        )
        _sync_sso_team_membership(store, subject=subject, policy=policy)
        audit.record(
            actor=subject,
            role=role,
            action="sso.mint_virtual_key",
            detail={
                "key_id": created.key.key_id,
                "mapping_claim": sso.mapping_claim,
                "claim_value": claim_value,
            },
        )
        return {
            "virtual_key_id": created.key.key_id,
            "virtual_key_prefix": created.key.prefix,
            "virtual_key": created.plaintext,
            "virtual_key_minted": True,
            "claim_value": claim_value,
            "boundary_profile": policy.boundary_profile,
        }

    creator = existing.creator_user_id or (subject or "").strip() or None
    if creator:
        meta["creator_user_id"] = creator
    store.update_limits(
        existing.key_id,
        daily_budget_usd=policy.daily_budget_usd,
        monthly_budget_usd=policy.monthly_budget_usd,
        rpm=policy.rpm,
        tpm=policy.tpm,
        tier_cap=policy.tier_cap,
        team=policy.team,
        budget_windows=_windows(policy) or None,
        metadata=meta,
    )
    _sync_sso_team_membership(store, subject=subject, policy=policy)
    return {
        "virtual_key_id": existing.key_id,
        "virtual_key_minted": False,
        "claim_value": claim_value,
        "boundary_profile": policy.boundary_profile,
    }
