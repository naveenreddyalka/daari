"""Client-facing gateway error text that never leaks registered secrets (#412)."""

from __future__ import annotations

from typing import Any

import httpx

from daari.security.secret_refs import redact_secrets


def safe_detail(exc_or_text: BaseException | str, *, prefix: str = "") -> str:
    """Redact registered secrets from an exception message or plain string."""
    text = exc_or_text if isinstance(exc_or_text, str) else str(exc_or_text)
    return redact_secrets(f"{prefix}{text}")


def _upstream_host(exc: BaseException) -> str:
    request = getattr(exc, "request", None)
    url = getattr(request, "url", None)
    host = getattr(url, "host", None) if url is not None else None
    if host:
        return str(host)
    return "upstream"


def summarize_upstream_failure(exc: BaseException) -> str:
    """Provider + status (or error class) — never raw URLs or response bodies."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = getattr(getattr(exc, "response", None), "status_code", "?")
        return f"{_upstream_host(exc)} returned HTTP {status}"
    if isinstance(exc, httpx.RequestError):
        return f"request to {_upstream_host(exc)} failed ({type(exc).__name__})"
    cause = exc.__cause__ or exc.__context__
    if isinstance(cause, (httpx.HTTPStatusError, httpx.RequestError)):
        return summarize_upstream_failure(cause)
    return str(exc)


def routing_failure_detail(exc: BaseException) -> str:
    """503 `Routing failed:` detail for gateway catch-alls."""
    return safe_detail(summarize_upstream_failure(exc), prefix="Routing failed: ")


def _exception_chain(exc: BaseException):
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        cause = current.__cause__
        current = cause if isinstance(cause, BaseException) else None


def is_upstream_overload(exc: BaseException) -> bool:
    """True when the terminal cause is HTTP 429 or 529 (circuit-breaker overload)."""
    from daari.router.retry import status_of

    return any(status_of(item) in {429, 529} for item in _exception_chain(exc))


def overload_retry_after_seconds(exc: BaseException) -> int:
    """Upstream ``Retry-After`` when present, otherwise one second."""
    from daari.router.retry import retry_after_seconds

    for item in _exception_chain(exc):
        seconds = retry_after_seconds(item)
        if seconds:
            return max(1, int(seconds))
    return 1


def overload_json_response(exc: BaseException, *, anthropic: bool = False):
    """Typed overload envelope, or None when this failure is not overload."""
    if not is_upstream_overload(exc):
        return None
    from fastapi.responses import JSONResponse

    message = routing_failure_detail(exc)
    headers = {"Retry-After": str(overload_retry_after_seconds(exc))}
    if anthropic:
        return JSONResponse(
            status_code=529,
            content={
                "type": "error",
                "error": {"type": "overloaded_error", "message": message},
            },
            headers=headers,
        )
    return JSONResponse(
        status_code=503,
        content={"error": {"type": "server_is_overloaded", "message": message}},
        headers=headers,
    )


def overload_stream_frame(exc: BaseException, *, anthropic: bool = False) -> str | None:
    """SSE error frame for a terminal overload, or None for other failures."""
    if not is_upstream_overload(exc):
        return None
    import json

    message = routing_failure_detail(exc)
    if anthropic:
        payload = {
            "type": "error",
            "error": {"type": "overloaded_error", "message": message},
        }
        return f"event: error\ndata: {json.dumps(payload)}\n\n"
    payload = {"error": {"type": "server_is_overloaded", "message": message}}
    return "data: " + json.dumps(payload) + "\n\n"


def request_deadline_response(exc: BaseException):
    """504 JSON body that names the request deadline."""
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=504,
        content={
            "error": {
                "type": "request_deadline_exceeded",
                "message": str(exc),
                "deadline_seconds": getattr(exc, "deadline_seconds", None),
            }
        },
    )


def backend_unavailable_message(exc: BaseException) -> str:
    return safe_detail(exc)


_CHAT_PREVIOUS_RESPONSE_ID = (
    "`previous_response_id` is not supported on /v1/chat/completions. "
    "Use /v1/responses, which supports chaining, or send the earlier turns in messages."
)
_MESSAGES_PREVIOUS_RESPONSE_ID = (
    "`previous_response_id` is not supported on /v1/messages. "
    "Continue a stored response on /v1/responses, which supports chaining, "
    "or send the earlier turns in messages."
)


def previous_response_id_error_body(value: object, *, anthropic: bool) -> dict | None:
    """Error envelope when chat or Messages is asked to chain (#2420).

    JSON null and an omitted field are ``None`` and are not a chain request.
    Any other value, including an empty string, is refused before routing.
    """
    if value is None:
        return None
    if anthropic:
        return {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "message": _MESSAGES_PREVIOUS_RESPONSE_ID,
            },
        }
    return {
        "error": {
            "message": _CHAT_PREVIOUS_RESPONSE_ID,
            "type": "invalid_request_error",
            "param": "previous_response_id",
            "code": "unsupported_parameter",
        }
    }


def previous_response_id_rejected(value: object, *, anthropic: bool):
    """400 JSON response for :func:`previous_response_id_error_body`, or None."""
    content = previous_response_id_error_body(value, anthropic=anthropic)
    if content is None:
        return None
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=400, content=content)


# Anthropic linked-billing refusal codes (customer-paid never falls back) (#2403).
_LINKED_BILLING_ERROR_CODES = frozenset(
    {
        "user_profile_billing_not_authorized",
        "user_profile_not_billable",
        "linked_organization_spend_limit_reached",
    }
)


def linked_billing_refusal_response(exc: BaseException):
    """Pass through Anthropic linked-billing refusals verbatim (#2403).

    Returns a JSONResponse when the exception chain carries an HTTPStatusError
    whose body names a known linked-billing ``error.details.error_code``.
    Otherwise ``None`` so callers keep their generic routing failure path.
    """
    from fastapi.responses import JSONResponse

    for item in _exception_chain(exc):
        if not isinstance(item, httpx.HTTPStatusError):
            continue
        response = getattr(item, "response", None)
        if response is None:
            continue
        status = getattr(response, "status_code", None)
        if not isinstance(status, int) or status < 400:
            continue
        body: Any = None
        json_fn = getattr(response, "json", None)
        if callable(json_fn):
            try:
                body = json_fn()
            except Exception:
                body = None
        if not isinstance(body, dict):
            continue
        error = body.get("error")
        if not isinstance(error, dict):
            continue
        details = error.get("details")
        code = ""
        if isinstance(details, dict):
            code = str(details.get("error_code") or "").strip()
        if not code:
            code = str(error.get("code") or "").strip()
        if code not in _LINKED_BILLING_ERROR_CODES:
            continue
        return JSONResponse(status_code=status, content=body)
    return None
