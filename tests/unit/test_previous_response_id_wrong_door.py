"""previous_response_id is refused on chat and Messages, not silently dropped (#2420).

LiteLLM 1.112.0-dev.2 rejects the field on non-Responses routes. daari's chat
and Messages models used to ignore unknown fields, so a client that believed
it was chaining actually sent a context-free turn. /v1/responses still chains.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.response_store import ResponseStore
from daari.router.router import AppContext
from daari.server.app import create_app

COMPARE = Path("docs/developer/resources/compare-litellm.md")
CONCEPTS = Path("docs/developer/concepts/clients-and-gateways.md")

CHAT = {
    "model": "daari",
    "messages": [{"role": "user", "content": "and then?"}],
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _mock_route(app):
    calls = {"n": 0, "last": None}

    async def fake_route(request: InternalRequest) -> InternalResponse:
        calls["n"] += 1
        calls["last"] = request
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("previous_response_id", ["resp_prior", ""])
async def test_chat_completions_rejects_previous_response_id(
    settings, stream, previous_response_id
):
    app = _app(settings)
    calls = _mock_route(app)
    payload = {
        **CHAT,
        "stream": stream,
        "previous_response_id": previous_response_id,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=payload)

    assert response.status_code == 400
    body = response.json()
    error = body["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] == "previous_response_id"
    assert "previous_response_id" in error["message"]
    assert "/v1/responses" in error["message"]
    assert body.get("type") != "error"
    assert calls["n"] == 0


MESSAGES = {
    "model": "daari",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "and then?"}],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("previous_response_id", ["resp_prior", ""])
async def test_messages_rejects_previous_response_id(settings, stream, previous_response_id):
    app = _app(settings)
    calls = _mock_route(app)
    payload = {
        **MESSAGES,
        "stream": stream,
        "previous_response_id": previous_response_id,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/messages", json=payload)

    assert response.status_code == 400
    body = response.json()
    assert body["type"] == "error"
    error = body["error"]
    assert error["type"] == "invalid_request_error"
    assert "previous_response_id" in error["message"]
    assert "/v1/responses" in error["message"]
    assert calls["n"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/v1/chat/completions", "/v1/messages"])
async def test_null_previous_response_id_still_routes(settings, route):
    """Omitted and JSON null are not chain requests and must still reach a tier."""
    app = _app(settings)
    calls = _mock_route(app)
    base = CHAT if route == "/v1/chat/completions" else MESSAGES

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        omitted = await client.post(route, json=dict(base))
        explicit_null = await client.post(
            route, json={**base, "previous_response_id": None}
        )

    assert omitted.status_code == 200
    assert explicit_null.status_code == 200
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_responses_route_still_chains_previous_response_id(settings):
    app = _app(settings)
    calls = _mock_route(app)
    path = Path(settings.trace.path).expanduser().parent / "responses.sqlite3"
    ResponseStore(path).put(
        "resp_ok",
        {
            "id": "resp_ok",
            "object": "response",
            "status": "completed",
            "output": [],
            "model": "m",
        },
        conversation=[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
        ],
        stored=True,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "and then?",
                "previous_response_id": "resp_ok",
            },
        )

    assert response.status_code == 200
    assert calls["n"] == 1
    contents = [message.content for message in calls["last"].messages]
    assert "hello" in contents
    assert "hi there" in contents
    assert "and then?" in contents


@pytest.mark.asyncio
async def test_batch_chat_body_refuses_previous_response_id(settings):
    from daari.gateway.batches import BatchItemRejected
    from daari.gateway.openai import _execute_batch_chat_body

    app = _app(settings)
    calls = _mock_route(app)
    with pytest.raises(BatchItemRejected) as exc:
        await _execute_batch_chat_body(
            app.state.ctx,
            {**CHAT, "previous_response_id": "resp_prior"},
        )

    assert calls["n"] == 0
    error = exc.value.error
    assert error["type"] == "invalid_request_error"
    assert error.get("param") == "previous_response_id"
    assert "previous_response_id" in error["message"]
    assert "/v1/responses" in error["message"]


def test_docs_name_the_wrong_door_refusal():
    phrase = "not supported on `/v1/chat/completions` or `/v1/messages`"
    compare = COMPARE.read_text(encoding="utf-8")
    concepts = CONCEPTS.read_text(encoding="utf-8")
    assert phrase in compare
    assert "53038" in compare
    assert phrase in concepts
    assert "/v1/responses" in concepts
