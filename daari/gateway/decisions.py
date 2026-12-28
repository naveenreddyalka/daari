"""POST /v1/decisions — OpenAI Decisions beta on local models + gpt-6-luna (#1474)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from daari.gateway.client_errors import (
    backend_unavailable_message,
    request_deadline_response,
    summarize_upstream_failure,
)
from daari.gateway.l6_passthrough import (
    FrontierBindingError,
    RegionUnavailable,
    frontier_binding_error_response,
    frontier_binding_from_request,
    is_slot_failure,
    post_l6,
    region_pin_from_request,
    resolve_l6_targets,
)
from daari.gateway.request_log import log_gateway_event
from daari.pricing import cost_usd, matching_model_key
from daari.router.deadline import (
    RequestDeadlineExceeded,
    bind_request_deadline,
    deadline_active,
    parse_deadline_ms,
    resolve_deadline_seconds,
)

BUILTIN_LOCAL_MODELS = frozenset(
    {
        "clef",
        "clef-flash",
        "nimble",
        "tev1",
        "drex-1.5",
        "microsoft-decision-1",
        # Ollama 0.40.9 d3 decision-model family (vLLM Semantic Router lineage) (#1887).
        "d3",
        "d3:2b",
        "d3:4b",
        "d3:9b",
        "d3:27b",
        # Ollama 0.40.12 Liquid AI d1 decision models on LFM3 (#1983).
        "d1",
        "d1:2b",
        "d1-omni",
        # Ollama 0.40.15 AutoTrust (autotrust-jev) decision-model family (#2146).
        # Apple-silicon-only in this Ollama release; revisit on Linux/Windows GA.
        "autotrust-jev",
        "autotrust-jev:9b",
        "autotrust-jev:35b",
        "autotrust-jev:27b-vl",
        # Ollama 0.40.23 GA decision models (#2770). clef-2 is Apple-silicon-only
        # in that release.
        "nemotron-3.5-decision",
        "clef-2",
        "clef-2:35b",
        "d3.1-nano",
        "d3.1-nano:2b",
    }
)
# Local decision models that cannot read image inputs; images 400 instead of
# being forwarded and silently ignored (#2770).
TEXT_ONLY_LOCAL_MODELS = frozenset({"nemotron-3.5-decision"})
# Local decision models that accept image inputs, advertised as `vision` (#2770).
VISION_LOCAL_MODELS = frozenset(
    {
        "d1-omni",
        "autotrust-jev:35b",
        "autotrust-jev:27b-vl",
        "clef-2",
        "clef-2:35b",
        "d3.1-nano",
        "d3.1-nano:2b",
    }
)
# Back-compat alias for importers/tests that still reference the old name.
_LOCAL_MODELS = BUILTIN_LOCAL_MODELS
_FRONTIER_DECISIONS_KEYS = ("gpt-6-luna",)

_DATA_URI_RE = re.compile(
    r"^data:(?P<mime>[^;]+);base64,(?P<data>.+)$", re.IGNORECASE | re.DOTALL
)

_UNAVAILABLE_LOCAL = (
    "Local decisions require Ollama with /v1/systemone (0.35+) and "
    "systemone.enabled=true. Start Ollama or set ollama.base_url."
)

_UNAVAILABLE_FRONTIER = (
    "Decisions for gpt-6-luna require a configured frontier (L6) "
    "OpenAI-compatible endpoint. Set frontier.enabled=true and provide an API key."
)

_http: httpx.AsyncClient | None = None


def _shared_client() -> httpx.AsyncClient:
    global _http
    if _http is None or getattr(_http, "is_closed", False):
        from daari.router.http_pool import build_async_client

        _http = build_async_client(httpx)
    return _http


async def aclose_http() -> None:
    global _http
    if _http is not None and not getattr(_http, "is_closed", True):
        await _http.aclose()
    _http = None


class DecisionChoiceOption(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str | int | float | bool
    description: str | None = None


class DecisionLevel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str
    description: str | None = None


# OpenAI Decisions GA ceiling (was 200 in public beta) (#1886).
_MAX_DECISIONS_QUESTIONS = 400

_JUDGMENT_TYPES = ("predicate", "noul", "choice", "score", "multi_choice", "box")


def _extract_types() -> tuple[str, ...]:
    from daari.gateway.extractions import DECISIONS_EXTRACT_TYPES

    return DECISIONS_EXTRACT_TYPES


def _decision_types() -> tuple[str, ...]:
    return _JUDGMENT_TYPES + _extract_types()


class DecisionQuestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str
    name: str | None = None
    # GA: string or content-part array (input_text / input_image) (#1886).
    instructions: str | list[Any]
    choices: list[DecisionChoiceOption] | None = None
    levels: list[DecisionLevel] | None = None
    criteria: dict[str, Any] | list[Any] | None = None


class DecisionsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    input: Any | None = None
    # Top-level structured evidence (accepted + folded; GA also uses content parts) (#1886).
    input_json: Any | None = None
    questions: list[DecisionQuestion] = Field(min_length=1, max_length=_MAX_DECISIONS_QUESTIONS)
    user: str | None = None
    reference_date: str | None = None
    questions_map: bool = False

    @model_validator(mode="before")
    @classmethod
    def _flatten_questions_map(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        questions = data.get("questions")
        if not isinstance(questions, dict):
            return {**data, "questions_map": False}
        data = {**data, "questions_map": True}
        flat: list[dict[str, Any]] = []
        for key, question in questions.items():
            name = str(key).strip()
            if not name:
                raise ValueError("Question names must be non-empty")
            if not isinstance(question, dict):
                raise ValueError(f"questions.{name} must be an object")
            instructions = question.get("instructions")
            flat.append({**question, "name": name, "instructions": instructions or ""})
        data["questions"] = flat
        state = data.get("state")
        if state is not None and data.get("input") is None and data.get("input_json") is None:
            if isinstance(state, str):
                data["input"] = state
            else:
                data["input_json"] = state
        return data

    @model_validator(mode="after")
    def _check_question_types(self) -> DecisionsRequest:
        known = _decision_types()
        for question in self.questions:
            qtype = question.type.strip().lower()
            if qtype not in known:
                raise ValueError(
                    f"Unknown question type '{question.type}'. "
                    f"Supported types: {', '.join(known)}."
                )
            if qtype == "multi_choice" and not (question.choices or question.criteria):
                raise ValueError("multi_choice questions require choices or criteria")
        return self

    @model_validator(mode="after")
    def _require_input_or_input_json(self) -> DecisionsRequest:
        if self.input is None and self.input_json is None:
            raise ValueError("Either input or input_json is required")
        return self


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"type": code, "message": message}},
    )


def parse_decisions_body(raw: Any) -> DecisionsRequest | JSONResponse:
    if not isinstance(raw, dict):
        return _error(400, "invalid_request", "Request body must be a JSON object.")
    # Decisions is a non-streaming typed-judgment surface; fail honestly when
    # clients copy stream=true from chat/Responses (#1529).
    if raw.get("stream") is True:
        return _error(
            400,
            "invalid_request",
            "Streaming is unsupported for POST /v1/decisions; "
            "omit stream or set stream=false.",
        )
    questions = raw.get("questions")
    if isinstance(questions, list | dict) and len(questions) > _MAX_DECISIONS_QUESTIONS:
        return _error(
            400,
            "invalid_request",
            f"At most {_MAX_DECISIONS_QUESTIONS} questions are allowed per request.",
        )
    try:
        return DecisionsRequest.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first.get("loc", ())) or "body"
        msg = first.get("msg") or "invalid request"
        return _error(400, "invalid_request", f"{loc}: {msg}")


def is_frontier_decisions_model(model: str) -> bool:
    name = (model or "").strip()
    if not name:
        return False
    key = matching_model_key(name, {k: True for k in _FRONTIER_DECISIONS_KEYS})
    return key is not None


def local_decisions_models(settings: Any = None) -> frozenset[str]:
    """Built-in local catalog plus ``decisions.local_models`` extensions (#1590)."""
    extra: list[str] = []
    if settings is not None:
        block = getattr(settings, "decisions", None)
        raw = getattr(block, "local_models", None) if block is not None else None
        if raw:
            extra = [str(item).strip().lower() for item in raw if str(item).strip()]
    return frozenset(BUILTIN_LOCAL_MODELS | set(extra))


def _local_model_candidates(model: str) -> list[str]:
    """Lowercased id forms: full, no-tag, and after last vendor slash."""
    name = (model or "").strip().lower()
    if not name:
        return []
    no_tag = name.split(":", 1)[0]
    after_slash = no_tag.split("/")[-1]
    out: list[str] = []
    for item in (name, no_tag, after_slash):
        if item and item not in out:
            out.append(item)
    return out


def is_local_decisions_model(model: str, *, settings: Any = None) -> bool:
    catalog = local_decisions_models(settings)
    candidates = _local_model_candidates(model)
    if not candidates:
        return False
    for candidate in candidates:
        if candidate in catalog:
            return True
        for local in catalog:
            if candidate.startswith(f"{local}-") or candidate.startswith(f"{local}:"):
                return True
    return False


def normalize_decisions_model(model: str, *, settings: Any = None) -> str | None:
    """Map Decisions model ids to a canonical local or frontier target (#1485 / #1590).

    Frontier aliases (`gpt-6-luna`, `gpt-6-luna-decisions`,
    `openai/gpt-6-luna-decisions`, dated/vendor variants) collapse to
    ``gpt-6-luna``. Local catalog ids (built-in + ``decisions.local_models``)
    collapse to the matching catalog entry. Unknown ids → ``None``.
    """
    name = (model or "").strip()
    if not name:
        return None
    if is_frontier_decisions_model(name):
        return _FRONTIER_DECISIONS_KEYS[0]
    if not is_local_decisions_model(name, settings=settings):
        return None
    catalog = local_decisions_models(settings)
    candidates = _local_model_candidates(name)
    # Prefer longest catalog match so microsoft-decision-1 beats shorter prefixes.
    for local in sorted(catalog, key=len, reverse=True):
        for candidate in candidates:
            if candidate == local or candidate.startswith(f"{local}-"):
                return local
    return candidates[-1] if candidates else None


def default_local_model(settings: Any) -> str:
    routing = getattr(settings, "routing", None)
    classifier = getattr(routing, "decision_classifier", None) if routing is not None else None
    model = str(getattr(classifier, "model", "") or "").strip() if classifier else ""
    return model or "nimble"


def _parse_guardrail_probability(data: Any) -> float:
    if not isinstance(data, dict):
        raise RuntimeError("systemone returned non-object JSON")
    answers = data.get("answers")
    if not isinstance(answers, dict) or not answers:
        raise RuntimeError("systemone response missing answers")
    answer = answers.get("guardrail") or next(iter(answers.values()))
    if not isinstance(answer, dict):
        raise RuntimeError("systemone answer is not an object")
    for key in ("probability", "confidence"):
        if key in answer and answer[key] is not None:
            try:
                return max(0.0, min(1.0, float(answer[key])))
            except (TypeError, ValueError):
                break
    if "value" in answer:
        return 1.0 if bool(answer["value"]) else 0.0
    raise RuntimeError("systemone answer missing probability")


def _guardrail_predicate_payload(*, text: str, statement: str, model: str) -> dict[str, Any]:
    return {
        "model": model,
        "state": text or "",
        "questions": {
            "guardrail": {
                "type": "boolean",
                "instructions": (statement or "").strip() or "Is this a policy violation?",
            }
        },
    }


def _resolve_guardrail_predicate_target(
    *,
    model: str,
    base_url: str,
    settings: Any = None,
) -> tuple[str, str]:
    name = (model or "").strip()
    if not name:
        raise RuntimeError("decision guardrail model is empty")
    if is_frontier_decisions_model(name):
        raise ValueError(
            f"decision guardrails require a local decisions model, not frontier {name!r}"
        )
    if not is_local_decisions_model(name, settings=settings):
        raise ValueError(f"decision guardrails require a local decisions model, got {name!r}")
    from daari.gateway.systemone import resolve_systemone_base

    base = resolve_systemone_base(settings, fallback=base_url)
    if not base:
        raise RuntimeError("ollama.base_url is empty")
    return name, f"{base}/v1/systemone"


def evaluate_guardrail_predicate(
    *,
    text: str,
    statement: str,
    model: str,
    base_url: str,
    client: httpx.Client | None = None,
    timeout_seconds: float = 5.0,
    settings: Any = None,
) -> float:
    """Sync local `/v1/systemone` predicate for decision guardrails (#1589).

    Returns probability in ``[0, 1]``. Raises ``ValueError`` when ``model`` is a
    frontier decisions id (no silent egress). Raises ``RuntimeError`` on transport
    / shape failures so callers can apply ``on_error``.
    """
    name, url = _resolve_guardrail_predicate_target(
        model=model, base_url=base_url, settings=settings
    )
    payload = _guardrail_predicate_payload(text=text, statement=statement, model=name)
    from daari.gateway.systemone import (
        SystemOneCircuitOpen,
        _note_failure,
        _note_success,
        _reject_if_open,
        systemone_auth_headers,
    )

    headers = systemone_auth_headers(settings)
    try:
        _reject_if_open(url)
    except SystemOneCircuitOpen as exc:
        raise RuntimeError(str(exc)) from exc
    owns = client is None
    http = client or httpx.Client(timeout=timeout_seconds)
    try:
        response = http.post(
            url, json=payload, timeout=timeout_seconds, headers=headers or None
        )
        response.raise_for_status()
        data = response.json()
        _note_success(url)
    except Exception as exc:
        _note_failure(url)
        raise RuntimeError(summarize_upstream_failure(exc)) from exc
    finally:
        if owns:
            http.close()
    return _parse_guardrail_probability(data)


async def evaluate_guardrail_predicate_async(
    *,
    text: str,
    statement: str,
    model: str,
    base_url: str,
    client: httpx.Client | httpx.AsyncClient | None = None,
    timeout_seconds: float = 5.0,
    settings: Any = None,
) -> float:
    """Async / thread-offloaded predicate so decision rules never stall the loop (#1610)."""
    import asyncio

    if isinstance(client, httpx.AsyncClient):
        name, url = _resolve_guardrail_predicate_target(
            model=model, base_url=base_url, settings=settings
        )
        payload = _guardrail_predicate_payload(text=text, statement=statement, model=name)
        from daari.gateway.systemone import (
            SystemOneCircuitOpen,
            _note_failure,
            _note_success,
            _reject_if_open,
            systemone_auth_headers,
        )

        headers = systemone_auth_headers(settings)
        try:
            _reject_if_open(url)
        except SystemOneCircuitOpen as exc:
            raise RuntimeError(str(exc)) from exc
        try:
            response = await client.post(
                url, json=payload, timeout=timeout_seconds, headers=headers or None
            )
            response.raise_for_status()
            data = response.json()
            _note_success(url)
        except Exception as exc:
            _note_failure(url)
            raise RuntimeError(summarize_upstream_failure(exc)) from exc
        return _parse_guardrail_probability(data)

    return await asyncio.to_thread(
        evaluate_guardrail_predicate,
        text=text,
        statement=statement,
        model=model,
        base_url=base_url,
        client=client,
        timeout_seconds=timeout_seconds,
        settings=settings,
    )


def _caller_client_id(request: Request) -> str | None:
    claims = getattr(request.state, "auth_claims", None)
    if claims is None or getattr(claims, "kind", None) != "virtual":
        return None
    client_id = getattr(claims, "client_id", None) or getattr(claims, "key_id", None)
    text = str(client_id or "").strip()
    return text or None


def _elapsed_ms(started: float) -> int:
    elapsed = time.perf_counter() - started
    millis = int(elapsed * 1000)
    if millis <= 0 and elapsed > 0:
        return 1
    return max(0, millis)


def _image_url_to_base64(url: Any) -> str | None:
    if isinstance(url, dict):
        url = url.get("url")
    raw = str(url or "").strip()
    if not raw:
        return None
    match = _DATA_URI_RE.match(raw)
    if match:
        return match.group("data")
    if "," in raw and "base64" in raw.lower():
        return raw.split(",", 1)[1]
    # Plain base64 blob without data URI prefix (or remote URL kept as-is for local).
    return raw


def _extract_content_parts_text_and_images(parts: Any) -> tuple[str, list[str]]:
    """Flatten OpenAI content-part arrays (input_text / input_image / input_json)."""
    texts: list[str] = []
    images: list[str] = []
    if not isinstance(parts, list):
        return "", []
    for part in parts:
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "")
        if ptype in {"input_text", "text"}:
            text = part.get("text")
            if text is not None:
                texts.append(str(text))
        elif ptype == "input_json":
            data = part.get("data", part.get("json"))
            try:
                texts.append(json.dumps(data, default=str))
            except Exception:
                texts.append(str(data))
        elif ptype in {"input_image", "image_url"}:
            blob = _image_url_to_base64(part.get("image_url"))
            if blob:
                images.append(blob)
    return "\n".join(texts).strip(), images


def _extract_input_text_and_images(value: Any) -> tuple[str, list[str]]:
    """OpenAI Decisions input → (state text, base64 images)."""
    if value is None:
        return "", []
    if isinstance(value, str):
        return value, []
    texts: list[str] = []
    images: list[str] = []
    if not isinstance(value, list):
        return str(value), []
    for item in value:
        if isinstance(item, str):
            texts.append(item)
            continue
        if not isinstance(item, dict):
            continue
        content = item.get("content", item)
        if isinstance(content, str):
            texts.append(content)
            continue
        if not isinstance(content, list):
            continue
        part_text, part_images = _extract_content_parts_text_and_images(content)
        if part_text:
            texts.append(part_text)
        images.extend(part_images)
    return "\n".join(texts).strip(), images


def _extract_instructions_text_and_images(
    instructions: str | list[Any],
) -> tuple[str, list[str]]:
    """Question instructions: string or GA content-part array (#1886)."""
    if isinstance(instructions, str):
        return instructions, []
    return _extract_content_parts_text_and_images(instructions)


def _json_evidence_text(value: Any) -> str:
    try:
        return json.dumps(value, default=str)
    except Exception:
        return str(value)


def _resolve_local_state_and_images(body: DecisionsRequest) -> tuple[str, list[str]]:
    """Fold input + top-level input_json + per-question images into systemone state (#1886)."""
    texts: list[str] = []
    images: list[str] = []
    if body.input is not None:
        state, input_images = _extract_input_text_and_images(body.input)
        if state:
            texts.append(state)
        images.extend(input_images)
    if body.input_json is not None:
        texts.append(_json_evidence_text(body.input_json))
    for question in body.questions:
        _instr_text, instr_images = _extract_instructions_text_and_images(
            question.instructions
        )
        images.extend(instr_images)
    return "\n".join(texts).strip(), images


def _frontier_decisions_payload(model: str, body: DecisionsRequest) -> dict[str, Any]:
    """Build OpenAI Decisions body; wrap top-level input_json when input is absent."""
    payload: dict[str, Any] = {
        "model": model,
        "questions": [q.model_dump(exclude_none=True) for q in body.questions],
    }
    if body.input is not None:
        payload["input"] = body.input
    elif body.input_json is not None:
        payload["input"] = [
            {
                "role": "user",
                "content": [{"type": "input_json", "data": body.input_json}],
            }
        ]
    if body.input_json is not None and body.input is not None:
        # Preserve top-level field when clients send both (not silently dropped).
        payload["input_json"] = body.input_json
    if body.user is not None:
        payload["user"] = body.user
    if body.reference_date is not None:
        payload["reference_date"] = body.reference_date
    return payload


def _openrouter_decisions_payload(model: str, body: DecisionsRequest) -> dict[str, Any]:
    """OpenRouter Decisions v1 body: keyed questions over ``state`` (#2779)."""
    questions = _openai_questions_to_systemone(body.questions)
    for entry in questions.values():
        if entry["type"] == "boolean":
            entry["type"] = "predicate"
        elif entry["type"] == "score" and isinstance(entry.get("criteria"), dict):
            entry["criteria"] = list(entry["criteria"].values())
    if body.input_json is not None and body.input is None:
        state = body.input_json
    elif isinstance(body.input, str) and body.input_json is None:
        state = body.input
    else:
        state, _images = _resolve_local_state_and_images(body)
    payload: dict[str, Any] = {"model": model, "state": state, "questions": questions}
    if body.user is not None:
        payload["user"] = body.user
    if body.reference_date is not None:
        payload["reference_date"] = body.reference_date
    return payload


def _shape_answers(body: DecisionsRequest, answers: Any) -> Any:
    aliases = {
        (q.name or f"q{index}").strip()
        for index, q in enumerate(body.questions)
        if q.type.strip().lower() == "extract_string"
    }

    def unalias(name: Any, item: Any) -> Any:
        if name in aliases and isinstance(item, dict) and item.get("type") == "extract_text":
            return {**item, "type": "extract_string"}
        return item

    if isinstance(answers, dict):
        return {key: unalias(key, item) for key, item in answers.items()} if aliases else answers
    if not isinstance(answers, list):
        return answers
    keyed: list[tuple[str, Any]] = []
    for index, item in enumerate(answers):
        name = item.get("name") if isinstance(item, dict) else None
        if not name:
            fallback = body.questions[index].name if index < len(body.questions) else None
            name = fallback or f"q{index}"
        keyed.append((str(name), unalias(str(name), item)))
    return dict(keyed) if body.questions_map else [item for _name, item in keyed]


def _openai_questions_to_systemone(questions: list[DecisionQuestion]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for index, question in enumerate(questions):
        name = (question.name or f"q{index}").strip() or f"q{index}"
        qtype = (question.type or "").strip().lower()
        instr_text, _images = _extract_instructions_text_and_images(question.instructions)
        entry: dict[str, Any] = {"instructions": instr_text}
        if question.criteria is not None:
            entry["criteria"] = question.criteria
        if qtype in ("predicate", "noul"):
            entry["type"] = "boolean" if qtype == "predicate" else "noul"
        elif question.criteria is not None and qtype in (
            "choice",
            "multi_choice",
            "score",
        ):
            entry["type"] = qtype
        elif qtype in ("choice", "multi_choice"):
            entry["type"] = qtype
            criteria: dict[str, str] = {}
            for option in question.choices or []:
                key = str(option.value)
                criteria[key] = str(option.description or key)
            entry["criteria"] = criteria
        elif qtype == "score":
            entry["type"] = "score"
            criteria = {}
            for level in question.levels or []:
                criteria[level.label] = str(level.description or level.label)
            entry["criteria"] = criteria
        elif qtype == "extract_string":
            entry["type"] = "extract_text"
        else:
            entry["type"] = qtype
        out[name] = entry
    return out


def _systemone_answers_to_openai(answers: Any) -> list[dict[str, Any]]:
    if isinstance(answers, list):
        return [item for item in answers if isinstance(item, dict)]
    if not isinstance(answers, dict):
        return []
    converted: list[dict[str, Any]] = []
    for name, raw in answers.items():
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item.setdefault("name", name)
        qtype = str(item.get("type") or "").lower()
        if qtype == "boolean":
            item["type"] = "predicate"
            if "probability" not in item and "confidence" in item:
                item["probability"] = item.get("confidence")
        elif qtype == "multi_choice" and "choices" not in item:
            value = item.get("value")
            if isinstance(value, list):
                item["choices"] = value
        probs = item.get("probabilities")
        if isinstance(probs, dict):
            item["probabilities"] = [
                {"value": key, "probability": float(val)} for key, val in probs.items()
            ]
        converted.append(item)
    return converted


def _decisions_input_text(body: DecisionsRequest) -> str:
    """Flatten input + input_json + questions for input guardrail screening (#1497 / #1886)."""
    parts: list[str] = []
    state, _images = _resolve_local_state_and_images(body)
    if state:
        parts.append(state)
    elif body.input is not None:
        try:
            parts.append(json.dumps(body.input, default=str))
        except Exception:
            parts.append(str(body.input))
    try:
        parts.append(
            json.dumps([q.model_dump(exclude_none=True) for q in body.questions], default=str)
        )
    except Exception:
        parts.append(str(body.questions))
    return "\n".join(parts)


def _apply_decisions_input_policy(
    body: DecisionsRequest,
    engine: Any,
    *,
    metrics: Any = None,
) -> tuple[DecisionsRequest | None, Any]:
    """Screen flattened input + questions; rewrite string input (systemone parity)."""
    from daari.gateway.guardrails import (
        apply_endpoint_input_policy,
        endpoint_guardrail_blocked_response,
    )

    input_policy = apply_endpoint_input_policy(
        _decisions_input_text(body), engine, metrics=metrics
    )
    if input_policy.blocked:
        return None, endpoint_guardrail_blocked_response(input_policy.block_message)

    if isinstance(body.input, str):
        state_policy = apply_endpoint_input_policy(body.input, engine, metrics=metrics)
        if state_policy.blocked:
            return None, endpoint_guardrail_blocked_response(state_policy.block_message)
        if state_policy.text != body.input:
            body = body.model_copy(update={"input": state_policy.text})
    return body, None


def _screen_new_answer_types(
    item: dict[str, Any], engine: Any, metrics: Any
) -> tuple[dict[str, Any], Any]:
    from daari.gateway.guardrails import (
        apply_endpoint_output_policy,
        endpoint_guardrail_blocked_response,
    )

    qtype = str(item.get("type") or "").lower()
    if qtype == "multi_choice":
        fields = ("choices",)
    elif qtype.startswith(("extract_", "multi_extract_")):
        fields = ("value", "guess")
    else:
        return item, None

    def screen(value: Any) -> Any:
        if isinstance(value, str) and value:
            policy = apply_endpoint_output_policy(value, engine, metrics=metrics)
            if policy.blocked:
                raise _Blocked(policy.block_message)
            return policy.text
        if isinstance(value, list):
            return [screen(part) for part in value]
        if isinstance(value, dict):
            return {key: screen(part) for key, part in value.items()}
        return value

    out = dict(item)
    try:
        for field in fields:
            if field in out:
                out[field] = screen(out[field])
    except _Blocked as exc:
        return item, endpoint_guardrail_blocked_response(exc.args[0])
    return out, None


class _Blocked(Exception):
    pass


def _with_declared_types(data: dict[str, Any], body: DecisionsRequest) -> dict[str, Any]:
    """Fill in missing answer types so output screening knows what to inspect."""
    extra: dict[str, str] = {}
    names: list[str] = []
    for index, q in enumerate(body.questions):
        name = (q.name or f"q{index}").strip()
        names.append(name)
        qtype = q.type.strip().lower()
        if qtype == "multi_choice" or qtype.startswith(("extract_", "multi_extract_")):
            extra[name] = qtype
    if not extra:
        return data

    def fill(name: Any, item: Any) -> Any:
        if name in extra and isinstance(item, dict) and not item.get("type"):
            return {**item, "type": extra[name]}
        return item

    answers = data.get("answers")
    if isinstance(answers, dict):
        return {**data, "answers": {key: fill(key, item) for key, item in answers.items()}}
    if isinstance(answers, list):
        filled = []
        for index, item in enumerate(answers):
            name = item.get("name") if isinstance(item, dict) else None
            if not name and index < len(names):
                name = names[index]
            filled.append(fill(name, item))
        return {**data, "answers": filled}
    return data


def _apply_decisions_output_policy(
    data: dict[str, Any],
    engine: Any,
    *,
    metrics: Any = None,
) -> tuple[dict[str, Any] | None, Any]:
    """Screen answer text through output guardrails (#1497)."""
    from daari.gateway.guardrails import (
        apply_endpoint_output_policy,
        endpoint_guardrail_blocked_response,
    )
    from daari.gateway.systemone import _apply_systemone_output_policy

    answers = data.get("answers")
    if isinstance(answers, dict):
        data, blocked = _apply_systemone_output_policy(data, engine, metrics=metrics)
        if blocked is not None:
            return None, blocked
        keyed: dict[str, Any] = {}
        for key, item in data["answers"].items():
            if isinstance(item, dict):
                item, blocked = _screen_new_answer_types(item, engine, metrics)
                if blocked is not None:
                    return None, blocked
            keyed[key] = item
        return {**data, "answers": keyed}, None
    if not isinstance(answers, list):
        return data, None
    rewritten: list[Any] = []
    for item in answers:
        if isinstance(item, dict):
            item, blocked = _screen_new_answer_types(item, engine, metrics)
            if blocked is not None:
                return None, blocked
            choice = str(item.get("choice") or "")
            if choice:
                policy = apply_endpoint_output_policy(choice, engine, metrics=metrics)
                if policy.blocked:
                    return None, endpoint_guardrail_blocked_response(policy.block_message)
                rewritten.append({**item, "choice": policy.text})
            else:
                rewritten.append(item)
        elif isinstance(item, str):
            policy = apply_endpoint_output_policy(item, engine, metrics=metrics)
            if policy.blocked:
                return None, endpoint_guardrail_blocked_response(policy.block_message)
            rewritten.append(policy.text)
        else:
            rewritten.append(item)
    return {**data, "answers": rewritten}, None


def _bind_spend_context(
    request: Request,
    ctx: Any,
    *,
    model: str,
    client_id: str | None,
    user_id: str | None = None,
) -> None:
    router = getattr(ctx, "router", None)
    ledger = getattr(router, "spend_ledger", None)
    if ledger is None or not getattr(ledger, "enabled", False):
        return
    from daari.observability.spend import SpendContext, bind_spend_context

    claims = getattr(request.state, "auth_claims", None)
    key_id = ""
    team_id = ""
    if claims is not None and getattr(claims, "kind", None) == "virtual":
        key_id = str(getattr(claims, "key_id", None) or "")
        virtual_key = getattr(claims, "virtual_key", None)
        if virtual_key is not None:
            team_id = str(getattr(virtual_key, "team_id", None) or "")
    settings = getattr(ctx, "settings", None)
    usage = getattr(settings, "usage", None)
    fallback = float(getattr(usage, "frontier_price_per_1k_tokens", 0.002) or 0.002)
    pricing = getattr(router, "pricing", None)
    if pricing is None and settings is not None:
        pricing = getattr(settings, "pricing", None)
    bind_spend_context(
        SpendContext(
            key_id=key_id,
            team_id=team_id,
            client_id=client_id or "",
            user_id=(user_id or "").strip(),
            request_id=str(getattr(request.state, "request_id", None) or ""),
            requested_model=model,
            region_pin=region_pin_from_request(request),
            pricing=pricing,
            fallback_per_1k=fallback,
            reported_cost=0.0,
        )
    )


def _reject_decisions_budget(
    request: Request,
    model: str,
    settings: Any,
    *,
    user_id: str | None = None,
) -> JSONResponse | None:
    """model_group / model_max / user_daily USD fences before any upstream call (#1518)."""
    from daari.gateway.model_access import reject_model_group_budget, reject_model_max_budget

    group_denied = reject_model_group_budget(request, model, settings)
    if group_denied is not None:
        return group_denied
    model_denied = reject_model_max_budget(request, model, settings)
    if model_denied is not None:
        return model_denied

    from daari.gateway.model_access import reject_end_user

    return reject_end_user(request, settings, user_id)


def _record_request(
    ctx: Any,
    *,
    client_id: str | None,
    model: str,
    prompt_chars: int,
    input_tokens: int,
    output_tokens: int,
    latency_ms: int,
    provider: str,
    cost_usd_value: float,
    user_id: str | None = None,
) -> None:
    metrics = getattr(ctx, "metrics", None)
    if metrics is not None:
        metrics.record(
            "decisions",
            cache_hit=False,
            modality="decisions",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )
    ledger = getattr(getattr(ctx, "router", None), "usage_ledger", None)
    if ledger is None:
        return
    ledger.record(
        tier="decisions",
        cache_hit=False,
        prompt_chars=prompt_chars,
        completion_chars=0,
        client_id=client_id,
        user_id=(user_id or "").strip() or None,
        model=model,
        provider=provider,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reported_cost=cost_usd_value,
    )


def _prompt_chars(state: str, questions: list[DecisionQuestion]) -> int:
    try:
        return len(
            json.dumps(
                {
                    "state": state,
                    "questions": [q.model_dump(exclude_none=True) for q in questions],
                },
                default=str,
            )
        )
    except Exception:
        instr_lens = 0
        for q in questions:
            text, _ = _extract_instructions_text_and_images(q.instructions)
            instr_lens += len(text)
        return len(state) + instr_lens


def _no_cache_requested(request: Request) -> bool:
    """True when decisions must skip the L0 read (#2419).

    ``X-Daari-No-Cache`` and Cache-Control ``no-cache`` / ``no-store`` all skip
    reads. Puts still respect ``no-store`` / legacy full bypass via
    :func:`_no_store_requested`.
    """
    raw = str(request.headers.get("x-daari-no-cache") or "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    from daari.gateway.cache_control import parse_cache_control

    no_cache, no_store = parse_cache_control(request.headers.get("cache-control"))
    return no_cache or no_store


def _no_store_requested(request: Request) -> bool:
    raw = str(request.headers.get("x-daari-no-cache") or "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    from daari.gateway.cache_control import parse_cache_control

    _, no_store = parse_cache_control(request.headers.get("cache-control"))
    return no_store


def _decisions_cache_enabled(settings: Any) -> bool:
    decisions = getattr(settings, "decisions", None)
    if decisions is not None and not bool(getattr(decisions, "cache_enabled", True)):
        return False
    cache = getattr(settings, "cache", None)
    l0 = getattr(cache, "l0", None) if cache is not None else None
    if l0 is not None and not bool(getattr(l0, "enabled", True)):
        return False
    return True


def _decisions_cache_fingerprint(model: str, body: DecisionsRequest) -> str:
    """Stable exact-match payload for L0 keys (#1508 / #1886)."""
    fingerprint: dict[str, Any] = {
        "model": model,
        "input": body.input,
        "input_json": body.input_json,
        "questions": [q.model_dump(exclude_none=True) for q in body.questions],
    }
    if body.questions_map:
        fingerprint["questions_map"] = True
    if body.reference_date is not None:
        fingerprint["reference_date"] = body.reference_date
    return json.dumps(
        fingerprint,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _decisions_cache_request(
    request: Request, model: str, body: DecisionsRequest
) -> Any:
    from daari.gateway.internal import InternalRequest, Message, RequestMeta
    from daari.server.auth import apply_auth_claims_to_meta

    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, getattr(request.state, "auth_claims", None))
    return InternalRequest(
        messages=[Message(role="user", content=_decisions_cache_fingerprint(model, body))],
        model=f"__decisions__:{model}",
        meta=meta,
    )


def _lookup_decisions_cache(
    request: Request,
    ctx: Any,
    *,
    model: str,
    body: DecisionsRequest,
) -> dict[str, Any] | None:
    if not _decisions_cache_enabled(getattr(ctx, "settings", None)) or _no_cache_requested(
        request
    ):
        return None
    cache = getattr(getattr(ctx, "router", None), "cache", None)
    if cache is None:
        return None
    try:
        hit = cache.get(_decisions_cache_request(request, model, body))
    except Exception:
        return None
    if hit is None:
        return None
    try:
        data = json.loads(hit.content)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _store_decisions_cache(
    request: Request,
    ctx: Any,
    *,
    model: str,
    body: DecisionsRequest,
    payload: dict[str, Any],
) -> None:
    if not _decisions_cache_enabled(getattr(ctx, "settings", None)) or _no_store_requested(
        request
    ):
        return
    cache = getattr(getattr(ctx, "router", None), "cache", None)
    if cache is None:
        return
    from daari.gateway.internal import DaariMeta, InternalResponse

    try:
        cache.put(
            _decisions_cache_request(request, model, body),
            InternalResponse(
                content=json.dumps(payload, default=str),
                model=model,
                daari_meta=DaariMeta(tier="L0", cache_hit=False, executor="cache", model=model),
            ),
        )
    except Exception:
        log_gateway_event("decisions_cache_put_failed", {"model": model})


def _serve_decisions_cache_hit(
    request: Request,
    ctx: Any,
    *,
    model: str,
    body: DecisionsRequest,
    cached: dict[str, Any],
    started: float,
) -> JSONResponse:
    """Return a prior answers payload with chat-parity L0 meta (#1508)."""
    latency_ms = _elapsed_ms(started)
    usage = cached.get("usage") if isinstance(cached.get("usage"), dict) else {}
    try:
        input_tokens = int(usage.get("input_tokens") or 0)
    except (TypeError, ValueError):
        input_tokens = 0
    try:
        output_tokens = int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        output_tokens = 0
    state, _images = _resolve_local_state_and_images(body)
    prompt_chars = _prompt_chars(state, body.questions)
    if input_tokens <= 0:
        input_tokens = max(0, prompt_chars // 4)
    resolved_model = str(cached.get("model") or model)
    caller = _caller_client_id(request)
    _bind_spend_context(
        request, ctx, model=resolved_model, client_id=caller, user_id=body.user
    )
    metrics = getattr(ctx, "metrics", None)
    if metrics is not None:
        metrics.record(
            "L0",
            cache_hit=True,
            modality="decisions",
            input_tokens=input_tokens,
            output_tokens=max(0, output_tokens),
            latency_ms=latency_ms,
        )
        metrics.record_decisions_cache_hit()
    ledger = getattr(getattr(ctx, "router", None), "usage_ledger", None)
    if ledger is not None:
        ledger.record(
            tier="decisions",
            cache_hit=True,
            prompt_chars=prompt_chars,
            completion_chars=0,
            client_id=caller,
            user_id=(body.user or "").strip() or None,
            model=resolved_model,
            provider="cache",
            input_tokens=input_tokens,
            output_tokens=max(0, output_tokens),
            reported_cost=0.0,
        )
    out = {
        "id": cached.get("id") or f"dec_cache_{resolved_model}",
        "object": cached.get("object") or "decision",
        "model": resolved_model,
        "answers": cached.get("answers"),
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": max(0, output_tokens),
        },
        "daari_meta": {
            "tier": "L0",
            "executor": "cache",
            "provider_id": "cache",
            "model": resolved_model,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": max(0, output_tokens),
            "usage_estimated": False,
            "cache_hit": True,
        },
    }
    log_gateway_event(
        "decisions_cache_hit",
        {"model": resolved_model, "latency_ms": latency_ms},
    )
    from daari.gateway.cost_headers import modality_response_headers, session_id_from_request

    headers = modality_response_headers(
        getattr(ctx, "settings", None),
        tier="L0",
        model=resolved_model,
        prompt_chars=prompt_chars,
        input_tokens=input_tokens,
        output_tokens=max(0, output_tokens),
        cost_usd=0.0,
        cache_hit=True,
        executor="cache",
        session_id=session_id_from_request(request),
        savings=getattr(getattr(ctx, "router", None), "session_savings", None),
    )
    return JSONResponse(out, headers=headers)


async def _handle_local(
    request: Request,
    body: DecisionsRequest,
    *,
    model: str,
) -> Any:
    ctx = request.app.state.ctx
    settings = ctx.settings
    systemone = getattr(settings, "systemone", None)
    if systemone is not None and not bool(getattr(systemone, "enabled", True)):
        log_gateway_event("decisions_local_disabled", {})
        return _error(501, "not_implemented", _UNAVAILABLE_LOCAL)

    from daari.gateway.systemone import (
        explicit_systemone_base,
        resolve_systemone_base,
        systemone_override_unavailable,
    )

    explicit = explicit_systemone_base(settings)
    base = resolve_systemone_base(settings)
    if not base:
        log_gateway_event("decisions_local_unavailable", {"reason": "no_ollama_base_url"})
        return _error(503, "backend_unavailable", _UNAVAILABLE_LOCAL)

    from daari.gateway.model_access import reject_disallowed_model, reject_retired_model

    denied = reject_disallowed_model(request, model, settings)
    if denied is not None:
        return denied
    retired = reject_retired_model(request, model, settings)
    if retired is not None:
        return retired
    budget_denied = _reject_decisions_budget(
        request, model, settings, user_id=body.user
    )
    if budget_denied is not None:
        return budget_denied

    metrics = getattr(ctx, "metrics", None)
    from daari.gateway.guardrails import router_guardrails

    engine = router_guardrails(ctx)
    body, blocked = _apply_decisions_input_policy(body, engine, metrics=metrics)
    if blocked is not None:
        return blocked
    assert body is not None

    started = time.perf_counter()
    cached = _lookup_decisions_cache(request, ctx, model=model, body=body)
    if cached is not None:
        return _serve_decisions_cache_hit(
            request, ctx, model=model, body=body, cached=cached, started=started
        )

    state, images = _resolve_local_state_and_images(body)
    if images and normalize_decisions_model(model, settings=settings) in TEXT_ONLY_LOCAL_MODELS:
        return _error(
            400,
            "invalid_request_error",
            f"Decisions model {model!r} is text-only and does not accept image inputs; "
            "use clef-2 or d3.1-nano for image decisions.",
        )
    payload: dict[str, Any] = {
        "model": model,
        "state": state,
        "questions": _openai_questions_to_systemone(body.questions),
    }
    if body.reference_date is not None:
        payload["reference_date"] = body.reference_date
    if images:
        payload["images"] = images

    # Reuse systemone retry helper so local decisions share pool + retry (#1497).
    from daari.gateway import systemone as systemone_mod
    from daari.observability.metrics import genai_operation_name
    from daari.observability.otel import modality_client_span

    timeout = float(
        getattr(getattr(settings, "upstream", None), "local_timeout_seconds", 120.0) or 120.0
    )
    retry_settings = getattr(getattr(settings, "upstream", None), "retry", None)
    url = f"{base}/v1/systemone"
    span_attrs = {
        "daari.modality": "decisions",
        "gen_ai.operation.name": genai_operation_name("decisions"),
        "gen_ai.request.model": model,
    }
    try:
        with modality_client_span("daari.decisions", attributes=span_attrs):
            upstream = await systemone_mod._post_systemone(
                url,
                payload=payload,
                timeout=timeout,
                retry=retry_settings,
                metrics=metrics,
                settings=settings,
            )
    except systemone_mod.SystemOneCircuitOpen as exc:
        log_gateway_event("decisions_circuit_open", {"base": exc.base})
        return systemone_mod.circuit_open_response(exc)
    except httpx.RequestError as exc:
        log_gateway_event(
            "decisions_ollama_down",
            {"error": summarize_upstream_failure(exc), "url_host": httpx.URL(url).host},
        )
        if explicit:
            message = systemone_override_unavailable(explicit)
        else:
            message = backend_unavailable_message(exc) or _UNAVAILABLE_LOCAL
        return _error(503, "backend_unavailable", message)

    latency_ms = _elapsed_ms(started)
    if upstream.status_code >= 400:
        log_gateway_event("decisions_local_upstream_http", {"status": upstream.status_code})
        try:
            detail = upstream.json()
        except Exception:
            detail = {
                "error": {
                    "type": "upstream_error",
                    "message": (upstream.text or "")[:200],
                }
            }
        return JSONResponse(status_code=upstream.status_code, content=detail)

    try:
        data = upstream.json()
    except Exception:
        return _error(502, "bad_gateway", "Ollama systemone returned non-JSON.")
    if not isinstance(data, dict):
        return _error(502, "bad_gateway", "Ollama systemone returned non-object JSON.")

    data = _with_declared_types(data, body)
    data, out_blocked = _apply_decisions_output_policy(data, engine, metrics=metrics)
    if out_blocked is not None:
        return out_blocked
    assert data is not None

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    try:
        input_tokens = int(usage.get("input_tokens") or 0)
    except (TypeError, ValueError):
        input_tokens = 0
    try:
        output_tokens = int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        output_tokens = 0
    prompt_chars = _prompt_chars(state, body.questions)
    if input_tokens <= 0:
        input_tokens = max(0, prompt_chars // 4)

    resolved_model = str(data.get("model") or model)
    caller = _caller_client_id(request)
    _bind_spend_context(
        request, ctx, model=resolved_model, client_id=caller, user_id=body.user
    )
    _record_request(
        ctx,
        client_id=caller,
        model=resolved_model,
        prompt_chars=prompt_chars,
        input_tokens=input_tokens,
        output_tokens=max(0, output_tokens),
        latency_ms=latency_ms,
        provider="ollama",
        cost_usd_value=0.0,
        user_id=body.user,
    )

    answers = _shape_answers(body, _systemone_answers_to_openai(data.get("answers")))
    out = {
        "id": data.get("id") or f"dec_local_{resolved_model}",
        "object": "decision",
        "model": resolved_model,
        "answers": answers,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": max(0, output_tokens),
        },
        "daari_meta": {
            "tier": "decisions",
            "executor": "ollama",
            "provider_id": "ollama",
            "model": resolved_model,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": max(0, output_tokens),
            "usage_estimated": not bool(usage.get("input_tokens")),
            "cache_hit": False,
        },
    }
    _store_decisions_cache(
        request,
        ctx,
        model=model,
        body=body,
        payload={
            "id": out["id"],
            "object": out["object"],
            "model": resolved_model,
            "answers": answers,
            "usage": out["usage"],
        },
    )
    log_gateway_event(
        "decisions_local_ok",
        {"model": resolved_model, "latency_ms": latency_ms, "input_tokens": input_tokens},
    )
    from daari.gateway.cost_headers import modality_response_headers, session_id_from_request

    headers = modality_response_headers(
        settings,
        tier="decisions",
        model=resolved_model,
        prompt_chars=prompt_chars,
        input_tokens=input_tokens,
        output_tokens=max(0, output_tokens),
        cost_usd=0.0,
        session_id=session_id_from_request(request),
        savings=getattr(getattr(ctx, "router", None), "session_savings", None),
    )
    return JSONResponse(out, headers=headers)


async def _handle_frontier(
    request: Request,
    body: DecisionsRequest,
    *,
    model: str,
) -> Any:
    from daari.gateway.model_access import (
        reject_disallowed_model,
        reject_frontier_passthrough,
        reject_retired_model,
    )

    blocked = reject_frontier_passthrough(request)
    if blocked is not None:
        return blocked

    ctx = request.app.state.ctx
    settings = ctx.settings
    pin = region_pin_from_request(request)
    try:
        targets = resolve_l6_targets(
            settings,
            region_pin=pin,
            default_model="gpt-6-luna",
            binding=frontier_binding_from_request(request),
        )
    except RegionUnavailable as exc:
        log_gateway_event("decisions_region_unavailable", {"pin": exc.pin})
        return _error(400, "region_unavailable", str(exc))
    except FrontierBindingError as exc:
        log_gateway_event("decisions_frontier_binding_error", {"error": str(exc)})
        return frontier_binding_error_response(exc)
    if not targets:
        log_gateway_event("decisions_frontier_unavailable", {"reason": "frontier_disabled_or_no_key"})
        return _error(501, "not_implemented", _UNAVAILABLE_FRONTIER)

    denied = reject_disallowed_model(request, model, settings)
    if denied is not None:
        return denied
    retired = reject_retired_model(request, model, settings)
    if retired is not None:
        return retired
    budget_denied = _reject_decisions_budget(
        request, model, settings, user_id=body.user
    )
    if budget_denied is not None:
        return budget_denied

    metrics = getattr(ctx, "metrics", None)
    from daari.gateway.guardrails import router_guardrails
    from daari.observability.metrics import genai_operation_name
    from daari.observability.otel import modality_client_span

    engine = router_guardrails(ctx)
    body, blocked_in = _apply_decisions_input_policy(body, engine, metrics=metrics)
    if blocked_in is not None:
        return blocked_in
    assert body is not None

    started = time.perf_counter()
    cached = _lookup_decisions_cache(request, ctx, model=model, body=body)
    if cached is not None:
        return _serve_decisions_cache_hit(
            request, ctx, model=model, body=body, cached=cached, started=started
        )

    payload = _frontier_decisions_payload(model, body)
    retry_settings = getattr(getattr(settings, "upstream", None), "retry", None)
    last_exc: Exception | None = None
    last_upstream: httpx.Response | None = None
    span_attrs = {
        "daari.modality": "decisions",
        "gen_ai.operation.name": genai_operation_name("decisions"),
        "gen_ai.request.model": model,
    }

    for target in targets:
        headers = {
            "Authorization": f"Bearer {target.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{target.base_url.rstrip('/')}/decisions"
        target_payload = payload
        if body.questions_map:
            from daari.gateway.provider_prefs import is_openrouter_base

            if is_openrouter_base(target.base_url):
                target_payload = _openrouter_decisions_payload(model, body)
        try:
            with modality_client_span("daari.decisions", attributes=span_attrs):
                upstream = await post_l6(
                    _shared_client(),
                    url,
                    headers=headers,
                    payload=target_payload,
                    timeout=target.timeout,
                    upstream="decisions",
                    retry=target.retry if target.retry is not None else retry_settings,
                    metrics=metrics,
                )
        except RequestDeadlineExceeded:
            raise
        except httpx.HTTPStatusError as exc:
            last_upstream = exc.response
            last_exc = exc
            log_gateway_event(
                "decisions_slot_error",
                {
                    "slot": target.slot_id,
                    "error": summarize_upstream_failure(exc),
                    "status": exc.response.status_code if exc.response is not None else None,
                },
            )
            continue
        except Exception as exc:
            last_exc = exc
            log_gateway_event(
                "decisions_slot_error",
                {"slot": target.slot_id, "error": summarize_upstream_failure(exc)},
            )
            continue
        if is_slot_failure(upstream):
            last_upstream = upstream
            log_gateway_event(
                "decisions_slot_http",
                {"slot": target.slot_id, "status": upstream.status_code},
            )
            continue
        if upstream.status_code >= 400:
            log_gateway_event(
                "decisions_upstream_http",
                {"status": upstream.status_code, "slot": target.slot_id},
            )
            try:
                detail = upstream.json()
            except Exception:
                detail = {
                    "error": {
                        "type": "upstream_error",
                        "message": (upstream.text or "")[:200],
                    }
                }
            return JSONResponse(status_code=upstream.status_code, content=detail)

        try:
            data = upstream.json()
        except Exception:
            return _error(502, "bad_gateway", "Decisions upstream returned non-JSON.")
        if not isinstance(data, dict):
            return _error(502, "bad_gateway", "Decisions upstream returned non-object JSON.")

        data = _with_declared_types(data, body)
        data, out_blocked = _apply_decisions_output_policy(data, engine, metrics=metrics)
        if out_blocked is not None:
            return out_blocked
        assert data is not None

        latency_ms = _elapsed_ms(started)
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        try:
            input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        except (TypeError, ValueError):
            input_tokens = 0
        try:
            output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            output_tokens = 0
        state, _images = _resolve_local_state_and_images(body)
        prompt_chars = _prompt_chars(state, body.questions)
        if input_tokens <= 0:
            input_tokens = max(0, prompt_chars // 4)

        resolved_model = str(data.get("model") or model)
        pricing = getattr(getattr(ctx, "router", None), "pricing", None) or getattr(
            settings, "pricing", None
        )
        usage_settings = getattr(settings, "usage", None)
        fallback = float(getattr(usage_settings, "frontier_price_per_1k_tokens", 0.002) or 0.002)
        from daari.gateway.provider_prefs import usage_cost_and_cache

        reported, cached_tokens, cache_write_tokens = usage_cost_and_cache(data)
        # Honor provider usage.cost when present (chat L6 parity, #1917).
        if reported is not None:
            spent = float(reported)
        else:
            spent = cost_usd(
                resolved_model,
                input_tokens,
                max(0, output_tokens),
                pricing,
                fallback_per_1k=fallback,
                cached_input_tokens=int(cached_tokens or 0),
                cache_write_tokens=int(cache_write_tokens or 0),
                billing_path="decisions",
                region_pin=region_pin_from_request(request),
            )
        caller = _caller_client_id(request)
        _bind_spend_context(
            request, ctx, model=resolved_model, client_id=caller, user_id=body.user
        )
        _record_request(
            ctx,
            client_id=caller,
            model=resolved_model,
            prompt_chars=prompt_chars,
            input_tokens=input_tokens,
            output_tokens=max(0, output_tokens),
            latency_ms=latency_ms,
            provider="frontier",
            cost_usd_value=spent,
            user_id=body.user,
        )

        out = dict(data)
        if body.questions_map and "answers" in out:
            out["answers"] = _shape_answers(body, out["answers"])
        out["daari_meta"] = {
            "tier": "decisions",
            "executor": "frontier",
            "provider_id": target.slot_id or "frontier",
            "model": resolved_model,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": max(0, output_tokens),
            "usage_estimated": not bool(usage.get("input_tokens") or usage.get("prompt_tokens")),
            "cache_hit": False,
            "cost_usd": spent,
        }
        _store_decisions_cache(
            request,
            ctx,
            model=model,
            body=body,
            payload={
                "id": out.get("id") or f"dec_frontier_{resolved_model}",
                "object": out.get("object") or "decision",
                "model": resolved_model,
                "answers": out.get("answers"),
                "usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": max(0, output_tokens),
                },
            },
        )
        log_gateway_event(
            "decisions_frontier_ok",
            {"model": resolved_model, "slot": target.slot_id, "latency_ms": latency_ms},
        )
        from daari.gateway.cost_headers import modality_response_headers, session_id_from_request

        cost_headers = modality_response_headers(
            settings,
            tier="decisions",
            model=resolved_model,
            prompt_chars=prompt_chars,
            input_tokens=input_tokens,
            output_tokens=max(0, output_tokens),
            cost_usd=spent,
            executor="frontier",
            session_id=session_id_from_request(request),
            savings=getattr(getattr(ctx, "router", None), "session_savings", None),
        )
        return JSONResponse(out, headers=cost_headers)

    if last_upstream is not None:
        try:
            detail = last_upstream.json()
        except Exception:
            detail = {
                "error": {
                    "type": "upstream_error",
                    "message": (last_upstream.text or "")[:200],
                }
            }
        return JSONResponse(status_code=last_upstream.status_code, content=detail)
    if last_exc is not None:
        log_gateway_event(
            "decisions_upstream_error",
            {"error": summarize_upstream_failure(last_exc)},
        )
    return _error(503, "upstream_error", "Decisions upstream request failed.")


async def _dispatch_decisions(request: Request, body: DecisionsRequest) -> Any:
    ctx = request.app.state.ctx
    settings = ctx.settings
    requested = (body.model or "").strip()

    if requested:
        from daari.gateway.model_access import reject_retired_model

        retired = reject_retired_model(request, requested, settings)
        if retired is not None:
            return retired

    if not requested:
        return await _handle_local(request, body, model=default_local_model(settings))

    canonical = normalize_decisions_model(requested, settings=settings)
    if canonical is None:
        catalog = ", ".join(sorted(local_decisions_models(settings)))
        return _error(
            400,
            "invalid_request",
            f"Unknown decisions model '{requested}'. "
            f"Use a local decision model ({catalog}) "
            "or a gpt-6-luna Decisions alias.",
        )
    if is_frontier_decisions_model(canonical):
        return await _handle_frontier(request, body, model=canonical)
    return await _handle_local(request, body, model=canonical)


def _decisions_deadline_seconds(request: Request, settings: Any) -> float | None:
    header_ms = parse_deadline_ms(request.headers.get("x-daari-deadline-ms"))
    upstream = getattr(settings, "upstream", None)
    setting = getattr(upstream, "request_deadline_seconds", None) if upstream else None
    return resolve_deadline_seconds(header_ms, setting)


async def handle_decisions(request: Request, body: DecisionsRequest) -> Any:
    """POST /v1/decisions with Idempotency-Key replay (#1528)."""
    from daari.gateway.idempotency import (
        abandon_slot,
        complete_json_slot,
        resolve_idempotency,
    )

    ctx = request.app.state.ctx
    seconds = _decisions_deadline_seconds(request, ctx.settings)
    if seconds is not None and not deadline_active():
        try:
            with bind_request_deadline(seconds, metrics=ctx.metrics):
                return await handle_decisions(request, body)
        except RequestDeadlineExceeded as exc:
            return request_deadline_response(exc)

    idem_kind, idem_response, idem_slot = await resolve_idempotency(request, ctx, body)
    if idem_kind in {"replay", "conflict"} and idem_response is not None:
        return idem_response

    try:
        response = await _dispatch_decisions(request, body)
    except RequestDeadlineExceeded as exc:
        abandon_slot(idem_slot)
        return request_deadline_response(exc)
    except Exception:
        abandon_slot(idem_slot)
        raise

    if isinstance(response, JSONResponse) and 200 <= response.status_code < 300:
        try:
            payload = json.loads(response.body)
        except Exception:
            abandon_slot(idem_slot)
            return response
        if isinstance(payload, dict):
            complete_json_slot(
                idem_slot, status_code=response.status_code, payload=payload
            )
        else:
            abandon_slot(idem_slot)
        return response

    abandon_slot(idem_slot)
    return response
