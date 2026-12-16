"""Pre-auth request-header allow/block policy (#1112).

Screens known-bad User-Agents, missing required custom headers, and blocked
X-* values before ``require_api_key`` spends auth work (Portkey startHooks
parity).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp

from daari.gateway.request_log import log_gateway_event

OPEN_HEADER_POLICY_PATHS = frozenset(
    {"/health", "/ready", "/v1/messages/health", "/metrics"}
)


@dataclass(frozen=True)
class HeaderPolicyDecision:
    status_code: int
    code: str
    message: str
    header: str = ""


def header_policy_active(policy: Any) -> bool:
    if policy is None or not bool(getattr(policy, "enabled", False)):
        return False
    required = getattr(policy, "required", None) or []
    deny = getattr(policy, "deny", None) or []
    allow = getattr(policy, "allow", None) or {}
    return bool(required or deny or allow)


def coerce_required_headers(
    raw: list[str] | tuple[str, ...] | None,
) -> tuple[str, ...]:
    """Normalize a required-header list. Empty/None → no overlay (#2511)."""
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError("required_headers must be a list of header names")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        name = str(item).strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return tuple(out)


def required_headers_from_meta(metadata: dict[str, Any] | None) -> tuple[str, ...]:
    """Read ``metadata.required_headers``; missing/empty inherits nothing (#2511)."""
    if not isinstance(metadata, dict):
        return ()
    if "required_headers" not in metadata:
        return ()
    raw = metadata.get("required_headers")
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        return coerce_required_headers(list(raw))
    return ()


_REQUIRED_HEADERS_UNSET = object()


def write_required_headers_to_meta(
    metadata: dict[str, Any],
    *,
    required_headers: list[str] | tuple[str, ...] | None | object = None,
    unset_sentinel: object = _REQUIRED_HEADERS_UNSET,
) -> dict[str, Any]:
    """Mutate and return metadata. Pass ``unset_sentinel`` match to leave alone.

    ``required_headers=None`` or ``[]`` clears the overlay (#2511).
    """
    meta = dict(metadata)
    if required_headers is unset_sentinel:
        return meta
    names = coerce_required_headers(required_headers)  # type: ignore[arg-type]
    if not names:
        meta.pop("required_headers", None)
    else:
        meta["required_headers"] = list(names)
    return meta


def effective_required_headers(
    *,
    global_required: list[str] | tuple[str, ...] | None = None,
    team_required: list[str] | tuple[str, ...] | None = None,
    key_required: list[str] | tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Union of global + team + key; later layers cannot drop earlier ones (#2511)."""
    out: list[str] = []
    seen: set[str] = set()
    for group in (global_required, team_required, key_required):
        for name in coerce_required_headers(
            list(group) if group is not None else None
        ):
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(name)
    return tuple(out)


def evaluate_required_header_names(
    names: list[str] | tuple[str, ...] | None,
    headers: Mapping[str, str],
) -> HeaderPolicyDecision | None:
    """Return ``header_required`` when any listed header is missing/empty."""
    normalized = {str(k).lower(): str(v) for k, v in headers.items()}
    for name in coerce_required_headers(list(names) if names is not None else None):
        key = name.lower()
        value = (normalized.get(key) or "").strip()
        if not value:
            return HeaderPolicyDecision(
                status_code=400,
                code="header_required",
                message=f"Required header {name!r} is missing or empty.",
                header=key,
            )
    return None


def evaluate_header_policy(
    policy: Any, headers: Mapping[str, str]
) -> HeaderPolicyDecision | None:
    """Return a deny decision, or None when the request is allowed."""
    if not bool(getattr(policy, "enabled", False)):
        return None

    required_decision = evaluate_required_header_names(
        getattr(policy, "required", None) or [], headers
    )
    if required_decision is not None:
        return required_decision

    normalized = {str(k).lower(): str(v) for k, v in headers.items()}

    for rule in getattr(policy, "deny", None) or []:
        header = str(getattr(rule, "header", "") or "").strip().lower()
        if not header:
            continue
        value = normalized.get(header, "")
        exact = getattr(rule, "exact", None)
        if exact is not None and str(exact) != "":
            if value == str(exact):
                return HeaderPolicyDecision(
                    status_code=403,
                    code="header_denied",
                    message=f"Header {header!r} is blocked by policy.",
                    header=header,
                )
        pattern = getattr(rule, "regex", None)
        if pattern:
            try:
                if re.search(str(pattern), value):
                    return HeaderPolicyDecision(
                        status_code=403,
                        code="header_denied",
                        message=f"Header {header!r} is blocked by policy.",
                        header=header,
                    )
            except re.error:
                # Malformed patterns are a doctor warning; fail closed only when
                # the rule itself is well-formed and matches.
                continue

    allow = getattr(policy, "allow", None) or {}
    for name, allowed in allow.items():
        key = str(name).strip().lower()
        if not key:
            continue
        if key not in normalized:
            continue
        value = normalized[key]
        allowed_values = {str(item) for item in (allowed or [])}
        if value not in allowed_values:
            return HeaderPolicyDecision(
                status_code=403,
                code="header_not_allowed",
                message=f"Header {key!r} value is not on the allowlist.",
                header=key,
            )

    return None


def header_policy_response(decision: HeaderPolicyDecision) -> JSONResponse:
    return JSONResponse(
        status_code=decision.status_code,
        content={
            "error": {
                "message": decision.message,
                "type": "header_policy_error",
                "code": decision.code,
            }
        },
    )


def record_header_policy_deny(
    app: Any, *, path: str, decision: HeaderPolicyDecision, settings: Any
) -> None:
    metrics = getattr(getattr(app.state, "ctx", None), "metrics", None)
    if metrics is not None and hasattr(metrics, "record_reject"):
        metrics.record_reject("header_policy")
    log_gateway_event(
        "header_policy_deny",
        {
            "path": path,
            "code": decision.code,
            "header": decision.header,
            "status_code": decision.status_code,
        },
    )
    try:
        from daari.enterprise.postgres_audit import audit_log_from_settings

        audit_log_from_settings(settings).record(
            actor="anonymous",
            role="system",
            action="header_policy.deny",
            detail={
                "path": path,
                "code": decision.code,
                "header": decision.header,
            },
        )
    except Exception:
        pass


class HeaderPolicyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, policy: Any, settings: Any) -> None:
        super().__init__(app)
        self.policy = policy
        self.settings = settings

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path in OPEN_HEADER_POLICY_PATHS:
            return await call_next(request)
        decision = evaluate_header_policy(self.policy, request.headers)
        if decision is None:
            return await call_next(request)
        record_header_policy_deny(
            request.app, path=path, decision=decision, settings=self.settings
        )
        from daari.observability.preauth_spend import mark_preauth_refusal

        mark_preauth_refusal(request)
        return header_policy_response(decision)


def install_header_policy(app: Any, settings: Any) -> None:
    """Register header policy outside auth so scrapers never spend VK/SSO work."""
    policy = getattr(getattr(settings, "server", None), "header_policy", None)
    if not header_policy_active(policy):
        return
    app.add_middleware(HeaderPolicyMiddleware, policy=policy, settings=settings)
