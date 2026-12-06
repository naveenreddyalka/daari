"""Honor configuration_update / additional_tools Responses input items (#2455)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import (
    DaariMeta,
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.gateway.responses import ResponsesRequest, responses_input_to_messages
from daari.gateway.sampling import SamplingParams
from daari.router.frontier import FrontierExecutor
from daari.router.openai_encrypted_reasoning import messages_to_responses_input
from daari.router.router import AppContext
from daari.server.app import create_app


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _config_update(**kwargs):
    item = {"type": "configuration_update"}
    item.update(kwargs)
    return item


def _additional_tools(*, name: str = "lookup_ticket"):
    return {
        "type": "additional_tools",
        "role": "developer",
        "tools": [
            {
                "type": "function",
                "name": name,
                "parameters": {"type": "object", "properties": {}},
            }
        ],
    }


def test_responses_input_keeps_configuration_update_as_passthrough_message():
    body = ResponsesRequest(
        model="daari",
        input=[
            {"type": "message", "role": "user", "content": "hello"},
            _config_update(reasoning={"effort": "high"}),
        ],
    )
    messages = responses_input_to_messages(body)
    assert messages[0].content == "hello"
    assert messages[1].responses_passthrough_item == _config_update(
        reasoning={"effort": "high"}
    )


def test_responses_input_keeps_additional_tools_in_order():
    body = ResponsesRequest(
        model="daari",
        input=[
            {"type": "message", "role": "user", "content": "before"},
            _additional_tools(name="lookup_ticket"),
            {"type": "message", "role": "user", "content": "after"},
        ],
    )
    messages = responses_input_to_messages(body)
    assert [m.content for m in messages if not m.responses_passthrough_item] == [
        "before",
        "after",
    ]
    assert messages[1].responses_passthrough_item == _additional_tools(
        name="lookup_ticket"
    )


def test_messages_to_responses_input_emits_passthrough_items_in_place():
    config = _config_update(reasoning={"effort": "medium"})
    tools = _additional_tools()
    items = messages_to_responses_input(
        [
            Message(role="user", content="hi"),
            Message(role="user", content="", responses_passthrough_item=config),
            Message(role="user", content="", responses_passthrough_item=tools),
            Message(role="user", content="more"),
        ]
    )
    assert items[0]["role"] == "user"
    assert items[0]["content"] == "hi"
    assert items[1] == config
    assert items[2] == tools
    assert items[3]["content"] == "more"


def test_openai_responses_payload_forwards_trailing_configuration_update():
    config = _config_update(reasoning={"effort": "high"})
    request = InternalRequest(
        messages=[
            Message(role="user", content="continue"),
            Message(role="user", content="", responses_passthrough_item=config),
        ],
        model="gpt-6.2-sol",
        sampling=SamplingParams(thinking={"type": "enabled"}),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-sol",
        provider="openai",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["input"][-1] == config
    assert any(
        isinstance(item, dict) and item.get("content") == "continue"
        for item in payload["input"]
    )


def test_unknown_input_item_type_logs_gateway_event(monkeypatch):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.responses.log_gateway_event",
        lambda event, payload: events.append((event, payload)),
    )
    body = ResponsesRequest(
        model="daari",
        input=[
            {"type": "message", "role": "user", "content": "hi"},
            {"type": "future_widget", "id": "w1"},
        ],
    )
    messages = responses_input_to_messages(body)
    assert len(messages) == 1
    assert any(name == "responses_input_item_dropped" for name, _ in events)
    dropped = [p for name, p in events if name == "responses_input_item_dropped"]
    assert dropped[0]["type"] == "future_widget"


@pytest.mark.asyncio
async def test_gateway_forwards_configuration_update_on_l6_payload(settings):
    app = _app(settings)
    captured: dict = {}

    async def fake_route(request: InternalRequest) -> InternalResponse:
        captured["request"] = request
        executor = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model="gpt-6.2-sol",
            provider="openai",
        )
        captured["payload"] = executor._openai_responses_payload(request, stream=False)
        return InternalResponse(
            content="ok",
            model="gpt-6.2-sol",
            daari_meta=DaariMeta(tier="L6", executor="openai", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route
    config = _config_update(reasoning={"effort": "high"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-6.2-sol",
                "input": [
                    {"type": "message", "role": "user", "content": "hello"},
                    config,
                ],
                "reasoning": {"effort": "low"},
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200
    req = captured["request"]
    assert any(m.responses_passthrough_item == config for m in req.messages)
    assert captured["payload"]["input"][-1] == config
    body = response.json()
    warning = (body.get("daari_meta") or {}).get("warning")
    assert warning is None or "responses_prefix_items_ignored" not in warning


@pytest.mark.asyncio
async def test_local_tier_warns_when_configuration_update_ignored(settings):
    app = _app(settings)

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="local ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": [
                    {"type": "message", "role": "user", "content": "hello"},
                    _config_update(reasoning={"effort": "high"}),
                ],
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200
    warning = (response.json().get("daari_meta") or {}).get("warning") or ""
    assert "responses_prefix_items_ignored" in warning
    assert "configuration_update" in warning
