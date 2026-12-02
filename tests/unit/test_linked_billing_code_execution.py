"""Refuse customer-paid + billable code_execution before L6 (#2409)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.router.anthropic_messages import (
    reject_customer_paid_code_execution,
    tools_include_billable_code_execution,
)
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

CODE_EXEC_TOOL = {
    "type": "code_execution_20250825",
    "name": "code_execution",
}
POLICY_CUSTOMER = {"type": "billing_policy", "bill_to": "user_profile"}
POLICY_SELF = {"type": "billing_policy", "bill_to": "self"}


def test_tools_include_billable_code_execution_detects_shapes():
    assert tools_include_billable_code_execution([CODE_EXEC_TOOL])
    assert tools_include_billable_code_execution(
        [{"type": "code_interpreter"}, {"type": "function", "function": {"name": "x"}}]
    )
    assert not tools_include_billable_code_execution(
        [{"type": "function", "function": {"name": "search"}}]
    )
    assert not tools_include_billable_code_execution(None)


def test_reject_only_when_customer_paid_and_code_execution():
    assert (
        reject_customer_paid_code_execution(
            billing_policy=POLICY_CUSTOMER, tools=[CODE_EXEC_TOOL]
        )
        is not None
    )
    assert (
        reject_customer_paid_code_execution(
            billing_policy=POLICY_SELF, tools=[CODE_EXEC_TOOL]
        )
        is None
    )
    assert (
        reject_customer_paid_code_execution(billing_policy=None, tools=[CODE_EXEC_TOOL])
        is None
    )
    assert (
        reject_customer_paid_code_execution(
            billing_policy=POLICY_CUSTOMER,
            tools=[{"type": "function", "name": "search", "input_schema": {}}],
        )
        is None
    )


@pytest.mark.asyncio
async def test_messages_refuses_customer_paid_code_execution_before_route(settings, monkeypatch):
    settings.frontier.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    routed = {"n": 0}

    async def fake_route(request):
        routed["n"] += 1
        raise AssertionError("must not reach router")

    application.state.ctx.router.route = fake_route  # type: ignore[method-assign]
    events: list[str] = []

    def capture(name: str, payload=None, **kwargs):
        events.append(name)

    monkeypatch.setattr("daari.gateway.anthropic.log_gateway_event", capture)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            headers={**META_HEADERS, "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "run code"}],
                "billing_policy": POLICY_CUSTOMER,
                "tools": [CODE_EXEC_TOOL],
            },
        )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["type"] == "invalid_request_error"
    assert "code_execution" in body["error"]["message"]
    assert routed["n"] == 0
    assert "linked_billing_code_execution_refused" in events


@pytest.mark.asyncio
async def test_messages_allows_platform_paid_code_execution(settings):
    from daari.gateway.internal import DaariMeta, InternalResponse

    settings.frontier.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_route(request):
        assert request.meta.billing_policy == POLICY_SELF
        return InternalResponse(
            content="ok",
            model="claude-sonnet-5-5",
            daari_meta=DaariMeta(tier="L6", executor="frontier", latency_ms=1),
        )

    application.state.ctx.router.route = fake_route  # type: ignore[method-assign]
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            headers={
                **META_HEADERS,
                "anthropic-version": "2023-06-01",
                "X-Daari-Tier-Override": "L6",
            },
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "run code"}],
                "billing_policy": POLICY_SELF,
                "tools": [CODE_EXEC_TOOL],
            },
        )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_chat_refuses_customer_paid_code_execution(settings):
    settings.frontier.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_route(request):
        raise AssertionError("must not route")

    application.state.ctx.router.route = fake_route  # type: ignore[method-assign]
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={**META_HEADERS, "X-Daari-Tier-Override": "L6"},
            json={
                "model": "claude-sonnet-5-5",
                "messages": [{"role": "user", "content": "run"}],
                "billing_policy": POLICY_CUSTOMER,
                "tools": [{"type": "code_interpreter"}],
            },
        )
    assert response.status_code == 400
    assert "code_execution" in response.text.lower()
