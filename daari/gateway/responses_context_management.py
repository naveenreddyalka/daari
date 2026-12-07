"""Honor OpenRouter ``context_management`` on Responses (#2464).

Compaction entries engage on-box compact-to-fit for local/cached legs.
Unknown shapes stay on the sampling bag for L6 passthrough and surface a
``daari_meta.warning`` locally instead of 500ing.
"""

from __future__ import annotations

from typing import Any

from daari.gateway.internal import InternalRequest
from daari.gateway.request_log import log_gateway_event
from daari.router.compact_to_fit import compact_messages, estimate_tokens


def _entries(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def compaction_threshold(context_management: Any) -> int | None:
    """Return the first positive compact_threshold, if any."""
    for row in _entries(context_management):
        if row.get("type") != "compaction":
            continue
        raw = row.get("compact_threshold")
        if isinstance(raw, bool) or not isinstance(raw, int):
            continue
        if raw > 0:
            return raw
    return None


def unknown_context_management_types(context_management: Any) -> list[str]:
    known = {"compaction"}
    found: list[str] = []
    for row in _entries(context_management):
        kind = row.get("type")
        if not isinstance(kind, str) or kind in known:
            continue
        if kind not in found:
            found.append(kind)
    return found


def apply_responses_context_management(
    request: InternalRequest,
    *,
    metrics: Any | None = None,
) -> InternalRequest:
    """Enable per-request compact-to-fit when compaction is requested."""
    cm = getattr(request.sampling, "context_management", None)
    if not cm:
        return request

    unknown = unknown_context_management_types(cm)
    if unknown:
        note = (
            "context_management unsupported locally: "
            + ",".join(unknown)
            + " (forwarded on L6)"
        )
        request.meta.context_management_warning = note
        log_gateway_event(
            "responses_context_management_unsupported",
            {"types": unknown},
        )

    threshold = compaction_threshold(cm)
    if threshold is None:
        return request

    compacted, before, after = compact_messages(
        request.messages,
        enabled=True,
        max_messages=max(len(request.messages), 1),
        max_tokens=threshold,
    )
    if after >= before:
        return request

    result = request.model_copy(deep=True)
    result.messages = compacted
    tokens_before = estimate_tokens(request.messages)
    tokens_after = estimate_tokens(compacted)
    detail = {
        "messages_before": before,
        "messages_after": after,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
    }
    result.meta.compact_to_fit = detail
    # Preserve any unsupported-shape warning across the copy.
    if request.meta.context_management_warning:
        result.meta.context_management_warning = request.meta.context_management_warning
    hook = getattr(metrics, "record_compact_to_fit_applied", None) if metrics else None
    if callable(hook):
        hook(tokens_dropped=max(0, tokens_before - tokens_after))
    log_gateway_event("responses_context_management_compact", detail)
    return result
