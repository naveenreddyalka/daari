"""Convert InternalRequest to Anthropic's /v1/messages shape (issue #166)."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from daari.gateway.internal import InternalRequest, Message
from daari.observability.trace import add_step

ANTHROPIC_VERSION = "2023-06-01"
# API version that rejects temperature / top_p / top_k (HTTP 400) (#1849).
ANTHROPIC_VERSION_NO_SAMPLING = "2026-10-21"
_ANTHROPIC_SAMPLING_KEYS = ("temperature", "top_p", "top_k")
DEFAULT_MAX_TOKENS = 4096
EFFORT_BETA = "effort-2025-11-24"
THREAD_BETA = "message-threads-2026-08-12"
# Linked billing (customer-paid via user profile) (#2403).
BILLING_POLICY_BETA = "user-profiles-billing-2026-10-01"
# Preserved-thinking prefix-mismatch control (#2196 / Kong AI Gateway 2.3.0).
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"
_PRESERVED_FAMILY_VERSION = re.compile(
    r"(sonnet|haiku|opus)-(\d+)(?:[-.](\d+))?",
    re.IGNORECASE,
)
_THREAD_CREATE_IDS: set[str] = set()


def normalize_anthropic_thread(raw: Any) -> dict[str, Any] | None:
    """Validate Anthropic message-threads create/continue shapes (#2093).

    Returns a normalized dict, ``None`` when absent, or raises ``ValueError``
    for unknown types / malformed continue.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("thread must be an object with type create|continue")
    kind = raw.get("type")
    if kind == "create":
        return {"type": "create"}
    if kind == "continue":
        prev = raw.get("previous_message_id")
        if not isinstance(prev, str) or not prev.strip():
            raise ValueError(
                "thread.type=continue requires a non-empty previous_message_id"
            )
        return {"type": "continue", "previous_message_id": prev.strip()}
    raise ValueError(
        f"unsupported thread.type {kind!r}; expected create or continue"
    )


def normalize_billing_policy(raw: Any) -> dict[str, Any] | None:
    """Validate Anthropic linked-billing ``billing_policy`` (#2403).

    Shape: ``{"type": "billing_policy", "bill_to": "self"|"user_profile"}``.
    Returns a normalized dict, ``None`` when absent, or raises ``ValueError``.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(
            "billing_policy must be an object with type=billing_policy and "
            "bill_to=self|user_profile"
        )
    kind = raw.get("type")
    bill_to = raw.get("bill_to")
    if kind != "billing_policy" or bill_to not in {"self", "user_profile"}:
        raise ValueError(
            "billing_policy must be {type: billing_policy, bill_to: self|user_profile}"
        )
    return {"type": "billing_policy", "bill_to": bill_to}


def bill_to_for_policy(policy: dict[str, Any] | None) -> str:
    """Ledger bill-to: ``user_profile`` when customer-paid, else ``platform`` (#2403)."""
    if isinstance(policy, dict) and policy.get("bill_to") == "user_profile":
        return "user_profile"
    return "platform"


BATCH_USER_PROFILE_BILLING_DETAIL = (
    "Anthropic linked billing (billing_policy.bill_to=user_profile) is not "
    "supported on Message Batches / OpenAI-compatible batch drain items; "
    "batches stay platform-paid (bill_to=self or omit billing_policy). "
    "Use /v1/messages or /v1/chat/completions for customer-paid linked billing."
)


def batch_user_profile_billing_error(
    billing_policy: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Structured item error when a batch item asks for customer-paid billing (#2410).

    Anthropic does not cover Message Batches under linked billing; daari
    fail-closes the same shape so a drain never silently invoices the platform.
    """
    if bill_to_for_policy(billing_policy) != "user_profile":
        return None
    return {
        "type": "invalid_request_error",
        "code": "invalid_request_error",
        "param": "billing_policy",
        "message": BATCH_USER_PROFILE_BILLING_DETAIL,
    }


def _tool_looks_like_code_execution(tool: Any) -> bool:
    """True when a tool dict declares Anthropic/OpenAI code-execution shapes (#2409)."""
    if not isinstance(tool, dict):
        return False
    for key in ("type", "anthropic_type"):
        raw = tool.get(key)
        if isinstance(raw, str) and "code_execution" in raw.lower().replace("-", "_"):
            return True
        if isinstance(raw, str) and raw.strip().lower() in {
            "code_interpreter",
            "code_interpreter_call",
        }:
            return True
    name = tool.get("name")
    if not isinstance(name, str):
        function = tool.get("function")
        if isinstance(function, dict):
            name = function.get("name")
    if isinstance(name, str) and "code_execution" in name.lower().replace("-", "_"):
        return True
    return False


def tools_include_billable_code_execution(tools: list[Any] | None) -> bool:
    """True when any tool is billable Anthropic code execution (#2409)."""
    for tool in tools or []:
        if _tool_looks_like_code_execution(tool):
            return True
    return False


CUSTOMER_PAID_CODE_EXECUTION_DETAIL = (
    "billing_policy.bill_to=user_profile cannot be combined with billable "
    "code_execution; send code_execution as platform-paid (bill_to=self or "
    "omit billing_policy)"
)


def reject_customer_paid_code_execution(
    *,
    billing_policy: dict[str, Any] | None,
    tools: list[Any] | None,
) -> str | None:
    """Return an error detail when customer-paid + code_execution collide (#2409)."""
    if bill_to_for_policy(billing_policy) != "user_profile":
        return None
    if not tools_include_billable_code_execution(tools):
        return None
    return CUSTOMER_PAID_CODE_EXECUTION_DETAIL


def thread_cache_token(thread: dict[str, Any] | None) -> str:
    """Stable cache-key fragment for create vs continue (#2093)."""
    if not thread or not isinstance(thread, dict):
        return ""
    kind = thread.get("type")
    if kind == "create":
        return "thread:create"
    if kind == "continue":
        prev = str(thread.get("previous_message_id") or "").strip()
        return f"thread:continue:{prev}" if prev else "thread:continue"
    return ""


def note_anthropic_thread_create(message_id: str | None = None) -> None:
    """Record that a create (or continue) hop established a thread on this gateway."""
    token = (message_id or "").strip() or "*"
    _THREAD_CREATE_IDS.add(token)


def anthropic_thread_create_seen(previous_message_id: str | None = None) -> bool:
    """True when this process saw a create/continue that can back a continue."""
    if "*" in _THREAD_CREATE_IDS:
        return True
    prev = (previous_message_id or "").strip()
    return bool(prev) and prev in _THREAD_CREATE_IDS


def clear_anthropic_thread_creates() -> None:
    """Test helper: reset the in-process create registry."""
    _THREAD_CREATE_IDS.clear()


def anthropic_stop_to_finish_reason(stop_reason: str | None) -> str:
    """Map Anthropic ``stop_reason`` onto OpenAI-shaped ``finish_reason`` (#2232).

    ``pause_turn``, ``refusal``, ``schema_enforcement_failed``,
    ``server_timeout``, and ``model_context_window_exceeded`` are preserved so
    agent loops can tell those stops from a finished ``end_turn``.
    """
    raw = (stop_reason or "").strip()
    if not raw:
        return "stop"
    if raw in {
        "pause_turn",
        "refusal",
        "schema_enforcement_failed",
        "server_timeout",
        "model_context_window_exceeded",
    }:
        return raw
    return {
        "end_turn": "stop",
        "max_tokens": "length",
        "tool_use": "tool_calls",
        "stop_sequence": "stop",
    }.get(raw, "stop")


def finish_reason_to_anthropic_stop(finish_reason: str | None) -> str:
    """Map internal ``finish_reason`` back to Anthropic ``stop_reason`` (#2232)."""
    raw = (finish_reason or "").strip()
    if not raw:
        return "end_turn"
    if raw in {
        "pause_turn",
        "refusal",
        "schema_enforcement_failed",
        "server_timeout",
        "model_context_window_exceeded",
    }:
        return raw
    return {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
    }.get(raw, "end_turn")


def fold_refusal_for_anthropic(response: Any) -> Any:
    """Messages has no refusal field: carry the text and stop with ``refusal`` (#2816)."""
    refusal = getattr(response, "refusal", None)
    if not refusal:
        return response
    content = response.content or ""
    return response.model_copy(
        update={
            "content": f"{content}\n\n{refusal}" if content.strip() else refusal,
            "finish_reason": "refusal",
            "refusal": None,
        }
    )


def effective_anthropic_version(version: str | None) -> str:
    """Client header when set; otherwise the outbound default."""
    return (version or "").strip() or ANTHROPIC_VERSION


def apply_anthropic_version_sampling_compat(
    payload: dict[str, Any], version: str | None
) -> list[str]:
    """Omit sampling knobs removed under anthropic-version 2026-10-21 (#1849).

    Mutates ``payload`` in place. Returns the names that were dropped.
    """
    if effective_anthropic_version(version) != ANTHROPIC_VERSION_NO_SAMPLING:
        return []
    dropped: list[str] = []
    for name in _ANTHROPIC_SAMPLING_KEYS:
        if name not in payload:
            continue
        del payload[name]
        dropped.append(name)
    return dropped


def apply_anthropic_version_content_compat(
    payload: dict[str, Any], version: str | None
) -> list[str]:
    """Strip assistant ``document`` blocks and user ``citations`` under 2026-10-21 (#1891).

    Mutates ``payload`` in place. Returns soft_warning kinds that fired
    (``anthropic_document_stripped`` / ``anthropic_citations_stripped``).
    Nested documents inside tool/web-fetch results are kept. Document
    ``citations: {enabled: true}`` and assistant-message citations stay.
    """
    if effective_anthropic_version(version) != ANTHROPIC_VERSION_NO_SAMPLING:
        return []
    stripped_docs = False
    stripped_citations = False
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if role == "assistant":
            kept: list[Any] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "document":
                    stripped_docs = True
                    continue
                kept.append(block)
            message["content"] = kept
        elif role == "user":
            if _strip_user_text_citations(content):
                stripped_citations = True
    kinds: list[str] = []
    if stripped_docs:
        kinds.append("anthropic_document_stripped")
    if stripped_citations:
        kinds.append("anthropic_citations_stripped")
    return kinds


def _strip_user_text_citations(blocks: list[Any]) -> bool:
    """Remove non-empty citations arrays on user text / search_result text."""
    changed = False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            citations = block.get("citations")
            if isinstance(citations, list) and citations:
                del block["citations"]
                changed = True
        elif block_type == "search_result":
            nested = block.get("content")
            if isinstance(nested, list) and _strip_user_text_citations(nested):
                changed = True
    return changed


def infer_frontier_kind(provider: str, base_url: str = "") -> str:
    if (provider or "").lower() in {"anthropic", "claude"}:
        return "anthropic"
    if "anthropic.com" in (base_url or "").lower():
        return "anthropic"
    return "openai"


def anthropic_messages_path(base_url: str) -> str:
    stripped = (base_url or "").rstrip("/")
    if stripped.endswith("/v1"):
        return "/messages"
    return "/v1/messages"


def anthropic_headers(
    api_key: str,
    *,
    anthropic_beta: str | None = None,
    anthropic_version: str | None = None,
    anthropic_user_profile_id: str | None = None,
) -> dict[str, str]:
    headers = {
        "x-api-key": api_key,
        "anthropic-version": (anthropic_version or "").strip() or ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    beta = (anthropic_beta or "").strip()
    if beta:
        headers["anthropic-beta"] = beta
    profile = (anthropic_user_profile_id or "").strip()
    if profile:
        headers["anthropic-user-profile-id"] = profile
    return headers


def apply_anthropic_user_profile(
    meta: Any,
    *,
    client_header: str | None = None,
    user_profiles: dict[str, str] | None = None,
) -> None:
    """Resolve anthropic-user-profile-id onto RequestMeta (#1844).

    Client header wins. Otherwise the first match among user / key_id /
    team_id / client_id in ``user_profiles`` is injected.
    """
    client = (client_header or "").strip() or None
    if client:
        meta.anthropic_user_profile_id = client
        return
    if (getattr(meta, "anthropic_user_profile_id", None) or "").strip():
        return
    profiles = user_profiles or {}
    if not profiles:
        return
    for attr in ("user", "key_id", "team_id", "client_id"):
        key = (getattr(meta, attr, None) or "").strip()
        if not key:
            continue
        mapped = (profiles.get(key) or "").strip()
        if mapped:
            meta.anthropic_user_profile_id = mapped
            return


def anthropic_headers_for_request(
    api_key: str,
    request: InternalRequest,
    *,
    model: str | None = None,
    thinking_binding_drop_block: bool = True,
) -> dict[str, str]:
    """Build L6 Anthropic headers, forwarding client beta/version when set (#455).

    When ``output_config`` is present and the L6 model is Opus 4.5, inject
    ``effort-2025-11-24`` if the client did not already send it (#1230).
    Opus 4.6+ does not need the beta. Forwards ``anthropic-user-profile-id`` (#1844).
    When replaying thinking blocks on preserved-thinking Claude models, merge
    ``thinking-binding-controls-2026-08-01`` (#2196).
    """
    meta = request.meta
    beta = (meta.anthropic_beta or "").strip() or None
    effective_model = (model or request.model or "").strip()
    if request.sampling.output_config and _opus_45_needs_effort_beta(effective_model):
        beta = _merge_anthropic_beta(beta, EFFORT_BETA)
    if (
        thinking_binding_drop_block
        and request_has_thinking_blocks(request)
        and is_preserved_thinking_model(effective_model)
    ):
        beta = _merge_anthropic_beta(beta, THINKING_BINDING_BETA)
    # Linked billing requires the beta whenever billing_policy rides the wire (#2403).
    if getattr(meta, "billing_policy", None):
        beta = _merge_anthropic_beta(beta, BILLING_POLICY_BETA)
    return anthropic_headers(
        api_key,
        anthropic_beta=beta,
        anthropic_version=meta.anthropic_version,
        anthropic_user_profile_id=getattr(meta, "anthropic_user_profile_id", None),
    )


def request_has_thinking_blocks(request: InternalRequest) -> bool:
    """True when any assistant turn carries signed thinking blocks to replay."""
    return any(bool(message.thinking_blocks) for message in request.messages)


def is_preserved_thinking_model(model: str) -> bool:
    """Fable/Mythos any version; Sonnet/Haiku/Opus ≥ 5.5 (#2196)."""
    lowered = (model or "").lower().replace("_", "-")
    if "fable" in lowered or "mythos" in lowered:
        return True
    for match in _PRESERVED_FAMILY_VERSION.finditer(lowered):
        major = int(match.group(2))
        minor = int(match.group(3) or 0)
        if (major, minor) >= (5, 5):
            return True
    return False


_FABLE_MYTHOS_52_KEYS = ("claude-fable-5-2", "claude-mythos-5-2")


def is_fable_mythos_52_model(model: str) -> bool:
    """True for ``claude-fable-5-2`` / ``claude-mythos-5-2`` (incl. aliases) (#2205)."""
    if not model or not str(model).strip():
        return False
    from daari.pricing import _model_id_candidates

    for candidate in _model_id_candidates(str(model).strip()):
        norm = candidate.lower().replace("_", "-").replace(".", "-")
        for key in _FABLE_MYTHOS_52_KEYS:
            if norm == key or norm.startswith(f"{key}-"):
                return True
    return False


# Legacy computer-use tool types rejected on Fable/Mythos 5.2 outside Bedrock (#2206).
# Not a compatible rename to computer_toolset_20260801 (schema + agent-loop change),
# so daari fail-fasts with a clear 400 rather than rewriting.
LEGACY_COMPUTER_TOOL_TYPES = frozenset({"computer_20251124", "computer_20250124"})
COMPUTER_TOOLSET_20260801 = "computer_toolset_20260801"


class LegacyComputerToolRejected(ValueError):
    """Request declared a legacy computer_* tool on Fable/Mythos 5.2 non-Bedrock."""


def is_bedrock_anthropic_base(base_url: str) -> bool:
    """True when L6 egress targets Amazon Bedrock (legacy computer tool still ok)."""
    lowered = (base_url or "").strip().lower()
    return "bedrock" in lowered


INFERENCE_GEOS = ("us", "global")


def normalize_inference_geo(raw: Any) -> str | None:
    """Validate Anthropic ``inference_geo`` (#2792)."""
    if raw is None:
        return None
    if isinstance(raw, str) and raw in INFERENCE_GEOS:
        return raw
    raise ValueError("inference_geo must be one of: us, global")


def apply_inference_geo(meta: Any, client_value: Any, default: str | None = None) -> None:
    """Resolve ``inference_geo`` onto RequestMeta after auth claims (#2792)."""
    pin = (getattr(meta, "region_pin", None) or "").strip().lower()
    conflicts = bool(pin) and pin != "us"
    geo = normalize_inference_geo(client_value)
    if geo == "us" and conflicts:
        raise ValueError(
            f"inference_geo=us conflicts with the region_pin {pin!r} on this key or team"
        )
    if geo is None and default in INFERENCE_GEOS:
        if not (default == "us" and conflicts):
            geo = default
    meta.inference_geo = geo


def is_claude_api_compatible(provider: str, base_url: str = "") -> bool:
    """Anthropic Messages leg that is not Bedrock or Vertex AI (#2792)."""
    if infer_frontier_kind(provider, base_url) != "anthropic":
        return False
    if is_bedrock_anthropic_base(base_url) or "bedrock" in (provider or "").lower():
        return False
    return "aiplatform.googleapis.com" not in (base_url or "").lower()


def forwarded_inference_geo(meta: Any, model: str) -> str | None:
    """``inference_geo`` to put on an Anthropic Messages body, or None."""
    geo = getattr(meta, "inference_geo", None)
    if geo not in INFERENCE_GEOS:
        return None
    # A forwarded global could override an upstream default a pin relies on.
    if geo == "global" and (getattr(meta, "region_pin", None) or "").strip():
        return None
    from daari.pricing import supports_inference_geo

    return geo if supports_inference_geo(model) else None


def legacy_computer_tool_types(tools: list[Any] | None) -> list[str]:
    """Return legacy computer tool type strings found on a tools list (#2206)."""
    found: list[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        for key in ("type", "anthropic_type"):
            raw = tool.get(key)
            if isinstance(raw, str) and raw.strip() in LEGACY_COMPUTER_TOOL_TYPES:
                token = raw.strip()
                if token not in found:
                    found.append(token)
                break
    return found


def enforce_computer_toolset_for_52(
    tools: list[Any] | None,
    *,
    model: str,
    base_url: str = "",
) -> None:
    """Reject legacy computer_* tools on Fable/Mythos 5.2 non-Bedrock egress (#2206).

    Raises ``LegacyComputerToolRejected`` naming ``computer_toolset_20260801``.
    No-op for non-5.2 models, Bedrock bases, or requests without legacy tools.
    """
    if not is_fable_mythos_52_model(model):
        return
    if is_bedrock_anthropic_base(base_url):
        return
    legacy = legacy_computer_tool_types(tools)
    if not legacy:
        return
    shown = ", ".join(legacy)
    raise LegacyComputerToolRejected(
        f"{shown} is not supported on {model} outside Amazon Bedrock; "
        f"declare type {COMPUTER_TOOLSET_20260801} instead "
        f"(and update the agent loop for the toolset)."
    )


# Advisor tool: Fable/Mythos 5.2 executors accept only 5.2 advisors (#2223).
ADVISOR_TOOL_TYPE = "advisor_20260301"
ALLOWED_52_ADVISOR_IDS = ("claude-fable-5-2", "claude-mythos-5-2")


class AdvisorModelRejected(ValueError):
    """Request declared a non-5.2 advisor on a Fable/Mythos 5.2 executor."""


def _is_advisor_tool(tool: dict[str, Any]) -> bool:
    for key in ("type", "anthropic_type"):
        raw = tool.get(key)
        if isinstance(raw, str) and raw.strip() == ADVISOR_TOOL_TYPE:
            return True
    return False


def advisor_tool_models(tools: list[Any] | None) -> list[str]:
    """Return advisor ``model`` values found on a tools list (#2223)."""
    found: list[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if not _is_advisor_tool(tool):
            continue
        raw = tool.get("model")
        if isinstance(raw, str) and raw.strip():
            found.append(raw.strip())
    return found


def enforce_advisor_model_for_52(
    tools: list[Any] | None,
    *,
    model: str,
) -> None:
    """Reject non-5.2 advisors when the executor is Fable/Mythos 5.2 (#2223).

    Raises ``AdvisorModelRejected`` naming the required advisor IDs. No-op when
    the executor is not 5.2, no advisor tool is present, or every advisor model
    is already Fable/Mythos 5.2.
    """
    if not is_fable_mythos_52_model(model):
        return
    bad: list[str] = []
    for advisor in advisor_tool_models(tools):
        if not is_fable_mythos_52_model(advisor):
            bad.append(advisor)
    if not bad:
        return
    allowed = " or ".join(ALLOWED_52_ADVISOR_IDS)
    shown = ", ".join(bad)
    raise AdvisorModelRejected(
        f"advisor model {shown} is not compatible with executor {model}; "
        f"set the advisor tool model to {allowed}"
    )


def _looks_like_claude_model(model: str) -> bool:
    lowered = (model or "").lower()
    return any(
        token in lowered for token in ("claude", "anthropic", "fable", "mythos")
    )


def should_strip_fable_mythos_52_thinking(*, from_model: str, to_model: str) -> bool:
    """Strip when leaving the Fable/Mythos 5.2 pair for another Claude id (#2205).

    Onto-5.2 and within-pair (fable↔mythos 5.2) preserve thinking. Non-Anthropic
    targets are left to existing scrub / param_compat paths.
    """
    if not is_fable_mythos_52_model(from_model):
        return False
    if is_fable_mythos_52_model(to_model):
        return False
    if not _looks_like_claude_model(to_model):
        return False
    return True


def _52_thinking_source_models(request: InternalRequest) -> list[str]:
    """Prior model meta plus any ``model`` field on replayed thinking blocks."""
    sources: list[str] = []
    prior = getattr(request.meta, "anthropic_prior_model", None)
    if isinstance(prior, str) and prior.strip():
        sources.append(prior.strip())
    for message in request.messages:
        for block in message.thinking_blocks or []:
            if not isinstance(block, dict):
                continue
            block_model = block.get("model")
            if isinstance(block_model, str) and block_model.strip():
                sources.append(block_model.strip())
    return sources


def apply_fable_mythos_52_thinking_strip(
    request: InternalRequest,
    *,
    to_model: str,
    metrics: Any = None,
) -> bool:
    """Clear 5.2 thinking / redacted_thinking on assistant turns when required (#2205).

    Mutates ``request.messages`` in place so the next upstream Anthropic call
    matches Anthropic's documented drop. Returns True when any blocks were removed.
    """
    sources = _52_thinking_source_models(request)
    if not any(
        should_strip_fable_mythos_52_thinking(from_model=src, to_model=to_model)
        for src in sources
    ):
        return False
    if not request_has_thinking_blocks(request):
        return False
    stripped = False
    for message in request.messages:
        if message.role != "assistant" or not message.thinking_blocks:
            continue
        message.thinking_blocks = []
        message.anthropic_replay_blocks = [
            block
            for block in message.anthropic_replay_blocks
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        stripped = True
    if not stripped:
        return False
    if metrics is not None and hasattr(metrics, "record_soft_warning"):
        metrics.record_soft_warning("fable_mythos_52_thinking_stripped")
    from daari.gateway.request_log import log_gateway_event

    log_gateway_event(
        "fable_mythos_52_thinking_stripped",
        {
            "to_model": to_model,
            "from_models": sources,
            "request_id": getattr(request.meta, "request_id", None),
        },
    )
    return True


def apply_thinking_binding_drop_block(
    payload: dict[str, Any],
    model: str,
    *,
    enabled: bool = True,
    has_thinking_blocks: bool = False,
) -> None:
    """Set ``thinking.block_binding.prefix_mismatch_behavior=drop_block`` (#2196).

    Mutates ``payload`` in place. No-op when disabled, when the model is not
    preserved-thinking, or when the request has no thinking blocks to replay.
    """
    if not enabled or not has_thinking_blocks:
        return
    if not is_preserved_thinking_model(model):
        return
    thinking = payload.get("thinking")
    if isinstance(thinking, dict):
        # Sonnet/Haiku 5.5 accept block_binding only with adaptive; leave
        # effort=none → disabled alone (beta header still covers replay).
        if str(thinking.get("type") or "").strip().lower() == "disabled":
            return
    else:
        thinking = {"type": "adaptive"}
        payload["thinking"] = thinking
    binding = thinking.get("block_binding")
    if not isinstance(binding, dict):
        binding = {}
        thinking["block_binding"] = binding
    binding["prefix_mismatch_behavior"] = "drop_block"


def _opus_45_needs_effort_beta(model: str) -> bool:
    """True for Opus 4.5 family models that still require the effort beta."""
    lowered = (model or "").lower().replace("_", "-")
    if "opus" not in lowered:
        return False
    # 4.6+ ships effort without the beta.
    if "opus-4-6" in lowered or "opus-4.6" in lowered:
        return False
    if "opus-4-5" in lowered or "opus-4.5" in lowered:
        return True
    return False


def _merge_anthropic_beta(existing: str | None, feature: str) -> str:
    parts = [p.strip() for p in (existing or "").split(",") if p.strip()]
    if feature not in parts:
        parts.append(feature)
    return ",".join(parts)


def is_async_wait_tool(tool: Any) -> bool:
    """True for the Anthropic async-tools ``wait`` server tool (``wait_<date>``) (#2767)."""
    if not isinstance(tool, dict):
        return False
    raw = tool.get("type")
    return isinstance(raw, str) and re.fullmatch(r"wait_\d{8}", raw.strip()) is not None


def split_async_wait_tools(
    tools: list[Any] | None,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Return ``(other_tools, wait_tools)``; wait tools are deep-copied verbatim."""
    rest: list[Any] = []
    waits: list[dict[str, Any]] = []
    for tool in tools or []:
        if is_async_wait_tool(tool):
            waits.append(copy.deepcopy(tool))
        else:
            rest.append(tool)
    return rest, waits


def has_running_tool_results(messages: list[Any]) -> bool:
    """True when any tool result is still ``status: running`` (async tools, #2767)."""
    for message in messages:
        block = getattr(message, "anthropic_tool_result", None)
        if isinstance(block, dict) and block.get("status") == "running":
            return True
    return False


def openai_tools_to_anthropic(tools: list[Any] | None) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if tool.get("type") == "function" else tool
        if not isinstance(function, dict) or not function.get("name"):
            continue
        entry: dict[str, Any] = {
            "name": function["name"],
            "description": function.get("description") or "",
            "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
        }
        cache_control = tool.get("cache_control") or function.get("cache_control")
        if isinstance(cache_control, dict):
            entry["cache_control"] = dict(cache_control)
        strict = function.get("strict") if "strict" in function else tool.get("strict")
        if isinstance(strict, bool):
            entry["strict"] = strict
        converted.append(entry)
    return converted


def request_cache_ttl(request: InternalRequest) -> str | None:
    """Highest TTL on the request (OpenAI prompt_cache + Anthropic cache_control).

    OpenAI Responses: ``prompt_cache_options.ttl`` and any
    ``prompt_cache_breakpoint.ttl`` values (longest wins: ``12h`` > ``30m``).
    When options are present without a ttl, default to ``30m`` (#1843).
    Anthropic: ``1h`` wins over ``5m`` on system/tool ``cache_control``.
    """
    openai_ttl = _openai_prompt_cache_ttl(request)
    if openai_ttl:
        return openai_ttl
    found: set[str] = set()
    for message in request.messages:
        ttl = _ttl_from_cache_control(message.cache_control)
        if ttl:
            found.add(ttl)
    for tool in request.tools or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
        ttl = _ttl_from_cache_control(tool.get("cache_control")) or _ttl_from_cache_control(
            function.get("cache_control") if isinstance(function, dict) else None
        )
        if ttl:
            found.add(ttl)
    if "1h" in found:
        return "1h"
    if "5m" in found:
        return "5m"
    return None


def _openai_prompt_cache_ttl(request: InternalRequest) -> str | None:
    """Derive OpenAI Responses cache TTL from options / breakpoints (#1843)."""
    options = getattr(request.sampling, "prompt_cache_options", None)
    if not isinstance(options, dict):
        return None
    found: set[str] = set()
    raw = options.get("ttl")
    if isinstance(raw, str) and raw.strip():
        found.add(raw.strip().lower())
    breakpoints = options.get("breakpoints")
    if isinstance(breakpoints, list):
        for item in breakpoints:
            if not isinstance(item, dict):
                continue
            bttl = item.get("ttl")
            if isinstance(bttl, str) and bttl.strip():
                found.add(bttl.strip().lower())
    if "12h" in found or "12hr" in found:
        return "12h"
    if "30m" in found or "30min" in found:
        return "30m"
    # Options object present → OpenAI default TTL semantics.
    return "30m"


def _ttl_from_cache_control(cache_control: Any) -> str | None:
    if not isinstance(cache_control, dict):
        return None
    raw = cache_control.get("ttl")
    if raw is None:
        return None
    key = str(raw).strip().lower()
    if key in {"1h", "1hr", "60m"}:
        return "1h"
    if key in {"5m", "5min"}:
        return "5m"
    return None


def _merge_cache_control(
    existing: dict[str, Any] | None,
    *,
    ensure_ephemeral: bool,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    if ensure_ephemeral:
        merged.setdefault("type", "ephemeral")
    elif "type" not in merged:
        merged["type"] = "ephemeral"
    return merged


def openai_tool_choice_to_anthropic(tool_choice: Any) -> dict[str, Any] | None:
    """Map OpenAI ``tool_choice`` to Anthropic's Messages API shape (#934 / #2251)."""
    if tool_choice is None:
        return None
    if tool_choice == "auto":
        return {"type": "auto"}
    if tool_choice == "none":
        return {"type": "none"}
    if tool_choice == "required":
        return {"type": "any"}
    if isinstance(tool_choice, dict):
        kind = tool_choice.get("type")
        if kind == "allowed_tools":
            from daari.gateway.sampling import parse_allowed_tools_choice

            parsed = parse_allowed_tools_choice(tool_choice)
            if parsed is None:
                return {"type": "auto"}
            mode, names = parsed
            if mode == "required" and len(names) == 1:
                return {"type": "tool", "name": names[0]}
            if mode == "required":
                return {"type": "any"}
            return {"type": "auto"}
        if kind == "function":
            function = tool_choice.get("function") if isinstance(tool_choice.get("function"), dict) else {}
            name = function.get("name")
            if isinstance(name, str) and name:
                return {"type": "tool", "name": name}
        if kind in {"auto", "none", "any", "tool"}:
            return dict(tool_choice)
    return None


ANTHROPIC_PASSTHROUGH_FIELDS = (
    "context_management",
    "compaction",
    "fallbacks",
    "diagnostics",
)


def served_anthropic_l6(response: Any) -> bool:
    meta = getattr(response, "daari_meta", None)
    if meta is None or getattr(meta, "cache_hit", False):
        return False
    if getattr(meta, "tier", None) != "L6" or getattr(meta, "executor", None) != "frontier":
        return False
    provider = str(getattr(meta, "provider_id", None) or "").strip().lower()
    return provider == "anthropic"


def client_anthropic_message_id(
    response: Any, request: Any, *, minted: str
) -> str:
    """Client-visible Messages id: provider on Anthropic L6, cache-key on replay."""
    meta = getattr(response, "daari_meta", None)
    if meta is not None and getattr(meta, "cache_hit", False):
        from daari.cache.exact import cache_key

        return f"msg_{cache_key(request)[:12]}"
    if served_anthropic_l6(response):
        provider_id = getattr(response, "anthropic_message_id", None)
        if isinstance(provider_id, str) and provider_id.strip():
            return provider_id.strip()
    return minted


def anthropic_passthrough_fields(body: Any) -> dict[str, Any] | None:
    fields = {
        name: getattr(body, name)
        for name in ANTHROPIC_PASSTHROUGH_FIELDS
        if getattr(body, name, None) is not None
    }
    return fields or None


def to_anthropic_payload(
    request: InternalRequest,
    *,
    model: str,
    stream: bool = False,
    prompt_cache: bool = False,
    auto_caching: bool = False,
    metrics: Any = None,
) -> dict[str, Any]:
    system_blocks: list[dict[str, Any]] = []
    converted: list[dict[str, Any]] = []
    pending_results: list[dict[str, Any]] = []

    def flush_results() -> None:
        nonlocal pending_results
        if pending_results:
            converted.append({"role": "user", "content": pending_results})
            pending_results = []

    in_place = (
        _in_place_system_indices(request.messages)
        if supports_mid_conversation_system(model)
        else set()
    )
    for index, message in enumerate(request.messages):
        if index in in_place:
            inline = _in_place_system_message(message)
            if inline is not None:
                flush_results()
                converted.append(inline)
            continue
        if message.role == "system":
            if message.content:
                block: dict[str, Any] = {"type": "text", "text": message.content}
                if message.cache_control:
                    block["cache_control"] = _merge_cache_control(
                        message.cache_control, ensure_ephemeral=False
                    )
                system_blocks.append(block)
            continue
        if message.role == "tool":
            if message.anthropic_tool_result is not None:
                pending_results.append(copy.deepcopy(message.anthropic_tool_result))
                continue
            pending_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id or "toolu_unknown",
                    "content": message.content or "",
                }
            )
            continue
        flush_results()
        converted.append(_conversation_message(message))

    flush_results()
    if not converted:
        converted = [{"role": "user", "content": " "}]

    if prompt_cache and system_blocks:
        last = system_blocks[-1]
        existing = last.get("cache_control") if isinstance(last.get("cache_control"), dict) else None
        system_blocks[-1] = {
            **last,
            "cache_control": _merge_cache_control(existing, ensure_ephemeral=True),
        }
        add_step("prompt_cache_hint", provider="anthropic", marked_blocks=1)

    payload: dict[str, Any] = {
        "model": model,
        "messages": converted,
        "max_tokens": request.sampling.max_tokens or DEFAULT_MAX_TOKENS,
        "stream": stream,
    }
    if system_blocks:
        payload["system"] = system_blocks
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    from daari.gateway.sampling import filter_tools_by_allowed

    tools_for_upstream = filter_tools_by_allowed(
        request.tools, request.sampling.tool_choice
    )
    if tools_for_upstream:
        anthropic_tools = openai_tools_to_anthropic(tools_for_upstream)
        if anthropic_tools:
            payload["tools"] = anthropic_tools
    wait_tools = getattr(request.meta, "anthropic_async_wait_tools", None)
    if wait_tools:
        payload.setdefault("tools", []).extend(copy.deepcopy(wait_tools))
    if request.sampling.top_p is not None:
        payload["top_p"] = request.sampling.top_p
    if request.sampling.top_k is not None:
        payload["top_k"] = request.sampling.top_k
    if request.sampling.stop:
        payload["stop_sequences"] = list(request.sampling.stop)
    if request.sampling.service_tier:
        payload["service_tier"] = request.sampling.service_tier
    if request.sampling.speed:
        payload["speed"] = request.sampling.speed
    if request.sampling.thinking:
        payload["thinking"] = dict(request.sampling.thinking)
    if request.sampling.metadata:
        payload["metadata"] = dict(request.sampling.metadata)
    if request.sampling.output_config:
        payload["output_config"] = dict(request.sampling.output_config)
    mapped_choice = openai_tool_choice_to_anthropic(request.sampling.tool_choice)
    if mapped_choice is not None:
        payload["tool_choice"] = mapped_choice
    # Top-level output_format is deprecated and needs a legacy beta (#2791).
    if request.sampling.json_schema:
        output_config = payload.setdefault("output_config", {})
        if not output_config.get("format"):
            output_config["format"] = {
                "type": "json_schema",
                "schema": request.sampling.json_schema,
            }
    thread = getattr(request.meta, "anthropic_thread", None)
    if isinstance(thread, dict) and thread.get("type") in {"create", "continue"}:
        payload["thread"] = dict(thread)
    # Linked billing — Anthropic L6 only; local/OpenAI legs never call this (#2403).
    policy = getattr(request.meta, "billing_policy", None)
    if isinstance(policy, dict) and policy.get("bill_to") in {"self", "user_profile"}:
        payload["billing_policy"] = {
            "type": "billing_policy",
            "bill_to": policy["bill_to"],
        }
    resumption = getattr(request.meta, "anthropic_resumption", None)
    if isinstance(resumption, dict) and resumption:
        payload["resumption"] = dict(resumption)
    passthrough = getattr(request.meta, "anthropic_passthrough", None)
    if isinstance(passthrough, dict):
        for name in ANTHROPIC_PASSTHROUGH_FIELDS:
            if passthrough.get(name) is not None:
                payload[name] = copy.deepcopy(passthrough[name])
    geo = forwarded_inference_geo(request.meta, model)
    if geo is not None:
        payload["inference_geo"] = geo
    timeout_minutes = getattr(request.meta, "anthropic_server_timeout_minutes", None)
    if isinstance(timeout_minutes, int) and timeout_minutes > 0:
        payload["server_timeout_minutes"] = timeout_minutes
    # Top-level Anthropic auto caching (#2221): client-supplied wins over dial.
    # Each outcome has its own Prom/stats counter so operators can tell the dial
    # firing apart from callers already sending cache_control (#2322).
    client_cc = getattr(request.sampling, "cache_control", None)
    if isinstance(client_cc, dict) and client_cc:
        payload["cache_control"] = dict(client_cc)
        _record_auto_caching(metrics, "record_auto_caching_client_preserved")
    elif auto_caching:
        payload["cache_control"] = {"type": "ephemeral"}
        _record_auto_caching(metrics, "record_auto_caching_applied")
    return payload


def supports_mid_conversation_system(model: str) -> bool:
    """Opus 4.8+, Sonnet/Haiku 5.5+, and Fable/Mythos 5+ accept in-array system turns (#2789)."""
    lowered = (model or "").lower().replace("_", "-")
    if re.search(r"(fable|mythos)-(\d+)", lowered):
        return True
    match = _PRESERVED_FAMILY_VERSION.search(lowered)
    if match is None:
        return False
    family = match.group(1)
    major = int(match.group(2))
    minor = int(match.group(3) or 0)
    # A long trailing number is a snapshot date, not a minor version.
    if minor > 99:
        minor = 0
    floor = (4, 8) if family == "opus" else (5, 5)
    return (major, minor) >= floor


def _in_place_system_indices(messages: list[Message]) -> set[int]:
    """System groups that follow a user turn and end the array or precede an assistant turn."""
    kept: set[int] = set()
    index = 0
    total = len(messages)
    while index < total:
        if messages[index].role != "system":
            index += 1
            continue
        end = index
        while end < total and messages[end].role == "system":
            end += 1
        if index > 0 and messages[index - 1].role in {"user", "tool"}:
            if end == total or messages[end].role == "assistant":
                kept.update(range(index, end))
        index = end
    return kept


def _in_place_system_message(message: Message) -> dict[str, Any] | None:
    extras = message.anthropic_system_extras or {}
    before = copy.deepcopy(extras.get("before") or [])
    after = copy.deepcopy(extras.get("after") or [])
    cache_control = message.cache_control or extras.get("cache_control")
    content: str | list[dict[str, Any]]
    if message.content and not (before or after or cache_control):
        content = message.content
    else:
        blocks = list(before)
        if message.content:
            block: dict[str, Any] = {"type": "text", "text": message.content}
            if cache_control:
                block["cache_control"] = _merge_cache_control(cache_control, ensure_ephemeral=False)
            blocks.append(block)
        blocks.extend(after)
        if not blocks:
            return None
        content = blocks
    out: dict[str, Any] = {"role": "system", "content": content}
    if extras.get("clear_at"):
        out["clear_at"] = extras["clear_at"]
    return out


def _record_auto_caching(metrics: Any | None, name: str) -> None:
    hook = getattr(metrics, name, None) if metrics is not None else None
    if callable(hook):
        hook()


def _conversation_message(message: Message) -> dict[str, Any]:
    role = message.role if message.role in {"user", "assistant"} else "user"
    if message.tool_calls:
        return {"role": "assistant", "content": _assistant_tool_content(message)}
    return {"role": role, "content": _parts(message)}


def _thinking_prefix(message: Message) -> list[dict[str, Any]]:
    """Replay signed thinking blocks ahead of text/tool_use on assistant turns.

    OpenAI-opaque encrypted reasoning (``daari_encrypted_reasoning:``) is never
    forwarded to Anthropic — only native thinking / redacted_thinking (#2214).
    """
    if message.role != "assistant" or not message.thinking_blocks:
        return []
    from daari.router.openai_encrypted_reasoning import is_openai_encrypted_reasoning_block

    return [
        dict(block)
        for block in message.thinking_blocks
        if isinstance(block, dict) and not is_openai_encrypted_reasoning_block(block)
    ]


def _ordered_replay_blocks(message: Message) -> list[dict[str, Any]] | None:
    """Interleaved thinking+text in written order, or None for prefix replay."""
    if message.role != "assistant" or not message.anthropic_replay_blocks:
        return None
    from daari.router.openai_encrypted_reasoning import is_openai_encrypted_reasoning_block

    return [
        dict(block)
        for block in message.anthropic_replay_blocks
        if isinstance(block, dict) and not is_openai_encrypted_reasoning_block(block)
    ]


def _assistant_tool_content(message: Message) -> list[dict[str, Any]]:
    ordered = _ordered_replay_blocks(message)
    if ordered is not None:
        blocks: list[dict[str, Any]] = list(ordered)
    else:
        blocks = list(_thinking_prefix(message))
        if message.content:
            blocks.append({"type": "text", "text": message.content})
    for call in message.tool_calls or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
        blocks.append(
            {
                "type": "tool_use",
                "id": call.get("id") or "toolu_unknown",
                "name": function.get("name") or "",
                "input": arguments if isinstance(arguments, dict) else {},
            }
        )
    return blocks or [{"type": "text", "text": ""}]


def _parts(message: Message) -> str | list[dict[str, Any]]:
    ordered = _ordered_replay_blocks(message)
    thinking = ordered if ordered is not None else _thinking_prefix(message)
    if not message.images and not thinking:
        return message.content or ""
    parts: list[dict[str, Any]] = list(thinking)
    if ordered is None and message.content:
        parts.append({"type": "text", "text": message.content})
    for image in message.images:
        data = image.as_base64()
        if not data:
            continue
        parts.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type or "image/png",
                    "data": data,
                },
            }
        )
    return parts or (message.content or "")


def text_from_anthropic_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text") or "")
    return "".join(parts)


def text_delta_from_sse_data(data: str) -> str | None:
    try:
        payload = json.loads(data)
    except ValueError:
        return None
    if payload.get("type") != "content_block_delta":
        return None
    delta = payload.get("delta") or {}
    if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
        return delta["text"]
    return None


def anthropic_tool_event_from_sse_data(data: str) -> dict[str, Any] | None:
    """Return tool-related Anthropic SSE payloads for L6 relay (#934)."""
    try:
        payload = json.loads(data)
    except ValueError:
        return None
    event_type = payload.get("type")
    if event_type == "content_block_start":
        block = payload.get("content_block") or {}
        if isinstance(block, dict) and block.get("type") == "tool_use":
            return payload
    if event_type == "content_block_delta":
        delta = payload.get("delta") or {}
        if isinstance(delta, dict) and delta.get("type") == "input_json_delta":
            return payload
    if event_type == "content_block_stop":
        # Callers decide whether this stop closes a tool_use block.
        return payload
    return None
