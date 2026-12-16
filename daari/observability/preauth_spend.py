"""Skip usage/spend writes for refusals that never authenticated (#2563)."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_preauth_refusal: ContextVar[bool] = ContextVar("daari_preauth_refusal", default=False)


def bind_preauth_refusal(active: bool = False) -> Token:
    return _preauth_refusal.set(bool(active))


def reset_preauth_refusal(token: Token) -> None:
    _preauth_refusal.reset(token)


def mark_preauth_refusal(request: Any | None = None) -> Token:
    if request is not None:
        try:
            request.state.preauth_refusal = True
        except Exception:
            pass
    return _preauth_refusal.set(True)


def is_preauth_refusal() -> bool:
    return bool(_preauth_refusal.get())
