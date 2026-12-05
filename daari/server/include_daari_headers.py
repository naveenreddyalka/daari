"""ASGI middleware to omit X-Daari-* response headers (#2427).

LiteLLM parity for ``include_litellm_headers``: when
``server.include_daari_headers`` is false, strip every ``x-daari-*`` header
(case-insensitive) from success, stream, and error responses. Status, body,
and non-daari headers stay untouched. Ledger / Prometheus / request log are
unaffected — this only changes the wire to clients.
"""

from __future__ import annotations

from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

_DAARI_PREFIX = b"x-daari-"


def strip_daari_response_headers(
    headers: list[tuple[bytes, bytes]],
) -> list[tuple[bytes, bytes]]:
    """Drop ``x-daari-*`` (any case) from an ASGI header list."""
    return [(key, value) for key, value in headers if not key.lower().startswith(_DAARI_PREFIX)]


class OmitDaariHeadersMiddleware:
    """Strip outbound ``x-daari-*`` headers when the operator dial is off."""

    def __init__(self, app: ASGIApp, *, enabled: bool) -> None:
        self.app = app
        # enabled=True means include headers (default). Strip when False.
        self._strip = not enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._strip:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                message = {
                    **message,
                    "headers": strip_daari_response_headers(headers),
                }
            await send(message)

        await self.app(scope, receive, send_wrapper)


def install_omit_daari_headers(app: Any, settings: Any) -> None:
    include = bool(getattr(getattr(settings, "server", None), "include_daari_headers", True))
    app.add_middleware(OmitDaariHeadersMiddleware, enabled=include)
