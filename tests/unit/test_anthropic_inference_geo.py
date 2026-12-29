"""Anthropic ``inference_geo`` residency and US-only pricing (#2792)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import AnthropicSettings, Settings
from daari.gateway.batches import BatchItemRejected
from daari.gateway.internal import (
    DaariMeta,
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.gateway.openai import _execute_batch_chat_body
from daari.gateway.provider_prefs import RegionUnavailable
from daari.observability.spend import compute_request_usd
from daari.pricing import (
    cost_breakdown,
    cost_usd,
    multi_agent_cost_breakdown,
    regional_processing_factor,
    supports_inference_geo,
)
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import MOCK_MODEL_CONTENT, mock_all_ollama_executors

MODEL = "claude-opus-5-6"
TOKENS = (100_000, 10_000)


class _Upstream:
    def __init__(self, reported: str | None = None) -> None:
        self.reported = reported
        self.calls: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append((str(request.url), body))
        if request.url.path.endswith("/chat/completions"):
            if body.get("stream"):
                chunks = [
                    {"choices": [{"delta": {"content": "openai answer"}, "finish_reason": "stop"}]},
                ]
                text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "openai answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": TOKENS[0], "completion_tokens": TOKENS[1]},
                },
            )
        usage = {"input_tokens": TOKENS[0], "output_tokens": TOKENS[1]}
        if self.reported is not None:
            usage["inference_geo"] = self.reported
        if body.get("stream"):
            events = [
                {"type": "message_start", "message": {"id": "msg_1", "usage": usage}},
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "frontier answer"},
                },
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": TOKENS[1]},
                },
                {"type": "message_stop"},
            ]
            text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body.get("model"),
                "content": [{"type": "text", "text": "The frontier answer is complete."}],
                "stop_reason": "end_turn",
                "usage": usage,
            },
        )

    @property
    def payloads(self) -> list[dict]:
        return [body for _, body in self.calls]


def _executor(
    upstream: _Upstream,
    *,
    provider: str = "anthropic",
    base_url: str = "https://api.anthropic.com",
    model: str = MODEL,
) -> FrontierExecutor:
    return FrontierExecutor(
        base_url=base_url,
        default_model=model,
        api_key="sk-test",
        provider=provider,
        transport=httpx.MockTransport(upstream.handler),
    )


def _slot(slot_id: str, executor: FrontierExecutor, region: str = "") -> ProviderSlot:
    return ProviderSlot(id=slot_id, executor=executor, keys=["sk-test"], region=region)


def _pool(*slots: ProviderSlot) -> FrontierPool:
    first = slots[0].executor
    return FrontierPool(
        slots=list(slots),
        base_url=first.base_url,
        default_model=first.default_model,
        api_key="sk-test",
    )


def _request(geo: str | None = "us", **meta) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
        meta=RequestMeta(inference_geo=geo, **meta),
    )


async def _run(frontier, request: InternalRequest, stream: bool):
    if stream:
        return [event async for event in frontier.stream(request)]
    return await frontier.execute(request, escalated_from="L5", local_confidence=0.1)


def _app(settings, monkeypatch, frontier, *, local: str = "no"):
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    router = app.state.ctx.router
    router.frontier = frontier
    router.frontier_enabled = True

    async def fake_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content=local,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    async def fake_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": local}}
        yield {"done": True, "done_reason": "stop"}

    mock_all_ollama_executors(monkeypatch, router, fake_local)
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(router, tier), "stream", fake_stream)
    return app


async def _post(app, headers: dict | None = None, **extra) -> httpx.Response:
    body = {"model": "daari", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]}
    body.update(extra)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/v1/messages", json=body, headers=headers or {"x-api-key": "k"})


def _events(response: httpx.Response) -> list[dict]:
    return [
        json.loads(line[len("data:") :])
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]


def _price(ctx: AppContext, model: str = MODEL, **kwargs) -> float:
    return cost_usd(
        model,
        *TOKENS,
        ctx.router.pricing,
        fallback_per_1k=float(ctx.router.frontier_price_per_1k_tokens or 0.002),
        **kwargs,
    )


@pytest.mark.parametrize("geo", ["eu", "US", "", 1, ["us"]])
@pytest.mark.asyncio
async def test_invalid_inference_geo_is_anthropic_400(settings, monkeypatch, geo):
    upstream = _Upstream()
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    response = await _post(app, inference_geo=geo)
    assert response.status_code == 400
    body = response.json()
    assert body["type"] == "error"
    assert body["error"]["type"] == "invalid_request_error"
    assert "inference_geo" in body["error"]["message"]
    assert upstream.calls == []


@pytest.mark.parametrize("geo", ["us", "global"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_claude_slot_forwards_inference_geo(geo, stream):
    upstream = _Upstream()
    pool = FrontierPool.from_single(_executor(upstream))
    await _run(pool, _request(geo), stream)
    assert upstream.payloads[0]["inference_geo"] == geo


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_omitted_inference_geo_is_not_sent(stream):
    upstream = _Upstream()
    await _run(_executor(upstream), _request(None), stream)
    assert "inference_geo" not in upstream.payloads[0]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"provider": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-6-luna"},
        {"provider": "anthropic", "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com"},
        {
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "model": "claude-haiku-4-5",
        },
    ],
)
@pytest.mark.asyncio
async def test_other_legs_need_us_region_and_never_send_field(kwargs, stream):
    upstream = _Upstream()
    unpinned = _pool(_slot("a", _executor(upstream, **kwargs)))
    with pytest.raises(RegionUnavailable, match="us"):
        await _run(unpinned, _request("us"), stream)
    assert upstream.calls == []

    pinned = _pool(_slot("a", _executor(upstream, **kwargs), region="us"))
    await _run(pinned, _request("us"), stream)
    assert "inference_geo" not in upstream.payloads[0]

    await _run(unpinned, _request("global"), stream)
    assert "inference_geo" not in upstream.payloads[-1]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_us_skips_ineligible_slots(stream):
    openai, claude = _Upstream(), _Upstream()
    pool = _pool(
        _slot(
            "openai",
            _executor(
                openai, provider="openai", base_url="https://api.openai.com/v1", model="gpt-6-luna"
            ),
        ),
        _slot("anthropic", _executor(claude)),
    )
    await _run(pool, _request("us"), stream)
    assert openai.calls == []
    assert claude.payloads[0]["inference_geo"] == "us"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_us_rewrites_openrouter_to_regional_host(stream):
    upstream = _Upstream()
    executor = _executor(
        upstream, provider="openrouter", base_url="https://openrouter.ai/api/v1", model="gpt-6-luna"
    )
    await _run(_pool(_slot("openrouter", executor)), _request("us"), stream)
    url, body = upstream.calls[0]
    assert url.startswith("https://us.openrouter.ai/")
    assert "inference_geo" not in body
    assert executor.base_url == "https://openrouter.ai/api/v1"


@pytest.mark.asyncio
async def test_gateway_us_without_eligible_slot_stays_local(settings, monkeypatch):
    upstream = _Upstream()
    executor = _executor(
        upstream, provider="openai", base_url="https://api.openai.com/v1", model="gpt-6-luna"
    )
    for frontier in (FrontierPool.from_single(executor), executor):
        app = _app(settings, monkeypatch, frontier)
        response = await _post(app, inference_geo="us")
        assert response.status_code == 200, response.text
        meta = response.json()["daari_meta"]
        assert meta["tier"] != "L6"
        assert meta["warning"] == "region_pin_unavailable"
        assert meta["inference_geo"] == "us"
    assert upstream.calls == []


def _pinned_app(settings, monkeypatch, frontier, pin: str, *, team: bool = False):
    settings.server.api_key = "master"
    store = VirtualKeyStore(settings.virtual_keys_path)
    if team:
        store.create_team("t", region_pin=pin)
        created = store.create("member", team="t")
    else:
        created = store.create("bot", region_pin=pin)
    app = _app(settings, monkeypatch, frontier)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return app, {"x-api-key": created.plaintext}


@pytest.mark.parametrize("team", [False, True])
@pytest.mark.asyncio
async def test_us_conflicts_with_non_us_pin(settings, monkeypatch, team):
    upstream = _Upstream()
    pool = _pool(_slot("anthropic", _executor(upstream), region="eu"))
    app, headers = _pinned_app(settings, monkeypatch, pool, "eu", team=team)
    response = await _post(app, headers, inference_geo="us")
    assert response.status_code == 400, response.text
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert upstream.calls == []


@pytest.mark.asyncio
async def test_global_keeps_existing_pin(settings, monkeypatch):
    us, eu = _Upstream(), _Upstream()
    pool = _pool(
        _slot("anthropic", _executor(us), region="us"),
        _slot("claude", _executor(eu), region="eu"),
    )
    app, headers = _pinned_app(settings, monkeypatch, pool, "eu")
    response = await _post(app, headers, inference_geo="global")
    assert response.status_code == 200, response.text
    assert us.calls == []
    assert len(eu.calls) == 1
    assert "inference_geo" not in eu.payloads[0]
    assert response.json()["daari_meta"]["region_pin"] == "eu"


@pytest.mark.asyncio
async def test_config_default_yields_to_non_us_pin(settings, monkeypatch):
    settings.anthropic.inference_geo = "us"
    upstream = _Upstream()
    pool = _pool(_slot("anthropic", _executor(upstream), region="eu"))
    app, headers = _pinned_app(settings, monkeypatch, pool, "eu")
    response = await _post(app, headers)
    assert response.status_code == 200, response.text
    assert "inference_geo" not in upstream.payloads[0]


def test_config_default_is_null_and_validated():
    assert Settings().anthropic.inference_geo is None
    with pytest.raises(ValidationError):
        AnthropicSettings(inference_geo="eu")


@pytest.mark.asyncio
async def test_config_supplies_omitted_value(settings, monkeypatch):
    settings.anthropic.inference_geo = "us"
    upstream = _Upstream()
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    response = await _post(app)
    assert response.status_code == 200, response.text
    assert upstream.payloads[0]["inference_geo"] == "us"
    response = await _post(app, inference_geo="global")
    assert response.status_code == 200, response.text
    assert upstream.payloads[1]["inference_geo"] == "global"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_local_tier_succeeds_with_inference_geo(settings, monkeypatch, stream):
    upstream = _Upstream()
    app = _app(
        settings,
        monkeypatch,
        FrontierPool.from_single(_executor(upstream)),
        local=MOCK_MODEL_CONTENT,
    )
    app.state.ctx.router.frontier_enabled = False
    response = await _post(app, inference_geo="us", stream=stream)
    assert response.status_code == 200, response.text
    if stream:
        start = next(e for e in _events(response) if e["type"] == "message_start")
        assert start["daari_meta"]["inference_geo"] == "us"
        assert "inference_geo" not in start["message"]["usage"]
    else:
        body = response.json()
        assert body["daari_meta"]["tier"] == "L3"
        assert body["daari_meta"]["inference_geo"] == "us"
        assert "inference_geo" not in body["usage"]
    assert upstream.calls == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_reported_usage_geo_reaches_client(settings, monkeypatch, stream):
    upstream = _Upstream(reported="us")
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    response = await _post(app, inference_geo="us", stream=stream)
    assert response.status_code == 200, response.text
    assert upstream.payloads[0]["inference_geo"] == "us"
    if stream:
        events = _events(response)
        start = next(e for e in events if e["type"] == "message_start")
        delta = next(e for e in events if e["type"] == "message_delta")
        assert start["message"]["usage"]["inference_geo"] == "us"
        assert delta["usage"]["inference_geo"] == "us"
        assert start["daari_meta"]["inference_geo"] == "us"
    else:
        body = response.json()
        assert body["usage"]["inference_geo"] == "us"
        assert body["daari_meta"]["inference_geo"] == "us"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-opus-4-6", True),
        ("claude-opus-4.8", True),
        ("claude-sonnet-5", True),
        ("claude-haiku-5-5", True),
        ("claude-fable-5-2", True),
        ("claude-mythos-5-2", True),
        ("anthropic/claude-sonnet-4-6", True),
        ("claude-haiku-4-5", False),
        ("claude-opus-4-20250514", False),
        ("claude-3-5-sonnet", False),
        ("gpt-6-luna", False),
        ("", False),
        (None, False),
    ],
)
def test_supports_inference_geo(model, expected):
    assert supports_inference_geo(model) is expected


def test_regional_factor_for_inference_geo():
    assert regional_processing_factor(None, MODEL, inference_geo="us") == pytest.approx(1.1)
    assert regional_processing_factor("us", MODEL, inference_geo="us") == pytest.approx(1.1)
    assert regional_processing_factor("us", MODEL) == 1.0
    assert regional_processing_factor(None, MODEL, inference_geo="global") == 1.0
    assert regional_processing_factor(None, "claude-haiku-4-5", inference_geo="us") == 1.0
    assert regional_processing_factor("us", "gpt-6-luna", inference_geo="us") == pytest.approx(1.1)


@pytest.mark.parametrize("batch_provider", [None, "anthropic"])
def test_cost_breakdown_uplifts_every_component(batch_provider):
    pricing = Settings().pricing
    kwargs = dict(
        fallback_per_1k=0.002,
        cached_input_tokens=20_000,
        cache_write_tokens=10_000,
        batch_provider=batch_provider,
    )
    base = cost_breakdown(MODEL, *TOKENS, pricing, **kwargs)
    us = cost_breakdown(MODEL, *TOKENS, pricing, inference_geo="us", region_pin="us", **kwargs)
    assert us.input_usd == pytest.approx(base.input_usd * 1.1)
    assert us.output_usd == pytest.approx(base.output_usd * 1.1)
    for component in (
        dict(cached_input_tokens=TOKENS[0]),
        dict(cache_write_tokens=TOKENS[0]),
    ):
        plain = cost_usd(MODEL, TOKENS[0], 0, pricing, fallback_per_1k=0.002, **component)
        lifted = cost_usd(
            MODEL, TOKENS[0], 0, pricing, fallback_per_1k=0.002, inference_geo="us", **component
        )
        assert lifted == pytest.approx(plain * 1.1)
    rows = [{"model": MODEL, "input_tokens": 1000, "output_tokens": 100}]
    multi = multi_agent_cost_breakdown(
        MODEL, *TOKENS, rows, pricing, fallback_per_1k=0.002, inference_geo="us"
    )
    assert multi.total == pytest.approx(
        cost_usd(MODEL, *TOKENS, pricing, fallback_per_1k=0.002) * 1.1
    )
    spent, _ = compute_request_usd(
        tier="L6",
        model=MODEL,
        input_tokens=TOKENS[0],
        output_tokens=TOKENS[1],
        cached_tokens=0,
        pricing=pricing,
        fallback_per_1k=0.002,
        inference_geo="us",
        batch_provider=batch_provider,
    )
    expected = cost_usd(
        MODEL, *TOKENS, pricing, fallback_per_1k=0.002, batch_provider=batch_provider
    )
    assert spent == pytest.approx(expected * 1.1, abs=1e-7)


@pytest.mark.parametrize(
    ("requested", "reported", "factor"),
    [
        ("us", "us", 1.1),
        ("us", None, 1.1),
        (None, "us", 1.1),
        ("us", "global", 1.0),
        ("global", None, 1.0),
        (None, None, 1.0),
    ],
)
@pytest.mark.asyncio
async def test_gateway_bills_us_inference_once(settings, monkeypatch, requested, reported, factor):
    upstream = _Upstream(reported=reported)
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    extra = {"inference_geo": requested} if requested else {}
    response = await _post(app, **extra)
    assert response.status_code == 200, response.text
    ctx = app.state.ctx
    base = _price(ctx)
    assert response.json()["daari_meta"]["cost_usd"] == pytest.approx(base * factor)
    snap = ctx.metrics.snapshot(include_histograms=True)
    if factor > 1.0:
        assert snap["regional_processing_applied"] == {"us": 1}
        assert snap["regional_processing_uplift_usd"]["us"] == pytest.approx(base * 0.1)
    else:
        assert snap["regional_processing_applied"] == {}


@pytest.mark.asyncio
async def test_unforwarded_us_request_is_not_uplifted(settings, monkeypatch):
    upstream = _Upstream()
    executor = _executor(upstream, base_url="https://bedrock-runtime.us-east-1.amazonaws.com")
    app = _app(settings, monkeypatch, _pool(_slot("anthropic", executor, region="us")))
    response = await _post(app, inference_geo="us")
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["cost_usd"] == pytest.approx(_price(app.state.ctx))


@pytest.mark.asyncio
async def test_stream_spend_row_carries_uplift(tmp_path, settings, monkeypatch):
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.db")
    upstream = _Upstream(reported="us")
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    response = await _post(app, inference_geo="us", stream=True)
    assert response.status_code == 200, response.text
    ctx = app.state.ctx
    (row,) = list(ctx.router.spend_ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))
    assert row["tier"] == "L6"
    assert row["cost_usd"] == pytest.approx(_price(ctx) * 1.1, abs=1e-7)
    snap = ctx.metrics.snapshot(include_histograms=True)
    assert snap["regional_processing_applied"] == {"us": 1}


@pytest.mark.parametrize("reported", ["us", None])
@pytest.mark.asyncio
async def test_frontier_stream_bill_records_geo(settings, monkeypatch, reported):
    upstream = _Upstream(reported=reported)
    executor = _executor(upstream)
    app = _app(settings, monkeypatch, executor)
    await _run(executor, _request("us"), True)
    router = app.state.ctx.router
    served, tokens = router._anthropic_stream_bill("x", fallback_model=MODEL)
    assert served.daari_meta.usage_inference_geo == reported
    parts = router._stream_usage_cost_breakdown(
        "L6", prompt_tokens=tokens[0], completion_tokens=tokens[1], served=served
    )
    assert parts.total == pytest.approx(_price(app.state.ctx) * 1.1)


@pytest.mark.parametrize("source", ["item", "config", "upstream"])
@pytest.mark.asyncio
async def test_batch_item_bills_us_inference(tmp_path, settings, monkeypatch, source):
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.db")
    if source == "config":
        settings.anthropic.inference_geo = "us"
    upstream = _Upstream(reported="us" if source == "upstream" else None)
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    ctx = app.state.ctx
    body = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
    if source == "item":
        body["inference_geo"] = "us"
    await _execute_batch_chat_body(ctx, body)
    if source != "upstream":
        assert upstream.payloads[0]["inference_geo"] == "us"
    (row,) = list(ctx.router.spend_ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))
    assert row["cost_usd"] == pytest.approx(_price(ctx) * 0.5 * 1.1, abs=1e-7)
    snap = ctx.metrics.snapshot(include_histograms=True)
    assert snap["regional_processing_applied"] == {"us": 1}


@pytest.mark.asyncio
async def test_batch_item_rejects_invalid_inference_geo(settings, monkeypatch):
    upstream = _Upstream()
    app = _app(settings, monkeypatch, FrontierPool.from_single(_executor(upstream)))
    with pytest.raises(BatchItemRejected):
        await _execute_batch_chat_body(
            app.state.ctx,
            {
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "inference_geo": "eu",
            },
        )


def test_data_residency_docs_cover_inference_geo():
    text = Path("docs/developer/guides/configuration/data-residency.md").read_text(encoding="utf-8")
    assert "inference_geo" in text
    assert "anthropic.inference_geo" in text
