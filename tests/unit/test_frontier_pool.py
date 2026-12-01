"""Multi-provider L6: fallback chains, key rotation, circuit breakers (#109)."""

from __future__ import annotations

import httpx
import pytest

from daari.config.settings import FrontierProviderConfig, FrontierSettings, Settings
from daari.gateway.internal import (
    DaariMeta,
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.observability.trace import current_trace, end_trace, start_trace
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool


def _request(*, frontier_api_key: str | None = None) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="escalate me")],
        model="daari",
        meta=RequestMeta(frontier_api_key=frontier_api_key),
    )


def _ok(provider: str, model: str = "gpt-4o-mini") -> InternalResponse:
    return InternalResponse(
        content=f"answer from {provider}",
        model=model,
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id=provider,
            latency_ms=10,
            model=model,
        ),
    )


class TestCircuitBreaker:
    def test_opens_after_threshold(self):
        breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=60)
        assert breaker.allow()
        breaker.record_failure()
        assert breaker.state == "closed"
        breaker.record_failure()
        assert breaker.state == "open"
        assert not breaker.allow()

    def test_half_open_after_cooldown(self):
        breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=0)
        breaker.record_failure()
        assert breaker.state == "half_open"
        assert breaker.allow()
        breaker.record_success()
        assert breaker.state == "closed"


class TestFrontierPool:
    @pytest.mark.asyncio
    async def test_falls_over_to_second_provider(self):
        primary = FrontierExecutor(
            base_url="http://primary", default_model="a", api_key="k1", provider="primary"
        )
        secondary = FrontierExecutor(
            base_url="http://secondary", default_model="b", api_key="k2", provider="secondary"
        )

        async def fail(**kwargs):
            raise RuntimeError("primary down")

        async def ok(request, *, escalated_from, local_confidence):
            return _ok("secondary", "b")

        primary.execute = fail  # type: ignore[method-assign]
        secondary.execute = ok  # type: ignore[method-assign]

        pool = FrontierPool(
            slots=[
                ProviderSlot(id="primary", executor=primary, keys=["k1"]),
                ProviderSlot(id="secondary", executor=secondary, keys=["k2"]),
            ]
        )
        start_trace()
        try:
            result = await pool.execute(
                _request(), escalated_from="L3", local_confidence=0.2
            )
            steps = [s["step"] for s in (current_trace().steps if current_trace() else [])]
        finally:
            end_trace()
        assert result.content == "answer from secondary"
        assert result.daari_meta.provider_id == "secondary"
        assert "frontier_fail" in steps and "frontier_ok" in steps

    @pytest.mark.asyncio
    async def test_skips_open_circuit(self):
        primary = FrontierExecutor(
            base_url="http://primary", default_model="a", api_key="k1", provider="primary"
        )
        secondary = FrontierExecutor(
            base_url="http://secondary", default_model="b", api_key="k2", provider="secondary"
        )
        called_primary = False

        async def primary_exec(**kwargs):
            nonlocal called_primary
            called_primary = True
            raise AssertionError("should not be called — circuit open")

        async def secondary_exec(request, *, escalated_from, local_confidence):
            return _ok("secondary")

        primary.execute = primary_exec  # type: ignore[method-assign]
        secondary.execute = secondary_exec  # type: ignore[method-assign]
        open_breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
        open_breaker.record_failure()
        pool = FrontierPool(
            slots=[
                ProviderSlot(
                    id="primary", executor=primary, keys=["k1"], breaker=open_breaker
                ),
                ProviderSlot(id="secondary", executor=secondary, keys=["k2"]),
            ]
        )
        result = await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
        assert called_primary is False
        assert result.daari_meta.provider_id == "secondary"

    @pytest.mark.asyncio
    async def test_rotates_keys_across_calls(self):
        keys_seen: list[str] = []
        executor = FrontierExecutor(
            base_url="http://p", default_model="m", api_key="k1", provider="openai"
        )

        async def capture(request, *, escalated_from, local_confidence):
            keys_seen.append(executor.api_key or "")
            return _ok("openai")

        executor.execute = capture  # type: ignore[method-assign]
        pool = FrontierPool(
            slots=[ProviderSlot(id="openai", executor=executor, keys=["k1", "k2", "k3"])]
        )
        for _ in range(6):
            await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
        assert set(keys_seen) == {"k1", "k2", "k3"}
        assert len(keys_seen) == 6

    @pytest.mark.asyncio
    async def test_all_fail_raises(self):
        executor = FrontierExecutor(
            base_url="http://p", default_model="m", api_key="k", provider="openai"
        )

        async def fail(**kwargs):
            raise RuntimeError("down")

        executor.execute = fail  # type: ignore[method-assign]
        pool = FrontierPool.from_single(executor)
        with pytest.raises(RuntimeError, match="all frontier providers failed"):
            await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)

    @pytest.mark.asyncio
    async def test_529_does_not_open_breaker_like_429(self):
        executor = FrontierExecutor(
            base_url="http://p", default_model="m", api_key="k", provider="anthropic"
        )
        request = httpx.Request("POST", "http://p/v1/messages")

        async def overload(request_obj, *, escalated_from, local_confidence):
            raise httpx.HTTPStatusError(
                "overloaded",
                request=request,
                response=httpx.Response(529, request=request),
            )

        executor.execute = overload  # type: ignore[method-assign]
        breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
        pool = FrontierPool(
            slots=[ProviderSlot(id="anthropic", executor=executor, keys=["k"], breaker=breaker)]
        )
        with pytest.raises(RuntimeError):
            await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
        assert breaker.failures == 0
        assert breaker.state == "closed"

        async def hard(request_obj, *, escalated_from, local_confidence):
            raise httpx.HTTPStatusError(
                "down",
                request=request,
                response=httpx.Response(500, request=request),
            )

        executor.execute = hard  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
        assert breaker.failures == 1
        assert breaker.state == "open"


def _status_error(status: int) -> httpx.HTTPStatusError:
    upstream = httpx.Request("POST", "http://p/v1/chat/completions")
    return httpx.HTTPStatusError(
        f"http {status}",
        request=upstream,
        response=httpx.Response(status, request=upstream),
    )


class _RaisingStream:
    """Async iterator that fails on the first pull (stream path)."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def __aiter__(self) -> _RaisingStream:
        return self

    async def __anext__(self) -> object:
        raise self._exc


def _auth_pool(raiser, *, threshold: int = 3):
    executor = FrontierExecutor(
        base_url="http://p", default_model="m", api_key="sk-house", provider="openai"
    )
    seen: list[str | None] = []

    async def fail_execute(request, *, escalated_from, local_confidence):
        seen.append(executor.api_key)
        raise raiser()

    def fail_stream(request, *, escalated_from, local_confidence):
        seen.append(executor.api_key)
        return _RaisingStream(raiser())

    executor.execute = fail_execute  # type: ignore[method-assign]
    executor.stream = fail_stream  # type: ignore[method-assign]
    breaker = CircuitBreaker(failure_threshold=threshold, cooldown_seconds=60)
    pool = FrontierPool(
        slots=[ProviderSlot(id="openai", executor=executor, keys=["sk-house"], breaker=breaker)]
    )
    return pool, breaker, executor, seen


async def _attempt(pool: FrontierPool, request: InternalRequest, *, stream: bool) -> None:
    if stream:
        async for _event in pool.stream(request, escalated_from="L3", local_confidence=0.1):
            pass
        return
    await pool.execute(request, escalated_from="L3", local_confidence=0.1)


class TestTenantByokSharedBreaker:
    """Tenant 401/403 must not open the shared slot breaker."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403])
    @pytest.mark.parametrize("stream", [False, True])
    async def test_bound_auth_failures_leave_breaker_closed(self, status, stream):
        pool, breaker, executor, seen = _auth_pool(lambda: _status_error(status))
        start_trace()
        try:
            for _ in range(3):
                with pytest.raises(RuntimeError, match="HTTPStatusError"):
                    await _attempt(
                        pool,
                        _request(frontier_api_key="sk-tenant"),
                        stream=stream,
                    )
            steps = list(current_trace().steps) if current_trace() else []
        finally:
            end_trace()

        assert seen == ["sk-tenant", "sk-tenant", "sk-tenant"]
        assert breaker.failures == 0
        assert breaker.allow() is True
        auth_steps = [
            step for step in steps if step["step"] == "frontier_auth_failed_tenant_credential"
        ]
        assert len(auth_steps) == 3
        assert auth_steps[0]["detail"]["status"] == status
        assert auth_steps[0]["detail"]["provider"] == "openai"

        async def ok_execute(request, *, escalated_from, local_confidence):
            return _ok("openai")

        async def ok_stream(request, *, escalated_from, local_confidence):
            yield {"delta": "ok"}

        if stream:
            executor.stream = ok_stream  # type: ignore[method-assign]
            events = [
                event
                async for event in pool.stream(
                    _request(), escalated_from="L3", local_confidence=0.1
                )
            ]
            assert events == [{"delta": "ok"}]
        else:
            executor.execute = ok_execute  # type: ignore[method-assign]
            result = await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
            assert result.daari_meta.provider_id == "openai"
        assert breaker.state == "closed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403])
    @pytest.mark.parametrize("stream", [False, True])
    async def test_house_auth_failures_open_breaker(self, status, stream):
        pool, breaker, executor, seen = _auth_pool(lambda: _status_error(status))
        start_trace()
        try:
            for _ in range(3):
                with pytest.raises(RuntimeError, match="HTTPStatusError"):
                    await _attempt(pool, _request(), stream=stream)
            steps = list(current_trace().steps) if current_trace() else []
        finally:
            end_trace()

        assert seen == ["sk-house", "sk-house", "sk-house"]
        assert breaker.failures == 3
        assert breaker.state == "open"
        assert breaker.allow() is False
        assert not any(step["step"] == "frontier_auth_failed_tenant_credential" for step in steps)

        called = False

        async def should_not_run(request, *, escalated_from, local_confidence):
            nonlocal called
            called = True
            return _ok("openai")

        async def should_not_stream(request, *, escalated_from, local_confidence):
            nonlocal called
            called = True
            yield {"delta": "no"}

        if stream:
            executor.stream = should_not_stream  # type: ignore[method-assign]
        else:
            executor.execute = should_not_run  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="all frontier providers failed"):
            await _attempt(pool, _request(), stream=stream)
        assert called is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stream", [False, True])
    async def test_tenant_bound_5xx_and_timeout_still_open_breaker(self, stream):
        phase = {"timeout": False}

        def raiser():
            if phase["timeout"]:
                return httpx.ReadTimeout("timed out")
            return _status_error(500)

        pool, breaker, _executor, seen = _auth_pool(raiser, threshold=2)
        request = _request(frontier_api_key="sk-tenant")
        with pytest.raises(RuntimeError, match="all frontier providers failed"):
            await _attempt(pool, request, stream=stream)
        assert breaker.failures == 1
        assert breaker.allow() is True
        phase["timeout"] = True
        with pytest.raises(RuntimeError, match="all frontier providers failed"):
            await _attempt(pool, request, stream=stream)
        assert seen == ["sk-tenant", "sk-tenant"]
        assert breaker.failures == 2
        assert breaker.allow() is False

    @pytest.mark.asyncio
    async def test_tenant_bound_non_status_exception_still_records(self):
        pool, breaker, _executor, _seen = _auth_pool(
            lambda: RuntimeError("401 unauthorized"), threshold=1
        )
        start_trace()
        try:
            with pytest.raises(RuntimeError, match="openai:RuntimeError"):
                await pool.execute(
                    _request(frontier_api_key="sk-tenant"),
                    escalated_from="L3",
                    local_confidence=0.1,
                )
            steps = list(current_trace().steps) if current_trace() else []
        finally:
            end_trace()
        assert breaker.failures == 1
        assert breaker.allow() is False
        assert not any(step["step"] == "frontier_auth_failed_tenant_credential" for step in steps)

    @pytest.mark.asyncio
    async def test_status_of_int_not_error_text(self):
        class AuthError(Exception):
            def __init__(self, status_code: object) -> None:
                super().__init__(f"status {status_code}")
                self.status_code = status_code

        pool, breaker, _executor, _seen = _auth_pool(lambda: AuthError(401))
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await pool.execute(
                    _request(frontier_api_key="sk-tenant"),
                    escalated_from="L3",
                    local_confidence=0.1,
                )
        assert breaker.failures == 0
        assert breaker.allow() is True

        pool_text, breaker_text, _executor, _seen = _auth_pool(
            lambda: AuthError("401"), threshold=1
        )
        with pytest.raises(RuntimeError):
            await pool_text.execute(
                _request(frontier_api_key="sk-tenant"),
                escalated_from="L3",
                local_confidence=0.1,
            )
        assert breaker_text.failures == 1
        assert breaker_text.allow() is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stream", [False, True])
    async def test_bound_auth_still_fails_over(self, stream):
        primary = FrontierExecutor(
            base_url="http://primary",
            default_model="a",
            api_key="sk-house",
            provider="primary",
        )
        secondary = FrontierExecutor(
            base_url="http://secondary",
            default_model="b",
            api_key="sk-other",
            provider="secondary",
        )

        async def fail_execute(request, *, escalated_from, local_confidence):
            raise _status_error(403)

        def fail_stream(request, *, escalated_from, local_confidence):
            return _RaisingStream(_status_error(403))

        async def ok_execute(request, *, escalated_from, local_confidence):
            return _ok("secondary", "b")

        async def ok_stream(request, *, escalated_from, local_confidence):
            yield {"delta": "from-secondary"}

        primary.execute = fail_execute  # type: ignore[method-assign]
        primary.stream = fail_stream  # type: ignore[method-assign]
        secondary.execute = ok_execute  # type: ignore[method-assign]
        secondary.stream = ok_stream  # type: ignore[method-assign]
        breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
        pool = FrontierPool(
            slots=[
                ProviderSlot(
                    id="primary",
                    executor=primary,
                    keys=["sk-house"],
                    breaker=breaker,
                ),
                ProviderSlot(id="secondary", executor=secondary, keys=["sk-other"]),
            ]
        )
        request = _request(frontier_api_key="sk-tenant")
        if stream:
            events = [
                event
                async for event in pool.stream(request, escalated_from="L3", local_confidence=0.1)
            ]
            assert events == [{"delta": "from-secondary"}]
        else:
            result = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
            assert result.daari_meta.provider_id == "secondary"
        assert breaker.failures == 0
        assert breaker.allow() is True


class TestBuildFromSettings:
    def test_scalar_shorthand(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-scalar")
        settings = Settings()
        settings.frontier = FrontierSettings(enabled=True, provider="openai", model="gpt-4o-mini")
        pool = build_frontier_pool(settings)
        assert len(pool.slots) == 1
        assert pool.slots[0].executor.api_key == "sk-scalar"
        assert pool.slots[0].id == "openai"

    def test_providers_list(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_KEY", "or-key")
        settings = Settings()
        settings.frontier = FrontierSettings(
            enabled=True,
            providers=[
                FrontierProviderConfig(
                    id="openai",
                    base_url="https://api.openai.com/v1",
                    model="gpt-4o-mini",
                    keys=["sk-a", "sk-b"],
                ),
                FrontierProviderConfig(
                    id="openrouter",
                    base_url="https://openrouter.ai/api/v1",
                    model="openrouter/auto",
                    api_key_env="OPENROUTER_KEY",
                    failure_threshold=2,
                    cooldown_seconds=10,
                ),
            ],
        )
        pool = build_frontier_pool(settings)
        assert [s.id for s in pool.slots] == ["openai", "openrouter"]
        assert pool.slots[0].keys == ["sk-a", "sk-b"]
        assert "or-key" in pool.slots[1].keys
        assert pool.slots[1].breaker.failure_threshold == 2
