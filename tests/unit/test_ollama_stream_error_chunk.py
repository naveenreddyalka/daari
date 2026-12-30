"""Ollama in-stream ``{"error": ...}`` chunks must fail the attempt (#2815)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.local_pool import LocalBackendPool, LocalBackendSlot
from daari.router.router import OllamaExecutor, OllamaRequestError, Router
from tests.conftest import NoopEmbedder

_OOM = "CUDA error: out of memory"
_PARTIAL = {"message": {"role": "assistant", "content": "PARTIAL "}, "done": False}
_ERROR = {"error": _OOM}
_OK = [
    {"message": {"role": "assistant", "content": "RECOVERED"}, "done": False},
    {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"},
]
_TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]


def _transport(by_host: dict[str, list[dict]], calls: list[str] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if calls is not None:
            calls.append(host)
        body = "".join(json.dumps(event) + "\n" for event in by_host[host])
        return httpx.Response(200, content=body.encode())

    return httpx.MockTransport(handler)


@pytest.fixture
def upstream(monkeypatch):
    """Serve NDJSON per host through the real ``OllamaExecutor.stream``."""
    by_host: dict[str, list[dict]] = {}
    calls: list[str] = []
    transport = _transport(by_host, calls)

    def client(self):
        return httpx.AsyncClient(base_url=self.base_url, transport=transport)

    monkeypatch.setattr(OllamaExecutor, "_client", client)
    return by_host, calls


@pytest.fixture
def captured_events(monkeypatch):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda event, payload: events.append((event, payload)),
    )
    return events


def _errors(events, name: str) -> list[str]:
    return [payload["error"] for event, payload in events if event == name]


def _req(tier: str = "L3", tools: list | None = None) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="explain quantum decoherence")],
        model="daari",
        tools=tools,
        meta=RequestMeta(no_frontier=True, tier_override=tier),
    )


def _executor(host: str, tier: str = "L3") -> OllamaExecutor:
    return OllamaExecutor(base_url=f"http://{host}", default_model="llama3.2:3b", tier=tier)


def _router(tmp_path, l3, l4=None, **kwargs) -> Router:
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=l3,
        ollama_l3=l3,
        ollama_l4=l4 or l3,
        ollama_l5=l4 or l3,
        metrics=Metrics(),
        **kwargs,
    )


def _slot(host: str) -> LocalBackendSlot:
    return LocalBackendSlot(
        id=host,
        base_url=f"http://{host}",
        model="llama3.2:3b",
        breaker=CircuitBreaker(failure_threshold=3, cooldown_seconds=60.0),
    )


async def _collect(agen) -> str:
    return "".join([chunk async for chunk in agen])


def _frames(body: str) -> list[dict]:
    return [
        json.loads(line[6:])
        for line in body.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _finish_reasons(body: str) -> list[str]:
    return [
        choice["finish_reason"]
        for frame in _frames(body)
        for choice in frame.get("choices") or []
        if choice.get("finish_reason")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", [[], [_PARTIAL]], ids=["first-event", "after-partial"])
async def test_executor_raises_on_error_chunk(upstream, prefix):
    by_host, _ = upstream
    by_host["a"] = [*prefix, _ERROR]
    seen = []
    with pytest.raises(OllamaRequestError, match=_OOM):
        async for event in _executor("a").stream(_req()):
            seen.append(event)
    assert seen == prefix


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [None, "", "  "])
async def test_executor_ignores_empty_error_field(upstream, empty):
    by_host, _ = upstream
    by_host["a"] = [{**_OK[0], "error": empty}, _OK[1]]
    seen = [event async for event in _executor("a").stream(_req())]
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_error_before_output_fails_over_to_next_host(tmp_path, upstream, captured_events):
    by_host, calls = upstream
    by_host.update({"a": [_ERROR], "b": _OK})
    a, b = _slot("a"), _slot("b")
    router = _router(tmp_path, _executor("a"), local_pool=LocalBackendPool(slots=[a, b]))
    body = await _collect(router.stream_openai_chunks(_req()))
    assert calls == ["a", "b"]
    assert "RECOVERED" in body
    assert a.breaker.failures == 1 and a.requests == 0
    assert b.breaker.failures == 0 and b.requests == 1
    assert any(_OOM in err for err in _errors(captured_events, "stream_attempt_failed"))


@pytest.mark.asyncio
async def test_error_before_output_falls_back_to_next_tier(tmp_path, upstream, captured_events):
    by_host, calls = upstream
    by_host.update({"l4": [_ERROR], "l3": _OK})
    router = _router(tmp_path, _executor("l3"), _executor("l4", "L4"))
    body = await _collect(router.stream_openai_chunks(_req("L4")))
    assert calls == ["l4", "l3"]
    assert "RECOVERED" in body
    assert any(_OOM in err for err in _errors(captured_events, "stream_attempt_failed"))
    assert "stream_empty_retry" not in [name for name, _ in captured_events]


@pytest.mark.asyncio
@pytest.mark.parametrize("pooled", [False, True])
async def test_error_before_output_on_last_tier_is_an_error(tmp_path, upstream, pooled):
    by_host, _ = upstream
    by_host["a"] = [_ERROR]
    slot = _slot("a")
    kwargs = {"local_pool": LocalBackendPool(slots=[slot])} if pooled else {}
    router = _router(tmp_path, _executor("a"), **kwargs)
    body = await _collect(router.stream_openai_chunks(_req()))
    errors = [frame["error"] for frame in _frames(body) if "error" in frame]
    assert errors and _OOM in errors[-1]
    assert errors[-1].startswith("stream failed:")
    assert "stop" not in _finish_reasons(body)
    if pooled:
        assert slot.breaker.failures == 1 and slot.requests == 0


@pytest.mark.asyncio
async def test_error_after_partial_surfaces_in_incomplete_path(
    tmp_path, upstream, captured_events
):
    by_host, _ = upstream
    by_host["a"] = [_PARTIAL, _ERROR]
    router = _router(tmp_path, _executor("a"))
    body = await _collect(router.stream_openai_chunks(_req()))
    assert "PARTIAL " in body
    errors = [frame["error"] for frame in _frames(body) if "error" in frame]
    assert errors[-1]["type"] == "stream_incomplete"
    assert _OOM in errors[-1]["message"]
    for name in ("stream_attempt_failed", "stream_incomplete"):
        logged = _errors(captured_events, name)
        assert logged and _OOM in logged[0]
        assert "finish_reason" not in logged[0]


@pytest.mark.asyncio
async def test_error_after_partial_surfaces_in_continue_path(
    tmp_path, upstream, captured_events
):
    by_host, _ = upstream
    by_host.update({"l4": [_PARTIAL, _ERROR], "l3": _OK})
    router = _router(
        tmp_path, _executor("l3"), _executor("l4", "L4"), stream_fallback_continue=True
    )
    body = await _collect(router.stream_openai_chunks(_req("L4")))
    assert "PARTIAL " in body and "RECOVERED" in body
    logged = _errors(captured_events, "stream_fallback_continue")
    assert logged and _OOM in logged[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", [None, _TOOLS], ids=["chat", "agent"])
async def test_anthropic_error_before_output_raises(tmp_path, upstream, captured_events, tools):
    by_host, _ = upstream
    by_host["a"] = [_ERROR]
    slot = _slot("a")
    router = _router(tmp_path, _executor("a"), local_pool=LocalBackendPool(slots=[slot]))
    with pytest.raises(OllamaRequestError, match=_OOM):
        await _collect(router.stream_anthropic_events(_req(tools=tools)))
    assert slot.breaker.failures == 1 and slot.requests == 0
    assert any(_OOM in err for err in _errors(captured_events, "anthropic_stream_attempt_failed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", [None, _TOOLS], ids=["chat", "agent"])
async def test_anthropic_error_after_partial_is_incomplete(
    tmp_path, upstream, captured_events, tools
):
    by_host, _ = upstream
    by_host["a"] = [_PARTIAL, _ERROR]
    router = _router(tmp_path, _executor("a"))
    body = await _collect(router.stream_anthropic_events(_req(tools=tools)))
    errors = [frame["error"] for frame in _frames(body) if frame.get("type") == "error"]
    assert errors and errors[-1]["type"] == "stream_incomplete"
    assert _OOM in errors[-1]["message"]
    logged = _errors(captured_events, "stream_incomplete")
    assert logged and _OOM in logged[0]
