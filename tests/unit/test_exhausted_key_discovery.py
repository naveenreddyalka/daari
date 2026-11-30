"""USD-exhausted keys still reach /v1/models and count_tokens (#2395).

LiteLLM 1.112.0-dev.1 / #51675 locked exhausted keys out of listing and
token counting. daari must keep discovery + estimation open after a spend
cliff while generative routes still 402.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.usage import UsageLedger
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
COMPARE = "docs/developer/resources/compare-litellm.md"


def _mock_execute(app):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=f"ok:{request.meta.client_id}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    app.state.ctx.router.ollama.execute = fake


def _spend(ledger: UsageLedger, client_id: str, usd: float) -> None:
    ledger.record(
        tier="L6",
        client_id=client_id,
        model="",
        input_tokens=int(usd / 0.002 * 1000),
        output_tokens=0,
    )


def _app_with_keys(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    _mock_execute(app)
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    app.state.ctx.router.usage_ledger = ledger
    return app, store, ledger


@pytest.mark.asyncio
async def test_exhausted_key_chat_402_but_models_and_count_tokens_ok(settings, tmp_path):
    app, store, ledger = _app_with_keys(settings, tmp_path)
    key = store.create("exhausted", client_id="key-exhausted", daily_budget_usd=1.0)
    _spend(ledger, "key-exhausted", 5.0)
    headers = {"Authorization": f"Bearer {key.plaintext}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        chat = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        models = await client.get("/v1/models", headers=headers)
        count = await client.post(
            "/v1/messages/count_tokens",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "how many?"}],
            },
            headers={**META_HEADERS, **headers},
        )

    assert chat.status_code == 402
    assert chat.json()["error"]["type"] == "budget_exceeded"
    assert models.status_code == 200, models.text
    payload = models.json()
    assert payload.get("object") == "list" or "data" in payload
    assert isinstance(payload.get("data"), list)
    assert len(payload["data"]) >= 1
    assert count.status_code == 200, count.text
    assert "input_tokens" in count.json()


def test_compare_litellm_notes_exhausted_key_discovery_immunity():
    text = open(COMPARE, encoding="utf-8").read().lower()
    assert "51675" in text or "1.112" in text
    assert "exhausted" in text
    assert "/v1/models" in text or "models" in text
    assert "count_tokens" in text or "count tokens" in text
