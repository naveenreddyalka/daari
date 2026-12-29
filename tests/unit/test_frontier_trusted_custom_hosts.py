"""TRUSTED_CUSTOM_HOSTS allowlist for frontier custom base URLs (#2529)."""

from __future__ import annotations

import httpx
import pytest

from daari.config.settings import Settings
from daari.gateway.internal import InternalRequest, Message
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import build_frontier_pool
from daari.security.egress_url import (
    EgressUrlBlocked,
    resolve_trusted_custom_hosts,
    validate_egress_url,
)
from daari.setup.doctor import _check_frontier_egress_hosts


def test_resolve_trusted_custom_hosts_merges_config_and_env(monkeypatch):
    monkeypatch.setenv("TRUSTED_CUSTOM_HOSTS", " VPCE-1.vpce.amazonaws.com , internal.llm.local ")
    hosts = resolve_trusted_custom_hosts(["internal.llm.local", "custom.corp"])
    assert hosts == ("internal.llm.local", "custom.corp", "vpce-1.vpce.amazonaws.com")


def test_validate_egress_url_public_ok_without_allowlist():
    validate_egress_url(
        "https://api.openai.com/v1",
        resolver=lambda _host: ["162.159.140.245"],
    )


def test_validate_egress_url_private_blocked_unless_exact_host_trusted():
    with pytest.raises(EgressUrlBlocked):
        validate_egress_url(
            "https://vpce-123.vpce.amazonaws.com/v1",
            resolver=lambda _host: ["10.0.1.5"],
        )

    with pytest.raises(EgressUrlBlocked):
        validate_egress_url(
            "https://vpce-123.vpce.amazonaws.com/v1",
            trusted_custom_hosts=["vpce-other.vpce.amazonaws.com"],
            resolver=lambda _host: ["10.0.1.5"],
        )

    validate_egress_url(
        "https://vpce-123.vpce.amazonaws.com/v1",
        trusted_custom_hosts=["vpce-123.vpce.amazonaws.com"],
        resolver=lambda _host: ["10.0.1.5"],
    )


def test_validate_egress_url_blocks_metadata_and_loopback_by_default():
    for url in ("http://169.254.169.254/latest", "http://127.0.0.1:8080/v1"):
        with pytest.raises(EgressUrlBlocked):
            validate_egress_url(url)


def _ok_transport() -> httpx.MockTransport:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_frontier_executor_public_ok():
    exe = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=_ok_transport(),
        egress_resolver=lambda _host: ["162.159.140.245"],
    )
    req = InternalRequest(messages=[Message(role="user", content="hi")], model="daari")
    resp = await exe.execute(req, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok"


@pytest.mark.asyncio
async def test_frontier_executor_private_blocked_and_logged(monkeypatch):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda kind, payload: events.append((kind, payload)),
    )
    exe = FrontierExecutor(
        base_url="https://vpce-123.vpce.amazonaws.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=_ok_transport(),
        egress_resolver=lambda _host: ["10.20.30.40"],
    )
    req = InternalRequest(messages=[Message(role="user", content="hi")], model="daari")
    with pytest.raises(EgressUrlBlocked):
        await exe.execute(req, escalated_from="L3", local_confidence=0.2)
    assert any(kind == "frontier_egress_url_blocked" for kind, _ in events)


@pytest.mark.asyncio
async def test_frontier_executor_allowlisted_private_ok():
    exe = FrontierExecutor(
        base_url="https://vpce-123.vpce.amazonaws.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=_ok_transport(),
        trusted_custom_hosts=("vpce-123.vpce.amazonaws.com",),
        egress_resolver=lambda _host: ["10.20.30.40"],
    )
    req = InternalRequest(messages=[Message(role="user", content="hi")], model="daari")
    resp = await exe.execute(req, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok"


@pytest.mark.asyncio
async def test_frontier_executor_literal_loopback_blocked_even_with_mock_transport():
    exe = FrontierExecutor(
        base_url="http://127.0.0.1:9999/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=_ok_transport(),
    )
    req = InternalRequest(messages=[Message(role="user", content="hi")], model="daari")
    with pytest.raises(EgressUrlBlocked):
        await exe.execute(req, escalated_from="L3", local_confidence=0.2)


def test_build_pool_carries_trusted_custom_hosts(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("TRUSTED_CUSTOM_HOSTS", "vpce-env.vpce.amazonaws.com")
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "trusted_custom_hosts": ["vpce-cfg.vpce.amazonaws.com"],
            }
        }
    )
    pool = build_frontier_pool(settings)
    assert pool.slots[0].executor.trusted_custom_hosts == (
        "vpce-cfg.vpce.amazonaws.com",
        "vpce-env.vpce.amazonaws.com",
    )


def test_doctor_tips_on_unallowlisted_private_frontier_host(monkeypatch):
    monkeypatch.delenv("TRUSTED_CUSTOM_HOSTS", raising=False)
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "base_url": "http://10.0.1.5:8080/v1",
            }
        }
    )
    tip = _check_frontier_egress_hosts(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    assert "trusted_custom_hosts" in tip.detail


def test_doctor_tips_when_allowlist_non_empty(monkeypatch):
    monkeypatch.delenv("TRUSTED_CUSTOM_HOSTS", raising=False)
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "base_url": "http://10.0.1.5:8080/v1",
                "trusted_custom_hosts": ["10.0.1.5:8080"],
            }
        }
    )
    tip = _check_frontier_egress_hosts(settings)
    assert tip is not None
    assert tip.ok is True
    assert tip.optional is True
    assert "10.0.1.5" in tip.detail


def test_doctor_quiet_for_public_defaults(monkeypatch):
    monkeypatch.delenv("TRUSTED_CUSTOM_HOSTS", raising=False)
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "base_url": "https://api.openai.com/v1",
            }
        }
    )
    assert _check_frontier_egress_hosts(settings, resolver=lambda _h: ["162.159.140.245"]) is None
