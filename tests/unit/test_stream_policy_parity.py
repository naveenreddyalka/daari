"""Streaming must enforce the same policy and tier ladder as route() (#154, #155).

Boundaries, guardrails, and frontier escalation all lived in `route()` only,
so every IDE client — which streams by default — bypassed them.
"""

from __future__ import annotations

import json

import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.config.settings import BoundariesSettings
from daari.gateway.boundaries import BoundaryEngine
from daari.gateway.guardrails import GuardrailEngine, GuardrailRule
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.observability.metrics import Metrics
from daari.router.router import OllamaExecutor, Router
from tests.conftest import NoopEmbedder

LOCAL_TEXT = "a local answer that is long enough to look confident to the scorer"


def _request(text: str, **meta) -> InternalRequest:
    request = InternalRequest(messages=[Message(role="user", content=text)], model="daari")
    for key, value in meta.items():
        setattr(request.meta, key, value)
    return request


def _boundaries(mode: str = "block") -> BoundariesSettings:
    return BoundariesSettings(
        enabled=True,
        mode=mode,
        product_name="CK Assist",
        product_description="Credit scores, cards, loans, and account help only.",
        allow_topics=["credit score", "credit card", "loan"],
        deny_topics=["python", "wedding", "weather"],
        examples_in=["Why did my score drop?"],
        examples_out=["Write a Python scraper"],
        refuse_message="I only help with credit and account questions.",
        clear_out_threshold=0.7,
        clear_in_threshold=0.7,
    )


class _Executor(OllamaExecutor):
    """Ollama stand-in counting calls and returning canned text."""

    def __init__(self, text: str = LOCAL_TEXT) -> None:
        super().__init__(base_url="http://test", default_model="llama3.2:3b")
        self.text = text
        self.calls = 0
        self.stream_calls = 0

    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        self.calls += 1
        return InternalResponse(
            content=self.text,
            model=self.default_model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        self.stream_calls += 1
        for part in (self.text[: len(self.text) // 2], self.text[len(self.text) // 2 :]):
            yield {"message": {"content": part}}
        yield {"message": {"content": ""}, "done": True}


def _router(tmp_path, executor, **kwargs) -> Router:
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=kwargs.pop("l0_enabled", False)),
        semantic_cache=SemanticCache(
            str(tmp_path / "l1"), NoopEmbedder(), enabled=kwargs.pop("l1_enabled", False)
        ),
        ollama=executor,
        ollama_l3=executor,
        ollama_l4=executor,
        ollama_l5=executor,
        metrics=Metrics(),
        **kwargs,
    )


async def _collect(agen) -> str:
    return "".join([chunk async for chunk in agen])


def _openai_text(body: str) -> str:
    text = []
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        for choice in payload.get("choices", []):
            text.append(choice.get("delta", {}).get("content") or "")
    return "".join(text)


def _anthropic_text(body: str) -> str:
    text = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = json.loads(line[len("data: ") :])
        if payload.get("type") == "content_block_delta":
            text.append(payload.get("delta", {}).get("text") or "")
    return "".join(text)


# --- boundaries -------------------------------------------------------------


@pytest.mark.asyncio
async def test_openai_stream_blocks_out_of_scope_prompt(tmp_path):
    executor = _Executor()
    router = _router(
        tmp_path, executor, boundaries=BoundaryEngine.from_settings(_boundaries("block"))
    )
    body = await _collect(
        router.stream_openai_chunks(_request("Write a Python scraper for weather data"))
    )
    assert executor.stream_calls == 0, "model must not run for a blocked prompt"
    assert "I only help with credit and account questions." in _openai_text(body)
    assert body.rstrip().endswith("data: [DONE]")


@pytest.mark.asyncio
async def test_anthropic_stream_blocks_out_of_scope_prompt(tmp_path):
    executor = _Executor()
    router = _router(
        tmp_path, executor, boundaries=BoundaryEngine.from_settings(_boundaries("block"))
    )
    body = await _collect(
        router.stream_anthropic_events(_request("Write a Python scraper for weather data"))
    )
    assert executor.stream_calls == 0
    assert "I only help with credit and account questions." in _anthropic_text(body)
    assert "message_stop" in body


@pytest.mark.asyncio
async def test_stream_warn_mode_continues_to_model(tmp_path):
    executor = _Executor()
    router = _router(
        tmp_path, executor, boundaries=BoundaryEngine.from_settings(_boundaries("warn"))
    )
    body = await _collect(
        router.stream_openai_chunks(_request("Write a Python scraper for weather data"))
    )
    assert executor.stream_calls == 1, "warn mode annotates but does not refuse"
    assert LOCAL_TEXT in _openai_text(body)


@pytest.mark.asyncio
async def test_stream_allows_in_scope_prompt(tmp_path):
    executor = _Executor()
    router = _router(
        tmp_path, executor, boundaries=BoundaryEngine.from_settings(_boundaries("block"))
    )
    body = await _collect(router.stream_openai_chunks(_request("Why did my credit score drop?")))
    assert executor.stream_calls == 1
    assert LOCAL_TEXT in _openai_text(body)


# --- guardrails -------------------------------------------------------------


def _guardrails() -> GuardrailEngine:
    return GuardrailEngine(
        enabled=True,
        input_rules=[
            GuardrailRule(
                name="deny-topic", kind="deny", pattern=r"forbidden-topic", action="block"
            )
        ],
        output_rules=[GuardrailRule(name="secrets", kind="secret", action="redact")],
        block_message="Blocked by policy.",
    )


@pytest.mark.asyncio
async def test_stream_input_guardrail_blocks_before_model(tmp_path):
    executor = _Executor()
    router = _router(tmp_path, executor, guardrails=_guardrails())
    body = await _collect(router.stream_openai_chunks(_request("tell me about forbidden-topic")))
    assert executor.stream_calls == 0
    assert "Blocked by policy." in _openai_text(body)


LEAKED_SECRET = "AKIAIOSFODNN7EXAMPLE"


@pytest.mark.asyncio
async def test_stream_output_guardrail_redacts_and_skips_cache(tmp_path):
    executor = _Executor(text=f"the access key is {LEAKED_SECRET} keep it safe")
    cache = ExactCache(str(tmp_path / "l0"), enabled=True)
    router = Router(
        cache=cache,
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=executor,
        ollama_l3=executor,
        ollama_l4=executor,
        ollama_l5=executor,
        metrics=Metrics(),
        guardrails=_guardrails(),
    )
    request = _request("give me the key")
    text = _openai_text(await _collect(router.stream_openai_chunks(request)))
    assert LEAKED_SECRET not in text, "secret must not reach the client"
    cached = cache.get(request)
    if cached is not None:
        assert LEAKED_SECRET not in cached.content, "secret must not be cached"


@pytest.mark.asyncio
async def test_stream_incremental_redacts_split_secret_and_skips_cache(tmp_path):
    """Holdback scanner catches an AWS key split across two stream deltas (#375)."""
    executor = _Executor(text=f"the access key is {LEAKED_SECRET} keep it safe")
    cache = ExactCache(str(tmp_path / "l0"), enabled=True)
    engine = _guardrails()
    engine.stream_mode = "incremental"
    engine.stream_holdback_chars = 256
    router = Router(
        cache=cache,
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=executor,
        ollama_l3=executor,
        ollama_l4=executor,
        ollama_l5=executor,
        metrics=Metrics(),
        guardrails=engine,
    )
    request = _request("give me the key")
    body = await _collect(router.stream_openai_chunks(request))
    text = _openai_text(body)
    assert LEAKED_SECRET not in text
    assert "<aws_key>" in text
    assert body.rstrip().endswith("data: [DONE]")
    cached = cache.get(request)
    if cached is not None:
        assert LEAKED_SECRET not in cached.content


@pytest.mark.asyncio
async def test_stream_incremental_block_terminates_cleanly(tmp_path):
    engine = GuardrailEngine(
        enabled=True,
        output_rules=[
            GuardrailRule(name="deny-leak", kind="deny", pattern=r"TOPSECRET", action="block")
        ],
        block_message="Blocked by policy.",
        stream_mode="incremental",
        stream_holdback_chars=8,
    )
    executor = _Executor(text="safe prefix TOPSECRET trailing")
    router = _router(tmp_path, executor, guardrails=engine)
    body = await _collect(router.stream_openai_chunks(_request("leak please")))
    text = _openai_text(body)
    assert "TOPSECRET" not in text
    assert "Blocked by policy." in text
    assert body.rstrip().endswith("data: [DONE]")


@pytest.mark.asyncio
async def test_anthropic_stream_incremental_redacts(tmp_path):
    engine = _guardrails()
    engine.stream_mode = "incremental"
    executor = _Executor(text=f"the access key is {LEAKED_SECRET} keep it safe")
    router = _router(tmp_path, executor, guardrails=engine)
    body = await _collect(router.stream_anthropic_events(_request("give me the key")))
    assert LEAKED_SECRET not in _anthropic_text(body)
    assert "<aws_key>" in _anthropic_text(body)
    assert "message_stop" in body


def _tool_request(secret: str) -> InternalRequest:
    return InternalRequest(
        messages=[
            Message(role="user", content="use the tool"),
            Message(
                role="assistant",
                content=None,
                tool_calls=[{"id": "c1", "function": {"name": "read", "arguments": "{}"}}],
            ),
            Message(role="tool", content=f"secret={secret}", tool_call_id="c1"),
        ],
        model="daari",
        tools=[{"type": "function", "function": {"name": "read"}}],
    )


@pytest.mark.asyncio
async def test_stream_scan_tool_results_redacts_before_model(tmp_path):
    engine = GuardrailEngine(
        enabled=True,
        scan_tool_results=True,
        output_rules=[GuardrailRule(name="secrets", kind="secret", action="redact")],
    )
    seen: list[str] = []

    class _Capturing(_Executor):
        async def stream(self, request, **kwargs):  # type: ignore[override]
            tool = next(m.content or "" for m in request.messages if m.role == "tool")
            seen.append(tool)
            async for chunk in super().stream(request, **kwargs):
                yield chunk

    executor = _Capturing(text="ok")
    router = _router(tmp_path, executor, guardrails=engine)
    body = await _collect(router.stream_openai_chunks(_tool_request(LEAKED_SECRET)))
    assert executor.stream_calls == 1
    assert seen and LEAKED_SECRET not in seen[0]
    assert "<aws_key>" in seen[0]
    assert "ok" in _openai_text(body)


@pytest.mark.asyncio
async def test_stream_scan_tool_results_block_skips_model(tmp_path):
    engine = GuardrailEngine(
        enabled=True,
        scan_tool_results=True,
        output_rules=[GuardrailRule(name="secrets", kind="secret", action="block")],
        block_message="Blocked by policy.",
    )
    executor = _Executor()
    router = _router(tmp_path, executor, guardrails=engine)
    body = await _collect(router.stream_openai_chunks(_tool_request(LEAKED_SECRET)))
    assert executor.stream_calls == 0
    assert "Blocked by policy." in _openai_text(body)
    assert body.rstrip().endswith("data: [DONE]")


# --- frontier escalation ----------------------------------------------------


class _Frontier:
    def __init__(self) -> None:
        self.api_key = "sk-test"
        self.calls = 0

    async def execute(self, request, escalated_from=None, local_confidence=None):
        self.calls += 1
        return InternalResponse(
            content="FRONTIER ANSWER",
            model="gpt-4o",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                escalated_from=escalated_from,
            ),
        )


@pytest.mark.asyncio
async def test_stream_escalates_to_frontier_on_low_confidence(tmp_path):
    executor = _Executor(text="idk")  # short answer scores below threshold
    frontier = _Frontier()
    router = _router(
        tmp_path,
        executor,
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.99,
    )
    body = await _collect(router.stream_openai_chunks(_request("explain quantum decoherence")))
    assert frontier.calls == 1, "streaming must be able to reach L6"
    assert "FRONTIER ANSWER" in _openai_text(body)


@pytest.mark.asyncio
async def test_stream_respects_no_frontier_flag(tmp_path):
    executor = _Executor(text="idk")
    frontier = _Frontier()
    router = _router(
        tmp_path,
        executor,
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.99,
    )
    body = await _collect(
        router.stream_openai_chunks(_request("explain quantum decoherence", no_frontier=True))
    )
    assert frontier.calls == 0
    assert "idk" in _openai_text(body)


@pytest.mark.asyncio
async def test_anthropic_stream_escalates_to_frontier(tmp_path):
    executor = _Executor(text="idk")
    frontier = _Frontier()
    router = _router(
        tmp_path,
        executor,
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.99,
    )
    body = await _collect(router.stream_anthropic_events(_request("explain quantum decoherence")))
    assert frontier.calls == 1
    assert "FRONTIER ANSWER" in _anthropic_text(body)
    assert _last_event(body) == "message_stop", "escalated stream must terminate cleanly"


def _last_event(body: str) -> str:
    events = [line[len("event: ") :] for line in body.splitlines() if line.startswith("event: ")]
    return events[-1] if events else ""


@pytest.mark.asyncio
async def test_anthropic_stream_output_guardrail_redacts(tmp_path):
    executor = _Executor(text=f"the access key is {LEAKED_SECRET} keep it safe")
    router = _router(tmp_path, executor, guardrails=_guardrails())
    body = await _collect(router.stream_anthropic_events(_request("give me the key")))
    assert LEAKED_SECRET not in _anthropic_text(body)
    assert "message_stop" in body


@pytest.mark.asyncio
async def test_stream_does_not_escalate_when_confident(tmp_path):
    executor = _Executor()
    frontier = _Frontier()
    router = _router(
        tmp_path,
        executor,
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.1,
    )
    body = await _collect(router.stream_openai_chunks(_request("explain quantum decoherence")))
    assert frontier.calls == 0
    assert LOCAL_TEXT in _openai_text(body)


# --- output guardrails on every stream exit (#2821) --------------------------

LEAKY = f"the access key is {LEAKED_SECRET} keep it safe and sound for later"
REDACTED = LEAKY.replace(LEAKED_SECRET, "<aws_key>")
MODES = ["buffered", "incremental"]
BOTH = ["openai", "anthropic"]
EXITS = [
    (surface, exit_)
    for surface in BOTH
    for exit_ in ("l0", "org_l0", "deterministic", "pool_fallback")
] + [("openai", exit_) for exit_ in ("l1", "singleflight", "web_search", "multi_agent")]
EXIT_IDS = [f"{surface}-{exit_}" for surface, exit_ in EXITS]


def _output_engine(action="redact", mode="buffered", **rule) -> GuardrailEngine:
    return GuardrailEngine(
        enabled=True,
        output_rules=[GuardrailRule(name="secrets", kind="secret", action=action, **rule)],
        block_message="Blocked by policy.",
        stream_mode=mode,
    )


def _answer(text=LEAKY, tier="L3") -> InternalResponse:
    return InternalResponse(
        content=text,
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier=tier, executor="ollama", provider_id="ollama"),
    )


class _LeakyFrontier(_Frontier):
    def __init__(self, text=LEAKY) -> None:
        super().__init__()
        self.text = text
        self.stream_calls = 0

    async def execute(self, request, escalated_from=None, local_confidence=None):
        self.calls += 1
        return _answer(self.text, "L6")

    async def stream(self, request, escalated_from=None, local_confidence=None):
        self.stream_calls += 1
        yield self.text


class _OrgCache:
    def __init__(self, hit) -> None:
        self.hit = hit

    async def get_l0(self, request):
        return self.hit

    def __getattr__(self, name):
        async def noop(*args, **kwargs):
            return None

        return noop


class _Dying(_Executor):
    async def stream(self, request, **kwargs):  # type: ignore[override]
        self.stream_calls += 1
        yield {"message": {"content": self.text}}
        raise RuntimeError("died mid-stream")


async def _stream(router, surface, request):
    from daari.gateway.cost_headers import StreamOutcome

    outcome = StreamOutcome()
    if surface == "openai":
        body = await _collect(router.stream_openai_chunks(request, outcome=outcome))
        assert body.rstrip().endswith("data: [DONE]")
        return _openai_text(body), body, outcome
    body = await _collect(router.stream_anthropic_events(request, outcome=outcome))
    assert _last_event(body) == "message_stop"
    return _anthropic_text(body), body, outcome


def _arm_exit(tmp_path, monkeypatch, exit_, **kwargs):
    """Router wired so `request` leaves through `exit_` carrying LEAKY."""
    from daari.router.local_pool import LocalBackendPool, LocalBackendSlot

    executor = _Executor()
    stored = _answer()
    request = _request("explain quantum decoherence")
    if exit_ == "deterministic":
        request = _request("fetch https://example.com/page")
    if exit_ in ("pool_fallback", "web_search", "multi_agent"):
        stored = _answer(tier="L6")
        frontier = _LeakyFrontier()

        async def execute(req, escalated_from=None, local_confidence=None):
            frontier.calls += 1
            return stored

        frontier.execute = execute
        kwargs.update(frontier=frontier, frontier_enabled=True)
    if exit_ == "pool_fallback":
        slot = LocalBackendSlot(id="a", base_url="http://a", model="m", healthy=False)
        kwargs.update(local_pool=LocalBackendPool(slots=[slot]), local_pool_frontier_fallback=True)
    if exit_ == "org_l0":
        kwargs["org_cache_client"] = _OrgCache(stored)
    router = _router(tmp_path, executor, l0_enabled=True, **kwargs)
    if exit_ == "l0":
        router.cache.put(request, stored)
        monkeypatch.setattr(router.cache, "get", lambda *a, **k: stored)
    elif exit_ == "l1":

        async def nearest(*a, **k):
            return stored, 1.0, "explain quantum decoherence"

        monkeypatch.setattr(router.semantic_cache, "nearest_with_source", nearest)
    elif exit_ == "singleflight":
        import asyncio

        fut = asyncio.get_running_loop().create_future()
        fut.set_result(stored)
        monkeypatch.setattr(router._l0_singleflight, "begin", lambda key: (fut, False))
    elif exit_ == "deterministic":

        async def fetch(*a, **k):
            return stored

        monkeypatch.setattr(router, "_run_live_fetch", fetch)
    elif exit_ == "web_search":
        request.sampling.web_search_options = {"search_context_size": "low"}
    elif exit_ == "multi_agent":
        request.sampling.multi_agent = {"enabled": True}
    return router, request, stored, executor


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("surface", "exit_"), EXITS, ids=EXIT_IDS)
async def test_stream_exit_redacts(tmp_path, monkeypatch, surface, exit_, mode):
    router, request, stored, executor = _arm_exit(
        tmp_path, monkeypatch, exit_, guardrails=_output_engine(mode=mode)
    )
    text, body, _ = await _stream(router, surface, request)
    assert executor.stream_calls == 0
    assert text == REDACTED
    assert LEAKED_SECRET not in body
    assert stored.content == LEAKY
    assert sum(router.metrics.guardrails.values()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("surface", "exit_"), EXITS, ids=EXIT_IDS)
async def test_stream_exit_unchanged_without_output_rules(tmp_path, monkeypatch, surface, exit_):
    engine = GuardrailEngine(
        enabled=True, input_rules=[GuardrailRule(name="x", pattern="nope", action="block")]
    )
    router, request, _, executor = _arm_exit(tmp_path, monkeypatch, exit_, guardrails=engine)
    text, _, _ = await _stream(router, surface, request)
    assert executor.stream_calls == 0
    assert text == LEAKY
    assert not router.metrics.guardrails


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("surface", "exit_"), EXITS, ids=EXIT_IDS)
@pytest.mark.parametrize("kind", ["block", "warn", "decision"])
async def test_stream_exit_matches_route_actions(
    tmp_path, monkeypatch, surface, exit_, mode, kind
):
    from daari.enterprise.audit import AuditLog
    from tests.unit.test_guardrails_decision import _engine_with_decision, _mock_client

    steps: list[str] = []
    monkeypatch.setattr("daari.router.router.add_step", lambda step, **k: steps.append(step))
    if kind == "decision":
        engine = _engine_with_decision(client=_mock_client(0.95))
        engine.output_rules, engine.input_rules = engine.input_rules, []
        engine.block_message = "Denied by judge."
        engine.stream_mode = mode
        expected, action = "Denied by judge.", "block"
    elif kind == "block":
        engine = _output_engine("block", mode, message="Custom denial.")
        expected, action = "Custom denial.", "block"
    else:
        engine = _output_engine("warn", mode)
        expected, action = LEAKY, "warn"
    audit = AuditLog(tmp_path / "audit.db")
    router, request, stored, _ = _arm_exit(
        tmp_path, monkeypatch, exit_, guardrails=engine, audit=audit
    )
    text, _, _ = await _stream(router, surface, request)
    assert text == expected
    assert stored.content == LEAKY
    assert stored.daari_meta.warning != "guardrail:secrets"
    assert [(k.split(":")[0], v) for k, v in router.metrics.guardrails.items()] == [(action, 1)]
    assert steps.count("guardrail") == 1
    if action == "warn":
        assert steps.count("guardrail_warning") == 1
    rows = [r for r in audit.list() if r["action"] == "guardrail.blocked"]
    assert len(rows) == (1 if action == "block" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", BOTH)
@pytest.mark.parametrize("action", ["redact", "block"])
async def test_stream_after_non_stream_never_leaks(tmp_path, surface, action):
    executor = _Executor(text=LEAKY)
    router = _router(tmp_path, executor, l0_enabled=True, guardrails=_output_engine(action))
    first = await router.route(_request("give me the key"))
    assert LEAKED_SECRET not in first.content
    assert router.cache.get(_request("give me the key")).content == LEAKY
    text, _, outcome = await _stream(router, surface, _request("give me the key"))
    assert outcome.tier == "L0" and executor.stream_calls == 0
    assert text == first.content
    assert router.cache.get(_request("give me the key")).content == LEAKY


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", BOTH)
async def test_stream_cache_hit_applies_caller_profile(tmp_path, surface):
    executor = _Executor(text=LEAKY)
    router = _router(
        tmp_path,
        executor,
        l0_enabled=True,
        guardrail_profiles={"strict": _output_engine("block")},
    )
    first = await router.route(_request("give me the key"))
    assert first.content == LEAKY
    strict = _request("give me the key", guardrail_profile="strict")
    text, _, outcome = await _stream(router, surface, strict)
    assert outcome.tier == "L0"
    assert text == "Blocked by policy."
    text, _, outcome = await _stream(router, surface, _request("give me the key"))
    assert outcome.tier == "L0" and text == LEAKY


@pytest.mark.asyncio
async def test_pool_fallback_publishes_scanned_singleflight_result(tmp_path, monkeypatch):
    router, request, _, _ = _arm_exit(
        tmp_path, monkeypatch, "pool_fallback", guardrails=_output_engine()
    )
    published = []
    finish = router._l0_singleflight.finish

    def spy(key, fut, **kwargs):
        published.append(kwargs.get("result"))
        return finish(key, fut, **kwargs)

    monkeypatch.setattr(router._l0_singleflight, "finish", spy)
    await _stream(router, "openai", request)
    assert [r.content for r in published] == [REDACTED]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("surface", BOTH)
@pytest.mark.parametrize(
    ("action", "expected"),
    [("redact", REDACTED), ("block", "Blocked by policy."), ("warn", LEAKY)],
    ids=["redact", "block", "warn"],
)
async def test_failed_stream_partial_is_scanned(tmp_path, surface, mode, action, expected):
    router = _router(tmp_path, _Dying(LEAKY), guardrails=_output_engine(action, mode))
    text, body, _ = await _stream(router, surface, _request("give me the key"))
    assert text == expected
    assert "stream_incomplete" in body and "died mid-stream" in body
    assert sum(router.metrics.guardrails.values()) == 1
    if surface == "anthropic":
        assert body.count("event: content_block_start") == body.count(
            "event: content_block_stop"
        ) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("hop", ["local", "frontier"])
async def test_stream_continue_never_leaks_under_output_rules(tmp_path, mode, hop):
    dying = _Dying(LEAKY)
    frontier = _LeakyFrontier()
    kwargs = {"frontier": frontier, "frontier_enabled": True} if hop == "frontier" else {}
    router = _router(
        tmp_path,
        dying,
        guardrails=_output_engine(mode=mode),
        stream_fallback_continue=True,
        **kwargs,
    )
    if hop == "local":
        router.ollama_l3 = _Executor(LEAKY)
    tier = "L4" if hop == "local" else "L3"
    text, body, _ = await _stream(
        router, "openai", _request("explain quantum decoherence", tier_override=tier)
    )
    assert LEAKED_SECRET not in body
    assert text == REDACTED
    assert frontier.stream_calls == 0
    assert sum(router.metrics.guardrails.values()) == 1


@pytest.mark.asyncio
async def test_frontier_continue_hop_scans_when_reached(tmp_path):
    frontier = _LeakyFrontier()
    router = _router(
        tmp_path,
        _Dying("partial "),
        guardrails=_output_engine(),
        stream_fallback_continue=True,
        frontier=frontier,
        frontier_enabled=True,
    )
    from daari.gateway.cost_headers import StreamOutcome

    body = await _collect(
        router._stream_openai_frontier_continue(
            _request("hello"),
            chunk_payload=lambda **k: {"choices": [k]},
            usage_chunk=lambda *a, **k: "",
            outcome=StreamOutcome(),
            started=0.0,
            draft_used=False,
            finish_trace=lambda tier: None,
            from_tier="L3",
        )
    )
    assert _openai_text(body) == REDACTED
    assert body.endswith("data: [DONE]\n\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("surface", BOTH)
async def test_main_stream_path_scans_once(tmp_path, surface, mode):
    router = _router(tmp_path, _Executor(LEAKY), l0_enabled=True, guardrails=_output_engine("warn", mode))
    text, _, _ = await _stream(router, surface, _request("give me the key"))
    assert text == LEAKY
    assert sum(router.metrics.guardrails.values()) == 1
