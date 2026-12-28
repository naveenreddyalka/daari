"""Keyed /v1/decisions questions with multi_choice and extract_* types (#2779)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.decisions import DecisionsRequest, parse_decisions_body
from tests.unit.test_decisions import (
    _BODY,
    _SYSTEMONE_OK,
    _app,
    _patch_frontier,
    _patch_local,
)

MULTI = {
    "type": "multi_choice",
    "instructions": "Which topics apply?",
    "choices": [{"value": "billing"}, {"value": "shipping"}, {"value": "tech"}],
}
MIXED = {
    "urgent": {"type": "predicate", "instructions": "Is this urgent?"},
    "vendor": {"type": "extract_string", "instructions": "Extract the vendor name."},
    "amount": {"type": "extract_number", "instructions": "Extract the amount.", "criteria": {"unit": "USD"}},
    "topics": MULTI,
}


async def _post(app, body):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.post("/v1/decisions", json=body)


def _local(monkeypatch, answers):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.read()))
        return httpx.Response(
            200,
            json={
                "model": "nimble",
                "answers": answers,
                "usage": {"input_tokens": 100, "output_tokens": 4},
            },
        )

    _patch_local(monkeypatch, handler)
    return seen


def _frontier(settings, monkeypatch, answers, *, slot="openai", base="https://api.openai.com/v1"):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.read()))
        return httpx.Response(
            200,
            json={
                "id": "dec_map",
                "model": "gpt-6-luna",
                "answers": answers,
                "usage": {"input_tokens": 80, "output_tokens": 0},
            },
        )

    _patch_frontier(monkeypatch, handler)
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(id=slot, base_url=base, model="gpt-6-luna", keys=["sk-test"])
    ]
    return seen


def test_map_form_parses_with_names_from_keys():
    body = parse_decisions_body({"input": "x", "questions": MIXED})
    assert isinstance(body, DecisionsRequest)
    assert [q.name for q in body.questions] == list(MIXED)


@pytest.mark.parametrize(
    "questions",
    [
        {"ok": {"type": "vibes", "instructions": "x"}},
        [{"type": "vibes", "name": "ok", "instructions": "x"}],
        {"ok": {"type": "extract_vibes", "instructions": "x"}},
    ],
)
def test_unknown_question_type_is_rejected(questions):
    result = parse_decisions_body({"input": "x", "questions": questions})
    assert isinstance(result, JSONResponse)
    assert result.status_code == 400
    message = json.loads(result.body)["error"]["message"]
    assert "Unknown question type" in message and "vibes" in message
    assert "multi_choice" in message and "extract_string" in message


@pytest.mark.parametrize(
    "questions",
    [{}, {"ok": "nope"}, {" ": {"type": "predicate", "instructions": "x"}},
     {"topics": {"type": "multi_choice", "instructions": "x"}}],
)
def test_malformed_map_is_rejected(questions):
    result = parse_decisions_body({"input": "x", "questions": questions})
    assert isinstance(result, JSONResponse) and result.status_code == 400


@pytest.mark.asyncio
async def test_multi_choice_round_trips_locally(settings, monkeypatch):
    seen = _local(
        monkeypatch,
        {
            "topics": {
                "type": "multi_choice",
                "choices": ["billing", "tech"],
                "probabilities": {"billing": 0.9, "shipping": 0.1, "tech": 0.7},
            }
        },
    )
    response = await _post(
        _app(settings), {"model": "nimble", "input": "ticket", "questions": {"topics": MULTI}}
    )
    assert response.status_code == 200, response.text
    question = seen[0]["questions"]["topics"]
    assert question["type"] == "multi_choice"
    assert set(question["criteria"]) == {"billing", "shipping", "tech"}
    answer = response.json()["answers"]["topics"]
    assert answer["choices"] == ["billing", "tech"]
    assert {"value": "tech", "probability": 0.7} in answer["probabilities"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slot", "base"),
    [("openai", "https://api.openai.com/v1"), ("openrouter", "https://openrouter.ai/api/v1")],
)
async def test_multi_choice_round_trips_on_frontier(settings, monkeypatch, slot, base):
    answer = {
        "type": "multi_choice",
        "name": "topics",
        "choices": ["billing", "tech"],
        "probabilities": [{"value": "billing", "probability": 0.9}],
    }
    upstream = {"topics": answer} if slot == "openrouter" else [answer]
    seen = _frontier(settings, monkeypatch, upstream, slot=slot, base=base)
    response = await _post(
        _app(settings),
        {"model": "gpt-6-luna", "input": "ticket", "questions": {"topics": MULTI}},
    )
    assert response.status_code == 200, response.text
    sent = seen[0]["questions"]
    if slot == "openrouter":
        assert seen[0]["state"] == "ticket" and "input" not in seen[0]
        assert sent == {
            "topics": {
                "type": "multi_choice",
                "instructions": "Which topics apply?",
                "criteria": {"billing": "billing", "shipping": "shipping", "tech": "tech"},
            }
        }
    else:
        assert sent == [{**MULTI, "name": "topics"}]
    assert response.json()["answers"] == {"topics": answer}


@pytest.mark.asyncio
async def test_mixed_map_runs_in_one_call_and_one_ledger_row(settings, monkeypatch):
    seen = _local(
        monkeypatch,
        {
            "urgent": {"type": "boolean", "value": True, "confidence": 0.8},
            "vendor": {"type": "extract_text", "value": "Acme"},
            "amount": {"type": "extract_number", "value": 42},
            "topics": {"type": "multi_choice", "choices": ["billing"]},
        },
    )
    app = _app(settings)
    rows: list[dict] = []
    monkeypatch.setattr(
        app.state.ctx.router, "usage_ledger", SimpleNamespace(record=lambda **kw: rows.append(kw))
    )
    body = {"model": "nimble", "input": "Acme invoice 42", "questions": MIXED}
    response = await _post(app, body)
    assert response.status_code == 200, response.text
    assert len(seen) == 1
    sent = seen[0]["questions"]
    assert sent["urgent"]["type"] == "boolean"
    assert sent["vendor"]["type"] == "extract_text"
    assert sent["amount"]["criteria"] == {"unit": "USD"}
    answers = response.json()["answers"]
    assert set(answers) == set(MIXED)
    assert answers["urgent"]["type"] == "predicate"
    assert answers["vendor"]["value"] == "Acme"
    assert answers["vendor"]["type"] == "extract_string"
    assert len(rows) == 1 and rows[0]["tier"] == "decisions"

    cached = await _post(app, body)
    assert cached.json()["daari_meta"]["cache_hit"] is True
    assert cached.json()["answers"] == answers


@pytest.mark.asyncio
async def test_list_form_still_returns_a_list(settings, monkeypatch):
    _local(monkeypatch, _SYSTEMONE_OK["answers"])
    response = await _post(_app(settings), _BODY)
    assert isinstance(response.json()["answers"], list)


@pytest.mark.asyncio
async def test_extracted_values_go_through_output_guardrails(monkeypatch):
    from daari.gateway import guardrails
    from daari.gateway.decisions import _apply_decisions_output_policy

    def screen(text, engine, metrics=None):
        return SimpleNamespace(blocked=False, text=text.replace("secret", "[redacted]"))

    monkeypatch.setattr(guardrails, "apply_endpoint_output_policy", screen)
    item = {"type": "extract_string", "name": "v", "value": "secret"}
    multi = {"type": "multi_choice", "name": "m", "choices": ["secret"]}
    data, _ = _apply_decisions_output_policy({"answers": {"v": item, "m": multi}}, object())
    assert data["answers"]["v"]["value"] == "[redacted]"
    assert data["answers"]["m"]["choices"] == ["[redacted]"]
    data, _ = _apply_decisions_output_policy({"answers": [item, multi]}, object())
    assert data["answers"][0]["value"] == "[redacted]"
    assert data["answers"][1]["choices"] == ["[redacted]"]


def test_untyped_extract_answers_are_tagged_for_screening():
    from daari.gateway.decisions import _with_declared_types

    body = parse_decisions_body({"input": "x", "questions": MIXED})
    data = _with_declared_types({"answers": {"vendor": {"value": "Acme"}}}, body)
    assert data["answers"]["vendor"]["type"] == "extract_string"
