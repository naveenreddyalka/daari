"""SSRF / private-network guards for outbound MCP (and similar) URLs (#1214)."""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlparse

ALLOWED_SCHEMES = frozenset({"http", "https"})
TRUSTED_CUSTOM_HOSTS_ENV = "TRUSTED_CUSTOM_HOSTS"
DEFAULT_PORTS = frozenset({80, 443})
_SCHEME_PORTS = {"http": 80, "https": 443}

# Extra cloud metadata / link-local ranges not always covered by is_link_local alone.
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fd00:ec2::/32"),  # AWS IMDS IPv6
)


class EgressUrlBlocked(ValueError):
    """Raised when an egress URL fails SSRF / private-network checks."""


Resolver = Callable[[str], Sequence[str]]


def _default_resolve(host: str) -> Sequence[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addrs: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip = str(sockaddr[0])
        if ip not in seen:
            seen.add(ip)
            addrs.append(ip)
    return addrs


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    for network in _BLOCKED_NETWORKS:
        if ip in network:
            return True
    return False


def resolve_trusted_custom_hosts(
    configured: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Merge config ``frontier.trusted_custom_hosts`` and ``TRUSTED_CUSTOM_HOSTS`` env (#2529)."""
    seen: set[str] = set()
    merged: list[str] = []
    env_raw = os.environ.get(TRUSTED_CUSTOM_HOSTS_ENV, "")
    env_items = [item for item in env_raw.split(",") if item.strip()] if env_raw else []
    for raw in (*(configured or ()), *env_items):
        host = str(raw or "").strip().lower().rstrip(".")
        if host and host not in seen:
            seen.add(host)
            merged.append(host)
    return tuple(merged)


def _split_host_entry(entry: str) -> tuple[str, int | None]:
    """Split an allowlist entry into ``(host, port)``; port is None for host-only."""
    value = str(entry or "").strip().lower()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        if rest.startswith(":") and rest[1:].isdigit():
            return host.rstrip("."), int(rest[1:])
        return (host.rstrip(".") if not rest else value), None
    if value.count(":") == 1:
        host, _, port = value.partition(":")
        if port.isdigit():
            return host.rstrip("."), int(port)
    return value.rstrip("."), None


def is_trusted_custom_host(
    host: str,
    trusted_custom_hosts: Sequence[str] | None = None,
    *,
    port: int | None = None,
) -> bool:
    """Exact lowercase match against the custom-host allowlist (#2529, #2781).

    A host-only entry covers the default ports 80/443; a ``host:port`` entry
    covers only that port. ``port=None`` means a default port.
    """
    if not trusted_custom_hosts:
        return False
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized:
        return False
    for item in trusted_custom_hosts:
        entry_host, entry_port = _split_host_entry(item)
        if entry_host != normalized:
            continue
        if entry_port is None:
            if port is None or port in DEFAULT_PORTS:
                return True
        elif port is not None and entry_port == port:
            return True
    return False


_PORT_ALLOWLIST: ContextVar[tuple[str, ...]] = ContextVar("egress_port_allowlist", default=())


@contextmanager
def port_allowlist_from(settings: object | None = None) -> Iterator[None]:
    """Let ``host:port`` allowlist entries unlock ports without bypassing address checks."""
    frontier = getattr(settings, "frontier", None)
    entries = resolve_trusted_custom_hosts(getattr(frontier, "trusted_custom_hosts", None))
    token = _PORT_ALLOWLIST.set(entries)
    try:
        yield
    finally:
        _PORT_ALLOWLIST.reset(token)


def _is_loopback_host(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    if lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def validate_oauth_url(url: str, *, kind: str = "authorization") -> None:
    """Require https for OAuth authorization/token/registration URLs (#2781).

    Plain http is accepted only for loopback hosts used in local development.
    """
    raw = (url or "").strip()
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip()
    if host and (scheme == "https" or (scheme == "http" and _is_loopback_host(host))):
        return
    raise EgressUrlBlocked(
        f"OAuth {kind} URL '{raw}' must use https (http is allowed only for loopback hosts)"
    )


def validate_egress_url(
    url: str,
    *,
    allow_private_networks: bool = False,
    trusted_custom_hosts: Sequence[str] | None = None,
    resolver: Resolver | None = None,
    skip_dns_for_non_ip: bool = False,
) -> None:
    """Raise EgressUrlBlocked unless *url* is a safe http(s) egress target.

    By default link-local, loopback, RFC1918, and cloud metadata addresses are
    rejected after DNS resolution (every A/AAAA). Lab setups may pass
    ``allow_private_networks=True``; exact custom hostnames may be allowlisted
    via ``trusted_custom_hosts`` (#2529). Non-default ports need an exact
    ``host:port`` entry in ``trusted_custom_hosts`` or ``port_allowlist_from``
    (#2781).
    """
    raw = (url or "").strip()
    if not raw:
        raise EgressUrlBlocked("egress URL is empty")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise EgressUrlBlocked(
            f"egress URL scheme '{scheme or '(none)'}' not allowed (use http or https)"
        )
    host = (parsed.hostname or "").strip()
    if not host:
        raise EgressUrlBlocked("egress URL host is empty")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise EgressUrlBlocked(f"egress URL host '{host}' has an invalid port") from exc
    port = _SCHEME_PORTS[scheme] if explicit_port is None else explicit_port

    if is_trusted_custom_host(host, trusted_custom_hosts, port=port):
        return

    def check_port() -> None:
        if allow_private_networks or port in DEFAULT_PORTS:
            return
        if is_trusted_custom_host(host, _PORT_ALLOWLIST.get(), port=port):
            return
        entry = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        raise EgressUrlBlocked(
            f"egress URL port {port} on host '{host}' is not allowed; add '{entry}' to "
            "frontier.trusted_custom_hosts (or TRUSTED_CUSTOM_HOSTS) if intentional"
        )

    lowered = host.lower().rstrip(".")
    if any(_split_host_entry(item)[0] == lowered for item in trusted_custom_hosts or ()):
        check_port()
    if not allow_private_networks and (
        lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".localhost")
    ):
        raise EgressUrlBlocked(
            f"egress URL host '{host}' targets blocked loopback address; add to "
            "frontier.trusted_custom_hosts (or TRUSTED_CUSTOM_HOSTS) if intentional"
        )

    resolve = resolver or _default_resolve
    try:
        ipaddress.ip_address(host)
        candidates = [host]
    except ValueError:
        if skip_dns_for_non_ip:
            check_port()
            return
        try:
            candidates = list(resolve(host))
        except OSError as exc:
            raise EgressUrlBlocked(f"egress URL host '{host}' could not be resolved: {exc}") from exc
        if not candidates:
            raise EgressUrlBlocked(f"egress URL host '{host}' resolved to no addresses")

    if allow_private_networks:
        return

    for addr in candidates:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise EgressUrlBlocked(f"egress URL resolved to invalid address '{addr}'") from exc
        if _is_blocked_ip(ip):
            raise EgressUrlBlocked(
                f"egress URL host '{host}' resolves to blocked address {ip} "
                "(private/loopback/link-local/metadata); set "
                "frontier.trusted_custom_hosts / TRUSTED_CUSTOM_HOSTS or "
                "integrations.mcp_egress.allow_private_networks: true for lab use"
            )
    check_port()
