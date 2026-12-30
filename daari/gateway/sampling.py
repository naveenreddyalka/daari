"""Sampling parameters carried from client to backend (issue #161).

`ChatCompletionRequest` declared six fields and set `extra="ignore"`, so everything
else a normal OpenAI client sends — `max_tokens`, `top_p`, `stop`, `seed`,
`response_format` — was accepted with a 200 and dropped. A client asking for
bounded, deterministic, or JSON-shaped output got none of it and no error.

Three rules shape this module:

- **Unset means absent.** Sending `None` for a parameter the client omitted would
  override the backend's own default, so unset keys never appear in a payload.
- **What cannot be honored is reported.** Ollama returns one choice and has no
  `logit_bias`, so those become a `daari_meta.warning` rather than silence.
- **Only honored parameters split the cache.** A parameter that changed nothing
  about the answer must not fragment the cache; one that did must never collide.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, ConfigDict


def _tool_function_name(entry: Any) -> str | None:
    """Best-effort function name from a chat tool or allowed_tools ref."""
    if not isinstance(entry, dict):
        return None
    function = entry.get("function")
    if isinstance(function, dict):
        name = function.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    name = entry.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def parse_allowed_tools_choice(
    tool_choice: Any,
) -> tuple[str, list[str]] | None:
    """Parse nested or flat OpenAI ``allowed_tools`` tool_choice (#2251).

    Returns ``(mode, allowed_names)`` or None when the value is not allowed_tools.
    """
    if not isinstance(tool_choice, dict):
        return None
    if tool_choice.get("type") != "allowed_tools":
        return None
    nested = tool_choice.get("allowed_tools")
    if isinstance(nested, dict):
        mode_raw = nested.get("mode")
        tools_raw = nested.get("tools")
    else:
        mode_raw = tool_choice.get("mode")
        tools_raw = tool_choice.get("tools")
    mode = str(mode_raw or "auto").strip().lower()
    if mode not in {"auto", "required"}:
        mode = "auto"
    names: list[str] = []
    if isinstance(tools_raw, list):
        for item in tools_raw:
            name = _tool_function_name(item)
            if name and name not in names:
                names.append(name)
    return mode, names


def filter_tools_by_allowed(
    tools: list[Any] | None, tool_choice: Any
) -> list[Any] | None:
    """Keep only declared tools named in ``allowed_tools`` (#2251)."""
    parsed = parse_allowed_tools_choice(tool_choice)
    if parsed is None or not tools:
        return tools
    _mode, allowed = parsed
    if not allowed:
        return []
    allowed_set = set(allowed)
    return [
        tool
        for tool in tools
        if (_tool_function_name(tool) or "") in allowed_set
    ]


def degrade_allowed_tools_choice(tool_choice: Any) -> Any:
    """Map ``allowed_tools`` to ``auto``/``required`` for local OpenAI-compat (#2251)."""
    parsed = parse_allowed_tools_choice(tool_choice)
    if parsed is None:
        return tool_choice
    mode, _names = parsed
    return "required" if mode == "required" else "auto"


class WebSearchUnavailable(Exception):
    """Client set ``web_search_options`` but L6 cannot serve it (#1295).

    Local tiers must not answer as if they searched the web. The gateway maps
    ``reason`` onto a clear 4xx/501 instead of a silent local drop.
    """

    def __init__(self, reason: str = "web_search_required"):
        self.reason = reason
        super().__init__(f"web_search_options requires frontier (L6): {reason}")


class MultiAgentUnavailable(Exception):
    """Client set ``multi_agent.enabled`` but L6 cannot serve it (#1478).

    Local tiers silently dropping delegation fields would look like a successful
    single-agent reply. Fail closed with a clear reason instead.
    """

    def __init__(self, reason: str = "multi_agent_requires_frontier"):
        self.reason = reason
        super().__init__(f"multi_agent requires frontier (L6): {reason}")

# OpenAI reasoning_effort → Ollama top-level `think` (#297).
# `minimal` omits the field (lowest / default behaviour). Unknown strings omit.
_REASONING_EFFORT_TO_THINK: dict[str, str | None] = {
    "minimal": None,
    "low": "low",
    "medium": "medium",
    "high": "high",
}

# Values signal_overrides / config may set as a reasoning_effort lever (#2162).
# ``xhigh`` is Gemini 4 Hydrogen/Neon's extra thinking level (#2359/#2426). It is accepted
# and forwarded on that model; local Ollama think still omits it (not in
# ``_REASONING_EFFORT_TO_THINK``). Unknown strings stay omitted the same way.
ACCEPTED_REASONING_EFFORTS: frozenset[str] = frozenset(_REASONING_EFFORT_TO_THINK) | {
    "xhigh"
}

# Name markers for Ollama models that accept think levels (gpt-oss, Qwen3, …).
_THINKING_MODEL_MARKERS = ("gpt-oss", "qwen3", "thinking", "deepseek-r1")


def model_supports_thinking(model: str) -> bool:
    """True when a local model is known (or tagged) to accept Ollama `think`."""
    lowered = (model or "").lower()
    return any(marker in lowered for marker in _THINKING_MODEL_MARKERS)


def ollama_thinking_controls() -> dict[str, Any]:
    """Ollama ``/api/show`` thinking controls object (#789).

    Values are the non-None levels ``ollama_think`` maps from
    ``reasoning_effort`` (``low`` / ``medium`` / ``high``). ``max`` is omitted
    because it is not in ``_REASONING_EFFORT_TO_THINK``. Default is ``medium``.
    """
    values: list[str] = []
    for level in _REASONING_EFFORT_TO_THINK.values():
        if isinstance(level, str) and level not in values:
            values.append(level)
    return {"values": values, "default": "medium"}


def _json_schema_meta_from_response_format(
    response_format: Any,
) -> tuple[str | None, bool | None]:
    """Return (name, strict) from an OpenAI `response_format` wrapper (#1008)."""
    if not isinstance(response_format, dict) or response_format.get("type") != "json_schema":
        return None, None
    wrapper = response_format.get("json_schema")
    if not isinstance(wrapper, dict):
        return None, None
    name = wrapper.get("name")
    if not isinstance(name, str) or not name.strip():
        name = None
    else:
        name = name.strip()
    strict = wrapper.get("strict")
    if not isinstance(strict, bool):
        strict = None
    return name, strict


def _json_schema_from_response_format(response_format: Any) -> dict[str, Any] | None:
    """Return the JSON Schema object from an OpenAI `response_format`, or None."""
    if not isinstance(response_format, dict) or response_format.get("type") != "json_schema":
        return None
    wrapper = response_format.get("json_schema")
    if isinstance(wrapper, dict) and isinstance(wrapper.get("schema"), dict):
        return wrapper["schema"]
    if isinstance(wrapper, dict) and wrapper.get("name") and "schema" not in wrapper:
        # `{name, schema}` is the usual shape; a bare schema object is also seen.
        return None
    if isinstance(wrapper, dict) and any(
        key in wrapper for key in ("type", "properties", "$schema")
    ):
        return wrapper
    return None


def _json_schema_from_output_format(output_format: Any) -> dict[str, Any] | None:
    """Return the JSON Schema object from Anthropic `output_format`, or None."""
    if not isinstance(output_format, dict) or output_format.get("type") != "json_schema":
        return None
    schema = output_format.get("schema")
    if isinstance(schema, dict):
        return schema
    return _json_schema_from_response_format(output_format)


def _normalize_speed(raw: Any) -> str | None:
    """Anthropic top-level ``speed`` (fast|standard) (#1702)."""
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower()
    if key in {"fast", "standard"}:
        return key
    if key:
        return key
    return None


def _normalize_service_tier(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    return text or None


def merge_gated_dropped_params(sampling: Any, target: Any) -> None:
    """Copy capability-gate drops onto a response meta or stream outcome."""
    if sampling is None or target is None:
        return
    names = list(getattr(sampling, "gated_dropped_params", None) or [])
    if not names:
        return
    existing = list(getattr(target, "dropped_params", None) or [])
    for name in names:
        if name not in existing:
            existing.append(name)
    target.dropped_params = existing


def normalize_reasoning_effort(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    return text or None


def apply_reasoning_exclude_to_delta(
    delta: dict[str, Any], *, exclude: bool
) -> dict[str, Any]:
    """Drop reasoning fields from a stream delta when exclude is set (#2283/#2299)."""
    if not exclude:
        return delta
    if "reasoning" not in delta and "reasoning_content" not in delta:
        return delta
    out = dict(delta)
    out.pop("reasoning", None)
    out.pop("reasoning_content", None)
    return out


def _normalize_ollama_think(raw: Any) -> tuple[bool | str | None, str | None]:
    """Return (ollama_think_value, reasoning_effort) from a facade `think` (#1011)."""
    if isinstance(raw, bool):
        return raw, ("medium" if raw else "minimal")
    if isinstance(raw, str):
        level = raw.strip().lower()
        if level in {"low", "medium", "high", "max"}:
            # OpenAI reasoning_effort has no `max`; map it to high for L6.
            effort = "high" if level == "max" else level
            return level, effort
    return None, None


def _normalize_parallel_tool_calls(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    return None


def _normalize_logit_bias(raw: Any) -> dict[str, float] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    out: dict[str, float] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return out or None


def _normalize_top_logprobs(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw >= 0:
        return raw
    return None


def _normalize_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    return None


def _normalize_str(raw: Any) -> str | None:
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    return None


def _normalize_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict) and raw:
        return dict(raw)
    return None


def _normalize_thinking(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict) and raw:
        return dict(raw)
    return None


def _thinking_type(thinking: dict[str, Any] | None) -> str | None:
    if not thinking:
        return None
    kind = thinking.get("type")
    if isinstance(kind, str) and kind.strip():
        return kind.strip().lower()
    return None


def reasoning_effort_from_thinking(thinking: dict[str, Any] | None) -> str | None:
    """Map Anthropic request-level thinking onto reasoning_effort (#1009).

    ``type: disabled`` / ``between_tools`` → no local think (#1828). Otherwise
    budget_tokens buckets: ≤2048 → low, ≤8192 → medium, else → high. Enabled
    without a budget → medium.
    """
    if not thinking:
        return None
    kind = _thinking_type(thinking)
    if kind in {"disabled", "between_tools"}:
        return None
    budget = thinking.get("budget_tokens")
    if isinstance(budget, bool) or not isinstance(budget, int):
        if kind == "enabled":
            return "medium"
        return None
    if budget <= 2048:
        return "low"
    if budget <= 8192:
        return "medium"
    return "high"


def _thinking_has_budget_tokens(thinking: dict[str, Any] | None) -> bool:
    if not thinking:
        return False
    budget = thinking.get("budget_tokens")
    return isinstance(budget, int) and not isinstance(budget, bool)


def reasoning_effort_from_output_config(
    output_config: dict[str, Any] | None,
) -> str | None:
    """Map Anthropic ``output_config.effort`` onto reasoning_effort (#1230).

    Known Anthropic levels ``xhigh`` / ``max`` floor to ``high`` for local think;
    other strings pass through so unknown values never crash.
    """
    if not output_config:
        return None
    effort = normalize_reasoning_effort(output_config.get("effort"))
    if effort is None:
        return None
    if effort in {"xhigh", "max"}:
        return "high"
    return effort


def reasoning_effort_from_anthropic(
    thinking: dict[str, Any] | None,
    output_config: dict[str, Any] | None,
) -> str | None:
    """Resolve local reasoning_effort from thinking + output_config (#1009/#1230).

    Budget tokens win when present. Otherwise ``output_config.effort`` applies
    when thinking is adaptive or when effort is set without a budget.
    """
    if _thinking_has_budget_tokens(thinking):
        return reasoning_effort_from_thinking(thinking)
    config_effort = reasoning_effort_from_output_config(output_config)
    if config_effort is not None:
        kind = (thinking or {}).get("type")
        adaptive = isinstance(kind, str) and kind.strip().lower() == "adaptive"
        if adaptive or not _thinking_has_budget_tokens(thinking):
            return config_effort
    return reasoning_effort_from_thinking(thinking)


def _normalize_modalities(raw: Any) -> list[str] | None:
    if not isinstance(raw, list) or not raw:
        return None
    out = [str(item) for item in raw if item]
    return out or None


def _normalize_n(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw >= 1:
        return raw
    return None


def _normalize_compaction_trigger(raw: Any) -> int | str | bool | dict[str, Any] | None:
    """Parse Codex ``compaction_trigger`` permissively without 400 (#2514)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return True if raw else None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    if isinstance(raw, dict):
        return dict(raw) if raw else None
    return None


def compaction_trigger_threshold(trigger: Any) -> int | None:
    """Extract a positive token threshold from ``compaction_trigger``, if any (#2514)."""
    if isinstance(trigger, int) and not isinstance(trigger, bool) and trigger > 0:
        return trigger
    if isinstance(trigger, dict):
        for key in ("compact_threshold", "threshold", "max_tokens", "tokens"):
            val = trigger.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
    return None


class SamplingParams(BaseModel):
    """Generation controls, in OpenAI's vocabulary."""

    model_config = ConfigDict(extra="ignore")

    max_tokens: int | None = None
    top_p: float | None = None
    top_k: int | None = None
    stop: list[str] | None = None
    seed: int | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    response_format_json: bool = False
    # OpenAI structured outputs (`type: json_schema`). None when absent / invalid.
    json_schema: dict[str, Any] | None = None
    # Client-supplied wrapper fields for openai-kind payloads (#1008).
    json_schema_name: str | None = None
    json_schema_strict: bool | None = None
    # str ("auto"/"none"/"required") or OpenAI function object; forwarded to L6 (#934).
    tool_choice: str | dict[str, Any] | None = None
    n: int | None = None
    logprobs: bool | None = None
    # Client reasoning_effort (minimal|low|medium|high|xhigh); forwarded / mapped (#297/#2359).
    reasoning_effort: str | None = None
    # Client service_tier (flex|standard|priority|fast|ultrafast); forwarded / mapped (#430, #1519).
    service_tier: str | None = None
    # Anthropic Messages ``speed`` (fast|standard). Gated before egress (#1702).
    speed: str | None = None
    # Set by the router when speed/service_tier was cleared. Not forwarded.
    gate_warning: str | None = None
    # Params rewritten by a capability gate (flex → standard). Not forwarded.
    gated_dropped_params: list[str] | None = None
    # Agent SDK / OpenAI chat knobs (#940).
    parallel_tool_calls: bool | None = None
    logit_bias: dict[str, float] | None = None
    top_logprobs: int | None = None
    # Remaining OpenAI chat knobs forwarded on openai-kind backends (#1007).
    store: bool | None = None
    metadata: dict[str, Any] | None = None
    prediction: dict[str, Any] | None = None
    modalities: list[str] | None = None
    audio: dict[str, Any] | None = None
    verbosity: str | None = None
    web_search_options: dict[str, Any] | None = None
    # Anthropic request-level thinking object (#1009).
    thinking: dict[str, Any] | None = None
    # Anthropic output_config (effort knob) (#1230).
    output_config: dict[str, Any] | None = None
    # Facade top-level Ollama `think` (bool or level string) (#1011).
    ollama_think_value: bool | str | None = None
    # Facade top-level Ollama `keep_alive` (duration string or number) (#1011).
    keep_alive: Any | None = None
    # Ollama 0.34 tool search / response compaction (#1066). Forwarded on
    # Ollama hops; declared via dropped_params on cache / non-Ollama tiers.
    tool_search: Any | None = None
    response_compaction: Any | None = None
    # OpenAI prompt-caching (#1137). Forwarded on openai-kind L6; dropped locally.
    prompt_cache_key: str | None = None
    prompt_cache_retention: str | None = None
    prompt_cache_options: dict[str, Any] | None = None
    # Anthropic top-level cache_control (#2221). Forwarded on Anthropic L6 only;
    # never leaked to OpenAI / local payloads. Client value beats frontier.auto_caching.
    cache_control: dict[str, Any] | None = None
    # Responses multi-agent beta (#1478). Forwarded on L6; fail-closed locally.
    multi_agent: dict[str, Any] | None = None
    # Responses truncation auto|disabled (#2215). Enforced locally; forwarded on
    # OpenAI Responses upstream hops only (not chat completions).
    truncation: str | None = None
    # OpenRouter context_management (compaction) (#2464). Forwarded on Responses
    # L6; engages compact-to-fit locally when type=compaction is present.
    context_management: list[dict[str, Any]] | None = None
    # Codex compaction_trigger on chat-completions / Messages / Responses (#2514).
    # Engages compact-to-fit locally when enabled; forwarded on OpenAI/Responses L6.
    compaction_trigger: int | str | bool | dict[str, Any] | None = None
    # Responses-only max_tool_calls (#2256). Never forwarded on chat bridges;
    # always listed in dropped_params when set (honesty until round enforcement).
    max_tool_calls: int | None = None
    # OpenRouter reasoning.exclude — strip reasoning from chat responses (#2283).
    reasoning_exclude: bool = False
    # OpenRouter reasoning fields we cannot honor; always in dropped_params (#2283).
    reasoning_dropped: list[str] | None = None

    @classmethod
    def from_openai_body(cls, body: dict[str, Any]) -> SamplingParams:
        """Read what a chat-completions body asked for, ignoring the rest."""
        stop = body.get("stop")
        if isinstance(stop, str):
            stop = [stop]
        elif isinstance(stop, list):
            stop = [str(item) for item in stop if item]
        else:
            stop = None

        # max_completion_tokens supersedes max_tokens in newer clients. Both keys
        # are usually present with one set to None, so a `get` default is not
        # enough — it would read the explicit None and stop there.
        raw_max = body.get("max_completion_tokens")
        if raw_max is None:
            raw_max = body.get("max_tokens")
        max_tokens = int(raw_max) if isinstance(raw_max, int) and raw_max > 0 else None

        response_format = body.get("response_format")
        wants_json = (
            isinstance(response_format, dict)
            and response_format.get("type") == "json_object"
        )
        json_schema = _json_schema_from_response_format(response_format)
        json_schema_name: str | None = None
        json_schema_strict: bool | None = None
        if (
            isinstance(response_format, dict)
            and response_format.get("type") == "json_schema"
        ):
            if json_schema is None:
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event("json_schema_ignored", {"reason": "malformed"})
            else:
                wants_json = True
                json_schema_name, json_schema_strict = _json_schema_meta_from_response_format(
                    response_format
                )

        tool_choice = body.get("tool_choice")
        if isinstance(tool_choice, dict):
            # Keep the object so L6 can force a specific function (#934).
            pass
        elif not isinstance(tool_choice, str):
            tool_choice = None

        flat_effort = normalize_reasoning_effort(body.get("reasoning_effort"))
        thinking: dict[str, Any] | None = None
        reasoning_exclude = False
        reasoning_dropped: list[str] = []
        effort = flat_effort
        reasoning = body.get("reasoning")
        if isinstance(reasoning, dict):
            if "context" in reasoning and reasoning.get("context") is not None:
                reasoning_dropped.append("reasoning.context")
            if "mode" in reasoning and reasoning.get("mode") is not None:
                reasoning_dropped.append("reasoning.mode")
            if reasoning.get("exclude") is True:
                reasoning_exclude = True
            object_effort = normalize_reasoning_effort(reasoning.get("effort"))
            enabled = reasoning.get("enabled")
            raw_budget = reasoning.get("max_tokens")
            budget: int | None = None
            if (
                isinstance(raw_budget, int)
                and not isinstance(raw_budget, bool)
                and raw_budget > 0
                and enabled is not False
            ):
                budget = raw_budget
                thinking = {"type": "enabled", "budget_tokens": budget}
            # Flat reasoning_effort wins when both are sent (#2283).
            if flat_effort is None:
                if object_effort is not None:
                    effort = object_effort
                elif enabled is False:
                    effort = "none"
                    thinking = None
                elif budget is not None:
                    effort = reasoning_effort_from_thinking(thinking)
                # enabled: true alone → provider default (leave effort unset).

        return cls(
            max_tokens=max_tokens,
            top_p=body.get("top_p"),
            stop=stop or None,
            seed=body.get("seed"),
            frequency_penalty=body.get("frequency_penalty"),
            presence_penalty=body.get("presence_penalty"),
            response_format_json=wants_json,
            json_schema=json_schema,
            json_schema_name=json_schema_name,
            json_schema_strict=json_schema_strict,
            tool_choice=tool_choice,
            n=_normalize_n(body.get("n")),
            logprobs=_normalize_bool(body.get("logprobs")),
            reasoning_effort=effort,
            thinking=thinking,
            reasoning_exclude=reasoning_exclude,
            reasoning_dropped=reasoning_dropped or None,
            service_tier=_normalize_service_tier(body.get("service_tier")),
            speed=_normalize_speed(body.get("speed")),
            parallel_tool_calls=_normalize_parallel_tool_calls(
                body.get("parallel_tool_calls")
            ),
            logit_bias=_normalize_logit_bias(body.get("logit_bias")),
            top_logprobs=_normalize_top_logprobs(body.get("top_logprobs")),
            store=_normalize_bool(body.get("store")),
            metadata=_normalize_dict(body.get("metadata")),
            prediction=_normalize_dict(body.get("prediction")),
            modalities=_normalize_modalities(body.get("modalities")),
            audio=_normalize_dict(body.get("audio")),
            verbosity=_normalize_str(body.get("verbosity")),
            web_search_options=_normalize_dict(body.get("web_search_options")),
            prompt_cache_key=_normalize_str(body.get("prompt_cache_key")),
            prompt_cache_retention=_normalize_str(body.get("prompt_cache_retention")),
            prompt_cache_options=_normalize_dict(body.get("prompt_cache_options")),
            cache_control=_normalize_dict(body.get("cache_control")),
            multi_agent=_normalize_dict(body.get("multi_agent")),
            compaction_trigger=_normalize_compaction_trigger(
                body.get("compaction_trigger")
            ),
        )

    @classmethod
    def from_anthropic_body(cls, body: dict[str, Any]) -> SamplingParams:
        """Same controls under Anthropic's names.

        `max_tokens` is required by that API, so Claude Code always sends one — a
        cap daari was ignoring while advertising an Anthropic-compatible endpoint.
        """
        stop = body.get("stop_sequences")
        if isinstance(stop, str):
            stop = [stop]
        elif isinstance(stop, list):
            stop = [str(item) for item in stop if item]
        else:
            stop = None

        raw_max = body.get("max_tokens")
        thinking = _normalize_thinking(body.get("thinking"))
        output_config = _normalize_dict(body.get("output_config"))
        # Prefer modern output_config.format over legacy top-level output_format (#1260).
        format_candidate: Any = None
        config_format = output_config.get("format") if output_config else None
        if isinstance(config_format, dict) and config_format.get("type") == "json_schema":
            format_candidate = config_format
        else:
            output_format = body.get("output_format")
            if isinstance(output_format, dict) and output_format.get("type") == "json_schema":
                format_candidate = output_format
        json_schema = None
        wants_json = False
        if format_candidate is not None:
            json_schema = _json_schema_from_output_format(format_candidate)
            if json_schema is None:
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event("json_schema_ignored", {"reason": "malformed"})
            else:
                wants_json = True
        tool_choice = body.get("tool_choice")
        if isinstance(tool_choice, dict):
            pass
        elif not isinstance(tool_choice, str):
            tool_choice = None
        effort = reasoning_effort_from_anthropic(thinking, output_config)
        return cls(
            max_tokens=int(raw_max) if isinstance(raw_max, int) and raw_max > 0 else None,
            top_p=body.get("top_p"),
            top_k=body.get("top_k"),
            stop=stop or None,
            response_format_json=wants_json,
            json_schema=json_schema,
            tool_choice=tool_choice,
            service_tier=_normalize_service_tier(body.get("service_tier")),
            speed=_normalize_speed(body.get("speed")),
            thinking=thinking,
            output_config=output_config,
            metadata=_normalize_dict(body.get("metadata")),
            reasoning_effort=effort,
            cache_control=_normalize_dict(body.get("cache_control")),
            compaction_trigger=_normalize_compaction_trigger(
                body.get("compaction_trigger")
            ),
        )

    @classmethod
    def from_responses_body(cls, body: dict[str, Any]) -> SamplingParams:
        """Map Responses-native shapes onto SamplingParams (#1012).

        Chat-completions names still work when clients send them; Responses
        prefers ``reasoning.effort``, ``text.format``, etc.
        """
        mapped = dict(body)
        # Responses `store` persists the response object locally; it is not the
        # OpenAI chat `store` distillation flag (#1007 / #1013).
        mapped.pop("store", None)
        cap = body.get("max_output_tokens")
        if cap is None:
            cap = body.get("max_tokens")
        mapped["max_tokens"] = cap
        mapped["max_completion_tokens"] = None

        reasoning = body.get("reasoning")
        if isinstance(reasoning, dict) and not mapped.get("reasoning_effort"):
            effort = reasoning.get("effort")
            if effort is not None:
                mapped["reasoning_effort"] = effort

        text = body.get("text")
        if isinstance(text, dict) and not mapped.get("response_format"):
            fmt = text.get("format")
            if isinstance(fmt, dict):
                mapped["response_format"] = fmt

        truncation = body.get("truncation")
        if truncation is not None:
            if truncation in {"auto", "disabled"}:
                mapped["truncation"] = truncation
            else:
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event(
                    "responses_truncation_ignored",
                    {"truncation": truncation},
                )
                mapped.pop("truncation", None)

        # multi_agent is Responses-native; keep it even if chat body ignored it.
        if "multi_agent" in body and "multi_agent" not in mapped:
            mapped["multi_agent"] = body.get("multi_agent")

        # max_tool_calls is Responses-only; from_openai_body ignores unknown keys.
        mapped.pop("max_tool_calls", None)
        # context_management is Responses/OpenRouter-native (#2464).
        mapped.pop("context_management", None)

        params = cls.from_openai_body(mapped)
        if truncation in {"auto", "disabled"}:
            params.truncation = truncation
        raw_cap = body.get("max_tool_calls")
        if isinstance(raw_cap, int) and not isinstance(raw_cap, bool) and raw_cap >= 1:
            params.max_tool_calls = raw_cap
        raw_cm = body.get("context_management")
        if isinstance(raw_cm, list):
            params.context_management = [row for row in raw_cm if isinstance(row, dict)]
        return params

    @classmethod
    def from_ollama_options(cls, options: dict[str, Any] | None) -> SamplingParams:
        """The facade's clients speak Ollama's own option names."""
        options = options or {}
        stop = options.get("stop")
        if isinstance(stop, str):
            stop = [stop]
        elif isinstance(stop, list):
            stop = [str(item) for item in stop if item]
        else:
            stop = None

        cap = options.get("num_predict")
        wants_json = False
        json_schema = None
        fmt = options.get("format")
        if fmt == "json" or fmt is True:
            wants_json = True
        elif isinstance(fmt, dict):
            # Schema object (or OpenAI-shaped wrapper) for structured output.
            if isinstance(fmt.get("schema"), dict):
                json_schema = fmt["schema"]
            elif any(key in fmt for key in ("type", "properties", "$schema")):
                json_schema = fmt
            if json_schema is not None:
                wants_json = True

        return cls(
            # -1 and -2 are Ollama's "unlimited" and "fill context"; leaving them
            # unset means the same thing without pretending it was a request.
            max_tokens=int(cap) if isinstance(cap, int) and cap > 0 else None,
            top_p=options.get("top_p"),
            top_k=options.get("top_k"),
            stop=stop or None,
            seed=options.get("seed"),
            response_format_json=wants_json,
            json_schema=json_schema,
        )

    @classmethod
    def from_ollama_facade(
        cls,
        options: dict[str, Any] | None,
        *,
        think: Any = None,
        format: Any = None,
        keep_alive: Any = None,
        logprobs: Any = None,
        top_logprobs: Any = None,
        tool_search: Any = None,
        response_compaction: Any = None,
        tool_choice: Any = None,
    ) -> SamplingParams:
        """Merge top-level Ollama facade knobs into SamplingParams (#1011 / #1031 / #1066)."""
        merged = dict(options or {})
        if format is not None and "format" not in merged:
            merged["format"] = format
        params = cls.from_ollama_options(merged)
        think_value, effort = _normalize_ollama_think(think)
        updates: dict[str, Any] = {}
        if think_value is not None:
            updates["ollama_think_value"] = think_value
        if effort is not None:
            updates["reasoning_effort"] = effort
        if keep_alive is not None:
            updates["keep_alive"] = keep_alive
        normalized_logprobs = _normalize_bool(logprobs)
        if normalized_logprobs is not None:
            updates["logprobs"] = normalized_logprobs
        normalized_top = _normalize_top_logprobs(top_logprobs)
        if normalized_top is not None:
            updates["top_logprobs"] = normalized_top
        if tool_search is not None:
            updates["tool_search"] = tool_search
        if response_compaction is not None:
            updates["response_compaction"] = response_compaction
        if isinstance(tool_choice, (str, dict)):
            updates["tool_choice"] = tool_choice
        if updates:
            return params.model_copy(update=updates)
        return params

    def ollama_options(self) -> dict[str, Any]:
        """The subset Ollama's `options` block understands."""
        options: dict[str, Any] = {}
        if self.max_tokens is not None:
            options["num_predict"] = self.max_tokens
        if self.top_p is not None:
            options["top_p"] = self.top_p
        if self.top_k is not None:
            options["top_k"] = self.top_k
        if self.stop:
            options["stop"] = list(self.stop)
        if self.seed is not None:
            options["seed"] = self.seed
        # Native Ollama options on the same scale as OpenAI (#2817).
        if self.frequency_penalty is not None:
            options["frequency_penalty"] = self.frequency_penalty
        if self.presence_penalty is not None:
            options["presence_penalty"] = self.presence_penalty
        return options

    def ollama_format(self) -> str | dict[str, Any] | None:
        """Ollama takes JSON mode as a top-level `format`, not an option.

        A structured-output schema is passed through as the format object
        (#398). `json_object` stays the string `"json"`.
        """
        if self.json_schema:
            return self.json_schema
        return "json" if self.response_format_json else None

    def ollama_think(self) -> bool | str | None:
        """Ollama top-level `think`: facade value, else reasoning_effort map."""
        if self.ollama_think_value is not None:
            return self.ollama_think_value
        effort = normalize_reasoning_effort(self.reasoning_effort)
        if effort is None:
            return None
        if effort not in _REASONING_EFFORT_TO_THINK:
            return None
        return _REASONING_EFFORT_TO_THINK[effort]

    def openai_payload(self, *, degrade_allowed_tools: bool = False) -> dict[str, Any]:
        """Parameters to forward verbatim to an OpenAI-compatible provider.

        `top_k` is left out on purpose: it is not in the chat-completions schema and
        strict providers reject an unknown field with a 400.

        ``degrade_allowed_tools=True`` for local OpenAI-compat facades: strip the
        ``allowed_tools`` object to ``auto``/``required`` (#2251). Frontier OpenAI
        keeps the raw shape (default).
        """
        payload: dict[str, Any] = {}
        for name in (
            "max_tokens",
            "top_p",
            "seed",
            "presence_penalty",
            "frequency_penalty",
            "reasoning_effort",
            "service_tier",
            "parallel_tool_calls",
            "top_logprobs",
            "n",
            "logprobs",
            "store",
            "verbosity",
        ):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if self.stop:
            payload["stop"] = list(self.stop)
        if self.logit_bias:
            payload["logit_bias"] = dict(self.logit_bias)
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        if self.prediction:
            payload["prediction"] = dict(self.prediction)
        if self.modalities:
            payload["modalities"] = list(self.modalities)
        if self.audio:
            payload["audio"] = dict(self.audio)
        if self.web_search_options:
            payload["web_search_options"] = dict(self.web_search_options)
        if self.prompt_cache_key is not None:
            payload["prompt_cache_key"] = self.prompt_cache_key
        if self.prompt_cache_retention is not None:
            payload["prompt_cache_retention"] = self.prompt_cache_retention
        if self.prompt_cache_options:
            payload["prompt_cache_options"] = dict(self.prompt_cache_options)
        if self.multi_agent:
            payload["multi_agent"] = dict(self.multi_agent)
        if self.json_schema:
            wrapper: dict[str, Any] = {
                "name": self.json_schema_name or "daari",
                "schema": self.json_schema,
            }
            if self.json_schema_strict is not None:
                wrapper["strict"] = self.json_schema_strict
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": wrapper,
            }
        elif self.response_format_json:
            payload["response_format"] = {"type": "json_object"}
        if self.tool_choice is not None:
            choice = self.tool_choice
            if degrade_allowed_tools:
                choice = degrade_allowed_tools_choice(choice)
            payload["tool_choice"] = choice
        return payload

    def ollama_034_knob_names(self) -> list[str]:
        """Names of Ollama 0.34 knobs present on this request (#1066)."""
        names: list[str] = []
        if self.tool_search is not None:
            names.append("tool_search")
        if self.response_compaction is not None:
            names.append("response_compaction")
        return names

    def unsupported_locally(self, *, ollama: bool = True) -> list[str]:
        """Human-readable notes for parameters a local model cannot honor.

        ``ollama=False`` keeps the earlier `presence_penalty` report for MLX
        and OpenAI-compat local backends (#2817).
        """
        notes: list[str] = []
        if not ollama and self.presence_penalty is not None:
            notes.append("presence_penalty has no local equivalent and was ignored")
        if self.n is not None and self.n > 1:
            notes.append(f"n {self.n} requested; daari returns a single choice")
        if self.logprobs:
            notes.append("logprobs are not available from local models")
        if self.top_logprobs is not None:
            notes.append("top_logprobs are not available from local models")
        if self.logit_bias:
            notes.append("logit_bias has no local equivalent and was ignored")
        if self.parallel_tool_calls is not None:
            notes.append("parallel_tool_calls is not enforced on local models")
        if self.tool_choice == "required" or isinstance(self.tool_choice, dict):
            notes.append("tool_choice required cannot be forced locally; treated as auto")
        if self.store is not None:
            notes.append("store is not available from local models")
        if self.metadata:
            notes.append("metadata is not available from local models")
        if self.prediction:
            notes.append("prediction is not available from local models")
        if self.modalities:
            notes.append("modalities are not available from local models")
        if self.audio:
            notes.append("audio output is not available from local models")
        if self.verbosity is not None:
            notes.append("verbosity is not available from local models")
        # web_search_options escalate to L6 or fail closed (#1295) — not a soft note.
        if self.prompt_cache_key is not None:
            notes.append("prompt_cache_key is not available from local models")
        if self.prompt_cache_retention is not None:
            notes.append("prompt_cache_retention is not available from local models")
        if self.prompt_cache_options:
            notes.append("prompt_cache_options are not available from local models")
        if self.cache_control:
            notes.append("cache_control is not available from local models")
        if _thinking_type(self.thinking) == "between_tools":
            notes.append(
                "thinking.type between_tools is not available on local models; "
                "treated as disabled (no up-front think)"
            )
        if self.max_tool_calls is not None:
            notes.append(
                "max_tool_calls is Responses-native and is not enforced yet; "
                "declared via dropped_params"
            )
        if self.compaction_trigger is not None:
            notes.append("compaction_trigger is not available from local models")
        for name in self.reasoning_dropped or []:
            notes.append(f"{name} is not supported and was ignored")
        return notes

    def unsupported_non_ollama(self) -> list[str]:
        """Notes for Ollama-only 0.34 knobs when the hop is not Ollama (#1066)."""
        notes: list[str] = []
        if self.tool_search is not None:
            notes.append("tool_search requires an Ollama hop and was ignored")
        if self.response_compaction is not None:
            notes.append("response_compaction requires an Ollama hop and was ignored")
        return notes

    def dropped_param_names(self, *, ollama: bool = True) -> list[str]:
        """Stable, comma-header-ready names for knobs local tiers cannot honor (#1013)."""
        names: list[str] = []
        if not ollama and self.presence_penalty is not None:
            names.append("presence_penalty")
        if self.n is not None and self.n > 1:
            names.append("n")
        if self.logprobs:
            names.append("logprobs")
        if self.top_logprobs is not None:
            names.append("top_logprobs")
        if self.logit_bias:
            names.append("logit_bias")
        if self.parallel_tool_calls is not None:
            names.append("parallel_tool_calls")
        if self.tool_choice == "required" or isinstance(self.tool_choice, dict):
            names.append("tool_choice")
        if self.store is not None:
            names.append("store")
        if self.metadata:
            names.append("metadata")
        if self.prediction:
            names.append("prediction")
        if self.modalities:
            names.append("modalities")
        if self.audio:
            names.append("audio")
        if self.verbosity is not None:
            names.append("verbosity")
        # web_search_options are never silently dropped (#1295).
        if self.prompt_cache_key is not None:
            names.append("prompt_cache_key")
        if self.prompt_cache_retention is not None:
            names.append("prompt_cache_retention")
        if self.prompt_cache_options:
            names.append("prompt_cache_options")
        if self.cache_control:
            names.append("cache_control")
        if _thinking_type(self.thinking) == "between_tools":
            names.append("thinking.between_tools")
        if self.max_tool_calls is not None:
            names.append("max_tool_calls")
        if self.compaction_trigger is not None:
            names.append("compaction_trigger")
        for name in self.reasoning_dropped or []:
            if name not in names:
                names.append(name)
        return names

    def honored_fields(self) -> dict[str, Any]:
        """Only what actually reaches a backend, for cache keying."""
        data: dict[str, Any] = {}
        for name in (
            "max_tokens",
            "top_p",
            "top_k",
            "seed",
            "frequency_penalty",
            "presence_penalty",
            "reasoning_effort",
            "service_tier",
            "speed",
            "parallel_tool_calls",
            "top_logprobs",
        ):
            value = getattr(self, name)
            if value is not None:
                data[name] = value
        if self.stop:
            data["stop"] = list(self.stop)
        if self.logit_bias:
            data["logit_bias"] = dict(self.logit_bias)
        if self.json_schema:
            fmt: dict[str, Any] = {"type": "json_schema", "schema": self.json_schema}
            if self.json_schema_name is not None:
                fmt["name"] = self.json_schema_name
            if self.json_schema_strict is not None:
                fmt["strict"] = self.json_schema_strict
            data["response_format"] = fmt
        elif self.response_format_json:
            data["response_format"] = "json_object"
        if self.tool_choice == "none":
            data["tool_choice"] = self.tool_choice
        allowed = parse_allowed_tools_choice(self.tool_choice)
        if allowed is not None:
            # Constrained vs unconstrained turns must not share L0/L1 (#2251).
            mode, names = allowed
            data["allowed_tools"] = {"mode": mode, "tools": list(names)}
        if self.tool_search is not None:
            data["tool_search"] = self.tool_search
        if self.response_compaction is not None:
            data["response_compaction"] = self.response_compaction
        return data

    def cache_fingerprint(self) -> str:
        """Stable digest of the parameters that change the answer.

        Empty when nothing was asked for, so requests that set no parameters keep
        hitting entries written before this existed.
        """
        honored = self.honored_fields()
        if not honored:
            return ""
        return hashlib.sha256(
            json.dumps(honored, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]


def max_tokens_held(body: dict[str, Any], cap: int) -> bool:
    """True when the provider bound generation to `cap` tokens.

    Watchdog E2E used to assert the word "twenty" was absent from the text.
    Models can mention that word inside an 8-token answer; usage + finish_reason
    are the contract (#244 / #213 / #217 / #220).
    """
    usage = body.get("usage") or {}
    completion = usage.get("completion_tokens")
    if not isinstance(completion, int) or completion > cap:
        return False
    finish = ((body.get("choices") or [{}])[0] or {}).get("finish_reason")
    return finish in {"length", "stop"}
