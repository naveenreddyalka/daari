"""Session-bucketed shadow routing rules (issue #2782).

A matching source model's traffic is copied to a target tier or local model
in the background. Sampling is sticky per session id. The client response is
never altered and the caller's key is never billed.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.learning.feedback import FeedbackStore
from daari.observability.metrics import Metrics
from daari.observability.trace import TraceStore
from daari.router.router import OllamaExecutor, Router


class WordEmbedder:
    async def embed(self, text: str) -> list[float] | None:
        if "alpha" in text:
            return [1.0, 0.0]
        return [0.0, 1.0]


def _session_bucket(session_id: str, rule_id: str) -> int:
    digest = hashlib.sha256(f"{rule_id}\0{session_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100


def _session_for(rule_id: str, sample_percent: float, *, shadowed: bool) -> str:
    for index in range(5000):
        session_id = f"sess-{index}"
        hit = _session_bucket(session_id, rule_id) < sample_percent
        if hit is shadowed:
            return session_id
    raise AssertionError("could not find a session for the requested bucket")


def _request(
    text: str = "what is a mutex?",
    *,
    model: str = "gpt-shadow",
    session_id: str | None = "sess-always",
) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content=text)],
        model=model,
        meta=RequestMeta(session_id=session_id),
    )


def _response(content: str, tier: str = "L3", model: str = "small") -> InternalResponse:
    return InternalResponse(
        content=content,
        model=model,
        daari_meta=DaariMeta(
            tier=tier, executor="ollama", provider_id="ollama", latency_ms=1, model=model
        ),
    )


def _executor(model: str, tier: str, content: str) -> OllamaExecutor:
    executor = OllamaExecutor(base_url="http://test", default_model=model, tier=tier)
    calls: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        calls.append(request)
        return _response(content, tier, model)

    executor.execute = fake_execute  # type: ignore[method-assign]
    executor.calls = calls  # type: ignore[attr-defined]
    return executor


def _rule(**overrides) -> dict:
    rule = {
        "id": "cutover-gpt",
        "source": "gpt-*",
        "target": "L5",
        "sample_percent": 100,
    }
    rule.update(overrides)
    return rule


def _router(tmp_path, *, feedback=None, l5_content="beta answer", **kwargs) -> Router:
    l3 = _executor("small", "L3", "alpha answer")
    l5 = _executor("large", "L5", l5_content)
    defaults = dict(
        cache=ExactCache(str(tmp_path / "l0"), enabled=True),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), WordEmbedder(), enabled=False),
        ollama=l3,
        ollama_l4=l3,
        ollama_l5=l5,
        metrics=Metrics(),
        frontier=None,
        frontier_enabled=False,
        trace_store=TraceStore(tmp_path / "traces.sqlite3"),
        feedback_store=feedback,
        l1_shadow_sample_rate=0.0,
        shadow_rules=[_rule()],
    )
    defaults.update(kwargs)
    return Router(**defaults)


class TestSettings:
    def test_defaults_are_empty(self):
        assert Settings().routing.shadow_rules == []

    def test_rule_round_trip(self):
        routing = Settings.model_validate(
            {"routing": {"shadow_rules": [_rule(sample_percent=10)]}}
        ).routing
        assert len(routing.shadow_rules) == 1
        assert routing.shadow_rules[0].source == "gpt-*"
        assert routing.shadow_rules[0].target == "L5"
        assert routing.shadow_rules[0].sample_percent == 10

    def test_sample_percent_bounds(self):
        with pytest.raises(ValidationError):
            Settings.model_validate({"routing": {"shadow_rules": [_rule(sample_percent=101)]}})
        with pytest.raises(ValidationError):
            Settings.model_validate({"routing": {"shadow_rules": [_rule(source="")]}})


class TestSessionBucketing:
    @pytest.mark.asyncio
    async def test_same_session_is_always_or_never_shadowed(self, tmp_path):
        feedback = FeedbackStore(str(tmp_path / "f.sqlite3"))
        rule_id = "cutover-gpt"
        sample = 50
        inside = _session_for(rule_id, sample, shadowed=True)
        outside = _session_for(rule_id, sample, shadowed=False)
        router = _router(
            tmp_path,
            feedback=feedback,
            shadow_rules=[_rule(sample_percent=sample)],
        )

        await router.route(_request("first turn", session_id=inside))
        await router.route(_request("second turn", session_id=inside))
        await asyncio.gather(*router._shadow_tasks)
        assert len(router.ollama_l5.calls) == 2

        await router.route(_request("other session", session_id=outside))
        await asyncio.gather(*router._shadow_tasks)
        assert len(router.ollama_l5.calls) == 2

    @pytest.mark.asyncio
    async def test_non_matching_source_is_not_copied(self, tmp_path):
        router = _router(tmp_path, shadow_rules=[_rule(source="claude-*")])
        await router.route(_request(model="gpt-shadow"))
        await asyncio.gather(*router._shadow_tasks)
        assert router.ollama_l5.calls == []


class TestServingIsolation:
    @pytest.mark.asyncio
    async def test_shadow_never_changes_client_response_or_ledger(self, tmp_path):
        feedback = FeedbackStore(str(tmp_path / "f.sqlite3"))

        class Ledger:
            rows: list[dict] = []

            def record(self, **row):
                self.rows.append(row)

        ledger = Ledger()
        router = _router(tmp_path, feedback=feedback, usage_ledger=ledger)
        response = await router.route(_request())
        assert response.content == "alpha answer"
        assert response.daari_meta.tier == "L3"
        await asyncio.gather(*router._shadow_tasks)
        assert [row["tier"] for row in ledger.rows] == ["L3"]
        assert len(router.ollama_l5.calls) == 1
        assert router.ollama_l5.calls[0].model == "large"

    @pytest.mark.asyncio
    async def test_exact_local_model_target(self, tmp_path):
        router = _router(tmp_path, shadow_rules=[_rule(target="large")])
        await router.route(_request())
        await asyncio.gather(*router._shadow_tasks)
        assert len(router.ollama_l5.calls) == 1
        assert router.ollama_l5.calls[0].model == "large"

    @pytest.mark.asyncio
    async def test_traces_mark_shadowed_requests(self, tmp_path):
        traces = TraceStore(tmp_path / "traces.sqlite3")
        router = _router(tmp_path, trace_store=traces)
        response = await router.route(_request())
        await asyncio.gather(*router._shadow_tasks)
        stored = traces.get(response.daari_meta.trace_id)
        assert stored is not None
        assert any(step.get("step") == "shadow_rule" for step in stored["steps"])


class _Frontier:
    api_key = "sk"

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, request, **_kwargs):
        self.calls += 1
        return InternalResponse(
            content="beta from the frontier " * 20,
            model="gpt",
            daari_meta=DaariMeta(
                tier="L6", executor="frontier", provider_id="openai", latency_ms=1
            ),
        )


class TestFrontierTarget:
    @pytest.mark.asyncio
    async def test_l6_target_requires_shadow_budget(self, tmp_path):
        frontier = _Frontier()
        router = _router(
            tmp_path,
            shadow_rules=[_rule(target="L6")],
            tier_shadow_daily_usd=0.0,
        )
        router.frontier = frontier
        router.frontier_enabled = True
        response = await router.route(_request())
        assert response.content == "alpha answer"
        await asyncio.gather(*router._shadow_tasks)
        assert frontier.calls == 0

    @pytest.mark.asyncio
    async def test_l6_shadow_spend_is_capped(self, tmp_path):
        frontier = _Frontier()
        router = _router(
            tmp_path,
            shadow_rules=[_rule(target="L6")],
            tier_shadow_daily_usd=0.0001,
            frontier_price_per_1k_tokens=1.0,
        )
        router.frontier = frontier
        router.frontier_enabled = True
        await router.route(_request("first question", session_id="sess-a"))
        await asyncio.gather(*router._shadow_tasks)
        assert frontier.calls == 1
        assert router.tier_shadow_spend_usd > 0
        await router.route(_request("second question", session_id="sess-b"))
        await asyncio.gather(*router._shadow_tasks)
        assert frontier.calls == 1


class TestReporting:
    @pytest.mark.asyncio
    async def test_per_rule_divergence_counters_in_metrics(self, tmp_path):
        router = _router(tmp_path)
        await router.route(_request())
        await asyncio.gather(*router._shadow_tasks)
        snap = router.metrics.snapshot(include_histograms=True)
        row = snap["shadow_rules"]["cutover-gpt"]
        assert row["samples"] == 1
        assert row["disagree"] == 1
        assert row["agree"] == 0

    def test_docs_include_example_rule(self):
        config = Path("docs/developer/reference/config.md").read_text(encoding="utf-8")
        assert "routing.shadow_rules" in config
        assert "sample_percent" in config
        guide = Path("docs/developer/concepts/routing-tiers.md").read_text(encoding="utf-8")
        assert "shadow_rules" in guide
        assert "sample_percent" in guide
