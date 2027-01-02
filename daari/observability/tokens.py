"""Token counting helpers (#156).

Every count in daari used to be `len(chars) // 4`. Providers actually report
usage — Ollama as `prompt_eval_count`/`eval_count`, OpenAI-shaped APIs as a
`usage` object — so read it when present and fall back to the estimate only
when it is genuinely absent, flagging that it happened.
"""

from __future__ import annotations

from typing import Any

CHARS_PER_TOKEN = 4


def estimate_tokens(chars: int) -> int:
    return max(0, chars) // CHARS_PER_TOKEN


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0:
        return None
    return int(value)


def ollama_cached_tokens(data: dict[str, Any]) -> int | None:
    """Ollama prompt-cache reuse from ``prompt_eval_cached_count`` (#2839)."""
    if not isinstance(data, dict):
        return None
    return _positive_int(data.get("prompt_eval_cached_count"))


def openai_cached_tokens(data: dict[str, Any]) -> int | None:
    """OpenAI-compat ``usage.prompt_tokens_details.cached_tokens`` (#2839)."""
    if not isinstance(data, dict):
        return None
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else data
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    if not isinstance(details, dict):
        return None
    return _positive_int(details.get("cached_tokens"))


def ollama_token_usage(
    data: dict[str, Any], request: Any, content: str
) -> tuple[int, int, bool]:
    """(input_tokens, output_tokens, estimated) from an Ollama /api/chat body."""
    reported_in = _positive_int(data.get("prompt_eval_count"))
    reported_out = _positive_int(data.get("eval_count"))
    if reported_in is not None and reported_out is not None:
        return reported_in, reported_out, False
    prompt_chars = sum(len(message.content or "") for message in request.messages)
    return (
        reported_in if reported_in is not None else estimate_tokens(prompt_chars),
        reported_out if reported_out is not None else estimate_tokens(len(content)),
        True,
    )


def nested_agent_usages(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Per-agent usage rows from known multi_agent nested shapes (#1500).

    OpenAI's published Responses multi_agent schema aggregates subagent tokens
    into top-level ``usage``. Some payloads (or future schema) also expose a
    breakdown via ``agent_usages`` / ``usage_by_agent`` / ``usage.agents``.

    A row's declared subagent model (``model`` / ``model_id`` / ``agent.model``)
    is copied as ``model`` so spend can bill it at its own catalog rate (#1553).
    """
    if not isinstance(data, dict):
        return []
    candidates: list[Any] = []
    for key in ("agent_usages", "usage_by_agent"):
        raw = data.get(key)
        if isinstance(raw, list):
            candidates.extend(raw)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    for key in ("agent_usages", "usage_by_agent", "agents"):
        raw = usage.get(key)
        if isinstance(raw, list):
            candidates.extend(raw)
    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            item_usage = item.get("usage")
            agent = item.get("agent") if isinstance(item.get("agent"), dict) else {}
            agent_id = (
                item.get("agent_id")
                or agent.get("agent_id")
                or agent.get("agent_name")
                or item.get("id")
            )
            if isinstance(item_usage, dict) and agent_id:
                row = dict(item_usage)
                row.setdefault("agent_id", agent_id)
                item_model = _declared_model(item) or _declared_model(agent)
                if item_model and not _declared_model(row):
                    row["model"] = item_model
                candidates.append(row)

    rows: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        agent_id = (
            raw.get("agent_id")
            or raw.get("id")
            or raw.get("name")
            or raw.get("agent_name")
        )
        inp = _positive_int(
            raw.get("prompt_tokens") if raw.get("prompt_tokens") is not None else raw.get("input_tokens")
        )
        out = _positive_int(
            raw.get("completion_tokens")
            if raw.get("completion_tokens") is not None
            else raw.get("output_tokens")
        )
        cost_raw = raw.get("cost")
        cost = float(cost_raw) if isinstance(cost_raw, (int, float)) else None
        model = _declared_model(raw)
        if agent_id is None and inp is None and out is None and cost is None:
            continue
        key = (str(agent_id or ""), inp, out, cost, model)
        if key in seen:
            continue
        seen.add(key)
        row: dict[str, Any] = {}
        if agent_id is not None:
            row["agent_id"] = str(agent_id)
        if inp is not None:
            row["input_tokens"] = inp
        if out is not None:
            row["output_tokens"] = out
        if cost is not None:
            row["cost"] = cost
        if model is not None:
            row["model"] = model
        rows.append(row)
    return rows


def _declared_model(raw: Any) -> str | None:
    """Subagent model id from ``model`` / ``model_id`` / nested ``agent.model``."""
    if not isinstance(raw, dict):
        return None
    for key in ("model", "model_id"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    agent = raw.get("agent")
    if isinstance(agent, dict):
        for key in ("model", "model_id"):
            value = agent.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def iteration_usage_totals(data: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """Sum input, output, cache-read, and cache-write across ``usage.iterations``.

    Anthropic compaction reports the summarization pass only in this array;
    top-level counters exclude it (#2831). Returns ``None`` when the array is
    absent or empty so the no-iterations path stays unchanged.
    """
    if not isinstance(data, dict):
        return None
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    iterations = usage.get("iterations")
    if not isinstance(iterations, list) or not iterations:
        return None
    inp = out = cached = write = 0
    saw = False
    for raw in iterations:
        if not isinstance(raw, dict):
            continue
        saw = True
        row_in = _positive_int(
            raw.get("input_tokens")
            if raw.get("input_tokens") is not None
            else raw.get("prompt_tokens")
        )
        row_out = _positive_int(
            raw.get("output_tokens")
            if raw.get("output_tokens") is not None
            else raw.get("completion_tokens")
        )
        row_cached = _positive_int(
            raw.get("cache_read_input_tokens")
            if raw.get("cache_read_input_tokens") is not None
            else raw.get("cached_tokens")
        )
        row_write = _positive_int(
            raw.get("cache_creation_input_tokens")
            if raw.get("cache_creation_input_tokens") is not None
            else raw.get("cache_write_tokens")
        )
        if row_in is not None:
            inp += row_in
        if row_out is not None:
            out += row_out
        if row_cached is not None:
            cached += row_cached
        if row_write is not None:
            write += row_write
    if not saw:
        return None
    return inp, out, cached, write


def bill_iteration_undercount(
    billed_in: int, billed_out: int, data: dict[str, Any]
) -> tuple[int, int]:
    """Add compaction-iteration tokens when their sum exceeds billed usage (#2831)."""
    totals = iteration_usage_totals(data)
    if totals is None:
        return billed_in, billed_out
    iter_in, iter_out, _cached, _write = totals
    if iter_in + iter_out <= billed_in + billed_out:
        return billed_in, billed_out
    return billed_in + max(0, iter_in - billed_in), billed_out + max(0, iter_out - billed_out)


def openai_token_usage(
    data: dict[str, Any], prompt_chars: int, content: str
) -> tuple[int, int, bool]:
    """(input_tokens, output_tokens, estimated) from an OpenAI-shaped response.

    When nested multi_agent usages are present and top-level ``usage`` already
    covers them (OpenAI aggregated path), keep the top-level totals. When
    top-level under-counts relative to the nested sum, add parent + nested so
    the ledger is not silently short (#1500).

    Anthropic ``usage.iterations`` is billed the same way when the summed
    iteration tokens exceed the top-level counters (#2831).
    """
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    reported_in = _positive_int(usage.get("prompt_tokens") or usage.get("input_tokens"))
    reported_out = _positive_int(
        usage.get("completion_tokens") or usage.get("output_tokens")
    )
    agents = nested_agent_usages(data)
    nested_in = sum(int(a["input_tokens"]) for a in agents if "input_tokens" in a)
    nested_out = sum(int(a["output_tokens"]) for a in agents if "output_tokens" in a)
    has_nested_tokens = any("input_tokens" in a or "output_tokens" in a for a in agents)
    if has_nested_tokens:
        if (
            reported_in is not None
            and reported_out is not None
            and reported_in >= nested_in
            and reported_out >= nested_out
        ):
            billed_in, billed_out, estimated = reported_in, reported_out, False
        else:
            meter_in = (reported_in or 0) + nested_in
            meter_out = (reported_out or 0) + nested_out
            if meter_in > 0 or meter_out > 0:
                billed_in, billed_out, estimated = meter_in, meter_out, False
            elif reported_in is not None and reported_out is not None:
                billed_in, billed_out, estimated = reported_in, reported_out, False
            else:
                billed_in = reported_in if reported_in is not None else estimate_tokens(prompt_chars)
                billed_out = (
                    reported_out if reported_out is not None else estimate_tokens(len(content))
                )
                estimated = True
    elif reported_in is not None and reported_out is not None:
        billed_in, billed_out, estimated = reported_in, reported_out, False
    else:
        billed_in = reported_in if reported_in is not None else estimate_tokens(prompt_chars)
        billed_out = reported_out if reported_out is not None else estimate_tokens(len(content))
        estimated = True
    next_in, next_out = bill_iteration_undercount(billed_in, billed_out, data)
    if (next_in, next_out) != (billed_in, billed_out):
        estimated = False
    return next_in, next_out, estimated


def response_token_usage(response: Any, prompt_chars: int) -> tuple[int, int, bool]:
    """Token counts for an InternalResponse, estimating only what is missing."""
    meta = response.daari_meta
    reported_in = _positive_int(getattr(meta, "input_tokens", None))
    reported_out = _positive_int(getattr(meta, "output_tokens", None))
    estimated = bool(getattr(meta, "usage_estimated", True))
    if reported_in is None:
        reported_in = estimate_tokens(prompt_chars)
        estimated = True
    if reported_out is None:
        reported_out = estimate_tokens(len(response.content or ""))
        estimated = True
    return reported_in, reported_out, estimated
