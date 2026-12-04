"""RFC 9111 Cache-Control request directives for on-box caches (#2419)."""

from __future__ import annotations

from typing import Any


def parse_cache_control(raw: str | None) -> tuple[bool, bool]:
    """Return ``(no_cache, no_store)`` from a Cache-Control request header.

    Comma-separated directives; unknown tokens ignored. ``no-store`` and
    ``no-cache`` may both be true when both appear.
    """
    if not raw or not str(raw).strip():
        return False, False
    no_cache = False
    no_store = False
    for part in str(raw).split(","):
        token = part.strip().lower()
        if not token:
            continue
        # Drop optional parameters (``no-cache=field``).
        name = token.split("=", 1)[0].strip()
        if name == "no-cache":
            no_cache = True
        elif name == "no-store":
            no_store = True
    return no_cache, no_store


def apply_cache_control_headers(
    meta: Any,
    *,
    cache_control: str | None,
    x_daari_no_cache: str | None,
) -> Any:
    """Stamp RequestMeta from Cache-Control and legacy X-Daari-No-Cache."""
    legacy = str(x_daari_no_cache or "").strip().lower() in {"true", "1", "yes"}
    cc_no_cache, cc_no_store = parse_cache_control(cache_control)
    if legacy:
        meta.no_cache = True
    if cc_no_cache:
        meta.cache_control_no_cache = True
    if cc_no_store:
        meta.cache_control_no_store = True
    return meta
