"""Refuse billing_policy.bill_to=user_profile on batch drain items (#2410)."""

from __future__ import annotations

import pytest

from daari.gateway.batches import (
    ITEM_COMPLETED,
    ITEM_FAILED,
    STATUS_COMPLETED,
    BatchGovernance,
    BatchItemRejected,
    BatchStore,
)
from daari.gateway.openai import _execute_batch_chat_body
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.anthropic_messages import batch_user_profile_billing_error
from daari.router.router import AppContext
from tests.conftest import mock_all_ollama_executors

POLICY_CUSTOMER = {"type": "billing_policy", "bill_to": "user_profile"}
POLICY_SELF = {"type": "billing_policy", "bill_to": "self"}


def test_batch_user_profile_billing_error_helper():
    err = batch_user_profile_billing_error(POLICY_CUSTOMER)
    assert err is not None
    assert err["type"] == "invalid_request_error"
    assert "user_profile" in err["message"]
    assert "batch" in err["message"].lower() or "Message Batches" in err["message"]
    assert batch_user_profile_billing_error(POLICY_SELF) is None
    assert batch_user_profile_billing_error(None) is None


@pytest.mark.asyncio
async def test_batch_drain_refuses_user_profile_keeps_self(settings, monkeypatch):
    """user_profile item errors; self / omitted siblings complete (#2410)."""
    app_ctx = AppContext.from_settings(settings)
    routed: list[str] = []

    async def fake(request: InternalRequest) -> InternalResponse:
        content = (request.messages[0].content if request.messages else "") or ""
        routed.append(content)
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, app_ctx.router, fake)
    store = BatchStore()
    job = store.create(
        requests=[
            {
                "custom_id": "self-ok",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "self"}],
                    "billing_policy": POLICY_SELF,
                },
            },
            {
                "custom_id": "customer-paid",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "customer"}],
                    "billing_policy": POLICY_CUSTOMER,
                },
            },
            {
                "custom_id": "omitted-ok",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "omitted"}],
                },
            },
        ],
    )

    async def execute_one(item_body: dict) -> dict:
        return await _execute_batch_chat_body(app_ctx, item_body)

    await store.run_job(job.id, execute_one)
    refreshed = store.get(job.id)
    assert refreshed is not None
    assert refreshed.status == STATUS_COMPLETED

    by_id = {item.custom_id: item for item in refreshed.items}
    assert by_id["self-ok"].status == ITEM_COMPLETED
    assert by_id["omitted-ok"].status == ITEM_COMPLETED
    assert by_id["customer-paid"].status == ITEM_FAILED
    assert isinstance(by_id["customer-paid"].error, dict)
    assert by_id["customer-paid"].error["type"] == "invalid_request_error"
    assert "user_profile" in by_id["customer-paid"].error["message"]

    failed_row = next(
        r for r in refreshed.results if r["custom_id"] == "customer-paid"
    )
    assert failed_row["response"]["status_code"] == 400
    assert failed_row["error"]["type"] == "invalid_request_error"
    assert "customer" not in routed
    assert "self" in routed
    assert "omitted" in routed


@pytest.mark.asyncio
async def test_batch_governance_user_profile_refuses_all_items(settings, monkeypatch):
    """Creating-request snapshot bill_to=user_profile fails closed (#2410)."""
    app_ctx = AppContext.from_settings(settings)
    routed = {"n": 0}

    async def fake(request: InternalRequest) -> InternalResponse:
        routed["n"] += 1
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, app_ctx.router, fake)
    gov = BatchGovernance(billing_policy=POLICY_CUSTOMER)
    with pytest.raises(BatchItemRejected) as denied:
        await _execute_batch_chat_body(
            app_ctx,
            {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "hi"}]},
            governance=gov,
        )
    assert denied.value.error["type"] == "invalid_request_error"
    assert "user_profile" in denied.value.error["message"]
    assert routed["n"] == 0

    ok = await _execute_batch_chat_body(
        app_ctx,
        {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "hi"}]},
        governance=BatchGovernance(billing_policy=POLICY_SELF),
    )
    assert ok["choices"]
    assert routed["n"] >= 1
