"""Per-model frontier OpenAI parameter compatibility (#1129, #1173).

Some frontier ids reject sampler knobs or require a different tool transport.
Lookup uses the same longest-prefix ``matching_model_key`` as pricing/capabilities.
Unknown models are a no-op so behavior stays identical to today.

``frontier.param_compat`` settings merge over the builtin table so operators can
hotfix provider deprecations without a code release.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class FrontierParamCompat:
    """Declared constraints for one frontier model id (or prefix)."""

    unsupported_params: frozenset[str] = frozenset()
    unsupported_reasoning_efforts: frozenset[str] = frozenset()
    reasoning_effort_floor: str | None = None
    # When set to "responses", tools on /chat/completions are documented-unsupported.
    tools_transport: str | None = None
    # GPT-6.2+ chat: leading ``system`` must be ``developer`` for prompt cache (#2385).
    system_as_developer: bool = False


@dataclass
class FrontierParamCompatResult:
    dropped_params: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tools_transport_warned: bool = False


# gpt-6-astra / gpt-6.1-sol: no custom temperature/top_p/logprobs;
# no reasoning_effort=none; tool calling requires the Responses API
# (chat completions tools unsupported). Same GPT-6 restriction family.
# gpt-6.2-astra / gpt-6.2-sol: same sampler strip + Responses tools;
# reasoning_effort=none floors to low (OpenAI GPT-6.2 migration guide).
# *-healthcare configs inherit the parent row via longest-prefix match
# (unit-pinned in test_openai_healthcare_pricing.py / #2453).
# gpt-6.1-terra: same sampler strip + Responses tools, but publishes
# reasoning.effort=none — do not floor it.
# claude-sonnet-5-5 / claude-opus-5-5 / claude-haiku-5-5: adaptive thinking
# (and haiku effort) on by default; non-default temperature/top_p/top_k → 400
# (strip like gpt-6.1-sol). reasoning_effort / output_config.effort "none"
# must flip thinking to disabled (#2188 / LiteLLM v1.110.0-dev.2 parity).
_CLAUDE_55_ADAPTIVE_DEFAULT: tuple[str, ...] = (
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-haiku-5-5",
)

# Sonnet 5.6: thinking always on; default effort medium; none must not disable.
_CLAUDE_SONNET_56_ALWAYS_ON: tuple[str, ...] = ("claude-sonnet-5-6",)
# Opus/Sonnet 5.6 reject disabled, between_tools, budget thinking, and forced
# tool_choice any|tool (#2788 / Anthropic 5.6 migration guides).
_CLAUDE_56_ALWAYS_ON: tuple[str, ...] = ("claude-opus-5-6", "claude-sonnet-5-6")

# Fable/Mythos 5.1+5.2: sampling trio always 400 (even defaults); adaptive
# thinking cannot be disabled; budget_tokens / forced tool_choice any|tool
# also 400 (#2384 / Anthropic migration guide; litellm#52341).
_FABLE_MYTHOS_PARAM_COMPAT: tuple[str, ...] = (
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-2",
)
# thinking.disabled / budget_tokens rejected on 5.2 (and already on fable-5-1).
_FABLE_MYTHOS_NO_DISABLE_THINKING: tuple[str, ...] = _FABLE_MYTHOS_PARAM_COMPAT

_FRONTIER_PARAM_COMPAT: dict[str, FrontierParamCompat] = {
    "gpt-6-astra": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="minimal",
        tools_transport="responses",
    ),
    "gpt-6.1-sol": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="minimal",
        tools_transport="responses",
    ),
    "gpt-6.2-astra": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
        tools_transport="responses",
        system_as_developer=True,
    ),
    "gpt-6.2-sol": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
        tools_transport="responses",
        system_as_developer=True,
    ),
    "gpt-6.3-astra": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
        tools_transport="responses",
        system_as_developer=True,
    ),
    "gpt-6.1-terra": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
        tools_transport="responses",
    ),
    # Decisions API only — no chat sampler knobs on POST /v1/decisions.
    "gpt-6-luna": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "logprobs"}),
    ),
    "claude-sonnet-5-5": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
    ),
    "claude-opus-5-5": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
    ),
    "claude-opus-5-6": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
    ),
    "claude-sonnet-5-6": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="medium",
    ),
    "claude-haiku-5-5": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
    ),
    "claude-fable-5-1": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
    ),
    "claude-fable-5-2": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
    ),
    "claude-mythos-5-2": FrontierParamCompat(
        unsupported_params=frozenset({"temperature", "top_p", "top_k"}),
        unsupported_reasoning_efforts=frozenset({"none"}),
        reasoning_effort_floor="low",
    ),
}


def compat_from_mapping(raw: Mapping[str, Any] | Any) -> FrontierParamCompat:
    """Build a ``FrontierParamCompat`` from a settings entry or plain mapping."""
    get = raw.get if isinstance(raw, Mapping) else lambda k, d=None: getattr(raw, k, d)
    params = get("unsupported_params") or []
    efforts = get("unsupported_reasoning_efforts") or []
    return FrontierParamCompat(
        unsupported_params=frozenset(str(p) for p in params),
        unsupported_reasoning_efforts=frozenset(str(e).lower() for e in efforts),
        reasoning_effort_floor=(
            str(get("reasoning_effort_floor")).strip()
            if get("reasoning_effort_floor")
            else None
        ),
        tools_transport=(
            str(get("tools_transport")).strip() if get("tools_transport") else None
        ),
        system_as_developer=bool(get("system_as_developer") or False),
    )


def merged_frontier_param_compat_table(
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, FrontierParamCompat]:
    """Builtin table with operator ``frontier.param_compat`` keys merged on top."""
    table = dict(_FRONTIER_PARAM_COMPAT)
    if not overrides:
        return table
    for key, entry in overrides.items():
        if not key:
            continue
        table[str(key)] = compat_from_mapping(entry)
    return table


def _degrade_unsupported_flex(
    payload: dict[str, Any],
    model: str,
    result: FrontierParamCompatResult,
) -> None:
    """Rewrite flex → standard before egress when the model cannot serve Flex.

    The rewrite is recorded on ``dropped_params`` so a successful non-flex
    response is never a silent drop and the body cannot 400 on flex itself.
    """
    raw = payload.get("service_tier")
    if not isinstance(raw, str) or raw.strip().lower() != "flex":
        return
    from daari.pricing import model_supports_flex

    if model_supports_flex(model):
        return
    payload["service_tier"] = "standard"
    if "service_tier" not in result.dropped_params:
        result.dropped_params.append("service_tier")
    note = "flex_unsupported_use_background"
    if note not in result.warnings:
        result.warnings.append(note)


def lookup_frontier_param_compat(
    model: str,
    *,
    table: Mapping[str, FrontierParamCompat] | None = None,
) -> FrontierParamCompat | None:
    """Return the compatibility entry for ``model``, or None if unknown."""
    from daari.pricing import matching_model_key

    source = table if table is not None else _FRONTIER_PARAM_COMPAT
    key = matching_model_key(model, source)
    if key is None:
        return None
    return source[key]


def apply_frontier_param_compat(
    payload: dict[str, Any],
    model: str,
    *,
    has_tools: bool = False,
    table: Mapping[str, FrontierParamCompat] | None = None,
) -> FrontierParamCompatResult:
    """Mutate ``payload`` to honor the model's declared constraints.

    Returns dropped param names and human-readable warnings for ``daari_meta``.
    Models with no table entry leave the payload untouched, except adaptive
    ``thinking`` objects, which cannot carry legacy keys on any Anthropic id.
    """
    result = FrontierParamCompatResult()
    _strip_adaptive_thinking_keys(payload, result)
    _degrade_unsupported_flex(payload, model, result)
    entry = lookup_frontier_param_compat(model, table=table)
    if entry is None:
        return result

    for name in sorted(entry.unsupported_params):
        if name not in payload:
            continue
        del payload[name]
        result.dropped_params.append(name)
        result.warnings.append(
            f"{name} is not supported by {model} and was omitted"
        )

    effort = payload.get("reasoning_effort")
    if (
        isinstance(effort, str)
        and effort.strip().lower() in entry.unsupported_reasoning_efforts
        and entry.reasoning_effort_floor
    ):
        floor = entry.reasoning_effort_floor
        payload["reasoning_effort"] = floor
        if "reasoning_effort" not in result.dropped_params:
            result.dropped_params.append("reasoning_effort")
        result.warnings.append(
            f"reasoning_effort '{effort}' is not supported by {model}; "
            f"coerced to '{floor}'"
        )

    if has_tools and entry.tools_transport == "responses":
        result.tools_transport_warned = True
        result.warnings.append(
            f"tools on /chat/completions are unsupported for {model} "
            f"(requires Responses API)"
        )

    # Haiku 5.5: manual budget_tokens thinking 400s — map to adaptive + effort (#1520).
    from daari.pricing import matching_model_key

    if matching_model_key(model, ("claude-haiku-5-5",)) is not None:
        warning = _map_haiku_55_budget_thinking(payload)
        if warning:
            result.warnings.append(warning)
            if "budget_tokens" not in result.dropped_params:
                result.dropped_params.append("budget_tokens")

    # Fable/Mythos 5.1+5.2: never emit disabled/budget thinking; degrade forced
    # tool_choice. Runs before Claude 5.5 none→disabled so these ids never
    # reuse that mapping (#2384).
    if matching_model_key(model, _FABLE_MYTHOS_NO_DISABLE_THINKING) is not None:
        _apply_fable_mythos_thinking_compat(payload, model, result)
        warning = _degrade_fable_mythos_forced_tool_choice(payload, model)
        if warning:
            result.warnings.append(warning)
            if "tool_choice" not in result.dropped_params:
                result.dropped_params.append("tool_choice")

    # Claude 5.5 adaptive-default: effort none → thinking disabled (#2188).
    # Runs after Haiku budget remap so an explicit none still wins.
    if matching_model_key(model, _CLAUDE_55_ADAPTIVE_DEFAULT) is not None:
        warning = _disable_claude_55_thinking_on_none_effort(payload)
        if warning:
            result.warnings.append(warning)

    claude_56 = matching_model_key(model, _CLAUDE_56_ALWAYS_ON)
    if claude_56 is not None:
        floor = "medium" if claude_56 in _CLAUDE_SONNET_56_ALWAYS_ON else "low"
        _apply_claude_56_compat(payload, model, result, effort_floor=floor)

    # Sonnet 5.6: never emit disabled; none floors to medium; omitted → medium.
    if matching_model_key(model, _CLAUDE_SONNET_56_ALWAYS_ON) is not None:
        _apply_sonnet_56_always_on_thinking(payload)

    return result


def _payload_reasoning_effort(payload: dict[str, Any]) -> str | None:
    """Resolve effort from OpenAI or Anthropic knobs on an L6 payload."""
    raw = payload.get("reasoning_effort")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    output_config = payload.get("output_config")
    if isinstance(output_config, dict):
        effort = output_config.get("effort")
        if isinstance(effort, str) and effort.strip():
            return effort.strip().lower()
    return None


def _adaptive_thinking(thinking: dict[str, Any]) -> dict[str, Any]:
    """Adaptive replacement that keeps the client's ``display`` choice (#2788)."""
    adaptive: dict[str, Any] = {"type": "adaptive"}
    if thinking.get("display") is not None:
        adaptive["display"] = thinking["display"]
    return adaptive


def _apply_claude_56_compat(
    payload: dict[str, Any],
    model: str,
    result: FrontierParamCompatResult,
    *,
    effort_floor: str,
) -> None:
    """Keep Claude 5.6 thinking adaptive and degrade forced tool_choice (#2788)."""
    output_config = payload.get("output_config")
    raw_effort = output_config.get("effort") if isinstance(output_config, dict) else None
    if isinstance(raw_effort, str) and raw_effort.strip().lower() == "none":
        _ensure_output_config_effort(payload, effort_floor)
        if "reasoning_effort" not in result.dropped_params:
            result.dropped_params.append("reasoning_effort")
        result.warnings.append(
            f"reasoning_effort/output_config.effort 'none' is not supported "
            f"by {model}; coerced to '{effort_floor}'"
        )
    elif not raw_effort and "reasoning_effort" in result.dropped_params:
        # The Anthropic leg drops reasoning_effort after compat; carry the floor.
        _ensure_output_config_effort(payload, effort_floor)

    thinking = payload.get("thinking")
    if isinstance(thinking, dict):
        kind = str(thinking.get("type") or "").strip().lower()
        if kind in {"disabled", "between_tools"}:
            payload["thinking"] = _adaptive_thinking(thinking)
            result.dropped_params.append(f"thinking.{kind}")
            result.warnings.append(
                f"thinking.type '{kind}' is not supported by {model}; "
                "mapped to adaptive thinking"
            )
        else:
            warning = _map_budget_thinking_to_adaptive(payload, model_label=model)
            if warning:
                result.warnings.append(warning)
                if "budget_tokens" not in result.dropped_params:
                    result.dropped_params.append("budget_tokens")

    warning = _degrade_fable_mythos_forced_tool_choice(payload, model)
    if warning:
        result.warnings.append(warning)
        if "tool_choice" not in result.dropped_params:
            result.dropped_params.append("tool_choice")


def _apply_sonnet_56_always_on_thinking(payload: dict[str, Any]) -> None:
    """Keep Sonnet 5.6 thinking on; default effort medium (#2739)."""
    if payload.get("thinking") is None:
        payload["thinking"] = {"type": "adaptive"}

    effort = _payload_reasoning_effort(payload)
    if effort in (None, "none"):
        _ensure_output_config_effort(payload, "medium")
    elif not (
        isinstance(payload.get("output_config"), dict)
        and payload["output_config"].get("effort")
    ):
        _ensure_output_config_effort(payload, effort)
    payload.pop("reasoning_effort", None)


def _disable_claude_55_thinking_on_none_effort(payload: dict[str, Any]) -> str | None:
    """Map effort ``none`` to ``thinking: {type: disabled}`` for Claude 5.5."""
    if _payload_reasoning_effort(payload) != "none":
        return None
    # OpenAI-shaped reasoning_effort is not an Anthropic Messages field.
    payload.pop("reasoning_effort", None)
    thinking = payload.get("thinking")
    if isinstance(thinking, dict) and str(thinking.get("type") or "").strip().lower() == "disabled":
        return None
    payload["thinking"] = {"type": "disabled"}
    return (
        "reasoning_effort/output_config.effort 'none' disables adaptive thinking "
        "on Claude 5.5; set thinking.type to disabled"
    )


def _strip_adaptive_thinking_keys(
    payload: dict[str, Any], result: FrontierParamCompatResult
) -> None:
    """Drop legacy keys when ``thinking.type`` is already adaptive (#1757).

    ``type: enabled`` keeps ``budget_tokens``. Assistant-message thinking
    blocks live on ``messages``, not this request object, and are not touched.
    """
    thinking = payload.get("thinking")
    if not isinstance(thinking, dict):
        return
    if str(thinking.get("type") or "").strip().lower() != "adaptive":
        return
    # Keep block_binding (#2196) and display (#2788); strip legacy keys only.
    keep = {"type", "block_binding", "display"}
    extras = [key for key in thinking if key not in keep]
    if not extras:
        return
    kept = _adaptive_thinking(thinking)
    if isinstance(thinking.get("block_binding"), dict):
        kept["block_binding"] = dict(thinking["block_binding"])
    payload["thinking"] = kept
    for key in extras:
        if key not in result.dropped_params:
            result.dropped_params.append(key)
    names = ", ".join(sorted(extras))
    result.warnings.append(
        f"thinking type adaptive does not accept {names}; omitted"
    )


def _map_haiku_55_budget_thinking(payload: dict[str, Any]) -> str | None:
    """Rewrite ``thinking.budget_tokens`` to adaptive + output_config.effort."""
    return _map_budget_thinking_to_adaptive(
        payload, model_label="claude-haiku-5-5"
    )


def _ensure_output_config_effort(payload: dict[str, Any], effort: str) -> None:
    output_config = payload.get("output_config")
    if not isinstance(output_config, dict):
        output_config = {}
    else:
        output_config = dict(output_config)
    output_config["effort"] = effort
    payload["output_config"] = output_config


def _map_budget_thinking_to_adaptive(
    payload: dict[str, Any], *, model_label: str
) -> str | None:
    """Rewrite ``thinking.budget_tokens`` to adaptive + output_config.effort."""
    thinking = payload.get("thinking")
    if not isinstance(thinking, dict):
        return None
    budget = thinking.get("budget_tokens")
    if isinstance(budget, bool) or not isinstance(budget, (int, float)):
        return None
    from daari.gateway.sampling import reasoning_effort_from_thinking

    effort = reasoning_effort_from_thinking(dict(thinking)) or "medium"
    payload["thinking"] = _adaptive_thinking(thinking)
    output_config = payload.get("output_config")
    if not isinstance(output_config, dict):
        output_config = {}
    else:
        output_config = dict(output_config)
    if not output_config.get("effort"):
        output_config["effort"] = effort
    payload["output_config"] = output_config
    return (
        f"thinking budget_tokens is not supported by {model_label}; "
        f"mapped to adaptive thinking with effort '{output_config['effort']}'"
    )


def _apply_fable_mythos_thinking_compat(
    payload: dict[str, Any],
    model: str,
    result: FrontierParamCompatResult,
) -> None:
    """Floor effort none→low; never emit disabled or budget_tokens thinking (#2384)."""
    # output_config.effort=none is not covered by the reasoning_effort table path.
    output_config = payload.get("output_config")
    if isinstance(output_config, dict):
        raw_effort = output_config.get("effort")
        if isinstance(raw_effort, str) and raw_effort.strip().lower() == "none":
            _ensure_output_config_effort(payload, "low")
            if "reasoning_effort" not in result.dropped_params:
                result.dropped_params.append("reasoning_effort")
            result.warnings.append(
                f"reasoning_effort/output_config.effort 'none' is not supported "
                f"by {model}; coerced to 'low'"
            )

    warning = _map_budget_thinking_to_adaptive(payload, model_label=model)
    if warning:
        result.warnings.append(warning)
        if "budget_tokens" not in result.dropped_params:
            result.dropped_params.append("budget_tokens")

    thinking = payload.get("thinking")
    if isinstance(thinking, dict):
        kind = str(thinking.get("type") or "").strip().lower()
        if kind == "disabled":
            payload["thinking"] = {"type": "adaptive"}
            if _payload_reasoning_effort(payload) in (None, "none"):
                _ensure_output_config_effort(payload, "low")
            result.warnings.append(
                f"thinking.type 'disabled' is not supported by {model}; "
                "mapped to adaptive thinking with effort 'low'"
            )


def _degrade_fable_mythos_forced_tool_choice(
    payload: dict[str, Any], model: str
) -> str | None:
    """Forced Anthropic tool_choice any/tool → auto for Fable/Mythos (#2384)."""
    choice = payload.get("tool_choice")
    if not isinstance(choice, dict):
        return None
    kind = str(choice.get("type") or "").strip().lower()
    if kind not in {"any", "tool"}:
        return None
    payload["tool_choice"] = {"type": "auto"}
    return (
        f"tool_choice type '{kind}' is not supported by {model}; "
        "coerced to 'auto'"
    )
