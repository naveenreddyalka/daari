"""Port-aware egress allowlist and MCP OAuth https floor (#2781)."""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from daari.config.settings import McpOauthSettings, McpServerSettings, Settings
from daari.gateway.mcp_oauth import authorization_server_metadata, protected_resource_metadata
from daari.providers.mcp_token_exchange import TokenExchangeError, exchange_access_token
from daari.security.egress_url import (
    EgressUrlBlocked,
    is_trusted_custom_host,
    resolve_trusted_custom_hosts,
    validate_egress_url,
    validate_oauth_url,
)


def _public(_host: str) -> list[str]:
    return ["1.1.1.1"]


def _private(_host: str) -> list[str]:
    return ["10.0.0.5"]


@pytest.mark.parametrize(
    "url",
    [
        "http://llm.corp/v1",
        "https://llm.corp/v1",
        "http://llm.corp:80/v1",
        "https://llm.corp:443/v1",
    ],
)
def test_host_only_entry_covers_default_ports(url):
    validate_egress_url(url, trusted_custom_hosts=["llm.corp"], resolver=_private)


@pytest.mark.parametrize("trusted", [[], ["llm.corp"], ["llm.corp:8443"], ["other.corp:6379"]])
def test_non_default_port_refused(trusted):
    with pytest.raises(EgressUrlBlocked, match="6379"):
        validate_egress_url(
            "http://llm.corp:6379/v1", trusted_custom_hosts=trusted, resolver=_public
        )


def test_non_default_port_refused_without_dns():
    with pytest.raises(EgressUrlBlocked, match="22"):
        validate_egress_url("https://public.example:22/v1", skip_dns_for_non_ip=True)


def test_host_port_entry_passes_only_that_port():
    trusted = ["llm.corp:8443"]
    validate_egress_url("https://llm.corp:8443/v1", trusted_custom_hosts=trusted, resolver=_private)
    validate_egress_url(
        "https://LLM.corp.:8443/v1", trusted_custom_hosts=trusted, resolver=_private
    )
    with pytest.raises(EgressUrlBlocked):
        validate_egress_url("https://llm.corp/v1", trusted_custom_hosts=trusted, resolver=_private)
    validate_egress_url(
        "https://llm.corp/v1", trusted_custom_hosts=["llm.corp:443"], resolver=_private
    )


def test_ipv6_entries():
    validate_egress_url("http://[fd00::1]/v1", trusted_custom_hosts=["fd00::1"])
    validate_egress_url("http://[fd00::1]:8080/v1", trusted_custom_hosts=["[fd00::1]:8080"])
    with pytest.raises(EgressUrlBlocked, match="8080"):
        validate_egress_url("http://[fd00::1]:8080/v1", trusted_custom_hosts=["fd00::1"])


def test_env_host_port_entry(monkeypatch):
    monkeypatch.setenv("TRUSTED_CUSTOM_HOSTS", "LLM.corp:8443")
    trusted = resolve_trusted_custom_hosts(["other.corp:9000"])
    assert trusted == ("other.corp:9000", "llm.corp:8443")
    assert is_trusted_custom_host("llm.corp", trusted, port=8443)
    assert not is_trusted_custom_host("llm.corp", trusted)
    validate_egress_url("https://llm.corp:8443", trusted_custom_hosts=trusted, resolver=_private)


def test_lab_mode_allows_non_default_ports():
    validate_egress_url("http://10.0.0.1:8080/mcp", allow_private_networks=True)
    validate_egress_url(
        "https://example.com:8443/mcp", allow_private_networks=True, resolver=_public
    )


def test_invalid_port_refused():
    with pytest.raises(EgressUrlBlocked, match="port"):
        validate_egress_url("https://example.com:99999/", resolver=_public)


@pytest.mark.parametrize("kind", ["authorization", "token", "registration"])
def test_oauth_urls_require_https(kind):
    url = f"http://idp.example.com/{kind}"
    with pytest.raises(EgressUrlBlocked) as exc:
        validate_oauth_url(url, kind=kind)
    assert url in str(exc.value)
    assert "https" in str(exc.value)
    validate_oauth_url(f"https://idp.example.com/{kind}", kind=kind)


@pytest.mark.parametrize(
    "url",
    ["http://localhost:9000/token", "http://127.0.0.1:9000/token", "http://[::1]:9000/token"],
)
def test_oauth_loopback_http_allowed(url):
    validate_oauth_url(url, kind="token")


def test_oauth_other_schemes_refused():
    with pytest.raises(EgressUrlBlocked, match="https"):
        validate_oauth_url("ftp://localhost/token", kind="token")


def test_authorization_servers_config_requires_https():
    with pytest.raises(ValidationError, match="http://idp.example.com"):
        McpOauthSettings(authorization_servers=["http://idp.example.com"])
    McpOauthSettings(authorization_servers=["https://idp.example.com", "http://localhost:8080"])


def test_local_as_resource_requires_https():
    with pytest.raises(ValidationError, match="http://gateway.example.com"):
        McpOauthSettings(local_as=True, resource="http://gateway.example.com")
    McpOauthSettings(protected_resource=True, resource="http://gateway.example.com")


def test_metadata_refuses_mutated_http_urls():
    settings = Settings()
    oauth = settings.integrations.mcp_oauth
    oauth.authorization_servers = ["http://idp.example.com"]
    with pytest.raises(EgressUrlBlocked, match="http://idp.example.com"):
        protected_resource_metadata(settings)
    oauth.authorization_servers = []
    oauth.local_as = True
    oauth.resource = "http://gateway.example.com"
    with pytest.raises(EgressUrlBlocked, match="http://gateway.example.com/oauth/token"):
        authorization_server_metadata(settings)


@pytest.mark.asyncio
async def test_token_exchange_requires_https(monkeypatch):
    monkeypatch.setattr("daari.security.egress_url._default_resolve", _public)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"access_token": "t"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        kwargs = dict(
            server_id="s", client_id="c", client_secret="x", subject_token="y", client=client
        )
        with pytest.raises(TokenExchangeError, match="http://idp.example.com/token"):
            await exchange_access_token(endpoint="http://idp.example.com/token", **kwargs)
        assert calls == []
        assert (
            await exchange_access_token(endpoint="https://idp.example.com/token", **kwargs) == "t"
        )
        assert (
            await exchange_access_token(
                endpoint="http://127.0.0.1:9000/token", allow_private_networks=True, **kwargs
            )
            == "t"
        )


@pytest.mark.parametrize("field", ["token", "client_secret"])
def test_mcp_client_credentials_token_url_requires_https(field):
    query = "?client_id=c&client_secret=secret://env-file/a#B"
    with pytest.raises(ValidationError, match="http://idp.example.com/token"):
        McpServerSettings(
            id="s",
            url="https://mcp.example.com",
            **{field: "secret://oauth/http://idp.example.com/token" + query},
        )
    McpServerSettings(
        id="s",
        url="https://mcp.example.com",
        **{field: "secret://oauth/https://idp.example.com/token" + query},
    )


def test_mcp_egress_honors_host_port_allowlist(monkeypatch):
    from daari.providers.mcp_egress import McpEgressProvider, McpServerConfig

    monkeypatch.setattr("daari.security.egress_url._default_resolve", _public)
    settings = Settings()
    server = McpServerConfig(id="s", url="https://mcp.example.com:8443/rpc")
    provider = McpEgressProvider(server, settings=settings)
    with pytest.raises(EgressUrlBlocked, match="8443"):
        provider._ensure_egress_url_allowed()
    settings.frontier.trusted_custom_hosts = ["mcp.example.com:8443"]
    provider._ensure_egress_url_allowed()
    monkeypatch.setattr("daari.security.egress_url._default_resolve", _private)
    with pytest.raises(EgressUrlBlocked, match="blocked address"):
        provider._ensure_egress_url_allowed()
