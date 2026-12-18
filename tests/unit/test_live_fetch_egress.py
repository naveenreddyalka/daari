"""SSRF / egress guards on the Lt live-fetch tier (#2676)."""

from __future__ import annotations

import httpx
import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.router.router import OllamaExecutor, Router
from daari.security.egress_url import EgressUrlBlocked
from tests.conftest import NoopEmbedder


def _router(tmp_path, **kwargs) -> Router:
    executor = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b", tier="L3")
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=executor,
        metrics=Metrics(),
        frontier=None,
        frontier_enabled=False,
        **kwargs,
    )


def _req(url: str) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content=f"fetch {url}")],
        model="daari",
        meta=RequestMeta(),
    )


def _public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def _private_resolver(host: str) -> list[str]:
    return ["10.0.0.5"]


@pytest.mark.asyncio
async def test_private_ip_literal_blocked_without_network(tmp_path, monkeypatch):
    router = _router(tmp_path)
    router.live_fetch_egress_resolver = _public_resolver
    called = {"n": 0}

    async def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("network must not run for blocked URL")

    monkeypatch.setattr(httpx.AsyncClient, "get", boom)
    out = await router._run_live_fetch(_req("http://10.0.0.1/secret"), "http://10.0.0.1/secret", 0.0)
    assert out.daari_meta.tier == "Lt-fetch"
    assert out.daari_meta.warning == "egress_blocked"
    assert "blocked" in out.content.lower() or "refused" in out.content.lower()
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_metadata_imds_blocked_without_network(tmp_path, monkeypatch):
    router = _router(tmp_path)
    called = {"n": 0}

    async def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("IMDS must not be fetched")

    monkeypatch.setattr(httpx.AsyncClient, "get", boom)
    url = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
    out = await router._run_live_fetch(_req(url), url, 0.0)
    assert out.daari_meta.warning == "egress_blocked"
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_public_hostname_resolving_private_blocked(tmp_path, monkeypatch):
    router = _router(tmp_path)
    router.live_fetch_egress_resolver = _private_resolver
    called = {"n": 0}

    async def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("DNS-rebinding private target must not be fetched")

    monkeypatch.setattr(httpx.AsyncClient, "get", boom)
    out = await router._run_live_fetch(
        _req("https://evil.example/page"), "https://evil.example/page", 0.0
    )
    assert out.daari_meta.warning == "egress_blocked"
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_redirect_public_to_private_blocked(tmp_path):
    hops: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(str(request.url))
        if request.url.host == "public.example":
            return httpx.Response(
                302, headers={"location": "http://10.0.0.9/internal"}
            )
        return httpx.Response(200, text="should-not-reach")

    router = _router(tmp_path)
    router.live_fetch_egress_resolver = _public_resolver
    router.live_fetch_transport = httpx.MockTransport(handler)
    out = await router._run_live_fetch(
        _req("https://public.example/start"), "https://public.example/start", 0.0
    )
    assert out.daari_meta.warning == "egress_blocked"
    assert hops == ["https://public.example/start"]
    assert "10.0.0.9" not in "".join(hops)


@pytest.mark.asyncio
async def test_ordinary_public_url_fetched_and_summarized(tmp_path, monkeypatch):
    hops: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(str(request.url))
        return httpx.Response(200, text="Hello from the public page about widgets.")

    router = _router(tmp_path)
    router.live_fetch_egress_resolver = _public_resolver
    router.live_fetch_transport = httpx.MockTransport(handler)

    async def fake_l3(_tier, request):
        from daari.gateway.internal import DaariMeta, InternalResponse

        return InternalResponse(
            content="- widget summary",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama"),
        )

    monkeypatch.setattr(router, "_run_model_tier", fake_l3)
    out = await router._run_live_fetch(
        _req("https://example.com/widgets"), "https://example.com/widgets", 0.0
    )
    assert out.daari_meta.tier == "Lt-fetch"
    assert out.daari_meta.warning is None
    assert "widget summary" in out.content
    assert hops == ["https://example.com/widgets"]


@pytest.mark.asyncio
async def test_allowlisted_private_host_passes(tmp_path, monkeypatch):
    hops: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(str(request.url))
        return httpx.Response(200, text="internal lab page content here")

    router = _router(tmp_path)
    router.live_fetch_trusted_custom_hosts = ("lab.internal",)
    router.live_fetch_transport = httpx.MockTransport(handler)

    async def fake_l3(_tier, request):
        from daari.gateway.internal import DaariMeta, InternalResponse

        return InternalResponse(
            content="- lab page",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama"),
        )

    monkeypatch.setattr(router, "_run_model_tier", fake_l3)
    out = await router._run_live_fetch(
        _req("http://lab.internal/doc"), "http://lab.internal/doc", 0.0
    )
    assert out.daari_meta.warning is None
    assert hops == ["http://lab.internal/doc"]
    assert "lab page" in out.content


def test_match_live_fetch_url_still_extracts():
    assert Router._match_live_fetch_url("please fetch https://example.com/a") == (
        "https://example.com/a"
    )
    assert Router._match_live_fetch_url("hello world") is None


def test_validate_still_blocks_metadata_for_sanity():
    with pytest.raises(EgressUrlBlocked):
        from daari.security.egress_url import validate_egress_url

        validate_egress_url("http://169.254.169.254/")
