"""OAuth secret://oauth extra_token_params merge (#2512)."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest

from daari.security.secret_refs import (
    SecretRefError,
    clear_registered_secrets,
    parse_oauth_ref,
    resolve_secret_ref,
)
from tests.unit.test_secret_refs_oauth import CLIENT_SECRET, TOKEN_URL, TokenServer, _ref


@pytest.fixture(autouse=True)
def _fresh_registry():
    clear_registered_secrets()
    yield
    clear_registered_secrets()


@pytest.fixture
def secret_env(tmp_path):
    env = tmp_path / "idp.env"
    env.write_text(f"IDP_SECRET={CLIENT_SECRET}\n", encoding="utf-8")
    return f"secret://env-file/{env}#IDP_SECRET"


def test_parse_extra_token_params_json(secret_env):
    payload = quote(json.dumps({"tenant": "acme", "requested_token_type": "urn:pop"}))
    grant = parse_oauth_ref(
        _ref(secret_env, extra_token_params=payload)[len("secret://oauth/") :],
        "ref",
    )
    assert dict(grant.extra_token_params) == {
        "tenant": "acme",
        "requested_token_type": "urn:pop",
    }


def test_parse_extra_dot_keys(secret_env):
    remainder = (
        f"{TOKEN_URL}?client_id=daari-svc&client_secret={secret_env}"
        "&extra.tenant=acme&extra.audience_hint=prod"
    )
    grant = parse_oauth_ref(remainder, "ref")
    assert dict(grant.extra_token_params) == {
        "tenant": "acme",
        "audience_hint": "prod",
    }


def test_parse_rejects_reserved_extra_keys(secret_env):
    for key in ("grant_type", "client_id", "client_secret"):
        payload = quote(json.dumps({key: "evil"}))
        with pytest.raises(SecretRefError, match="cannot override"):
            parse_oauth_ref(
                _ref(secret_env, extra_token_params=payload)[len("secret://oauth/") :],
                "ref",
            )


def test_parse_rejects_non_string_extra_values(secret_env):
    payload = quote(json.dumps({"tenant": 123}))
    with pytest.raises(SecretRefError, match="string"):
        parse_oauth_ref(
            _ref(secret_env, extra_token_params=payload)[len("secret://oauth/") :],
            "ref",
        )


def test_omit_extra_keeps_scope_audience_resource(secret_env):
    server = TokenServer()
    resolve_secret_ref(
        _ref(
            secret_env,
            scope="llm.invoke",
            audience="https://api.openai.com",
            resource="urn:r",
        ),
        transport=server.transport,
    )
    assert server.form() == {
        "grant_type": "client_credentials",
        "scope": "llm.invoke",
        "audience": "https://api.openai.com",
        "resource": "urn:r",
    }


def test_mint_merges_extra_token_params(secret_env):
    server = TokenServer()
    payload = quote(json.dumps({"tenant": "acme", "resource_indicator": "https://api"}))
    resolve_secret_ref(
        _ref(secret_env, scope="llm.invoke", extra_token_params=payload),
        transport=server.transport,
    )
    form = server.form()
    assert form["grant_type"] == "client_credentials"
    assert form["scope"] == "llm.invoke"
    assert form["tenant"] == "acme"
    assert form["resource_indicator"] == "https://api"
    assert "client_secret" not in form
