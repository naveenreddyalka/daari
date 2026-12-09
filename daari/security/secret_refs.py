"""secret:// reference resolution (issue #288, refresh #1204).

Secrets in config (frontier keys, org tokens, Redis/Postgres URLs) may be
written as `secret://` URIs instead of plaintext:

- ``secret://env-file/<path>#<KEY>``    — KEY=VALUE line in a root-only file
- ``secret://exec/<command>``           — stdout of an operator command
                                          (covers `op read`, `vault kv get`,
                                          `aws secretsmanager` without daari
                                          knowing any vault SDK)
- ``secret://keychain/<service>/<account>`` — macOS `security` /
                                          Linux `secret-tool`
- ``secret://oauth/<token-url>?client_id=…&client_secret=<secret-ref>``
                                        — RFC 6749 client-credentials grant
                                          (#321); the access token is cached
                                          until expiry minus a margin and
                                          re-minted lazily on the next read

Boot resolution shells out — deliberately no `keyring` dependency (AGENTS.md
hard limit on new runtime deps). Failures at startup are fatal and name the
ref, never the value. Resolved values are registered so gateway logs can
redact any accidental echo.

Non-oauth refs refresh when ``secrets.refresh_ttl_seconds`` > 0 (default 300):
they resolve to a `RefreshableSecret` cached until the TTL elapses (env-file
also invalidates on source mtime change). TTL 0 keeps boot-only plain strings.
OAuth tokens always refresh near expiry. Call sites that hold a credential
across requests pass it through `current_secret()` right before use.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit, unquote

import httpx
from pydantic import BaseModel

SECRET_SCHEME = "secret://"
REDACTED = "[redacted]"
OAUTH_SCHEME = "oauth"
OAUTH_DEFAULT_REFRESH_MARGIN_SECONDS = 60.0
# RFC 6749 §5.1 only RECOMMENDS `expires_in`; a token server that omits it gets
# a conservative lifetime rather than a token we would never refresh.
OAUTH_DEFAULT_EXPIRES_IN_SECONDS = 3600.0
OAUTH_TIMEOUT_SECONDS = 15.0
# Non-oauth refresh default (#1204); 0 = boot-only plain strings.
DEFAULT_STATIC_REFRESH_TTL_SECONDS = 300.0

Runner = Callable[[list[str]], str]
Clock = Callable[[], float]

# Values resolved this process, so logging paths can scrub them (issue #288).
_RESOLVED_SECRETS: set[str] = set()

# Tests swap these to point the token client at a mock transport / fake clock
# without threading parameters through every call site.
_default_transport: httpx.BaseTransport | None = None
_now: Clock = time.time
_static_refresh_ttl: float = DEFAULT_STATIC_REFRESH_TTL_SECONDS


@dataclass
class _CachedStaticSecret:
    value: RefreshableSecret
    expires_at: float
    source_mtime: float | None = None


_STATIC_SECRETS: dict[str, _CachedStaticSecret] = {}
_STATIC_LOCK = threading.Lock()


class SecretRefError(RuntimeError):
    """A secret:// ref failed to resolve. Messages name the ref, never the value."""


class RefreshableSecret(str):
    """A resolved secret that knows its ref, so it can be re-minted later.

    Behaves as a plain `str` everywhere (headers, f-strings, JSON); only
    `current_secret()` looks at `.ref`. Plain `__dict__` (no slots) keeps
    `copy.deepcopy` / pickle working for pydantic `model_copy(deep=True)`.
    """

    ref: str

    def __new__(cls, value: str, ref: str = "") -> RefreshableSecret:
        instance = super().__new__(cls, value)
        instance.ref = ref
        return instance


def is_secret_ref(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(SECRET_SCHEME)


def register_secret(value: str) -> None:
    if value:
        _RESOLVED_SECRETS.add(value)


def set_static_refresh_ttl(seconds: float) -> None:
    """Configure non-oauth refresh TTL. 0 disables (boot-only plain strings)."""
    global _static_refresh_ttl
    _static_refresh_ttl = max(0.0, float(seconds))


def get_static_refresh_ttl() -> float:
    return _static_refresh_ttl


def clear_static_cache() -> None:
    with _STATIC_LOCK:
        _STATIC_SECRETS.clear()


def clear_registered_secrets() -> None:
    _RESOLVED_SECRETS.clear()
    clear_oauth_cache()
    clear_static_cache()


def redact_secrets(text: str) -> str:
    """Scrub every registered secret value out of `text`."""
    for secret in _RESOLVED_SECRETS:
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


def _default_runner(argv: list[str]) -> str:
    completed = subprocess.run(
        argv, capture_output=True, text=True, check=True, timeout=30
    )
    return completed.stdout


def _resolve_env_file(remainder: str, ref: str) -> str:
    path_part, _, key = remainder.partition("#")
    if not path_part or not key:
        raise SecretRefError(
            f"malformed env-file ref {ref!r} — expected secret://env-file/<path>#<KEY>"
        )
    try:
        with open(path_part, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as exc:
        raise SecretRefError(f"cannot read env file for {ref!r}: {exc}") from exc
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        name, sep, value = stripped.partition("=")
        if sep and name.strip() == key:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    raise SecretRefError(f"key {key!r} not found in env file for {ref!r}")


def _resolve_exec(remainder: str, ref: str, runner: Runner) -> str:
    argv = shlex.split(remainder)
    if not argv:
        raise SecretRefError(f"malformed exec ref {ref!r} — no command given")
    try:
        output = runner(argv)
    except Exception as exc:
        # Never include exc output — a partially-printed secret must not leak.
        raise SecretRefError(
            f"command for {ref!r} failed ({type(exc).__name__}); "
            "run it manually to diagnose"
        ) from None
    return output


def _resolve_keychain(remainder: str, ref: str, runner: Runner, platform: str) -> str:
    parts = remainder.split("/")
    if len(parts) != 2 or not all(parts):
        raise SecretRefError(
            f"malformed keychain ref {ref!r} — expected secret://keychain/<service>/<account>"
        )
    service, account = parts
    if platform == "darwin":
        argv = ["security", "find-generic-password", "-s", service, "-a", account, "-w"]
    else:
        argv = ["secret-tool", "lookup", "service", service, "account", account]
    try:
        output = runner(argv)
    except Exception as exc:
        raise SecretRefError(
            f"keychain lookup for {ref!r} failed ({type(exc).__name__}); "
            f"check that {argv[0]!r} is installed and the entry exists"
        ) from None
    return output


# --- secret://oauth (#321) ---------------------------------------------------


# First-class / credential fields that extra_token_params must not override (#2512).
_OAUTH_RESERVED_FORM_KEYS = frozenset({"grant_type", "client_id", "client_secret"})


@dataclass(frozen=True)
class OAuthGrant:
    """Parsed `secret://oauth/<token-url>?…` ref. Never holds the secret value."""

    token_url: str
    client_id: str
    client_secret_ref: str
    scope: str | None
    audience: str | None
    resource: str | None
    auth: str  # "basic" (RFC 6749 §2.3.1 default) or "post" (credentials in body)
    refresh_margin: float
    # Extra string form fields merged into the token POST body (#2512).
    extra_token_params: tuple[tuple[str, str], ...] = ()

    @property
    def endpoint(self) -> str:
        """Token URL without its query, safe to put in error messages."""
        return self.token_url.split("?", 1)[0]


@dataclass
class _CachedToken:
    value: RefreshableSecret
    expires_at: float


_OAUTH_TOKENS: dict[str, _CachedToken] = {}
_OAUTH_LOCK = threading.Lock()


def clear_oauth_cache() -> None:
    with _OAUTH_LOCK:
        _OAUTH_TOKENS.clear()


def _query_value(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    if not values:
        return None
    value = values[-1].strip()
    return value or None


def _validate_extra_token_pair(
    key: str, value: Any, *, host: str
) -> tuple[str, str]:
    name = str(key).strip()
    if not name:
        raise SecretRefError(
            f"oauth ref for {host}: extra_token_params keys must be non-empty strings"
        )
    if name.lower() in _OAUTH_RESERVED_FORM_KEYS:
        raise SecretRefError(
            f"oauth ref for {host}: extra_token_params cannot override {name!r}"
        )
    if not isinstance(value, str):
        raise SecretRefError(
            f"oauth ref for {host}: extra_token_params[{name!r}] must be a string"
        )
    return name, value


def _parse_extra_token_params(
    query: dict[str, list[str]], *, host: str
) -> tuple[tuple[str, str], ...]:
    """Collect extras from JSON ``extra_token_params`` and ``extra.<name>`` keys."""
    out: dict[str, str] = {}
    raw_json = _query_value(query, "extra_token_params")
    if raw_json is not None:
        try:
            decoded = json.loads(unquote(raw_json))
        except json.JSONDecodeError as exc:
            raise SecretRefError(
                f"oauth ref for {host}: extra_token_params must be a JSON object"
            ) from exc
        if not isinstance(decoded, dict):
            raise SecretRefError(
                f"oauth ref for {host}: extra_token_params must be a JSON object"
            )
        for key, value in decoded.items():
            name, text = _validate_extra_token_pair(key, value, host=host)
            out[name] = text
    for key, values in query.items():
        if not key.startswith("extra."):
            continue
        name = key[len("extra.") :].strip()
        value = (values[-1] if values else "").strip()
        pair = _validate_extra_token_pair(name, value, host=host)
        out[pair[0]] = pair[1]
    return tuple(out.items())


def parse_oauth_ref(remainder: str, ref: str) -> OAuthGrant:
    """Parse `<token-url>?client_id=…&client_secret=<secret-ref>[&scope=…]
    [&audience=…][&resource=…][&auth=basic|post][&refresh_margin=<s>]
    [&extra_token_params=<json>][&extra.<name>=…]`.

    The client secret must itself be a secret:// ref (env-file / exec /
    keychain) so plaintext credentials never sit in config. Percent-encode a
    nested ref that contains `&`, `+` or spaces. ``extra_token_params`` is a
    JSON object of string→string fields merged into the token POST body
    (#2512); ``extra.<name>`` is the multi-key form of the same map.
    """
    token_url, _, query_string = remainder.partition("?")
    parts = urlsplit(token_url)
    if parts.scheme not in {"https", "http"} or not parts.netloc:
        raise SecretRefError(
            f"malformed oauth ref {ref!r} — expected "
            "secret://oauth/https://<idp>/token?client_id=<id>&client_secret=<secret-ref>"
        )
    query = parse_qs(query_string, keep_blank_values=True)
    client_id = _query_value(query, "client_id")
    client_secret = _query_value(query, "client_secret")
    if not client_id or not client_secret:
        raise SecretRefError(
            f"oauth ref {ref!r} needs both client_id and client_secret query parameters"
        )
    if not is_secret_ref(client_secret) or client_secret.startswith(f"{SECRET_SCHEME}{OAUTH_SCHEME}/"):
        raise SecretRefError(
            f"oauth ref for {parts.netloc!r} must supply client_secret as a "
            "secret://env-file, secret://exec or secret://keychain ref — never inline"
        )
    auth = (_query_value(query, "auth") or "basic").lower()
    if auth not in {"basic", "post"}:
        raise SecretRefError(f"oauth ref for {parts.netloc!r}: auth must be 'basic' or 'post'")
    margin_raw = _query_value(query, "refresh_margin")
    try:
        refresh_margin = (
            float(margin_raw) if margin_raw is not None else OAUTH_DEFAULT_REFRESH_MARGIN_SECONDS
        )
    except ValueError:
        raise SecretRefError(
            f"oauth ref for {parts.netloc!r}: refresh_margin must be a number of seconds"
        ) from None
    extras = _parse_extra_token_params(query, host=parts.netloc)
    return OAuthGrant(
        token_url=token_url,
        client_id=client_id,
        client_secret_ref=client_secret,
        scope=_query_value(query, "scope"),
        audience=_query_value(query, "audience"),
        resource=_query_value(query, "resource"),
        auth=auth,
        refresh_margin=max(0.0, refresh_margin),
        extra_token_params=extras,
    )


def _mint_oauth_token(
    grant: OAuthGrant,
    ref: str,
    *,
    runner: Runner,
    platform: str | None,
    transport: httpx.BaseTransport | None,
    clock: Clock,
) -> _CachedToken:
    # The client secret resolves through the ordinary resolvers, so its own
    # failures already name the nested ref and never the value.
    client_secret = resolve_secret_ref(
        grant.client_secret_ref, runner=runner, platform=platform, register=True
    )
    form: dict[str, str] = {"grant_type": "client_credentials"}
    for key, value in grant.extra_token_params:
        # Reserved keys already rejected at parse; skip defensively.
        if key.lower() in _OAUTH_RESERVED_FORM_KEYS:
            continue
        form[key] = value
    if grant.scope:
        form["scope"] = grant.scope
    if grant.audience:
        form["audience"] = grant.audience
    if grant.resource:
        form["resource"] = grant.resource
    headers = {"Accept": "application/json"}
    if grant.auth == "post":
        form["client_id"] = grant.client_id
        form["client_secret"] = client_secret
    else:
        basic = base64.b64encode(f"{grant.client_id}:{client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    requested_at = clock()
    try:
        with httpx.Client(transport=transport, timeout=OAUTH_TIMEOUT_SECONDS) as client:
            response = client.post(grant.token_url, data=form, headers=headers)
    except Exception as exc:
        raise SecretRefError(
            f"oauth token request to {grant.endpoint} failed ({type(exc).__name__})"
        ) from None
    if response.status_code < 200 or response.status_code >= 300:
        # Bodies can echo the request; only the status is safe to surface.
        raise SecretRefError(
            f"oauth token endpoint {grant.endpoint} returned HTTP {response.status_code}"
        )
    try:
        payload = response.json()
    except ValueError:
        raise SecretRefError(
            f"oauth token endpoint {grant.endpoint} returned a non-JSON body"
        ) from None
    access_token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(access_token, str) or not access_token.strip():
        raise SecretRefError(
            f"oauth token endpoint {grant.endpoint} returned no access_token"
        )
    expires_in = payload.get("expires_in", OAUTH_DEFAULT_EXPIRES_IN_SECONDS)
    try:
        lifetime = float(expires_in)
    except (TypeError, ValueError):
        lifetime = OAUTH_DEFAULT_EXPIRES_IN_SECONDS
    return _CachedToken(
        value=RefreshableSecret(access_token.strip(), ref),
        expires_at=requested_at + max(0.0, lifetime),
    )


def _resolve_oauth(
    remainder: str,
    ref: str,
    *,
    runner: Runner,
    platform: str | None,
    transport: httpx.BaseTransport | None,
    clock: Clock,
) -> RefreshableSecret:
    grant = parse_oauth_ref(remainder, ref)
    with _OAUTH_LOCK:
        cached = _OAUTH_TOKENS.get(ref)
        if cached is not None and clock() < cached.expires_at - grant.refresh_margin:
            return cached.value
        # Minting under the lock serialises concurrent refreshes so a burst of
        # requests at expiry yields one token request, not one per caller.
        minted = _mint_oauth_token(
            grant, ref, runner=runner, platform=platform, transport=transport, clock=clock
        )
        _OAUTH_TOKENS[ref] = minted
        return minted.value


def _env_file_mtime(remainder: str) -> float | None:
    path_part, _, _key = remainder.partition("#")
    if not path_part:
        return None
    try:
        return os.path.getmtime(path_part)
    except OSError:
        return None


def _static_cache_valid(
    ref: str, cached: _CachedStaticSecret, clock: Clock, scheme: str, remainder: str
) -> bool:
    if clock() >= cached.expires_at:
        return False
    if scheme == "env-file" and cached.source_mtime is not None:
        current = _env_file_mtime(remainder)
        if current is None or current != cached.source_mtime:
            return False
    return True


def _resolve_static_ref(
    scheme: str,
    remainder: str,
    ref: str,
    *,
    runner: Runner,
    platform: str | None,
    register: bool,
    clock: Clock,
) -> str:
    """Resolve env-file/exec/keychain, optionally caching as RefreshableSecret."""
    ttl = _static_refresh_ttl
    if ttl > 0:
        with _STATIC_LOCK:
            cached = _STATIC_SECRETS.get(ref)
            if cached is not None and _static_cache_valid(
                ref, cached, clock, scheme, remainder
            ):
                if register:
                    register_secret(cached.value)
                return cached.value

    if scheme == "env-file":
        value = _resolve_env_file(remainder, ref)
        mtime = _env_file_mtime(remainder)
    elif scheme == "exec":
        value = _resolve_exec(remainder, ref, runner)
        mtime = None
    else:
        value = _resolve_keychain(remainder, ref, runner, platform or sys.platform)
        mtime = None

    value = value.strip()
    if not value:
        raise SecretRefError(f"{ref!r} resolved to an empty value")

    if ttl <= 0:
        if register:
            register_secret(value)
        return value

    wrapped = RefreshableSecret(value, ref)
    with _STATIC_LOCK:
        # Re-check after resolving so concurrent refreshers share one value.
        cached = _STATIC_SECRETS.get(ref)
        if cached is not None and _static_cache_valid(
            ref, cached, clock, scheme, remainder
        ):
            if register:
                register_secret(cached.value)
            return cached.value
        _STATIC_SECRETS[ref] = _CachedStaticSecret(
            value=wrapped,
            expires_at=clock() + ttl,
            source_mtime=mtime,
        )
    if register:
        register_secret(wrapped)
    return wrapped


def resolve_secret_ref(
    ref: str,
    *,
    runner: Runner | None = None,
    platform: str | None = None,
    register: bool = True,
    transport: httpx.BaseTransport | None = None,
    clock: Clock | None = None,
) -> str:
    """Resolve one secret:// URI to its value. Fatal on any failure.

    `register=False` is for verification passes (doctor) that must not add
    values to the process-wide redaction registry.
    """
    active_runner = runner if runner is not None else _default_runner
    remainder = ref[len(SECRET_SCHEME) :]
    scheme, _, rest = remainder.partition("/")
    tick = clock or _now
    if scheme in {"env-file", "exec", "keychain"}:
        return _resolve_static_ref(
            scheme,
            rest,
            ref,
            runner=active_runner,
            platform=platform,
            register=register,
            clock=tick,
        )
    if scheme == OAUTH_SCHEME:
        token = _resolve_oauth(
            rest,
            ref,
            runner=active_runner,
            platform=platform,
            transport=transport if transport is not None else _default_transport,
            clock=tick,
        )
        if register:
            register_secret(token)
        return token
    raise SecretRefError(
        f"unknown secret ref scheme in {ref!r} — "
        "supported: env-file, exec, keychain, oauth"
    )


def current_secret(value: str | None) -> str | None:
    """Return the up-to-date value for a resolved secret.

    Plain strings pass through untouched. A `RefreshableSecret` (oauth or
    TTL-cached static ref) is re-resolved through its cache — network/exec only
    when the cached entry is stale (oauth near expiry; static past TTL or
    env-file mtime change). Raises SecretRefError if the refresh fails — a
    stale credential must not be sent as if it were valid.
    """
    if not isinstance(value, RefreshableSecret) or not value.ref:
        return value
    return resolve_secret_ref(value.ref)


def iter_secret_refs(model: BaseModel) -> list[tuple[str, str]]:
    """All (dotted config path, ref) pairs whose value is a secret:// URI."""
    found: list[tuple[str, str]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, BaseModel):
            for name in type(node).model_fields:
                walk(getattr(node, name), f"{path}.{name}" if path else name)
        elif isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}[{key!r}]")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif is_secret_ref(node):
            found.append((path, node))

    walk(model, "")
    return found


def resolve_settings_secrets(
    settings: BaseModel,
    *,
    runner: Runner | None = None,
    platform: str | None = None,
) -> list[str]:
    """Resolve every secret:// value in `settings` in place at startup.

    Applies ``settings.secrets.refresh_ttl_seconds`` when present (default
    300s). Returns the list of resolved refs. Raises SecretRefError naming the
    config path and ref on the first failure — a daemon must not start
    half-keyed.
    """
    secrets_cfg = getattr(settings, "secrets", None)
    ttl = getattr(secrets_cfg, "refresh_ttl_seconds", DEFAULT_STATIC_REFRESH_TTL_SECONDS)
    set_static_refresh_ttl(float(ttl))
    active_runner = runner if runner is not None else _default_runner

    resolved: list[str] = []

    def resolve(ref: str, path: str) -> str:
        try:
            value = resolve_secret_ref(ref, runner=active_runner, platform=platform)
        except SecretRefError as exc:
            raise SecretRefError(f"config {path}: {exc}") from None
        resolved.append(ref)
        return value

    def walk(node: Any, path: str) -> None:
        if isinstance(node, BaseModel):
            for name in type(node).model_fields:
                child_path = f"{path}.{name}" if path else name
                value = getattr(node, name)
                if is_secret_ref(value):
                    object.__setattr__(node, name, resolve(value, child_path))
                else:
                    walk(value, child_path)
        elif isinstance(node, dict):
            for key, value in node.items():
                child_path = f"{path}[{key!r}]"
                if is_secret_ref(value):
                    node[key] = resolve(value, child_path)
                else:
                    walk(value, child_path)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                child_path = f"{path}[{index}]"
                if is_secret_ref(value):
                    node[index] = resolve(value, child_path)
                else:
                    walk(value, child_path)

    walk(settings, "")
    return resolved
