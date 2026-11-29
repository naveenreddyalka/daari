"""Opt-in mid-stream fallback continuation after upstream death (#2003)."""

from __future__ import annotations

import json

import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.internal import (
    DaariMeta,
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.observability.metrics import Metrics
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.router import OllamaExecutor, Router
from tests.conftest import NoopEmbedder


_DEMO_TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]


def _req(
    text: str = "explain quantum decoherence",
    *,
    no_frontier: bool = False,
    tier: str = "L4",
    tools: list | None = None,
) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content=text)],
        model="daari",
        tools=tools,
        meta=RequestMeta(no_frontier=no_frontier, tier_override=tier),
    )


class _DyingL4(OllamaExecutor):
    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="partial",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L4", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        yield {"message": {"content": "PARTIAL "}}
        raise RuntimeError("L4 died mid-stream")


class _DyingL4AfterToolCalls(OllamaExecutor):
    """Emits a tool_calls delta then dies — LiteLLM #51683 / daari #2303 class."""

    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L4", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        yield {
            "message": {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "read_file", "arguments": {"path": "a.py"}}}
                ],
            }
        }
        raise RuntimeError("L4 died after tool_calls")


class _HealthyL3(OllamaExecutor):
    def __init__(self) -> None:
        super().__init__(base_url="http://l3", default_model="llama3.2:3b")
        self.seen_messages: list[list[Message]] = []
        self.stream_calls = 0

    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="ok",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        self.stream_calls += 1
        self.seen_messages.append(list(request.messages))
        yield {"message": {"content": "CONTINUED"}}
        yield {"done": True}


class _DyingL3(OllamaExecutor):
    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="x",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        yield {"message": {"content": "only "}}
        raise RuntimeError("L3 died mid-stream")


class _FrontierContinue:
    def __init__(self) -> None:
        self.stream_calls = 0
        self.breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)

    async def execute(self, request, escalated_from=None, local_confidence=None):
        raise AssertionError("buffered escalate must not run")

    async def stream(self, request, escalated_from=None, local_confidence=None):
        self.stream_calls += 1
        yield "L6-CONTINUE"


def _router(tmp_path, *, l4, l3, stream_fallback_continue: bool = False, **kwargs) -> Router:
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=l3,
        ollama_l3=l3,
        ollama_l4=l4,
        ollama_l5=l4,
        metrics=Metrics(),
        stream_fallback_continue=stream_fallback_continue,
        **kwargs,
    )


async def _collect(agen) -> str:
    return "".join([chunk async for chunk in agen])


def _openai_text(body: str) -> str:
    out = []
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            continue
        for choice in payload.get("choices", []):
            out.append(choice.get("delta", {}).get("content") or "")
    return "".join(out)


def _openai_errors(body: str) -> list[dict]:
    out = []
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            out.append(payload)
    return out


def _chunk_ids(body: str) -> set[str]:
    ids: set[str] = set()
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if isinstance(payload, dict) and payload.get("id"):
            ids.add(payload["id"])
    return ids


@pytest.fixture
def captured_events(monkeypatch):
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict) -> None:
        events.append((event, payload))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)
    return events


@pytest.mark.asyncio
async def test_stream_fallback_continue_replays_partial_on_next_tier(
    tmp_path, captured_events
):
    l4 = _DyingL4(base_url="http://l4", default_model="qwen2.5:14b")
    l3 = _HealthyL3()
    router = _router(tmp_path, l4=l4, l3=l3, stream_fallback_continue=True)
    body = await _collect(router.stream_openai_chunks(_req()))
    text = _openai_text(body)
    assert "PARTIAL " in text
    assert "CONTINUED" in text
    assert not _openai_errors(body)
    assert len(_chunk_ids(body)) == 1
    assert l3.seen_messages, "fallback hop must see rewritten transcript"
    assert any(
        m.role == "assistant" and "PARTIAL" in (m.content or "") for m in l3.seen_messages[0]
    )
    assert router.metrics.stream_fallback_continue >= 1
    assert "stream_fallback_continue" in [name for name, _ in captured_events]


@pytest.mark.asyncio
async def test_stream_fallback_continue_off_keeps_incomplete_on_last_tier(
    tmp_path, captured_events
):
    dying = _DyingL3(base_url="http://l3", default_model="llama3.2:3b")
    router = _router(tmp_path, l4=dying, l3=dying, stream_fallback_continue=False)
    body = await _collect(router.stream_openai_chunks(_req(tier="L3")))
    assert "only " in _openai_text(body)
    errors = _openai_errors(body)
    assert errors and errors[-1]["error"]["type"] == "stream_incomplete"
    assert router.metrics.stream_fallback_continue == 0


@pytest.mark.asyncio
async def test_stream_fallback_continue_respects_no_frontier(tmp_path, captured_events):
    dying = _DyingL3(base_url="http://l3", default_model="llama3.2:3b")
    frontier = _FrontierContinue()
    router = _router(
        tmp_path,
        l4=dying,
        l3=dying,
        stream_fallback_continue=True,
        frontier=frontier,
        frontier_enabled=True,
    )
    body = await _collect(router.stream_openai_chunks(_req("say hello", no_frontier=True, tier="L3")))
    assert frontier.stream_calls == 0
    errors = _openai_errors(body)
    assert errors and errors[-1]["error"]["type"] == "stream_incomplete"
    assert "L6-CONTINUE" not in _openai_text(body)


@pytest.mark.asyncio
async def test_stream_fallback_continue_refuses_after_tool_calls(
    tmp_path, captured_events
):
    """#2303 / LiteLLM #51683: never midstream-continue after tool_calls were delivered."""
    l4 = _DyingL4AfterToolCalls(base_url="http://l4", default_model="qwen2.5:14b")
    l3 = _HealthyL3()
    router = _router(tmp_path, l4=l4, l3=l3, stream_fallback_continue=True)
    body = await _collect(router.stream_openai_chunks(_req(tools=_DEMO_TOOLS)))
    assert l3.stream_calls == 0, "must not start a second-tier hop after tool_calls"
    assert router.metrics.stream_fallback_continue == 0
    assert "stream_fallback_continue" not in [name for name, _ in captured_events]
    errors = _openai_errors(body)
    assert errors and errors[-1]["error"]["type"] == "stream_incomplete"
    # Pending tool_calls chunk flushed at most once before the incomplete frame.
    tool_deltas = 0
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        for choice in payload.get("choices", []):
            if choice.get("delta", {}).get("tool_calls"):
                tool_deltas += 1
    assert tool_deltas == 1


@pytest.mark.asyncio
async def test_mid_die_continue_on_partial_once_then_continuation(
    tmp_path, captured_events
):
    """#2387 / litellm#52461: continue ON flushes partial once, never replays."""
    l4 = _DyingL4(base_url="http://l4", default_model="qwen2.5:14b")
    l3 = _HealthyL3()
    router = _router(tmp_path, l4=l4, l3=l3, stream_fallback_continue=True)
    body = await _collect(router.stream_openai_chunks(_req()))
    text = _openai_text(body)
    assert text.count("PARTIAL ") == 1
    assert text.count("CONTINUED") == 1
    assert text.index("PARTIAL ") < text.index("CONTINUED")
    assert l3.stream_calls == 1
    assert len(_chunk_ids(body)) == 1
    assert not _openai_errors(body)
    assert router.metrics.stream_fallback_continue >= 1


@pytest.mark.asyncio
async def test_mid_die_continue_off_discards_buffer_no_dup(tmp_path, captured_events):
    """#2387: continue OFF discards dying buffer; later tier starts fresh (no dup)."""
    l4 = _DyingL4(base_url="http://l4", default_model="qwen2.5:14b")
    l3 = _HealthyL3()
    router = _router(tmp_path, l4=l4, l3=l3, stream_fallback_continue=False)
    body = await _collect(router.stream_openai_chunks(_req()))
    text = _openai_text(body)
    assert "PARTIAL " not in text
    assert text.count("CONTINUED") == 1
    assert l3.stream_calls == 1
    assert l3.seen_messages and all(
        m.role != "assistant" or "PARTIAL" not in (m.content or "")
        for m in l3.seen_messages[0]
    )
    assert router.metrics.stream_fallback_continue == 0
    assert not _openai_errors(body)


class _DyingFrontierContinue:
    def __init__(self) -> None:
        self.stream_calls = 0
        self.breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)

    async def execute(self, request, escalated_from=None, local_confidence=None):
        raise AssertionError("buffered escalate must not run")

    async def stream(self, request, escalated_from=None, local_confidence=None):
        self.stream_calls += 1
        yield "L6-PARTIAL "
        raise RuntimeError("L6 continue died")


@pytest.mark.asyncio
async def test_midstream_continue_l6_hop_fail_closed_no_retry(
    tmp_path, captured_events
):
    """#2387 / litellm#52616: dying L6 continue hop fails closed — no retry/dup."""
    dying = _DyingL3(base_url="http://l3", default_model="llama3.2:3b")
    frontier = _DyingFrontierContinue()
    router = _router(
        tmp_path,
        l4=dying,
        l3=dying,
        stream_fallback_continue=True,
        frontier=frontier,
        frontier_enabled=True,
    )
    body = await _collect(
        router.stream_openai_chunks(_req("say hello", tier="L3"))
    )
    text = _openai_text(body)
    assert frontier.stream_calls == 1
    assert text.count("L6-PARTIAL ") == 1
    assert text.count("only ") == 1
    errors = _openai_errors(body)
    assert errors and errors[-1]["error"]["type"] == "stream_incomplete"
    assert any(
        name == "stream_incomplete" and payload.get("midstream_continue") is True
        for name, payload in captured_events
    )
