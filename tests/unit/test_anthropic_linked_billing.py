"""Anthropic linked billing: billing_policy forward + ledger bill_to (#2403)."""

from __future__ import annotations

import json
import sqlite3

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.enterprise.analytics_reconcile import reconcile
from daari.gateway.anthropic import AnthropicRequest
from daari.gateway.internal import (
    DaariMeta,
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.gateway.openai import ChatCompletionRequest
from daari.observability.metrics import Metrics
from daari.observability.spend import (
    EXPORT_FIELDS,
    GROUP_BY_DIMS,
    SpendContext,
    SpendLedger,
    bind_spend_context,
    install_spend_hook,
)
from daari.observability.usage import UsageLedger
from daari.router.anthropic_messages import (
    BILLING_POLICY_BETA,
    anthropic_headers_for_request,
    bill_to_for_policy,
    normalize_billing_policy,
    to_anthropic_payload,
)
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext, OllamaExecutor, Router
from daari.server.app import create_app
from tests.conftest import META_HEADERS, NoopEmbedder

SINCE = "2026-01-01T00:00:00+00:00"
TS = "2026-11-20T12:00:00+00:00"


def _request(**meta_kwargs) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="daari",
        meta=RequestMeta(**meta_kwargs),
    )


# --- shape validation --------------------------------------------------------


def test_normalize_billing_policy_accepts_self_and_user_profile():
    assert normalize_billing_policy(
        {"type": "billing_policy", "bill_to": "user_profile"}
    ) == {"type": "billing_policy", "bill_to": "user_profile"}
    assert normalize_billing_policy({"type": "billing_policy", "bill_to": "self"}) == {
        "type": "billing_policy",
        "bill_to": "self",
    }
    assert normalize_billing_policy(None) is None


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "billing_policy", "bill_to": "other"},
        {"type": "other", "bill_to": "self"},
        {"bill_to": "self"},
        "user_profile",
        [],
    ],
)
def test_normalize_billing_policy_rejects_malformed(raw):
    with pytest.raises(ValueError, match="billing_policy"):
        normalize_billing_policy(raw)


def test_anthropic_request_accepts_and_rejects_billing_policy():
    ok = AnthropicRequest(
        model="claude-sonnet-5-5",
        messages=[{"role": "user", "content": "hi"}],
        billing_policy={"type": "billing_policy", "bill_to": "user_profile"},
    )
    assert ok.billing_policy == {
        "type": "billing_policy",
        "bill_to": "user_profile",
    }
    with pytest.raises(ValidationError):
        AnthropicRequest(
            model="claude-sonnet-5-5",
            messages=[{"role": "user", "content": "hi"}],
            billing_policy={"type": "billing_policy", "bill_to": "org"},
        )


def test_chat_completion_request_accepts_billing_policy():
    body = ChatCompletionRequest.model_validate(
        {
            "model": "claude-sonnet-5-5",
            "messages": [{"role": "user", "content": "hi"}],
            "billing_policy": {"type": "billing_policy", "bill_to": "self"},
        }
    )
    assert body.billing_policy == {"type": "billing_policy", "bill_to": "self"}


def test_bill_to_for_policy_maps_platform_vs_user_profile():
    assert bill_to_for_policy(None) == "platform"
    assert bill_to_for_policy({"type": "billing_policy", "bill_to": "self"}) == "platform"
    assert (
        bill_to_for_policy({"type": "billing_policy", "bill_to": "user_profile"})
        == "user_profile"
    )


# --- forward on Anthropic L6 only --------------------------------------------


def test_to_anthropic_payload_forwards_billing_policy_verbatim():
    policy = {"type": "billing_policy", "bill_to": "user_profile"}
    payload = to_anthropic_payload(
        _request(billing_policy=policy),
        model="claude-sonnet-5-5",
    )
    assert payload["billing_policy"] == policy


def test_to_anthropic_payload_omits_billing_policy_when_absent():
    payload = to_anthropic_payload(_request(), model="claude-sonnet-5-5")
    assert "billing_policy" not in payload


def test_anthropic_headers_merge_billing_beta_when_policy_set():
    headers = anthropic_headers_for_request(
        "sk-ant",
        _request(
            billing_policy={"type": "billing_policy", "bill_to": "user_profile"},
            anthropic_user_profile_id="uprof_1",
        ),
    )
    assert BILLING_POLICY_BETA in headers.get("anthropic-beta", "")
    assert headers.get("anthropic-user-profile-id") == "uprof_1"


@pytest.mark.asyncio
async def test_frontier_anthropic_forwards_billing_policy_and_beta():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    policy = {"type": "billing_policy", "bill_to": "user_profile"}
    await executor.execute(
        _request(
            billing_policy=policy,
            anthropic_beta="other-beta",
            anthropic_user_profile_id="uprof_x",
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert seen["body"]["billing_policy"] == policy
    beta = seen["headers"].get("anthropic-beta", "")
    assert BILLING_POLICY_BETA in beta
    assert "other-beta" in beta


@pytest.mark.asyncio
async def test_openai_frontier_never_emits_billing_policy():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )
    await executor.execute(
        _request(billing_policy={"type": "billing_policy", "bill_to": "user_profile"}),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert "billing_policy" not in seen["body"]


# --- ledger + budgets + reconcile --------------------------------------------


def test_spend_schema_and_export_include_bill_to(tmp_path):
    path = tmp_path / "spend.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE spend_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                request_id TEXT NOT NULL,
                key_id TEXT NOT NULL DEFAULT '',
                team_id TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT '',
                user_id TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                tier TEXT NOT NULL DEFAULT '',
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                cache_write_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0,
                cost_avoided_usd REAL NOT NULL DEFAULT 0,
                cache_hit INTEGER NOT NULL DEFAULT 0,
                usage_speed TEXT NOT NULL DEFAULT '',
                service_tier TEXT NOT NULL DEFAULT '',
                completion_window TEXT NOT NULL DEFAULT '',
                credential_source TEXT NOT NULL DEFAULT '',
                frontier_slot_id TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            "INSERT INTO spend_requests (ts, request_id, model, tier, cost_usd)"
            " VALUES (?, 'old', 'claude-sonnet-5-5', 'L6', 0.4)",
            (TS,),
        )
    ledger = SpendLedger(path, enabled=True)
    with sqlite3.connect(path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(spend_requests)")}
    assert "bill_to" in columns
    rows = list(ledger.iter_rows(since=SINCE))
    assert rows[0]["bill_to"] == ""
    assert "bill_to" in EXPORT_FIELDS
    assert "bill_to" in GROUP_BY_DIMS


def test_record_from_usage_stamps_bill_to_and_keeps_catalog_cost(tmp_path):
    usage = UsageLedger(tmp_path / "ledger.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    install_spend_hook(usage, spend)
    bind_spend_context(
        SpendContext(
            key_id="key-a",
            client_id="client-a",
            request_id="req-bill",
            bill_to="user_profile",
            reported_cost=0.42,
            catalog_input_tokens=100,
            catalog_output_tokens=20,
        )
    )
    # Budgets see $0 (zeroed tokens); spend restores catalog from SpendContext.
    usage.record(
        tier="L6",
        cache_hit=False,
        prompt_chars=10,
        completion_chars=5,
        client_id="client-a",
        model="claude-sonnet-5-5",
        provider="anthropic",
        input_tokens=0,
        output_tokens=0,
        reported_cost=0.0,
    )
    rows = list(spend.iter_rows(since=SINCE))
    assert len(rows) == 1
    assert rows[0]["bill_to"] == "user_profile"
    assert rows[0]["cost_usd"] == pytest.approx(0.42)
    assert usage.frontier_spend_usd_for_client("client-a", window="day") == pytest.approx(
        0.0
    )


def _transport(amount_cents: str, *, tokens: int = 50):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/cost"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "starting_at": "2026-11-20T00:00:00Z",
                            "group": {"model": "claude-sonnet-5-5"},
                            "cost": {
                                "amount": amount_cents,
                                "list_amount": amount_cents,
                            },
                        }
                    ],
                    "has_more": False,
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "starting_at": "2026-11-20T00:00:00Z",
                        "group": {"model": "claude-sonnet-5-5"},
                        "usage": {"total_tokens": tokens},
                    }
                ],
                "has_more": False,
            },
        )

    return httpx.MockTransport(handler)


def test_reconcile_excludes_customer_paid_bill_to(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    ledger.record(
        ts="2026-11-20T12:00:00+00:00",
        request_id="plat",
        model="claude-sonnet-5-5",
        provider="anthropic",
        tier="L6",
        input_tokens=40,
        output_tokens=10,
        cost_usd=1.0,
        credential_source="global",
        bill_to="platform",
    )
    ledger.record(
        ts="2026-11-20T12:01:00+00:00",
        request_id="cust",
        model="claude-sonnet-5-5",
        provider="anthropic",
        tier="L6",
        input_tokens=40,
        output_tokens=10,
        cost_usd=0.75,
        credential_source="global",
        bill_to="user_profile",
    )
    result = reconcile(
        api_key="sk-test",
        ledger=ledger,
        since="2026-11-19T00:00:00Z",
        until="2026-11-22T00:00:00Z",
        threshold_pct=5.0,
        transport=_transport("100.000000", tokens=50),
    )
    assert len(result.rows) == 1
    assert result.rows[0].daari_cost_usd == pytest.approx(1.0)
    assert result.excluded.cost_usd == pytest.approx(0.75)
    assert result.excluded.by_source.get("user_profile") == pytest.approx(0.75)


# --- gateway parse + refusal -------------------------------------------------


@pytest.mark.asyncio
async def test_messages_malformed_billing_policy_is_400(settings):
    settings.frontier.enabled = False
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            headers={**META_HEADERS, "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
                "billing_policy": {"type": "billing_policy", "bill_to": "org"},
            },
        )
    assert response.status_code in {400, 422}
    assert "billing_policy" in response.text.lower()


def test_linked_billing_refusal_response_passes_upstream_body():
    from daari.gateway.client_errors import linked_billing_refusal_response

    refusal_body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "customer organization cannot be billed",
            "details": {"error_code": "user_profile_not_billable"},
        },
    }
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(400, json=refusal_body, request=request)
    exc = httpx.HTTPStatusError("refused", request=request, response=response)
    out = linked_billing_refusal_response(exc)
    assert out is not None
    assert out.status_code == 400
    assert out.body  # JSONResponse
    payload = json.loads(out.body.decode())
    assert payload["error"]["details"]["error_code"] == "user_profile_not_billable"

    other = httpx.HTTPStatusError(
        "nope",
        request=request,
        response=httpx.Response(
            400,
            json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}},
            request=request,
        ),
    )
    assert linked_billing_refusal_response(other) is None


@pytest.mark.asyncio
async def test_customer_paid_refusal_surfaces_verbatim_via_messages(settings):
    from daari.gateway.internal import InternalResponse

    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    refusal_body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "customer organization cannot be billed",
            "details": {"error_code": "user_profile_not_billable"},
        },
    }

    async def fake_route(request: InternalRequest) -> InternalResponse:
        assert request.meta.billing_policy == {
            "type": "billing_policy",
            "bill_to": "user_profile",
        }
        req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        resp = httpx.Response(400, json=refusal_body, request=req)
        raise httpx.HTTPStatusError("refused", request=req, response=resp)

    application.state.ctx.router.route = fake_route  # type: ignore[method-assign]

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            headers={
                **META_HEADERS,
                "anthropic-version": "2023-06-01",
                "anthropic-beta": BILLING_POLICY_BETA,
                "anthropic-user-profile-id": "uprof_customer",
                "X-Daari-Tier-Override": "L6",
            },
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "bill me"}],
                "billing_policy": {
                    "type": "billing_policy",
                    "bill_to": "user_profile",
                },
            },
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["details"]["error_code"] == "user_profile_not_billable"


@pytest.mark.asyncio
async def test_router_l6_row_records_bill_to(tmp_path):
    async def serve(request: InternalRequest, *, escalated_from, local_confidence):
        bill = bill_to_for_policy(getattr(request.meta, "billing_policy", None))
        return InternalResponse(
            content="ok",
            model="claude-sonnet-5-5",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                model="claude-sonnet-5-5",
                input_tokens=80,
                output_tokens=20,
                usage_estimated=False,
                cost_usd=0.55,
                bill_to=bill,
                credential_source="global",
                frontier_slot_id="anthropic",
            ),
        )

    from daari.router.frontier_pool import FrontierPool, ProviderSlot

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-5",
        api_key="sk-ant",
        provider="anthropic",
    )
    executor.execute = serve  # type: ignore[method-assign]
    pool = FrontierPool(
        slots=[ProviderSlot(id="anthropic", executor=executor, keys=["sk-ant"])],
        api_key="sk-ant",
        default_model="claude-sonnet-5-5",
    )

    local = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b")
    usage = UsageLedger(tmp_path / "usage.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    install_spend_hook(usage, spend)
    router = Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=local,
        ollama_l3=local,
        ollama_l4=local,
        ollama_l5=local,
        metrics=Metrics(),
        frontier=pool,
        frontier_enabled=True,
        usage_ledger=usage,
        frontier_price_per_1k_tokens=0.002,
        virtual_models={"byok-chat": ["anthropic/claude-sonnet-5-5"]},
    )
    router.spend_ledger = spend

    response = await router.route(
        InternalRequest(
            messages=[Message(role="user", content="hi")],
            model="byok-chat",
            meta=RequestMeta(
                key_id="k1",
                client_id="c1",
                billing_policy={"type": "billing_policy", "bill_to": "user_profile"},
                request_id="r-bill",
            ),
        )
    )
    assert response.daari_meta.bill_to == "user_profile"
    rows = list(spend.iter_rows(since=SINCE))
    assert rows
    assert rows[0]["bill_to"] == "user_profile"
    assert float(rows[0]["cost_usd"]) == pytest.approx(0.55)
    assert usage.frontier_spend_usd_for_client("c1", window="day") == pytest.approx(0.0)
