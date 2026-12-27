"""Hermetic gateway fence for the 2026-11-29 to 12-01 FinOps and batch wave (#2567).

Pins pre-authentication refusals leaving usage/spend row counts unchanged,
``BatchImageGeneration*`` batch results round-tripping typed fields, the
LiteLLM LTS **1.108.21** compare floor, and the Gemini 4 Carbon/Argon
2026-12-01 list-rate cliff. Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig, Settings
from daari.enterprise.audit import _invalid_key_seen
from daari.gateway.batches import STATUS_COMPLETED
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.preauth_spend import bind_preauth_refusal, reset_preauth_refusal
from daari.observability.spend import SpendLedger, install_spend_hook
from daari.observability.usage import UsageLedger
from daari.pricing import cost_usd, resolve_price
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

ROOT = Path(__file__).resolve().parents[2]
COMPARE = ROOT / "docs/developer/resources/compare-litellm.md"
COMPARE_SHORT = ROOT / "docs/developer/resources/compare.md"
CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
TOKENS = (1_000_000, 1_000_000)

_IMAGE_OK = {
    "created": 1_700_000_000,
    "data": [
        {"url": "https://cdn.example/fence-a.png", "revised_prompt": "fence a"},
        {"b64_json": "ZmVuY2U=", "revised_prompt": "fence b"},
    ],
    "usage": {"prompt_tokens": 12, "completion_tokens": 1024, "total_tokens": 1036},
}


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _short_local(request: InternalRequest, **kwargs) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama",
            latency_ms=1,
            input_tokens=4,
            output_tokens=8,
        ),
    )


def _usage_requests(ledger: UsageLedger) -> int:
    return int(ledger.report(days=1).get("totals", {}).get("requests") or 0)


def _spend_rows(spend: SpendLedger) -> int:
    return int(spend.count_rows(since="2000-01-01T00:00:00+00:00") or 0)


def _preauth_app(settings: Settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    application = _app(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    application.state.ctx.router.usage_ledger = ledger
    application.state.ctx.router.spend_ledger = spend
    install_spend_hook(ledger, spend)
    application.state.ctx.router.ollama.execute = _short_local
    return application, store, ledger, spend


@pytest.mark.asyncio
async def test_preauth_refusals_leave_usage_and_spend_counts_unchanged(settings, tmp_path):
    """Pre-auth 401s write no usage/spend rows; authenticated calls still do (#2563)."""
    _invalid_key_seen.clear()
    application, store, ledger, spend = _preauth_app(settings, tmp_path)
    created = store.create("fence-good", client_id="fence-good")

    # Late writers (finalize hooks, spend log) run after the 401 is built; they
    # must honor the request's pre-auth marker or the fence fails on revert.
    @application.middleware("http")
    async def late_usage_writer(request, call_next):
        response = await call_next(request)
        token = bind_preauth_refusal(bool(getattr(request.state, "preauth_refusal", False)))
        try:
            ledger.record(tier="L3", client_id="late-writer", input_tokens=4, output_tokens=2)
        finally:
            reset_preauth_refusal(token)
        return response

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        ok = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "Authorization": f"Bearer {created.plaintext}"},
        )
        assert ok.status_code == 200, ok.text
        usage_before = _usage_requests(ledger)
        spend_before = _spend_rows(spend)
        assert usage_before == 2
        assert spend_before == 2

        refusals = (
            {},
            {"Authorization": "Bearer sk-unknown-fence"},
            {"Authorization": "Basic not-a-bearer"},
        )
        for headers in refusals:
            response = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
            assert response.status_code == 401, (headers, response.text)

    assert _usage_requests(ledger) == usage_before, "pre-auth refusal wrote a usage row"
    assert _spend_rows(spend) == spend_before, "pre-auth refusal wrote a spend row"


def _patch_images_upstream(monkeypatch, handler):
    from daari.gateway import images

    images._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.images.httpx.AsyncClient", Patched)


@pytest.mark.asyncio
async def test_image_generation_batch_round_trips_typed_fields(settings, tmp_path, monkeypatch):
    """Image batches keep BatchImageGenerationResponse fields through /results (#2564)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_IMAGE_OK)

    _patch_images_upstream(monkeypatch, handler)
    settings.files.path = str(tmp_path / "files")
    settings.batches.path = str(tmp_path / "batches" / "jobs.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="dall-e-3",
            keys=["sk-test"],
        )
    ]
    application = _app(settings)

    payload = {
        "endpoint": "/v1/images/generations",
        "model": "dall-e-3",
        "requests": [
            {
                "custom_id": "fence-poster",
                "body": {"prompt": "a fence at dawn", "n": 2, "size": "1024x1024"},
            }
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        created = await client.post("/v1/batches", json=payload)
        assert created.status_code == 200, created.text
        assert created.json()["endpoint"] == "/v1/images/generations"
        batch_id = created.json()["id"]

        final = None
        for _ in range(80):
            retrieved = await client.get(f"/v1/batches/{batch_id}")
            assert retrieved.status_code == 200, retrieved.text
            final = retrieved.json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final is not None and final["status"] == STATUS_COMPLETED, final

        results = await client.get(f"/v1/batches/{batch_id}/results")
        assert results.status_code == 200, results.text

    line = json.loads(results.content.decode().splitlines()[0])
    assert line["custom_id"] == "fence-poster"
    body = line["response"]["body"]
    assert isinstance(body["created"], int)
    assert isinstance(body["expires_at"], int) and body["expires_at"] > body["created"]
    assert body["data"][0]["url"].endswith("fence-a.png")
    assert body["data"][0]["revised_prompt"] == "fence a"
    assert body["data"][1]["b64_json"] == "ZmVuY2U="
    assert "choices" not in body, "image batch result collapsed to a chat shape"

    assert seen, "image batch drain must call the images upstream"
    upstream = json.loads(seen[0].content.decode())
    assert upstream["prompt"] == "a fence at dawn"
    assert upstream["n"] == 2
    assert upstream["size"] == "1024x1024"


def test_compare_docs_keep_lts_10821_and_preauth_note() -> None:
    """compare docs mention LTS 1.108.21 and the 1.111.1 pre-auth silence (#2565)."""
    text = COMPARE.read_text(encoding="utf-8")
    assert "1.108.21" in text
    assert "releases/tag/v1.108.21" in text
    assert "1.111.1" in text
    lower = text.lower()
    assert "pre-auth" in lower or "pre-authentication" in lower
    assert "test_preauth_spend_skip" in text or "preauth_spend" in text
    assert "1.108.21" in COMPARE_SHORT.read_text(encoding="utf-8")


@pytest.mark.parametrize("model", ("gemini-4-carbon", "gemini-4-argon"))
def test_carbon_argon_baseline_on_frozen_cliff_day(model: str) -> None:
    """Carbon/Argon bill list $4/$20 from 2026-12-01, intro $2/$10 before (#2566)."""
    pricing = Settings().pricing
    for when in (date(2026, 12, 1), datetime(2026, 12, 1, tzinfo=timezone.utc)):
        listed = resolve_price(model, pricing, fallback_per_1k=0.002, now=when)
        assert listed.is_fallback is False
        assert listed.input_per_1m == pytest.approx(4.0)
        assert listed.output_per_1m == pytest.approx(20.0)
        assert listed.cached_input_per_1m == pytest.approx(0.20)
    intro = resolve_price(
        model,
        pricing,
        fallback_per_1k=0.002,
        now=datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc),
    )
    assert intro.input_per_1m == pytest.approx(2.0)
    assert intro.output_per_1m == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_carbon_l6_chat_bills_cliff_list_rate(settings, monkeypatch):
    """An L6 Carbon turn after the cliff bills list, not intro (#2566)."""
    model = "gemini-4-carbon"
    if date.today() < date(2026, 12, 1):
        pytest.skip("live-clock L6 pin applies on/after the 2026-12-01 cliff")

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "openai"
    settings.frontier.model = model
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-carbon",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "billed"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": TOKENS[0],
                    "completion_tokens": TOKENS[1],
                    "total_tokens": TOKENS[0] + TOKENS[1],
                },
            },
        )

    application = _app(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )
    application.state.ctx.router.frontier_enabled = True
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", _short_local)

    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    expected = cost_usd(model, TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback)
    assert expected == pytest.approx(4.0 + 20.0)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": model, "messages": [{"role": "user", "content": "bill carbon"}]},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6"
    assert float(body["daari_meta"]["cost_usd"]) == pytest.approx(expected)
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
