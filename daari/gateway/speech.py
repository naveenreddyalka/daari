"""POST /v1/audio/speech — local-first OpenAI-compatible TTS (#847, #1888, #1909).

``input_references`` is OpenRouter-shaped stateless voice cloning. Backends that
do not advertise cloning get 400; supported backends receive inline bytes or a
URL, and client URLs are not forwarded to inline providers.
"""

from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from daari.gateway.client_errors import request_deadline_response, summarize_upstream_failure
from daari.gateway.disconnect import ClientDisconnected, await_unless_disconnected
from daari.gateway.request_log import log_gateway_event
from daari.router.deadline import (
    RequestDeadlineExceeded,
    aiter_with_ttft_deadline,
    bind_request_deadline,
    deadline_active,
    deadline_bounded_stream,
    nonstream_timeout,
    parse_deadline_ms,
    resolve_deadline_seconds,
)

_UNAVAILABLE = (
    "No local text-to-speech backend is configured. Set tts.base_url to an "
    "OpenAI-compatible server (the API root, including /v1)."
)

# OpenAI common voice ids → Ollama Phonon / Gradium catalog (#1909).
_OPENAI_TO_PHONON: dict[str, str] = {
    "alloy": "Zoey",
    "ash": "Easton",
    "ballad": "Easton",
    "coral": "Freya",
    "echo": "Easton",
    "fable": "Freya",
    "onyx": "Easton",
    "nova": "Zoey",
    "sage": "Easton",
    "shimmer": "Freya",
    "verse": "Zoey",
}

# Fallback when Ollama /api/show is unreachable (0.40.11+ ships a fuller catalog).
_PHONON_FALLBACK_VOICES: tuple[str, ...] = ("default", "Zoey", "Easton", "Freya")

_CONTENT_TYPES = {
    "mp3": "audio/mpeg",
    "opus": "audio/opus",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
}

# Ollama Phonon accepts wav (default) and pcm only; other OpenAI formats → 400.
_PHONON_RESPONSE_FORMATS = frozenset({"wav", "pcm"})


def coerce_phonon_response_format(response_format: str) -> str:
    """Map OpenAI TTS formats onto Phonon-supported ``wav`` / ``pcm`` (#1952)."""
    fmt = (response_format or "").strip().lower() or "wav"
    if fmt in _PHONON_RESPONSE_FORMATS:
        return fmt
    return "wav"


# OpenRouter stateless voice-clone limits (inline 20 MiB base64 / 15 MiB decoded).
MAX_REFERENCE_BYTES = 15 * 1024 * 1024
MAX_REFERENCE_B64_CHARS = 20 * 1024 * 1024
MAX_REFERENCE_URL_CHARS = 2048
MAX_TRANSCRIPT_CHARS = 10_000
_IMAGE_MIMES = frozenset({"image/jpeg", "image/jpg", "image/png", "image/webp"})
_AUDIO_EXTENSIONS = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".mpeg": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".pcm": "audio/pcm",
}
_IMAGE_EXTENSIONS = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


class SpeechRequestError(ValueError):
    """Client-visible speech request failure (400 or 413)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class SpeechCloneCapabilities:
    """Resolved clone flags for the configured TTS backend."""

    supports_voice_cloning: bool
    supports_multiple_audio_references: bool
    supports_image_reference: bool
    reference_forward: str


def resolve_speech_clone_capabilities(settings: Any) -> SpeechCloneCapabilities:
    """Flags for the configured TTS root.

    Local servers stay off until ``tts.supports_*`` is set. An OpenRouter root
    is the frontier twin: it accepts clips, multiple clips, and one image, and
    references are always inlined so the provider never sees the client URL.
    """
    tts = getattr(settings, "tts", None)
    base = str(getattr(tts, "base_url", "") or "")
    forward = str(getattr(tts, "reference_forward", "inline") or "inline").strip().lower()
    if forward not in {"inline", "url"}:
        forward = "inline"
    cloning = bool(getattr(tts, "supports_voice_cloning", False))
    multiple = bool(getattr(tts, "supports_multiple_audio_references", False))
    image = bool(getattr(tts, "supports_image_reference", False))
    from daari.gateway.provider_prefs import is_openrouter_base

    if is_openrouter_base(base):
        cloning = True
        multiple = True
        image = True
        forward = "inline"
    elif multiple:
        cloning = True
    return SpeechCloneCapabilities(
        supports_voice_cloning=cloning,
        supports_multiple_audio_references=multiple,
        supports_image_reference=image,
        reference_forward=forward,
    )


def speech_clone_capabilities_payload(settings: Any) -> dict[str, Any]:
    """Static clone capability object until speech models land on ``/v1/models``."""
    caps = resolve_speech_clone_capabilities(settings)
    return {
        "supports_voice_cloning": caps.supports_voice_cloning,
        "supports_multiple_audio_references": caps.supports_multiple_audio_references,
        "supports_image_reference": caps.supports_image_reference,
        "reference_forward": caps.reference_forward,
    }


def parse_input_references(raw: Any) -> list[dict[str, Any]] | None:
    """Normalize OpenRouter ``input_references``.

    ``None`` and ``[]`` mean no references. Raises ``SpeechRequestError`` on a
    shape this gateway will not forward.
    """
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise SpeechRequestError(400, "input_references must be an array")
    if len(raw) == 0:
        return None
    parts = [_parse_reference_part(item) for item in raw]
    _check_reference_shape(parts)
    return parts


def enforce_speech_clone_capabilities(
    parts: list[dict[str, Any]],
    caps: SpeechCloneCapabilities,
) -> None:
    """Refuse references the resolved backend cannot honor. Never drop them."""
    audio = sum(1 for part in parts if part["type"] == "input_audio")
    images = sum(1 for part in parts if part["type"] == "image_url")
    if audio and not caps.supports_voice_cloning:
        raise SpeechRequestError(
            400,
            "input_references requires a TTS backend with supports_voice_cloning. "
            "This backend does not accept reference audio; omit input_references "
            "or enable tts.supports_voice_cloning on a server that accepts clips. "
            "OpenRouter base URLs advertise cloning and forward inline bytes.",
        )
    if audio > 1 and not caps.supports_multiple_audio_references:
        raise SpeechRequestError(
            400,
            "input_references includes multiple input_audio clips, but this TTS "
            "backend does not advertise supports_multiple_audio_references.",
        )
    if images and not caps.supports_image_reference:
        raise SpeechRequestError(
            400,
            "input_references image_url requires supports_image_reference. "
            "This TTS backend does not accept an image reference.",
        )


async def materialize_input_references(
    parts: list[dict[str, Any]],
    *,
    forward: str,
    timeout: float,
) -> list[dict[str, Any]]:
    """Return parts safe to put on the upstream speech body.

    ``url`` keeps client URLs. ``inline`` downloads them and forwards base64
    only, so a provider that expects bytes never sees the client URL.
    """
    mode = forward if forward in {"inline", "url"} else "inline"
    if mode == "url":
        return parts
    rendered: list[dict[str, Any]] = []
    for part in parts:
        rendered.append(await _inline_reference_part(part, timeout=timeout))
    return rendered


def _parse_reference_part(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise SpeechRequestError(400, "input_references parts must be objects")
    kind = item.get("type")
    if kind == "input_audio":
        return _parse_audio_reference(item)
    if kind == "text":
        return {"type": "text", "text": _parse_transcript(item.get("text"))}
    if kind == "image_url":
        return _parse_image_reference(item)
    raise SpeechRequestError(
        400,
        "input_references part type must be input_audio, text, or image_url",
    )


def _parse_transcript(value: Any) -> str:
    if not isinstance(value, str):
        raise SpeechRequestError(400, "input_references text transcript must be a string")
    if len(value) > MAX_TRANSCRIPT_CHARS:
        raise SpeechRequestError(
            400,
            "input_references text transcript exceeds 10000 characters",
        )
    return value


def _parse_audio_reference(item: dict[str, Any]) -> dict[str, Any]:
    body = item.get("input_audio")
    if not isinstance(body, dict):
        raise SpeechRequestError(400, "input_audio part requires an input_audio object")
    has_data = body.get("data") is not None
    has_url = body.get("url") is not None
    if has_data == has_url:
        raise SpeechRequestError(400, "input_audio must set exactly one of data or url")
    audio: dict[str, Any]
    if has_data:
        data = body.get("data")
        if not isinstance(data, str) or not data.strip():
            raise SpeechRequestError(400, "input_audio.data must be a base64 string")
        audio = {"data": _validate_inline_audio(data)}
    else:
        url = body.get("url")
        if not isinstance(url, str):
            raise SpeechRequestError(400, "input_audio.url must be a string")
        audio = {"url": _validate_reference_url(url)}
    fmt = body.get("format")
    if fmt is not None:
        if not isinstance(fmt, str) or not fmt.strip():
            raise SpeechRequestError(400, "input_audio.format must be a string")
        audio["format"] = fmt.strip().lower()
    return {"type": "input_audio", "input_audio": audio}


def _parse_image_reference(item: dict[str, Any]) -> dict[str, Any]:
    body = item.get("image_url")
    if not isinstance(body, dict):
        raise SpeechRequestError(400, "image_url part requires an image_url object")
    url = body.get("url")
    if not isinstance(url, str) or not url.strip():
        raise SpeechRequestError(400, "image_url.url must be a string")
    text = url.strip()
    if text.lower().startswith("data:"):
        mime, payload = _split_inline_payload(text)
        if mime not in _IMAGE_MIMES:
            raise SpeechRequestError(400, "image reference must be JPEG, PNG, or WebP")
        _decode_limited(payload)
        return {"type": "image_url", "image_url": {"url": text}}
    return {"type": "image_url", "image_url": {"url": _validate_reference_url(text)}}


def _check_reference_shape(parts: list[dict[str, Any]]) -> None:
    audio_at = [index for index, part in enumerate(parts) if part["type"] == "input_audio"]
    image_count = sum(1 for part in parts if part["type"] == "image_url")
    if len(audio_at) > 3:
        raise SpeechRequestError(400, "input_references accepts at most three input_audio parts")
    if image_count > 1:
        raise SpeechRequestError(400, "input_references accepts at most one image_url part")
    if not audio_at and image_count == 0:
        raise SpeechRequestError(
            400,
            "input_references requires an input_audio clip or an image_url",
        )
    texts = [part for part in parts if part["type"] == "text"]
    if len(audio_at) <= 1:
        if len(texts) > 1:
            raise SpeechRequestError(
                400,
                "a single input_audio clip accepts at most one text transcript",
            )
        if texts and not audio_at:
            raise SpeechRequestError(
                400,
                "a text transcript must accompany an input_audio clip",
            )
        return
    index = 0
    while index < len(parts):
        part = parts[index]
        if part["type"] == "text":
            raise SpeechRequestError(
                400,
                "with multiple input_audio clips, each text transcript must "
                "immediately follow its clip",
            )
        if (
            part["type"] == "input_audio"
            and index + 1 < len(parts)
            and parts[index + 1]["type"] == "text"
        ):
            index += 2
            continue
        index += 1


def _validate_reference_url(url: str) -> str:
    text = url.strip()
    if len(text) > MAX_REFERENCE_URL_CHARS:
        raise SpeechRequestError(400, "input reference URL exceeds 2048 characters")
    parsed = urlparse(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise SpeechRequestError(400, "input reference URL must be an http(s) URL")
    return text


def _validate_inline_audio(value: str) -> str:
    text = value.strip()
    if text.lower().startswith(("http://", "https://")):
        raise SpeechRequestError(
            400,
            "input_audio.data must be base64; put http(s) URLs in input_audio.url",
        )
    mime, payload = _split_inline_payload(text)
    if mime is not None and mime != "application/octet-stream" and not mime.startswith("audio/"):
        raise SpeechRequestError(400, "input_audio data URI must use an audio/* media type")
    _decode_limited(payload)
    return text


def _split_inline_payload(text: str) -> tuple[str | None, str]:
    if not text.lower().startswith("data:"):
        return None, text
    header, sep, data = text.partition(",")
    if not sep or ";base64" not in header.lower():
        raise SpeechRequestError(400, "input reference data URI must be base64-encoded")
    mime = header[5:].split(";", 1)[0].strip().lower()
    return (mime or None), data


def _decode_limited(payload: str) -> bytes:
    compact = "".join(payload.split())
    if len(compact) > MAX_REFERENCE_B64_CHARS:
        raise SpeechRequestError(400, "inline input reference exceeds 20 MiB of base64")
    pad = (-len(compact)) % 4
    try:
        decoded = base64.b64decode(compact + ("=" * pad), validate=True)
    except ValueError as exc:
        raise SpeechRequestError(400, "input reference data is not valid base64") from exc
    if len(decoded) > MAX_REFERENCE_BYTES:
        raise SpeechRequestError(400, "inline input reference exceeds 15 MiB decoded")
    if not decoded:
        raise SpeechRequestError(400, "input reference data is empty")
    return decoded


async def _inline_reference_part(part: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    if part["type"] == "text":
        return {"type": "text", "text": part["text"]}
    if part["type"] == "input_audio":
        audio = dict(part["input_audio"])
        url = audio.get("url")
        if isinstance(url, str):
            audio.pop("url", None)
            audio["data"] = await _download_reference_as_data_uri(url, kind="audio", timeout=timeout)
        return {"type": "input_audio", "input_audio": audio}
    image = dict(part["image_url"])
    url = str(image.get("url") or "")
    if url.lower().startswith(("http://", "https://")):
        image["url"] = await _download_reference_as_data_uri(url, kind="image", timeout=timeout)
    return {"type": "image_url", "image_url": image}


async def _download_reference_as_data_uri(url: str, *, kind: str, timeout: float) -> str:
    from daari.security.egress_url import EgressUrlBlocked, validate_egress_url

    try:
        validate_egress_url(url)
    except EgressUrlBlocked as exc:
        log_gateway_event("tts_reference_blocked", {"reason": "egress"})
        raise SpeechRequestError(
            400,
            "input reference URL must be a public http(s) address "
            "(private, loopback, and link-local hosts are refused)",
        ) from exc
    try:
        response = await _shared_client().get(url, timeout=timeout, follow_redirects=False)
    except httpx.HTTPError as exc:
        log_gateway_event(
            "tts_reference_download_error",
            {"reason": type(exc).__name__},
        )
        raise SpeechRequestError(400, "failed to download input reference") from exc
    if response.status_code in {301, 302, 303, 307, 308}:
        raise SpeechRequestError(400, "input reference URL redirects are not followed")
    if response.status_code < 200 or response.status_code >= 300:
        raise SpeechRequestError(
            400,
            f"failed to download input reference (HTTP {response.status_code})",
        )
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_REFERENCE_BYTES:
        raise SpeechRequestError(413, "input reference download exceeds the 15 MiB cap")
    body = response.content or b""
    if len(body) > MAX_REFERENCE_BYTES:
        raise SpeechRequestError(413, "input reference download exceeds the 15 MiB cap")
    if not body:
        raise SpeechRequestError(400, "input reference download was empty")
    mime = _reference_mime(response.headers.get("content-type"), url, kind)
    encoded = base64.b64encode(body).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _reference_mime(content_type: str | None, url: str, kind: str) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct == "image/jpg":
        ct = "image/jpeg"
    path = urlparse(url).path.lower()
    extension = ""
    for candidate in (*_AUDIO_EXTENSIONS, *_IMAGE_EXTENSIONS):
        if path.endswith(candidate):
            extension = candidate
            break
    if kind == "image":
        if ct in {"image/jpeg", "image/png", "image/webp"}:
            return ct
        guessed = _IMAGE_EXTENSIONS.get(extension)
        if guessed and ct in {"", "application/octet-stream", "binary/octet-stream"}:
            return guessed
        raise SpeechRequestError(400, "image reference must be JPEG, PNG, or WebP")
    if ct.startswith("audio/"):
        return ct
    guessed_audio = _AUDIO_EXTENSIONS.get(extension)
    if guessed_audio and ct in {"", "application/octet-stream", "binary/octet-stream"}:
        return guessed_audio
    if ct in {"", "application/octet-stream", "binary/octet-stream"}:
        return "application/octet-stream"
    raise SpeechRequestError(400, "audio reference must be an audio file")


def _voices_response(settings: Any, names: list[str]) -> JSONResponse:
    payload = build_voices_catalog(names)
    payload["capabilities"] = speech_clone_capabilities_payload(settings)
    return JSONResponse(payload)


_http: httpx.AsyncClient | None = None


def _shared_client() -> httpx.AsyncClient:
    global _http
    if _http is None or getattr(_http, "is_closed", False):
        from daari.router.http_pool import build_async_client

        _http = build_async_client(httpx)
    return _http


async def aclose_http() -> None:
    global _http
    if _http is not None and not getattr(_http, "is_closed", True):
        await _http.aclose()
    _http = None


@dataclass(frozen=True)
class TtsTarget:
    base_url: str
    model: str
    voice: str
    timeout: float


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"type": code, "message": message}},
    )


def resolve_tts_target(settings: Any) -> TtsTarget | None:
    tts = getattr(settings, "tts", None)
    if tts is None:
        return None
    base = str(getattr(tts, "base_url", "") or "").strip().rstrip("/")
    if not base:
        return None
    upstream = getattr(settings, "upstream", None)
    timeout = float(getattr(upstream, "local_timeout_seconds", 120.0) or 120.0)
    return TtsTarget(
        base_url=base,
        model=str(getattr(tts, "model", "") or "").strip(),
        voice=str(getattr(tts, "voice", "") or "").strip(),
        timeout=timeout,
    )


def is_phonon_tts(target: TtsTarget, model_name: str = "") -> bool:
    """True when the configured TTS target is Ollama Phonon (#1909)."""
    blob = f"{target.model} {model_name}".lower()
    if "phonon" in blob:
        return True
    base = target.base_url.lower().rstrip("/")
    return base.endswith(":11434/v1") or base.endswith("/11434/v1")


def ollama_root_from_tts_base(base_url: str) -> str | None:
    """Strip a trailing ``/v1`` OpenAI root to the Ollama daemon root."""
    raw = (base_url or "").strip().rstrip("/")
    if raw.lower().endswith("/v1"):
        return raw[: -len("/v1")] or None
    return None


def phonon_fallback_voices() -> list[str]:
    return list(_PHONON_FALLBACK_VOICES)


def map_phonon_voice(
    voice: str,
    *,
    catalog: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Map an OpenAI or Phonon voice name; return ``(name, error_message)``.

    ``catalog`` maps lowercased ids → canonical display names. When omitted,
    the built-in fallback catalog is used.
    """
    raw = (voice or "").strip()
    if not raw:
        raw = "alloy"
    catalog_map = {
        str(k).casefold(): str(v)
        for k, v in (catalog or {v: v for v in _PHONON_FALLBACK_VOICES}).items()
    }
    key = raw.casefold()
    if key in _OPENAI_TO_PHONON:
        mapped = _OPENAI_TO_PHONON[key]
        canon = catalog_map.get(mapped.casefold(), mapped)
        return canon, None
    if key in catalog_map:
        return catalog_map[key], None
    available = ", ".join(
        sorted({*_OPENAI_TO_PHONON.keys(), *catalog_map.values()}, key=str.casefold)
    )
    return None, (
        f"Unknown voice {raw!r}. Available voices: {available}. "
        "OpenAI names (alloy, echo, …) map onto the Phonon catalog."
    )


def build_voices_catalog(names: list[str]) -> dict[str, Any]:
    """OpenAI-shaped list payload for ``GET /v1/audio/voices``."""
    data = [
        {"id": name, "object": "voice", "owned_by": "daari"}
        for name in names
        if str(name or "").strip()
    ]
    return {"object": "list", "data": data}


async def fetch_phonon_voice_names(
    target: TtsTarget,
    *,
    model_name: str = "",
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Load Phonon voices from Ollama ``/api/show``; fall back to built-ins."""
    root = ollama_root_from_tts_base(target.base_url)
    model = (target.model or model_name or "phonon").strip() or "phonon"
    if root:
        http = client or _shared_client()
        try:
            response = await http.post(
                f"{root}/api/show",
                json={"name": model},
                timeout=min(5.0, float(target.timeout or 5.0)),
            )
            if response.status_code < 400:
                payload = response.json()
                voices = payload.get("voices") if isinstance(payload, dict) else None
                if isinstance(voices, list) and voices:
                    names = [str(v).strip() for v in voices if str(v).strip()]
                    if names and "default" not in {n.casefold() for n in names}:
                        names = ["default", *names]
                    if names:
                        return names
        except Exception:
            log_gateway_event(
                "tts_phonon_voices_error",
                {"op": "api_show", "model": model},
            )
    return phonon_fallback_voices()


def tts_response_is_streaming(headers: Mapping[str, str] | httpx.Headers) -> bool:
    """True when upstream is delivering audio without a fixed Content-Length (#1888)."""
    try:
        te = str(headers.get("transfer-encoding") or headers.get("Transfer-Encoding") or "")
    except Exception:
        te = ""
    if "chunked" in te.lower():
        return True
    try:
        cl = headers.get("content-length") or headers.get("Content-Length")
    except Exception:
        cl = None
    if cl is None or str(cl).strip() == "":
        return True
    return False


async def post_speech(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    retry: Any | None = None,
    metrics: Any | None = None,
) -> httpx.Response:
    from daari.router.retry import RetryPolicy, is_retryable_status, run_upstream

    policy = (
        retry
        if isinstance(retry, RetryPolicy)
        else (RetryPolicy(attempts=1) if retry is None else RetryPolicy.from_settings(retry))
    )

    async def attempt() -> httpx.Response:
        response = await _shared_client().post(
            url, headers=headers, json=payload, timeout=timeout
        )
        if is_retryable_status(
            response.status_code, failover_on_http_5xx=policy.failover_on_http_5xx
        ):
            response.raise_for_status()
        return response

    return await run_upstream(
        attempt,
        upstream="tts",
        policy=policy,
        timeout=timeout,
        metrics=metrics,
    )


def _caller_client_id(request: Request) -> str | None:
    claims = getattr(request.state, "auth_claims", None)
    if claims is None or getattr(claims, "kind", None) != "virtual":
        return None
    client_id = getattr(claims, "client_id", None) or getattr(claims, "key_id", None)
    text = str(client_id or "").strip()
    return text or None


def _bind_spend_context(
    request: Request,
    ctx: Any,
    *,
    model: str,
    client_id: str | None,
    user_id: str | None = None,
) -> None:
    router = getattr(ctx, "router", None)
    ledger = getattr(router, "spend_ledger", None)
    if ledger is None or not getattr(ledger, "enabled", False):
        return
    from daari.observability.spend import SpendContext, bind_spend_context

    claims = getattr(request.state, "auth_claims", None)
    key_id = ""
    team_id = ""
    if claims is not None and getattr(claims, "kind", None) == "virtual":
        key_id = str(getattr(claims, "key_id", None) or "")
        virtual_key = getattr(claims, "virtual_key", None)
        if virtual_key is not None:
            team_id = str(getattr(virtual_key, "team_id", None) or "")
    settings = getattr(ctx, "settings", None)
    usage = getattr(settings, "usage", None)
    fallback = float(getattr(usage, "frontier_price_per_1k_tokens", 0.002) or 0.002)
    pricing = getattr(router, "pricing", None)
    if pricing is None and settings is not None:
        pricing = getattr(settings, "pricing", None)
    bind_spend_context(
        SpendContext(
            key_id=key_id,
            team_id=team_id,
            client_id=client_id or "",
            user_id=(user_id or "").strip(),
            request_id=str(getattr(request.state, "request_id", None) or ""),
            requested_model=model,
            pricing=pricing,
            fallback_per_1k=fallback,
        )
    )


def _elapsed_ms(started: float) -> int:
    elapsed = time.perf_counter() - started
    millis = int(elapsed * 1000)
    if millis <= 0 and elapsed > 0:
        return 1
    return max(0, millis)


def _record_request(
    ctx: Any,
    *,
    client_id: str | None,
    model: str,
    input_text: str,
    audio_bytes: int,
    latency_ms: int,
) -> None:
    metrics = getattr(ctx, "metrics", None)
    if metrics is not None and hasattr(metrics, "record"):
        metrics.record(
            "tts",
            cache_hit=False,
            latency_ms=latency_ms,
            modality="tts",
            input_tokens=max(0, len(input_text) // 4),
            output_tokens=max(0, audio_bytes // 4),
        )
    ledger = getattr(getattr(ctx, "router", None), "usage_ledger", None)
    if ledger is None:
        return
    ledger.record(
        tier="tts",
        cache_hit=False,
        prompt_chars=len(input_text),
        completion_chars=0,
        client_id=client_id,
        model=model,
        provider="tts",
        input_tokens=max(0, len(input_text) // 4),
        output_tokens=max(0, audio_bytes // 4),
    )


def _audio_deadline_seconds(request: Request, settings: Any) -> float | None:
    header_ms = parse_deadline_ms(request.headers.get("x-daari-deadline-ms"))
    upstream = getattr(settings, "upstream", None)
    setting = getattr(upstream, "request_deadline_seconds", None) if upstream else None
    return resolve_deadline_seconds(header_ms, setting)


async def handle_list_voices(request: Request) -> JSONResponse:
    """GET /v1/audio/voices — discover local / Phonon TTS voices (#1909)."""
    ctx = request.app.state.ctx
    target = resolve_tts_target(ctx.settings)
    if target is None:
        return _error(501, "tts_unavailable", _UNAVAILABLE)
    model_name = (target.model or "phonon").strip() or "phonon"
    if is_phonon_tts(target, model_name):
        names = await fetch_phonon_voice_names(target, model_name=model_name)
        # Also advertise OpenAI aliases clients already send.
        alias_targets = sorted(
            {_OPENAI_TO_PHONON[k] for k in _OPENAI_TO_PHONON}, key=str.casefold
        )
        # Prefer catalog order; append OpenAI alias labels as separate ids so
        # clients can still send alloy/echo while discovering Phonon names.
        seen: set[str] = set()
        ordered: list[str] = []
        for name in [*names, *sorted(_OPENAI_TO_PHONON.keys()), *alias_targets]:
            key = name.casefold()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(name)
        return _voices_response(ctx.settings, ordered)
    # Non-Phonon OpenAI-compatible TTS: advertise common OpenAI voice ids.
    return _voices_response(ctx.settings, list(_OPENAI_TO_PHONON.keys()))


async def handle_speech(
    request: Request,
    *,
    model: str,
    input_text: str,
    voice: str | None,
    response_format: str,
    user: str | None = None,
    idem_slot: Any | None = None,
    input_references: Any = None,
) -> Response | JSONResponse:
    from daari.gateway.idempotency import abandon_slot

    fmt = (response_format or "mp3").strip().lower() or "mp3"
    if fmt not in _CONTENT_TYPES:
        abandon_slot(idem_slot)
        return _error(
            400,
            "invalid_request_error",
            f"response_format must be one of: {', '.join(sorted(_CONTENT_TYPES))}",
        )
    ctx = request.app.state.ctx
    seconds = _audio_deadline_seconds(request, ctx.settings)
    if seconds is not None and not deadline_active():
        try:
            with bind_request_deadline(seconds, metrics=ctx.metrics):
                return await handle_speech(
                    request,
                    model=model,
                    input_text=input_text,
                    voice=voice,
                    response_format=response_format,
                    user=user,
                    idem_slot=idem_slot,
                    input_references=input_references,
                )
        except RequestDeadlineExceeded as exc:
            abandon_slot(idem_slot)
            return request_deadline_response(exc)

    target = resolve_tts_target(ctx.settings)
    if target is None:
        abandon_slot(idem_slot)
        return _error(501, "tts_unavailable", _UNAVAILABLE)

    text = (input_text or "").strip()
    if not text:
        abandon_slot(idem_slot)
        return _error(400, "invalid_request_error", "input is required")

    max_chars = int(getattr(ctx.settings.tts, "max_input_chars", 4096) or 4096)
    if max_chars > 0 and len(text) > max_chars:
        abandon_slot(idem_slot)
        return _error(
            400,
            "invalid_request_error",
            f"input exceeds tts.max_input_chars ({max_chars})",
        )

    model_name = (target.model or (model or "")).strip()
    if not model_name:
        abandon_slot(idem_slot)
        return _error(400, "invalid_request_error", "model is required")

    from daari.gateway.model_access import reject_disallowed_model, reject_retired_model

    denied = reject_disallowed_model(request, model_name, ctx.settings)
    if denied is not None:
        abandon_slot(idem_slot)
        return denied
    retired = reject_retired_model(request, model_name, ctx.settings)
    if retired is not None:
        abandon_slot(idem_slot)
        return retired

    from daari.gateway.guardrails import (
        apply_endpoint_input_policy,
        endpoint_guardrail_blocked_response,
        router_guardrails,
    )

    policy = apply_endpoint_input_policy(
        text, router_guardrails(ctx), metrics=getattr(ctx, "metrics", None)
    )
    if policy.blocked:
        abandon_slot(idem_slot)
        return endpoint_guardrail_blocked_response(policy.block_message)
    text = policy.text

    try:
        parsed_references = parse_input_references(input_references)
        clone_caps = (
            resolve_speech_clone_capabilities(ctx.settings)
            if parsed_references is not None
            else None
        )
        if parsed_references is not None and clone_caps is not None:
            enforce_speech_clone_capabilities(parsed_references, clone_caps)
    except SpeechRequestError as exc:
        abandon_slot(idem_slot)
        return _error(exc.status, "invalid_request_error", exc.message)

    voice_name = ((voice or "").strip() or target.voice or "alloy").strip()
    format_warning: str | None = None
    if is_phonon_tts(target, model_name):
        names = await fetch_phonon_voice_names(target, model_name=model_name)
        catalog = {n: n for n in names}
        mapped, voice_err = map_phonon_voice(voice_name, catalog=catalog)
        if voice_err is not None or mapped is None:
            abandon_slot(idem_slot)
            return _error(400, "invalid_request_error", voice_err or "Unknown voice")
        voice_name = mapped
        requested_fmt = fmt
        fmt = coerce_phonon_response_format(fmt)
        if fmt != requested_fmt:
            format_warning = (
                f"response_format {requested_fmt} not supported by phonon; "
                f"served {fmt}"
            )
            log_gateway_event(
                "tts_phonon_format_coerced",
                {
                    "requested": requested_fmt,
                    "served": fmt,
                    "model": model_name,
                },
            )
            metrics = getattr(ctx, "metrics", None)
            if metrics is not None and hasattr(
                metrics, "record_tts_phonon_format_coerced"
            ):
                metrics.record_tts_phonon_format_coerced(
                    requested=requested_fmt, served=fmt
                )
    forwarded_references: list[dict[str, Any]] | None = None
    if parsed_references is not None and clone_caps is not None:
        try:
            forwarded_references = await materialize_input_references(
                parsed_references,
                forward=clone_caps.reference_forward,
                timeout=float(target.timeout or 30.0),
            )
        except SpeechRequestError as exc:
            abandon_slot(idem_slot)
            return _error(exc.status, "invalid_request_error", exc.message)
        log_gateway_event(
            "audio_speech_references",
            {
                "audio": sum(
                    1 for part in forwarded_references if part.get("type") == "input_audio"
                ),
                "images": sum(
                    1 for part in forwarded_references if part.get("type") == "image_url"
                ),
                "forward": clone_caps.reference_forward,
            },
        )

    payload: dict[str, Any] = {
        "model": model_name,
        "input": text,
        "voice": voice_name,
        "response_format": fmt,
    }
    if forwarded_references:
        payload["input_references"] = forwarded_references
    url = f"{target.base_url}/audio/speech"
    started = time.perf_counter()
    timeout = nonstream_timeout(target.timeout, "tts")
    from daari.observability.otel import inject_trace_headers

    trace_headers = inject_trace_headers({})
    try:
        return await await_unless_disconnected(
            request,
            _relay_speech(
                request,
                ctx=ctx,
                url=url,
                headers=trace_headers,
                payload=payload,
                timeout=timeout,
                started=started,
                model_name=model_name,
                voice_name=voice_name,
                fmt=fmt,
                text=text,
                user=user,
                idem_slot=idem_slot,
                format_warning=format_warning,
            ),
            metrics=ctx.metrics,
            phase="tts",
            model=model_name,
        )
    except RequestDeadlineExceeded as exc:
        abandon_slot(idem_slot)
        return request_deadline_response(exc)
    except ClientDisconnected:
        abandon_slot(idem_slot)
        return JSONResponse(
            status_code=499,
            content={
                "error": {
                    "type": "client_disconnected",
                    "message": "client disconnected.",
                }
            },
        )
    except httpx.HTTPError as exc:
        abandon_slot(idem_slot)
        return _error(502, "tts_upstream_error", summarize_upstream_failure(exc))


def _speech_response_headers(
    request: Request,
    ctx: Any,
    *,
    model_name: str,
    text: str,
    audio_bytes: int,
    format_warning: str | None = None,
) -> dict[str, str]:
    request_id = str(getattr(request.state, "request_id", None) or "")
    from daari.gateway.cost_headers import modality_response_headers, session_id_from_request

    headers = modality_response_headers(
        ctx.settings,
        tier="tts",
        model=model_name,
        prompt_chars=len(text),
        completion_chars=0,
        input_tokens=max(0, len(text) // 4),
        output_tokens=max(0, audio_bytes // 4),
        session_id=session_id_from_request(request),
        savings=getattr(getattr(ctx, "router", None), "session_savings", None),
    )
    if request_id:
        headers = {**headers, "X-Request-ID": request_id}
    if format_warning:
        headers = {**headers, "X-Daari-Warning": format_warning}
    return headers


def _finalize_speech(
    request: Request,
    ctx: Any,
    *,
    model_name: str,
    voice_name: str,
    fmt: str,
    text: str,
    audio: bytes,
    started: float,
    user: str | None,
    idem_slot: Any | None,
    media_type: str,
) -> None:
    from daari.gateway.idempotency import complete_binary_slot

    log_gateway_event(
        "audio_speech",
        {
            "model": model_name,
            "voice": voice_name,
            "format": fmt,
            "bytes": len(audio),
            "chars": len(text),
        },
    )
    caller = _caller_client_id(request)
    _bind_spend_context(
        request, ctx, model=model_name, client_id=caller, user_id=user
    )
    _record_request(
        ctx,
        client_id=caller,
        model=model_name,
        input_text=text,
        audio_bytes=len(audio),
        latency_ms=_elapsed_ms(started),
    )
    complete_binary_slot(
        idem_slot, status_code=200, data=audio, media_type=media_type
    )


async def _relay_speech(
    request: Request,
    *,
    ctx: Any,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    started: float,
    model_name: str,
    voice_name: str,
    fmt: str,
    text: str,
    user: str | None,
    idem_slot: Any | None,
    format_warning: str | None = None,
) -> Response | JSONResponse | StreamingResponse:
    from daari.gateway.idempotency import abandon_slot

    # Open the upstream stream manually so a StreamingResponse can keep it alive
    # until the client has drained chunks (async-with would close too early).
    stream_cm = deadline_bounded_stream(
        _shared_client(),
        "POST",
        url,
        headers=headers,
        json=payload,
        timeout=timeout,
    )
    upstream = await stream_cm.__aenter__()
    close_needed = True

    async def _close_upstream() -> None:
        nonlocal close_needed
        if not close_needed:
            return
        close_needed = False
        await stream_cm.__aexit__(None, None, None)

    try:
        if upstream.status_code < 200 or upstream.status_code >= 300:
            abandon_slot(idem_slot)
            try:
                await upstream.aread()
            except Exception:
                pass
            return _error(
                502,
                "tts_upstream_error",
                f"TTS upstream returned HTTP {upstream.status_code}",
            )

        media = upstream.headers.get("content-type") or _CONTENT_TYPES[fmt]
        media_type = media.split(";")[0].strip()

        if not tts_response_is_streaming(upstream.headers):
            audio = await upstream.aread() or b""
            if not audio:
                abandon_slot(idem_slot)
                return _error(
                    502, "tts_upstream_error", "TTS upstream returned an empty body"
                )
            _finalize_speech(
                request,
                ctx,
                model_name=model_name,
                voice_name=voice_name,
                fmt=fmt,
                text=text,
                audio=audio,
                started=started,
                user=user,
                idem_slot=idem_slot,
                media_type=media_type,
            )
            return Response(
                content=audio,
                media_type=media_type,
                headers=_speech_response_headers(
                    request,
                    ctx,
                    model_name=model_name,
                    text=text,
                    audio_bytes=len(audio),
                    format_warning=format_warning,
                ),
            )

        # Streaming path: peek first byte so empty bodies stay 502 before headers.
        byte_iter = aiter_with_ttft_deadline(upstream.aiter_bytes()).__aiter__()
        try:
            first = await byte_iter.__anext__()
        except StopAsyncIteration:
            abandon_slot(idem_slot)
            return _error(
                502, "tts_upstream_error", "TTS upstream returned an empty body"
            )
        except RequestDeadlineExceeded:
            abandon_slot(idem_slot)
            raise

        while not first:
            try:
                first = await byte_iter.__anext__()
            except StopAsyncIteration:
                abandon_slot(idem_slot)
                return _error(
                    502, "tts_upstream_error", "TTS upstream returned an empty body"
                )

        collected = bytearray(first)
        close_needed = False  # generator owns shutdown

        async def _chunks() -> AsyncIterator[bytes]:
            try:
                yield first
                async for chunk in byte_iter:
                    if not chunk:
                        continue
                    collected.extend(chunk)
                    yield chunk
            finally:
                audio = bytes(collected)
                if audio:
                    _finalize_speech(
                        request,
                        ctx,
                        model_name=model_name,
                        voice_name=voice_name,
                        fmt=fmt,
                        text=text,
                        audio=audio,
                        started=started,
                        user=user,
                        idem_slot=idem_slot,
                        media_type=media_type,
                    )
                else:
                    abandon_slot(idem_slot)
                await stream_cm.__aexit__(None, None, None)

        # Output token count unknown until the stream ends; spend/metrics use the
        # collected size in finally. Headers use a prompt-based estimate.
        return StreamingResponse(
            _chunks(),
            media_type=media_type,
            headers=_speech_response_headers(
                request,
                ctx,
                model_name=model_name,
                text=text,
                audio_bytes=max(0, len(text) // 4),
                format_warning=format_warning,
            ),
        )
    finally:
        await _close_upstream()
