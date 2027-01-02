from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from daari.auth.rate_limit import (
    RATELIMIT_WARNING_HEADER,
    RateLimiter,
    build_rate_limiter,
    estimate_audio_upload_tokens,
    estimate_request_tokens,
    request_model,
    should_buffer_body_for_rate_limit,
)
from daari.auth.postgres_virtual_keys import (
    PostgresBackendUnavailable,
    virtual_key_store_from_settings,
)
from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.gateway.anthropic import AnthropicGatewayAdapter
from daari.gateway.mcp import MCPGatewayAdapter
from daari.gateway.ollama_compat import OllamaCompatGatewayAdapter
from daari.gateway.openai import create_gateway_router
from daari.gateway.request_log import configure_request_log
from daari.gateway.responses import ResponsesGatewayAdapter
from daari.router.router import AppContext
from daari.server.auth import extract_api_key, resolve_auth, store_enforces_auth


def _mark_preauth(request: Request) -> None:
    from daari.observability.preauth_spend import mark_preauth_refusal

    mark_preauth_refusal(request)


def _metrics_token_matches(supplied: str, settings: Settings) -> bool:
    if not supplied:
        return False
    raw = getattr(getattr(settings, "observability", None), "metrics_token", "") or ""
    if not raw:
        return False
    from daari.security.secret_refs import current_secret
    from daari.server.auth import master_key_matches

    token = current_secret(str(raw)) or ""
    return bool(token) and master_key_matches(supplied, token)


def _refuse_tenant_metrics_scrape(request: Request, settings: Settings, claims) -> JSONResponse:
    from daari.enterprise.postgres_audit import audit_log_from_settings

    audit_log_from_settings(settings).record(
        actor=claims.client_id or claims.key_id or "unknown",
        role="key",
        action="auth.metrics_forbidden",
        detail={"key_id": claims.key_id, "path": request.url.path},
    )
    metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
    if metrics is not None and hasattr(metrics, "record_reject"):
        metrics.record_reject("metrics_forbidden")
    return JSONResponse(
        status_code=403,
        content={
            "error": {
                "type": "authorization_error",
                "code": "metrics_forbidden",
                "message": (
                    "GET /metrics requires the master key or "
                    "observability.metrics_token."
                ),
            }
        },
    )


def _notify_key_locked(
    settings: Settings,
    *,
    prefix: str,
    failures: int,
    retry_after: int,
    redis: object | None,
) -> None:
    """Best-effort signed webhook; never delays the 429."""
    import threading

    def _send() -> None:
        try:
            from daari.auth.key_lockout_alerts import notify_key_locked

            notify_key_locked(
                settings,
                prefix=prefix,
                failures=failures,
                retry_after=retry_after,
                redis=redis,
            )
        except Exception:
            return

    threading.Thread(target=_send, daemon=True).start()


def _postgres_unavailable_response(detail: str = "") -> JSONResponse:
    message = "Postgres control-plane store is unreachable."
    if detail:
        message = f"{message} ({detail})"
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "type": "service_unavailable",
                "code": "postgres_unavailable",
                "message": message,
            }
        },
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings.load()
    # Issue #288: resolve secret:// config values once, before anything can
    # read them. A failed ref is fatal — the daemon must not start half-keyed.
    from daari.security.secret_refs import resolve_settings_secrets

    resolve_settings_secrets(resolved)
    from daari.security.at_rest import configure_at_rest
    from daari.security.offline_mode import configure_offline_mode_from_settings

    configure_at_rest(
        key=resolved.security.at_rest_key,
        previous_key=resolved.security.at_rest_key_previous,
    )
    configure_offline_mode_from_settings(resolved)
    configure_request_log(
        max_bytes=resolved.observability.request_log_max_bytes,
        backups=resolved.observability.request_log_backups,
        structured_json_logs=resolved.observability.structured_json_logs,
        otlp_logs=resolved.observability.otlp_logs,
        backend=resolved.observability.request_log.backend,
        postgres_url=resolved.observability.postgres_url,
    )
    vk_store: VirtualKeyStore | None = None
    if resolved.server.virtual_keys.enabled:
        vk_store = virtual_key_store_from_settings(resolved)  # type: ignore[assignment]
    from daari.server.auth import ResolveGraceCache

    resolve_grace_cache = ResolveGraceCache()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.ctx = AppContext.from_settings(resolved)
        app.state.ctx.virtual_key_store = vk_store
        from daari.security.at_rest import set_decrypt_failure_hook
        from daari.security.offline_mode import set_offline_egress_refused_hook

        set_decrypt_failure_hook(app.state.ctx.metrics.record_at_rest_decrypt_failure)
        set_offline_egress_refused_hook(app.state.ctx.metrics.record_offline_egress_refused)
        if bool(getattr(resolved.observability, "team_metrics", False)):
            from daari.observability.metrics import sync_team_metrics_allowlist

            sync_team_metrics_allowlist(app.state.ctx.metrics, vk_store)
        if bool(getattr(resolved.observability, "key_metrics", False)):
            app.state.ctx.metrics.configure_key_metrics(
                enabled=True,
                max_keys=int(
                    getattr(resolved.observability, "key_metrics_max_keys", 100) or 100
                ),
            )
        app.state.ctx.rate_limiter = getattr(app.state, "rate_limiter", None)
        app.state.ctx.router.rate_limiter = app.state.ctx.rate_limiter
        from daari.providers.mcp_egress import wire_mcp_egress_rate_limiters

        wire_mcp_egress_rate_limiters(app.state.ctx.providers, app.state.ctx.rate_limiter)
        from daari.gateway.boundaries import startup_warnings
        from daari.gateway.request_log import log_gateway_event

        for warning in startup_warnings(resolved):
            log_gateway_event("startup_warning", {"message": warning})
        app.state.ctx.start_org_learning_sync()
        app.state.ctx.start_backend_health()
        app.state.ctx.start_retention_sweep()
        from daari.enterprise.postgres_audit import audit_log_from_settings
        from daari.gateway.pg_pool import close_postgres_pools, configure_postgres_pool
        from daari.observability.budget_alerts import BudgetAlerter
        from daari.observability.key_expiry_alerts import KeyExpiryAlerter

        obs = resolved.observability
        configure_postgres_pool(
            min_size=int(getattr(obs, "postgres_pool_min", 1) or 1),
            max_size=int(getattr(obs, "postgres_pool_max", 4) or 4),
        )
        cache = resolved.cache
        redis_url = ""
        redis_timeout = 2.0
        if getattr(cache, "backend", "disk") == "redis":
            redis_url = getattr(cache, "redis_url", "") or ""
            redis_timeout = float(getattr(cache, "redis_timeout_seconds", 2.0) or 2.0)
        audit = audit_log_from_settings(resolved)
        app.state.budget_alerter = BudgetAlerter(
            webhook_url=resolved.alerts.budget_webhook_url,
            thresholds=tuple(resolved.alerts.budget_thresholds),
            member_thresholds=tuple(resolved.alerts.member_budget_thresholds),
            webhook_secret=resolved.alerts.budget_webhook_secret,
            webhook_secret_previous=resolved.alerts.budget_webhook_secret_previous,
            audit=audit,
            metrics=app.state.ctx.metrics,
            redis_url=redis_url,
            redis_timeout_seconds=redis_timeout,
        )
        app.state.key_expiry_alerter = KeyExpiryAlerter(
            webhook_url=resolved.alerts.key_expiry_webhook_url,
            webhook_secret=resolved.alerts.key_expiry_webhook_secret,
            webhook_secret_previous=resolved.alerts.key_expiry_webhook_secret_previous,
            warn_days=int(resolved.alerts.key_expiry_warn_days or 14),
            audit=audit,
            metrics=app.state.ctx.metrics,
            redis_url=redis_url,
            redis_timeout_seconds=redis_timeout,
        )
        app.state.shutting_down = False
        app.state.budget_alert_tasks = set()
        # Wire interactive load probe, then resume unfinished batches (#443/#444).
        batch_store = getattr(app.state.ctx, "batch_store", None)
        limiter = getattr(app.state, "rate_limiter", None)
        if batch_store is not None and limiter is not None:
            batch_store.idle_probe = limiter.interactive_load
        if batch_store is not None:

            def _make_execute(job_id: str):
                async def execute_one(item_body: dict) -> dict:
                    from daari.gateway.openai import _execute_batch_item

                    job = batch_store.get(job_id)
                    gov = job.governance if job is not None else None
                    endpoint = job.endpoint if job is not None else None
                    return await _execute_batch_item(
                        app.state.ctx,
                        item_body,
                        endpoint=endpoint,
                        governance=gov,
                        rate_limiter=limiter,
                    )

                return execute_one

            batch_store.resume_incomplete_with(_make_execute)
        metrics_stop = None
        metrics_port = int(getattr(obs, "metrics_port", 0) or 0)
        if obs.prometheus and metrics_port > 0:
            from daari.gateway.request_log import log_gateway_event
            from daari.observability.metrics_listen import start_metrics_listener

            bound, metrics_stop = await start_metrics_listener(
                app, host="127.0.0.1", port=metrics_port
            )
            log_gateway_event(
                "metrics_listener",
                {"host": "127.0.0.1", "port": bound},
            )
            app.state.metrics_listen_port = bound
        from daari.server.config_reload import install_sighup_reload

        remove_sighup = install_sighup_reload(app)
        try:
            yield
        finally:
            from daari.server.shutdown import (
                BUDGET_ALERT_DRAIN_TIMEOUT_SECONDS,
                await_budget_alert_tasks,
                begin_shutdown,
            )

            begin_shutdown(app)
            if remove_sighup is not None:
                remove_sighup()
            await await_budget_alert_tasks(app, timeout=BUDGET_ALERT_DRAIN_TIMEOUT_SECONDS)
            if metrics_stop is not None:
                await metrics_stop()
            await app.state.ctx.stop_backend_health()
            await app.state.ctx.stop_org_learning_sync()
            await app.state.ctx.stop_retention_sweep()
            await app.state.ctx.aclose_upstream_clients()
            ledger = getattr(getattr(app.state.ctx, "router", None), "usage_ledger", None)
            closer = getattr(ledger, "close", None)
            if callable(closer):
                closer()
            close_postgres_pools()

    app = FastAPI(title="daari", version="0.1.0", lifespan=lifespan)
    app.state.virtual_key_store = vk_store
    app.state.resolve_grace_cache = resolve_grace_cache
    app.state.rate_limiter = build_rate_limiter(resolved)
    from daari.observability.budget_reserve import BudgetReservationLedger

    app.state.budget_reservations = BudgetReservationLedger()
    from daari.auth.invalid_key_throttle import build_auth_throttle
    from daari.auth.key_lockout import build_key_lockout
    from daari.gateway.responses_job_cancel import configure_job_cancel_store
    from daari.gateway.systemone import configure_systemone_breaker_store
    from daari.router.breaker_redis import configure_breaker_redis_store

    app.state.auth_throttle = build_auth_throttle(resolved)
    app.state.key_lockout = build_key_lockout(resolved)
    configure_systemone_breaker_store(resolved)
    configure_breaker_redis_store(resolved)
    configure_job_cancel_store(resolved)

    cors_origins = [origin.strip() for origin in resolved.server.cors_origins if origin.strip()]
    cors_allow_headers = "Authorization, Content-Type, x-api-key, X-Daari-Meta"
    cors_allow_methods = "GET, POST, PUT, PATCH, DELETE, OPTIONS"

    if cors_origins or resolved.server.security_headers:

        @app.middleware("http")
        async def cors_and_security_headers(request: Request, call_next):
            origin = (request.headers.get("origin") or "").strip()
            if cors_origins and request.method == "OPTIONS" and origin in cors_origins:
                from fastapi.responses import Response

                preflight = Response(status_code=204)
                preflight.headers["Access-Control-Allow-Origin"] = origin
                preflight.headers["Access-Control-Allow-Methods"] = cors_allow_methods
                preflight.headers["Access-Control-Allow-Headers"] = cors_allow_headers
                preflight.headers["Access-Control-Max-Age"] = "600"
                preflight.headers["Vary"] = "Origin"
                if resolved.server.security_headers:
                    preflight.headers.setdefault("X-Content-Type-Options", "nosniff")
                    preflight.headers.setdefault("X-Frame-Options", "DENY")
                    preflight.headers.setdefault("Referrer-Policy", "no-referrer")
                return preflight

            response = await call_next(request)
            if cors_origins and origin in cors_origins:
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
            if resolved.server.security_headers:
                response.headers.setdefault("X-Content-Type-Options", "nosniff")
                response.headers.setdefault("X-Frame-Options", "DENY")
                response.headers.setdefault("Referrer-Policy", "no-referrer")
            return response

    @app.middleware("http")
    async def bind_x_request_id(request: Request, call_next):
        """Resolve once per request; echo on every response (#965, #977, #978)."""
        from daari.gateway.request_id import (
            bind_request_id,
            reset_request_id,
            resolve_request_id,
        )

        request_id = resolve_request_id(request.headers)
        request.state.request_id = request_id
        token = bind_request_id(request_id)
        from daari.observability.preauth_spend import (
            bind_preauth_refusal,
            reset_preauth_refusal,
        )

        preauth_token = bind_preauth_refusal(False)
        try:
            response = await call_next(request)
            response.headers.setdefault("X-Request-ID", request_id)
            return response
        finally:
            reset_preauth_refusal(preauth_token)
            reset_request_id(token)

    if resolved.observability.otel:

        @app.middleware("http")
        async def otel_trace_context(request: Request, call_next):
            """Extract inbound W3C traceparent; reply with traceresponse (#485 / #1682)."""
            from daari.observability.otel import (
                apply_traceresponse_header,
                extract_inbound_context,
                reset_inbound_context,
            )

            token = extract_inbound_context(request.headers)
            try:
                response = await call_next(request)
                apply_traceresponse_header(response)
                return response
            finally:
                reset_inbound_context(token)

    master_keys = resolved.server.master_keys()
    if len(master_keys) > 1:
        from daari.enterprise.postgres_audit import audit_log_from_settings

        audit_log_from_settings(resolved).record(
            actor="daari",
            role="system",
            action="auth.master_key_overlap",
            detail={"count": len(master_keys)},
        )
    # Auth middleware runs when a master key is set OR virtual keys exist /
    # are enabled (so newly created keys are enforced without restart... we
    # check the store on each request).
    auth_active = bool(master_keys) or resolved.server.virtual_keys.enabled
    if auth_active:
        # Probes stay open: orchestrators can't attach API keys (issue #105).
        # /metrics follows server.api_key (F3): open only when master unset
        # AND no virtual-key enforcement required — keep previous behavior:
        # when master_key set, /metrics needs auth; when only VK store, open.
        open_paths = {
            "/health",
            "/ready",
            "/v1/messages/health",
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-authorization-server",
            "/oauth/token",
            "/oauth/revoke",
            "/v1/mcp/registry.json",
            # Anthropic signs deliveries; no daari API key (#1875).
            "/v1/daari/webhooks/anthropic/org",
        }
        if not master_keys:
            open_paths.add("/metrics")
        cors_allow = {origin.strip() for origin in resolved.server.cors_origins if origin.strip()}

        @app.middleware("http")
        async def require_api_key(request: Request, call_next):
            if request.url.path in open_paths:
                return await call_next(request)
            # Browser CORS preflight never carries Authorization (#938).
            if (
                cors_allow
                and request.method == "OPTIONS"
                and (request.headers.get("origin") or "").strip() in cors_allow
            ):
                return await call_next(request)
            # When no master key and the VK store is empty, stay open so
            # local single-user installs aren't suddenly locked out.
            # Unreachable Postgres VK still enforces auth (fail-closed, #1652).
            store: VirtualKeyStore | None = getattr(request.app.state, "virtual_key_store", None)
            has_virtual = store_enforces_auth(store)
            if not master_keys and not has_virtual:
                return await call_next(request)

            supplied = extract_api_key(request.headers)
            if (
                request.method == "GET"
                and request.url.path == "/metrics"
                and _metrics_token_matches(supplied, resolved)
            ):
                return await call_next(request)
            from daari.server.auth import master_key_matches

            grace_ttl = float(getattr(resolved.auth, "resolve_grace_ttl_s", 0.0) or 0.0)
            grace_cache = getattr(request.app.state, "resolve_grace_cache", None)
            # Unreachable Postgres VK: fail closed unless master matches or
            # opt-in resolve grace can still serve a cached key (#1652/#2163).
            if (
                store is not None
                and getattr(store, "unreachable", False)
                and not master_key_matches(supplied, master_keys)
                and grace_ttl <= 0
            ):
                return _postgres_unavailable_response(
                    getattr(store, "_unreach_detail", "") or "virtual_keys"
                )
            try:
                claims = resolve_auth(
                    supplied,
                    master_key=master_keys,
                    store=store,
                    grace_cache=grace_cache,
                    grace_ttl_s=grace_ttl,
                )
            except PostgresBackendUnavailable as exc:
                return _postgres_unavailable_response(exc.detail or str(exc.store))
            if claims is not None and getattr(claims, "grace_served", False):
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event(
                    "auth_grace_served",
                    {
                        "key_id": claims.key_id,
                        "grace_ttl_s": grace_ttl,
                    },
                )
                metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
                if metrics is not None and hasattr(metrics, "record_auth_grace_served"):
                    metrics.record_auth_grace_served()
                elif metrics is not None and hasattr(metrics, "record_soft_warning"):
                    metrics.record_soft_warning("auth_grace")
            if claims is None and supplied and resolved.integrations.mcp_oauth.local_as:
                from daari.gateway.mcp_oauth import verify_access_token

                claims = verify_access_token(
                    supplied,
                    resolved,
                    master_key=master_keys,
                    store=store,
                )
            if claims is None and resolved.enterprise.sso.enabled and supplied:
                # Verified OIDC/HMAC SSO bearers are control-plane only
                # (/v1/daari/*, /v1/org-learning/*). Inference must use an
                # IdP-minted virtual key so budgets/allowlists apply (#1103).
                try:
                    from daari.enterprise.sso import verify_access_token

                    sso_claims = verify_access_token(supplied, resolved.enterprise.sso)
                except Exception:
                    sso_claims = None
                if sso_claims is not None:
                    path = request.url.path
                    control_plane = path.startswith("/v1/daari/") or path.startswith(
                        "/v1/org-learning/"
                    )
                    if control_plane:
                        request.state.sso_claims = sso_claims
                        return await call_next(request)
                    from daari.enterprise.postgres_audit import audit_log_from_settings

                    subject = str(sso_claims.get("sub") or "sso")
                    audit_log_from_settings(resolved).record(
                        actor=subject,
                        role="sso",
                        action="auth.sso_key_required",
                        detail={"path": path, "sub": subject},
                    )
                    _mark_preauth(request)
                    return JSONResponse(
                        status_code=401,
                        content={
                            "error": {
                                "type": "authentication_error",
                                "code": "sso_key_required",
                                "message": (
                                    "SSO access tokens are control-plane only. "
                                    "Mint a virtual key via POST /v1/daari/sso/session "
                                    "and use that key for inference."
                                ),
                            }
                        },
                    )
            if claims is not None and claims.kind == "expired":
                from daari.enterprise.postgres_audit import audit_log_from_settings

                expires_at = (
                    claims.virtual_key.expires_at if claims.virtual_key is not None else None
                )
                audit_log_from_settings(resolved).record(
                    actor=claims.client_id or claims.key_id or "unknown",
                    role="key",
                    action="auth.key_expired",
                    detail={"key_id": claims.key_id, "expires_at": expires_at},
                )
                _mark_preauth(request)
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": {
                            "type": "authentication_error",
                            "code": "key_expired",
                            "message": "Virtual API key has expired.",
                        }
                    },
                )
            if claims is not None and claims.kind == "insufficient_scope":
                from daari.enterprise.postgres_audit import audit_log_from_settings
                from daari.gateway.mcp_oauth import AUDIT_TOKEN_DENIED

                audit_log_from_settings(resolved).record(
                    actor=claims.client_id or claims.key_id or "anonymous",
                    role="mcp_oauth",
                    action=AUDIT_TOKEN_DENIED,
                    detail={
                        "reason": "insufficient_scope",
                        "path": request.url.path,
                    },
                )
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "type": "authorization_error",
                            "code": "insufficient_scope",
                            "message": "Access token is missing the required mcp scope.",
                        }
                    },
                )
            if claims is None:
                from daari.auth.invalid_key_throttle import client_ip_from_request
                from daari.enterprise.audit import record_invalid_key, record_auth_throttled
                from daari.enterprise.postgres_audit import audit_log_from_settings

                throttle = getattr(request.app.state, "auth_throttle", None)
                client_ip = client_ip_from_request(request)
                audit = audit_log_from_settings(resolved)
                if throttle is not None:
                    decision = throttle.check(client_ip)
                    if not decision.allowed:
                        metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
                        if metrics is not None and hasattr(metrics, "record_reject"):
                            metrics.record_reject("auth_throttled")
                        omit_ip = bool(
                            getattr(
                                getattr(resolved.security, "audit", None),
                                "omit_client_ip",
                                False,
                            )
                        )
                        record_auth_throttled(
                            audit,
                            client_ip=client_ip,
                            failures=decision.failures,
                            retry_after=decision.retry_after,
                            omit_client_ip=omit_ip,
                        )
                        _mark_preauth(request)
                        from daari.auth.rate_limit import rate_limited_by_headers

                        throttle_headers = {
                            "Retry-After": str(max(1, decision.retry_after)),
                            **rate_limited_by_headers(kind="auth_throttled"),
                        }
                        return JSONResponse(
                            status_code=429,
                            content={
                                "error": {
                                    "type": "rate_limit_error",
                                    "code": "auth_throttled",
                                    "message": (
                                        "Too many invalid API key attempts from this "
                                        "address. Retry later."
                                    ),
                                }
                            },
                            headers=throttle_headers,
                        )
                    throttle.record_failure(client_ip)
                lockout = getattr(request.app.state, "key_lockout", None)
                if lockout is not None:
                    locked = lockout.check(supplied, client_ip=client_ip)
                    if not locked.allowed:
                        metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
                        if metrics is not None and hasattr(metrics, "record_reject"):
                            metrics.record_reject("auth_key_locked")
                        from daari.enterprise.audit import record_auth_key_locked

                        record_auth_key_locked(
                            audit,
                            prefix=locked.prefix,
                            failures=locked.failures,
                            retry_after=locked.retry_after,
                        )
                        _mark_preauth(request)
                        _notify_key_locked(
                            resolved,
                            prefix=locked.prefix,
                            failures=locked.failures,
                            retry_after=locked.retry_after,
                            redis=getattr(lockout, "redis", None),
                        )
                        from daari.auth.rate_limit import rate_limited_by_headers

                        lockout_headers = {
                            "Retry-After": str(max(1, locked.retry_after)),
                            **rate_limited_by_headers(kind="key_lockout"),
                        }
                        return JSONResponse(
                            status_code=429,
                            content={
                                "error": {
                                    "type": "rate_limit_error",
                                    "code": "auth_key_locked",
                                    "message": (
                                        "Too many invalid API key attempts for this "
                                        "key. Retry later."
                                    ),
                                }
                            },
                            headers=lockout_headers,
                        )
                    lockout.record_failure(supplied, client_ip=client_ip)
                record_invalid_key(
                    audit,
                    supplied=supplied,
                    path=request.url.path,
                )
                _mark_preauth(request)
                if request.url.path == "/mcp" and (
                    resolved.integrations.mcp_oauth.protected_resource
                    or resolved.integrations.mcp_oauth.local_as
                ):
                    from daari.gateway.mcp_oauth import mcp_oauth_challenge_response

                    return mcp_oauth_challenge_response(resolved, request=request)
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": {
                            "type": "authentication_error",
                            "message": "Invalid or missing daari API key.",
                        }
                    },
                )
            if (
                claims.kind == "virtual"
                and request.method == "GET"
                and request.url.path == "/metrics"
            ):
                return _refuse_tenant_metrics_scrape(request, resolved, claims)
            budget_response_headers: dict[str, str] = {}
            member_alert: dict | None = None
            # Optional X-Daari-Team selection with membership enforcement (#1107).
            if claims.kind == "virtual" and claims.virtual_key is not None and store is not None:
                from daari.server.auth import (
                    apply_selected_team,
                    resolve_team_header,
                )

                try:
                    selected, team_err = resolve_team_header(request.headers, claims, store)
                except PostgresBackendUnavailable as exc:
                    return _postgres_unavailable_response(exc.detail or str(exc.store))
                if team_err is not None:
                    from daari.enterprise.postgres_audit import audit_log_from_settings

                    audit_log_from_settings(resolved).record(
                        actor=claims.client_id or claims.key_id or "unknown",
                        role="key",
                        action="auth.team_selection_denied",
                        detail={
                            "key_id": claims.key_id,
                            "code": team_err.get("code"),
                            "header": request.headers.get("x-daari-team"),
                        },
                    )
                    return JSONResponse(
                        status_code=403,
                        content={"error": team_err},
                    )
                if selected:
                    apply_selected_team(claims, selected, store)
                # Per-key / per-team client IP allowlist (#2144).
                from daari.auth.invalid_key_throttle import client_ip_from_request
                from daari.auth.ip_access import client_ip_allowed, denial_body as ip_denial_body
                from daari.enterprise.audit import record_ip_not_allowed
                from daari.enterprise.postgres_audit import audit_log_from_settings
                from daari.gateway.request_log import log_gateway_event

                key = claims.virtual_key
                team_id = getattr(claims, "selected_team_id", None) or getattr(
                    key, "team_id", None
                )
                team_row = store.get_team(team_id) if team_id else None
                key_ips = getattr(key, "allowed_ips", None)
                team_ips = (
                    getattr(team_row, "allowed_ips", None) if team_row is not None else None
                )
                if key_ips is not None or team_ips is not None:
                    client_ip = client_ip_from_request(request)
                    if not client_ip_allowed(
                        client_ip, key_ips=key_ips, team_ips=team_ips
                    ):
                        metrics = getattr(
                            getattr(request.app.state, "ctx", None), "metrics", None
                        )
                        if metrics is not None and hasattr(metrics, "record_reject"):
                            metrics.record_reject("ip_not_allowed")
                        omit_ip = bool(
                            getattr(
                                getattr(resolved.security, "audit", None),
                                "omit_client_ip",
                                False,
                            )
                        )
                        record_ip_not_allowed(
                            audit_log_from_settings(resolved),
                            key_id=claims.key_id,
                            team_id=team_id,
                            client_ip=client_ip,
                            omit_client_ip=omit_ip,
                        )
                        log_gateway_event(
                            "ip_not_allowed",
                            {
                                "key_id": claims.key_id,
                                "team_id": team_id,
                                "client_ip": None if omit_ip else client_ip,
                                "path": request.url.path,
                            },
                        )
                        return JSONResponse(
                            status_code=403,
                            content=ip_denial_body(client_ip="" if omit_ip else client_ip),
                        )
                # Per-key / per-team required headers overlay (#2511).
                # Effective set is union(global, team, key); global also runs
                # pre-auth via HeaderPolicyMiddleware when enabled.
                from daari.server.header_policy import (
                    OPEN_HEADER_POLICY_PATHS,
                    effective_required_headers,
                    evaluate_required_header_names,
                    header_policy_response,
                    record_header_policy_deny,
                )

                if request.url.path not in OPEN_HEADER_POLICY_PATHS:
                    global_policy = getattr(
                        getattr(resolved, "server", None), "header_policy", None
                    )
                    global_required = (
                        list(getattr(global_policy, "required", None) or [])
                        if global_policy is not None
                        and bool(getattr(global_policy, "enabled", False))
                        else []
                    )
                    team_required = (
                        getattr(team_row, "required_headers", ())
                        if team_row is not None
                        else ()
                    )
                    key_required = getattr(key, "required_headers", ()) or ()
                    required = effective_required_headers(
                        global_required=global_required,
                        team_required=team_required,
                        key_required=key_required,
                    )
                    if required:
                        decision = evaluate_required_header_names(
                            required, request.headers
                        )
                        if decision is not None:
                            record_header_policy_deny(
                                request.app,
                                path=request.url.path,
                                decision=decision,
                                settings=resolved,
                            )
                            return header_policy_response(decision)
            ledger = None
            statuses: list = []
            model_budget_before: list = []
            budget_alert_model = ""
            team = None
            team_ids: list = []
            app_groups: list = []
            app_group_cids: dict[str, list[str]] = {}
            client = ""
            pricing = None
            fallback = 0.002
            # Discovery / estimation stay open after a spend cliff (#2395).
            _budget_path = request.url.path.rstrip("/") or "/"
            budget_exempt = (
                request.method == "GET"
                and (
                    _budget_path
                    in {
                        "/v1/models",
                        "/v1/audio/transcriptions/models",
                        "/v1/rerank/models",
                        "/v1/budget",
                    }
                    or _budget_path.startswith("/v1/models/")
                )
            ) or (
                request.method == "POST"
                and _budget_path == "/v1/messages/count_tokens"
            )
            if claims.kind == "virtual" and claims.virtual_key is not None and store is not None:
                if hasattr(store, "app_groups_for_member") and not getattr(
                    claims, "app_group_id", None
                ):
                    try:
                        _vk_tid = claims.selected_team_id or getattr(
                            claims.virtual_key, "team_id", None
                        )
                        _early_groups = store.app_groups_for_member(
                            key_id=getattr(claims.virtual_key, "key_id", None),
                            team_id=_vk_tid,
                        )
                        if _early_groups:
                            claims.app_group_id = _early_groups[0].app_group_id
                    except Exception:
                        pass
                # Per-key frontier budget, charged to the key that caused the
                # spend. Billing against global spend let one key exhaust every
                # other key's allowance (#158). The global cap still applies
                # separately as an outer ceiling in the router.
                ctx = getattr(request.app.state, "ctx", None)
                ledger = getattr(getattr(ctx, "router", None), "usage_ledger", None)
                if ledger is not None and getattr(ledger, "enabled", False):
                    from daari.auth.budgets import (
                        budget_error,
                        budget_status,
                        tightest_request_window,
                        tightest_window,
                    )
                    from daari.gateway.budget_headers import (
                        BUDGET_DEGRADED_HEADER,
                        BUDGET_WARNING_HEADER,
                        QUOTA_REQUESTS_LIMIT_HEADER,
                        QUOTA_REQUESTS_REMAINING_HEADER,
                        QUOTA_REQUESTS_WARNING_HEADER,
                        budget_headers,
                        retry_after_seconds,
                    )

                    client = claims.client_id or claims.key_id or ""
                    pricing = getattr(resolved, "pricing", None)
                    fallback = float(resolved.usage.frontier_price_per_1k_tokens or 0.002)
                    key = claims.virtual_key
                    # Drop expired temporary boosts and audit once (#936).
                    prune = getattr(store, "prune_key_budget_boosts", None)
                    if callable(prune) and key is not None:
                        expired = prune(key.key_id)
                        if expired:
                            from daari.enterprise.postgres_audit import audit_log_from_settings

                            audit_log_from_settings(resolved).record(
                                actor="gateway",
                                role="system",
                                action="budget.boost.expire",
                                detail={
                                    "scope": "key",
                                    "key_id": key.key_id,
                                    "expired": expired,
                                },
                            )
                            # Refresh key so budget_status sees pruned metadata.
                            refreshed = (
                                store.get_key(key.key_id) if hasattr(store, "get_key") else None
                            )
                            if refreshed is not None:
                                key = refreshed
                                claims.virtual_key = refreshed
                    try:
                        team = store.get_team(key.team_id) if key is not None else None
                        if claims.selected_team_id:
                            team = store.get_team(claims.selected_team_id) or team
                        team_ids = (
                            store.team_client_ids(team.team_id) if team is not None else []
                        )
                        app_groups = (
                            store.app_groups_for_member(
                                key_id=getattr(key, "key_id", None) if key is not None else None,
                                team_id=team.team_id if team is not None else None,
                            )
                            if hasattr(store, "app_groups_for_member")
                            else []
                        )
                        app_group_cids = (
                            {
                                g.app_group_id: store.app_group_client_ids(g.app_group_id)
                                for g in app_groups
                            }
                            if app_groups and hasattr(store, "app_group_client_ids")
                            else {}
                        )
                        if app_groups and not getattr(claims, "app_group_id", None):
                            claims.app_group_id = app_groups[0].app_group_id
                    except PostgresBackendUnavailable as exc:
                        return _postgres_unavailable_response(exc.detail or str(exc.store))
                    statuses = budget_status(
                        key,
                        team,
                        ledger,
                        client_id=client,
                        team_client_ids=team_ids,
                        pricing=pricing,
                        fallback_per_1k=fallback,
                        app_groups=app_groups,
                        app_group_client_ids=app_group_cids,
                    )
                    # Snapshot model_max_budget windows before spend so threshold
                    # crossings page the same webhook as key/team caps (#1807).
                    alerter_pre = getattr(request.app.state, "budget_alerter", None)
                    if (
                        alerter_pre is not None
                        and getattr(alerter_pre, "enabled", False)
                        and key is not None
                    ):
                        from daari.auth.budgets import (
                            effective_model_max_budget,
                            model_max_budget_status,
                        )
                        from daari.observability.budget_alerts import model_from_body

                        if effective_model_max_budget(key, team):
                            raw_model_body = b""
                            if request.method in {"POST", "PUT", "PATCH"}:
                                raw_model_body = await request.body()
                            budget_alert_model = model_from_body(raw_model_body)
                            if budget_alert_model:
                                model_budget_before = model_max_budget_status(
                                    budget_alert_model,
                                    key,
                                    team,
                                    ledger,
                                    client_id=client,
                                    team_client_ids=team_ids,
                                    pricing=pricing,
                                    fallback_per_1k=fallback,
                                )
                    degrade_snap = getattr(ledger, "budget_degrade_snapshot", None)
                    if callable(degrade_snap):
                        snap = degrade_snap()
                        if snap.get("degraded"):
                            mode = str(snap.get("degrade_mode") or "soft_allow")
                            budget_response_headers[BUDGET_DEGRADED_HEADER] = mode
                    exceeded = next((status for status in statuses if status.exceeded), None)
                    if exceeded is not None and not budget_exempt:
                        # #319: the 402 carries the same budget headers as a 2xx
                        # (remaining 0) plus Retry-After from the window reset.
                        headers = budget_headers(exceeded)
                        headers["Retry-After"] = str(retry_after_seconds(exceeded))
                        err_kwargs: dict = {
                            "client_id": client,
                            "window": exceeded.window,
                            "spend": exceeded.spend,
                            "scope": exceeded.scope,
                        }
                        if exceeded.app_group_id is not None:
                            err_kwargs["app_group_id"] = exceeded.app_group_id
                        if exceeded.quota == "requests":
                            err_kwargs["quota"] = "requests"
                            err_kwargs["spend_requests"] = int(exceeded.spend)
                            err_kwargs["limit_requests"] = int(exceeded.limit)
                        metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
                        if metrics is not None and hasattr(metrics, "record_reject"):
                            kind = "request_quota" if exceeded.quota == "requests" else "budget"
                            metrics.record_reject(kind)
                        from daari.enterprise.audit import record_budget_exceeded
                        from daari.enterprise.postgres_audit import audit_log_from_settings

                        record_budget_exceeded(
                            audit_log_from_settings(resolved),
                            key_id=getattr(key, "key_id", None) if key is not None else None,
                            team_id=getattr(team, "team_id", None) if team is not None else None,
                            scope=str(getattr(exceeded, "scope", None) or ""),
                            window=str(getattr(exceeded, "window", None) or ""),
                            remaining=getattr(exceeded, "remaining", None),
                            limit=getattr(exceeded, "limit", None),
                            quota=str(getattr(exceeded, "quota", None) or "") or None,
                        )
                        return JSONResponse(
                            status_code=402,
                            content={"error": budget_error(**err_kwargs)},
                            headers=headers,
                        )
                    soft_ratio = float(getattr(resolved.frontier, "soft_budget_ratio", 0.8) or 0.0)
                    tightest = tightest_window(statuses)
                    if tightest is not None:
                        usd_soft = tightest.in_soft_band(soft_ratio)
                        budget_response_headers = budget_headers(tightest, soft=usd_soft)
                        if usd_soft:
                            request.state.budget_soft = True
                    request_tightest = tightest_request_window(statuses)
                    if request_tightest is not None:
                        # Keep USD window/scope headers when both quotas apply.
                        budget_response_headers[QUOTA_REQUESTS_REMAINING_HEADER] = str(
                            int(request_tightest.remaining)
                        )
                        budget_response_headers[QUOTA_REQUESTS_LIMIT_HEADER] = str(
                            int(request_tightest.limit)
                        )
                        if tightest is None:
                            budget_response_headers.update(budget_headers(request_tightest))
                        if request_tightest.in_soft_band(soft_ratio):
                            budget_response_headers[QUOTA_REQUESTS_WARNING_HEADER] = "soft"
                            request.state.request_quota_soft = True
                    member_thresholds = tuple(
                        getattr(
                            getattr(request.app.state, "budget_alerter", None),
                            "member_thresholds",
                            (),
                        )
                        or ()
                    )
                    if (
                        member_thresholds
                        and team is not None
                        and key is not None
                        and float(getattr(key, "user_daily_usd_cap", 0.0) or 0) > 0
                    ):
                        from daari.observability.budget_alerts import user_id_from_body

                        raw_user_body = b""
                        if request.method in {"POST", "PUT", "PATCH"}:
                            raw_user_body = await request.body()
                        member_user = user_id_from_body(raw_user_body)
                        spend_fn = getattr(ledger, "frontier_spend_usd_for_user", None)
                        if member_user and callable(spend_fn):
                            try:
                                before_member = float(
                                    spend_fn(
                                        client,
                                        member_user,
                                        window="day",
                                        pricing=pricing,
                                        fallback_per_1k=fallback,
                                    )
                                    or 0.0
                                )
                            except Exception:
                                before_member = None
                            if before_member is not None:
                                member_alert = {
                                    "user_id": member_user,
                                    "before": before_member,
                                    "limit": float(key.user_daily_usd_cap),
                                }
            request.state.auth_claims = claims
            request.state.budget_statuses = statuses
            request.state.budget_soft_ratio = float(
                getattr(resolved.frontier, "soft_budget_ratio", 0.8) or 0.0
            )
            # Throttled last_used_at stamp for virtual keys (#1545).
            from daari.observability.preauth_spend import is_preauth_refusal

            if (
                claims is not None
                and getattr(claims, "kind", None) == "virtual"
                and getattr(claims, "key_id", None)
                and store is not None
                and hasattr(store, "touch_last_used")
                and not is_preauth_refusal()
            ):
                try:
                    store.touch_last_used(str(claims.key_id))
                except Exception:
                    pass

            reservation_id: str | None = None
            reserve_ledger = getattr(request.app.state, "budget_reservations", None)
            budgets_cfg = getattr(resolved, "budgets", None)
            if (
                bool(getattr(budgets_cfg, "reserve_in_flight", False))
                and claims is not None
                and claims.kind == "virtual"
                and claims.virtual_key is not None
                and statuses
                and reserve_ledger is not None
                and ledger is not None
                and not budget_exempt
            ):
                from daari.observability.budget_reserve import admission_reserve_amount

                raw_body = b""
                if request.method in {"POST", "PUT", "PATCH"}:
                    raw_body = await request.body()
                payload: dict = {}
                if raw_body:
                    try:
                        parsed = json.loads(raw_body)
                        if isinstance(parsed, dict):
                            payload = parsed
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        payload = {}
                model_name = request_model(payload)
                tier_hdr = request.headers.get("x-daari-tier")
                estimate = admission_reserve_amount(
                    payload,
                    model=model_name,
                    settings=resolved,
                    pricing=pricing,
                    fallback_per_1k=fallback,
                    tier_header=tier_hdr,
                )
                usd_windows = [
                    (
                        status.scope,
                        (
                            client
                            if status.scope == "key"
                            else (team.team_id if team is not None else client)
                        ),
                        status.window.duration,
                        float(status.spend),
                        float(status.limit),
                    )
                    for status in statuses
                    if status.quota == "usd"
                ]
                if usd_windows:
                    held = reserve_ledger.try_reserve(windows=usd_windows, amount=estimate)
                    if held is None:
                        metrics = getattr(
                            getattr(request.app.state, "ctx", None), "metrics", None
                        )
                        if metrics is not None and hasattr(
                            metrics, "record_budget_reservation_denied"
                        ):
                            metrics.record_budget_reservation_denied()
                        # Pick the tightest USD window for the 402 shape.
                        exceeded = min(
                            (s for s in statuses if s.quota == "usd"),
                            key=lambda s: float(s.remaining),
                            default=None,
                        )
                        if exceeded is None:
                            exceeded = next(s for s in statuses if s.quota == "usd")
                        headers = budget_headers(exceeded)
                        headers["Retry-After"] = str(retry_after_seconds(exceeded))
                        from daari.enterprise.audit import record_budget_exceeded
                        from daari.enterprise.postgres_audit import audit_log_from_settings

                        record_budget_exceeded(
                            audit_log_from_settings(resolved),
                            key_id=getattr(key, "key_id", None) if key is not None else None,
                            team_id=getattr(team, "team_id", None)
                            if team is not None
                            else None,
                            scope=str(getattr(exceeded, "scope", None) or ""),
                            window=str(getattr(exceeded, "window", None) or ""),
                            remaining=getattr(exceeded, "remaining", None),
                            limit=getattr(exceeded, "limit", None),
                            quota="usd",
                        )
                        return JSONResponse(
                            status_code=402,
                            content={
                                "error": budget_error(
                                    client_id=client,
                                    window=exceeded.window,
                                    spend=exceeded.spend,
                                    scope=exceeded.scope,
                                    limit_usd=exceeded.limit,
                                )
                            },
                            headers=headers,
                        )
                    reservation_id = held.reservation_id

            def _release_reservation() -> None:
                nonlocal reservation_id
                if reservation_id and reserve_ledger is not None:
                    reserve_ledger.release(reservation_id)
                    reservation_id = None

            try:
                response = await call_next(request)
            except Exception:
                _release_reservation()
                raise

            # Hold the reservation through streaming body consumption (#2198).
            if reservation_id and hasattr(response, "body_iterator"):
                original_iter = response.body_iterator

                async def _releasing_body():
                    try:
                        async for chunk in original_iter:
                            yield chunk
                    finally:
                        _release_reservation()

                response.body_iterator = _releasing_body()
            else:
                _release_reservation()

            extra_budget_headers = getattr(request.state, "budget_response_headers", None)
            if extra_budget_headers:
                budget_response_headers.update(extra_budget_headers)
            if budget_response_headers and 200 <= response.status_code < 300:
                for header, value in budget_response_headers.items():
                    response.headers.setdefault(header, value)
                metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
                if (
                    budget_response_headers.get(QUOTA_REQUESTS_WARNING_HEADER) == "soft"
                    and metrics is not None
                    and hasattr(metrics, "record_soft_warning")
                ):
                    metrics.record_soft_warning("request_quota")
                elif (
                    budget_response_headers.get(BUDGET_WARNING_HEADER) == "soft"
                    and metrics is not None
                    and hasattr(metrics, "record_soft_warning")
                ):
                    metrics.record_soft_warning("budget")
            alerter = getattr(request.app.state, "budget_alerter", None)
            if (
                alerter is not None
                and getattr(alerter, "enabled", False)
                and claims.kind == "virtual"
                and claims.virtual_key is not None
                and store is not None
                and ledger is not None
            ):
                after = budget_status(
                    claims.virtual_key,
                    team,
                    ledger,
                    client_id=client,
                    team_client_ids=team_ids,
                    pricing=pricing,
                    fallback_per_1k=fallback,
                    app_groups=app_groups,
                    app_group_client_ids=app_group_cids,
                )
                after_model: list = []
                if budget_alert_model:
                    from daari.auth.budgets import model_max_budget_status

                    after_model = model_max_budget_status(
                        budget_alert_model,
                        claims.virtual_key,
                        team,
                        ledger,
                        client_id=client,
                        team_client_ids=team_ids,
                        pricing=pricing,
                        fallback_per_1k=fallback,
                    )
                import asyncio

                from daari.server.shutdown import track_budget_alert_task

                track_budget_alert_task(
                    request.app,
                    asyncio.create_task(
                        asyncio.to_thread(
                            alerter.notify,
                            list(statuses) + list(model_budget_before),
                            list(after) + list(after_model),
                            key=claims.virtual_key,
                            team=team,
                        )
                    ),
                )
            if (
                member_alert
                and alerter is not None
                and getattr(alerter, "enabled", False)
                and team is not None
                and claims.virtual_key is not None
                and ledger is not None
            ):
                spend_fn = getattr(ledger, "frontier_spend_usd_for_user", None)
                if callable(spend_fn):
                    try:
                        after_member = float(
                            spend_fn(
                                client,
                                member_alert["user_id"],
                                window="day",
                                pricing=pricing,
                                fallback_per_1k=fallback,
                            )
                            or 0.0
                        )
                    except Exception:
                        after_member = None
                    if after_member is not None:
                        import asyncio

                        from daari.server.shutdown import track_budget_alert_task

                        track_budget_alert_task(
                            request.app,
                            asyncio.create_task(
                                asyncio.to_thread(
                                    alerter.notify_member,
                                    member_alert["before"],
                                    after_member,
                                    key=claims.virtual_key,
                                    team=team,
                                    user_id=member_alert["user_id"],
                                    limit_usd=member_alert["limit"],
                                )
                            ),
                        )
            return response

    open_rate_paths = {
        "/health",
        "/ready",
        "/v1/messages/health",
        "/metrics",
        "/v1/daari/stats",
        "/v1/daari/webhooks/anthropic/org",
    }
    # Batch/files admin traffic must not look like interactive load (#444).
    non_interactive_prefixes = ("/v1/batches", "/v1/files")

    @app.middleware("http")
    async def enforce_rate_limits(request: Request, call_next):
        if request.url.path in open_rate_paths:
            return await call_next(request)
        limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
        if limiter is None:
            return await call_next(request)

        payload: dict = {}
        raw = b""
        if should_buffer_body_for_rate_limit(request.method):
            raw = await request.body()
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        payload = parsed
                except (json.JSONDecodeError, UnicodeDecodeError):
                    payload = {}
            model = request_model(payload)
            tokens = estimate_request_tokens(payload)
            if request.url.path in (
                "/v1/audio/transcriptions",
                "/v1/audio/translations",
                "/v1/images/edits",
                "/v1/images/variations",
            ):
                audio_tokens = estimate_audio_upload_tokens(
                    raw, request.headers.get("content-type", "")
                )
                if audio_tokens is not None:
                    tokens = audio_tokens
        else:
            # GET/HEAD/OPTIONS: never buffer a body for TPM (#939).
            model = "daari"
            tokens = 0
        claims = getattr(request.state, "auth_claims", None)
        if claims is None:
            store = getattr(request.app.state, "virtual_key_store", None)
            grace_ttl = float(getattr(resolved.auth, "resolve_grace_ttl_s", 0.0) or 0.0)
            try:
                claims = resolve_auth(
                    extract_api_key(request.headers),
                    master_key=master_keys,
                    store=store,
                    grace_cache=getattr(request.app.state, "resolve_grace_cache", None),
                    grace_ttl_s=grace_ttl,
                )
            except PostgresBackendUnavailable as exc:
                return _postgres_unavailable_response(exc.detail or str(exc.store))
        virtual = getattr(claims, "virtual_key", None) if claims is not None else None
        key_id = (getattr(claims, "key_id", None) if claims is not None else None) or (
            "master" if getattr(claims, "kind", None) == "master" else "anonymous"
        )
        rpm = int(getattr(virtual, "rpm", 0) or 0) or None
        tpm = int(getattr(virtual, "tpm", 0) or 0) or None
        rpd = int(getattr(virtual, "rpd", 0) or 0) or None
        user_rpd = int(getattr(virtual, "user_rpd", 0) or 0) or None
        tpd = int(getattr(virtual, "tpd", 0) or 0) or None
        user_tpd = int(getattr(virtual, "user_tpd", 0) or 0) or None
        from daari.auth.end_user import end_user_from_payload

        named_user = end_user_from_payload(payload)
        from daari.auth.rate_families import family_limits_from_key, rate_limit_family

        family = rate_limit_family(request.url.path)
        fam_rpm, fam_tpm = family_limits_from_key(virtual, family)
        team_id = getattr(virtual, "team_id", None) if virtual is not None else None
        selected = getattr(claims, "selected_team_id", None) if claims is not None else None
        if selected:
            team_id = selected
        team_rpm = None
        team_tpm = None
        team_rpd = None
        team_tpd = None
        team = None
        if team_id:
            store = getattr(request.app.state, "virtual_key_store", None)
            team = (
                store.get_team(team_id)
                if store is not None and hasattr(store, "get_team")
                else None
            )
            if team is not None:
                team_rpm = int(getattr(team, "rpm", 0) or 0) or None
                team_tpm = int(getattr(team, "tpm", 0) or 0) or None
                team_rpd = int(getattr(team, "rpd", 0) or 0) or None
                team_tpd = int(getattr(team, "tpd", 0) or 0) or None
        # Retired models 410 before RPM/in-flight admission so a 429 cannot mask them (#1701).
        ctx = getattr(request.app.state, "ctx", None)
        settings = getattr(ctx, "settings", None) if ctx is not None else None
        if settings is not None:
            from daari.gateway.model_access import reject_retired_model

            if getattr(request.state, "auth_claims", None) is None and claims is not None:
                request.state.auth_claims = claims
            retired = reject_retired_model(request, model, settings)
            if retired is not None:
                from daari.gateway.speech import local_tts_keeps_openai_speech_id

                speech_path = request.url.path == "/v1/audio/speech" or request.url.path.startswith(
                    "/v1/audio/speech/"
                )
                if not (
                    speech_path and local_tts_keeps_openai_speech_id(settings, model)
                ):
                    return retired
        # Router virtual-model daily skips must share this key_id (#2240).
        request.state.rate_limit_key_id = key_id
        decision = limiter.check(
            key_id=key_id,
            model=model,
            tokens=tokens,
            rpm=rpm,
            tpm=tpm,
            team_id=team_id,
            team_rpm=team_rpm,
            team_tpm=team_tpm,
            rpd=rpd,
            team_rpd=team_rpd,
            tpd=tpd,
            team_tpd=team_tpd,
            family=family,
            family_rpm=fam_rpm or None,
            family_tpm=fam_tpm or None,
            user_id=named_user or None,
            user_rpd=user_rpd,
            user_tpd=user_tpd,
        )
        if not decision.allowed:
            metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
            if metrics is not None and hasattr(metrics, "record_reject"):
                from daari.auth.rate_limit import rate_limit_metric_kind

                metrics.record_reject(rate_limit_metric_kind(decision.scope))
            scope = decision.scope or "rate"
            bucket = decision.bucket or ""
            if bucket.startswith("family:"):
                message = f"{bucket} {scope} limit exceeded."
            else:
                message = f"{scope} limit exceeded."
            ctx = getattr(request.app.state, "ctx", None)
            settings = getattr(ctx, "settings", None) if ctx is not None else None
            if settings is not None:
                from daari.enterprise.audit import record_rate_limit_exceeded
                from daari.enterprise.postgres_audit import audit_log_from_settings

                record_rate_limit_exceeded(
                    audit_log_from_settings(settings),
                    key_id=str(key_id) if key_id else None,
                    team_id=str(team_id) if team_id else None,
                    model=model,
                    scope=scope,
                    bucket=bucket or None,
                    remaining=int(getattr(decision, "remaining", 0) or 0),
                    limit=int(getattr(decision, "limit", 0) or 0),
                )
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "type": "rate_limit_error",
                        "message": message,
                    }
                },
                headers=decision.headers(),
            )

        soft_ratio = 0.8
        ctx = getattr(request.app.state, "ctx", None)
        settings = getattr(ctx, "settings", None) if ctx is not None else None
        if settings is not None:
            soft_ratio = float(
                getattr(getattr(settings, "frontier", None), "soft_budget_ratio", 0.8) or 0.0
            )
        rate_soft = decision.in_soft_band(soft_ratio)
        if rate_soft:
            request.state.rate_limit_soft = True

        from daari.auth.virtual_keys import (
            admission_priority_for,
            admission_priority_outcome,
            resolve_request_admission_priority,
        )
        from daari.gateway.request_log import log_gateway_event

        vk_settings = getattr(getattr(settings, "server", None), "virtual_keys", None)
        allow_boost = bool(
            getattr(vk_settings, "allow_request_priority_boost", False) if vk_settings else False
        )
        header_priority = request.headers.get("x-daari-priority") or request.headers.get(
            "X-Daari-Priority"
        )
        baseline_team = team
        baseline_priority = admission_priority_for(virtual, baseline_team)
        effective_priority, priority_warning, priority_changed = (
            resolve_request_admission_priority(
                virtual,
                baseline_team,
                header=header_priority,
                allow_boost=allow_boost,
            )
        )
        if priority_warning:
            request.state.admission_priority_warning = priority_warning
        if priority_changed:
            log_gateway_event(
                "admission_priority",
                {
                    "from": baseline_priority,
                    "to": effective_priority,
                    "header": (header_priority or "").strip().lower() or None,
                    "key_id": str(key_id) if key_id else None,
                },
            )
        metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
        if metrics is not None and hasattr(metrics, "record_admission_priority"):
            metrics.record_admission_priority(
                admission_priority_outcome(
                    header=header_priority,
                    baseline=baseline_priority,
                    effective=effective_priority,
                    warning=priority_warning,
                    changed=priority_changed,
                )
            )

        slot = await limiter.acquire(priority=effective_priority)
        if not slot.allowed:
            metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
            if metrics is not None and hasattr(metrics, "record_reject"):
                metrics.record_reject("concurrency")
            ctx = getattr(request.app.state, "ctx", None)
            settings = getattr(ctx, "settings", None) if ctx is not None else None
            if settings is not None:
                from daari.enterprise.audit import record_concurrency_exceeded
                from daari.enterprise.postgres_audit import audit_log_from_settings

                record_concurrency_exceeded(
                    audit_log_from_settings(settings),
                    key_id=str(key_id) if key_id else None,
                    team_id=str(team_id) if team_id else None,
                    model=model,
                    scope="concurrency",
                    remaining=int(getattr(slot, "remaining", 0) or 0),
                    limit=int(getattr(slot, "limit", 0) or 0),
                )
            headers = slot.headers()
            headers.setdefault("Retry-After", str(limiter.retry_after_seconds))
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "type": "rate_limit_error",
                        "message": "In-flight concurrency limit exceeded.",
                    }
                },
                headers=headers,
            )

        from daari.auth.virtual_keys import _max_in_flight_from_meta

        gauge_leases: list[tuple[str, int, str]] = []
        key_mif = 0
        if virtual is not None:
            key_mif = int(getattr(virtual, "max_in_flight", 0) or 0) or _max_in_flight_from_meta(
                getattr(virtual, "metadata", None)
            )
        if key_mif > 0:
            gauge_leases.append((f"inflight:key:{key_id}", key_mif, "key_concurrency"))
        team_mif = 0
        if team is not None:
            team_mif = int(getattr(team, "max_in_flight", 0) or 0) or _max_in_flight_from_meta(
                getattr(team, "metadata", None)
            )
        if team_id and team_mif > 0:
            gauge_leases.append((f"inflight:team:{team_id}", team_mif, "team_concurrency"))
        _map_rpm, _map_tpm, model_mif, _map_rpd, _map_tpd = limiter.resolve_model_limits(model)
        if model_mif > 0:
            gauge_leases.append((f"inflight:model:{model}", model_mif, "model_concurrency"))
        gauge_decision, held_gauges = limiter.try_acquire_gauges(gauge_leases)
        if not gauge_decision.allowed:
            await limiter.release()
            metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
            reject_kind = gauge_decision.bucket or "key_concurrency"
            if metrics is not None and hasattr(metrics, "record_reject"):
                metrics.record_reject(reject_kind)
            ctx = getattr(request.app.state, "ctx", None)
            settings = getattr(ctx, "settings", None) if ctx is not None else None
            if settings is not None:
                from daari.enterprise.audit import record_concurrency_exceeded
                from daari.enterprise.postgres_audit import audit_log_from_settings

                record_concurrency_exceeded(
                    audit_log_from_settings(settings),
                    key_id=str(key_id) if key_id else None,
                    team_id=str(team_id) if team_id else None,
                    model=model,
                    scope=reject_kind,
                    remaining=int(getattr(gauge_decision, "remaining", 0) or 0),
                    limit=int(getattr(gauge_decision, "limit", 0) or 0),
                )
            headers = gauge_decision.headers()
            headers.setdefault("Retry-After", str(limiter.retry_after_seconds))
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "type": "rate_limit_error",
                        "message": "In-flight concurrency limit exceeded.",
                    }
                },
                headers=headers,
            )

        path = request.url.path
        track_interactive = not path.startswith(non_interactive_prefixes)
        if track_interactive:
            limiter.begin_interactive()
        try:
            response = await call_next(request)
        finally:
            if track_interactive:
                limiter.end_interactive()
            limiter.release_gauges(held_gauges)
            await limiter.release()
        # Prefer the tightest binding limit among RPM/TPM and scoped concurrency.
        binding = decision
        if gauge_decision.limit > 0 and (
            binding.limit <= 0 or gauge_decision.remaining < binding.remaining
        ):
            binding = gauge_decision
        # Soft is orthogonal to which binding wins limit/remaining/scope (#1617).
        soft_headers = binding.headers(soft=rate_soft)
        for header, value in soft_headers.items():
            response.headers.setdefault(header, value)
        if soft_headers.get(RATELIMIT_WARNING_HEADER) == "soft":
            metrics = getattr(getattr(request.app.state, "ctx", None), "metrics", None)
            if metrics is not None and hasattr(metrics, "record_soft_warning"):
                from daari.auth.rate_limit import rate_limit_metric_kind

                # Attribute to the limiter dial that crossed soft, not the
                # tighter concurrency gauge that may win remaining headers (#2096).
                metrics.record_soft_warning(rate_limit_metric_kind(decision.scope))
        priority_warning = getattr(request.state, "admission_priority_warning", None)
        if priority_warning:
            from daari.gateway.cost_headers import WARNING_HEADER

            existing = response.headers.get(WARNING_HEADER) or ""
            if priority_warning not in existing:
                response.headers[WARNING_HEADER] = (
                    f"{existing}; {priority_warning}" if existing else priority_warning
                )
        return response

    app.include_router(create_gateway_router())
    app.include_router(AnthropicGatewayAdapter().router())
    app.include_router(MCPGatewayAdapter().router())
    from daari.gateway.mcp_proxy import build_mcp_proxy_router

    app.include_router(build_mcp_proxy_router())
    from daari.gateway.mcp_registry import build_mcp_registry_router

    app.include_router(build_mcp_registry_router(resolved))
    from daari.gateway.mcp_oauth import mcp_oauth_routes_enabled

    if mcp_oauth_routes_enabled(resolved):
        from daari.gateway.mcp_oauth import (
            build_mcp_oauth_router,
            configure_revocation_store,
        )

        configure_revocation_store(resolved)
        app.include_router(build_mcp_oauth_router(resolved))
    app.include_router(OllamaCompatGatewayAdapter().router())
    app.include_router(ResponsesGatewayAdapter().router())
    # Outside auth: screen headers before require_api_key (#1112).
    from daari.server.header_policy import install_header_policy

    install_header_policy(app, resolved)
    from daari.server.gzip_json import install_gzip_json

    install_gzip_json(app)
    # Outermost: reject oversized bodies before rate-limit buffering (#933).
    from daari.server.body_limit import install_body_size_limit

    install_body_size_limit(app, resolved)
    # Outside body limit so late stream headers are still stripped (#2427).
    from daari.server.include_daari_headers import install_omit_daari_headers

    install_omit_daari_headers(app, resolved)
    return app
