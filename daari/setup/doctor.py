from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from daari.config.settings import Settings


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    optional: bool = False


def _detect_cursor_configured() -> bool:
    try:
        from daari.clients.cursor.recipe import CursorSetupRecipe

        return CursorSetupRecipe().is_configured()
    except Exception:
        return False


def run_doctor(
    settings: Settings | None = None,
    *,
    httpx_client: httpx.Client | None = None,
    tunnel_url: str | None = None,
    cursor_configured: bool | None = None,
    strict: bool = False,
) -> list[CheckResult]:
    """Run health checks. Returns list of results (required + optional)."""
    results: list[CheckResult] = []
    cfg = settings or Settings.load()
    if cursor_configured is None:
        cursor_configured = _detect_cursor_configured()

    results.append(_check_python())
    results.append(_check_config(cfg))
    results.append(_check_config_keys())
    results.append(_check_master_key_overlap(cfg))
    weak_key_tip = _check_weak_or_unset_master_key(cfg)
    if weak_key_tip is not None:
        results.append(weak_key_tip)
    ungoverned_tip = _check_config_editor_ungoverned(cfg)
    if ungoverned_tip is not None:
        results.append(ungoverned_tip)
    results.append(_check_secret_refs(cfg))
    results.append(_check_at_rest_encryption(cfg))
    results.append(_check_offline_mode(cfg))
    offline_frontier_tip = _check_offline_frontier_creds(cfg)
    if offline_frontier_tip is not None:
        results.append(offline_frontier_tip)
    omit_ip_tip = _check_audit_omit_client_ip(cfg)
    if omit_ip_tip is not None:
        results.append(omit_ip_tip)
    omit_headers_tip = _check_include_daari_headers(cfg)
    if omit_headers_tip is not None:
        results.append(omit_headers_tip)
    results.extend(_check_ollama(cfg, httpx_client, l4_required=cursor_configured))
    results.append(_check_embedding_endpoint(cfg, httpx_client))
    results.append(_check_mlx(cfg, httpx_client))
    results.append(_check_asr(cfg, httpx_client))
    results.append(_check_tts(cfg, httpx_client))
    results.append(_check_images_generations(cfg))
    results.append(_check_ocr(cfg))
    results.append(_check_decisions(cfg))
    results.append(_check_extractions(cfg))
    decisions_models_tip = _check_decisions_local_models(cfg, httpx_client)
    if decisions_models_tip is not None:
        results.append(decisions_models_tip)
    unused_host_tip = _check_decisions_unused_host_models(cfg, httpx_client)
    if unused_host_tip is not None:
        results.append(unused_host_tip)
    lfm3_unused_tip = _check_lfm3_unused(cfg, httpx_client)
    if lfm3_unused_tip is not None:
        results.append(lfm3_unused_tip)
    lfm3_vl_unused_tip = _check_lfm3_vl_unused(cfg, httpx_client)
    if lfm3_vl_unused_tip is not None:
        results.append(lfm3_vl_unused_tip)
    mimo_unused_tip = _check_mimo_unused(cfg, httpx_client)
    if mimo_unused_tip is not None:
        results.append(mimo_unused_tip)
    lfm3_omni_unused_tip = _check_lfm3_omni_unused(cfg, httpx_client)
    if lfm3_omni_unused_tip is not None:
        results.append(lfm3_omni_unused_tip)
    safeguard_unused_tip = _check_safeguard_unused(cfg, httpx_client)
    if safeguard_unused_tip is not None:
        results.append(safeguard_unused_tip)
    daemon_stats = _daemon_stats_payload(cfg, httpx_client)
    breaker_tip = _check_systemone_breaker(
        cfg, httpx_client=httpx_client, daemon_stats=daemon_stats
    )
    if breaker_tip is not None:
        results.append(breaker_tip)
    fleet_breaker_tip = _check_fleet_breakers(
        cfg, httpx_client=httpx_client, daemon_stats=daemon_stats
    )
    if fleet_breaker_tip is not None:
        results.append(fleet_breaker_tip)
    results.append(_check_responses_stream_resume(cfg))
    results.append(_check_moderations(cfg))
    results.append(_check_rerank(cfg))
    results.append(_check_cors_origins(cfg))
    results.append(_check_header_policy(cfg))
    results.extend(_check_mcp_servers(cfg, httpx_client))
    results.append(_check_mcp_server_policy(cfg))
    results.append(_check_mcp_oauth_protected_resource(cfg))
    require_key_tip = _check_mcp_require_key_access(cfg)
    if require_key_tip is not None:
        results.append(require_key_tip)
    agent_access_tip = _check_agent_access_default_deny(cfg)
    if agent_access_tip is not None:
        results.append(agent_access_tip)
    team_byok_tip = _check_team_frontier_bindings(cfg)
    if team_byok_tip is not None:
        results.append(team_byok_tip)
    registry_tip = _check_mcp_registry(cfg)
    if registry_tip is not None:
        results.append(registry_tip)
    aggregate_tip = _check_mcp_aggregate_egress(cfg)
    if aggregate_tip is not None:
        results.append(aggregate_tip)
    local_as_tip = _check_mcp_oauth_local_as(cfg)
    if local_as_tip is not None:
        results.append(local_as_tip)
    token_exchange_tip = _check_mcp_token_exchange(cfg)
    if token_exchange_tip is not None:
        results.append(token_exchange_tip)
    scrub_pii_tip = _check_mcp_egress_scrub_pii(cfg)
    if scrub_pii_tip is not None:
        results.append(scrub_pii_tip)
    server_rate_tip = _check_mcp_server_rate_limits(cfg)
    if server_rate_tip is not None:
        results.append(server_rate_tip)
    classifier_tip = _check_decision_classifier(cfg)
    if classifier_tip is not None:
        results.append(classifier_tip)
    classifier_model_tip = _check_decision_classifier_model(cfg, httpx_client)
    if classifier_model_tip is not None:
        results.append(classifier_model_tip)
    compact_tip = _check_compact_to_fit(cfg)
    if compact_tip is not None:
        results.append(compact_tip)
    stream_fallback_tip = _check_stream_fallback_continue(cfg)
    if stream_fallback_tip is not None:
        results.append(stream_fallback_tip)
    json_logs_tip = _check_structured_json_logs(cfg)
    if json_logs_tip is not None:
        results.append(json_logs_tip)
    key_metrics_tip = _check_key_metrics(cfg)
    if key_metrics_tip is not None:
        results.append(key_metrics_tip)
    team_metrics_tip = _check_team_metrics(cfg)
    if team_metrics_tip is not None:
        results.append(team_metrics_tip)
    metrics_scrape_tip = _check_metrics_scrape(cfg)
    if metrics_scrape_tip is not None:
        results.append(metrics_scrape_tip)
    results.append(_check_request_deadline(cfg))
    results.append(_check_tls_exposure(cfg))
    results.append(_check_postgres_tls(cfg, strict=strict))
    results.append(_check_redis_tls(cfg, strict=strict))
    results.append(_check_egress_https(cfg, strict=strict))
    results.append(_check_egress_tls_trust(cfg))
    results.append(_check_local_pool_frontier_fallback(cfg))
    results.append(_check_virtual_models(cfg))
    coding_router_tip = _check_coding_router_compose(cfg)
    if coding_router_tip is not None:
        results.append(coding_router_tip)
    frontier_daily_tip = _check_virtual_model_frontier_daily_cap(cfg)
    if frontier_daily_tip is not None:
        results.append(frontier_daily_tip)
    results.append(_check_otlp_logs(cfg))
    results.append(_check_frontier(cfg))
    body_cap_tip = _check_body_cap_below_provider(cfg)
    if body_cap_tip is not None:
        results.append(body_cap_tip)
    results.append(_check_frontier_auto_caching(cfg))
    failover_5xx_tip = _check_failover_on_http_5xx(cfg)
    if failover_5xx_tip is not None:
        results.append(failover_5xx_tip)
    results.append(_check_model_lifecycle(cfg))
    results.append(_check_zero_retention(cfg))
    results.append(_check_anthropic_speed_lifecycle(cfg))
    flex_tip = _check_flex_service_tier(cfg)
    if flex_tip is not None:
        results.append(flex_tip)
    zdr_retention_tip = _check_zdr_retention_required(cfg)
    if zdr_retention_tip is not None:
        results.append(zdr_retention_tip)
    retention_efs_tip = _check_retention_authorized_efs(cfg)
    if retention_efs_tip is not None:
        results.append(retention_efs_tip)
    healthcare_phi_tip = _check_healthcare_phi_baa(cfg)
    if healthcare_phi_tip is not None:
        results.append(healthcare_phi_tip)
    provider_floor_tip = _check_provider_floor(cfg)
    if provider_floor_tip is not None:
        results.append(provider_floor_tip)
    zdr_sr_tip = _check_zdr_safety_retention_dials(cfg)
    if zdr_sr_tip is not None:
        results.append(zdr_sr_tip)
    frontier_egress_tip = _check_frontier_egress_hosts(cfg)
    if frontier_egress_tip is not None:
        results.append(frontier_egress_tip)
    results.append(_check_l1_diversity(cfg))
    results.append(_check_org(cfg))
    results.append(_check_org_cache(cfg, httpx_client))
    results.append(_check_policy_status(cfg))
    results.append(_check_fleet_artifacts(cfg))
    results.append(_check_fleet_cache(cfg))
    results.append(_check_mcp_oauth_revoke_fleet(cfg))
    results.append(_check_scoped_cache_fleet(cfg))
    results.append(_check_soft_budget_ratio(cfg))
    results.append(_check_budget_reserve_in_flight(cfg))
    app_groups_tip = _check_app_groups(cfg)
    if app_groups_tip is not None:
        results.append(app_groups_tip)
    results.append(_check_unbounded_rpd(cfg))
    results.append(_check_user_rpd(cfg))
    results.append(_check_tpd(cfg))
    results.append(_check_key_expiry(cfg))
    results.append(_check_anthropic_enforcement(cfg))
    results.append(_check_key_lockout(cfg))
    results.append(_check_vk_empty_allowlist(cfg))
    results.append(_check_budget_webhook_secret(cfg))
    results.append(_check_performance_webhook_secret(cfg))
    results.append(_check_key_expiry_webhook_secret(cfg))
    results.append(_check_responses_completion_webhook_secret(cfg))
    results.append(_check_batches_completion_webhook_secret(cfg))
    stale_tip = _check_webhook_secret_previous_stale(cfg)
    if stale_tip is not None:
        results.append(stale_tip)
    results.append(_check_helm_image_tag())
    results.append(_check_redis(cfg))
    results.extend(_check_postgres_stores(cfg))
    results.append(_check_store_migrate(cfg, strict=strict))
    results.append(_check_schema_ok(cfg))
    results.append(_check_recent_backup(cfg))
    daemon = _check_daemon(cfg, httpx_client)
    results.append(daemon)
    results.append(_check_ready(cfg, httpx_client, daemon_ok=daemon.ok))
    results.append(_check_metrics_auth(cfg, httpx_client, daemon_ok=daemon.ok))
    results.append(_check_warm_models(cfg, httpx_client, daemon_ok=daemon.ok))
    cma_tip = _check_cma_inference_tip(cfg, daemon_ok=daemon.ok)
    if cma_tip is not None:
        results.append(cma_tip)
    if tunnel_url:
        results.append(_check_tunnel(tunnel_url, httpx_client))

    return results


def doctor_exit_code(results: list[CheckResult]) -> int:
    for result in results:
        if not result.optional and not result.ok:
            return 1
    return 0


def _check_python() -> CheckResult:
    version = sys.version_info
    ok = version >= (3, 12)
    detail = f"{version.major}.{version.minor}.{version.micro}"
    if not ok:
        detail += " (requires Python 3.12+)"
    return CheckResult(name="python", ok=ok, detail=detail)


def _check_config(settings: Settings) -> CheckResult:
    try:
        from pathlib import Path

        _ = settings.server.port
        user_path = Path.home() / ".daari" / "config.yaml"
        exists = user_path.is_file()
        detail = f"readable (user config {'present' if exists else 'using defaults'})"
        return CheckResult(name="config", ok=True, detail=detail)
    except Exception as exc:
        return CheckResult(name="config", ok=False, detail=str(exc))


def _check_config_keys() -> CheckResult:
    """Mention typos in nested config so a silent policy hole is visible (#710)."""
    from daari.config.settings import Settings, load_user_config
    from daari.config.validate import unknown_config_keys

    keys = unknown_config_keys(load_user_config(None), Settings)
    if not keys:
        return CheckResult(name="config_keys", ok=True, detail="no unknown keys")
    shown = ", ".join(keys[:8])
    extra = f" (+{len(keys) - 8} more)" if len(keys) > 8 else ""
    return CheckResult(
        name="config_keys",
        ok=False,
        optional=True,
        detail=f"unknown keys: {shown}{extra} — run: daari config validate",
    )


def _check_master_key_overlap(settings: Settings) -> CheckResult:
    """Warn when a rotation overlap has more than two master keys (#711)."""
    count = len(settings.server.master_keys())
    if count <= 2:
        return CheckResult(
            name="master_keys",
            ok=True,
            detail=f"{count} active",
            optional=True,
        )
    return CheckResult(
        name="master_keys",
        ok=False,
        detail=(
            f"{count} master keys active — overlap should be temporary; "
            "remove the retired key after clients roll"
        ),
        optional=True,
    )


def _check_weak_or_unset_master_key(settings: Settings) -> CheckResult | None:
    """Optional tip for escape hatch / unset key while auth is implied (#1320)."""
    server = settings.server
    hatch = bool(getattr(server, "dangerously_permit_weak_or_unset_api_key", False))
    keys = server.master_keys()
    local_as = bool(getattr(getattr(settings.integrations, "mcp_oauth", None), "local_as", False))
    vk_path = str(getattr(getattr(server, "virtual_keys", None), "path", "") or "")
    # Virtual-key store exists on disk when operators have minted keys.
    vk_implied = False
    if vk_path:
        from pathlib import Path

        expanded = Path(vk_path).expanduser()
        vk_implied = expanded.is_file() and expanded.stat().st_size > 0

    if hatch:
        detail = (
            "server.dangerously_permit_weak_or_unset_api_key is true — "
            "daari serve allows empty/denylisted master keys (sandbox only)"
        )
        if not keys and (local_as or vk_implied):
            detail += (
                "; master key is unset while virtual keys or mcp_oauth.local_as "
                "imply auth is expected"
            )
        return CheckResult(
            name="master_key_strength",
            ok=False,
            detail=detail,
            optional=True,
        )

    if not keys and (local_as or vk_implied):
        return CheckResult(
            name="master_key_strength",
            ok=False,
            detail=(
                "server.api_key is unset while virtual keys or mcp_oauth.local_as "
                "imply auth — set a strong master key before daari serve"
            ),
            optional=True,
        )
    return None


def _check_config_editor_ungoverned(settings: Settings) -> CheckResult | None:
    """Warn when config editor writes are open because no master key is set (#1441)."""
    if not bool(getattr(settings.observability, "config_editor", False)):
        return None
    sso = settings.enterprise.sso
    oidc_ready = bool(
        sso.jwks_url.strip()
        or any(str(u or "").strip() for u in (sso.jwks_urls or []))
        or sso.discovery_url.strip()
    )
    if sso.enabled and (sso.secret or oidc_ready):
        return None
    if settings.server.master_keys():
        return None
    return CheckResult(
        name="config_editor_ungoverned",
        ok=False,
        detail=(
            "observability.config_editor is on and no master key is set — "
            "PATCH /v1/daari/config (and other admin surfaces) are ungoverned; "
            "set server.api_key or enable enterprise.sso"
        ),
        optional=True,
    )


def _check_at_rest_encryption(settings: Settings) -> CheckResult:
    """Report whether payload stores encrypt at rest (#1958)."""
    security = getattr(settings, "security", None)
    key = (getattr(security, "at_rest_key", None) or "").strip()
    previous = (getattr(security, "at_rest_key_previous", None) or "").strip()
    stores = "response store, request log, L0/L1 disk cache, files, batches"
    if not key:
        return CheckResult(
            name="at_rest_encryption",
            ok=True,
            detail=f"off — {stores} store plaintext (set security.at_rest_key to enable)",
            optional=True,
        )
    rotation = "; rotation previous key set" if previous else ""
    return CheckResult(
        name="at_rest_encryption",
        ok=True,
        detail=f"on — AES-GCM for {stores}{rotation}",
        optional=True,
    )


def _check_offline_mode(settings: Settings) -> CheckResult:
    """Report air-gapped offline mode state (#2034)."""
    security = getattr(settings, "security", None)
    enabled = bool(getattr(security, "offline_mode", False))
    allow = [
        str(h).strip()
        for h in (getattr(security, "offline_allow_hosts", None) or [])
        if str(h).strip()
    ]
    if not enabled:
        return CheckResult(
            name="offline_mode",
            ok=True,
            detail="off — off-box egress allowed (set security.offline_mode to fail-closed)",
            optional=True,
        )
    allow_detail = f"; allowlist: {', '.join(allow)}" if allow else "; allowlist empty"
    return CheckResult(
        name="offline_mode",
        ok=True,
        detail=(f"on — refusing non-loopback/non-private egress{allow_detail}"),
        optional=True,
    )


_LOCAL_TIER_CAPS = ("L3", "L4", "L5")


def _frontier_provider_credential_configured(settings: Settings) -> bool:
    """True when doctor-visible L6 keys exist (env shorthand or provider slots)."""
    if settings.resolve_frontier_api_key():
        return True
    frontier = getattr(settings, "frontier", None)
    if frontier is None:
        return False
    for entry in list(getattr(frontier, "providers", None) or []):
        keys = [
            str(k).strip()
            for k in (getattr(entry, "keys", None) or [])
            if str(k).strip()
        ]
        if keys:
            return True
        env_name = str(getattr(entry, "api_key_env", "") or "").strip()
        if env_name and os.environ.get(env_name):
            return True
    return False


def _l6_allowed_by_routing_policy(settings: Settings) -> bool:
    """Config-level L6 reachability: same gates as router._frontier_reachable."""
    frontier = getattr(settings, "frontier", None)
    if frontier is None or not bool(getattr(frontier, "enabled", False)):
        return False
    cap = str(getattr(getattr(settings, "routing", None), "max_tier_for_chat", None) or "")
    cap = cap.upper()
    if cap in _LOCAL_TIER_CAPS:
        return False
    return True


def _check_offline_frontier_creds(settings: Settings) -> CheckResult | None:
    """Tip when offline_mode is on but frontier L6 credentials stay live (#2079).

    Quiet when offline_mode is off, no frontier credentials resolve, or routing
    already makes L6 unreachable (frontier disabled or a local max_tier_for_chat).
    """
    security = getattr(settings, "security", None)
    if not bool(getattr(security, "offline_mode", False)):
        return None
    if not _frontier_provider_credential_configured(settings):
        return None
    if not _l6_allowed_by_routing_policy(settings):
        return None
    return CheckResult(
        name="offline_mode_frontier_creds",
        ok=False,
        detail=(
            "security.offline_mode is on but frontier L6 credentials are still "
            "configured and routing still allows L6 — off-box hops will fail "
            "closed. Clear or disable frontier keys, set routing no-frontier / "
            "lower max_tier_for_chat, or add needed hosts to "
            "security.offline_allow_hosts if intentional on-estate proxying"
        ),
        optional=True,
    )


def _check_audit_omit_client_ip(settings: Settings) -> CheckResult | None:
    """Informational tip when audit IP omit is enabled (#2136).

    Absent when disabled (default) so doctor stays quiet. When enabled, remind
    operators that durable audit rows store ``[omitted]`` while throttle /
    lockout in-memory counters still key on the real client IP.
    """
    from daari.enterprise.audit import OMITTED_CLIENT_IP

    audit = getattr(getattr(settings, "security", None), "audit", None)
    if audit is None or not bool(getattr(audit, "omit_client_ip", False)):
        return None
    return CheckResult(
        name="audit_omit_client_ip",
        ok=True,
        detail=(
            "security.audit.omit_client_ip is on — new audit rows store "
            f"{OMITTED_CLIENT_IP!r} instead of requester IPs; "
            "throttle/lockout in-memory behavior is unchanged"
        ),
        optional=True,
    )


def _check_include_daari_headers(settings: Settings) -> CheckResult | None:
    """Informational tip when X-Daari-* response headers are omitted (#2427).

    Absent when enabled (default). When off, remind operators that clients
    will not see cost/tier/budget/ratelimit soft-warning headers on the wire.
    """
    include = getattr(getattr(settings, "server", None), "include_daari_headers", True)
    if include:
        return None
    return CheckResult(
        name="include_daari_headers",
        ok=True,
        detail=(
            "server.include_daari_headers is off — clients will not see "
            "X-Daari-* cost/tier/budget/ratelimit headers; ledger and "
            "Prometheus scrape are unchanged"
        ),
        optional=True,
    )


def _check_secret_refs(settings: Settings) -> CheckResult:
    """Issue #288: every configured secret:// ref must resolve before serve.

    Issue #1204: hint when static refresh is disabled and no oauth refs are
    configured — rotated env-file/exec/keychain secrets then need a restart.
    """
    from daari.security.secret_refs import SecretRefError, iter_secret_refs, resolve_secret_ref

    refs = iter_secret_refs(settings)
    if not refs:
        return CheckResult(
            name="secret_refs",
            ok=True,
            detail="none configured (values may use secret://env-file|exec|keychain|oauth)",
            optional=True,
        )
    failures: list[str] = []
    for path, ref in refs:
        try:
            resolve_secret_ref(ref, register=False)
        except SecretRefError as exc:
            failures.append(f"{path}: {exc}")
    if failures:
        return CheckResult(
            name="secret_refs",
            ok=False,
            detail="; ".join(failures),
        )
    ttl = float(settings.secrets.refresh_ttl_seconds)
    has_oauth = any("/oauth/" in ref or ref.startswith("secret://oauth/") for _, ref in refs)
    detail = f"{len(refs)} ref(s) resolve"
    if ttl <= 0 and not has_oauth:
        detail += (
            "; secrets.refresh_ttl_seconds=0 (boot-only) — rotate env-file/exec/"
            "keychain secrets via restart, or set a TTL / use secret://oauth"
        )
    elif ttl > 0:
        detail += f"; refresh TTL {ttl:g}s"
    return CheckResult(
        name="secret_refs",
        ok=True,
        detail=detail,
        optional=True,
    )


def _ollama_cloud_route(model: str) -> bool:
    from daari.pricing import is_ollama_cloud_model

    return is_ollama_cloud_model(model)


def _ollama_cloud_detail(model: str) -> str:
    return f"{model} runs through Ollama cloud (ollama.com), not a local blob"


_OLLAMA_Q2_0_FLOOR = (0, 40, 6)


def _parse_ollama_semver(raw: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", raw.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _ollama_version_payload(
    http: httpx.Client, base: str
) -> tuple[str, tuple[int, int, int]] | None:
    try:
        response = http.get(f"{base}/api/version")
        if response.status_code != 200:
            return None
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("version")
    if not isinstance(raw, str):
        return None
    parsed = _parse_ollama_semver(raw)
    if parsed is None:
        return None
    return raw.strip(), parsed


def _ollama_q2_0_warning(http: httpx.Client, base: str) -> CheckResult | None:
    """Warn when the local daemon cannot load q2_0 GGUF tensors (Ollama < 0.40.6)."""
    version = _ollama_version_payload(http, base)
    if version is None:
        return None
    raw, parsed = version
    if parsed >= _OLLAMA_Q2_0_FLOOR:
        return None
    return CheckResult(
        name="ollama_q2_0",
        ok=False,
        detail=(f"Ollama {raw} — q2_0 GGUF tensors need Ollama 0.40.6 or newer"),
        optional=True,
    )


def _ollama_flint_warning(http: httpx.Client, base: str, l4_model: str) -> CheckResult | None:
    """Tip when models.l4 is Flint but Ollama is older than 0.40.9 (#1852 / #1887)."""
    from daari.setup.models import FLINT_MODEL, FLINT_OLLAMA_FLOOR

    name = (l4_model or "").strip()
    if name != FLINT_MODEL and not name.startswith(f"{FLINT_MODEL}:"):
        return None
    version = _ollama_version_payload(http, base)
    if version is None:
        return CheckResult(
            name="ollama_flint",
            ok=False,
            detail=(f"models.l4={name} needs Ollama ≥ 0.40.9 (Linux, Windows, and macOS)"),
            optional=True,
        )
    raw, parsed = version
    if parsed >= FLINT_OLLAMA_FLOOR:
        return None
    return CheckResult(
        name="ollama_flint",
        ok=False,
        detail=(
            f"Ollama {raw} — models.l4={name} needs Ollama ≥ 0.40.9 (Linux, Windows, and macOS)"
        ),
        optional=True,
    )


def _ollama_ripple_warning(
    http: httpx.Client,
    base: str,
    *,
    l4_model: str,
    l5_model: str,
) -> CheckResult | None:
    """Tip when Ripple Preview is configured but Ollama is older than 0.40.16 (#2217)."""
    from daari.setup.models import RIPPLE_MODEL, RIPPLE_OLLAMA_FLOOR

    configured = None
    for raw in (l5_model, l4_model):
        name = (raw or "").strip()
        if name == RIPPLE_MODEL or name.startswith(f"{RIPPLE_MODEL}:"):
            configured = name
            break
    if configured is None:
        return None
    version = _ollama_version_payload(http, base)
    if version is None:
        return CheckResult(
            name="ollama_ripple",
            ok=False,
            detail=(f"models tier={configured} needs Ollama ≥ 0.40.16 (Ripple Preview)"),
            optional=True,
        )
    raw, parsed = version
    if parsed >= RIPPLE_OLLAMA_FLOOR:
        return None
    return CheckResult(
        name="ollama_ripple",
        ok=False,
        detail=(
            f"Ollama {raw} — models tier={configured} needs Ollama ≥ 0.40.16 "
            "(Ripple Preview agentic-coding recipe)"
        ),
        optional=True,
    )


def _ollama_nemotron_bolt_warning(
    http: httpx.Client,
    base: str,
    l3_model: str,
    *,
    l3_present: bool | None = None,
) -> CheckResult | None:
    """Tip when models.l3 is Bolt E4B but missing or Ollama < 0.40.10 (#1893)."""
    from daari.setup.models import NEMOTRON_BOLT_MODEL, NEMOTRON_BOLT_OLLAMA_FLOOR

    name = (l3_model or "").strip()
    if name != NEMOTRON_BOLT_MODEL and not name.startswith("nemotron-3.5-bolt"):
        return None
    version = _ollama_version_payload(http, base)
    if version is None:
        return CheckResult(
            name="ollama_nemotron_bolt",
            ok=False,
            detail=f"models.l3={name} needs Ollama ≥ 0.40.10",
            optional=True,
        )
    raw, parsed = version
    if parsed < NEMOTRON_BOLT_OLLAMA_FLOOR:
        return CheckResult(
            name="ollama_nemotron_bolt",
            ok=False,
            detail=f"Ollama {raw} — models.l3={name} needs Ollama ≥ 0.40.10",
            optional=True,
        )
    if l3_present is False:
        return CheckResult(
            name="ollama_nemotron_bolt",
            ok=False,
            detail=(
                f"{name} missing — run: ollama pull {NEMOTRON_BOLT_MODEL} "
                "(Nemotron Bolt E4B VLM recipe)"
            ),
            optional=True,
        )
    return None


def _check_ollama(
    settings: Settings,
    client: httpx.Client | None,
    *,
    l4_required: bool = False,
) -> list[CheckResult]:
    base = settings.ollama.base_url.rstrip("/")
    l3_model = settings.models.l3
    l4_model = settings.models.l4
    l5_model = settings.models.l5
    embedding_model = settings.cache.l1.embedding_model
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        response = http.get(f"{base}/api/tags")
        if response.status_code != 200:
            return [
                CheckResult(
                    name="ollama",
                    ok=False,
                    detail=f"unreachable at {base} (HTTP {response.status_code})",
                ),
                CheckResult(
                    name="model",
                    ok=False,
                    detail=f"{l3_model} not checked (Ollama unreachable)",
                ),
                CheckResult(
                    name="model_l4",
                    ok=False,
                    detail=f"{l4_model} not checked (Ollama unreachable)",
                    optional=True,
                ),
                CheckResult(
                    name="model_l5",
                    ok=False,
                    detail=f"{l5_model} not checked (Ollama unreachable)",
                    optional=True,
                ),
                CheckResult(
                    name="embedding_model",
                    ok=False,
                    detail=f"{embedding_model} not checked (Ollama unreachable)",
                    optional=True,
                ),
            ]
        data: dict[str, Any] = response.json()
        models = [m.get("name", "") for m in data.get("models", [])]

        def _present(model: str) -> bool:
            if _ollama_cloud_route(model):
                return True
            return any(name == model or name.startswith(f"{model}:") for name in models)

        def _detail(model: str, present: bool, missing: str) -> str:
            if _ollama_cloud_route(model):
                return _ollama_cloud_detail(model)
            if present:
                return f"{model} found"
            return missing

        l3_present = _present(l3_model)
        l4_present = _present(l4_model)
        l5_present = _present(l5_model)
        embedding_present = _present(embedding_model)
        embed_required = settings.cache.l1.enabled
        results = [
            CheckResult(name="ollama", ok=True, detail=f"reachable at {base}"),
            CheckResult(
                name="model",
                ok=l3_present,
                detail=_detail(
                    l3_model,
                    l3_present,
                    f"{l3_model} missing — run: ollama pull {l3_model}",
                ),
            ),
            CheckResult(
                name="model_l4",
                ok=l4_present,
                detail=_detail(
                    l4_model,
                    l4_present,
                    f"{l4_model} missing — run: ollama pull {l4_model} "
                    + (
                        "(required: Cursor is configured and long prompts route to L4)"
                        if l4_required
                        else "(L4 falls back to L3)"
                    ),
                ),
                optional=not l4_required,
            ),
            CheckResult(
                name="model_l5",
                ok=l5_present,
                detail=_detail(
                    l5_model,
                    l5_present,
                    f"{l5_model} missing — run: ollama pull {l5_model} (L5 optional large tier)",
                ),
                optional=True,
            ),
            CheckResult(
                name="embedding_model",
                ok=embedding_present,
                detail=_detail(
                    embedding_model,
                    embedding_present,
                    f"{embedding_model} missing — run: ollama pull {embedding_model} "
                    "(required for L1 semantic cache)",
                ),
                optional=not embed_required,
            ),
        ]
        warning = _ollama_q2_0_warning(http, base)
        if warning is not None:
            results.append(warning)
        flint_warning = _ollama_flint_warning(http, base, l4_model)
        if flint_warning is not None:
            results.append(flint_warning)
        ripple_warning = _ollama_ripple_warning(
            http, base, l4_model=l4_model, l5_model=l5_model
        )
        if ripple_warning is not None:
            results.append(ripple_warning)
        bolt_warning = _ollama_nemotron_bolt_warning(http, base, l3_model, l3_present=l3_present)
        if bolt_warning is not None:
            results.append(bolt_warning)
        return results
    except Exception as exc:
        return [
            CheckResult(name="ollama", ok=False, detail=f"unreachable at {base}: {exc}"),
            CheckResult(
                name="model", ok=False, detail=f"{l3_model} not checked (Ollama unreachable)"
            ),
            CheckResult(
                name="model_l4",
                ok=False,
                detail=f"{l4_model} not checked (Ollama unreachable)",
                optional=True,
            ),
            CheckResult(
                name="model_l5",
                ok=False,
                detail=f"{l5_model} not checked (Ollama unreachable)",
                optional=True,
            ),
            CheckResult(
                name="embedding_model",
                ok=False,
                detail=f"{embedding_model} not checked (Ollama unreachable)",
                optional=True,
            ),
        ]
    finally:
        if own_client:
            http.close()


def _embedding_vector(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    embedding = payload.get("embedding")
    return isinstance(embedding, list) and bool(embedding)


def _check_embedding_endpoint(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult:
    """Live embed call. Skipped when L1 is off; required when L1 is on (#764)."""
    if not settings.cache.l1.enabled:
        return CheckResult(
            name="embedding_endpoint",
            ok=True,
            detail="skipped (cache.l1.enabled is false)",
            optional=True,
        )
    base = settings.ollama.base_url.rstrip("/")
    url = f"{base}/api/embeddings"
    model = settings.cache.l1.embedding_model
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        response = http.post(url, json={"model": model, "prompt": "ok"})
        if response.status_code != 200:
            return CheckResult(
                name="embedding_endpoint",
                ok=False,
                detail=f"embed probe failed at {url} (HTTP {response.status_code})",
            )
        try:
            body = response.json()
        except Exception:
            body = None
        if not _embedding_vector(body):
            return CheckResult(
                name="embedding_endpoint",
                ok=False,
                detail=f"embed probe at {url} returned no vector",
            )
        return CheckResult(
            name="embedding_endpoint",
            ok=True,
            detail=f"embed probe ok at {url}",
        )
    except Exception as exc:
        return CheckResult(
            name="embedding_endpoint",
            ok=False,
            detail=f"embed probe failed at {url}: {exc}",
        )
    finally:
        if own_client:
            http.close()


def _check_frontier(settings: Settings) -> CheckResult:
    frontier = settings.frontier
    if not frontier.enabled:
        return CheckResult(
            name="frontier",
            ok=True,
            detail="disabled (set frontier.enabled: true to enable L6 escalation)",
            optional=True,
        )
    key = settings.resolve_frontier_api_key()
    if key:
        return CheckResult(
            name="frontier",
            ok=True,
            detail=f"enabled ({frontier.provider}/{frontier.model}), API key present",
            optional=True,
        )
    return CheckResult(
        name="frontier",
        ok=False,
        detail=(
            "enabled but no API key — set DAARI_FRONTIER_API_KEY or OPENAI_API_KEY "
            "for L6 escalation"
        ),
        optional=True,
    )


_ANTHROPIC_BODY_CAP_FLOOR = 32 * 1024 * 1024  # tip when below Anthropic's prior 32 MB floor
_ANTHROPIC_MESSAGES_BODY_CAP_MB = 128  # Messages + token-counting as of 2026-10-28


def _anthropic_frontier_configured(settings: Settings) -> bool:
    """True when frontier/BYOK can send Anthropic Messages (#2031)."""
    frontier = settings.frontier
    if not getattr(frontier, "enabled", False):
        return False
    from daari.router.anthropic_messages import infer_frontier_kind

    if infer_frontier_kind(frontier.provider, frontier.base_url) == "anthropic":
        return True
    for entry in list(getattr(frontier, "providers", None) or []):
        provider = str(getattr(entry, "provider", "") or "")
        base_url = str(getattr(entry, "base_url", "") or "")
        if infer_frontier_kind(provider, base_url) == "anthropic":
            return True
    return False


def _check_body_cap_below_provider(settings: Settings) -> CheckResult | None:
    """Tip when server.max_body_bytes binds before Anthropic's Messages cap (#2031)."""
    if not _anthropic_frontier_configured(settings):
        return None
    raw = getattr(getattr(settings, "server", None), "max_body_bytes", 0)
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        cap = 0
    if cap <= 0 or cap >= _ANTHROPIC_BODY_CAP_FLOOR:
        return None
    return CheckResult(
        name="body_cap_below_provider",
        ok=False,
        detail=(
            f"server.max_body_bytes={cap} is below Anthropic's "
            f"{_ANTHROPIC_MESSAGES_BODY_CAP_MB} MB Messages/token-counting limit "
            f"(raised 2026-10-28); BYOK clients may 413 here first. Raise via "
            f"DAARI_SERVER__MAX_BODY_BYTES on gateway-only hosts, or keep the "
            f"tight default when co-hosting local models"
        ),
        optional=True,
    )


def _anthropic_l6_slot_configured(settings: Settings) -> bool:
    """True when any L6 slot is sent native Anthropic Messages payloads (#2321).

    Mirrors ``build_frontier_pool``: pool entries are keyed by ``id`` (the
    executor's ``provider``), so an ``id`` of ``anthropic``/``claude`` or an
    ``anthropic.com`` ``base_url`` counts; the scalar shorthand uses
    ``frontier.provider``.
    """
    from daari.router.anthropic_messages import infer_frontier_kind

    frontier = settings.frontier
    providers = list(getattr(frontier, "providers", None) or [])
    if not providers:
        return infer_frontier_kind(frontier.provider, frontier.base_url) == "anthropic"
    for entry in providers:
        provider = str(getattr(entry, "id", "") or getattr(entry, "provider", "") or "")
        base_url = str(getattr(entry, "base_url", "") or "")
        if infer_frontier_kind(provider, base_url) == "anthropic":
            return True
    return False


def _check_frontier_auto_caching(settings: Settings) -> CheckResult:
    """Tip when frontier.auto_caching is on but no L6 slot is Anthropic-shaped (#2321)."""
    enabled = bool(getattr(settings.frontier, "auto_caching", False))
    if not enabled:
        return CheckResult(
            name="frontier_auto_caching",
            ok=True,
            detail="frontier.auto_caching=false",
            optional=True,
        )
    if _anthropic_l6_slot_configured(settings):
        return CheckResult(
            name="frontier_auto_caching",
            ok=True,
            detail="frontier.auto_caching with an Anthropic L6 slot configured",
            optional=True,
        )
    return CheckResult(
        name="frontier_auto_caching",
        ok=False,
        detail=(
            "frontier.auto_caching=true but no Anthropic-shaped L6 slot is "
            "configured (provider/id anthropic or claude, or an anthropic.com "
            "base_url) — the top-level cache_control inject is a no-op on every "
            "hop; add an Anthropic slot to frontier.providers or turn the flag off"
        ),
        optional=True,
    )


def _images_frontier_key_resolves(settings: Settings) -> bool:
    """True when env key or provider slot can serve POST /v1/images/generations."""
    if settings.resolve_frontier_api_key():
        return True
    try:
        from daari.gateway.images import resolve_images_target

        return resolve_images_target(settings) is not None
    except Exception:
        return False


def _check_responses_stream_resume(
    settings: Settings,
    *,
    openapi_paths: dict[str, Any] | None = None,
) -> CheckResult:
    """Dry OpenAPI tip for Responses GET stream resume (#1161)."""
    path = "/v1/responses/{response_id}"
    if openapi_paths is None:
        from daari.server.app import create_app

        # Defaults only: route OpenAPI is static, and create_app(settings)
        # would raise on unresolvable secret:// refs before secret_refs reports.
        _ = settings
        openapi_paths = create_app(Settings()).openapi().get("paths") or {}
    entry = openapi_paths.get(path) if isinstance(openapi_paths, dict) else None
    get_op = entry.get("get") if isinstance(entry, dict) else None
    if not isinstance(get_op, dict):
        return CheckResult(
            name="responses_stream_resume",
            ok=False,
            detail=f"OpenAPI missing GET {path} stream resume (stream/starting_after/409)",
            optional=True,
        )
    params = {
        p.get("name"): p
        for p in (get_op.get("parameters") or [])
        if isinstance(p, dict) and p.get("in") == "query"
    }
    stream = params.get("stream")
    starting = params.get("starting_after")
    responses = get_op.get("responses") or {}
    has_stream = isinstance(stream, dict) and bool(stream.get("description"))
    has_starting = isinstance(starting, dict) and bool(starting.get("description"))
    has_409 = "409" in responses
    if has_stream and has_starting and has_409:
        return CheckResult(
            name="responses_stream_resume",
            ok=True,
            detail=(
                f"OpenAPI GET {path} documents stream, starting_after, and 409 "
                "for non-terminal resume"
            ),
            optional=True,
        )
    missing = []
    if not has_stream:
        missing.append("stream")
    if not has_starting:
        missing.append("starting_after")
    if not has_409:
        missing.append("409")
    return CheckResult(
        name="responses_stream_resume",
        ok=False,
        detail=(f"OpenAPI GET {path} incomplete stream resume docs (missing {', '.join(missing)})"),
        optional=True,
    )


def _check_ocr(settings: Settings) -> CheckResult:
    """Tip when local OCR knobs are unset so /v1/ocr falls through to L6 (#1276)."""
    ocr = settings.ocr
    base = str(getattr(ocr, "base_url", "") or "").strip()
    vision = str(getattr(ocr, "vision_model", "") or "").strip()
    if base:
        return CheckResult(
            name="ocr",
            ok=True,
            detail=f"ocr.base_url set ({base.rstrip('/')})",
            optional=True,
        )
    if vision:
        return CheckResult(
            name="ocr",
            ok=True,
            detail=f"ocr.vision_model set ({vision})",
            optional=True,
        )
    return CheckResult(
        name="ocr",
        ok=False,
        detail=(
            "ocr.base_url and ocr.vision_model unset — POST /v1/ocr falls through "
            "to frontier L6; set a local OCR root or multimodal vision model "
            "(see clients-and-gateways.md / config.md)"
        ),
        optional=True,
    )


def _check_decisions(settings: Settings) -> CheckResult:
    """Tip when POST /v1/decisions lacks a local or gpt-6-luna path (#1501)."""
    systemone_on = bool(getattr(getattr(settings, "systemone", None), "enabled", True))
    frontier = getattr(settings, "frontier", None)
    frontier_on = bool(getattr(frontier, "enabled", False))
    frontier_key = bool(settings.resolve_frontier_api_key()) if frontier_on else False
    local_ok = systemone_on
    frontier_ok = frontier_on and frontier_key
    # Misconfigured frontier key is always actionable even when local works.
    if frontier_on and not frontier_key:
        return CheckResult(
            name="decisions",
            ok=False,
            detail=(
                "POST /v1/decisions: frontier enabled but no API key "
                "(gpt-6-luna L6 blocked) — set DAARI_FRONTIER_API_KEY or "
                "OPENAI_API_KEY (see clients-and-gateways.md / http-api)"
            ),
            optional=True,
        )
    if local_ok or frontier_ok:
        parts: list[str] = []
        if local_ok:
            from daari.gateway.systemone import explicit_systemone_base

            explicit = explicit_systemone_base(settings)
            upstream = f"explicit base_url {explicit}" if explicit else "ollama default"
            parts.append(
                "local models via systemone "
                f"({upstream}; clef/nimble/tev1/drex-1.5/microsoft-decision-1 "
                "+ decisions.local_models)"
            )
        if frontier_ok:
            parts.append("gpt-6-luna via frontier L6")
        return CheckResult(
            name="decisions",
            ok=True,
            detail=f"POST /v1/decisions available ({'; '.join(parts)})",
            optional=True,
        )
    return CheckResult(
        name="decisions",
        ok=False,
        detail=(
            "POST /v1/decisions: systemone.enabled=false and frontier.enabled=false "
            "(no local clef/nimble/tev1 or gpt-6-luna path) — enable systemone "
            "and/or frontier + API key (see clients-and-gateways.md / http-api)"
        ),
        optional=True,
    )


def _check_extractions(settings: Settings) -> CheckResult:
    """Tip when POST /v1/extractions lacks a local or frontier path (#2271)."""
    systemone_on = bool(getattr(getattr(settings, "systemone", None), "enabled", True))
    frontier = getattr(settings, "frontier", None)
    frontier_on = bool(getattr(frontier, "enabled", False))
    frontier_key = bool(settings.resolve_frontier_api_key()) if frontier_on else False
    local_ok = systemone_on
    frontier_ok = frontier_on and frontier_key
    if frontier_on and not frontier_key:
        return CheckResult(
            name="extractions",
            ok=False,
            detail=(
                "POST /v1/extractions: frontier enabled but no API key "
                "(OpenRouter Extractions L6 blocked) — set DAARI_FRONTIER_API_KEY, "
                "OPENROUTER_API_KEY, or OPENAI_API_KEY (see http-api)"
            ),
            optional=True,
        )
    if local_ok or frontier_ok:
        parts: list[str] = []
        if local_ok:
            parts.append("local models via systemone /v1/extractions")
        if frontier_ok:
            parts.append("frontier extraction slugs via L6")
        return CheckResult(
            name="extractions",
            ok=True,
            detail=f"POST /v1/extractions available ({'; '.join(parts)})",
            optional=True,
        )
    return CheckResult(
        name="extractions",
        ok=False,
        detail=(
            "POST /v1/extractions: systemone.enabled=false and frontier.enabled=false "
            "(no local or frontier extraction path) — enable systemone and/or "
            "frontier + API key (see http-api)"
        ),
        optional=True,
    )


def _daemon_stats_payload(
    settings: Settings,
    client: httpx.Client | None,
) -> dict[str, Any] | None:
    """One GET /v1/daari/stats for breaker tips (#1842 / #1932)."""
    host = settings.server.host
    port = settings.server.port
    url = f"http://{host}:{port}/v1/daari/stats"
    headers: dict[str, str] = {}
    api_key = settings.server.primary_master_key()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        response = http.get(url, headers=headers)
        if response.status_code != 200:
            return None
        payload = response.json()
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None
    finally:
        if own_client:
            http.close()


def _systemone_breaker_rows_from_daemon(
    settings: Settings,
    client: httpx.Client | None,
    *,
    daemon_stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """Read ``systemone_breaker`` from daemon stats, or None (#1842)."""
    payload = daemon_stats
    if payload is None:
        payload = _daemon_stats_payload(settings, client)
    if payload is None:
        return None
    rows = payload.get("systemone_breaker")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    return None


def _check_systemone_breaker(
    settings: Settings,
    *,
    httpx_client: httpx.Client | None = None,
    daemon_stats: dict[str, Any] | None = None,
) -> CheckResult | None:
    """Tip when a systemone upstream circuit is open (#1822 / #1842).

    Prefers the live daemon's ``GET /v1/daari/stats`` breaker state so a CLI
    ``daari doctor`` sees the serving process. Falls back to the in-process
    snapshot when the daemon is unreachable.
    """
    if not bool(getattr(getattr(settings, "systemone", None), "enabled", True)):
        return None
    from daari.gateway.systemone import breaker_snapshot

    rows = _systemone_breaker_rows_from_daemon(settings, httpx_client, daemon_stats=daemon_stats)
    if rows is None:
        rows = list(breaker_snapshot())
    open_rows = [row for row in rows if str(row.get("state") or "") == "open"]
    if not open_rows:
        return None
    parts = [
        f"{row.get('base') or 'systemone'} (cooldown {row.get('cooldown_seconds')}s)"
        for row in open_rows
    ]
    return CheckResult(
        name="systemone_breaker",
        ok=False,
        detail=(
            "systemone upstream circuit open for "
            + ", ".join(parts)
            + " — /v1/systemone and decisions hops fast-fail until cooldown"
        ),
        optional=True,
    )


def _fleet_breaker_rows_from_payload(
    payload: dict[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """Extract ``breakers`` inventory from a stats payload (#1932)."""
    if payload is None:
        return None
    rows = payload.get("breakers")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    return None


def _check_fleet_breakers(
    settings: Settings,
    *,
    httpx_client: httpx.Client | None = None,
    daemon_stats: dict[str, Any] | None = None,
) -> CheckResult | None:
    """Warn when any fleet breaker family is open (#1932)."""
    from daari.router.breaker_inventory import collect_breaker_inventory

    payload = daemon_stats
    if payload is None:
        payload = _daemon_stats_payload(settings, httpx_client)
    rows = _fleet_breaker_rows_from_payload(payload)
    if rows is None:
        rows = list(collect_breaker_inventory())
    open_rows = [row for row in rows if str(row.get("state") or "") == "open"]
    if not open_rows:
        return None
    parts = [f"{row.get('family') or '?'}:{row.get('target') or '?'}" for row in open_rows]
    return CheckResult(
        name="fleet_breakers",
        ok=False,
        detail=(
            "circuit open for "
            + ", ".join(parts)
            + " — failovers skip those targets until cooldown; "
            "POST /v1/daari/breakers/reset (admin) to close early"
        ),
        optional=True,
    )


def _check_decisions_local_models(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when systemone is on but no local decisions catalog model is present (#1590, #1792).

    An explicit ``systemone.base_url`` is probed at ``GET /v1/models``. Otherwise
    the check reads Ollama ``/api/tags``.
    """
    if not bool(getattr(getattr(settings, "systemone", None), "enabled", True)):
        return None
    from daari.gateway.decisions import local_decisions_models

    catalog = sorted(local_decisions_models(settings))
    if not catalog:
        return None
    from daari.gateway.systemone import explicit_systemone_base

    explicit = explicit_systemone_base(settings)
    # vLLM and other OpenAI-compatible roots advertise ids on /v1/models (#1792).
    openai_catalog = bool(explicit)
    base = explicit or settings.ollama.base_url.rstrip("/")
    catalog_url = f"{base}/v1/models" if openai_catalog else f"{base}/api/tags"
    from daari.gateway.systemone import systemone_auth_headers

    headers = systemone_auth_headers(settings)
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(catalog_url, headers=headers or None)
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        rows = data.get("data") if openai_catalog else data.get("models")
        id_key = "id" if openai_catalog else "name"
        names = [str(m.get(id_key) or "") for m in (rows or []) if isinstance(m, dict)]
        cloud = [model for model in catalog if _ollama_cloud_route(model)]
        local_ids = [model for model in catalog if not _ollama_cloud_route(model)]
        if not local_ids:
            shown = ", ".join(cloud)
            return CheckResult(
                name="decisions_local_models",
                ok=True,
                detail=_ollama_cloud_detail(shown),
                optional=True,
            )
        present = [
            model
            for model in local_ids
            if any(name == model or name.startswith(f"{model}:") for name in names if name)
        ]
        if present:
            return None
        # Catalog grew with d3 + d1 + AutoTrust; keep enough ids that operators
        # see each family and older judges without opening ollama.md (#1983/#2146).
        tip_n = 20
        shown = ", ".join(local_ids[:tip_n])
        extra = f" (+{len(local_ids) - tip_n} more)" if len(local_ids) > tip_n else ""
        example = local_ids[0]
        if openai_catalog:
            detail = (
                "POST /v1/decisions local catalog models not in the systemone "
                f"upstream at {base}: {shown}{extra} — serve one there "
                f"(e.g. id {example}) or extend decisions.local_models "
                "(see ollama.md)"
            )
        else:
            detail = (
                "POST /v1/decisions local catalog models not in Ollama tags at "
                f"{base}: {shown}{extra} — pull one (e.g. `ollama pull {example}`) "
                "or extend decisions.local_models (see ollama.md)"
            )
        return CheckResult(
            name="decisions_local_models",
            ok=False,
            detail=detail,
            optional=True,
        )
    finally:
        if own_client:
            http.close()


# Liquid AI d1 decision tags operators may pull after Ollama 0.40.12 (#1985).
_D1_HOST_HINTS = ("d1", "d1:2b", "d1-omni")
# AutoTrust family operators may pull after Ollama 0.40.15 (#2146).
_AUTOTRUST_HOST_HINTS = (
    "autotrust-jev",
    "autotrust-jev:9b",
    "autotrust-jev:35b",
    "autotrust-jev:27b-vl",
)
_UNUSED_DECISIONS_HOST_HINTS = _D1_HOST_HINTS + _AUTOTRUST_HOST_HINTS


def _host_lists_model(names: list[str], model: str) -> bool:
    return any(name == model or name.startswith(f"{model}:") for name in names if name)


def _check_decisions_unused_host_models(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama serves d1*/autotrust* omitted from the local catalog (#1985/#2146)."""
    if not bool(getattr(getattr(settings, "systemone", None), "enabled", True)):
        return None
    from daari.gateway.decisions import local_decisions_models
    from daari.gateway.systemone import explicit_systemone_base, systemone_auth_headers

    catalog = local_decisions_models(settings)
    explicit = explicit_systemone_base(settings)
    openai_catalog = bool(explicit)
    base = explicit or settings.ollama.base_url.rstrip("/")
    catalog_url = f"{base}/v1/models" if openai_catalog else f"{base}/api/tags"
    headers = systemone_auth_headers(settings)
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(catalog_url, headers=headers or None)
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        rows = data.get("data") if openai_catalog else data.get("models")
        id_key = "id" if openai_catalog else "name"
        names = [str(m.get(id_key) or "") for m in (rows or []) if isinstance(m, dict)]
        unused = [
            hint
            for hint in _UNUSED_DECISIONS_HOST_HINTS
            if _host_lists_model(names, hint) and hint not in catalog
        ]
        if not unused:
            return None
        shown = ", ".join(unused)
        return CheckResult(
            name="decisions_unused_host_models",
            ok=False,
            detail=(
                f"Ollama/systemone at {base} serves {shown} but they are not in the "
                "local decisions catalog — add them via decisions.local_models "
                "(see ollama.md) so POST /v1/decisions can use the free local path"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_lfm3_unused(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama lists lfm3 but models.l3 is not wired to it (#1985)."""
    from daari.setup.models import LFM3_MODEL

    l3 = str(getattr(settings.models, "l3", None) or "").strip()
    if l3 == LFM3_MODEL or l3.startswith(f"{LFM3_MODEL}:"):
        return None
    base = settings.ollama.base_url.rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(f"{base}/api/tags")
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        names = [
            str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)
        ]
        if not _host_lists_model(names, LFM3_MODEL):
            return None
        return CheckResult(
            name="ollama_lfm3_unused",
            ok=False,
            detail=(
                f"{LFM3_MODEL} is present on Ollama at {base} but models.l3={l3!r} — "
                f"run `daari setup models --lfm3` for the 256K local-agent L3 recipe"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_lfm3_vl_unused(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama lists lfm3-vl but models.l4 is not wired to it (#2006)."""
    from daari.setup.models import LFM3_VL_MODEL

    l4 = str(getattr(settings.models, "l4", None) or "").strip()
    if l4 == LFM3_VL_MODEL or l4.startswith(f"{LFM3_VL_MODEL}:"):
        return None
    base = settings.ollama.base_url.rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(f"{base}/api/tags")
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        names = [
            str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)
        ]
        if not _host_lists_model(names, LFM3_VL_MODEL):
            return None
        return CheckResult(
            name="ollama_lfm3_vl_unused",
            ok=False,
            detail=(
                f"{LFM3_VL_MODEL} is present on Ollama at {base} but models.l4={l4!r} — "
                f"run `daari setup models --lfm3-vl` for the multimodal L4 vision recipe"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_mimo_unused(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama lists mimo-v2.6 but models.l4 is not wired to it (#2147)."""
    from daari.setup.models import MIMO_MODEL

    l4 = str(getattr(settings.models, "l4", None) or "").strip()
    if l4 == MIMO_MODEL or l4.startswith(f"{MIMO_MODEL}:"):
        return None
    base = settings.ollama.base_url.rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(f"{base}/api/tags")
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        names = [
            str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)
        ]
        if not _host_lists_model(names, MIMO_MODEL):
            return None
        return CheckResult(
            name="ollama_mimo_unused",
            ok=False,
            detail=(
                f"{MIMO_MODEL} is present on Ollama at {base} but models.l4={l4!r} — "
                f"run `daari setup models --mimo` for the L4 code/agent recipe "
                f"(Ollama ≥ 0.40.15)"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _lfm3_omni_speech_wired(settings: Settings) -> bool:
    """True when tts and asr both point at Ollama /v1 with lfm3-omni (#2037)."""
    from daari.setup.models import LFM3_OMNI_MODEL

    tip = f"{settings.ollama.base_url.rstrip('/')}/v1"
    for section in (settings.tts, settings.asr):
        base = str(getattr(section, "base_url", "") or "").strip().rstrip("/")
        model = str(getattr(section, "model", "") or "").strip()
        if base != tip:
            return False
        if model != LFM3_OMNI_MODEL and not model.startswith(f"{LFM3_OMNI_MODEL}:"):
            return False
    return True


def _lfm3_omni_l4_wired(settings: Settings) -> bool:
    from daari.setup.models import LFM3_OMNI_MODEL

    l4 = str(getattr(settings.models, "l4", None) or "").strip()
    return l4 == LFM3_OMNI_MODEL or l4.startswith(f"{LFM3_OMNI_MODEL}:")


def _check_lfm3_omni_unused(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama lists lfm3-omni but speech (and optional L4) are unwired (#2037)."""
    from daari.setup.models import LFM3_OMNI_MODEL

    speech_ok = _lfm3_omni_speech_wired(settings)
    l4_ok = _lfm3_omni_l4_wired(settings)
    # Primary recipe target is speech; quiet when speech is wired.
    if speech_ok:
        return None
    base = settings.ollama.base_url.rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(f"{base}/api/tags")
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        names = [
            str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)
        ]
        if not _host_lists_model(names, LFM3_OMNI_MODEL):
            return None
        l4 = str(getattr(settings.models, "l4", None) or "").strip()
        extra = ""
        if not l4_ok:
            extra = f" (optional chat path: models.l4={l4!r}, not {LFM3_OMNI_MODEL})"
        return CheckResult(
            name="ollama_lfm3_omni_unused",
            ok=False,
            detail=(
                f"{LFM3_OMNI_MODEL} is present on Ollama at {base} but tts/asr "
                f"are unwired{extra} — run `daari setup models --lfm3-omni` for "
                f"the local speech recipe"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _decision_rules_use_safeguard(settings: Settings) -> bool:
    from daari.setup.models import SAFEGUARD_TAG

    guardrails = getattr(settings, "guardrails", None)
    if guardrails is None:
        return False
    for rules in (guardrails.input_rules or [], guardrails.output_rules or []):
        for rule in rules:
            if str(getattr(rule, "kind", "") or "").strip().lower() != "decision":
                continue
            model = str(getattr(rule, "model", None) or "").strip()
            if not model:
                continue
            if model == SAFEGUARD_TAG or model.startswith(f"{SAFEGUARD_TAG}:"):
                return True
    return False


def _check_safeguard_unused(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Tip when Ollama lists gpt-oss-safeguard but no decision guardrail uses it (#2032)."""
    from daari.setup.models import SAFEGUARD_TAG

    if _decision_rules_use_safeguard(settings):
        return None
    base = settings.ollama.base_url.rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(f"{base}/api/tags")
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        names = [
            str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)
        ]
        if not _host_lists_model(names, SAFEGUARD_TAG):
            return None
        return CheckResult(
            name="ollama_safeguard_unused",
            ok=False,
            detail=(
                f"{SAFEGUARD_TAG} is present on Ollama at {base} but no "
                "kind=decision guardrail rule uses it — "
                "run `daari setup models --safeguard` for the bring-your-own-policy recipe"
            ),
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_images_generations(
    settings: Settings,
    *,
    openapi_paths: dict[str, Any] | None = None,
) -> CheckResult:
    """Dry OpenAPI tip for images/generations when frontier can escalate (#1092)."""
    if not settings.frontier.enabled:
        return CheckResult(
            name="images_generations",
            ok=True,
            detail="skipped (frontier disabled — POST /v1/images/generations returns 501)",
            optional=True,
        )
    if not _images_frontier_key_resolves(settings):
        return CheckResult(
            name="images_generations",
            ok=False,
            detail=(
                "frontier.enabled but no API key — POST /v1/images/generations "
                "returns 501; set DAARI_FRONTIER_API_KEY / OPENAI_API_KEY or "
                "frontier.providers[].keys"
            ),
            optional=True,
        )
    path = "/v1/images/generations"
    if openapi_paths is None:
        from daari.server.app import create_app

        openapi_paths = create_app(settings).openapi().get("paths") or {}
    entry = openapi_paths.get(path) if isinstance(openapi_paths, dict) else None
    if isinstance(entry, dict) and "post" in entry:
        return CheckResult(
            name="images_generations",
            ok=True,
            detail=f"OpenAPI lists POST {path}",
            optional=True,
        )
    return CheckResult(
        name="images_generations",
        ok=False,
        detail=f"OpenAPI missing POST {path} — image clients will get 501",
        optional=True,
    )


def _modality_frontier_key_resolves(
    settings: Settings,
    *,
    resolve_target,
) -> bool:
    if settings.resolve_frontier_api_key():
        return True
    try:
        return resolve_target(settings) is not None
    except Exception:
        return False


def _check_l6_modality_route(
    settings: Settings,
    *,
    name: str,
    path: str,
    resolve_target,
    openapi_paths: dict[str, Any] | None = None,
) -> CheckResult:
    """Dry OpenAPI tip for a governed L6 modality when frontier can escalate (#1110)."""
    if not settings.frontier.enabled:
        return CheckResult(
            name=name,
            ok=True,
            detail=f"skipped (frontier disabled — POST {path} returns 501)",
            optional=True,
        )
    if not _modality_frontier_key_resolves(settings, resolve_target=resolve_target):
        return CheckResult(
            name=name,
            ok=False,
            detail=(
                f"frontier.enabled but no API key — POST {path} "
                "returns 501; set DAARI_FRONTIER_API_KEY / OPENAI_API_KEY or "
                "frontier.providers[].keys"
            ),
            optional=True,
        )
    if openapi_paths is None:
        from daari.server.app import create_app

        openapi_paths = create_app(settings).openapi().get("paths") or {}
    entry = openapi_paths.get(path) if isinstance(openapi_paths, dict) else None
    if isinstance(entry, dict) and "post" in entry:
        return CheckResult(
            name=name,
            ok=True,
            detail=f"OpenAPI lists POST {path}",
            optional=True,
        )
    return CheckResult(
        name=name,
        ok=False,
        detail=f"OpenAPI missing POST {path} — clients will get 501",
        optional=True,
    )


def _check_moderations(
    settings: Settings,
    *,
    openapi_paths: dict[str, Any] | None = None,
) -> CheckResult:
    from daari.gateway.moderations import resolve_moderations_target

    return _check_l6_modality_route(
        settings,
        name="moderations",
        path="/v1/moderations",
        resolve_target=resolve_moderations_target,
        openapi_paths=openapi_paths,
    )


def _check_rerank(
    settings: Settings,
    *,
    openapi_paths: dict[str, Any] | None = None,
) -> CheckResult:
    from daari.gateway.rerank import resolve_rerank_target

    return _check_l6_modality_route(
        settings,
        name="rerank",
        path="/v1/rerank",
        resolve_target=resolve_rerank_target,
        openapi_paths=openapi_paths,
    )


def _check_l1_diversity(settings: Settings) -> CheckResult:
    """Trust PRD T1b: warn when a category serves few unique answers."""
    try:
        from daari.cache.semantic import SemanticCache

        cache = SemanticCache(
            path=str(settings.l1_cache_path),
            embedder=None,  # type: ignore[arg-type] — diversity_stats never embeds
            enabled=settings.cache.l1.enabled,
        )
        stats = cache.diversity_stats()
    except Exception as exc:
        return CheckResult(
            name="l1-diversity", ok=True, detail=f"not checked ({exc})", optional=True
        )
    suspicious = [
        f"{category} ({data['unique_answers']}/{data['entries']} unique)"
        for category, data in stats.items()
        if data["entries"] >= 10 and data["ratio"] < 0.5
    ]
    if suspicious:
        return CheckResult(
            name="l1-diversity",
            ok=False,
            detail=(
                "low answer diversity — possible cache false positives in: "
                + ", ".join(sorted(suspicious))
            ),
            optional=True,
        )
    return CheckResult(
        name="l1-diversity",
        ok=True,
        detail=f"healthy ({len(stats)} categories tracked)",
        optional=True,
    )


def _check_daemon(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult:
    host = settings.server.host
    port = settings.server.port
    url = f"http://{host}:{port}/v1/daari/stats"
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        response = http.get(url)
        if response.status_code == 200:
            total = response.json().get("total_requests", 0)
            return CheckResult(
                name="daemon",
                ok=True,
                detail=f"running at http://{host}:{port} ({total} requests served)",
                optional=True,
            )
        return CheckResult(
            name="daemon",
            ok=False,
            detail=f"not responding at http://{host}:{port} (HTTP {response.status_code})",
            optional=True,
        )
    except Exception:
        return CheckResult(
            name="daemon",
            ok=False,
            detail="not running (start with: daari serve)",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_warm_models(
    settings: Settings,
    client: httpx.Client | None,
    *,
    daemon_ok: bool,
) -> CheckResult:
    """Optional hint when daari is up but Ollama has no configured models loaded (#843)."""
    if not daemon_ok:
        return CheckResult(
            name="warm_models",
            ok=True,
            detail="skipped (daemon not running)",
            optional=True,
        )
    from daari.setup.models import configured_warm_models, model_present

    wanted = configured_warm_models(settings)
    if not wanted:
        return CheckResult(
            name="warm_models",
            ok=True,
            detail="no configured models",
            optional=True,
        )
    url = f"{settings.ollama.base_url.rstrip('/')}/api/ps"
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        response = http.get(url)
        if response.status_code >= 400:
            return CheckResult(
                name="warm_models",
                ok=True,
                detail=f"/api/ps not checked (HTTP {response.status_code})",
                optional=True,
            )
        models = response.json().get("models") or []
        loaded = [
            str(item.get("name") or item.get("model") or "")
            for item in models
            if isinstance(item, dict)
        ]
        loaded = [name for name in loaded if name]
        if any(model_present(want, loaded) for want in wanted):
            return CheckResult(
                name="warm_models",
                ok=True,
                detail=f"loaded: {', '.join(loaded) or '(none)'}",
                optional=True,
            )
        return CheckResult(
            name="warm_models",
            ok=False,
            detail=("daemon up but no configured models in /api/ps — run: daari models warm"),
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="warm_models",
            ok=True,
            detail=f"/api/ps not checked ({exc})",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_redis(settings: Settings) -> CheckResult:
    """PING configured Redis when cache.backend=redis (#584)."""
    if getattr(settings.cache, "backend", "disk") != "redis":
        return CheckResult(
            name="redis",
            ok=True,
            detail="disabled (cache.backend!=redis)",
            optional=True,
        )
    redis_url = str(getattr(settings.cache, "redis_url", "") or "").strip()
    timeout = float(getattr(settings.cache, "redis_timeout_seconds", 2.0) or 2.0)
    if not redis_url:
        return CheckResult(
            name="redis",
            ok=False,
            detail="cache.backend=redis but cache.redis_url is empty",
            optional=True,
        )
    try:
        from daari.cache.redis_client import connect_redis

        client = connect_redis(redis_url, timeout_seconds=timeout)
        client.ping()
        return CheckResult(
            name="redis",
            ok=True,
            detail=f"PING ok ({redis_url})",
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="redis",
            ok=False,
            detail=(
                f"unreachable at {redis_url}: {type(exc).__name__}: {exc} — "
                "check redis_url / network, or set cache.backend=disk"
            ),
            optional=True,
        )


def _postgres_store_backends(settings: Settings) -> list[tuple[str, str]]:
    """Return ``(check_name, config_path)`` for stores on Postgres (#1652)."""
    pg_url = (getattr(settings.observability, "postgres_url", "") or "").strip()
    if not pg_url:
        return []
    stores: list[tuple[str, str]] = []
    if getattr(settings.server.virtual_keys, "backend", "sqlite") == "postgres":
        stores.append(("postgres.virtual_keys", "server.virtual_keys.backend"))
    if getattr(settings.observability, "backend", "sqlite") == "postgres":
        stores.append(("postgres.usage", "observability.backend"))
    rl = getattr(settings.observability, "request_log", None)
    if getattr(rl, "backend", "jsonl") == "postgres":
        stores.append(("postgres.request_log", "observability.request_log.backend"))
    if getattr(settings.enterprise, "audit_backend", "sqlite") == "postgres":
        stores.append(("postgres.audit", "enterprise.audit_backend"))
    for attr, label in (
        ("batches", "batches.backend"),
        ("files", "files.backend"),
        ("responses", "responses.backend"),
    ):
        section = getattr(settings, attr, None)
        if getattr(section, "backend", "sqlite") == "postgres":
            stores.append((f"postgres.{attr}", label))
    return stores


def _check_postgres_stores(settings: Settings) -> list[CheckResult]:
    """Per-store Postgres reachability for ``daari doctor`` (#1652)."""
    stores = _postgres_store_backends(settings)
    if not stores:
        return [
            CheckResult(
                name="postgres",
                ok=True,
                detail="disabled (no store backend=postgres)",
                optional=True,
            )
        ]
    pg_url = (settings.observability.postgres_url or "").strip()
    from daari.gateway.openai import _probe_postgres_url

    probe = _probe_postgres_url(pg_url)
    results: list[CheckResult] = []
    for name, config_path in stores:
        if probe == "ok":
            results.append(
                CheckResult(
                    name=name,
                    ok=True,
                    detail=f"SELECT 1 ok ({config_path})",
                    optional=True,
                )
            )
        else:
            results.append(
                CheckResult(
                    name=name,
                    ok=False,
                    detail=(
                        f"unreachable ({config_path}): {probe} — "
                        "auth fails closed; budgets soft-allow with "
                        "X-Daari-Budget-Degraded; see auth-and-keys.md"
                    ),
                    optional=True,
                )
            )
    return results


def _check_cma_inference_tip(
    settings: Settings,
    *,
    daemon_ok: bool,
) -> CheckResult | None:
    """Optional tip when the Anthropic facade is up (#2257).

    Reminds operators that self-hosted Claude Managed Agents can point
    inference at daari. Wording must not claim an Anthropic partnership.
    Quiet when the daemon is down so doctor stays silent offline.
    """
    if not daemon_ok:
        return None
    host = settings.server.host
    port = settings.server.port
    return CheckResult(
        name="cma_inference",
        ok=True,
        detail=(
            f"Anthropic facade listening at http://{host}:{port} — "
            "self-hosted Claude Managed Agents (CMA) can set their inference "
            "base URL here; see docs/developer/guides/clients/claude-managed-agents.md"
        ),
        optional=True,
    )


def _check_ready(
    settings: Settings,
    client: httpx.Client | None,
    *,
    daemon_ok: bool,
) -> CheckResult:
    """Mirror GET /ready when the daemon answered stats (#584)."""
    if not daemon_ok:
        return CheckResult(
            name="ready",
            ok=True,
            detail="skipped (daemon not running)",
            optional=True,
        )
    host = settings.server.host
    port = settings.server.port
    url = f"http://{host}:{port}/ready"
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        response = http.get(url)
        try:
            payload = response.json()
        except Exception:
            payload = {}
        status = str(payload.get("status") or "").strip() or f"http_{response.status_code}"
        checks = payload.get("checks") if isinstance(payload.get("checks"), dict) else {}
        checks_detail = ", ".join(f"{k}={v}" for k, v in checks.items()) if checks else ""
        detail = f"status={status}"
        if checks_detail:
            detail += f" ({checks_detail})"
        if status == "ready":
            return CheckResult(name="ready", ok=True, detail=detail, optional=True)
        if status in ("degraded", "not_ready"):
            return CheckResult(
                name="ready",
                ok=False,
                detail=f"{detail} — fix dependencies before traffic; see GET /ready",
                optional=True,
            )
        return CheckResult(
            name="ready",
            ok=False,
            detail=f"{detail} (HTTP {response.status_code})",
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="ready",
            ok=False,
            detail=f"GET /ready failed: {type(exc).__name__}: {exc}",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_metrics_auth(
    settings: Settings,
    client: httpx.Client | None,
    *,
    daemon_ok: bool,
) -> CheckResult:
    """Warn when unauthenticated GET /metrics is locked by server.api_key (#596)."""
    if not daemon_ok:
        return CheckResult(
            name="metrics_auth",
            ok=True,
            detail="skipped (daemon not running)",
            optional=True,
        )
    if not getattr(settings.observability, "prometheus", True):
        return CheckResult(
            name="metrics_auth",
            ok=True,
            detail="disabled (observability.prometheus=false)",
            optional=True,
        )
    api_key = settings.server.primary_master_key()
    if not api_key:
        return CheckResult(
            name="metrics_auth",
            ok=True,
            detail="open (server.api_key unset — /metrics needs no Bearer)",
            optional=True,
        )
    host = settings.server.host
    port = settings.server.port
    url = f"http://{host}:{port}/metrics"
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        response = http.get(url)
        if response.status_code == 401:
            return CheckResult(
                name="metrics_auth",
                ok=False,
                detail=(
                    "GET /metrics returned 401 without Authorization — scrapers need "
                    "Bearer <server.api_key> (Helm: serviceMonitor.bearerTokenSecret), "
                    "or set observability.metrics_port for an auth-free scrape listener"
                ),
                optional=True,
            )
        if response.status_code == 200:
            return CheckResult(
                name="metrics_auth",
                ok=True,
                detail="open (unauthenticated GET /metrics returned 200)",
                optional=True,
            )
        return CheckResult(
            name="metrics_auth",
            ok=True,
            detail=f"HTTP {response.status_code} (no 401 lock detected)",
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="metrics_auth",
            ok=False,
            detail=f"GET /metrics failed: {type(exc).__name__}: {exc}",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_fleet_artifacts(settings: Settings) -> CheckResult:
    """Warn when fleet signals collide with per-pod SQLite artifacts (#476, #478)."""
    raw = os.environ.get("DAARI_FLEET_REPLICAS", "1").strip() or "1"
    try:
        replicas = int(raw)
    except ValueError:
        return CheckResult(
            name="fleet_artifacts",
            ok=False,
            detail=f"DAARI_FLEET_REPLICAS={raw!r} is not an integer",
            optional=True,
        )

    sqlite_artifacts: list[str] = []
    if settings.batches.backend == "sqlite":
        sqlite_artifacts.append("batches.backend=sqlite")
    if settings.files.backend == "sqlite":
        sqlite_artifacts.append("files.backend=sqlite")
    if settings.responses.backend == "sqlite":
        sqlite_artifacts.append("responses.backend=sqlite")
    if settings.observability.backend == "sqlite":
        sqlite_artifacts.append("observability.backend=sqlite")
    audit_backend = getattr(settings.enterprise, "audit_backend", "sqlite") or "sqlite"
    if audit_backend == "sqlite":
        sqlite_artifacts.append("enterprise.audit_backend=sqlite")
    vk_backend = getattr(settings.server.virtual_keys, "backend", "sqlite") or "sqlite"
    if vk_backend == "sqlite":
        sqlite_artifacts.append("server.virtual_keys.backend=sqlite")
    rl_cfg = getattr(settings.observability, "request_log", None)
    rl_backend = (getattr(rl_cfg, "backend", "jsonl") if rl_cfg is not None else "jsonl") or "jsonl"
    if rl_backend == "jsonl":
        sqlite_artifacts.append("observability.request_log.backend=jsonl")

    signals: list[str] = []
    if replicas > 1:
        signals.append(f"DAARI_FLEET_REPLICAS={replicas}")
    if settings.cache.backend == "redis":
        signals.append("cache.backend=redis")
    if settings.observability.backend == "postgres":
        signals.append("observability.backend=postgres")
    if rl_backend == "postgres":
        signals.append("observability.request_log.backend=postgres")

    # Artifacts that must be shared across a fleet.
    needs_shared = [
        part
        for part in sqlite_artifacts
        if part.startswith(("batches.", "files.", "responses.", "server.virtual_keys."))
    ]
    if settings.observability.backend == "sqlite" and signals:
        # Ledger split only matters when some other fleet signal is already on.
        needs_shared.append("observability.backend=sqlite")
    if audit_backend == "sqlite" and signals:
        needs_shared.append("enterprise.audit_backend=sqlite")
    if rl_backend == "jsonl" and signals:
        needs_shared.append("observability.request_log.backend=jsonl")

    if needs_shared and signals:
        return CheckResult(
            name="fleet_artifacts",
            ok=False,
            detail=(
                f"fleet signals ({', '.join(signals)}) with per-pod SQLite "
                f"({', '.join(needs_shared)}) — GET /v1/batches|files|responses "
                "can 404 across replicas, SSO-minted keys 401 on other pods, and "
                "audit export is incomplete; set batches.backend=postgres, "
                "files.backend=postgres, responses.backend=postgres, "
                "server.virtual_keys.backend=postgres, "
                "observability.backend=postgres, "
                "observability.request_log.backend=postgres, and "
                "enterprise.audit_backend=postgres (with observability.postgres_url), "
                "or keep a single replica"
            ),
            optional=True,
        )

    if not sqlite_artifacts and replicas > 1:
        detail = f"fleet_replicas={replicas}; artifact backends ok"
    elif signals and not needs_shared:
        detail = f"fleet signals ok ({', '.join(signals)}); shared backends configured"
    else:
        detail = f"fleet_replicas={replicas} (single-node SQLite defaults are fine)"
    return CheckResult(name="fleet_artifacts", ok=True, detail=detail, optional=True)


def _check_fleet_cache(settings: Settings) -> CheckResult:
    """Warn when multi-replica fleet runs without shared Redis L0/session (#510)."""
    raw = os.environ.get("DAARI_FLEET_REPLICAS", "1").strip() or "1"
    try:
        replicas = int(raw)
    except ValueError:
        return CheckResult(
            name="fleet_cache",
            ok=False,
            detail=f"DAARI_FLEET_REPLICAS={raw!r} is not an integer",
            optional=True,
        )

    multi = replicas > 1
    cache_backend = (settings.cache.backend or "disk").strip().lower()
    affinity = bool(getattr(settings.routing, "session_affinity", False))
    if not multi:
        return CheckResult(
            name="fleet_cache",
            ok=True,
            detail=f"fleet_replicas={replicas} (in-process L0/session fine)",
            optional=True,
        )

    problems: list[str] = []
    if cache_backend != "redis":
        problems.append(f"cache.backend={cache_backend} (L0 + singleflight are per-pod)")
    if affinity and cache_backend != "redis":
        problems.append(
            "routing.session_affinity=true without cache.backend=redis (pins stay per-process)"
        )
    if problems:
        return CheckResult(
            name="fleet_cache",
            ok=False,
            detail=(
                f"DAARI_FLEET_REPLICAS={replicas} with "
                + "; ".join(problems)
                + " — set cache.backend=redis so L0/session/singleflight "
                "share across replicas, or keep a single replica"
            ),
            optional=True,
        )
    return CheckResult(
        name="fleet_cache",
        ok=True,
        detail=f"fleet_replicas={replicas}; cache.backend=redis",
        optional=True,
    )


def _check_mcp_oauth_revoke_fleet(settings: Settings) -> CheckResult:
    """Warn when local AS revoke denylist is process-local on a multi-replica fleet (#1498)."""
    oauth = getattr(getattr(settings, "integrations", None), "mcp_oauth", None)
    if not bool(getattr(oauth, "local_as", False)):
        return CheckResult(
            name="mcp_oauth_revoke_fleet",
            ok=True,
            detail="mcp_oauth.local_as off (revoke denylist unused)",
            optional=True,
        )
    raw = os.environ.get("DAARI_FLEET_REPLICAS", "1").strip() or "1"
    try:
        replicas = int(raw)
    except ValueError:
        return CheckResult(
            name="mcp_oauth_revoke_fleet",
            ok=False,
            detail=f"DAARI_FLEET_REPLICAS={raw!r} is not an integer",
            optional=True,
        )
    cache_backend = str(getattr(settings.cache, "backend", "disk") or "disk").strip().lower()
    redis_url = str(getattr(settings.cache, "redis_url", "") or "").strip()
    pg_url = str(getattr(settings.observability, "postgres_url", "") or "").strip()
    shared = (cache_backend == "redis" and bool(redis_url)) or bool(pg_url)
    if replicas <= 1:
        return CheckResult(
            name="mcp_oauth_revoke_fleet",
            ok=True,
            detail=(
                "single replica: in-process revoked-jti denylist is fine "
                "(not backup-critical; TTL = token exp)"
                if not shared
                else "single replica with shared Redis/Postgres revoke store"
            ),
            optional=True,
        )
    if shared:
        backend = "redis" if cache_backend == "redis" and redis_url else "postgres"
        return CheckResult(
            name="mcp_oauth_revoke_fleet",
            ok=True,
            detail=f"fleet_replicas={replicas}; revoked jtis via {backend}",
            optional=True,
        )
    return CheckResult(
        name="mcp_oauth_revoke_fleet",
        ok=False,
        detail=(
            f"DAARI_FLEET_REPLICAS={replicas} with mcp_oauth.local_as but no shared "
            "store — POST /oauth/revoke only sticks on one pod; set "
            "cache.backend=redis or observability.postgres_url so revoked jtis "
            "are readable from every replica (denylist is TTL-bound, not backed up)"
        ),
        optional=True,
    )


def _check_scoped_cache_fleet(settings: Settings) -> CheckResult:
    """Warn when tenant cache_scope meets disk cache on a multi-replica fleet (#891)."""
    raw = os.environ.get("DAARI_FLEET_REPLICAS", "1").strip() or "1"
    try:
        replicas = int(raw)
    except ValueError:
        return CheckResult(
            name="scoped_cache_fleet",
            ok=False,
            detail=f"DAARI_FLEET_REPLICAS={raw!r} is not an integer",
            optional=True,
        )

    cache_backend = (settings.cache.backend or "disk").strip().lower()
    if replicas <= 1:
        return CheckResult(
            name="scoped_cache_fleet",
            ok=True,
            detail=f"fleet_replicas={replicas} (scoped cache fine on single node)",
            optional=True,
        )
    if cache_backend == "redis":
        return CheckResult(
            name="scoped_cache_fleet",
            ok=True,
            detail=f"fleet_replicas={replicas}; cache.backend=redis",
            optional=True,
        )
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return CheckResult(
            name="scoped_cache_fleet",
            ok=True,
            detail="virtual keys disabled (no tenant cache_scope)",
            optional=True,
        )

    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception as exc:
        return CheckResult(
            name="scoped_cache_fleet",
            ok=True,
            detail=f"virtual-key store unread ({exc})",
            optional=True,
        )

    scoped: list[str] = []
    for key in store.list():
        scope = (getattr(key, "cache_scope", None) or "global").strip().lower()
        if scope != "global":
            scoped.append(f"key {key.name}={scope}")
    try:
        teams = store.list_teams() if hasattr(store, "list_teams") else []
    except Exception:
        teams = []
    for team in teams:
        scope = (getattr(team, "cache_scope", None) or "global").strip().lower()
        if scope != "global":
            scoped.append(f"team {team.name}={scope}")

    if not scoped:
        return CheckResult(
            name="scoped_cache_fleet",
            ok=True,
            detail=f"fleet_replicas={replicas}; all cache_scope=global",
            optional=True,
        )

    shown = ", ".join(scoped[:6])
    extra = f" (+{len(scoped) - 6} more)" if len(scoped) > 6 else ""
    return CheckResult(
        name="scoped_cache_fleet",
        ok=False,
        detail=(
            f"DAARI_FLEET_REPLICAS={replicas} with cache.backend={cache_backend} "
            f"and non-global cache_scope ({shown}{extra}) — tenant L0/L1 stays "
            "per-pod; set cache.backend=redis so scoped keys share across replicas, "
            "or keep a single replica"
        ),
        optional=True,
    )


def _has_request_quota_windows(settings: Settings) -> bool:
    """True when any key/team budget window carries a request cap."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return False
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return False
    for key in store.list():
        for window in key.budget_windows:
            if int(getattr(window, "max_requests", 0) or 0) > 0:
                return True
        if int(getattr(key, "rpm", 0) or 0) > 0 or int(getattr(key, "tpm", 0) or 0) > 0:
            return True
    try:
        teams = getattr(store, "list_teams", None)
        if callable(teams):
            for team in teams():
                for window in getattr(team, "budget_windows", ()) or ():
                    if int(getattr(window, "max_requests", 0) or 0) > 0:
                        return True
    except Exception:
        pass
    return False


def _unbounded_rpd_names(settings: Settings) -> list[str]:
    """Keys and teams that can hold rpm all day because rpd is unset (#732)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return []
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return []
    names: list[str] = []
    for key in store.list():
        if int(getattr(key, "rpm", 0) or 0) > 0 and int(getattr(key, "rpd", 0) or 0) == 0:
            names.append(f"key {key.name}")
    try:
        teams = store.list_teams() if hasattr(store, "list_teams") else []
    except Exception:
        teams = []
    for team in teams:
        if int(getattr(team, "rpm", 0) or 0) > 0 and int(getattr(team, "rpd", 0) or 0) == 0:
            names.append(f"team {team.name}")
    return names


def _check_unbounded_rpd(settings: Settings) -> CheckResult:
    """Warn when rpm is set and the UTC-day request cap is unlimited."""
    names = _unbounded_rpd_names(settings)
    if not names:
        return CheckResult(
            name="rpd",
            ok=True,
            detail="no key or team has rpm with rpd unlimited",
            optional=True,
        )
    shown = ", ".join(names[:8])
    extra = f" (+{len(names) - 8} more)" if len(names) > 8 else ""
    return CheckResult(
        name="rpd",
        ok=False,
        detail=f"rpm set and rpd unlimited (0) on {shown}{extra}",
        optional=True,
    )


def _user_rpd_key_names(settings: Settings) -> list[str]:
    """Keys with per-end-user RPD set (does not replace key/team rpd) (#1911)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return []
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return []
    names: list[str] = []
    for key in store.list():
        if int(getattr(key, "user_rpd", 0) or 0) > 0:
            names.append(f"{key.name}={int(key.user_rpd)}")
    return names


def _check_user_rpd(settings: Settings) -> CheckResult:
    """Surface keys that fence attributed end-users with user_rpd (#1911)."""
    names = _user_rpd_key_names(settings)
    if not names:
        return CheckResult(
            name="user_rpd",
            ok=True,
            detail="no keys set end-user RPD (user_rpd)",
            optional=True,
        )
    shown = ", ".join(names[:8])
    extra = f" (+{len(names) - 8} more)" if len(names) > 8 else ""
    return CheckResult(
        name="user_rpd",
        ok=True,
        detail=f"end-user RPD set on {shown}{extra}",
        optional=True,
    )


def _tpd_names(settings: Settings) -> list[str]:
    """Keys/teams with TPD set; ops need the debit-estimator honesty tip (#2056)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return []
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return []
    names: list[str] = []
    for key in store.list():
        tpd = int(getattr(key, "tpd", 0) or 0)
        user_tpd = int(getattr(key, "user_tpd", 0) or 0)
        if tpd > 0:
            names.append(f"key {key.name} tpd={tpd}")
        if user_tpd > 0:
            names.append(f"key {key.name} user_tpd={user_tpd}")
    try:
        teams = store.list_teams() if hasattr(store, "list_teams") else []
    except Exception:
        teams = []
    for team in teams:
        tpd = int(getattr(team, "tpd", 0) or 0)
        if tpd > 0:
            names.append(f"team {team.name} tpd={tpd}")
    return names


def _check_tpd(settings: Settings) -> CheckResult:
    """Tip when TPD is set: debits estimated request tokens; zero-token never debits."""
    names = _tpd_names(settings)
    if not names:
        return CheckResult(
            name="tpd",
            ok=True,
            detail="no key or team sets tokens-per-day (tpd)",
            optional=True,
        )
    shown = ", ".join(names[:8])
    extra = f" (+{len(names) - 8} more)" if len(names) > 8 else ""
    return CheckResult(
        name="tpd",
        ok=True,
        detail=(
            f"tpd set on {shown}{extra}; debits estimated request tokens at admission "
            "(same estimator as TPM). GET/HEAD and other zero-token requests never debit"
        ),
        optional=True,
    )


def _has_usd_budget_windows(settings: Settings) -> bool:
    """True when any key/team budget window carries a USD cap (#637)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return False
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return False
    for key in store.list():
        for window in key.budget_windows:
            if float(getattr(window, "max_usd", 0) or 0) > 0:
                return True
    try:
        teams = getattr(store, "list_teams", None)
        if callable(teams):
            for team in teams():
                for window in getattr(team, "budget_windows", ()) or ():
                    if float(getattr(window, "max_usd", 0) or 0) > 0:
                        return True
    except Exception:
        pass
    return False


def _check_soft_budget_ratio(settings: Settings) -> CheckResult:
    """Warn when soft_budget_ratio=0 disables soft bands while hard caps remain (#530)."""
    ratio = float(getattr(settings.frontier, "soft_budget_ratio", 0.8) or 0.0)
    rl = settings.rate_limit
    rate_caps = (
        int(getattr(rl, "rpm", 0) or 0) > 0
        or int(getattr(rl, "tpm", 0) or 0) > 0
        or int(getattr(rl, "model_rpm", 0) or 0) > 0
        or int(getattr(rl, "model_tpm", 0) or 0) > 0
    )
    quota_caps = _has_request_quota_windows(settings)
    usd_caps = _has_usd_budget_windows(settings)
    if ratio > 0:
        return CheckResult(
            name="soft_budget_ratio",
            ok=True,
            detail=f"frontier.soft_budget_ratio={ratio}",
            optional=True,
        )
    if not rate_caps and not quota_caps and not usd_caps:
        return CheckResult(
            name="soft_budget_ratio",
            ok=True,
            detail="soft_budget_ratio=0 and no request-quota/RPM/USD caps configured",
            optional=True,
        )
    reasons: list[str] = []
    if rate_caps:
        reasons.append("rate_limit rpm/tpm")
    if quota_caps:
        reasons.append("request-quota or per-key rpm/tpm")
    if usd_caps:
        reasons.append("USD budget windows")
    return CheckResult(
        name="soft_budget_ratio",
        ok=False,
        detail=(
            f"frontier.soft_budget_ratio=0 with {' + '.join(reasons)} — soft "
            "402/429 warnings are disabled while hard caps remain; set "
            "soft_budget_ratio (e.g. 0.8) so agents can back off before cliffs"
        ),
        optional=True,
    )


def _check_app_groups(settings: Settings) -> CheckResult | None:
    """Tip when any app group has members but zero or invalid budget config (#2530)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return None
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
        groups = store.list_app_groups() if hasattr(store, "list_app_groups") else []
    except Exception:
        return None
    if not groups:
        return None
    unbounded = [
        g.app_group_id
        for g in groups
        if getattr(g, "has_members", False) and not getattr(g, "has_valid_budget", False)
    ]
    if unbounded:
        joined = ", ".join(unbounded)
        return CheckResult(
            name="app_groups",
            ok=False,
            detail=(
                f"app group(s) with members but zero/invalid budget config: {joined} — "
                "set a positive max_budget or max_requests via "
                "`daari app-groups update <id> --max-budget <usd>` or PATCH /v1/daari/app-groups/<id>"
            ),
            optional=True,
        )
    return CheckResult(
        name="app_groups",
        ok=True,
        detail=f"{len(groups)} app group(s) configured with valid budgets",
        optional=True,
    )


def _check_budget_reserve_in_flight(settings: Settings) -> CheckResult:
    """Tip when reserve_in_flight is on but no USD budget windows exist (#2290)."""
    budgets = getattr(settings, "budgets", None)
    enabled = bool(getattr(budgets, "reserve_in_flight", False))
    if not enabled:
        return CheckResult(
            name="budget_reserve_in_flight",
            ok=True,
            detail="budgets.reserve_in_flight=false",
            optional=True,
        )
    if _has_usd_budget_windows(settings):
        return CheckResult(
            name="budget_reserve_in_flight",
            ok=True,
            detail="budgets.reserve_in_flight with USD budget windows configured",
            optional=True,
        )
    return CheckResult(
        name="budget_reserve_in_flight",
        ok=False,
        detail=(
            "budgets.reserve_in_flight=true but no key/team USD budget windows "
            "are configured — reservation is a no-op (settled-only behavior); "
            "set a max_usd window on a virtual key or team, or turn the flag off"
        ),
        optional=True,
    )


def _check_zero_retention(settings: Settings) -> CheckResult:
    """Count keys and teams with metadata.zero_retention (#2347)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return CheckResult(
            name="zero_retention",
            ok=True,
            detail="virtual keys disabled (no zero_retention tenants)",
            optional=True,
        )
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception as exc:
        return CheckResult(
            name="zero_retention",
            ok=True,
            detail=f"virtual-key store unread ({exc})",
            optional=True,
        )
    keys = 0
    teams = 0
    try:
        for key in store.list():
            if getattr(key, "zero_retention", False):
                keys += 1
    except Exception:
        keys = 0
    try:
        team_rows = store.list_teams() if hasattr(store, "list_teams") else []
    except Exception:
        team_rows = []
    for team in team_rows:
        if getattr(team, "zero_retention", False):
            teams += 1
    return CheckResult(
        name="zero_retention",
        ok=True,
        detail=f"zero_retention keys={keys} teams={teams}",
        optional=True,
    )


def _check_model_lifecycle(settings: Settings) -> CheckResult:
    """Error on configured retired models; tip on deprecated (#1549)."""
    from daari.router.capabilities import anthropic_lifecycle_fields

    configured: list[tuple[str, str]] = []
    models = settings.models
    for label, name in (
        ("models.l3", models.l3),
        ("models.l4", models.l4),
        ("models.l5", models.l5),
    ):
        text = (name or "").strip()
        if text:
            configured.append((label, text))
    frontier = settings.frontier
    # Always surface the configured frontier default (even when disabled) so
    # stock gpt-4o* leftovers are flagged against shipped lifecycle (#1653).
    text = (getattr(frontier, "model", "") or "").strip()
    if text:
        configured.append(("frontier.model", text))
    for index, provider in enumerate(list(getattr(frontier, "providers", None) or [])):
        pmodel = (getattr(provider, "model", "") or "").strip()
        if pmodel:
            pid = (getattr(provider, "id", "") or "").strip() or str(index)
            configured.append((f"frontier.providers[{pid}].model", pmodel))
    pool = getattr(settings.routing, "local_pool", None)
    backends = list(getattr(pool, "backends", None) or []) if pool is not None else []
    for index, backend in enumerate(backends):
        text = (getattr(backend, "model", "") or "").strip()
        if text:
            bid = (getattr(backend, "id", "") or "").strip() or str(index)
            configured.append((f"routing.local_pool.backends[{bid}].model", text))
    tts_model = (getattr(getattr(settings, "tts", None), "model", "") or "").strip()
    if tts_model:
        configured.append(("tts.model", tts_model))
    asr_model = (getattr(getattr(settings, "asr", None), "model", "") or "").strip()
    if asr_model:
        configured.append(("asr.model", asr_model))

    retired: list[str] = []
    deprecated: list[str] = []
    seen: set[str] = set()
    for label, name in configured:
        key = f"{label}:{name}"
        if key in seen:
            continue
        seen.add(key)
        fields = anthropic_lifecycle_fields(name, settings)
        stage = str(fields.get("lifecycle") or "active").lower()
        retires = fields.get("retires_at")
        migrate = str(fields.get("migrate_to") or "").strip()
        successor = str(fields.get("successor_model") or "").strip()
        if stage == "retired":
            notes = [f"migrate_to={migrate}"] if migrate else []
            if successor:
                notes.append(f"successor: {successor}")
            suffix = f" ({'; '.join(notes)})" if notes else ""
            retired.append(f"{label}={name}{suffix}")
        elif stage == "deprecated":
            notes = [f"shutdown {retires}"] if retires else []
            if migrate:
                notes.append(f"migrate_to={migrate}")
            if successor:
                notes.append(f"successor: {successor}")
            suffix = f" ({'; '.join(notes)})" if notes else ""
            deprecated.append(f"{label}={name}{suffix}")

    if retired:
        return CheckResult(
            name="model_lifecycle",
            ok=False,
            detail=(
                "configured models marked lifecycle=retired: "
                + ", ".join(retired[:8])
                + (f" (+{len(retired) - 8} more)" if len(retired) > 8 else "")
                + " — rotate tier/frontier/pool models or clear models.lifecycle"
            ),
            optional=False,
        )
    if deprecated:
        return CheckResult(
            name="model_lifecycle",
            ok=False,
            detail=(
                "configured models marked lifecycle=deprecated: "
                + ", ".join(deprecated[:8])
                + (f" (+{len(deprecated) - 8} more)" if len(deprecated) > 8 else "")
                + " — plan a cutover before retires_at / shutdown_date"
            ),
            optional=True,
        )
    return CheckResult(
        name="model_lifecycle",
        ok=True,
        detail="configured tier/frontier/pool models are active",
        optional=True,
    )


def _check_zdr_retention_required(settings: Settings) -> CheckResult | None:
    """Tip when a zdr:true L6 slot's model requires Anthropic 30-day retention (#2284)."""
    from daari.gateway.provider_prefs import configured_frontier_slots
    from daari.pricing import matching_model_key
    from daari.router.capabilities import is_retention_required_model

    authorized = tuple(
        str(item).strip()
        for item in (getattr(settings.models, "retention_authorized", None) or [])
        if str(item).strip()
    )
    hits: list[str] = []
    for slot in configured_frontier_slots(settings):
        if not bool(getattr(slot, "zdr", False)):
            continue
        model = (getattr(slot, "model", "") or "").strip()
        if not model or not is_retention_required_model(model):
            continue
        if authorized and matching_model_key(model, authorized) is not None:
            continue
        sid = (getattr(slot, "id", "") or "").strip() or "frontier"
        hits.append(f"{sid}:{model}")
    if not hits:
        return None
    named = ", ".join(hits)
    return CheckResult(
        name="zdr_retention_required",
        ok=False,
        optional=True,
        detail=(
            f"L6 slot(s) declare zdr but model requires Anthropic 30-day retention "
            f"({named}); provider.zdr requests will 400 unless listed in "
            "models.retention_authorized"
        ),
    )


def _check_retention_authorized_efs(settings: Settings) -> CheckResult | None:
    """Warn when retention_authorized is set without Anthropic EFS honesty (#2440)."""
    authorized = [
        str(item).strip()
        for item in (getattr(settings.models, "retention_authorized", None) or [])
        if str(item).strip()
    ]
    if not authorized:
        return None
    return CheckResult(
        name="retention_authorized_efs",
        ok=False,
        optional=True,
        detail=(
            "models.retention_authorized is non-empty — claiming provider.zdr for "
            "retention-required Fable/Mythos is honest only with Anthropic "
            "Enterprise Frontier Safeguards (EFS) and customer-owned Sealed Safety "
            "Data storage on the Anthropic workspace; watch "
            "external_storage.failed / external_storage.recovered. Without EFS, "
            "ZDR claims are dishonest"
        ),
    )


def _healthcare_pin_hits(settings: Settings) -> list[str]:
    """Operator-configured healthcare ids (frontier pins + VK allowlists)."""
    from daari.gateway.provider_prefs import configured_frontier_slots
    from daari.router.capabilities import is_healthcare_model

    hits: list[str] = []
    for slot in configured_frontier_slots(settings):
        model = (getattr(slot, "model", "") or "").strip()
        if model and is_healthcare_model(model):
            sid = (getattr(slot, "id", "") or "").strip() or "frontier"
            hits.append(f"{sid}:{model}")

    vk = getattr(getattr(settings, "server", None), "virtual_keys", None)
    if vk is not None and bool(getattr(vk, "enabled", False)):
        try:
            from daari.auth.virtual_keys import VirtualKeyStore

            store = VirtualKeyStore(settings.virtual_keys_path)
            for key in store.list():
                if bool(getattr(key, "revoked", False)):
                    continue
                for pattern in list(getattr(key, "allowed_models", None) or []):
                    text = str(pattern or "").strip()
                    if not text:
                        continue
                    # Exact / prefix healthcare ids; strip a trailing glob.
                    probe = text[:-1] if text.endswith("*") else text
                    if is_healthcare_model(probe):
                        kid = getattr(key, "key_id", "") or getattr(key, "name", "vk")
                        hits.append(f"vk:{kid}:{text}")
        except Exception:
            pass
    return hits


def _check_healthcare_phi_baa(settings: Settings) -> CheckResult | None:
    """Warn when a healthcare model pin is configured without BAA honesty (#2454).

    Builtin pricing catalog rows alone do not tip — only operator-enabled
    frontier pins / VK allowlists that select a healthcare id.
    """
    hits = _healthcare_pin_hits(settings)
    if not hits:
        return None
    named = ", ".join(dict.fromkeys(hits))
    return CheckResult(
        name="healthcare_phi_baa",
        ok=False,
        optional=True,
        detail=(
            f"healthcare model pin(s) configured ({named}): OpenAI healthcare "
            "model ids do not authorize PHI — an applicable BAA and account/tool "
            "setup are required before processing protected health information; "
            "the dedicated medical search index applies only when web search "
            "(web_search) is enabled on Responses"
        ),
    )


def _check_provider_floor(settings: Settings) -> CheckResult | None:
    """Tip when an OpenRouter marketplace slot has no operator data-policy floor (#2418)."""
    from daari.gateway.provider_prefs import configured_frontier_slots, is_openrouter_base

    missing: list[str] = []
    for slot in configured_frontier_slots(settings):
        base = str(getattr(slot, "base_url", "") or "")
        sid = (getattr(slot, "id", "") or "").strip() or "frontier"
        if not (sid.lower() == "openrouter" or is_openrouter_base(base)):
            continue
        floor = getattr(slot, "provider_floor", None)
        if floor is not None and getattr(floor, "is_set", lambda: False)():
            continue
        missing.append(sid)
    if not missing:
        return None
    named = ", ".join(missing)
    return CheckResult(
        name="provider_floor",
        ok=False,
        optional=True,
        detail=(
            f"OpenRouter slot(s) have no provider_floor ({named}) — marketplace "
            "default data policy applies; set frontier.providers[].provider_floor "
            "(zdr / data_collection / only / ignore) to enforce an operator floor"
        ),
    )


def _check_zdr_safety_retention_openai(settings: Settings) -> CheckResult | None:
    """Backward-compatible alias for OpenAI-only tip (#2540); prefer dials check (#2553)."""
    return _check_zdr_safety_retention_dials(settings)


def _check_zdr_safety_retention_dials(settings: Settings) -> CheckResult | None:
    """Tip when a slot enforces provider_floor.zdr and any Safety Retention dial is unset (#2540, #2553)."""
    from daari.gateway.provider_prefs import configured_frontier_slots

    frontier = getattr(settings, "frontier", None)
    dial_attrs = (
        "allow_safety_retention_openai",
        "allow_safety_retention_google",
        "allow_safety_retention_other",
    )
    global_set = {
        attr: getattr(frontier, attr, None) if frontier is not None else None
        for attr in dial_attrs
    }
    if all(val is not None for val in global_set.values()):
        return None
    unset_slots: list[str] = []
    unset_dials: set[str] = set()
    for slot in configured_frontier_slots(settings):
        floor = getattr(slot, "provider_floor", None)
        if floor is None or getattr(floor, "zdr", None) is not True:
            continue
        missing = [
            attr
            for attr in dial_attrs
            if global_set[attr] is None and getattr(floor, attr, None) is None
        ]
        if not missing:
            continue
        sid = (getattr(slot, "id", "") or "").strip() or "frontier"
        unset_slots.append(sid)
        unset_dials.update(missing)
    if not unset_slots:
        return None
    named = ", ".join(unset_slots)
    dials = ", ".join(sorted(unset_dials))
    return CheckResult(
        name="zdr_safety_retention_dials",
        ok=False,
        optional=True,
        detail=(
            f"L6 slot(s) enforce provider_floor.zdr with Safety Retention dial(s) "
            f"unset ({named}: {dials}) — Safety Retention endpoints remain eligible by "
            "default; set frontier.allow_safety_retention_openai / "
            "allow_safety_retention_google / allow_safety_retention_other or the "
            "matching provider_floor dials (false for full-ZDR only, true to acknowledge)"
        ),
    )


def _check_frontier_egress_hosts(
    settings: Settings,
    *,
    resolver: Any | None = None,
) -> CheckResult | None:
    """Tip when frontier base URLs target unallowlisted private hosts or custom allowlist is set (#2529)."""
    from daari.gateway.provider_prefs import configured_frontier_slots
    from daari.security.egress_url import (
        EgressUrlBlocked,
        resolve_trusted_custom_hosts,
        validate_egress_url,
    )

    frontier = getattr(settings, "frontier", None)
    if frontier is None or not getattr(frontier, "enabled", False):
        return None
    trusted = resolve_trusted_custom_hosts(getattr(frontier, "trusted_custom_hosts", None))
    blocked: list[str] = []
    for slot in configured_frontier_slots(settings):
        base = str(getattr(slot, "base_url", "") or "").strip()
        if not base:
            continue
        try:
            validate_egress_url(
                base,
                trusted_custom_hosts=trusted,
                resolver=resolver,
            )
        except EgressUrlBlocked:
            sid = (getattr(slot, "id", "") or "").strip() or "frontier"
            blocked.append(f"{sid} ({base})")
    if blocked:
        named = ", ".join(blocked)
        return CheckResult(
            name="frontier_trusted_custom_hosts",
            ok=False,
            optional=True,
            detail=(
                f"Frontier base URL(s) target private/untrusted host(s): {named}; "
                "add exact hostnames (or host:port) to frontier.trusted_custom_hosts (or "
                "TRUSTED_CUSTOM_HOSTS) to allow private/VPC endpoints"
            ),
        )
    if trusted:
        return CheckResult(
            name="frontier_trusted_custom_hosts",
            ok=True,
            optional=True,
            detail=(
                "frontier.trusted_custom_hosts allowlist active for: "
                + ", ".join(trusted)
            ),
        )
    return None


def _flex_pin_models(models: list[str], settings: Settings) -> list[str]:
    from daari.pricing import model_supports_flex

    return [
        model
        for model in models
        if model and not model_supports_flex(model, settings=settings)
    ]


def _check_flex_service_tier(settings: Settings) -> CheckResult | None:
    """Tip when config pins service_tier=flex on a model that is not flex-capable."""
    hits: list[str] = []
    frontier = getattr(settings, "frontier", None)
    if frontier is not None:
        pin = str(getattr(frontier, "service_tier", None) or "").strip().lower()
        model = str(getattr(frontier, "model", None) or "").strip()
        if pin == "flex" and _flex_pin_models([model], settings):
            hits.append(f"frontier.model={model}")
        for provider in getattr(frontier, "providers", None) or []:
            provider_pin = str(getattr(provider, "service_tier", None) or "").strip().lower()
            provider_model = str(getattr(provider, "model", None) or "").strip()
            if provider_pin == "flex" and _flex_pin_models([provider_model], settings):
                hits.append(provider_model)
    routing = getattr(settings, "routing", None)
    if routing is not None:
        pins = getattr(routing, "virtual_model_service_tier", None) or {}
        catalog = getattr(routing, "virtual_models", None) or {}
        for name, tier in pins.items():
            if str(tier or "").strip().lower() != "flex":
                continue
            candidates = [str(item) for item in (catalog.get(name) or [])]
            blocked = _flex_pin_models(candidates, settings)
            if not candidates:
                hits.append(str(name))
            else:
                hits.extend(blocked)
    virtual_keys = getattr(getattr(settings, "server", None), "virtual_keys", None)
    if virtual_keys is not None and getattr(virtual_keys, "enabled", False):
        try:
            path = settings.virtual_keys_path
        except Exception:
            path = None
        if path is not None and path.is_file():
            try:
                from daari.auth.virtual_keys import VirtualKeyStore

                store = VirtualKeyStore(path)
                fallback = str(getattr(frontier, "model", None) or "").strip()
                for key in store.list():
                    if getattr(key, "revoked", False):
                        continue
                    meta = getattr(key, "metadata", None) or {}
                    if str(meta.get("service_tier") or "").strip().lower() != "flex":
                        continue
                    if meta.get("model"):
                        models = [str(meta["model"])]
                    elif meta.get("default_model"):
                        models = [str(meta["default_model"])]
                    else:
                        allowed = list(getattr(key, "allowed_models", None) or [])
                        models = [str(item) for item in allowed] or ([fallback] if fallback else [])
                    blocked = _flex_pin_models(models, settings)
                    if blocked:
                        hits.append(key.name)
                        hits.extend(blocked)
            except Exception:
                pass
    if not hits:
        return None
    return CheckResult(
        name="flex_service_tier",
        ok=False,
        detail="; ".join(hits),
        optional=True,
    )


def _check_anthropic_speed_lifecycle(settings: Settings) -> CheckResult:
    """Tip when config or recent spend still uses a sunset Anthropic speed (#2053)."""
    from daari.pricing import (
        _parse_lifecycle_day,
        _speed_lifecycle_today,
        merged_anthropic_speed_lifecycle,
    )

    table = merged_anthropic_speed_lifecycle(settings)
    today = _speed_lifecycle_today(settings, None)
    hits: list[str] = []
    configured: list[tuple[str, str]] = []
    models = settings.models
    for label, name in (
        ("models.l3", models.l3),
        ("models.l4", models.l4),
        ("models.l5", models.l5),
    ):
        text = (name or "").strip()
        if text:
            configured.append((label, text))
    frontier = settings.frontier
    text = (getattr(frontier, "model", "") or "").strip()
    if text:
        configured.append(("frontier.model", text))
    for index, provider in enumerate(list(getattr(frontier, "providers", None) or [])):
        pmodel = (getattr(provider, "model", "") or "").strip()
        if pmodel:
            pid = (getattr(provider, "id", "") or "").strip() or str(index)
            configured.append((f"frontier.providers[{pid}].model", pmodel))
    pool = getattr(settings.routing, "local_pool", None)
    backends = list(getattr(pool, "backends", None) or []) if pool is not None else []
    for index, backend in enumerate(backends):
        text = (getattr(backend, "model", "") or "").strip()
        if text:
            bid = (getattr(backend, "id", "") or "").strip() or str(index)
            configured.append((f"routing.local_pool.backends[{bid}].model", text))

    from daari.pricing import matching_model_key

    for label, name in configured:
        matched = matching_model_key(name, table.keys())
        if matched is None:
            continue
        entry = table[matched]
        removed = _parse_lifecycle_day(entry.get("removed_at"))
        migrate = str(entry.get("migrate_to") or "").strip() or "claude-opus-5-5"
        removed_label = removed.isoformat() if removed else "unknown"
        stage = "removed" if removed is not None and today >= removed else "deprecated"
        hits.append(
            f"{label}={name} speed={entry.get('speed')} ({stage}; "
            f"removed_at={removed_label}; migrate_to={migrate})"
        )

    spend = getattr(getattr(settings, "usage", None), "spend", None)
    if spend is not None and bool(getattr(spend, "enabled", False)):
        try:
            from daari.observability.spend import spend_ledger_from_settings

            ledger = spend_ledger_from_settings(settings)
            for row in ledger.iter_rows(since="2000-01-01T00:00:00+00:00", usage_speed="fast"):
                model = str(row.get("model") or "")
                matched = matching_model_key(model, table.keys()) if model else None
                if matched is None:
                    continue
                entry = table[matched]
                removed = _parse_lifecycle_day(entry.get("removed_at"))
                migrate = str(entry.get("migrate_to") or "").strip() or "claude-opus-5-5"
                removed_label = removed.isoformat() if removed else "unknown"
                hits.append(
                    f"recent spend model={model} usage_speed=fast "
                    f"(removed_at={removed_label}; migrate_to={migrate})"
                )
                break
        except Exception:
            pass

    if hits:
        return CheckResult(
            name="anthropic_speed_lifecycle",
            ok=False,
            detail=(
                "Anthropic speed lifecycle pressure: "
                + "; ".join(hits[:6])
                + (f" (+{len(hits) - 6} more)" if len(hits) > 6 else "")
                + " — migrate off speed=fast on sunset ids or set "
                "models.degrade_deprecated_speed after removal"
            ),
            optional=True,
        )
    return CheckResult(
        name="anthropic_speed_lifecycle",
        ok=True,
        detail="no Anthropic speed-lifecycle pressure on configured models or spend",
        optional=True,
    )


def _check_key_expiry(settings: Settings, *, now: datetime | None = None) -> CheckResult:
    """Warn on keys expiring soon; count expired-but-not-revoked (#1546)."""
    from daari.auth.virtual_keys import key_expiry_bucket

    warn_days = int(getattr(settings.alerts, "key_expiry_warn_days", 14) or 0)
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return CheckResult(
            name="key_expiry",
            ok=True,
            detail="virtual keys disabled",
            optional=True,
        )
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception as exc:
        return CheckResult(
            name="key_expiry",
            ok=True,
            detail=f"virtual-key store unread ({exc})",
            optional=True,
        )
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    expiring: list[str] = []
    expired = 0
    for key in store.list():
        bucket = key_expiry_bucket(key, now=moment, warn_days=warn_days)
        if bucket == "expired":
            expired += 1
        elif bucket == "expiring_soon":
            expiring.append(key.name)
    if not expiring and expired == 0:
        return CheckResult(
            name="key_expiry",
            ok=True,
            detail=(
                f"no keys expiring within {warn_days}d; expired=0 "
                f"(alerts.key_expiry_warn_days={warn_days})"
            ),
            optional=True,
        )
    shown = ", ".join(expiring[:8])
    extra = f" (+{len(expiring) - 8} more)" if len(expiring) > 8 else ""
    parts: list[str] = []
    if expiring:
        parts.append(f"expiring within {warn_days}d: {shown}{extra}")
    parts.append(f"expired={expired}")
    return CheckResult(
        name="key_expiry",
        ok=False,
        detail="; ".join(parts),
        optional=True,
    )


def _check_anthropic_enforcement(settings: Settings) -> CheckResult:
    """Tip when a mapped Anthropic user profile is restricted or banned (#1866)."""
    from daari.enterprise.enforcement_sync import ENFORCED_STATUSES, store_from_settings

    store = store_from_settings(settings)
    rows = [
        row
        for row in store.load()
        if str(row.get("enforcement_status") or "").lower() in ENFORCED_STATUSES
    ]
    if not rows:
        return CheckResult(
            name="anthropic_enforcement",
            ok=True,
            detail="no restricted/banned Anthropic user profiles in local sync state",
            optional=True,
        )
    bits = [
        f"{row.get('profile_id')}={row.get('enforcement_status')}"
        + (f" end_users={','.join(row.get('end_users') or [])}" if row.get("end_users") else "")
        for row in rows[:8]
    ]
    extra = f" (+{len(rows) - 8} more)" if len(rows) > 8 else ""
    return CheckResult(
        name="anthropic_enforcement",
        ok=False,
        detail=(
            f"{len(rows)} Anthropic profile(s) restricted/banned: "
            + "; ".join(bits)
            + extra
            + " (run `daari anthropic enforcement-sync`)"
        ),
        optional=True,
    )


_VK_EMPTY_ALLOWLIST_SHOW = 8


def _check_vk_empty_allowlist(settings: Settings) -> CheckResult:
    """Tip when an active VK allowlist matches zero catalog cards (#1582).

    Unrestricted keys (both ``allowed_models`` and ``model_groups`` unset) and
    the master path are ignored. Empty explicit lists are ignored — only
    non-empty patterns/groups that intersect zero effective-catalog cards tip.
    """
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return CheckResult(
            name="vk_empty_allowlist",
            ok=True,
            detail="virtual keys disabled",
            optional=True,
        )
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
    except Exception as exc:
        return CheckResult(
            name="vk_empty_allowlist",
            ok=True,
            detail=f"virtual-key store unread ({exc})",
            optional=True,
        )

    from daari.auth.model_access import effective_patterns, model_permitted
    from daari.router.capabilities import openai_models_payload

    catalog = getattr(settings, "model_groups", None) or {}
    card_ids = [
        str(card.get("id") or "")
        for card in (openai_models_payload(settings).get("data") or [])
        if card.get("id")
    ]
    bad: list[str] = []
    for key in store.list():
        if key.status() != "active":
            continue
        models = key.allowed_models
        groups = key.model_groups
        if models is None and groups is None:
            continue
        if not models and not groups:
            continue
        patterns = effective_patterns(models, groups, catalog)
        if patterns is None:
            continue
        if any(model_permitted(mid, key_patterns=patterns, team_patterns=None) for mid in card_ids):
            continue
        parts: list[str] = []
        if models:
            parts.append("models=" + ",".join(models[:4]))
        if groups:
            parts.append("groups=" + ",".join(groups[:4]))
        bad.append(f"{key.key_id}[{';'.join(parts)}]")

    if not bad:
        return CheckResult(
            name="vk_empty_allowlist",
            ok=True,
            detail="no empty allowlist∩catalog for active virtual keys",
            optional=True,
        )
    shown = ", ".join(bad[:_VK_EMPTY_ALLOWLIST_SHOW])
    extra = (
        f" (+{len(bad) - _VK_EMPTY_ALLOWLIST_SHOW} more)"
        if len(bad) > _VK_EMPTY_ALLOWLIST_SHOW
        else ""
    )
    return CheckResult(
        name="vk_empty_allowlist",
        ok=False,
        detail=(
            "active virtual keys with allowed_models/model_groups matching "
            f"zero catalog cards: {shown}{extra}"
        ),
        optional=True,
    )


def _check_key_lockout(settings: Settings) -> CheckResult:
    """Tip when prefix lockout is off; list Redis-locked prefixes when reachable (#1704)."""
    block = getattr(settings.auth, "key_lockout", None)
    enabled = (
        bool(getattr(block, "enabled", True)) and int(getattr(block, "max_failures", 0) or 0) > 0
    )
    if not enabled:
        return CheckResult(
            name="key_lockout",
            ok=False,
            detail=(
                "auth.key_lockout is disabled — invalid-auth storms are not locked per key prefix"
            ),
            optional=True,
        )
    cache = settings.cache
    if getattr(cache, "backend", "disk") != "redis":
        return CheckResult(
            name="key_lockout",
            ok=True,
            detail="key-prefix lockout enabled (in-process)",
            optional=True,
        )
    redis_url = str(getattr(cache, "redis_url", "") or "").strip()
    if not redis_url:
        return CheckResult(
            name="key_lockout",
            ok=True,
            detail="key-prefix lockout enabled; cache.redis_url empty",
            optional=True,
        )
    try:
        from daari.auth.key_lockout import KeyLockout
        from daari.cache.redis_client import connect_redis

        timeout = float(getattr(cache, "redis_timeout_seconds", 2.0) or 2.0)
        client = connect_redis(redis_url, timeout_seconds=timeout)
        client.ping()
        prefixes = KeyLockout(redis=client).locked_prefixes()
    except Exception as exc:
        return CheckResult(
            name="key_lockout",
            ok=True,
            detail=(
                f"key-prefix lockout enabled; Redis locked prefixes not listed "
                f"({type(exc).__name__})"
            ),
            optional=True,
        )
    if prefixes:
        shown = ", ".join(prefixes[:20])
        extra = f" (+{len(prefixes) - 20} more)" if len(prefixes) > 20 else ""
        return CheckResult(
            name="key_lockout",
            ok=False,
            detail=f"locked prefixes: {shown}{extra}",
            optional=True,
        )
    return CheckResult(
        name="key_lockout",
        ok=True,
        detail="key-prefix lockout enabled; no locked prefixes in Redis",
        optional=True,
    )


def _check_budget_webhook_secret(settings: Settings) -> CheckResult:
    """Warn when a budget webhook URL is set without a signing secret (#496)."""
    url = (settings.alerts.budget_webhook_url or "").strip()
    secret = (settings.alerts.budget_webhook_secret or "").strip()
    if url and not secret:
        return CheckResult(
            name="budget_webhook_secret",
            ok=False,
            detail=(
                "alerts.budget_webhook_url is set but alerts.budget_webhook_secret "
                "is empty — receivers cannot verify origin; set a secret "
                "(secret:// ok) or clear the URL"
            ),
            optional=True,
        )
    if url:
        detail = "budget webhook URL + secret configured"
    else:
        detail = "budget webhook disabled (empty URL)"
    return CheckResult(name="budget_webhook_secret", ok=True, detail=detail, optional=True)


def _check_performance_webhook_secret(settings: Settings) -> CheckResult:
    """Warn when a performance-spike webhook URL is set without a signing secret (#2360)."""
    url = (settings.alerts.performance_webhook_url or "").strip()
    secret = (settings.alerts.performance_webhook_secret or "").strip()
    if not settings.alerts.performance_enabled:
        return CheckResult(
            name="performance_webhook_secret",
            ok=True,
            detail="performance alerts disabled",
            optional=True,
        )
    if url and not secret:
        return CheckResult(
            name="performance_webhook_secret",
            ok=False,
            optional=True,
            detail=(
                "alerts.performance_webhook_url is set but "
                "alerts.performance_webhook_secret is empty — receivers cannot "
                "verify X-Daari-Signature"
            ),
        )
    if url:
        detail = "performance webhook URL + secret configured"
    else:
        detail = "performance alerts on; webhook disabled (empty URL)"
    return CheckResult(
        name="performance_webhook_secret", ok=True, detail=detail, optional=True
    )


def _check_key_expiry_webhook_secret(settings: Settings) -> CheckResult:
    """Warn when a key_expiry webhook URL is set without a signing secret (#1563)."""
    url = (settings.alerts.key_expiry_webhook_url or "").strip()
    secret = (settings.alerts.key_expiry_webhook_secret or "").strip()
    if url and not secret:
        return CheckResult(
            name="key_expiry_webhook_secret",
            ok=False,
            detail=(
                "alerts.key_expiry_webhook_url is set but "
                "alerts.key_expiry_webhook_secret is empty — receivers cannot "
                "verify origin; set a secret (secret:// ok) or clear the URL"
            ),
            optional=True,
        )
    if url:
        detail = "key_expiry webhook URL + secret configured"
    else:
        detail = "key_expiry webhook disabled (empty URL)"
    return CheckResult(name="key_expiry_webhook_secret", ok=True, detail=detail, optional=True)


def _check_responses_completion_webhook_secret(settings: Settings) -> CheckResult:
    """Warn when Responses completion webhook URL lacks a signing secret (#1934)."""
    url = (settings.alerts.responses_completion_webhook_url or "").strip()
    secret = (settings.alerts.responses_completion_webhook_secret or "").strip()
    if url and not secret:
        return CheckResult(
            name="responses_completion_webhook_secret",
            ok=False,
            detail=(
                "alerts.responses_completion_webhook_url is set but "
                "alerts.responses_completion_webhook_secret is empty — receivers "
                "cannot verify origin; set a secret (secret:// ok) or clear the URL"
            ),
            optional=True,
        )
    if url:
        detail = "responses completion webhook URL + secret configured"
    else:
        detail = "responses completion webhook disabled (empty URL)"
    return CheckResult(
        name="responses_completion_webhook_secret",
        ok=True,
        detail=detail,
        optional=True,
    )


def _check_batches_completion_webhook_secret(settings: Settings) -> CheckResult:
    """Warn when batches completion webhook URL lacks a signing secret (#2077)."""
    url = (settings.alerts.batches_completion_webhook_url or "").strip()
    secret = (settings.alerts.batches_completion_webhook_secret or "").strip()
    if url and not secret:
        return CheckResult(
            name="batches_completion_webhook_secret",
            ok=False,
            detail=(
                "alerts.batches_completion_webhook_url is set but "
                "alerts.batches_completion_webhook_secret is empty — receivers "
                "cannot verify origin; set a secret (secret:// ok) or clear the URL"
            ),
            optional=True,
        )
    if url:
        detail = "batches completion webhook URL + secret configured"
    else:
        detail = "batches completion webhook disabled (empty URL)"
    return CheckResult(
        name="batches_completion_webhook_secret",
        ok=True,
        detail=detail,
        optional=True,
    )


_WEBHOOK_PREVIOUS_STALE_DAYS = 7


def _check_webhook_secret_previous_stale(settings: Settings) -> CheckResult | None:
    """Tip when a rotated previous webhook secret has lingered (#1680)."""
    alerts = settings.alerts
    stale: list[str] = []
    now = datetime.now(timezone.utc)
    for family, previous, rotated_at in (
        (
            "budget",
            getattr(alerts, "budget_webhook_secret_previous", "") or "",
            getattr(alerts, "budget_webhook_secret_rotated_at", "") or "",
        ),
        (
            "key_expiry",
            getattr(alerts, "key_expiry_webhook_secret_previous", "") or "",
            getattr(alerts, "key_expiry_webhook_secret_rotated_at", "") or "",
        ),
        (
            "responses",
            getattr(alerts, "responses_completion_webhook_secret_previous", "") or "",
            getattr(alerts, "responses_completion_webhook_secret_rotated_at", "") or "",
        ),
        (
            "batches",
            getattr(alerts, "batches_completion_webhook_secret_previous", "") or "",
            getattr(alerts, "batches_completion_webhook_secret_rotated_at", "") or "",
        ),
    ):
        if not str(previous).strip():
            continue
        age_days: float | None = None
        raw = str(rotated_at).strip()
        if raw:
            try:
                when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                age_days = (now - when.astimezone(timezone.utc)).total_seconds() / 86400.0
            except ValueError:
                age_days = None
        if age_days is None or age_days >= _WEBHOOK_PREVIOUS_STALE_DAYS:
            label = f"{family} ({age_days:.0f}d)" if age_days is not None else family
            stale.append(label)
    if not stale:
        return None
    return CheckResult(
        name="webhook_secret_previous",
        ok=False,
        detail=(
            "previous webhook signing secret still set for "
            + ", ".join(stale)
            + f" — clear alerts.*_webhook_secret_previous after receivers "
            f"accept the new secret (grace tip after {_WEBHOOK_PREVIOUS_STALE_DAYS}d; #1680)"
        ),
        optional=True,
    )


def _check_store_migrate(settings: Settings, *, strict: bool = False) -> CheckResult:
    """Warn when SQLite/Postgres stores have pending additive migrations (#942/#1655)."""
    from daari.setup.migrate import inspect_stores

    try:
        notes = inspect_stores(settings)
    except Exception as exc:
        return CheckResult(
            name="store_migrate",
            ok=False,
            detail=f"inspect failed: {exc}",
            optional=not strict,
        )
    pending = [n for n in notes if n.status == "pending"]
    errors = [n for n in notes if n.status == "error" and n.name.startswith("postgres.")]
    if not pending and not errors:
        return CheckResult(
            name="store_migrate",
            ok=True,
            detail="no pending store migrations",
            optional=not strict,
        )
    parts: list[str] = []
    for n in pending:
        parts.append(f"{n.name}: {', '.join(n.pending)}")
    for n in errors:
        parts.append(f"{n.name}: {'; '.join(n.notes) or 'error'}")
    detail = "; ".join(parts) + " — run: daari migrate"
    return CheckResult(
        name="store_migrate",
        ok=False,
        detail=detail,
        optional=not strict,
    )


def _check_schema_ok(settings: Settings) -> CheckResult:
    """Warn when SQLite user_version or PG migrate probes lag the binary (#1727/#1895)."""
    from daari.setup.migrate import store_schema_status

    try:
        status = store_schema_status(settings)
    except Exception as exc:
        return CheckResult(
            name="schema_ok",
            ok=False,
            detail=f"schema check failed: {exc}",
            optional=True,
        )
    skewed = [row for row in status.rows if row.state in ("behind", "ahead", "error")]
    if not skewed:
        return CheckResult(
            name="schema_ok",
            ok=True,
            detail="local sqlite and postgres store schemas match the binary",
            optional=True,
        )
    parts: list[str] = []
    for row in skewed:
        if row.name.startswith("postgres."):
            parts.append(f"{row.name} schema pending ({row.state})")
        else:
            parts.append(
                f"{row.name} user_version={row.actual} expected={row.expected} ({row.state})"
            )
    return CheckResult(
        name="schema_ok",
        ok=False,
        detail="; ".join(parts) + " — store lags this binary; run: daari migrate",
        optional=True,
    )


def _check_recent_backup(settings: Settings) -> CheckResult:
    """Informational hint when no recent full-state backup archive is found (#1131)."""
    from daari.ops.backup import (
        read_archive_consistent,
        recent_backup_manifests,
        recent_backups_all_plaintext,
    )

    found = recent_backup_manifests()
    if found:
        latest = max(found, key=lambda path: path.stat().st_mtime)
        detail = f"recent backup: {latest.name}"
        ok = True
        if recent_backups_all_plaintext(found):
            detail += (
                " (all plaintext — consider: daari backup create … --encrypt openssl --consistent)"
            )
        if _postgres_store_backends(settings):
            marker = read_archive_consistent(latest)
            if marker is False:
                ok = False
                detail += (
                    " (latest archive lacks --consistent marker — Postgres fleet "
                    "snapshots can skew; re-run: daari backup create … --consistent)"
                )
        return CheckResult(
            name="backup",
            ok=ok,
            detail=detail,
            optional=True,
        )
    return CheckResult(
        name="backup",
        ok=False,
        detail=(
            "no recent backup under ~/.daari/backups — "
            "run: daari backup create ~/.daari/backups/daari.tar.gz --consistent"
        ),
        optional=True,
    )


def _check_helm_image_tag() -> CheckResult:
    """Optional: chart image.tag behind daari.__version__ when values.yaml is present (#478)."""
    from daari import __version__

    values = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "daari" / "values.yaml"
    if not values.is_file():
        return CheckResult(
            name="helm_image_tag",
            ok=True,
            detail="chart values.yaml not present (skip)",
            optional=True,
        )
    try:
        text = values.read_text(encoding="utf-8")
    except OSError as exc:
        return CheckResult(
            name="helm_image_tag",
            ok=True,
            detail=f"could not read chart values ({exc})",
            optional=True,
        )
    match = re.search(r"(?m)^\s*tag:\s*[\"']?([0-9]+(?:\.[0-9]+)*)[\"']?\s*$", text)
    if not match:
        return CheckResult(
            name="helm_image_tag",
            ok=True,
            detail="image.tag not found in chart values",
            optional=True,
        )
    tag = match.group(1)
    if tag != __version__:
        return CheckResult(
            name="helm_image_tag",
            ok=False,
            detail=(
                f"deploy/helm/daari/values.yaml image.tag={tag} behind package "
                f"{__version__} — bump Chart.yaml appVersion and values image.tag "
                "(see docs/developer/guides/operations/capacity-helm.md)"
            ),
            optional=True,
        )
    return CheckResult(
        name="helm_image_tag",
        ok=True,
        detail=f"chart image.tag={tag} matches package",
        optional=True,
    )


def _check_org(settings: Settings) -> CheckResult:
    org = settings.enterprise
    org_id = org.resolved_org_id
    if not org.enabled and not org_id:
        return CheckResult(
            name="org",
            ok=True,
            detail="disabled",
            optional=True,
        )
    if not org_id:
        return CheckResult(
            name="org",
            ok=False,
            detail="org mode enabled but org_id missing (use --org or DAARI_ORG_ID)",
        )
    if org.shared_cache_path:
        cache_root = Path(org.shared_cache_path).expanduser()
    else:
        cache_root = Path.home() / ".daari" / "org" / org_id / "cache"
    return CheckResult(
        name="org",
        ok=True,
        detail=f"enabled for {org_id} (cache root: {cache_root})",
        optional=True,
    )


def _check_policy_status(
    settings: Settings,
    *,
    state_path: str | Path | None = None,
) -> CheckResult:
    """Optional tip when enterprise.policy_sync_url is set (#1163)."""
    from daari.enterprise.policy_sync import load_policy_status

    url = getattr(settings.enterprise, "policy_sync_url", None) or ""
    if not url:
        return CheckResult(
            name="policy_status",
            ok=True,
            detail="skipped (enterprise.policy_sync_url not configured)",
            optional=True,
        )
    status = load_policy_status(settings=settings, state_path=state_path)
    if not status.applied:
        return CheckResult(
            name="policy_status",
            ok=False,
            detail=(
                "policy-sync configured but never successfully applied — "
                "run `daari enterprise policy-status` (or policy-sync) "
                f"(url={url!r})"
            ),
            optional=True,
        )
    return CheckResult(
        name="policy_status",
        ok=True,
        detail=(
            f"policy-status ok hash={status.policy_hash} "
            f"applied_at={status.applied_at} source={status.source_url or '-'}"
        ),
        optional=True,
    )


def _check_mlx(settings: Settings, client: httpx.Client | None) -> CheckResult:
    """MLX backend reachability (issue #97) — optional, only when enabled."""
    mlx = settings.mlx
    if not mlx.enabled:
        return CheckResult(name="mlx", ok=True, detail="disabled", optional=True)
    if not mlx.models:
        return CheckResult(
            name="mlx",
            ok=False,
            detail="enabled but mlx.models maps no tiers",
            optional=True,
        )
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    url = f"{mlx.base_url.rstrip('/')}/v1/models"
    try:
        response = http.get(url)
        if response.status_code == 200:
            tiers = ", ".join(sorted(mlx.models))
            return CheckResult(
                name="mlx",
                ok=True,
                detail=f"mlx_lm.server reachable at {mlx.base_url} (tiers: {tiers})",
                optional=True,
            )
        return CheckResult(
            name="mlx",
            ok=False,
            detail=f"unreachable at {mlx.base_url} (HTTP {response.status_code})",
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="mlx",
            ok=False,
            detail=f"unreachable at {mlx.base_url}: {exc} — start with: mlx_lm.server --port 11440",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_local_pool_frontier_fallback(settings: Settings) -> CheckResult:
    """Surface routing.local_pool.frontier_fallback misconfig (#879)."""
    from daari.config.validate import local_pool_frontier_fallback_findings

    findings = local_pool_frontier_fallback_findings(settings)
    if not findings:
        enabled = bool(
            getattr(getattr(settings.routing, "local_pool", None), "frontier_fallback", False)
        )
        detail = (
            "routing.local_pool.frontier_fallback configured"
            if enabled
            else "routing.local_pool.frontier_fallback=false"
        )
        return CheckResult(
            name="local_pool_frontier_fallback",
            ok=True,
            detail=detail,
            optional=True,
        )
    return CheckResult(
        name="local_pool_frontier_fallback",
        ok=False,
        detail="; ".join(findings),
        optional=True,
    )


def _check_virtual_models(settings: Settings) -> CheckResult:
    """Warn on empty / unknown-looking routing.virtual_models candidates (#2023)."""
    from daari.router.virtual_models import virtual_models_findings

    mapping = getattr(getattr(settings, "routing", None), "virtual_models", None) or {}
    findings = virtual_models_findings(settings)
    if not findings:
        detail = (
            f"routing.virtual_models={len(mapping)} name(s)"
            if mapping
            else "routing.virtual_models={}"
        )
        return CheckResult(
            name="virtual_models",
            ok=True,
            detail=detail,
            optional=True,
        )
    return CheckResult(
        name="virtual_models",
        ok=False,
        detail="; ".join(findings),
        optional=True,
    )


_CODE_SIGNAL_CATEGORIES = frozenset({"code", "code_gen", "code_explain"})


def _check_virtual_model_frontier_daily_cap(settings: Settings) -> CheckResult | None:
    """Informational tip: frontier virtual candidates without model-scope daily caps (#2240)."""
    routing = getattr(settings, "routing", None)
    mapping = getattr(routing, "virtual_models", None) or {} if routing is not None else {}
    if not mapping:
        return None
    rl = getattr(settings, "rate_limit", None)
    global_rpd = int(getattr(rl, "model_rpd", 0) or 0) if rl is not None else 0
    global_tpd = int(getattr(rl, "model_tpd", 0) or 0) if rl is not None else 0
    if global_rpd > 0 or global_tpd > 0:
        return None
    models_map = dict(getattr(rl, "models", None) or {}) if rl is not None else {}

    def _model_has_daily(model_id: str) -> bool:
        from daari.auth.rate_limit import match_model_limits

        entry = match_model_limits(models_map, model_id)
        if entry is None:
            return False
        if isinstance(entry, dict):
            return int(entry.get("rpd") or 0) > 0 or int(entry.get("tpd") or 0) > 0
        return int(getattr(entry, "rpd", 0) or 0) > 0 or int(getattr(entry, "tpd", 0) or 0) > 0

    uncapped: list[str] = []
    for _name, candidates in mapping.items():
        for candidate in candidates or []:
            raw = str(candidate or "").strip()
            if not raw:
                continue
            upper = raw.upper()
            is_frontier = "/" in raw or upper in {"L6", "FRONTIER"}
            if not is_frontier:
                continue
            model_id = raw
            if upper in {"L6", "FRONTIER"}:
                frontier = getattr(settings, "frontier", None)
                default = getattr(frontier, "default_model", None) if frontier else None
                model_id = str(default or raw)
            if not _model_has_daily(model_id):
                uncapped.append(raw)
    if not uncapped:
        return None

    # Quiet when any virtual key already has key-level rpd/tpd.
    try:
        from daari.auth.virtual_keys import VirtualKeyStore

        path = getattr(getattr(settings.server, "virtual_keys", None), "path", None)
        if path:
            store = VirtualKeyStore(path)
            for key in store.list():
                if int(getattr(key, "rpd", 0) or 0) > 0 or int(getattr(key, "tpd", 0) or 0) > 0:
                    return None
    except Exception:
        pass

    sample = ", ".join(sorted(set(uncapped))[:3])
    return CheckResult(
        name="virtual_model_frontier_daily_cap",
        ok=True,
        detail=(
            f"routing.virtual_models lists frontier candidate(s) without model-scope "
            f"daily rpd/tpd ({sample}) and key-level rpd/tpd are unset — set "
            f"rate_limit.models.<id>.rpd/tpd (or model_rpd/model_tpd) so a noisy "
            f"frontier peer can fail over without capping every model on the key"
        ),
        optional=True,
    )


def _check_coding_router_compose(settings: Settings) -> CheckResult | None:
    """Informational tip: code signal_overrides without virtual_models (#2238)."""
    routing = getattr(settings, "routing", None)
    if routing is None:
        return None
    mapping = getattr(routing, "virtual_models", None) or {}
    if mapping:
        return None
    rules = getattr(routing, "signal_overrides", None) or []
    has_code_rule = False
    for rule in rules:
        match = getattr(rule, "match", None)
        if match is None and isinstance(rule, dict):
            match = rule.get("match")
        match = match or {}
        match_cat = match.get("category") if isinstance(match, dict) else None
        lever_cat = getattr(rule, "category", None)
        if lever_cat is None and isinstance(rule, dict):
            lever_cat = rule.get("category")
        if match_cat in _CODE_SIGNAL_CATEGORIES or lever_cat in _CODE_SIGNAL_CATEGORIES:
            has_code_rule = True
            break
    if not has_code_rule:
        return None
    return CheckResult(
        name="coding_router_compose",
        ok=True,
        detail=(
            "routing.signal_overrides has a code-category rule but "
            "routing.virtual_models is empty — coding-router compose incomplete; "
            "see docs/developer/tutorials/coding-router.md"
        ),
        optional=True,
    )


def _check_otlp_logs(settings: Settings) -> CheckResult:
    """Warn when otlp_logs is on but no OTLP endpoint is configured (#878)."""
    enabled = bool(getattr(settings.observability, "otlp_logs", False))
    if not enabled:
        return CheckResult(
            name="otlp_logs",
            ok=True,
            detail="observability.otlp_logs=false",
            optional=True,
        )
    endpoint = (os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip()
    if endpoint:
        return CheckResult(
            name="otlp_logs",
            ok=True,
            detail=f"otlp_logs enabled; OTEL_EXPORTER_OTLP_ENDPOINT={endpoint}",
            optional=True,
        )
    return CheckResult(
        name="otlp_logs",
        ok=False,
        detail=(
            "observability.otlp_logs is true but OTEL_EXPORTER_OTLP_ENDPOINT is "
            "unset — gateway events will not export as OTLP logs; set the "
            "endpoint (same collector as traces/metrics) or disable otlp_logs"
        ),
        optional=True,
    )


def _check_request_deadline(settings: Settings) -> CheckResult:
    """Warn when no wall-clock request budget is configured (#867)."""
    raw = getattr(settings.upstream, "request_deadline_seconds", None)
    try:
        seconds = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds > 0:
        return CheckResult(
            name="request_deadline",
            ok=True,
            detail=f"upstream.request_deadline_seconds={seconds}",
            optional=True,
        )
    return CheckResult(
        name="request_deadline",
        ok=False,
        detail=(
            "upstream.request_deadline_seconds is unset or 0 — requests use "
            "per-tier timeouts only; set a positive wall-clock budget (or send "
            "X-Daari-Deadline-Ms) so escalation stops with 504 before runaway "
            "local/frontier hops"
        ),
        optional=True,
    )


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "0:0:0:0:0:0:0:1"})
_STRONG_PG_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})


def _is_loopback_host(host: str) -> bool:
    normalized = (host or "").strip().lower().strip("[]")
    return normalized in _LOOPBACK_HOSTS


def _url_host(url: str) -> str | None:
    """Hostname from a URL/DSN, or None for unix sockets / missing host."""
    from urllib.parse import urlparse

    raw = (url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip()
    if not host:
        return None
    # libpq-style ?host=/var/run/postgresql is a unix socket, not TCP.
    from urllib.parse import parse_qs

    qs_host = (parse_qs(parsed.query).get("host") or [""])[0].strip()
    if qs_host.startswith("/"):
        return None
    return host


def _postgres_sslmode(dsn: str) -> str | None:
    from urllib.parse import parse_qs, urlparse

    modes = parse_qs(urlparse(dsn).query).get("sslmode") or []
    if not modes:
        return None
    return str(modes[0]).strip().lower() or None


def _check_postgres_tls(settings: Settings, *, strict: bool = False) -> CheckResult:
    """Warn when a remote observability.postgres_url lacks sslmode=require+ (#1679).

    With ``strict=True`` (#1708) a failing remote check is required (exit 1).
    """
    dsn = str(getattr(settings.observability, "postgres_url", "") or "").strip()
    if not dsn:
        return CheckResult(
            name="postgres_tls",
            ok=True,
            detail="skipped (observability.postgres_url unset)",
            optional=True,
        )
    host = _url_host(dsn)
    if host is None or _is_loopback_host(host):
        where = "unix socket" if host is None else f"loopback ({host})"
        return CheckResult(
            name="postgres_tls",
            ok=True,
            detail=f"{where} — cleartext acceptable for local-only",
            optional=True,
        )
    mode = _postgres_sslmode(dsn)
    if mode in _STRONG_PG_SSLMODES:
        return CheckResult(
            name="postgres_tls",
            ok=True,
            detail=f"sslmode={mode} on remote host {host!r}",
            optional=True,
        )
    hint = f"sslmode={mode!r} is weaker than require" if mode else "sslmode missing"
    return CheckResult(
        name="postgres_tls",
        ok=False,
        detail=(
            f"remote Postgres DSN host {host!r} with {hint} — virtual keys / "
            "spend / request logs transit cleartext; append "
            "?sslmode=require (or verify-ca / verify-full) and optionally "
            "sslrootcert=/path/to/ca.pem"
        ),
        optional=not strict,
    )


def _check_redis_tls(settings: Settings, *, strict: bool = False) -> CheckResult:
    """Warn when a remote cache.redis_url uses redis:// instead of rediss:// (#1679).

    With ``strict=True`` (#1708) a failing remote check is required (exit 1).
    """
    if getattr(settings.cache, "backend", "disk") != "redis":
        return CheckResult(
            name="redis_tls",
            ok=True,
            detail="skipped (cache.backend!=redis)",
            optional=True,
        )
    redis_url = str(getattr(settings.cache, "redis_url", "") or "").strip()
    if not redis_url:
        return CheckResult(
            name="redis_tls",
            ok=True,
            detail="skipped (cache.redis_url empty)",
            optional=True,
        )
    from urllib.parse import urlparse

    parsed = urlparse(redis_url)
    scheme = (parsed.scheme or "").strip().lower()
    host = _url_host(redis_url)
    if host is None or _is_loopback_host(host):
        where = "unix socket" if host is None else f"loopback ({host})"
        return CheckResult(
            name="redis_tls",
            ok=True,
            detail=f"{where} — cleartext acceptable for local-only",
            optional=True,
        )
    if scheme == "rediss":
        return CheckResult(
            name="redis_tls",
            ok=True,
            detail=f"rediss:// on remote host {host!r}",
            optional=True,
        )
    return CheckResult(
        name="redis_tls",
        ok=False,
        detail=(
            f"remote Redis URL host {host!r} uses {scheme or 'redis'}:// — "
            "L0 / rate-limit counters transit cleartext; use rediss:// and "
            "pass CA via the URL (e.g. rediss://host:6379/0?ssl_ca_certs=/path/to/ca.pem)"
        ),
        optional=not strict,
    )


def _remote_http_host(url: str) -> str | None:
    """Hostname when ``url`` is ``http://`` to a non-loopback host."""
    from urllib.parse import urlparse

    raw = (url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if (parsed.scheme or "").strip().lower() != "http":
        return None
    host = _url_host(raw)
    if host is None or _is_loopback_host(host):
        return None
    return host


def _check_egress_https(settings: Settings, *, strict: bool = False) -> CheckResult:
    """Warn (or require under --strict) on remote ``http://`` operator egress (#1708)."""
    offenders: list[str] = []
    alerts = settings.alerts
    for label, url in (
        ("budget_webhook", getattr(alerts, "budget_webhook_url", "") or ""),
        ("key_expiry_webhook", getattr(alerts, "key_expiry_webhook_url", "") or ""),
    ):
        host = _remote_http_host(str(url))
        if host:
            offenders.append(f"{label}→{host}")

    otlp_on = bool(getattr(settings.observability, "otlp_logs", False))
    endpoint = (os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip()
    if otlp_on and endpoint:
        host = _remote_http_host(endpoint)
        if host:
            offenders.append(f"OTEL_EXPORTER_OTLP_ENDPOINT→{host}")

    for server in list(settings.integrations.mcp_servers or []):
        sid = str(getattr(server, "id", "") or "").strip() or "unnamed"
        host = _remote_http_host(str(getattr(server, "url", "") or ""))
        if host:
            offenders.append(f"mcp:{sid}→{host}")

    if not offenders:
        return CheckResult(
            name="egress_https",
            ok=True,
            detail="no remote http:// webhooks / OTLP / MCP URLs",
            optional=True,
        )
    return CheckResult(
        name="egress_https",
        ok=False,
        detail=(
            "remote http:// egress: "
            + ", ".join(offenders)
            + " — use https:// (loopback http:// stays ok)"
        ),
        optional=not strict,
    )


def _check_egress_tls_trust(settings: Settings) -> CheckResult:
    """Tip when egress still trusts eMudhra/emSign (LiteLLM 1.106.3 parity, #1907)."""
    from daari.security.egress_tls import (
        bundle_contains_distrusted_roots,
        distrust_emudhra_enabled,
        filtered_ca_bundle_path,
        _source_ca_pem,
    )

    distrust = distrust_emudhra_enabled(settings)
    if not distrust:
        source = _source_ca_pem()
        if bundle_contains_distrusted_roots(source):
            return CheckResult(
                name="egress_tls_trust",
                ok=False,
                detail=(
                    "upstream.distrust_emudhra_ca is false and the active CA "
                    "bundle still includes eMudhra/emSign roots — set "
                    "upstream.distrust_emudhra_ca: true (LiteLLM 1.106.3 / Kong "
                    "/ Portkey parity) or pin SSL_CERT_FILE to a bundle without "
                    "them"
                ),
                optional=True,
            )
        return CheckResult(
            name="egress_tls_trust",
            ok=True,
            detail="distrust off; active CA bundle has no eMudhra/emSign roots",
            optional=True,
        )

    active_path = filtered_ca_bundle_path(distrust=True)
    active = Path(active_path).read_text(encoding="utf-8")
    if bundle_contains_distrusted_roots(active):
        return CheckResult(
            name="egress_tls_trust",
            ok=False,
            detail=(
                f"filtered egress CA bundle {active_path} still includes "
                "eMudhra/emSign roots — check SSL_CERT_FILE / certifi"
            ),
            optional=True,
        )
    return CheckResult(
        name="egress_tls_trust",
        ok=True,
        detail=("eMudhra/emSign roots excluded from egress httpx verify (LiteLLM 1.106.3 parity)"),
        optional=True,
    )


def _check_tls_exposure(settings: Settings) -> CheckResult:
    """Warn when auth is on, TLS is off, and the bind host is non-loopback (#932)."""
    api_key = settings.server.primary_master_key()
    tls = getattr(settings.server, "tls", None)
    cert = str(getattr(tls, "cert_file", "") or "").strip()
    key = str(getattr(tls, "key_file", "") or "").strip()
    tls_on = bool(cert and key)
    host = str(settings.server.host or "").strip()
    if not api_key:
        return CheckResult(
            name="tls_exposure",
            ok=True,
            detail="skipped (server.api_key unset)",
            optional=True,
        )
    if tls_on:
        detail = "HTTPS enabled (server.tls.cert_file + key_file)"
        if str(getattr(tls, "client_ca", "") or "").strip():
            detail += " with mTLS (client_ca)"
        return CheckResult(name="tls_exposure", ok=True, detail=detail, optional=True)
    if _is_loopback_host(host):
        return CheckResult(
            name="tls_exposure",
            ok=True,
            detail=f"loopback bind ({host}) — plaintext acceptable for local-only",
            optional=True,
        )
    return CheckResult(
        name="tls_exposure",
        ok=False,
        detail=(
            f"auth enabled on non-loopback host {host!r} without TLS — API keys "
            "travel in plaintext; set server.tls.cert_file + key_file "
            "(or --tls-cert/--tls-key), or terminate TLS at a reverse proxy/ingress"
        ),
        optional=True,
    )


def _check_asr(settings: Settings, client: httpx.Client | None) -> CheckResult:
    """Local ASR reachability. Optional; unconfigured transcriptions stay 501."""
    asr = settings.asr
    base = str(asr.base_url or "").strip().rstrip("/")
    if base:
        own_client = client is None
        http = client or httpx.Client(timeout=3.0)
        url = f"{base}/models"
        try:
            response = http.get(url)
        except Exception as exc:
            return CheckResult(
                name="asr",
                ok=False,
                detail=f"unreachable at {base}: {exc}",
                optional=True,
            )
        finally:
            if own_client:
                http.close()
        if response.status_code == 200:
            model = str(getattr(asr, "model", "") or "").strip()
            notes = _lfm3_audio_configured_note(model)
            return CheckResult(
                name="asr",
                ok=True,
                detail=f"reachable at {base}{notes}",
                optional=True,
            )
        return CheckResult(
            name="asr",
            ok=False,
            detail=f"unreachable at {base} (HTTP {response.status_code})",
            optional=True,
        )
    if asr.frontier_fallback:
        if not settings.frontier.enabled:
            return CheckResult(
                name="asr",
                ok=False,
                detail="asr.frontier_fallback is true but frontier.enabled is false",
                optional=True,
            )
        from daari.gateway.transcriptions import resolve_asr_target

        target = resolve_asr_target(settings)
        if target is None or not target.api_key:
            return CheckResult(
                name="asr",
                ok=False,
                detail="asr.frontier_fallback is true but no frontier API key resolves",
                optional=True,
            )
        return CheckResult(
            name="asr",
            ok=True,
            detail="frontier fallback configured",
            optional=True,
        )
    detail = None
    if client is not None:
        detail = _asr_ollama_lfm3_audio_detail(settings, client)
    return CheckResult(
        name="asr",
        ok=True,
        detail=detail or "not configured (POST /v1/audio/transcriptions returns 501)",
        optional=True,
    )


_DEFAULT_WEB_UI_ORIGIN = "http://127.0.0.1:11437"


def _check_header_policy(settings: Settings) -> CheckResult:
    """Warn when server.header_policy is enabled but empty or malformed (#1112)."""
    policy = getattr(settings.server, "header_policy", None)
    if policy is None or not bool(getattr(policy, "enabled", False)):
        return CheckResult(
            name="header_policy",
            ok=True,
            detail="server.header_policy disabled (default)",
            optional=True,
        )
    required = [
        str(name).strip() for name in (getattr(policy, "required", None) or []) if str(name).strip()
    ]
    deny = list(getattr(policy, "deny", None) or [])
    allow = getattr(policy, "allow", None) or {}
    allow_keys = [str(name).strip() for name in allow if str(name).strip()]

    bad_regex: list[str] = []
    for rule in deny:
        pattern = getattr(rule, "regex", None)
        if not pattern:
            continue
        try:
            import re

            re.compile(str(pattern))
        except re.error as exc:
            header = str(getattr(rule, "header", "") or "?")
            bad_regex.append(f"{header}: {exc}")

    if bad_regex:
        shown = "; ".join(bad_regex[:3])
        return CheckResult(
            name="header_policy",
            ok=False,
            detail=f"server.header_policy has malformed deny regex: {shown}",
            optional=True,
        )

    usable_deny = False
    for rule in deny:
        header = str(getattr(rule, "header", "") or "").strip()
        if not header:
            continue
        if getattr(rule, "exact", None) not in (None, "") or getattr(rule, "regex", None):
            usable_deny = True
            break

    if not required and not usable_deny and not allow_keys:
        return CheckResult(
            name="header_policy",
            ok=False,
            detail=(
                "server.header_policy.enabled is true but required/deny/allow "
                "are empty — enable at least one rule or set enabled: false"
            ),
            optional=True,
        )
    return CheckResult(
        name="header_policy",
        ok=True,
        detail=(
            f"header_policy on "
            f"(required={len(required)}, deny={len(deny)}, allow={len(allow_keys)})"
        ),
        optional=True,
    )


def _check_cors_origins(settings: Settings) -> CheckResult:
    """Advise when the web-ui origin is missing from the CORS allowlist (#999)."""
    origins = [
        str(origin).strip().rstrip("/")
        for origin in (getattr(settings.server, "cors_origins", None) or [])
        if str(origin).strip()
    ]
    expected = (os.environ.get("DAARI_WEB_UI_ORIGIN") or _DEFAULT_WEB_UI_ORIGIN).strip().rstrip("/")
    if not origins:
        return CheckResult(
            name="cors_origins",
            ok=True,
            detail=(
                "server.cors_origins empty (CORS off). For daari web-ui add "
                f"{expected!r} — see SECURITY.md"
            ),
            optional=True,
        )
    normalized = {origin.rstrip("/") for origin in origins}
    if expected in normalized:
        return CheckResult(
            name="cors_origins",
            ok=True,
            detail=f"allowlist includes web-ui origin {expected!r}",
            optional=True,
        )
    return CheckResult(
        name="cors_origins",
        ok=False,
        detail=(
            f"server.cors_origins is set but missing web-ui origin {expected!r} "
            "(browsers will block credentialed dashboard calls)"
        ),
        optional=True,
    )


_OLLAMA_PHONON_FLOOR = (0, 40, 9)
_OLLAMA_PHONON_CATALOG_FLOOR = (0, 40, 11)
LFM3_AUDIO_MODEL = "lfm3-audio"
LFM3_OMNI_MODEL = "lfm3-omni"
# Local speech tags: audio (ASR/TTS) and omni (TTS per Ollama 0.40.13) (#1986, #2012).
_LFM3_SPEECH_TAGS = (LFM3_AUDIO_MODEL, LFM3_OMNI_MODEL)


def _looks_like_lfm3_audio(model: str) -> bool:
    """True when a configured model names lfm3-audio or lfm3-omni (#1986, #2012)."""
    blob = (model or "").casefold()
    return "lfm3-audio" in blob or "lfm3-omni" in blob


def _ollama_tag_names(http: httpx.Client, ollama_base: str) -> list[str] | None:
    try:
        response = http.get(f"{ollama_base.rstrip('/')}/api/tags")
        if response.status_code != 200:
            return None
        data = response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return [str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)]


def _listed_lfm3_speech_tag(names: list[str]) -> str | None:
    """Return preferred host speech tag (audio before omni) (#2012)."""
    for tag in _LFM3_SPEECH_TAGS:
        if _host_lists_model(names, tag):
            return tag
    return None


def _host_lists_lfm3_audio(http: httpx.Client, settings: Settings) -> bool:
    return _host_lfm3_speech_tag(http, settings) is not None


def _host_lfm3_speech_tag(http: httpx.Client, settings: Settings) -> str | None:
    ollama_base = str(getattr(settings.ollama, "base_url", "") or "").strip().rstrip("/")
    if not ollama_base:
        return None
    names = _ollama_tag_names(http, ollama_base)
    if names is None:
        return None
    return _listed_lfm3_speech_tag(names)


def _tts_looks_like_phonon(settings: Settings, base: str) -> bool:
    """True when TTS is aimed at Ollama Phonon (model tag or :11434/v1)."""
    model = str(getattr(settings.tts, "model", "") or "").casefold()
    # lfm3-audio shares Ollama's /v1 speech door but is not Phonon (#1986).
    if _looks_like_lfm3_audio(model):
        return False
    if "phonon" in model:
        return True
    lowered = base.casefold().rstrip("/")
    return lowered.endswith(":11434/v1") or lowered.endswith("/11434/v1")


def _tts_phonon_40m_noncommercial(model: str) -> bool:
    """40M / multilingual Phonon tags are CC BY-NC 4.0 (#1936)."""
    blob = (model or "").casefold()
    if "phonon" not in blob:
        return False
    return "40m" in blob or "multilingual" in blob


def _tts_ollama_root(settings: Settings, tts_base: str) -> str | None:
    raw = tts_base.strip().rstrip("/")
    if raw.casefold().endswith("/v1"):
        root = raw[: -len("/v1")].rstrip("/")
        if root:
            return root
    ollama_base = str(getattr(settings.ollama, "base_url", "") or "").strip().rstrip("/")
    return ollama_base or None


def _lfm3_audio_configured_note(model: str) -> str:
    """Honest backend note for configured lfm3 speech (no Phonon CC BY-NC) (#1986, #2012)."""
    if not _looks_like_lfm3_audio(model):
        return ""
    blob = (model or "").casefold()
    tag = LFM3_OMNI_MODEL if "lfm3-omni" in blob else LFM3_AUDIO_MODEL
    return (
        f"; {tag} local speech backend (ASR/TTS, 18 languages; "
        "LFM Open License — not Phonon / no Gradium voice catalog)"
    )


def _tts_phonon_configured_notes(settings: Settings, http: httpx.Client, tts_base: str) -> str:
    """Extra doctor notes when TTS is configured toward Phonon (#1936)."""
    model = str(getattr(settings.tts, "model", "") or "").strip()
    lfm3_note = _lfm3_audio_configured_note(model)
    if lfm3_note:
        return lfm3_note
    if not _tts_looks_like_phonon(settings, tts_base):
        return ""
    notes: list[str] = []
    root = _tts_ollama_root(settings, tts_base)
    if root:
        version = _ollama_version_payload(http, root)
        if version is not None:
            raw, parsed = version
            if parsed < _OLLAMA_PHONON_CATALOG_FLOOR:
                notes.append(
                    f"Ollama {raw} — tip: upgrade to ≥0.40.11 for Phonon "
                    "voice catalog / language tags "
                    "(phonon:40m-fr|de|es|pt|multilingual)"
                )
    if _tts_phonon_40m_noncommercial(model):
        notes.append(
            f"{model} is CC BY-NC 4.0 (noncommercial); default phonon 31M stays Apache-2.0"
        )
    if not notes:
        return ""
    return "; " + "; ".join(notes)


def _tts_ollama_lfm3_audio_detail(settings: Settings, http: httpx.Client) -> str | None:
    """Tip when Ollama lists lfm3-audio/omni but tts.base_url is empty (#1986, #2012)."""
    if str(getattr(settings.tts, "base_url", "") or "").strip():
        return None
    ollama_base = str(getattr(settings.ollama, "base_url", "") or "").strip().rstrip("/")
    tag = _host_lfm3_speech_tag(http, settings) if ollama_base else None
    if not ollama_base or tag is None:
        return None
    tip_url = f"{ollama_base}/v1"
    return (
        f"not configured — Ollama lists {tag}; "
        f"set tts.base_url: {tip_url} (and preferably tts.model: {tag}) "
        "for local POST /v1/audio/speech (no silent auto-wire)"
    )


def _asr_ollama_lfm3_audio_detail(settings: Settings, http: httpx.Client) -> str | None:
    """Tip when Ollama lists lfm3-audio/omni but asr.base_url is empty (#1986, #2012)."""
    if str(getattr(settings.asr, "base_url", "") or "").strip():
        return None
    ollama_base = str(getattr(settings.ollama, "base_url", "") or "").strip().rstrip("/")
    tag = _host_lfm3_speech_tag(http, settings) if ollama_base else None
    if not ollama_base or tag is None:
        return None
    tip_url = f"{ollama_base}/v1"
    return (
        f"not configured — Ollama lists {tag}; "
        f"set asr.base_url: {tip_url} (and preferably asr.model: {tag}) "
        "for local POST /v1/audio/transcriptions (no silent auto-wire)"
    )


def _tts_ollama_phonon_detail(settings: Settings, http: httpx.Client) -> str | None:
    """Advisory detail when Ollama ≥0.40.9 can serve Phonon TTS (#1888)."""
    if str(getattr(settings.tts, "base_url", "") or "").strip():
        return None
    ollama_base = str(getattr(settings.ollama, "base_url", "") or "").strip().rstrip("/")
    if not ollama_base:
        return None
    version = _ollama_version_payload(http, ollama_base)
    if version is None:
        return None
    raw, parsed = version
    if parsed < _OLLAMA_PHONON_FLOOR:
        return None
    tip_url = f"{ollama_base}/v1"
    catalog_note = ""
    if parsed >= _OLLAMA_PHONON_CATALOG_FLOOR:
        catalog_note = (
            "; 0.40.11+ ships a Phonon voice catalog — "
            "GET /v1/audio/voices after configuring tts.base_url"
        )
    lfm3_note = ""
    speech_tag = _host_lfm3_speech_tag(http, settings)
    if speech_tag is not None:
        lfm3_note = (
            f"; also lists {speech_tag} (18-language ASR/TTS beside Phonon) "
            f"— set tts.model: {speech_tag} when using that backend"
        )
    return (
        f"not configured — Ollama {raw} supports Phonon speech; "
        f"set tts.base_url: {tip_url} for local POST /v1/audio/speech "
        f"(no silent auto-wire){catalog_note}{lfm3_note}"
    )


def _check_tts(settings: Settings, client: httpx.Client | None) -> CheckResult:
    """Local TTS reachability. Optional; unconfigured speech stays 501 (#869, #1888)."""
    tts = settings.tts
    base = str(tts.base_url or "").strip().rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    try:
        if not base:
            detail = _tts_ollama_phonon_detail(settings, http)
            if detail is None:
                detail = _tts_ollama_lfm3_audio_detail(settings, http)
            return CheckResult(
                name="tts",
                ok=True,
                detail=detail or "not configured (POST /v1/audio/speech returns 501)",
                optional=True,
            )
        url = f"{base}/models"
        try:
            response = http.get(url)
        except Exception as exc:
            return CheckResult(
                name="tts",
                ok=False,
                detail=f"unreachable at {base}: {exc}",
                optional=True,
            )
        if response.status_code == 200:
            notes = _tts_phonon_configured_notes(settings, http, base)
            return CheckResult(
                name="tts",
                ok=True,
                detail=f"reachable at {base}{notes}",
                optional=True,
            )
        return CheckResult(
            name="tts",
            ok=False,
            detail=f"unreachable at {base} (HTTP {response.status_code})",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_mcp_servers(
    settings: Settings,
    client: httpx.Client | None,
) -> list[CheckResult]:
    """Probe each configured MCP egress URL (#963). Empty list → no rows."""
    servers = list(settings.integrations.mcp_servers or [])
    if not servers:
        return []

    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    rows: list[CheckResult] = []
    try:
        for server in servers:
            sid = str(server.id or "").strip() or "unnamed"
            base = str(server.url or "").strip().rstrip("/")
            name = f"mcp:{sid}"
            if not base:
                rows.append(
                    CheckResult(
                        name=name,
                        ok=False,
                        detail="url is empty",
                        optional=True,
                    )
                )
                continue
            from daari.security.egress_url import (
                EgressUrlBlocked,
                port_allowlist_from,
                validate_egress_url,
            )

            egress = getattr(settings.integrations, "mcp_egress", None)
            allow_private = bool(getattr(egress, "allow_private_networks", False))
            try:
                with port_allowlist_from(settings):
                    validate_egress_url(base, allow_private_networks=allow_private)
            except EgressUrlBlocked as exc:
                rows.append(
                    CheckResult(
                        name=name,
                        ok=False,
                        detail=f"blocked by egress URL policy: {exc}",
                        optional=True,
                    )
                )
                continue
            headers = {"Content-Type": "application/json", "Mcp-Method": "initialize"}
            token = str(server.token or "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "daari-doctor", "version": "1"},
                },
            }
            try:
                response = http.post(base, json=payload, headers=headers)
            except Exception as exc:
                rows.append(
                    CheckResult(
                        name=name,
                        ok=False,
                        detail=f"unreachable at {base}: {exc}",
                        optional=True,
                    )
                )
                continue
            if 200 <= response.status_code < 300:
                rows.append(
                    CheckResult(
                        name=name,
                        ok=True,
                        detail=f"reachable at {base}",
                        optional=True,
                    )
                )
            else:
                rows.append(
                    CheckResult(
                        name=name,
                        ok=False,
                        detail=f"unreachable at {base} (HTTP {response.status_code})",
                        optional=True,
                    )
                )
    finally:
        if own_client:
            http.close()
    return rows


def _check_mcp_server_policy(settings: Settings) -> CheckResult:
    """Surface configured MCP egress server allow/deny (#1201)."""
    policy = getattr(settings.integrations, "mcp_policy", None)
    servers = getattr(policy, "servers", None) if policy is not None else None
    allow = list(getattr(servers, "allow", None) or [])
    deny = list(getattr(servers, "deny", None) or [])
    team_policies = getattr(settings.integrations, "mcp_team_policies", None) or {}
    team_bits: list[str] = []
    for name, block in team_policies.items():
        t_servers = (
            getattr(block, "servers", None) if not isinstance(block, dict) else block.get("servers")
        )
        if isinstance(t_servers, dict):
            t_allow, t_deny = t_servers.get("allow") or [], t_servers.get("deny") or []
        else:
            t_allow = list(getattr(t_servers, "allow", None) or [])
            t_deny = list(getattr(t_servers, "deny", None) or [])
        if t_allow or t_deny:
            team_bits.append(f"{name}:allow={t_allow or '-'} deny={t_deny or '-'}")
    if not allow and not deny and not team_bits:
        return CheckResult(
            name="mcp_server_policy",
            ok=True,
            detail="open (no server allow/deny configured)",
            optional=True,
        )
    parts = [f"allow={allow or '-'} deny={deny or '-'}"]
    if team_bits:
        parts.append("teams=" + "; ".join(team_bits))
    return CheckResult(
        name="mcp_server_policy",
        ok=True,
        detail="; ".join(parts),
        optional=True,
    )


def _check_mcp_oauth_protected_resource(settings: Settings) -> CheckResult:
    """Tip when MCP auth is on but RFC 9728 metadata is off (#1262)."""
    auth_on = bool(settings.server.primary_master_key()) or bool(
        settings.server.virtual_keys.enabled
    )
    oauth = settings.integrations.mcp_oauth
    if not auth_on:
        return CheckResult(
            name="mcp_oauth",
            ok=True,
            detail="skipped (API-key auth unset)",
            optional=True,
        )
    if oauth.protected_resource:
        return CheckResult(
            name="mcp_oauth",
            ok=True,
            detail="protected-resource metadata enabled",
            optional=True,
        )
    return CheckResult(
        name="mcp_oauth",
        ok=False,
        detail=(
            "MCP auth is on but integrations.mcp_oauth.protected_resource is false — "
            "Cursor/Claude Desktop OAuth discovery needs "
            "GET /.well-known/oauth-protected-resource"
        ),
        optional=True,
    )


def _check_mcp_require_key_access(settings: Settings) -> CheckResult | None:
    """Informational tip when MCP fail-closed-without-grant is on (#1352).

    Absent when ``require_key_access_defined`` is false (default). When enabled,
    remind operators that virtual keys need ``metadata.mcp`` allow/deny/servers.
    """
    policy = getattr(settings.integrations, "mcp_policy", None)
    if policy is None or not bool(getattr(policy, "require_key_access_defined", False)):
        return None
    return CheckResult(
        name="mcp_require_key_access",
        ok=True,
        detail=(
            "integrations.mcp_policy.require_key_access_defined: virtual keys "
            "without metadata.mcp allow/deny/servers fail initialize, get empty "
            "tools/list, and tools/call deny; master key unchanged"
        ),
        optional=True,
    )


def _check_agent_access_default_deny(settings: Settings) -> CheckResult | None:
    """Tip when agent deny is on and no keys/teams have grants (#2004).

    Absent when ``agent_access_default_deny`` is false (default) or at least one
    key/team declares ``agents_access`` / ``allowed_agents`` / ``agents``.
    """
    vk = getattr(settings.server, "virtual_keys", None)
    if vk is None or not bool(getattr(vk, "agent_access_default_deny", False)):
        return None
    try:
        from daari.auth.agent_access import key_has_agent_grant, team_has_agent_grant
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
        for key in store.list():
            if key_has_agent_grant(getattr(key, "metadata", None) or {}):
                return None
        for team in store.list_teams():
            if team_has_agent_grant(team):
                return None
    except Exception:
        # Store unread — still tip so operators know the flag is on.
        pass
    return CheckResult(
        name="agent_access_default_deny",
        ok=True,
        detail=(
            "server.virtual_keys.agent_access_default_deny: no virtual keys or "
            "teams have an agent grant (metadata.agents_access / allowed_agents); "
            "multi_agent.enabled returns 403 for ungranted keys; master key unchanged"
        ),
        optional=True,
    )


def _check_team_frontier_bindings(settings: Settings) -> CheckResult | None:
    """Tip when a team/key BYOK frontier binding fails to resolve (#2216)."""
    if not getattr(settings.server.virtual_keys, "enabled", False):
        return None
    try:
        from daari.auth.frontier_binding import FrontierBindingError, resolve_bound_key
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
        from daari.security.secret_refs import is_secret_ref

        store = virtual_key_store_from_settings(settings)
    except Exception:
        return None
    bad: list[str] = []
    try:
        for team in store.list_teams():
            raw = getattr(team, "frontier_api_key", None)
            if not raw:
                continue
            if not is_secret_ref(raw) and str(raw).strip():
                continue
            try:
                resolve_bound_key(raw)
            except FrontierBindingError:
                bad.append(f"team {team.name}")
        for key in store.list():
            raw = getattr(key, "frontier_api_key", None)
            if not raw or not is_secret_ref(raw):
                continue
            try:
                resolve_bound_key(raw)
            except FrontierBindingError:
                bad.append(f"key {key.name}")
    except Exception:
        return None
    if not bad:
        return None
    shown = ", ".join(bad[:6])
    extra = f" (+{len(bad) - 6} more)" if len(bad) > 6 else ""
    return CheckResult(
        name="team_frontier_bindings",
        ok=False,
        detail=(
            f"frontier BYOK binding failed to resolve for {shown}{extra} — "
            "L6 for those tenants fails closed until the secret:// ref is fixed"
        ),
        optional=True,
    )


def _check_mcp_registry(settings: Settings) -> CheckResult | None:
    """Informational tip when MCP registry discovery is advertised (#1287).

    Absent when disabled (default) so doctor stays quiet. When enabled, remind
    operators that ``/v1/mcp/registry.json`` is auth-agnostic while ``/mcp``
    still enforces keys / allowlists.
    """
    registry = getattr(settings.integrations, "mcp_registry", None)
    if registry is None or not bool(getattr(registry, "enabled", False)):
        return None
    return CheckResult(
        name="mcp_registry",
        ok=True,
        detail=(
            "GET /v1/mcp/registry.json is advertised (auth-agnostic discovery); "
            "/mcp still enforces API-key / allowlists"
        ),
        optional=True,
    )


def _check_mcp_aggregate_egress(settings: Settings) -> CheckResult | None:
    """Informational tip when egress tools merge into /mcp tools/list (#1306).

    Absent when disabled (default). When enabled, remind operators that
    ``mcp_servers`` tools appear as ``{server_id}__{tool}`` under aggregate
    ``/mcp`` tools/list with policy and SSRF still enforced.
    """
    aggregate = getattr(settings.integrations, "mcp_aggregate_egress", None)
    if aggregate is None or not bool(getattr(aggregate, "enabled", False)):
        return None
    return CheckResult(
        name="mcp_aggregate_egress",
        ok=True,
        detail=(
            "integrations.mcp_aggregate_egress.enabled merges mcp_servers into "
            "/mcp tools/list as {server_id}__{tool}; policy and SSRF still apply"
        ),
        optional=True,
    )


def _check_mcp_oauth_local_as(settings: Settings) -> CheckResult | None:
    """Informational tip when local MCP OAuth token mint is enabled (#1312).

    Absent when ``local_as`` is false (default). When enabled, remind operators
    that ``POST /oauth/token`` mints Bearers for ``/mcp``.
    """
    mcp_oauth = getattr(settings.integrations, "mcp_oauth", None)
    if mcp_oauth is None or not bool(getattr(mcp_oauth, "local_as", False)):
        return None
    return CheckResult(
        name="mcp_oauth_local_as",
        ok=True,
        detail=(
            "integrations.mcp_oauth.local_as mints tokens via POST /oauth/token; "
            "/mcp still requires a Bearer"
        ),
        optional=True,
    )


def _check_mcp_token_exchange(settings: Settings) -> CheckResult | None:
    """Informational tip when any mcp_servers entry uses RFC 8693 OBO (#1319).

    Absent when no server sets ``auth_type: oauth2_token_exchange``.
    """
    servers = list(getattr(settings.integrations, "mcp_servers", None) or [])
    obo = [
        s
        for s in servers
        if str(getattr(s, "auth_type", "") or "").strip().lower() == "oauth2_token_exchange"
    ]
    if not obo:
        return None
    ids = ", ".join(str(getattr(s, "id", "") or "unnamed") for s in obo[:5])
    return CheckResult(
        name="mcp_token_exchange",
        ok=True,
        detail=(
            f"integrations.mcp_servers auth_type=oauth2_token_exchange on [{ids}] "
            "exchanges the inbound Authorization bearer (RFC 8693) before egress; "
            "exchange endpoint is SSRF-checked; missing subject or exchange errors fail closed"
        ),
        optional=True,
    )


def _check_mcp_egress_scrub_pii(settings: Settings) -> CheckResult | None:
    """Mention the MCP egress PII scrub knob when mcp_servers are configured (#2783)."""
    servers = list(getattr(settings.integrations, "mcp_servers", None) or [])
    if not servers:
        return None
    egress = getattr(settings.integrations, "mcp_egress", None)
    default = bool(getattr(egress, "scrub_pii", False))
    scrubbing = [
        str(getattr(s, "id", "") or "unnamed")
        for s in servers
        if (default if getattr(s, "scrub_pii", None) is None else bool(s.scrub_pii))
    ]
    state = f"on for [{', '.join(scrubbing[:5])}]" if scrubbing else "off"
    return CheckResult(
        name="mcp_egress_scrub_pii",
        ok=True,
        detail=(
            f"MCP egress PII scrub is {state}; set integrations.mcp_egress.scrub_pii "
            "(or per-server integrations.mcp_servers[].scrub_pii) to replace PII in "
            "outbound tools/call arguments"
        ),
        optional=True,
    )


def _check_mcp_server_rate_limits(settings: Settings) -> CheckResult | None:
    """Tip when any mcp_servers entry sets per-server rpm/tpm (#1620)."""
    servers = list(getattr(settings.integrations, "mcp_servers", None) or [])
    capped = [
        s
        for s in servers
        if int(getattr(s, "rpm", 0) or 0) > 0 or int(getattr(s, "tpm", 0) or 0) > 0
    ]
    if not capped:
        return None
    parts: list[str] = []
    for server in capped[:5]:
        sid = str(getattr(server, "id", "") or "unnamed")
        rpm = int(getattr(server, "rpm", 0) or 0)
        tpm = int(getattr(server, "tpm", 0) or 0)
        bits = []
        if rpm > 0:
            bits.append(f"rpm={rpm}")
        if tpm > 0:
            bits.append(f"tpm={tpm}")
        parts.append(f"{sid} ({', '.join(bits)})")
    return CheckResult(
        name="mcp_server_rate_limits",
        ok=True,
        detail=(
            "integrations.mcp_servers per-server ceilings on ["
            + ", ".join(parts)
            + "] apply on egress tools/call and tools/list independently of "
            "key-family mcp RPM/TPM (both enforced; tighter wins)"
        ),
        optional=True,
    )


def _check_decision_classifier(settings: Settings) -> CheckResult | None:
    """Informational tip when decision-model complexity classifier is on (#1313).

    Absent when disabled (default). When enabled, remind operators of the
    Ollama ``/v1/systemone`` difficulty hop before heuristic tier pick.
    """
    routing = getattr(settings, "routing", None)
    classifier = getattr(routing, "decision_classifier", None) if routing is not None else None
    if classifier is None or not bool(getattr(classifier, "enabled", False)):
        return None
    from daari.gateway.systemone import explicit_systemone_base

    explicit = explicit_systemone_base(settings)
    if explicit:
        hop = f"{explicit}/v1/systemone"
    else:
        hop = "an Ollama /v1/systemone"
    return CheckResult(
        name="decision_classifier",
        ok=True,
        detail=(
            "routing.decision_classifier.enabled runs "
            f"{hop} difficulty hop before heuristic tier pick; "
            "timeout/failure falls back"
        ),
        optional=True,
    )


def _check_compact_to_fit(settings: Settings) -> CheckResult | None:
    """Informational tip when history compact-to-fit is on (#1349).

    Absent when disabled (default). When enabled, remind operators that
    oldest droppable turns trim before L6 while system/tool payloads stay
    and over-cap history fail-closes oversized.
    """
    routing = getattr(settings, "routing", None)
    compact = getattr(routing, "compact_to_fit", None) if routing is not None else None
    if compact is None or not bool(getattr(compact, "enabled", False)):
        return None
    return CheckResult(
        name="compact_to_fit",
        ok=True,
        detail=(
            "routing.compact_to_fit.enabled trims oldest droppable chat turns "
            "before L6 frontier; system messages and tool-call payloads are kept, "
            "and over-cap history fail-closes oversized. Successful trims record "
            "tokens_before / tokens_after and increment compact_to_fit_tokens_dropped"
        ),
        optional=True,
    )


def _check_stream_fallback_continue(settings: Settings) -> CheckResult | None:
    """Informational tip when midstream stream fallback continue is on (#2305).

    Absent when disabled (default). When enabled, remind operators that
    continuation is text-only and hops after delivered tool_calls fail closed.
    """
    routing = getattr(settings, "routing", None)
    if routing is None or not bool(getattr(routing, "stream_fallback_continue", False)):
        return None
    return CheckResult(
        name="stream_fallback_continue",
        ok=True,
        detail=(
            "routing.stream_fallback_continue is on — midstream continuation after "
            "a dying hop is text-only; after any tool_calls delta was delivered the "
            "hop fails closed with stream_incomplete (no next-tier continue)"
        ),
        optional=True,
    )


def _check_failover_on_http_5xx(settings: Settings) -> CheckResult | None:
    """Informational tip when broad HTTP 5xx failover is on (#2336).

    Absent when disabled (default). When enabled, remind operators that any
    status in 500–599 (including permanent 501 / CDN 522) burns retries.
    """
    upstream = getattr(settings, "upstream", None)
    retry = getattr(upstream, "retry", None) if upstream is not None else None
    if retry is None or not bool(getattr(retry, "failover_on_http_5xx", False)):
        return None
    return CheckResult(
        name="failover_on_http_5xx",
        ok=True,
        detail=(
            "upstream.retry.failover_on_http_5xx is on — any HTTP 500–599 "
            "(incl. 501/522) becomes retryable and failover-eligible, wider than "
            "the default RETRYABLE_STATUS set; permanent 5xx will burn retries"
        ),
        optional=True,
    )


def _check_structured_json_logs(settings: Settings) -> CheckResult | None:
    """Informational tip when gateway logs also go to stdout as JSON (#1431).

    Absent when disabled (default). When enabled, remind operators that
    scrapers should read stdout, not only ``~/.daari/cursor-requests.log``.
    """
    obs = getattr(settings, "observability", None)
    if obs is None or not bool(getattr(obs, "structured_json_logs", False)):
        return None
    return CheckResult(
        name="structured_json_logs",
        ok=True,
        detail=(
            "observability.structured_json_logs emits gateway events as "
            "single-line JSON on stdout (containers/SIEM); "
            "~/.daari/cursor-requests.log is still written"
        ),
        optional=True,
    )


def _check_key_metrics(settings: Settings) -> CheckResult | None:
    """Informational tip when per-key Prometheus labels are on (#2199).

    Absent when disabled (default). When enabled, remind operators about the
    cardinality tradeoff and the overflow cap.
    """
    obs = getattr(settings, "observability", None)
    if obs is None or not bool(getattr(obs, "key_metrics", False)):
        return None
    max_keys = int(getattr(obs, "key_metrics_max_keys", 100) or 100)
    return CheckResult(
        name="key_metrics",
        ok=True,
        detail=(
            f"observability.key_metrics adds a key_id label on request/token/cost "
            f"series (cardinality tradeoff); cap={max_keys} "
            f"(observability.key_metrics_max_keys), further keys share -overflow; "
            f"latency histograms stay key-less"
        ),
        optional=True,
    )


def _check_team_metrics(settings: Settings) -> CheckResult | None:
    """Tip when team_metrics is on but the teams store is empty (#2022).

    Quiet when the flag is off (default) or at least one team exists — the same
    allowlist ``sync_team_metrics_allowlist`` reads from the virtual-key store.
    """
    obs = getattr(settings, "observability", None)
    if obs is None or not bool(getattr(obs, "team_metrics", False)):
        return None
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
        teams = store.list_teams() if hasattr(store, "list_teams") else []
        if teams:
            return None
    except Exception:
        # Store unread — still tip so operators know the flag is on with no teams.
        pass
    return CheckResult(
        name="team_metrics",
        ok=True,
        detail=(
            "observability.team_metrics is on but the virtual-key teams store has "
            "zero teams; every request/error series collapses to team=\"-\" until "
            "you create a team and attach keys (daari keys team-create / "
            "daari keys create --team)"
        ),
        optional=True,
    )


def _check_metrics_scrape(settings: Settings) -> CheckResult | None:
    """Tip when tenant-labeled metrics are on and virtual keys exist (#2805).

    Quiet when key_metrics and team_metrics are both off, when no virtual keys
    exist, or when observability.metrics_token is already set.
    """
    obs = getattr(settings, "observability", None)
    if obs is None:
        return None
    if not (
        bool(getattr(obs, "key_metrics", False)) or bool(getattr(obs, "team_metrics", False))
    ):
        return None
    token = str(getattr(obs, "metrics_token", "") or "").strip()
    if token:
        return None
    try:
        from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

        store = virtual_key_store_from_settings(settings)
        keys = store.list() if hasattr(store, "list") else []
        if not keys:
            return None
    except Exception:
        return None
    return CheckResult(
        name="metrics_scrape",
        ok=True,
        detail=(
            "observability.key_metrics or team_metrics is on and virtual keys "
            "exist; main-port GET /metrics is master-key only. Set "
            "observability.metrics_token so Prometheus can scrape without the "
            "admin key, or bind observability.metrics_port to localhost"
        ),
        optional=True,
    )


def _check_decision_classifier_model(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult | None:
    """Advisory tip when the configured decision model is not in Ollama tags (#1321).

    Quiet when the classifier is off, when Ollama is unreachable (the existing
    ``ollama`` check owns that failure), or when the tag is present
    (``name`` or ``name:tag`` / digest variants).
    """
    routing = getattr(settings, "routing", None)
    classifier = getattr(routing, "decision_classifier", None) if routing is not None else None
    if classifier is None or not bool(getattr(classifier, "enabled", False)):
        return None
    model = str(getattr(classifier, "model", "") or "nimble").strip() or "nimble"
    from daari.gateway.systemone import explicit_systemone_base

    explicit = explicit_systemone_base(settings)
    openai_catalog = bool(explicit)
    base = explicit or settings.ollama.base_url.rstrip("/")
    catalog_url = f"{base}/v1/models" if openai_catalog else f"{base}/api/tags"
    from daari.gateway.systemone import systemone_auth_headers

    headers = systemone_auth_headers(settings)
    own_client = client is None
    http = client or httpx.Client(timeout=5.0)
    try:
        try:
            response = http.get(catalog_url, headers=headers or None)
        except Exception:
            return None
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        rows = data.get("data") if openai_catalog else data.get("models")
        id_key = "id" if openai_catalog else "name"
        names = [str(m.get(id_key) or "") for m in (rows or []) if isinstance(m, dict)]
        present = any(name == model or name.startswith(f"{model}:") for name in names if name)
        if present:
            return None
        if openai_catalog:
            detail = (
                f"routing.decision_classifier.model={model!r} not in the systemone "
                f"upstream at {base} — serve that id on {base}/v1/models before "
                "enabling the systemone difficulty hop "
                "(see routing / decision_classifier docs)"
            )
        else:
            detail = (
                f"routing.decision_classifier.model={model!r} not in Ollama tags at "
                f"{base} — run `ollama pull {model}` before enabling the systemone "
                "difficulty hop (see routing / decision_classifier docs)"
            )
        return CheckResult(
            name="decision_classifier_model",
            ok=False,
            detail=detail,
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_org_cache(
    settings: Settings,
    client: httpx.Client | None,
) -> CheckResult:
    org = settings.enterprise
    if not org.shared_cache_url:
        return CheckResult(
            name="org_cache",
            ok=True,
            detail="disabled (no shared_cache_url configured)",
            optional=True,
        )
    own_client = client is None
    http = client or httpx.Client(timeout=3.0)
    headers: dict[str, str] = {}
    if org.shared_cache_token:
        headers["Authorization"] = f"Bearer {org.shared_cache_token}"
    url = f"{org.shared_cache_url.rstrip('/')}/v1/org-cache/stats"
    try:
        response = http.get(url, headers=headers)
        if response.status_code == 200:
            entries = response.json().get("entries", "unknown")
            return CheckResult(
                name="org_cache",
                ok=True,
                detail=f"reachable at {org.shared_cache_url} ({entries} entries)",
                optional=True,
            )
        return CheckResult(
            name="org_cache",
            ok=False,
            detail=f"unreachable at {org.shared_cache_url} (HTTP {response.status_code})",
            optional=True,
        )
    except Exception as exc:
        return CheckResult(
            name="org_cache",
            ok=False,
            detail=f"unreachable at {org.shared_cache_url}: {exc}",
            optional=True,
        )
    finally:
        if own_client:
            http.close()


def _check_tunnel(
    tunnel_url: str,
    client: httpx.Client | None,
) -> CheckResult:
    normalized = tunnel_url.rstrip("/")
    if not normalized.startswith(("https://", "http://")):
        normalized = f"https://{normalized}"
    own_client = client is None
    http = client or httpx.Client(timeout=8.0)
    try:
        response = http.get(f"{normalized}/health")
        if response.status_code != 200:
            return CheckResult(
                name="tunnel",
                ok=False,
                detail=f"{normalized}/health returned HTTP {response.status_code}",
            )
        return CheckResult(
            name="tunnel",
            ok=True,
            detail=f"reachable at {normalized}",
        )
    except Exception as exc:
        return CheckResult(
            name="tunnel",
            ok=False,
            detail=f"unreachable at {normalized}: {exc}",
        )
    finally:
        if own_client:
            http.close()
