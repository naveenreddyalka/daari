"""Cache-Control: no-cache / no-store request headers (#2419)."""

from __future__ import annotations

import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.cache_control import (
    apply_cache_control_headers,
    parse_cache_control,
)
from daari.gateway.cost_headers import CACHE_HEADER, _cache_state
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.router.router import OllamaExecutor, Router
from tests.conftest import NoopEmbedder


def test_parse_cache_control_directives():
    assert parse_cache_control(None) == (False, False)
    assert parse_cache_control("") == (False, False)
    assert parse_cache_control("max-age=0") == (False, False)
    assert parse_cache_control("no-cache") == (True, False)
    assert parse_cache_control("no-store") == (False, True)
    assert parse_cache_control("no-cache, no-store") == (True, True)
    assert parse_cache_control("No-Store, private") == (False, True)


def test_no_store_wins_over_no_cache_for_put():
    meta = RequestMeta()
    apply_cache_control_headers(meta, cache_control="no-cache, no-store", x_daari_no_cache=None)
    assert meta.skip_cache_read is True
    assert meta.skip_cache_put is True
    assert meta.cache_bypass == "bypass"


def test_no_cache_skips_read_allows_put():
    meta = RequestMeta()
    apply_cache_control_headers(meta, cache_control="no-cache", x_daari_no_cache=None)
    assert meta.skip_cache_read is True
    assert meta.skip_cache_put is False
    assert meta.cache_bypass == "bypass"


def test_x_daari_no_cache_full_bypass_compat():
    meta = RequestMeta()
    apply_cache_control_headers(meta, cache_control=None, x_daari_no_cache="true")
    assert meta.no_cache is True
    assert meta.skip_cache_read is True
    assert meta.skip_cache_put is True
    assert meta.cache_bypass == "bypass"


def test_cache_header_reports_bypass():
    assert _cache_state(cache_hit=False, draft=False, bypass=True) == "bypass"
    assert CACHE_HEADER == "x-daari-cache"


def _router(tmp_path, *, calls: dict) -> Router:
    cache = ExactCache(str(tmp_path / "c"), enabled=True)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        calls["n"] = calls.get("n", 0) + 1
        return InternalResponse(
            content=f"body-{calls['n']}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=10,
            ),
        )

    ollama = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b")
    ollama.execute = fake_execute  # type: ignore[method-assign]
    return Router(
        cache=cache,
        semantic_cache=SemanticCache(
            str(tmp_path / "l1"),
            NoopEmbedder(),
            enabled=False,
        ),
        ollama=ollama,
        metrics=Metrics(),
        confidence_threshold=0.0,
    )


@pytest.mark.asyncio
async def test_router_no_cache_miss_then_store(tmp_path):
    calls: dict = {}
    router = _router(tmp_path, calls=calls)
    meta = RequestMeta()
    apply_cache_control_headers(meta, cache_control="no-cache", x_daari_no_cache=None)
    request = InternalRequest(
        messages=[Message(role="user", content="cache-control-probe")],
        model="daari",
        meta=meta,
    )
    first = await router.route(request)
    assert first.daari_meta.cache_hit is False
    assert first.daari_meta.cache_bypass == "bypass"
    assert calls["n"] == 1

    second = await router.route(
        InternalRequest(
            messages=[Message(role="user", content="cache-control-probe")],
            model="daari",
            meta=RequestMeta(),
        )
    )
    assert second.daari_meta.cache_hit is True
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_router_no_store_never_stored(tmp_path):
    calls: dict = {}
    router = _router(tmp_path, calls=calls)
    meta = RequestMeta()
    apply_cache_control_headers(meta, cache_control="no-store", x_daari_no_cache=None)
    request = InternalRequest(
        messages=[Message(role="user", content="no-store-probe")],
        model="daari",
        meta=meta,
    )
    first = await router.route(request)
    assert first.daari_meta.cache_hit is False
    assert first.daari_meta.cache_bypass == "bypass"
    assert calls["n"] == 1

    second = await router.route(
        InternalRequest(
            messages=[Message(role="user", content="no-store-probe")],
            model="daari",
            meta=RequestMeta(),
        )
    )
    assert second.daari_meta.cache_hit is False
    assert calls["n"] == 2
