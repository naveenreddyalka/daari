"""The mocked suite never live-resolves real provider hostnames (#2729)."""

from __future__ import annotations

import socket

import pytest

from daari.security import egress_url, offline_mode
from daari.security.egress_url import EgressUrlBlocked, validate_egress_url


@pytest.mark.parametrize("module", (egress_url, offline_mode))
def test_provider_hosts_resolve_without_live_dns(module):
    for host in ("api.openai.com", "api.anthropic.com", "openrouter.ai"):
        assert list(module._default_resolve(host)) == ["1.1.1.1"], host


def test_provider_url_passes_egress_guard_hermetically():
    validate_egress_url("https://api.openai.com/v1/chat/completions")


@pytest.mark.parametrize("host", ("mcp.test", "nonexistent.invalid", "intranet"))
def test_reserved_and_single_label_hosts_stay_unresolvable(host):
    with pytest.raises(EgressUrlBlocked, match="could not be resolved"):
        validate_egress_url(f"https://{host}/mcp")


def test_patched_getaddrinfo_still_drives_blocked_address_checks(monkeypatch):
    def private(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", private)
    with pytest.raises(EgressUrlBlocked, match="blocked address"):
        validate_egress_url("https://api.openai.com/v1")
