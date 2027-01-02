from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from daari.enterprise.config import OrgSettings


class RuntimeSettings(BaseModel):
    """Settings mutated after load — reject bad setattr immediately (#152)."""

    model_config = ConfigDict(validate_assignment=True)


class VirtualKeysSettings(BaseModel):
    """Per-key budgets / RPM / tier caps (issue #111). Off until a key is created."""

    enabled: bool = True
    path: str = "~/.daari/auth/virtual-keys.sqlite3"
    backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite",
        description=(
            "sqlite (default) or postgres (observability.postgres_url) so keys "
            "and teams resolve across replicas (#544). Env: "
            "DAARI_SERVER__VIRTUAL_KEYS__BACKEND."
        ),
    )
    agent_access_default_deny: bool = Field(
        default=False,
        description=(
            "When true, virtual keys (and teams) without an agent grant "
            "(metadata.agents_access / allowed_agents / agents.allow|deny) get "
            "HTTP 403 on multi_agent.enabled Responses (and future /v1/agents*). "
            "Default false. Env: DAARI_SERVER__VIRTUAL_KEYS__AGENT_ACCESS_DEFAULT_DENY."
        ),
    )
    allow_request_priority_boost: bool = Field(
        default=False,
        description=(
            "When true, X-Daari-Priority may raise admission above the key/team "
            "configured priority. Default false: the header may only lower "
            "(or match) the ceiling. Env: "
            "DAARI_SERVER__VIRTUAL_KEYS__ALLOW_REQUEST_PRIORITY_BOOST."
        ),
    )


class ModelRateLimitSettings(BaseModel):
    """Per-model-id overrides for RPM/TPM/concurrency/daily caps (#1592, #2240).

    0 = fall through to the matching ``rate_limit.model_*`` global (or unlimited
    when that global is also 0).
    """

    rpm: int = Field(default=0, description="RPM for this model id (0 = use model_rpm).")
    tpm: int = Field(default=0, description="TPM for this model id (0 = use model_tpm).")
    max_in_flight: int = Field(
        default=0,
        description="In-flight cap for this model id (0 = unlimited for this scope).",
    )
    rpd: int = Field(
        default=0,
        description="Requests per UTC day for this model id (0 = use model_rpd).",
    )
    tpd: int = Field(
        default=0,
        description="Tokens per UTC day for this model id (0 = use model_tpd).",
    )


class RateLimitSettings(BaseModel):
    """Global request / token / concurrency caps (issue #169). 0 = unlimited."""

    rpm: int = Field(default=0, description="Default requests per minute per key (0=unlimited).")
    tpm: int = Field(default=0, description="Default tokens per minute per key (0=unlimited).")
    model_rpm: int = Field(
        default=0,
        description="Per-key-per-model RPM. 0 falls back to rpm.",
    )
    model_tpm: int = Field(
        default=0,
        description="Per-key-per-model TPM. 0 falls back to tpm.",
    )
    model_rpd: int = Field(
        default=0,
        description=(
            "Per-key-per-model requests per UTC day (#2240). 0 = unlimited unless "
            "overridden in rate_limit.models.<id>.rpd."
        ),
    )
    model_tpd: int = Field(
        default=0,
        description=(
            "Per-key-per-model tokens per UTC day (#2240). 0 = unlimited unless "
            "overridden in rate_limit.models.<id>.tpd."
        ),
    )
    models: dict[str, ModelRateLimitSettings] = Field(
        default_factory=dict,
        description=(
            "Named per-model-id rpm/tpm/max_in_flight/rpd/tpd overrides (#1592, #2240). "
            "Exact id match wins; otherwise longest prefix match."
        ),
    )
    max_in_flight: int = Field(
        default=0,
        description="Global in-flight request cap. 0 disables the concurrency gate.",
    )
    queue_size: int = Field(
        default=32,
        description="Waiters allowed when in-flight is full; overflow is 503 + Retry-After.",
    )
    retry_after_seconds: int = Field(default=1, description="Retry-After value on 429/503.")
    fail_open: bool = Field(
        default=False,
        description=(
            "When Redis counters are unreachable, allow requests without counting "
            "instead of degrading to the per-replica SQLite backend. Default false "
            "(prefer SQLite fallback so limits still apply locally)."
        ),
    )


class BudgetsSettings(BaseModel):
    """Virtual-key / team USD budget admission knobs (#2198)."""

    reserve_in_flight: bool = Field(
        default=False,
        description=(
            "When true, admission reserves estimated request cost against active "
            "USD budget windows until the response settles (or fails/aborts). "
            "Default false — settled spend only. Local L1–L5 / configured local "
            "models reserve $0. Env: DAARI_BUDGETS__RESERVE_IN_FLIGHT."
        ),
    )
    default_output_tokens: int = Field(
        default=4096,
        ge=1,
        description=(
            "Assumed output tokens for reservation when the request omits "
            "max_tokens / max_completion_tokens / max_output_tokens. "
            "Env: DAARI_BUDGETS__DEFAULT_OUTPUT_TOKENS."
        ),
    )


class TlsSettings(BaseModel):
    """Native HTTPS / optional mTLS for ``daari serve`` (#932).

    When ``cert_file`` and ``key_file`` are set, uvicorn serves HTTPS.
    ``key_file`` (and the other paths) may be a filesystem path or a
    ``secret://`` ref that resolves to PEM material. ``client_ca`` enables
    mutual TLS (``ssl_cert_reqs=CERT_REQUIRED``).
    """

    cert_file: str = Field(
        default="",
        description="PEM certificate path (or secret:// ref). Env: DAARI_SERVER__TLS__CERT_FILE.",
    )
    key_file: str = Field(
        default="",
        description=(
            "PEM private key path or secret:// ref. Env: DAARI_SERVER__TLS__KEY_FILE."
        ),
    )
    client_ca: str = Field(
        default="",
        description=(
            "Optional client CA path/ref; when set, require a valid client cert "
            "(mTLS). Env: DAARI_SERVER__TLS__CLIENT_CA."
        ),
    )


class HeaderDenyRule(BaseModel):
    """One denylist entry: exact value and/or regex against a named header (#1112)."""

    header: str = Field(description="Header name (matched case-insensitively).")
    exact: str | None = Field(
        default=None,
        description="When set, deny when the header value equals this string.",
    )
    regex: str | None = Field(
        default=None,
        description="When set, deny when re.search(regex, value) matches.",
    )


class HeaderPolicySettings(BaseModel):
    """Pre-auth request-header allow/block policy (#1112). Default off."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, evaluate required/deny/allow before require_api_key. "
            "Env: DAARI_SERVER__HEADER_POLICY__ENABLED."
        ),
    )
    required: list[str] = Field(
        default_factory=list,
        description="Header names that must be present and non-empty.",
    )
    deny: list[HeaderDenyRule] = Field(
        default_factory=list,
        description="Denylist rules (exact and/or regex) evaluated against headers.",
    )
    allow: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Optional allowlists keyed by header name. When the header is "
            "present, its value must be one of the listed strings."
        ),
    )


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 11435
    # When set, all endpoints except health checks require this key via
    # Authorization: Bearer or x-api-key (issue #86 — tunnel exposure).
    # Virtual keys (issue #111) are accepted alongside this master key.
    # A list is an overlap set for rotation (#711): any entry is accepted.
    api_key: str | list[str] = ""
    dangerously_permit_weak_or_unset_api_key: bool = Field(
        default=False,
        description=(
            "When true, ``daari serve`` allows an empty or denylisted master key "
            "(sk-1234 / changeme / daari-local / …) for hermetic tests and local "
            "sandboxes (#1320). Default false refuses before bind. Env: "
            "DAARI_SERVER__DANGEROUSLY_PERMIT_WEAK_OR_UNSET_API_KEY."
        ),
    )
    virtual_keys: VirtualKeysSettings = Field(default_factory=VirtualKeysSettings)
    max_body_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=0,
        description=(
            "Hard cap on inbound request body size (#933). Oversized requests "
            "return 413 before the body is buffered. 0 disables the cap. "
            "File and multipart audio upload routes may use a higher floor so "
            "files.max_total_bytes still applies; JSON /v1/audio/speech stays "
            "on this cap (#1916). Default 10 MiB stays tight for boxes that "
            "co-host local models; Anthropic Messages / token-counting accept "
            "up to 128 MB as of 2026-10-28 — raise via "
            "DAARI_SERVER__MAX_BODY_BYTES on gateway-only pods (doctor tip "
            "body_cap_below_provider when an Anthropic frontier path is "
            "configured and the cap is below 32 MiB; #2031). Env: "
            "DAARI_SERVER__MAX_BODY_BYTES."
        ),
    )
    header_policy: HeaderPolicySettings = Field(
        default_factory=HeaderPolicySettings,
        description=(
            "Pre-auth header screen (#1112): required headers, denylist "
            "exact/regex rules, optional allowlists. Default disabled."
        ),
    )
    tls: TlsSettings = Field(default_factory=TlsSettings)
    cors_origins: list[str] = Field(
        default_factory=list,
        description=(
            "Browser Origin allowlist for CORS (#938). Empty disables CORS "
            "middleware. When set, enables ACAO for listed origins, Authorization "
            "header, and OPTIONS preflight. Env: DAARI_SERVER__CORS_ORIGINS "
            '(JSON list, e.g. \'["http://127.0.0.1:11437"]\').'
        ),
    )
    security_headers: bool = Field(
        default=True,
        description=(
            "Attach baseline security headers on every response (#938): "
            "X-Content-Type-Options: nosniff, X-Frame-Options: DENY, "
            "Referrer-Policy: no-referrer. Env: DAARI_SERVER__SECURITY_HEADERS."
        ),
    )
    include_daari_headers: bool = Field(
        default=True,
        description=(
            "When true (default), emit proprietary X-Daari-* response headers "
            "(cost, tier, cache, budget, ratelimit soft-warning, …) on success, "
            "stream, and error responses (#2427; LiteLLM include_litellm_headers "
            "parity). When false, strip every x-daari-* header from the wire; "
            "status, body, and non-daari headers stay unchanged. Opt-in "
            "X-Daari-Meta / daari_meta body field is unaffected. Ledger, "
            "Prometheus, and request log keep the telemetry. Env: "
            "DAARI_SERVER__INCLUDE_DAARI_HEADERS."
        ),
    )
    sse_keepalive_seconds: float = Field(
        default=10.0,
        ge=0.0,
        description=(
            "Idle seconds between streamed chunks before emitting a keepalive "
            "frame for the entire stream lifetime (#972) (SSE comment "
            "`: keepalive` on OpenAI/Anthropic/Responses routes, a blank line "
            "on the NDJSON Ollama facade). Keeps proxies and SDK read timeouts "
            "from dropping slow streams (including mid-generation pauses). "
            "0 disables."
        ),
    )
    stream_idle_timeout_seconds: float = Field(
        default=0.0,
        ge=0.0,
        description=(
            "If upstream produces no chunk for this many seconds mid-stream, "
            "end with an in-band error event instead of hanging (#972). "
            "0 disables (default)."
        ),
    )
    graceful_timeout_seconds: float = Field(
        default=30.0,
        ge=0.0,
        description=(
            "Seconds uvicorn waits for in-flight requests (including SSE) after "
            "SIGTERM/SIGINT before force-closing (#1104). Wire via "
            "`daari serve --graceful-timeout` or "
            "DAARI_SERVER__GRACEFUL_TIMEOUT_SECONDS. Size "
            "terminationGracePeriodSeconds above this plus preStop sleep."
        ),
    )
    sighup_reload: bool = Field(
        default=True,
        description=(
            "Unix only: SIGHUP on the serve process re-reads config.yaml and "
            "live-applies the safe subset, same as POST /v1/daari/reload-config "
            "(#1234). Set false to leave SIGHUP at its default action. No-op on "
            "Windows. Env: DAARI_SERVER__SIGHUP_RELOAD."
        ),
    )

    def master_keys(self) -> list[str]:
        from daari.server.auth import normalize_master_keys

        return normalize_master_keys(self.api_key)

    def primary_master_key(self) -> str:
        keys = self.master_keys()
        return keys[0] if keys else ""


class ModelsSettings(BaseModel):
    l3: str = "llama3.2:3b"
    l4: str = "llama3.1:8b"
    l5: str = "llama3.1:70b"
    weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    # Per-model capability tags (tools/json/vision/long_context). Empty →
    # stock defaults in CapabilityCatalog (issue #113).
    capabilities: dict[str, list[str]] = Field(default_factory=dict)
    # Per-model lifecycle overrides for /v1/models + retired routing (#1507 / #1521).
    # Shape: {model_id: {lifecycle: active|deprecated|retired, deprecated_at?, retires_at?,
    # successor_model?, deprecation_source?, migrate_to?}}. Unknown keys are kept.
    # Merged over `_DEFAULT_MODEL_LIFECYCLE` (operator keys win) (#1653).
    lifecycle: dict[str, dict[str, Any]] = Field(default_factory=dict)
    reject_retired: bool = Field(
        default=True,
        description=(
            "When true (default), chat/messages/responses to a model whose catalog "
            "lifecycle is retired return HTTP 410 instead of routing (fail-closed)."
        ),
    )
    lifecycle_as_of: str | None = Field(
        default=None,
        description=(
            "Optional YYYY-MM-DD operator clock for model-lifecycle retires_at checks "
            "(tests and staged cutovers). None uses the host UTC date."
        ),
    )
    # Model+speed sunsets (Anthropic Opus 4.8 fast removal) (#2053).
    # Shape: {model_id: {speed, deprecated_at, removed_at, migrate_to}}.
    speed_lifecycle: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Operator overrides for model+speed sunsets, merged over the shipped "
            "Anthropic Opus 4.8 fast-mode removal. Shape: "
            "{model_id: {speed, deprecated_at, removed_at, migrate_to}}."
        ),
    )
    degrade_deprecated_speed: bool = Field(
        default=False,
        description=(
            "When true, after a speed-lifecycle removed_at date strip ``speed`` and "
            "continue with soft_warning deprecated_speed_degraded instead of HTTP 400."
        ),
    )
    speed_lifecycle_as_of: str | None = Field(
        default=None,
        description=(
            "Optional YYYY-MM-DD operator clock for speed-lifecycle checks "
            "(tests and staged cutovers). None uses the host date."
        ),
    )
    # Models Anthropic documents as requiring 30-day retention may still serve
    # provider.zdr when listed here for EFS-authorized orgs (#2284 / #2440).
    retention_authorized: list[str] = Field(
        default_factory=list,
        description=(
            "Frontier model ids allowed under `provider.zdr` despite Anthropic "
            "30-day retention (Fable/Mythos). Empty refuses those models. Use "
            "only for orgs with Anthropic [Enterprise Frontier Safeguards "
            "(EFS)](https://platform.claude.com/docs/en/manage-claude/"
            "enterprise-frontier-safeguards/overview) — customer-owned Sealed "
            "Safety Data storage (not Anthropic-managed). Without EFS, listing "
            "a model here claims ZDR while Anthropic still retains (or stores "
            "sealed data on Anthropic-managed storage). Operator signals on "
            "the Anthropic side: `external_storage.failed` / "
            "`external_storage.recovered` (daari does not relay these webhooks)."
        ),
    )
    timeout_s: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Optional per-tier request timeout in seconds (keys L3/L4/L5). "
            "Unset tiers use `upstream.local_timeout_seconds`."
        ),
    )

    def timeout_for(self, tier: str, default: float) -> float:
        for key in (tier, tier.upper(), tier.lower()):
            value = self.timeout_s.get(key)
            if value is not None:
                return float(value)
        return float(default)


class OllamaSettings(BaseModel):
    base_url: str = "http://127.0.0.1:11434"


class SystemOneSettings(BaseModel):
    """Decision-model facade at POST /v1/systemone (#1291, #1778).

    Proxies TypeSafe/Jev-shaped ``{model, state, questions}`` to an
    OpenAI-compatible ``/v1/systemone`` (Ollama 0.35+ by default, or any
    server such as vLLM 0.32+ when ``base_url`` is set). Default on; set
    ``enabled=false`` to return 501.
    """

    enabled: bool = Field(
        default=True,
        description=(
            "When true, POST /v1/systemone proxies to systemone.base_url when "
            "set, otherwise ollama.base_url, and local decisions ids are "
            "advertised on GET /v1/models (OpenAI list tag `decision` and "
            "Anthropic `capabilities.decision.supported`) and Ollama /api/tags "
            "with capability decision. When false, the route returns 501 "
            "not_implemented and discovery omits those ids."
        ),
    )
    base_url: str = Field(
        default="",
        description=(
            "OpenAI-compatible root for POST /v1/systemone, the local "
            "POST /v1/decisions path, and decision-guardrail predicates "
            "(vLLM 0.32+ /v1/systemone and other compatible servers). Empty "
            "falls back to ollama.base_url. Editable via GET/PATCH "
            "/v1/daari/config ownership (config editor)."
        ),
    )
    api_key: str = Field(
        default="",
        description=(
            "Optional Bearer token for the systemone upstream (vLLM --api-key "
            "or a reverse-proxy secret). Sent as Authorization on "
            "POST /v1/systemone, local POST /v1/decisions, decision-guardrail "
            "predicates, the routing difficulty hop, and doctor catalog "
            "probes when set. Supports secret:// refs. Empty leaves requests "
            "unauthenticated. Not exposed on GET/PATCH /v1/daari/config."
        ),
    )
    breaker_fails_ready: bool = Field(
        default=False,
        description=(
            "When true, an open systemone upstream circuit marks GET /ready "
            "as not_ready (HTTP 503). Default false keeps the probe degraded "
            "(HTTP 200) so pods stay in service while the judge hop is fenced."
        ),
    )


class DecisionsSettings(BaseModel):
    """POST /v1/decisions behavior (#1508 / #1590)."""

    cache_enabled: bool = Field(
        default=True,
        description=(
            "When true (default), identical typed decision requests are served "
            "from the L0 exact cache. Requires cache.l0.enabled. Clients can "
            "bypass with X-Daari-No-Cache: true."
        ),
    )
    local_models: list[str] = Field(
        default_factory=list,
        description=(
            "Extra local decisions model ids that extend the built-in catalog "
            "(clef, clef-flash, nimble, tev1, drex-1.5, microsoft-decision-1, "
            "d3 family, d1 family). "
            "Operators can add future Ollama judge models without a daari release. "
            "Advertised on OpenAI + Anthropic-shaped /v1/models and /api/tags "
            "when systemone.enabled."
        ),
    )


class MLXSettings(BaseModel):
    """Optional MLX backend (issue #97): serve tiers via mlx_lm.server."""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:11440"
    # Tier -> model name, e.g. {"L3": "mlx-community/Llama-3.2-3B-Instruct-4bit"}.
    # Tiers not listed here stay on Ollama.
    models: dict[str, str] = Field(default_factory=dict)


class AsrSettings(BaseModel):
    """Local OpenAI-compatible speech-to-text (#715).

    ``base_url`` is the API root (includes ``/v1``), same shape as
    ``frontier.base_url``. Empty means transcriptions are not configured.
    """

    base_url: str = Field(
        default="",
        description=(
            "OpenAI-compatible ASR base URL, including /v1 "
            "(vLLM, whisper.cpp server, or another local pool member). "
            "Empty leaves POST /v1/audio/transcriptions unconfigured."
        ),
    )
    model: str = Field(
        default="",
        description=(
            "Optional model name sent to the ASR server. When set, it replaces "
            "the client model so a local server always sees its own id."
        ),
    )
    frontier_fallback: bool = Field(
        default=False,
        description=(
            "When true and asr.base_url is empty, forward one transcription to "
            "the configured frontier base if frontier.enabled and a key is "
            "present. Default false so audio is never uploaded to a cloud "
            "endpoint implicitly."
        ),
    )


class OcrSettings(BaseModel):
    """Local-first OCR for POST /v1/ocr (#1263).

    Prefer a dedicated OpenAI-/Mistral-compatible OCR root (``base_url``), else
    an Ollama multimodal ``vision_model``, else L6 frontier passthrough.
    """

    base_url: str = Field(
        default="",
        description=(
            "OpenAI-/Mistral-compatible OCR API root, including /v1. When set, "
            "POST /v1/ocr forwards to {base_url}/ocr. Empty falls through to "
            "ocr.vision_model or frontier L6."
        ),
    )
    model: str = Field(
        default="",
        description=(
            "Optional default OCR model id when the client omits model. Used "
            "for local base_url and frontier passthrough."
        ),
    )
    vision_model: str = Field(
        default="",
        description=(
            "When base_url is empty, run OCR via local Ollama multimodal chat "
            "at ollama.base_url using this vision model (image_url / image "
            "data URIs). Empty skips the local vision path."
        ),
    )


class TtsSettings(BaseModel):
    """Local OpenAI-compatible text-to-speech (#847).

    ``base_url`` is the API root (includes ``/v1``), same shape as ``asr.base_url``.
    Empty means POST /v1/audio/speech is not configured (501).
    """

    base_url: str = Field(
        default="",
        description=(
            "OpenAI-compatible TTS base URL, including /v1 "
            "(Ollama ≥0.40.9 Phonon or ≥0.40.12 lfm3-audio at ollama.base_url/v1, "
            "openedai-speech, Kokoro-FastAPI, or similar). "
            "Empty leaves POST /v1/audio/speech unconfigured."
        ),
    )
    model: str = Field(
        default="",
        description=(
            "Optional model name sent to the TTS server. When set, it replaces "
            "the client model so a local server always sees its own id."
        ),
    )
    voice: str = Field(
        default="",
        description=(
            "Optional default voice when the request omits voice "
            "(OpenAI alloy/echo/… or the local server's voice id)."
        ),
    )
    max_input_chars: int = Field(
        default=4096,
        ge=1,
        description=(
            "Maximum length of POST /v1/audio/speech ``input`` (#1916). "
            "Oversized text returns 400 invalid_request_error before guardrails "
            "or upstream TTS. Matches OpenAI's 4096-char speech cap by default. "
            "Env: DAARI_TTS__MAX_INPUT_CHARS."
        ),
    )
    supports_voice_cloning: bool = Field(
        default=False,
        description=(
            "When true, POST /v1/audio/speech accepts one input_audio clip in "
            "input_references and forwards it. Default false returns 400 "
            "invalid_request_error instead of dropping the field. A tts.base_url "
            "on openrouter.ai advertises cloning even when this is false and "
            "always forwards inline bytes. Env: DAARI_TTS__SUPPORTS_VOICE_CLONING."
        ),
    )
    supports_multiple_audio_references: bool = Field(
        default=False,
        description=(
            "When true, allow two or three input_audio clips in input_references. "
            "A single clip only needs supports_voice_cloning. OpenRouter roots "
            "advertise this flag. "
            "Env: DAARI_TTS__SUPPORTS_MULTIPLE_AUDIO_REFERENCES."
        ),
    )
    supports_image_reference: bool = Field(
        default=False,
        description=(
            "When true, allow one image_url part in input_references (scene image "
            "or image-only voice design). A second image is always rejected. "
            "OpenRouter roots advertise this flag. "
            "Env: DAARI_TTS__SUPPORTS_IMAGE_REFERENCE."
        ),
    )
    reference_forward: Literal["inline", "url"] = Field(
        default="inline",
        description=(
            "How enabled reference audio and images are forwarded. inline "
            "(default) downloads http(s) URLs and sends only base64 data so the "
            "backend never sees the client URL. url forwards the client URL "
            "unchanged for a local server that fetches samples itself. "
            "OpenRouter roots always use inline. Env: DAARI_TTS__REFERENCE_FORWARD."
        ),
    )


class L0CacheSettings(RuntimeSettings):
    enabled: bool = True
    path: str = "~/.daari/cache/l0"
    # 0 = never expire (default, preserves prior behavior).
    ttl_seconds: float = Field(default=0.0, ge=0.0)


class L1CacheSettings(RuntimeSettings):
    enabled: bool = True
    path: str = "~/.daari/cache/l1"
    similarity_threshold: float = Field(default=0.88, ge=0.0, le=1.0)
    # Near-miss band [draft_threshold, similarity_threshold): the prior answer
    # is injected as a draft for the serving model instead of being discarded.
    draft_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    max_entries: int = 1000
    embedding_model: str = "nomic-embed-text"
    # 0 = never expire (default, preserves prior behavior).
    ttl_seconds: float = Field(default=0.0, ge=0.0)
    # In-memory LRU for embeddings; 0 disables memoization.
    embed_cache_size: int = 512
    # Normalize template/boilerplate text before embedding (Trust PRD T1a).
    normalize_inputs: bool = True
    verify: Literal["none", "lexical", "model"] = Field(
        default="lexical",
        description=(
            "Second-stage check before serving a semantic hit, because a cosine "
            "threshold alone cannot separate a paraphrase from a near-miss. "
            "`none` serves any hit above the threshold; `lexical` (default) vetoes "
            "hits whose numbers, units, or negation differ; `model` additionally "
            "asks a local model to confirm equivalence."
        ),
    )
    # Fraction of L1 hits verified in the background against a fresh local
    # answer (Trust PRD T1c). 0 disables shadow sampling.
    shadow_sample_rate: float = Field(default=0.05, ge=0.0, le=1.0)


class CacheSettings(RuntimeSettings):
    l0: L0CacheSettings = Field(default_factory=L0CacheSettings)
    l1: L1CacheSettings = Field(default_factory=L1CacheSettings)
    # F4: disk (default) or redis for shared L0/L1 across replicas (#112, #135).
    backend: Literal["disk", "redis"] = "disk"
    redis_url: str = Field(
        default="redis://127.0.0.1:6379/0",
        description=(
            "Redis URL for L0/L1 and shared counters when cache.backend=redis. "
            "Localhost may use redis://; remote hosts should use rediss:// (TLS). "
            "Optional CA pass-through: "
            "rediss://user:pass@redis.example:6379/0?ssl_ca_certs=/etc/ssl/certs/ca.pem. "
            "daari doctor warns on cleartext remote URLs (redis_tls, #1679)."
        ),
    )
    redis_prefix: str = "daari:l0:"
    redis_l1_prefix: str = "daari:l1:"
    redis_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        description=(
            "socket_connect_timeout and socket_timeout for every Redis client "
            "(rate-limit counters, L0/L1 cache, budget-alert dedupe). Keeps a "
            "hung Redis from blocking gateway requests indefinitely (#463)."
        ),
    )


class ProviderFloorConfig(BaseModel):
    """Operator data-policy floor for an OpenRouter marketplace slot (#2418).

    Merged into every OpenRouter-bound leg for this slot. Client prefs may
    tighten but never weaken (zdr false / data_collection allow lose to floor;
    ``only`` intersects; ``ignore`` unions).
    """

    zdr: bool | None = None
    # Verified-ZDR tier only (#2769); implies zdr.
    verified_zdr: bool | None = None
    # Encrypted (TEE) inference only (#2773).
    tee: bool | None = None
    data_collection: Literal["deny"] | None = None
    only: list[str] | None = None
    ignore: list[str] | None = None
    allow_provisional_providers: bool | None = None
    allow_safety_retention_openai: bool | None = None
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None

    def is_set(self) -> bool:
        return any(
            (
                self.zdr is True,
                self.verified_zdr is True,
                self.tee is True,
                self.data_collection is not None,
                bool(self.only),
                bool(self.ignore),
                self.allow_provisional_providers is False,
                self.allow_safety_retention_openai is False,
                self.allow_safety_retention_google is False,
                self.allow_safety_retention_other is False,
            )
        )


class FrontierProviderConfig(BaseModel):
    """One L6 provider in the fallback chain (issue #109)."""

    id: str = "openai"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-6-luna"
    # Explicit keys (rarely set in YAML — prefer api_key_env). Rotated by weight.
    keys: list[str] = Field(default_factory=list)
    api_key_env: str = ""
    weight: float = 1.0
    failure_threshold: int = 3
    cooldown_seconds: float = 30.0
    # Zero-data-retention. Required when the client sends `provider.zdr`.
    zdr: bool = False
    # Endpoint is on OpenRouter's Verified ZDR tier. Required for `provider.verified_zdr` (#2769).
    verified_zdr: bool = False
    # Endpoint runs inside a Trusted Execution Environment; satisfies `provider.tee` (#2773).
    tee: bool = False
    # True when this ZDR-capable OpenAI / OpenRouter slot uses OpenAI Safety
    # Retention (abuse-prevention retention, no training) rather than full ZDR (#2540).
    safety_retention: bool = False
    # True when this marketplace / OpenRouter slot targets a provisional provider (#2513).
    provisional: bool = False
    # Free-form residency label (e.g. us, eu). Matched against virtual-key /
    # team region_pin when selecting L6 slots (#466).
    region: str = ""
    # Operator marketplace data-policy floor (#2418). Applies on OpenRouter legs.
    provider_floor: ProviderFloorConfig | None = None
    # Per-provider upstream policy (#712). Unset fields inherit
    # `upstream.frontier_timeout_seconds` / `upstream.retry`.
    timeout_s: float | None = Field(
        default=None,
        ge=0.0,
        description=(
            "Request timeout in seconds for this provider. Unset uses "
            "`upstream.frontier_timeout_seconds`."
        ),
    )
    retry_attempts: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Total attempts for this provider, counting the first. Unset uses "
            "`upstream.retry.attempts`. `0` or `1` disables retries."
        ),
    )
    retry_backoff_s: float | None = Field(
        default=None,
        ge=0.0,
        description=(
            "First backoff in seconds for this provider. Unset uses "
            "`upstream.retry.base_delay_ms` / 1000."
        ),
    )
    service_tier: str | None = Field(
        default=None,
        description=(
            "Optional service_tier pin for this provider slot. `flex` on a "
            "model that is not flex-capable is a daari doctor tip."
        ),
    )


class FrontierParamCompatSettings(BaseModel):
    """Per-model frontier param strip/coerce override (#1173)."""

    unsupported_params: list[str] = Field(default_factory=list)
    unsupported_reasoning_efforts: list[str] = Field(default_factory=list)
    reasoning_effort_floor: str | None = None
    tools_transport: str | None = None


class AnthropicSettings(BaseModel):
    """Anthropic-platform knobs (user profiles, etc.) (#1844, #1866)."""

    user_profiles: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Map daari end-user / key_id / team_id / client_id to an Anthropic "
            "user-profile id. Injected as anthropic-user-profile-id on the L6 "
            "Anthropic hop when the client did not send one."
        ),
    )
    inference_geo: Literal["us", "global"] | None = Field(
        default=None,
        description=(
            "Default Anthropic inference_geo (us or global) for /v1/messages and "
            "batch items that omit it. us pins L6 to US inference (#2792)."
        ),
    )
    thread_continue_soft: bool = Field(
        default=False,
        description=(
            "When true, thread.type=continue on local / non-Anthropic tiers is "
            "ignored with daari_meta.warning instead of HTTP 400 (#2093)."
        ),
    )
    analytics_api_key: str = Field(
        default="",
        description=(
            "Admin / read:analytics key for Usage and Cost Analytics reconcile "
            "(#2033). Supports secret://. Empty falls back to the frontier API "
            "key used by enforcement-sync."
        ),
    )
    enforcement_state_path: str = Field(
        default="~/.daari/anthropic-enforcement.json",
        description=(
            "JSON path for cached Anthropic user-profile enforcement status "
            "(#1866). Written by `daari anthropic enforcement-sync`."
        ),
    )
    enforcement_webhook_url: str = Field(
        default="",
        description=(
            "Optional webhook for enforcement start/end transitions (#1866). "
            "Empty disables. Signed like budget alerts when "
            "enforcement_webhook_secret is set."
        ),
    )
    enforcement_webhook_secret: str = Field(
        default="",
        description=(
            "HMAC secret for enforcement webhooks (X-Daari-Signature) (#1866)."
        ),
    )
    enforcement_webhook_secret_previous: str = Field(
        default="",
        description=(
            "Previous enforcement webhook HMAC secret during rotation grace "
            "(#1866)."
        ),
    )
    org_webhook_signing_secret: str = Field(
        default="",
        description=(
            "Anthropic organization webhook signing secret (whsec_…). "
            "Empty disables POST /v1/daari/webhooks/anthropic/org (#1875)."
        ),
    )
    org_webhook_signing_secret_previous: str = Field(
        default="",
        description=(
            "Previous Anthropic org webhook signing secret during rotation "
            "grace (#1875)."
        ),
    )


class FrontierSettings(RuntimeSettings):
    enabled: bool = False
    provider: str = "openai"
    model: str = "gpt-6-luna"
    service_tier: str | None = Field(
        default=None,
        description=(
            "Default service_tier pin for frontier.model when the client omits "
            "one. `flex` on a model that is not flex-capable is a daari doctor tip."
        ),
    )
    confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    base_url: str = "https://api.openai.com/v1"
    # Host for Codex personal access tokens (`at-…`). Empty disables rewrite.
    codex_base_url: str = Field(
        default="https://chatgpt.com/backend-api/codex",
        description=(
            "L6 base URL used when the frontier API key starts with `at-` "
            "(Codex PAT). Pins OpenAI Codex CHATGPT_CODEX_BASE_URL. Empty "
            "string disables the rewrite so `at-` keys keep frontier.base_url. "
            "Env: DAARI_FRONTIER__CODEX_BASE_URL (#2112)."
        ),
    )
    trusted_custom_hosts: list[str] = Field(
        default_factory=list,
        description=(
            "Exact hostnames allowed for private/custom frontier L6 base URLs "
            "(for example AWS PrivateLink vpce-*.vpce.amazonaws.com). Merged "
            "with the TRUSTED_CUSTOM_HOSTS env var (comma-separated). Loopback, "
            "RFC1918, link-local, and metadata endpoints are blocked by default "
            "unless listed here (#2529). A host-only entry covers ports 80/443; "
            "other ports need an exact `host:port` entry (#2781)."
        ),
    )
    # Ordered failover list (issue #109). Empty → use the scalar
    # provider/base_url/model + resolve_frontier_api_key() shorthand.
    # Each entry may set timeout_s / retry_attempts / retry_backoff_s (#712).
    providers: list[FrontierProviderConfig] = Field(
        default_factory=list,
        description=(
            "Ordered L6 failover chain. Optional per-entry `timeout_s`, "
            "`retry_attempts`, and `retry_backoff_s` fall back to "
            "`upstream.frontier_timeout_seconds` / `upstream.retry` when unset. "
            "Optional `provider_floor` (`zdr`, `data_collection: deny`, `only`, "
            "`ignore`, `allow_provisional_providers`) enforces an operator "
            "data-policy floor on every OpenRouter leg for that slot (#2418, #2513)."
        ),
    )
    allow_provisional_providers: bool = Field(
        default=True,
        description=(
            "When false, OpenRouter / marketplace L6 escalations exclude "
            "provisional providers (sending provider.allow_provisional_providers=false, "
            "adding frontier.provisional_providers to provider.ignore, and failing "
            "closed when all matching marketplace slots are provisional). "
            "Non-OpenRouter slots are unaffected. Default true (#2513)."
        ),
    )
    provisional_providers: list[str] = Field(
        default_factory=list,
        description=(
            "Additional OpenRouter provider slugs treated as provisional and "
            "unioned into provider.ignore when allow_provisional_providers is "
            "false (#2513)."
        ),
    )
    allow_safety_retention_openai: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for openai/* or OpenAI-hosted models, "
            "exclude Safety Retention endpoints (only full ZDR slots are eligible; "
            "fails closed on miss) and forward provider.allow_safety_retention_openai=false "
            "on OpenRouter legs. True or unset keeps today's ZDR slot selection (#2540)."
        ),
    )
    allow_safety_retention_google: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for google/* or Google-hosted models, "
            "exclude Safety Retention endpoints (only full ZDR slots are eligible; "
            "fails closed on miss) and forward provider.allow_safety_retention_google=false "
            "on OpenRouter legs. True or unset keeps today's ZDR slot selection (#2553)."
        ),
    )
    allow_safety_retention_other: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for models outside the named OpenAI/Google "
            "classes, exclude Safety Retention endpoints (only full ZDR slots are eligible; "
            "fails closed on miss) and forward provider.allow_safety_retention_other=false "
            "on OpenRouter legs. True or unset keeps today's ZDR slot selection (#2553)."
        ),
    )
    # Operator overrides merged over the builtin gpt-6-astra table (#1173).
    param_compat: dict[str, FrontierParamCompatSettings] = Field(
        default_factory=dict,
        description=(
            "Per-model frontier parameter compatibility overrides. Merged over "
            "the builtin table (e.g. gpt-6-astra); empty keeps defaults."
        ),
    )
    # 0 = unlimited. When today's estimated spend reaches the cap, daari stops
    # escalating to L6 and serves the best local answer instead.
    daily_budget_usd: float = Field(default=0.0, ge=0.0)
    # 0 = unlimited. Same hard-cap behavior over the calendar month (T5a).
    monthly_budget_usd: float = Field(default=0.0, ge=0.0)
    # Crossing this fraction of any budget still serves L6 but attaches
    # daari_meta.warning = "frontier_budget_warning" (T5a).
    soft_budget_ratio: float = Field(default=0.8, ge=0.0, le=1.0)
    # Regex-scrub emails/phones/SSNs/cards/IPs from the outbound L6 copy
    # only; local processing sees the original text (T5c).
    scrub_pii: bool = False
    price_per_1k_tokens: float = 0.002
    # Strip daari-internal system hints, collapse duplicate system prompts,
    # and trim history before escalating to L6 (frontier tokens cost money).
    slim_prompts: bool = True
    max_history_messages: int = 8
    # Mark the stable system prefix for provider-side prompt caching
    # (Anthropic cache_control; OpenAI caches automatically). Trust PRD T2a.
    prompt_cache: bool = True
    # Opt-in Anthropic top-level auto caching (#2221 / Portkey 2.33.0 parity).
    auto_caching: bool = Field(
        default=False,
        description=(
            "When true, Anthropic-bound L6 payloads get top-level "
            "cache_control: {type: ephemeral} (Portkey 2.33.0 auto caching). "
            "A caller-supplied top-level cache_control is preserved and not "
            "overwritten. Block-level prompt_cache marking is unchanged. "
            "Default off. YAML / env DAARI_FRONTIER__AUTO_CACHING only "
            "(not config-editor ownership)."
        ),
    )
    # Relevance-prune long context before L6 (Trust PRD T2c). Opt-in.
    compress_context: bool = False
    compress_target_ratio: float = 0.6
    # Default drop_block on preserved-thinking Claude when replaying thinking
    # blocks after prefix mutation (compress/compact/failover) (#2196).
    thinking_binding_drop_block: bool = Field(
        default=True,
        description=(
            "When true (default), L6 Anthropic requests that replay thinking "
            "blocks on preserved-thinking Claude models (Fable/Mythos any; "
            "Sonnet/Haiku/Opus ≥ 5.5) merge the thinking-binding-controls "
            "beta and set thinking.block_binding.prefix_mismatch_behavior="
            "drop_block so compress/compact/failover do not 400. Set false "
            "to pin pre-binding API behavior. "
            "Env: DAARI_FRONTIER__THINKING_BINDING_DROP_BLOCK."
        ),
    )
    # Default for POST /v1/images/* when the client omits `model` (#2249).
    # Independent of frontier.model (chat) so a chat-default id is never
    # silently sent to the images surface.
    images_default_model: str = Field(
        default="gpt-image-2.6-flare",
        description=(
            "Default model for POST /v1/images/generations, /edits, and "
            "/variations when the request omits `model`. Ships as the "
            "token-billed gpt-image-2.6-flare (not dall-e-3). "
            "Env: DAARI_FRONTIER__IMAGES_DEFAULT_MODEL (#2249)."
        ),
    )


class CategoryPolicy(BaseModel):
    tier: str | None = None  # L3 | L4 | L5; None keeps weight-based choice
    cache: str = "default"  # default | skip
    # Per-category cache max age in seconds (e.g. shorter for doc_qa).
    # None inherits the global cache.l0/l1 ttl_seconds.
    ttl_seconds: float | None = None
    # Per-category latency budget in ms (Trust PRD T3b). None inherits
    # routing.latency_budget_ms.
    latency_budget_ms: int | None = None


class ShadowRule(BaseModel):
    """Copy a session-bucketed sample of a source model's traffic (#2782)."""

    id: str = Field(
        default="",
        description="Stable rule id for traces and per-rule stats. Empty uses source→target.",
    )
    source: str = Field(
        ...,
        min_length=1,
        description="fnmatch pattern against the requested or served model id.",
    )
    target: str = Field(
        ...,
        min_length=1,
        description="Local tier (L3–L5), L6, or an exact local model id.",
    )
    sample_percent: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Percent of sessions copied to the target. Sticky per session id.",
    )

    @field_validator("id", "source", "target", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("target")
    @classmethod
    def _upper_tier_target(cls, value: str) -> str:
        upper = value.upper()
        return upper if upper in {"L3", "L4", "L5", "L6"} else value

    @model_validator(mode="after")
    def _default_id(self) -> ShadowRule:
        if not self.source:
            raise ValueError("shadow_rules source must be a non-empty model pattern")
        if not self.target:
            raise ValueError("shadow_rules target must be a tier or local model")
        if not self.id:
            self.id = f"{self.source}->{self.target}"
        return self


class SignalOverrideRule(BaseModel):
    """Match request-fact signals and apply an existing routing lever (#1996)."""

    id: str = Field(
        default="",
        description="Stable rule id for traces / Prometheus ``rule`` label.",
    )
    match: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Match on signal keys (has_images, has_tools, tool_count, "
            "approx_context_tokens bucket, client_agent, category, complexity, "
            "phase, tags/tag). Equality for scalar keys; tags/tag uses set "
            "intersection against request tags (X-Daari-Tags and/or "
            "metadata.tags). All listed keys must match; first winning rule "
            "applies (#1996, #2078)."
        ),
    )
    category: str | None = Field(
        default=None,
        description="When set, replace the heuristic profile category.",
    )
    max_tier: Literal["L3", "L4", "L5"] | None = Field(
        default=None,
        description="When set, cap the local tier like X-Daari-Tier-Cap for this request.",
    )
    tier_pin: Literal["L3", "L4", "L5"] | None = Field(
        default=None,
        description="When set, pin the initial tier like X-Daari-Tier-Override.",
    )
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh"] | None = Field(
        default=None,
        description=(
            "When set, pin reasoning_effort only if the client omitted it "
            "(#2162). Accepted: minimal|low|medium|high|xhigh. "
            "xhigh is forwarded on Gemini 4 Hydrogen/Neon and omitted on local think."
        ),
    )

    @model_validator(mode="after")
    def _validate_match_and_levers(self) -> SignalOverrideRule:
        from daari.router.signals import CONTEXT_TOKEN_BUCKETS, SIGNAL_KEYS

        rule_id = self.id or "<unnamed>"
        if not self.match:
            raise ValueError(
                f"signal_overrides rule {rule_id!r} has an empty match "
                "(dead rule; every override needs at least one signal key)"
            )
        if (
            self.category is None
            and self.max_tier is None
            and self.tier_pin is None
            and self.reasoning_effort is None
        ):
            raise ValueError(
                f"signal_overrides rule {rule_id!r} sets no lever "
                "(set category, max_tier, tier_pin, and/or reasoning_effort)"
            )
        from daari.router.signals import TAG_MATCH_KEYS

        for key, value in self.match.items():
            if key not in SIGNAL_KEYS:
                raise ValueError(
                    f"signal_overrides rule {rule_id!r} has unknown match key "
                    f"{key!r} (allowed: {sorted(SIGNAL_KEYS)})"
                )
            if key in TAG_MATCH_KEYS:
                if isinstance(value, str):
                    tags = [value.strip()] if value.strip() else []
                elif isinstance(value, list):
                    if not all(isinstance(item, str) for item in value):
                        raise ValueError(
                            f"signal_overrides rule {rule_id!r} match[{key!r}] "
                            "must be a string or list of strings"
                        )
                    tags = [item.strip() for item in value if item.strip()]
                else:
                    raise ValueError(
                        f"signal_overrides rule {rule_id!r} match[{key!r}] "
                        "must be a string or list of strings"
                    )
                if not tags:
                    raise ValueError(
                        f"signal_overrides rule {rule_id!r} match[{key!r}] "
                        "must list at least one non-empty tag"
                    )
                continue
            if value is not None and not isinstance(value, (str, bool, int)):
                raise ValueError(
                    f"signal_overrides rule {rule_id!r} match[{key!r}] has "
                    f"invalid type {type(value).__name__} "
                    "(allowed: str | bool | int | None)"
                )
            if key == "approx_context_tokens":
                if not isinstance(value, str) or value not in CONTEXT_TOKEN_BUCKETS:
                    raise ValueError(
                        f"signal_overrides rule {rule_id!r} "
                        f"approx_context_tokens must be one of "
                        f"{sorted(CONTEXT_TOKEN_BUCKETS)}, got {value!r}"
                    )
        return self


class CompactToFitSettings(BaseModel):
    """Trim oversized history before L6; never drop tool-call payloads (#1340)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, chat history is compacted to max_messages / max_tokens "
            "before L6. System messages and tool-call payloads are never "
            "deleted; if the remainder still exceeds the cap, history is left "
            "oversized (fail closed). A successful trim records tokens_before / "
            "tokens_after on the compact_to_fit trace step and increments "
            "compact_to_fit_tokens_dropped on /v1/daari/stats. Default off. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )
    max_messages: int = Field(
        default=32,
        ge=1,
        description=(
            "Keep at most this many messages when compact_to_fit is on. "
            "Positive integer. Editable via config editor ownership."
        ),
    )
    max_tokens: int = Field(
        default=0,
        ge=0,
        description=(
            "Approximate token budget (chars/4) when compact_to_fit is on. "
            "0 disables the token cap. Non-negative integer. Editable via "
            "config editor ownership."
        ),
    )


class StallEscalationSettings(BaseModel):
    """Bump a stuck agent loop one tier from request-visible history (#357)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, N identical tool calls in the last window, or N "
            "consecutive error tool results, escalate the chosen tier by one. "
            "Default off."
        ),
    )
    repeats: int = Field(
        default=3,
        ge=1,
        description="Identical calls or consecutive error results required to stall.",
    )
    window: int = Field(
        default=6,
        ge=1,
        description="How many recent tool calls are inspected for identical repeats.",
    )


class PhaseRoutingSettings(BaseModel):
    """Tier agent turns by explore / implement / verify phase from tool history (#374)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, the last window of tool-call names classifies the turn "
            "as explore / implement / verify and adjusts the heuristic tier. "
            "Default off."
        ),
    )
    window: int = Field(
        default=6,
        ge=1,
        description="How many recent tool-call names are classified for phase.",
    )
    # Relative ladder deltas (int) or absolute tier labels (L3|L4|L5).
    explore: int | str = Field(
        default=-1,
        description="Tier adjustment for explore-phase turns. Default -1 (floor L3).",
    )
    implement: int | str = Field(
        default=0,
        description="Tier adjustment for implement-phase turns. Default 0.",
    )
    verify: int | str = Field(
        default=0,
        description="Tier adjustment for verify-phase turns. Default 0.",
    )


class DecisionClassifierSettings(BaseModel):
    """Optional Ollama systemone difficulty hop before local tier pick (#1292)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, Ask (and optionally Agent) turns call Ollama "
            "/v1/systemone before the heuristic tier pick. Default off. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )
    model: str = Field(
        default="nimble",
        description=(
            "Decision model name proxied to Ollama /v1/systemone. "
            "Editable via config editor ownership."
        ),
    )
    timeout_seconds: float = Field(
        default=5.0,
        ge=0.1,
        description=(
            "Classifier request timeout; on timeout fall back to heuristics. "
            "Editable via config editor ownership."
        ),
    )
    agent_turns: bool = Field(
        default=False,
        description=(
            "When true, also classify agent/tool turns. Default false (Ask only). "
            "Editable via config editor ownership."
        ),
    )


class OrgPoolSettings(BaseModel):
    """Shared org GPU inference pool between local L5 and frontier L6 (issue #118)."""

    enabled: bool = False
    base_url: str = ""
    model: str = ""
    # Tier label recorded in daari_meta (L5.5 conceptually; stored as L5-org).
    tier: str = "L5-org"


class LocalBackendSettings(BaseModel):
    """One local inference host in the per-tier pool (issue #170)."""

    id: str = ""
    base_url: str = ""
    kind: str = "ollama"
    model: str = ""
    tiers: list[str] = Field(default_factory=lambda: ["L3", "L4", "L5"])
    failure_threshold: int = 3
    cooldown_seconds: float = 30.0


class LocalPoolSettings(BaseModel):
    """Health-checked local backend pool (issue #170). Empty backends → ollama.base_url."""

    strategy: str = Field(
        default="least_outstanding",
        description="Host pick: least_outstanding or round_robin. Warm models still win ties.",
    )
    health_interval_seconds: float = Field(
        default=15.0,
        description="Background health-check interval. Requests use the last snapshot.",
    )
    frontier_fallback: bool = Field(
        default=False,
        description=(
            "When true and every local backend for the chosen tier is down or "
            "circuit-open, escalate to L6 instead of raising BackendUnavailable. "
            "Respects no_frontier, allowlists, budgets, and PII scrub. Default "
            "false so outages stay a hard 503 unless opted in (#846)."
        ),
    )
    backends: list[LocalBackendSettings] = Field(default_factory=list)


class RoutingSettings(RuntimeSettings):
    prefer: Literal["latency", "accuracy", "balanced", "cost"] = "balanced"
    confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    category_policies: dict[str, CategoryPolicy] = Field(default_factory=dict)
    signal_overrides: list[SignalOverrideRule] = Field(
        default_factory=list,
        description=(
            "Opt-in list of request-fact signal matches that apply category / "
            "max_tier / tier_pin / reasoning_effort levers before local tier "
            "pick (#1996/#2162). Empty "
            "(default) leaves routing unchanged. First match wins. Documented "
            "in the routing-tiers guide. Editable via GET/PATCH "
            "/v1/daari/config ownership (config editor; full list replacement) "
            "(#2014)."
        ),
    )
    baggage_to_tags: bool = Field(
        default=False,
        description=(
            "When true, parse the W3C baggage request header and union each "
            "member key as a baggage:<key> tag with X-Daari-Tags / metadata.tags "
            "(#2153). Values are not copied into tags (cardinality). Malformed "
            "members are dropped. Default off. Documented next to X-Daari-Tags. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor) "
            "(#2207)."
        ),
    )
    # Cap the local tier chosen for chat/Ask requests (L3|L4|L5). None keeps
    # the weight/length heuristics unbounded. X-Daari-Tier-Cap header wins.
    max_tier_for_chat: Literal["L3", "L4", "L5"] | None = None
    # Global latency budget in ms enforced against `daari profile` data
    # (Trust PRD T3b). 0 disables. X-Daari-Latency-Budget header wins.
    latency_budget_ms: int = Field(default=0, ge=0)
    # Prefer already-loaded Ollama models on weight ties (Trust PRD T3c).
    warm_model_preference: bool = True
    # Bias initial local tier toward better recent stream TTFT (#529). Off by default.
    ttft_aware: bool = Field(
        default=False,
        description=(
            "When true, after the heuristic pick, prefer a faster local tier "
            "(L3..heuristic) with enough recent TTFT samples and a lower "
            "configured percentile. Default off."
        ),
    )
    ttft_percentile: float = Field(
        default=0.95,
        ge=0.5,
        le=0.99,
        description="TTFT histogram percentile used when ttft_aware is true.",
    )
    ttft_min_samples: int = Field(
        default=20,
        ge=1,
        description="Minimum TTFT samples per tier before ttft_aware may prefer it.",
    )
    # Use the trained personal classifier (`daari learn train-router`) to
    # override heuristic categorization when confident (Trust PRD Train 4).
    learned_router: bool = False
    # When True, client reasoning_effort=high biases local tier selection
    # upward (and marks the profile complex). Default off (#297).
    reasoning_effort_escalation: bool = False
    stream_fallback_continue: bool = Field(
        default=False,
        description=(
            "When true, a streaming local/L6 hop that dies after ≥1 content "
            "token was sent continues on the next tier/slot (local first, "
            "frontier last) with the partial replayed into the transcript. "
            "Text-only: if any tool_calls delta was already delivered, refuse "
            "continue and surface stream_incomplete (#2303). Default off keeps "
            "today's in-band stream_incomplete behavior. Honors no_frontier / "
            "X-Daari-No-Frontier (never escalates to L6 when forbidden). "
            "Editable via config editor ownership."
        ),
    )
    compact_to_fit: CompactToFitSettings = Field(
        default_factory=CompactToFitSettings,
        description=(
            "Opt-in trim of oversized history before L6. Off unless enabled. "
            "Tool-call payloads are never silently deleted."
        ),
    )
    stall_escalation: StallEscalationSettings = Field(
        default_factory=StallEscalationSettings,
        description="Stuck-loop bump from tool-call history. Off unless enabled.",
    )
    phase_routing: PhaseRoutingSettings = Field(
        default_factory=PhaseRoutingSettings,
        description=(
            "Subtask/phase tier adjustment from tool-call names. Off unless enabled."
        ),
    )
    decision_classifier: DecisionClassifierSettings = Field(
        default_factory=DecisionClassifierSettings,
        description=(
            "Optional Ollama /v1/systemone difficulty hop before local tier pick. "
            "Off by default (#1292)."
        ),
    )
    # Keep an agent session on the model that planned the task across tool
    # continuations. Default off — unshipped behavior is unchanged (#356).
    session_affinity: bool = Field(
        default=False,
        description=(
            "When true, a tool-result continuation or an unchanged user-turn "
            "prefix reuses the session's prior tier instead of re-running "
            "rules. A new human turn re-routes. Default off."
        ),
    )
    session_affinity_ttl_seconds: float = Field(
        default=1800.0,
        ge=0.0,
        description=(
            "How long a session pin (and the session cost-avoided rollup) is "
            "reused. 0 keeps the pin until process restart (in-process) or "
            "without a Redis TTL when cache.backend=redis. Ignored unless "
            "session_affinity is true."
        ),
    )
    # When on, tool-result continuations reuse the prior user-turn category /
    # complexity instead of re-running build_prompt_profile (#389). Default off.
    classify_user_turn: bool = Field(
        default=False,
        description=(
            "When true, a tool-result continuation (no new user text) reuses "
            "the previous profile's category/complexity. Phase routing and "
            "stall escalation still inspect tool history. A new user message "
            "re-profiles. Default off."
        ),
    )
    # UA shortcut when classify_user_turn is off (#421). Default on.
    classify_user_turn_agents: bool = Field(
        default=True,
        description=(
            "When classify_user_turn is false, still reuse profiles on "
            "tool-result continuations for agent User-Agents (cursor, "
            "claude-code, claude code, codex). Set false to disable the "
            "shortcut. Ignored when classify_user_turn is true (applies to "
            "every client). Default on."
        ),
    )
    harness_aware_profile: bool = Field(
        default=True,
        description=(
            "When true, complexity/category ignore system catalogs and "
            "recognized Codex/Claude Code harness blocks (system-reminder, "
            "environment_context, recommended_plugins, user_instructions, "
            "environments_instructions, agents.md envelope). prompt_tokens_est "
            "still counts the full request (#418, #541). Default on (no-op "
            "without those markers)."
        ),
    )
    context_window_escalation: bool = Field(
        default=True,
        description=(
            "When true, pick a higher local tier before the first hop if the "
            "prompt estimate exceeds that tier's known context window (#385)."
        ),
    )
    context_window_escalation_buffer: float = Field(
        default=0.95,
        ge=0.0,
        le=1.0,
        description="Escalate when estimated tokens exceed window * buffer.",
    )
    context_windows: dict[str, int] = Field(
        default_factory=lambda: {"L3": 8192, "L4": 32768, "L5": 131072},
        description="Known context windows (tokens) per local tier. Missing = unknown, left alone.",
    )
    # Shadow evals for tier decisions (#318): replay this fraction of requests
    # served by a local tier at a comparison tier in the background and record
    # answer divergence per category. 0 disables.
    shadow_sample_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description=(
            "Fraction of local-tier responses replayed in the background at "
            "shadow_compare_tier to measure tier divergence. 0 disables."
        ),
    )
    # "" = highest configured local tier. L6 is only honoured while
    # shadow_daily_usd > 0 so shadow traffic can never spend unbounded.
    shadow_compare_tier: Literal["", "L3", "L4", "L5", "L6"] = Field(
        default="",
        description=(
            "Tier to replay sampled requests at. Empty = highest configured local "
            "tier; L6 requires shadow_daily_usd > 0."
        ),
    )
    shadow_daily_usd: float = Field(
        default=0.0,
        ge=0.0,
        description="Daily spend cap for L6 shadow replays. 0 forbids L6 shadow runs.",
    )
    shadow_rules: list[ShadowRule] = Field(
        default_factory=list,
        description=(
            "Opt-in shadow routing rules (#2782): copy a session-bucketed sample of "
            "a source model's traffic to a local tier or exact local model without "
            "changing the client response. Each rule has source (fnmatch), target "
            "(L3–L5, L6, or local model id), and sample_percent (0–100). Example: "
            '[{"id": "cutover-gpt", "source": "gpt-*", "target": "L5", '
            '"sample_percent": 10}]. L6 targets honor shadow_daily_usd. Empty '
            "(default) leaves only shadow_sample_rate in effect."
        ),
    )
    # Org inference pool (device-local → org pool → frontier).
    org_pool: OrgPoolSettings = Field(default_factory=OrgPoolSettings)
    local_pool: LocalPoolSettings = Field(default_factory=LocalPoolSettings)
    virtual_models: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Named virtual models: client-facing name → ordered non-empty list of "
            "candidate model ids (local tier L3–L5, configured models.* id, or L6 / "
            "provider/model frontier id). When request.model matches a name, try "
            "candidates in order; on typed backend-unavailable / circuit-open continue "
            "to the next. Empty map (default) leaves routing unchanged. Respects "
            "no_frontier, allowlists, budgets, and PII scrub before any L6 candidate "
            "(#2023). Editable via GET/PATCH /v1/daari/config ownership (full map "
            "replacement) (#2051)."
        ),
    )
    virtual_model_service_tier: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Optional service_tier pin per routing.virtual_models name. "
            "`flex` on a candidate that is not flex-capable is a daari doctor tip."
        ),
    )
    virtual_model_selection: Literal["ordered", "performance", "cost"] = Field(
        default="ordered",
        description=(
            "How to order virtual_models candidates before failover (#2052, #2164). "
            "'ordered' (default) keeps the configured list order. 'performance' "
            "prefers the healthiest candidate by in-process EWMA of realized "
            "latency and error rate (config position is the tiebreak). 'cost' "
            "orders by blended $/1M from the in-tree pricing table "
            "(3:1 input:output); local and unpriced candidates sort as 0 and "
            "keep config order among themselves. Breaker-open candidates are "
            "skipped. Strict failover on BackendUnavailable is unchanged. "
            "Stats expose the EWMA snapshot; fleet/Redis sharing is out of "
            "scope for v1."
        ),
    )
    virtual_model_latency_slo_ms: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Opt-in latency SLO (ms) per virtual-model name for performance "
            "and cost selection (#2086, #2164). When set, within-SLO EWMA "
            "candidates (or cold starts with no samples) rank before over-SLO "
            "ones; within each bucket performance keeps error/latency/index "
            "sort and cost keeps blended-rate/index sort. Ignored in ordered "
            "mode (map may still be stored). Keys must name an entry in "
            "routing.virtual_models; values must be positive. Editable via "
            "GET/PATCH /v1/daari/config ownership (full map replacement) "
            "(#2125)."
        ),
    )

    @field_validator("shadow_compare_tier", mode="before")
    @classmethod
    def _upper_tier(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("virtual_model_selection", mode="before")
    @classmethod
    def _virtual_model_selection_lower(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("virtual_models")
    @classmethod
    def _virtual_models_nonempty(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        if not value:
            return {}
        cleaned: dict[str, list[str]] = {}
        for name, candidates in value.items():
            key = str(name).strip()
            if not key:
                raise ValueError("routing.virtual_models keys must be non-empty names")
            items = [str(c).strip() for c in (candidates or []) if str(c).strip()]
            if not items:
                raise ValueError(
                    f"routing.virtual_models[{key!r}] must be a non-empty list of model ids"
                )
            cleaned[key] = items
        return cleaned

    @field_validator("virtual_model_latency_slo_ms", mode="before")
    @classmethod
    def _virtual_model_latency_slo_clean(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError(
                "routing.virtual_model_latency_slo_ms must be a mapping of "
                "virtual-model name → positive ms"
            )
        cleaned: dict[str, float] = {}
        for name, raw in value.items():
            key = str(name).strip()
            if not key:
                raise ValueError(
                    "routing.virtual_model_latency_slo_ms keys must be non-empty names"
                )
            try:
                ms = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"routing.virtual_model_latency_slo_ms[{key!r}] must be a positive number"
                ) from exc
            if ms <= 0:
                raise ValueError(
                    f"routing.virtual_model_latency_slo_ms[{key!r}] must be positive"
                )
            cleaned[key] = ms
        return cleaned

    @model_validator(mode="after")
    def _virtual_model_latency_slo_names(self) -> RoutingSettings:
        slo = self.virtual_model_latency_slo_ms or {}
        if not slo:
            return self
        known = set(self.virtual_models or {})
        for name in slo:
            if name not in known:
                raise ValueError(
                    f"routing.virtual_model_latency_slo_ms[{name!r}] has no matching "
                    "entry in routing.virtual_models"
                )
        return self


class ToolsSettings(BaseModel):
    unknown: str = "deny"  # deny | ask
    allow: list[str] = Field(
        default_factory=lambda: [
            "git status",
            "git diff",
            "pytest",
            "eslint *",
        ]
    )
    block: list[str] = Field(
        default_factory=lambda: [
            "rm *",
            "curl *| sh",
            "*> /dev/*",
        ]
    )
    timeout_seconds: float = 30.0


class ContextSettings(BaseModel):
    enabled: bool = True
    path: str = "~/.daari/context/commands"


class UpstreamRetrySettings(BaseModel):
    attempts: int = Field(
        default=3,
        description=(
            "Total attempts per upstream call, counting the first. `1` disables "
            "retries. Only transient failures are retried (408, 429, 5xx, connect "
            "and read timeouts); a 401 or malformed body fails immediately."
        ),
    )
    base_delay_ms: int = Field(
        default=200,
        description="First backoff, doubled per retry up to `max_delay_ms`.",
    )
    max_delay_ms: int = Field(
        default=5_000, description="Ceiling for a single backoff interval."
    )
    jitter: float = Field(
        default=0.5,
        description=(
            "Fraction of each backoff that is randomized, keeping the delay in "
            "[d*(1-jitter), d]. Spreads retries from requests that failed "
            "together instead of returning them in lockstep."
        ),
    )
    failover_on_http_5xx: bool = Field(
        default=False,
        description=(
            "When true, treat any HTTP 500–599 as retryable/failover-eligible "
            "(Kong http_5xx parity), including statuses outside the default "
            "allowlist such as 501 or 522. Default false keeps the conservative "
            "RETRYABLE_STATUS set so permanent 501s are not retried."
        ),
    )


class UpstreamSettings(BaseModel):
    """Timeouts and retries for calls daari makes to model backends (#159)."""

    local_timeout_seconds: float = Field(
        default=120.0,
        description=(
            "Request timeout for local backends (Ollama, MLX). Generous because a "
            "large local model on a cold start can be genuinely slow."
        ),
    )
    frontier_timeout_seconds: float = Field(
        default=90.0,
        description=(
            "Request timeout for frontier (L6) providers. Lower than local, since "
            "a hosted API that has not answered in 90s is usually not going to."
        ),
    )
    request_deadline_seconds: float | None = Field(
        default=None,
        description=(
            "Optional wall-clock budget for one request across cache, local, and "
            "frontier hops. Each upstream call uses min(tier timeout, remaining). "
            "Unset or 0 keeps per-tier timeouts only. The X-Daari-Deadline-Ms "
            "header overrides this."
        ),
    )
    retry: UpstreamRetrySettings = Field(default_factory=UpstreamRetrySettings)
    pool_max_connections: int = Field(
        default=100,
        description=(
            "Max concurrent connections across the shared upstream httpx pool "
            "(Ollama, OpenAI-compat, MLX, frontier, embedder, TTS, ASR)."
        ),
    )
    pool_keepalive_connections: int = Field(
        default=20,
        description=(
            "Max idle keepalive connections retained in the shared upstream "
            "httpx pool. Cuts TCP/TLS handshake cost on repeated local hops."
        ),
    )
    distrust_emudhra_ca: bool = Field(
        default=True,
        description=(
            "When true (default), outbound httpx clients (frontier, MCP egress, "
            "TTS, org-cache, shared pools) use a CA bundle with eMudhra/emSign "
            "roots removed — LiteLLM 1.106.3 / Kong / Portkey parity. Set false "
            "only if you must trust those roots; daari doctor tips when off while "
            "certifi still ships them. Env: DAARI_UPSTREAM__DISTRUST_EMUDHRA_CA."
        ),
    )


class ModelPriceBaseline(BaseModel):
    """Post-window rates for a catalog entry with ``effective_to`` (#2297)."""

    input_per_1m: float | None = None
    output_per_1m: float | None = None
    cached_input_per_1m: float | None = None
    cache_write_1h_per_1m: float | None = None
    cache_write_per_1m: float | None = None
    cache_write_30m_per_1m: float | None = None
    cache_write_12h_per_1m: float | None = None
    input_threshold_tokens: int | None = None
    above_input_per_1m: float | None = None
    above_output_per_1m: float | None = None
    usd_per_minute: float | None = None
    # OpenAI Live standby (WebRTC idle / speech-wake) duration rate (#2394).
    usd_per_minute_standby: float | None = None
    usd_per_page: float | None = None
    # Duration catalog unit when usd_per_minute* applies (e.g. "per_minute").
    billing_unit: str | None = None


class ModelPrice(BaseModel):
    """USD per 1M tokens, which is how providers quote list prices."""

    # Optional when alias_of / pricing_provider resolves rates from the catalog (#2005).
    input_per_1m: float | None = None
    output_per_1m: float | None = None
    # Providers discount cached prompt prefixes; None means bill at input rate.
    cached_input_per_1m: float | None = None
    # Anthropic prompt-cache write at 1h TTL (2× base input). Missing TTL / 5m
    # keeps today's rate (input_per_1m for write tokens) unless
    # cache_write_per_1m is set (#434 / #1520).
    cache_write_1h_per_1m: float | None = None
    # Explicit 5m / default cache-write rate (e.g. Haiku 5.5 $0.125 = 1.25×).
    cache_write_per_1m: float | None = None
    # OpenAI Responses prompt-cache write totals (not surcharges): 1.25× / 2.5×
    # input for GPT-5.6+ at 30m / 12h (#1843).
    cache_write_30m_per_1m: float | None = None
    cache_write_12h_per_1m: float | None = None
    # Long-context tier: once prompt tokens reach the threshold, the whole
    # request is billed at the above-* rates (#411 / gpt-6-astra >272K).
    input_threshold_tokens: int | None = None
    above_input_per_1m: float | None = None
    above_output_per_1m: float | None = None
    # Hosted ASR (whisper / gpt-transcribe) bills per audio minute when the
    # upstream response has no token ``usage`` block (#2250). Also the active
    # duration rate for OpenAI Live models (#2394).
    usd_per_minute: float | None = None
    # OpenAI Live standby (WebRTC idle / speech-wake) duration rate (#2394).
    usd_per_minute_standby: float | None = None
    # Hosted OCR (mistral-ocr-latest) bills per page from ``usage_info.pages_processed`` (#2282).
    usd_per_page: float | None = None
    # Duration catalog unit when usd_per_minute* applies (e.g. "per_minute").
    billing_unit: str | None = None
    # When set (e.g. 2.0), Han / CJK ideographs count as this many billable
    # characters for ``billing_unit=per_character`` speech legs (#2543).
    han_character_weight: float | None = None
    # Promo / intro window end (ISO 8601 date or datetime, UTC). On or after
    # this instant, ``baseline`` rates bill instead of the top-level rates (#2297).
    effective_to: str | None = None
    baseline: ModelPriceBaseline | None = None
    # Bill this id like another catalog / configured key (LiteLLM pricing_provider).
    # Set in config.yaml (not live-editable via the config editor ownership subset).
    alias_of: str | None = Field(
        default=None,
        description=(
            "Optional catalog key to inherit rates from (longest-key match). "
            "Explicit rate fields on this entry override the aliased values. "
            "Set in config.yaml; not live-editable via the config editor ownership subset."
        ),
    )
    pricing_provider: str | None = Field(
        default=None,
        description=(
            "Synonym for alias_of (LiteLLM model_info.pricing_provider). "
            "alias_of wins when both are set."
        ),
    )
    # ISO date the model launched. After 2026-11-17, Flex is off unless
    # supports_flex is explicitly true.
    launched: str | None = None
    # Catalog Flex capability. None derives from launch date and family rules.
    supports_flex: bool | None = None

    @model_validator(mode="after")
    def _require_rates_or_alias(self) -> ModelPrice:
        alias = (self.alias_of or self.pricing_provider or "").strip()
        if alias:
            return self
        if self.input_per_1m is None or self.output_per_1m is None:
            raise ValueError(
                "input_per_1m and output_per_1m are required unless "
                "alias_of or pricing_provider is set"
            )
        return self


# OpenAI retirement calendar shipped so doctor / 410 / /v1/models light up
# without operator config (#1653). Operator `models.lifecycle` keys win.
# Dates from https://developers.openai.com/api/docs/deprecations (2026-10-14).
# Anthropic Opus 4.5 row from the Claude Platform release notes (2026-11-23);
# optional ``migrate_to`` names the documented successor (#2439).
_DEFAULT_MODEL_LIFECYCLE: dict[str, dict[str, Any]] = {
    # Anthropic 2027-01-22 retirement (announced 2026-11-23) — migrate to Opus 5.5.
    "claude-opus-4-5": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-11-23",
        "retires_at": "2027-01-22",
        "migrate_to": "claude-opus-5-5",
    },
    "claude-opus-4-5-20251101": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-11-23",
        "retires_at": "2027-01-22",
        "migrate_to": "claude-opus-5-5",
    },
    # 2027-01-14 wave (announced 2026-10-14) — still serving; replace with gpt-6-luna.
    "gpt-4o": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-14",
        "retires_at": "2027-01-14",
    },
    "gpt-4o-mini": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-14",
        "retires_at": "2027-01-14",
    },
    "gpt-4.1": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-14",
        "retires_at": "2027-01-14",
    },
    "gpt-4.1-mini": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-14",
        "retires_at": "2027-01-14",
    },
    # 2026-10-23 wave (announced 2026-04-22).
    "gpt-4-turbo": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-04-22",
        "retires_at": "2026-10-23",
    },
    "gpt-4o-2024-05-13": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-04-22",
        "retires_at": "2026-10-23",
    },
    "o1": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-04-22",
        "retires_at": "2026-10-23",
    },
    "o3-mini": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-04-22",
        "retires_at": "2026-10-23",
    },
    "o4-mini": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-04-22",
        "retires_at": "2026-10-23",
    },
    # Already shut down — fail-closed 410 without operator config.
    "chatgpt-4o-latest": {
        "lifecycle": "retired",
        "deprecated_at": "2025-11-18",
        "retires_at": "2026-02-17",
    },
    "gpt-5.2-chat-latest": {
        "lifecycle": "retired",
        "deprecated_at": "2026-05-08",
        "retires_at": "2026-08-10",
    },
    # OpenAI Speech shutdown 2027-01-06 (announced 2026-10-01). Replacement
    # gpt-realtime-2.1-mini cannot run on POST /v1/audio/speech (#2852).
    "tts-1": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-01",
        "retires_at": "2027-01-06",
    },
    "tts-1-hd": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-01",
        "retires_at": "2027-01-06",
    },
    "gpt-4o-mini-tts": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-10-01",
        "retires_at": "2027-01-06",
    },
    # OpenAI ASR: snapshot 2027-01-20; family 2027-02-26. Chat prefixes must
    # not swallow these ids (#2852).
    "gpt-4o-mini-transcribe-2025-03-20": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-07-20",
        "retires_at": "2027-01-20",
    },
    "whisper-1": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-08-26",
        "retires_at": "2027-02-26",
    },
    "gpt-4o-transcribe": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-08-26",
        "retires_at": "2027-02-26",
    },
    "gpt-4o-transcribe-diarize": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-08-26",
        "retires_at": "2027-02-26",
    },
    "gpt-4o-mini-transcribe": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-08-26",
        "retires_at": "2027-02-26",
    },
    "gpt-4o-mini-transcribe-2025-12-15": {
        "lifecycle": "deprecated",
        "deprecated_at": "2026-08-26",
        "retires_at": "2027-02-26",
    },
}


def merged_model_lifecycle(settings: Any = None) -> dict[str, dict[str, Any]]:
    """Stock OpenAI waves under operator ``models.lifecycle`` overrides (#1653)."""
    raw: dict[str, Any] = {}
    if settings is not None:
        raw = getattr(getattr(settings, "models", None), "lifecycle", None) or {}
    if not isinstance(raw, dict):
        raw = {}
    merged: dict[str, dict[str, Any]] = {
        key: dict(value) for key, value in _DEFAULT_MODEL_LIFECYCLE.items()
    }
    for key, value in raw.items():
        if isinstance(value, dict):
            merged[str(key)] = dict(value)
    return merged


def merged_anthropic_speed_lifecycle(settings: Any = None) -> dict[str, dict[str, Any]]:
    """Re-export: stock Anthropic speed sunsets + operator overrides (#2053)."""
    from daari.pricing import merged_anthropic_speed_lifecycle as _merged

    return _merged(settings)


# List prices captured 2026-09-07. These move, so treat the table as a
# convenience default: anything in `pricing.models` overrides an entry here,
# and unpriced models fall back to frontier.price_per_1k_tokens.
# Entries may set ``effective_to`` + ``baseline`` for published promo windows (#2297).
_DEFAULT_MODEL_PRICES: dict[str, dict[str, Any]] = {
    "gpt-4o": {"input_per_1m": 2.50, "output_per_1m": 10.00, "cached_input_per_1m": 1.25},
    "gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60, "cached_input_per_1m": 0.075},
    "claude-3-5-sonnet": {"input_per_1m": 3.00, "output_per_1m": 15.00},
    "claude-3-5-haiku": {"input_per_1m": 0.80, "output_per_1m": 4.00},
    "claude-3-opus": {"input_per_1m": 15.00, "output_per_1m": 75.00},
    # Anthropic, https://platform.claude.com/docs/en/about-claude/pricing
    # Fable 5.1 cache reads are 0.025x input ($0.25), not the usual 0.1x.
    # 1h cache writes are 2× base input (#434).
    "claude-fable-5-1": {
        "input_per_1m": 10.00,
        "output_per_1m": 50.00,
        "cached_input_per_1m": 0.25,
        "cache_write_1h_per_1m": 20.00,
    },
    # Claude Fable 5.2 / Mythos 5.2 (2026-11-09): $8/$40; same 0.025× cache
    # read ($0.20) and 2× 1h write ($16) as the Fable 5.1 table.
    # Longer keys must win over claude-fable-5-1 for dated/vendor ids.
    # https://platform.claude.com/docs/en/release-notes/overview
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-fable-5-2": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.20,
        "cache_write_1h_per_1m": 16.00,
    },
    "claude-mythos-5-2": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.20,
        "cache_write_1h_per_1m": 16.00,
    },
    "claude-opus-5": {
        "input_per_1m": 5.00,
        "output_per_1m": 25.00,
        "cached_input_per_1m": 0.50,
        "cache_write_1h_per_1m": 10.00,
    },
    # Anthropic Claude Opus 5.5 (LiteLLM 1.104, 2026-10-03): $4/$20;
    # cache read halved 2026-10-07 ($0.20), 1h cache write 2× ($8.00).
    # Longer key must win over claude-opus-5 for dated/vendor ids.
    # https://docs.litellm.ai/release_notes/v1.104.0/v1-104-0
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-opus-5-5": {
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
        "cached_input_per_1m": 0.20,
        "cache_write_1h_per_1m": 8.00,
    },
    # Anthropic Claude Opus 5.6 (2026-12-21): $4/$20; cache-read $0.20, 1h write $8.00.
    # Longer key must win over claude-opus-5 / claude-opus-5-5 for dated/vendor ids.
    # https://platform.claude.com/docs/en/release-notes/overview
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-opus-5-6": {
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
        "cached_input_per_1m": 0.20,
        "cache_write_1h_per_1m": 8.00,
    },
    "claude-sonnet-5": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.20,
        "cache_write_1h_per_1m": 4.00,
    },
    # Anthropic Claude Sonnet 5.5 (2026-09-28): same $2/$10 as Sonnet 5;
    # cache read halved 2026-10-07 ($0.10), 1h cache write 2× ($4.00).
    # https://www.anthropic.com/claude-sonnet-5-5
    # https://platform.claude.com/docs/en/about-claude/pricing
    # Longer key must win over claude-sonnet-5 for dated/vendor ids.
    "claude-sonnet-5-5": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "cache_write_1h_per_1m": 4.00,
    },
    # Anthropic Claude Sonnet 5.6 (2026-12-21): $2/$10; cache-read $0.10, 1h write $4.00.
    # Longer key must win over claude-sonnet-5 / claude-sonnet-5-5 for dated/vendor ids.
    # https://platform.claude.com/docs/en/release-notes/overview
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-sonnet-5-6": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "cache_write_1h_per_1m": 4.00,
    },
    "claude-haiku-4-5": {
        "input_per_1m": 1.00,
        "output_per_1m": 5.00,
        "cached_input_per_1m": 0.10,
        "cache_write_1h_per_1m": 2.00,
    },
    # Anthropic Claude Haiku 5.5 (2026-10-07): ≤100K $0.10/$0.50;
    # cache read $0.01, 5m write $0.125 (1.25×), 1h write $0.20. Above 100K
    # → 5× via threshold ratio: cache $0.05 / 5m write $0.625 / 1h write $1.00.
    # https://www.anthropic.com/claude-haiku-5-5
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-haiku-5-5": {
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
        "cached_input_per_1m": 0.01,
        "cache_write_per_1m": 0.125,
        "cache_write_1h_per_1m": 0.20,
        "input_threshold_tokens": 100_000,
        "above_input_per_1m": 0.50,
        "above_output_per_1m": 2.50,
    },
    # OpenAI standard short-context tier.
    # Above 272K input tokens the whole request bills at 2× input / 1.5× output.
    # Prompt-cache writes: 30m = 1.25× input, 12h = 2.5× input (#1843).
    "gpt-6-astra": {
        "input_per_1m": 10.00,
        "output_per_1m": 50.00,
        "cached_input_per_1m": 1.00,
        "cache_write_30m_per_1m": 12.50,
        "cache_write_12h_per_1m": 25.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 20.00,
        "above_output_per_1m": 75.00,
    },
    # OpenAI gpt-6.1-sol (2026-09-29): $2/$10, cached $0.10, cache write $2.50.
    # Prompts up to 272K; no published above-threshold surcharge (do not invent).
    # cache_write_1h_per_1m stores the published cache-write rate for ledger paths.
    "gpt-6.1-sol": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "cache_write_1h_per_1m": 2.50,
        "cache_write_30m_per_1m": 2.50,
        "cache_write_12h_per_1m": 5.00,
    },
    # OpenAI gpt-6.3-astra (2026-12-11): Standard short-context rates; ≥272K
    # bills the whole request at above-* (2× input / 1.5× output). Fast 2×;
    # Ultrafast is not published. Prompt-cache writes: 30m = 1.25×, 12h = 2.5×.
    # https://developers.openai.com/api/docs/models/gpt-6.3-astra
    "gpt-6.3-astra": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 10.00,
        "cache_write_12h_per_1m": 20.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 16.00,
        "above_output_per_1m": 60.00,
        "launched": "2026-12-11",
        "supports_flex": False,
    },
    # OpenAI gpt-6.2-astra / gpt-6.2-sol (2026-11-17): Standard short-context
    # rates; ≥272K bills the whole request at above-* (2× input / 1.5× output).
    # Prompt-cache writes: 30m = 1.25× input, 12h = 2.5× input (#2367).
    # https://developers.openai.com/api/docs/models/gpt-6.2-astra
    # https://developers.openai.com/api/docs/models/gpt-6.2-sol
    "gpt-6.2-astra": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 10.00,
        "cache_write_12h_per_1m": 20.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 16.00,
        "above_output_per_1m": 60.00,
        "launched": "2026-11-17",
        "supports_flex": False,
    },
    "gpt-6.2-sol": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "cache_write_30m_per_1m": 2.50,
        "cache_write_12h_per_1m": 5.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 4.00,
        "above_output_per_1m": 15.00,
        "launched": "2026-11-17",
        "supports_flex": False,
    },
    # OpenAI healthcare model configurations (Responses clinical harness;
    # 2026-11-24 changelog). Standard short/long rates match the parent
    # Astra/Sol counterparts. Absent from Batch/Flex tables. Promo rates
    # published at least through 2026-12-31 — no post-promo baseline listed,
    # so do not invent one. Older healthcare ids publish ``-`` for cache
    # writes; omit those fields so longest-prefix does not invent parent rates.
    # https://developers.openai.com/api/docs/pricing
    # https://help.openai.com/en/articles/20001656-healthcare-model-configurations-in-the-openai-api
    "gpt-6.2-astra-healthcare": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 10.00,
        "cache_write_12h_per_1m": 20.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 16.00,
        "above_output_per_1m": 60.00,
        "launched": "2026-11-24",
        "supports_flex": False,
    },
    "gpt-6.2-sol-healthcare": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "cache_write_30m_per_1m": 2.50,
        "cache_write_12h_per_1m": 5.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 4.00,
        "above_output_per_1m": 15.00,
        "launched": "2026-11-24",
        "supports_flex": False,
    },
    "gpt-6-astra-healthcare": {
        "input_per_1m": 10.00,
        "output_per_1m": 50.00,
        "cached_input_per_1m": 1.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 20.00,
        "above_output_per_1m": 75.00,
        "launched": "2026-11-24",
        "supports_flex": False,
    },
    "gpt-6.1-sol-healthcare": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 4.00,
        "above_output_per_1m": 15.00,
        "launched": "2026-11-24",
        "supports_flex": False,
    },
    # GPT-6.3-era healthcare configs (2026-12-11): parent Standard rates.
    # Absent from Batch/Flex tables. https://developers.openai.com/api/docs/pricing
    "gpt-6.3-astra-healthcare": {
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 10.00,
        "cache_write_12h_per_1m": 20.00,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 16.00,
        "above_output_per_1m": 60.00,
        "launched": "2026-12-11",
        "supports_flex": False,
    },
    "gpt-6.1-terra-healthcare": {
        "input_per_1m": 1.00,
        "output_per_1m": 5.00,
        "cached_input_per_1m": 0.05,
        "cache_write_30m_per_1m": 1.25,
        "cache_write_12h_per_1m": 2.50,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 2.00,
        "above_output_per_1m": 7.50,
        "launched": "2026-12-11",
        "supports_flex": False,
    },
    "gpt-6-luna-healthcare": {
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
        "cached_input_per_1m": 0.01,
        "cache_write_30m_per_1m": 0.125,
        "cache_write_12h_per_1m": 0.25,
        "launched": "2026-12-11",
        "supports_flex": False,
    },
    # OpenAI gpt-6.1-terra (2026-10-26): $1 / $0.05 cached / $5 Standard.
    # ≥272K input → 2× input/cache and 1.5× output for the full request.
    # https://developers.openai.com/api/docs/models/gpt-6.1-terra
    "gpt-6.1-terra": {
        "input_per_1m": 1.00,
        "output_per_1m": 5.00,
        "cached_input_per_1m": 0.05,
        "cache_write_30m_per_1m": 1.25,
        "cache_write_12h_per_1m": 2.50,
        "input_threshold_tokens": 272_000,
        "above_input_per_1m": 2.00,
        "above_output_per_1m": 7.50,
    },
    # OpenAI chat-latest — rolling alias for ChatGPT Instant (updated 2026-11-24).
    # Published rates $5 / $0.50 cached / $30 unchanged; underlying snapshot moves
    # — do not treat as a production pin (prefer gpt-6.2-astra / gpt-6.2-sol).
    # https://developers.openai.com/api/docs/models/chat-latest
    # https://developers.openai.com/api/docs/changelog
    "chat-latest": {
        "input_per_1m": 5.00,
        "output_per_1m": 30.00,
        "cached_input_per_1m": 0.50,
        "cache_write_30m_per_1m": 6.25,
        "cache_write_12h_per_1m": 12.50,
    },
    # OpenAI gpt-6-luna chat/responses: $0.10 / 1M input, $0.01 cached,
    # $0.50 / 1M output. POST /v1/decisions bills the same id input-only
    # ($0.10 in, $0.01 cached, $0 out) via daari.pricing billing_path="decisions" —
    # do not put Decisions overlay rates here.
    # https://developers.openai.com/api/docs/guides/decisions
    # https://developers.openai.com/api/docs/changelog
    "gpt-6-luna": {
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
        "cached_input_per_1m": 0.01,
        "cache_write_30m_per_1m": 0.125,
        "cache_write_12h_per_1m": 0.25,
    },
    # OpenAI GPT-5.6 / Sol: promotional $4/$20 until 2026-11-30 (Sol model
    # card); standard $5/$30 on/after. Cache writes are 1.25× / 2.5× of the
    # active input rate (#1843 / #2297 / #2468).
    # https://developers.openai.com/api/docs/models/gpt-5.6-sol
    "gpt-5.6": {
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 5.00,
        "cache_write_12h_per_1m": 10.00,
        "effective_to": "2026-11-30",
        "baseline": {
            "input_per_1m": 5.00,
            "output_per_1m": 30.00,
            "cached_input_per_1m": 0.50,
            "cache_write_30m_per_1m": 6.25,
            "cache_write_12h_per_1m": 12.50,
        },
    },
    "gpt-5.6-sol": {
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
        "cached_input_per_1m": 0.40,
        "cache_write_30m_per_1m": 5.00,
        "cache_write_12h_per_1m": 10.00,
        "effective_to": "2026-11-30",
        "baseline": {
            "input_per_1m": 5.00,
            "output_per_1m": 30.00,
            "cached_input_per_1m": 0.50,
            "cache_write_30m_per_1m": 6.25,
            "cache_write_12h_per_1m": 12.50,
        },
    },
    "gpt-5.6-terra": {
        "input_per_1m": 2.00,
        "output_per_1m": 12.00,
        "cached_input_per_1m": 0.20,
        "cache_write_30m_per_1m": 2.50,
        "cache_write_12h_per_1m": 5.00,
    },
    "gpt-5.6-luna": {
        "input_per_1m": 0.20,
        "output_per_1m": 1.20,
        "cached_input_per_1m": 0.02,
        "cache_write_30m_per_1m": 0.25,
        "cache_write_12h_per_1m": 0.50,
    },
    # Google Gemini API intro rate through 2026-12-31 ($1.50/$7.50 after).
    # https://ai.google.dev/gemini-api/docs/pricing
    "gemini-3.8-flash": {
        "input_per_1m": 0.75,
        "output_per_1m": 3.75,
        "cached_input_per_1m": 0.075,
    },
    # Gemini 4 Carbon / Argon: introductory $2/$10 ($0.10 cache read) through
    # 2026-11-30; list $4/$20 ($0.20 cache) from 2026-12-01 (#2469). Longer
    # keys win over any gemini-4 / gemini-3 prefix match for dated/vendor ids
    # (`models/gemini-4-carbon`, etc.). Batch/Flex and Priority use the
    # existing service_tier multipliers — no separate Gemini batch surface.
    # https://aistudio.google.com/docs/pricing
    "gemini-4-carbon": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "effective_to": "2026-12-01",
        "baseline": {
            "input_per_1m": 4.00,
            "output_per_1m": 20.00,
            "cached_input_per_1m": 0.20,
        },
    },
    "gemini-4-argon": {
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.10,
        "effective_to": "2026-12-01",
        "baseline": {
            "input_per_1m": 4.00,
            "output_per_1m": 20.00,
            "cached_input_per_1m": 0.20,
        },
    },
    # Gemini 4 Hydrogen: flat $1.50 / $7.50 across the 1M window, cache read
    # $0.075. Batch/Flex use the shared flex 0.5× multiplier. Priority is 1.8×
    # on this id (pricing.service_tier_factor), not the OpenAI 2× priority
    # factor. Thinking level xhigh is accepted and forwarded (#2359).
    # https://aistudio.google.com/docs/pricing
    "gemini-4-hydrogen": {
        "input_per_1m": 1.50,
        "output_per_1m": 7.50,
        "cached_input_per_1m": 0.075,
    },
    # Gemini 4 Neon: flat $3 / $15 across the 1M window, implicit cache read
    # $0.15. Batch/Flex/Priority use shared service_tier multipliers.
    # Thinking levels low/medium/high (default)/xhigh; xhigh forwarded (#2426).
    # https://aistudio.google.com/docs/pricing
    "gemini-4-neon": {
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
        "cached_input_per_1m": 0.15,
    },
    # xAI Grok 4.7 (LiteLLM 1.105 RC day-one, 2026-10-04): lab $2/$6,
    # cache read $0.50. OpenRouter list is ~$1.6/$4.8 — we ship the lab bar.
    # https://docs.litellm.ai/release_notes/v1.105.0rc1/v1-105-0-rc-1
    "grok-4.7": {
        "input_per_1m": 2.00,
        "output_per_1m": 6.00,
        "cached_input_per_1m": 0.50,
    },
    # OpenAI GPT-Image-2.6 (2026-11-04): text input $5 / image input $8 /
    # image output $30 / cached text $1.25 / cached image $2 per 1M.
    # Catalog `input_per_1m` is the text rate; images.py bills
    # `input_tokens_details.image_tokens` at $8 and cached image tokens at $2
    # when present (#2249 / #2428). Text cache stays on cached_input_per_1m.
    # Priority / Flex / Ultrafast multiply every component via service_tier_factor.
    # https://platform.openai.com/docs/pricing
    # https://developers.openai.com/api/docs/models/gpt-image-2.6-sunburst
    # https://developers.openai.com/api/docs/models/gpt-image-2.6-flare
    "gpt-image-2.6-sunburst": {
        "input_per_1m": 5.00,
        "output_per_1m": 30.00,
        "cached_input_per_1m": 1.25,
        "launched": "2026-11-04",
        "supports_flex": False,
    },
    "gpt-image-2.6-flare": {
        "input_per_1m": 5.00,
        "output_per_1m": 30.00,
        "cached_input_per_1m": 1.25,
        "launched": "2026-11-04",
        "supports_flex": False,
    },
    # OpenAI text-to-speech (#2421). tts-1 / tts-1-hd bill per input character;
    # gpt-4o-mini-tts bills text input tokens + audio output tokens (20/s of
    # returned audio). https://developers.openai.com/api/docs/pricing
    "tts-1": {
        "input_per_1m": 15.00,
        "output_per_1m": 0.0,
        "billing_unit": "per_character",
    },
    "tts-1-hd": {
        "input_per_1m": 30.00,
        "output_per_1m": 0.0,
        "billing_unit": "per_character",
    },
    "gpt-4o-mini-tts": {
        "input_per_1m": 0.60,
        "output_per_1m": 12.00,
    },
    # ByteDance Seed-TTS 3.0 on OpenRouter (2026-11-25): $20/M input characters;
    # Han characters count as 2 (#2543). https://openrouter.ai/bytedance-seed/seed-tts-3-0
    "bytedance-seed/seed-tts-3-0": {
        "input_per_1m": 20.00,
        "output_per_1m": 0.0,
        "billing_unit": "per_character",
        "han_character_weight": 2.0,
        "launched": "2026-11-25",
        "supports_flex": False,
    },
    "seed-tts-3-0": {
        "alias_of": "bytedance-seed/seed-tts-3-0",
    },
    # OpenAI speech-to-text (#2250). Minute rates for duration-billed models;
    # gpt-4o-* transcribe family also ships token rates when ``usage`` is present.
    # https://developers.openai.com/api/docs/pricing
    # https://platform.openai.com/docs/pricing
    "whisper-1": {
        "input_per_1m": 0.0,
        "output_per_1m": 0.0,
        "usd_per_minute": 0.006,
    },
    "gpt-transcribe": {
        "input_per_1m": 0.0,
        "output_per_1m": 0.0,
        "usd_per_minute": 0.0045,
    },
    "gpt-4o-transcribe": {
        "input_per_1m": 2.50,
        "output_per_1m": 10.00,
        "usd_per_minute": 0.006,
    },
    "gpt-4o-mini-transcribe": {
        "input_per_1m": 1.25,
        "output_per_1m": 5.00,
        "usd_per_minute": 0.003,
    },
    "gpt-4o-transcribe-diarize": {
        "input_per_1m": 2.50,
        "output_per_1m": 10.00,
        "usd_per_minute": 0.006,
    },
    # OpenAI Live API duration rates (#2394). Active vs standby (WebRTC idle /
    # speech-wake). Backend model/tool tokens remain separately metered; no
    # /v1/live proxy in this catalog ship (enterprise PRD row-8 watch).
    # https://developers.openai.com/api/docs/pricing
    "gpt-live-1.1": {
        "input_per_1m": 0.0,
        "output_per_1m": 0.0,
        "usd_per_minute": 0.05,
        "usd_per_minute_standby": 0.02,
        "billing_unit": "per_minute",
        "supports_flex": False,
    },
    "gpt-live-1": {
        "input_per_1m": 0.0,
        "output_per_1m": 0.0,
        "usd_per_minute": 0.05,
        "usd_per_minute_standby": 0.02,
        "billing_unit": "per_minute",
        "supports_flex": False,
    },
    # Mistral OCR (#2282). $1 / 1,000 pages = $0.001/page (checked 2026-11-23).
    # https://mistral.ai/pricing
    "mistral-ocr-latest": {
        "input_per_1m": 0.0,
        "output_per_1m": 0.0,
        "usd_per_page": 0.001,
    },
}


# Per-call USD for Responses / Anthropic server tools (#2197). Sources checked
# 2026-11-13:
# - web_search $10/1k: OpenAI tools table + Anthropic web search pricing
# - web_fetch $0: Anthropic web fetch (token-only; no per-request fee)
# - file_search $2.50/1k: OpenAI Responses file search tool calls
# - code_execution $0: container/time billed elsewhere; operators set a
#   per-call estimate when they want ledger coverage
# https://developers.openai.com/api/docs/pricing
# https://platform.claude.com/docs/en/about-claude/pricing
_DEFAULT_SERVER_TOOL_PRICES: dict[str, float] = {
    "web_search": 0.01,
    "web_fetch": 0.0,
    "file_search": 0.0025,
    "code_execution": 0.0,
}


class PricingSettings(BaseModel):
    models: dict[str, ModelPrice] = Field(
        default_factory=lambda: {
            name: ModelPrice(**price) for name, price in _DEFAULT_MODEL_PRICES.items()
        },
        description=(
            "Per-model, per-direction USD rates per 1M tokens. Keys match on "
            "longest prefix, so `gpt-4o` also prices `gpt-4o-2024-08-06` and a "
            "vendor prefix (`anthropic.claude-fable-5-1`) resolves the same way. "
            "Optional `alias_of` / `pricing_provider` inherits rates from another "
            "shipped or configured key (explicit fields still override). "
            "Models absent here fall back to `usage.frontier_price_per_1k_tokens`; "
            "run `daari doctor` to list models being billed at the fallback rate "
            "or aliases pointing at unknown keys. Builtin OpenAI healthcare ids "
            "(`*-healthcare`) do not authorize PHI — an applicable BAA / "
            "HIPAA-eligible setup is required before processing protected health "
            "information, and the medical search index only applies when "
            "Responses web_search is enabled; doctor tips when a frontier pin or "
            "VK allowlist selects a healthcare id. Set in config.yaml (not "
            "live-editable via the config editor ownership subset)."
        ),
    )
    server_tools: dict[str, float] = Field(
        default_factory=lambda: dict(_DEFAULT_SERVER_TOOL_PRICES),
        description=(
            "Per-call USD for server-side tools (web_search, web_fetch, "
            "file_search, code_execution). Added outside service-tier / region / "
            "speed multipliers. Partial config merges over shipped defaults; "
            "unknown tool types bill $0. Set in config.yaml (not live-editable "
            "via the config editor ownership subset)."
        ),
    )


class SpendLogSettings(BaseModel):
    """Per-request chargeback rows (#709). Off by default — no extra writes."""

    enabled: bool = Field(
        default=False,
        description=(
            "Write one spend row per completed request (timestamp, key, team, "
            "tokens, cost, cost avoided). Off keeps the day ledger's write volume."
        ),
    )
    path: str = Field(
        default="~/.daari/usage/spend.sqlite3",
        description=(
            "SQLite path for per-request spend rows. Ignored when "
            "observability.backend is postgres."
        ),
    )


class UsageSettings(BaseModel):
    enabled: bool = True
    path: str = "~/.daari/usage/ledger.sqlite3"
    frontier_price_per_1k_tokens: float = Field(
        default=0.002,
        description=(
            "Flat fallback rate used to estimate what locally-served tokens would "
            "have cost on a frontier model. Applies only to models absent from "
            "`pricing.models`, and ignores input/output direction."
        ),
    )
    spend: SpendLogSettings = Field(default_factory=SpendLogSettings)


class FilesSettings(BaseModel):
    """Local OpenAI Files API store for Batch JSONL (#442, #456)."""

    enabled: bool = True
    path: str = "~/.daari/files"
    backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite",
        description=(
            "sqlite (disk index + .bin files, default) or postgres (metadata + "
            "BYTEA content via observability.postgres_url) for multi-replica fleets (#465)."
        ),
    )
    max_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
        description="Maximum upload size in bytes for POST /v1/files.",
    )
    retention_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Fallback expiry for files without expires_after (#456). "
            "0 keeps files forever until an explicit expires_after."
        ),
    )
    max_total_bytes: int = Field(
        default=0,
        ge=0,
        description=(
            "Hard cap on aggregate stored bytes (#456). 0 disables the cap. "
            "Uploads that would exceed it return 413."
        ),
    )


class BatchesSettings(BaseModel):
    """Durable OpenAI Batch job store (#443) and idle-yield drain (#444)."""

    enabled: bool = True
    path: str = "~/.daari/batches/jobs.sqlite3"
    backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite",
        description=(
            "sqlite (default) or postgres (observability.postgres_url) so batch "
            "jobs are readable/cancellable across replicas (#465)."
        ),
    )
    claim_ttl_seconds: int = Field(
        default=90,
        ge=5,
        description=(
            "How long a replica's drain claim stays exclusive before another "
            "replica may reclaim a crashed worker (#465). Ignored for sqlite."
        ),
    )
    yield_to_interactive: bool = Field(
        default=True,
        description=(
            "When true, the batch worker waits while interactive HTTP requests "
            "are in flight before dispatching the next item (#444)."
        ),
    )
    idle_poll_seconds: float = Field(
        default=0.25,
        ge=0.01,
        description="How often to re-check interactive load while yielding.",
    )


class ResponsesSettings(BaseModel):
    """Persisted Responses API objects for GET / chaining / background (#165, #481)."""

    backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite",
        description=(
            "sqlite (default, path next to traces) or postgres "
            "(observability.postgres_url) so store:true / previous_response_id / "
            "background polling work across replicas (#481). "
            "Fleet cancel of in-flight background jobs uses cache.backend=redis "
            "(shared flag), not this setting (#1874)."
        ),
    )
    retention_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Delete stored responses older than this many days (#497). "
            "0 keeps them forever."
        ),
    )


class IdempotencySettings(BaseModel):
    """Replay Identical Idempotency-Key requests without a second route (#714)."""

    enabled: bool = Field(
        default=True,
        description=(
            "When true, honor Idempotency-Key on chat completions, Responses, "
            "modality routes, and decisions. A missing header is always a no-op."
        ),
    )
    backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite",
        description=(
            "sqlite (default, path next to traces) or postgres "
            "(observability.postgres_url) for multi-replica fleets."
        ),
    )
    ttl_seconds: int = Field(
        default=86400,
        ge=0,
        description="How long completed idempotency records are kept (default 24h).",
    )
    wait_seconds: float = Field(
        default=60.0,
        ge=0.0,
        description="How long an in-flight duplicate waits for the first request.",
    )


class TraceSettings(BaseModel):
    enabled: bool = True
    path: str = "~/.daari/traces/traces.sqlite3"
    max_entries: int = 200


class RetentionSettings(BaseModel):
    """How long on-disk stores keep rows. 0 = forever (upgrade-safe default)."""

    traces_days: int = Field(default=0, ge=0)
    ledger_days: int = Field(default=0, ge=0)
    audit_days: int = Field(default=0, ge=0)
    shadow_days: int = Field(default=0, ge=0)
    tasks_days: int = Field(default=0, ge=0)
    spend_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Delete per-request spend rows older than this many days (#709). "
            "0 keeps them forever."
        ),
    )
    request_log_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Delete gateway request-log lines and rotated backups older than "
            "this many days (#772). 0 keeps size-only rotation."
        ),
    )
    batches_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Delete batch jobs older than this many days (#1136). "
            "0 keeps them forever."
        ),
    )
    cache_prune: bool = Field(
        default=False,
        description=(
            "When true, daari prune / daily sweep invoke L0 and L1 prune() "
            "using each cache's ttl_seconds (#1136)."
        ),
    )

    @property
    def enabled(self) -> bool:
        return any(
            (
                self.traces_days,
                self.ledger_days,
                self.audit_days,
                self.shadow_days,
                self.tasks_days,
                self.spend_days,
                self.request_log_days,
                self.batches_days,
                self.cache_prune,
            )
        )


class RequestLogSettings(BaseModel):
    """Gateway request/event log durability (#1631)."""

    backend: Literal["jsonl", "postgres"] = Field(
        default="jsonl",
        description=(
            "jsonl (default, pod-local rotated file) or postgres "
            "(observability.postgres_url) so fleet replicas share one "
            "queryable event table (#1631)."
        ),
    )


class ObservabilitySettings(RuntimeSettings):
    # Gateway request log rotation; 0 max bytes disables rotation.
    request_log_max_bytes: int = Field(default=5 * 1024 * 1024, ge=0)
    request_log_backups: int = Field(default=3, ge=0)
    # Shared vs pod-local request/event log (#1631).
    request_log: RequestLogSettings = Field(default_factory=RequestLogSettings)
    # F3: expose GET /metrics in Prometheus exposition format. Open when
    # server.api_key is unset; honors auth otherwise (issue #107).
    prometheus: bool = True
    # Optional scrape-only listen port (issue #594). 0 = off. When set and
    # prometheus=true, binds 127.0.0.1:<port> with GET /metrics and no API key.
    # Keep off public ingress; main-port /metrics auth is unchanged.
    metrics_port: int = Field(default=0, ge=0)
    # Dedicated scrape credential for main-port GET /metrics (#2805). Empty
    # (default) means only the master key may scrape when auth is on. Accepts
    # ``secret://`` refs like other secrets. Cannot call any other endpoint.
    metrics_token: str = Field(
        default="",
        description=(
            "Dedicated Bearer token for GET /metrics on the main port (#2805). "
            "When set, Authorization: Bearer <token> scrapes metrics only and "
            "cannot call any other endpoint. Empty (default) leaves master-key "
            "scrapes unchanged. Accepts secret:// refs. Env: "
            "DAARI_OBSERVABILITY__METRICS_TOKEN."
        ),
    )
    # Opt-in ``team`` label on daari_requests_total / daari_errors_total (#1997).
    team_metrics: bool = Field(
        default=False,
        description=(
            "Opt-in team label on daari_requests_total / daari_errors_total (#1997). "
            "Off keeps exposition byte-identical. When on, team values are bounded "
            "to the virtual-key teams store (unknown/empty → '-'). Latency "
            "histograms stay team-less as a deliberate cardinality guard. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )
    # Opt-in ``key`` label on request / token / cost series (#2199).
    key_metrics: bool = Field(
        default=False,
        description=(
            "Opt-in key_id label on daari_requests_total, daari_tokens_total, and "
            "daari_cost_*_usd_total (#2199). Off (default) keeps exposition "
            "byte-identical — turn on only when per-key FinOps from /metrics is "
            "worth the scrape cardinality. Empty/unauthenticated → '-'; beyond "
            "observability.key_metrics_max_keys distinct ids aggregate under "
            "'-overflow'. Latency histograms stay key-less."
        ),
    )
    key_metrics_max_keys: int = Field(
        default=100,
        ge=0,
        description=(
            "Cardinality cap for observability.key_metrics (#2199). First-seen "
            "key_ids up to this limit keep their label; further new keys share "
            "'-overflow'. Default 100."
        ),
    )
    # Optional OTel export of RequestTrace steps (issue #115). Requires
    # opentelemetry-api; no-op when the package is missing.
    otel: bool = False
    # Opt-in: copy req_meta.tags onto the root GenAI span (#2124). Off by
    # default so privacy-sensitive installs do not leak eval/canary labels.
    # Sibling of ``otel`` (kept as bool) rather than nesting under
    # ``observability.otel.*`` to avoid breaking ``otel: true`` YAML.
    otel_include_request_tags: bool = Field(
        default=False,
        description=(
            "When true (and observability.otel is on), copy non-empty "
            "req_meta.tags onto the root GenAI span as daari.request.tags "
            "(string array; never invent tags). Default false (#2124). "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )
    # Opt-in: copy req_meta.user_agent onto the root GenAI span (#2134). Off
    # by default so privacy-sensitive installs do not leak IDE/agent UA.
    # Sibling of ``otel`` (kept as bool) rather than nesting under
    # ``observability.otel.*`` to avoid breaking ``otel: true`` YAML.
    otel_include_user_agent: bool = Field(
        default=False,
        description=(
            "When true (and observability.otel is on), copy a non-empty "
            "req_meta.user_agent onto the root GenAI span as "
            "user_agent.original (Portkey/OTel parity; never invent a value). "
            "Default false (#2134)."
        ),
    )
    # Allow authenticated PATCH of a safe config subset via the web UI.
    config_editor: bool = False
    # sqlite (default) or postgres for ledger + traces (issue #116).
    backend: Literal["sqlite", "postgres"] = "sqlite"
    postgres_url: str = Field(
        default="",
        description=(
            "Shared Postgres DSN for fleet stores (ledger, virtual keys, "
            "batches/files/responses, request log, audit). Localhost/unix "
            "sockets may omit TLS; remote DSNs should include sslmode=require "
            "(or verify-ca / verify-full). Optional CA: "
            "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca.pem. Example: "
            "postgresql://daari:daari@db.example:5432/daari?sslmode=require. "
            "daari doctor warns on cleartext remote DSNs (postgres_tls, #1679)."
        ),
    )
    # In-process pool for Postgres-backed stores (#975). Laptop-friendly defaults.
    postgres_pool_min: int = Field(default=1, ge=0)
    postgres_pool_max: int = Field(default=4, ge=1)
    # Emit gateway request logs as single-line JSON to stdout (containers).
    structured_json_logs: bool = Field(
        default=False,
        description=(
            "Emit gateway request logs as single-line JSON to stdout "
            "(containers/SIEM). Default off. Editable via GET/PATCH "
            "/v1/daari/config ownership (config editor)."
        ),
    )
    # Opt-in OTLP logs export of gateway events (issue #849). Requires
    # OTEL_EXPORTER_OTLP_ENDPOINT and the optional OTel extra; fail-open.
    otlp_logs: bool = False
    # Hint that redis+postgres backends are in use (no local request state).
    stateless: bool = False
    # #332: per-store retention. 0 days keeps rows forever.
    retention: RetentionSettings = Field(default_factory=RetentionSettings)


class LearningSettings(BaseModel):
    """Phase D: on-device outcome capture — metadata only, never prompt text."""

    enabled: bool = True
    path: str = "~/.daari/feedback/feedback.sqlite3"
    max_rows: int = 20000
    # D1c routing tuner: derive per-category confidence thresholds from
    # outcomes. Off by default — behavior is identical to the global
    # routing.confidence_threshold until explicitly enabled.
    auto_tune: bool = False
    tuner_min_samples: int = 50
    # D2a: opt-in capture of (prompt, completion) training examples. Unlike
    # the outcome store this keeps full text, so it is off by default.
    capture_examples: bool = False
    examples_path: str = "~/.daari/training/examples.sqlite3"
    examples_max_rows: int = 5000
    # Learned router (Trust PRD Train 4): never predict from fewer samples.
    router_min_samples: int = 200
    router_model_path: str = "~/.daari/learning/router-model.json"
    # D3: opt-in collective stats. Export is always local + reviewable;
    # upload requires BOTH the flag and a URL, and sends metadata only
    # (tier/category aggregates, latency, model IDs — never prompt text).
    collective_enabled: bool = False
    collective_url: str = ""
    collective_token: str = ""


class ContextOptimizerSettings(BaseModel):
    enabled: bool = True
    max_history_messages: int = 20
    squeeze_whitespace: bool = True
    # Summarize over-limit history into a pinned recap instead of dropping
    # it (Trust PRD T2b). Opt-in.
    compact: bool = False


class GuardrailRuleSettings(BaseModel):
    name: str = "rule"
    pattern: str | None = None
    action: str = "block"  # block | warn | redact
    kind: str = "deny"  # deny | allow | secret | pii | decision
    # Optional denial text when action=block (#1994). Empty/None → engine block_message.
    message: str | None = Field(
        default=None,
        max_length=512,
        description=(
            "Custom refusal text when this rule blocks (≤512 chars). "
            "Empty or unset falls back to guardrails.block_message."
        ),
    )
    # Decision-model guardrail (#1589). Used when kind=decision.
    statement: str | None = None
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    model: str | None = None  # local decisions catalog id; default decision_classifier
    on_error: str = "warn"  # warn (default) | block when decisions backend is down
    timeout_seconds: float | None = Field(
        default=None,
        ge=0.1,
        le=120.0,
        description=(
            "Per-rule HTTP timeout for kind=decision predicates (#1610). "
            "None uses the evaluator default (5s)."
        ),
    )


class GuardrailSettings(BaseModel):
    """Input/output checks before and after model tiers (issue #110). Off by default."""

    enabled: bool = False
    max_prompt_chars: int = 0  # 0 = unlimited
    injection_action: str = "block"
    block_message: str = "Request blocked by daari guardrail."
    input_rules: list[GuardrailRuleSettings] = Field(default_factory=list)
    output_rules: list[GuardrailRuleSettings] = Field(default_factory=list)
    # buffered keeps today's collect-then-scan streams; incremental holds a
    # trailing window so secrets spanning chunk boundaries never leak (#375).
    stream_mode: Literal["buffered", "incremental"] = Field(
        default="buffered",
        description=(
            "How output guardrails apply to SSE streams. buffered (default) "
            "scans the full answer before the first byte; incremental scans "
            "with a holdback window and keeps frontier relay eligible."
        ),
    )
    stream_holdback_chars: int = Field(
        default=256,
        ge=0,
        description=(
            "Characters held back before emission in incremental stream_mode "
            "so a secret spanning two deltas is caught. Ignored when buffered."
        ),
    )
    # Off by default: chat tool payloads reach the model unchecked (MCP has its
    # own path). When on, role=tool / tool_result content and assistant
    # tool_calls.function.arguments are scanned with input+output rules before
    # execute; cache keys use the redacted text (#387, #2233).
    scan_tool_results: bool = Field(
        default=False,
        description=(
            "When true, scan OpenAI role=tool / Anthropic tool_result contents "
            "and assistant tool_calls.function.arguments with input+output "
            "rules (secrets/PII/deny) before the model hop. Redact rewrites "
            "in place (arguments stay valid JSON when they were). Default off."
        ),
    )
    # Off by default: system prompts are the operator's own text and stay out
    # of the input scan (PII scrub still skips them). When on, system message
    # content is scanned with input rules; hits use stage=system (#2233).
    scan_system: bool = Field(
        default=False,
        description=(
            "When true, include system message content in the input guardrail "
            "scan (stage=system). Default off — system prompts remain operator "
            "text; daari PII scrub still skips them regardless."
        ),
    )
    # Kong 2.3.0 log_blocked_content parity (#2183). Off by default so events
    # stay metadata-only; when on, block hits include secret-redacted capped text.
    log_blocked_content: bool = Field(
        default=False,
        description=(
            "When true, guardrail block events include the matched text "
            "(secret-redacted, capped at 4 KiB) for local forensics. "
            "Privacy trade-off: blocked payloads land in the on-box event store. "
            "Warn/redact actions stay content-free. Default off. "
            "Top-level guardrails.log_blocked_content is editable via GET/PATCH "
            "/v1/daari/config ownership (config editor)."
        ),
    )
    # Named profiles bound per virtual key / team via metadata.guardrail_profile
    # (#1548). Resolved per request: key → team → this global block. Built even
    # when the global block is disabled, so tenants can opt in selectively.
    allow_provisional_providers: bool = Field(
        default=True,
        description=(
            "When false, OpenRouter / marketplace L6 escalations for requests "
            "under this guardrail block or profile exclude provisional providers "
            "(floor: clients cannot override false to true). Non-OpenRouter L6 "
            "slots are unaffected. Default true (#2513)."
        ),
    )
    allow_safety_retention_openai: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for openai/* or OpenAI-hosted models, "
            "requests under this guardrail block or profile exclude OpenAI Safety "
            "Retention endpoints (floor: may tighten, never weaken a stricter "
            "client/key preference). Default unset (#2540)."
        ),
    )
    allow_safety_retention_google: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for google/* or Google-hosted models, "
            "requests under this guardrail block or profile exclude Google Safety "
            "Retention endpoints (floor: may tighten, never weaken a stricter "
            "client/key preference). Default unset (#2553)."
        ),
    )
    allow_safety_retention_other: bool | None = Field(
        default=None,
        description=(
            "When false and ZDR is enforced for models outside OpenAI/Google classes, "
            "requests under this guardrail block or profile exclude Safety Retention "
            "endpoints for those models (floor: may tighten, never weaken a stricter "
            "client/key preference). Default unset (#2553)."
        ),
    )
    profiles: dict[str, "GuardrailProfileSettings"] = Field(
        default_factory=dict,
        description=(
            "Named chat guardrail profiles (#1548). Each value has the same shape "
            "as this block (enabled defaults to true inside a profile). Virtual "
            "keys and teams bind one by name via metadata.guardrail_profile "
            "(`daari keys create --guardrail-profile`); precedence is key → team → "
            "global. A profile with enabled: false exempts bound tenants. "
            "Distributed by enterprise policy_sync. File/restart only. Chat path "
            "only: ignored under integrations.mcp_guardrails."
        ),
    )

    @model_validator(mode="after")
    def _profiles_are_flat(self) -> GuardrailSettings:
        for name, profile in (self.profiles or {}).items():
            if not str(name or "").strip():
                raise ValueError("guardrails.profiles: profile name must be non-empty")
            if getattr(profile, "profiles", None):
                raise ValueError(f"guardrails.profiles.{name}.profiles: profiles cannot nest")
        return self


class GuardrailProfileSettings(GuardrailSettings):
    """One `guardrails.profiles.<name>` entry (#1548): same shape, active when bound."""

    enabled: bool = Field(
        default=True,
        description=(
            "Profiles are active once bound to a key or team; set false to exempt "
            "bound tenants from chat guardrails entirely."
        ),
    )


GuardrailSettings.model_rebuild()


class BoundariesSettings(RuntimeSettings):
    """Product-domain scope gate (Roadmap F6). Off by default.

    When enabled, clearly out-of-scope prompts are refused locally before any
    model spend. Ambiguous prompts may use a cheap local judge (B1).
    """

    enabled: bool = False
    mode: Literal["off", "warn", "block"] = "block"
    product_name: str = ""
    product_description: str = ""
    allow_topics: list[str] = Field(default_factory=list)
    deny_topics: list[str] = Field(default_factory=list)
    examples_in: list[str] = Field(default_factory=list)
    examples_out: list[str] = Field(default_factory=list)
    refuse_message: str = "This assistant can only help with in-product questions."
    clear_out_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    clear_in_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    local_judge_model: str | None = None
    quorum_votes: int = 2
    frontier_judge_daily_budget_usd: float = 0.5
    stages_b0: bool = True
    stages_b1: bool = True
    stages_b2: bool = True
    stages_b3: bool = False
    active_profile: str = ""
    profiles: dict[str, dict] = Field(default_factory=dict)


class IntegrationEndpointSettings(BaseModel):
    url: str
    triggers: list[str] = Field(default_factory=list)


class McpServerSettings(BaseModel):
    """External MCP server daari can call as a tool (issue #121)."""

    id: str
    url: str
    token: str = ""
    triggers: list[str] = Field(default_factory=list)
    # RFC 8693 OBO (#1319). Empty auth_type keeps static ``token`` / no auth.
    auth_type: str = Field(
        default="",
        description=(
            "Egress auth mode. ``oauth2_token_exchange`` exchanges the inbound "
            "Authorization bearer (RFC 8693) before tools/list and tools/call."
        ),
    )
    token_exchange_endpoint: str = Field(
        default="",
        description=(
            "IdP token endpoint for auth_type=oauth2_token_exchange (#1319). "
            "Must use https unless the host is loopback (#2781)."
        ),
    )
    client_id: str = Field(
        default="",
        description="OAuth client_id for token exchange (#1319).",
    )
    client_secret: str = Field(
        default="",
        description="OAuth client_secret for token exchange (#1319). Prefer secret:// refs.",
    )
    audience: str = Field(
        default="",
        description="Optional RFC 8693 audience for the exchanged token (#1319).",
    )
    scopes: list[str] = Field(
        default_factory=list,
        description="Optional OAuth scopes joined into the exchange scope param (#1319).",
    )
    subject_token_type: str = Field(
        default="access_token",
        description=(
            "RFC 8693 subject_token_type; bare ``access_token`` expands to the "
            "standard URN (#1319)."
        ),
    )
    rpm: int = Field(
        default=0,
        ge=0,
        description=(
            "Per-server egress RPM ceiling shared across callers (0 = unlimited). "
            "Independent of key-family ``mcp`` RPM; both counters apply (#1620)."
        ),
    )
    tpm: int = Field(
        default=0,
        ge=0,
        description=(
            "Per-server egress TPM ceiling shared across callers (0 = unlimited). "
            "Independent of key-family ``mcp`` TPM; both counters apply (#1620)."
        ),
    )
    scrub_pii: bool | None = Field(
        default=None,
        description=(
            "Per-server override of `integrations.mcp_egress.scrub_pii` (#2783). "
            "Unset inherits the global value."
        ),
    )
    timeout_seconds: float = Field(
        default=0.0,
        ge=0,
        description=(
            "Per-server HTTP timeout for tools/list and tools/call (#1995). "
            "0 keeps the default 30s client timeout and the module list-pagination "
            "deadline; a positive value sets both for this server."
        ),
    )

    @field_validator("token", "client_secret", mode="after")
    @classmethod
    def _require_https_oauth_ref(cls, value: str) -> str:
        prefix = "secret://oauth/"
        if value.startswith(prefix):
            from daari.security.egress_url import validate_oauth_url

            token_url = value[len(prefix) :].partition("?")[0]
            validate_oauth_url(token_url, kind="token")
        return value


class McpServerPolicySettings(BaseModel):
    """Allow/deny MCP egress server ids (issue #1201). Deny wins; empty allow = all."""

    allow: list[str] = Field(
        default_factory=list,
        description=(
            "MCP egress server ids (glob) the caller may reach. Empty = every server not denied."
        ),
    )
    deny: list[str] = Field(
        default_factory=list,
        description="MCP egress server ids (glob) the caller may never reach. Deny beats allow.",
    )


class McpClientPolicySettings(BaseModel):
    """Allow/deny MCP ingress client identities (issue #1215). Deny wins; empty = all."""

    allow: list[str] = Field(
        default_factory=list,
        description=(
            "MCP client identities (glob) allowed to open the gateway. Empty = every "
            "client not denied. Match on clientInfo.name / OAuth client_id / User-Agent."
        ),
    )
    deny: list[str] = Field(
        default_factory=list,
        description=(
            "MCP client identities (glob) that may never open the gateway. Deny beats allow."
        ),
    )


class McpToolPolicySettings(BaseModel):
    """Glob-style MCP tool allow/deny lists (issue #277). Deny wins; empty allow = all."""

    allow: list[str] = Field(
        default_factory=list,
        description="MCP tool names (glob) the caller may call. Empty = every tool not denied.",
    )
    deny: list[str] = Field(
        default_factory=list,
        description="MCP tool names (glob) the caller may never call. Deny beats allow.",
    )
    servers: McpServerPolicySettings = Field(
        default_factory=McpServerPolicySettings,
        description=(
            "Per-scope MCP egress server allow/deny (issue #1201). Nested under "
            "mcp_policy / mcp_team_policies / virtual-key metadata.mcp.servers."
        ),
    )
    clients: McpClientPolicySettings = Field(
        default_factory=McpClientPolicySettings,
        description=(
            "Per-scope MCP ingress client allow/deny (issue #1215). Nested under "
            "mcp_policy / mcp_team_policies / virtual-key metadata.mcp.clients."
        ),
    )
    server_tools: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Per-server tool-name allowlist keyed by mcp_servers id (issue #1288): "
            "tool-name globs the caller may list/call on that server, intersected "
            "with the server's own catalog and servers.allow/deny. Unlisted servers "
            "are unrestricted; an empty list exposes no tools from that server "
            "(fail closed). Key over team over global per server. Nested under "
            "mcp_policy / mcp_team_policies / virtual-key metadata.mcp.server_tools."
        ),
    )
    require_key_access_defined: bool = Field(
        default=False,
        description=(
            "When true, virtual keys with no MCP grant in metadata.mcp "
            "(allow / deny / servers.allow / servers.deny / server_tools) fail initialize "
            "(HTTP 403 JSON-RPC -32003), get an empty tools/list, and "
            "tools/call deny on /mcp and /v1/mcp/query (#1352, #1389). "
            "Master key and flag-off behavior unchanged. Default false. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )


class McpTasksSettings(BaseModel):
    """SEP-2663 Tasks extension for long-running tools/call (#289)."""

    enabled: bool = True
    long_running_tools: list[str] = Field(default_factory=lambda: ["route"])
    threshold_ms: int = Field(default=0, ge=0)
    path: str = "~/.daari/mcp-tasks"


class McpToolSearchSettings(BaseModel):
    """Rank large aggregated MCP tool catalogs with local embeddings (#376)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true and the catalog exceeds min_catalog_size, rank tools by "
            "embedding similarity and return top_k. Default off — listing is unchanged."
        ),
    )
    min_catalog_size: int = Field(
        default=40,
        ge=1,
        description="Catalogs at or under this size are returned unranked.",
    )
    top_k: int = Field(
        default=40,
        ge=1,
        description="Maximum tools returned after ranking.",
    )


class McpListCacheSettings(BaseModel):
    """MCP 2026-07-28 tools/list _meta cache hints (#979)."""

    ttl_ms: int = Field(
        default=60_000,
        ge=0,
        description=(
            "Client-hint TTL in milliseconds for tools/list _meta.ttlMs. "
            "0 still emits the field; clients may treat it as uncacheable."
        ),
    )


class McpAggregateEgressSettings(BaseModel):
    """Merge configured mcp_servers tools into `/mcp` tools/list (#1294)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, `/mcp` `tools/list` includes tools from configured "
            "`integrations.mcp_servers`, namespaced as `{server_id}__{tool}`; "
            "`tools/call` on those names routes through the egress path "
            "(SSRF, breaker, guardrails, metering). Denied servers are omitted; "
            "per-server list failures degrade without emptying the catalog. "
            "Default false keeps the first-party-only catalog (#1294). "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor)."
        ),
    )


class McpEgressSettings(BaseModel):
    """Outbound MCP URL SSRF / private-network policy and resilience (#1214, #1203)."""

    allow_private_networks: bool = Field(
        default=False,
        description=(
            "When true, MCP egress may POST to loopback, RFC1918, and link-local "
            "hosts (docker-compose / lab). Default false rejects those addresses "
            "after DNS resolution."
        ),
    )
    failure_threshold: int = Field(
        default=3,
        ge=1,
        description=(
            "Consecutive MCP egress failures before the per-server circuit opens "
            "(#1203). Matches frontier `failure_threshold`."
        ),
    )
    cooldown_seconds: float = Field(
        default=30.0,
        ge=1.0,
        description=(
            "Seconds an open MCP egress circuit stays fail-fast before a half-open "
            "probe (#1203)."
        ),
    )
    server_side_responses: bool = Field(
        default=False,
        description=(
            "When true, Responses may include `type: mcp` tools that resolve to a "
            "configured `integrations.mcp_servers` id (`server_label`); daari lists "
            "tools, runs egress `tools/call` on model tool rounds, and continues the "
            "turn (#1232). Default false keeps the #1135 honesty 400 for hosted types."
        ),
    )
    server_side_messages: bool = Field(
        default=False,
        description=(
            "When true, Messages may include `mcp_servers` + `tools` entries with "
            "`type: mcp_toolset` whose `mcp_server_name` resolves to a configured "
            "`integrations.mcp_servers` id; daari lists tools, runs egress "
            "`tools/call` on model tool rounds, and continues the turn (#1261). "
            "Default false fails closed with an honesty 400."
        ),
    )
    scrub_pii: bool = Field(
        default=False,
        description=(
            "When true, replace PII (emails, SSNs, card and phone numbers, IPs) in "
            "string values of outbound MCP `tools/call` arguments with typed "
            "placeholders before they leave the device (#2783). Placeholders match "
            "the `frontier.scrub_pii` chat scrub in the same request. Default false; "
            "`integrations.mcp_servers[].scrub_pii` overrides per server."
        ),
    )
    max_result_chars: int = Field(
        default=2_097_152,
        ge=1,
        description=(
            "Max characters of a tools/call result text handed to the model "
            "after content[] extraction (#2180). Default 2 MiB lets a 1 MiB "
            "text item through intact. Truncation is never silent: warning, "
            "log event, and Prometheus counter."
        ),
    )


class McpOauthSettings(BaseModel):
    """RFC 9728 OAuth protected-resource discovery for `/mcp` (#1262, #1293)."""

    protected_resource: bool = Field(
        default=False,
        description=(
            "When true, serve `GET /.well-known/oauth-protected-resource` (and the "
            "`/mcp`-scoped variant) and attach a `WWW-Authenticate` challenge on "
            "unauthenticated `/mcp` requests when API-key auth is on (#1262). "
            "Default false leaves the existing 401 body unchanged. "
            "Editable via GET/PATCH /v1/daari/config ownership (config editor); "
            "secrets stay non-editable."
        ),
    )
    local_as: bool = Field(
        default=False,
        description=(
            "When true, expose a minimal on-box OAuth authorization server "
            "(``GET /.well-known/oauth-authorization-server`` + "
            "``POST /oauth/token`` client_credentials + ``POST /oauth/revoke`` "
            "RFC 7009) that mints short-lived Bearer tokens bound to an "
            "existing API/virtual key (#1293, #1475). Enforces "
            "``scopes_supported`` on mint and the ``mcp`` scope on ``/mcp``; "
            "revoked ``jti`` values fail verification. "
            "Advertises the local issuer in ``authorization_servers`` when that "
            "list is empty. Default false — discovery-only / external IdP stays "
            "the ``protected_resource`` path. "
            "Editable via config editor ownership."
        ),
    )
    resource: str = Field(
        default="",
        description=(
            "Optional public base URL for the resource metadata `resource` field "
            "(defaults to the request base URL). With `local_as` it is also the "
            "issuer and must use https unless the host is loopback (#2781). "
            "Env: DAARI_INTEGRATIONS__MCP_OAUTH__RESOURCE."
        ),
    )
    authorization_servers: list[str] = Field(
        default_factory=list,
        description=(
            "Authorization server issuer URLs advertised in the metadata document. "
            "Must use https unless the host is loopback (#2781)."
        ),
    )
    scopes_supported: list[str] = Field(
        default_factory=lambda: ["mcp"],
        description="OAuth scopes advertised for the MCP resource.",
    )
    token_ttl_seconds: int = Field(
        default=900,
        ge=60,
        le=86400,
        description=(
            "Access-token lifetime in seconds for local AS mint (#1293). Default 900."
        ),
    )
    signing_secret: str = Field(
        default="",
        description=(
            "HS256 secret for minting MCP access tokens (#1293). Empty derives from "
            "the primary master key. Env: DAARI_INTEGRATIONS__MCP_OAUTH__SIGNING_SECRET. "
            "Not editable via the config editor (secrets stay redacted)."
        ),
    )

    @model_validator(mode="after")
    def _require_https_oauth_urls(self) -> McpOauthSettings:
        from daari.security.egress_url import validate_oauth_url

        for server in self.authorization_servers:
            validate_oauth_url(server, kind="authorization")
        if self.local_as and self.resource.strip():
            validate_oauth_url(self.resource, kind="authorization")
        return self


class McpOpenApiSpecSettings(BaseModel):
    """One allowlisted OpenAPI document for /mcp/proxy (#1264)."""

    id: str = Field(description="Stable id clients pass as spec_id.")
    openapi_url: str = Field(
        default="",
        description="http(s) URL of the OpenAPI 3 JSON/YAML document (SSRF-checked).",
    )
    base_url: str = Field(
        default="",
        description=(
            "Optional API root for tools/call. When empty, uses OpenAPI servers[0].url."
        ),
    )
    operations: list[str] = Field(
        default_factory=list,
        description="Optional operationId allowlist; empty = all operations.",
    )


class McpOpenApiProxySettings(BaseModel):
    """Opt-in OpenAPI → MCP tool catalog / call proxy (#1264). Default off."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, POST /mcp/proxy lists and calls tools derived from "
            "configured OpenAPI specs. Default false."
        ),
    )
    specs: list[McpOpenApiSpecSettings] = Field(
        default_factory=list,
        description="Allowlisted OpenAPI sources (id + openapi_url required).",
    )


class McpRegistrySettings(BaseModel):
    """Opt-in MCP Registry advertisement at GET /v1/mcp/registry.json (#1277)."""

    enabled: bool = Field(
        default=False,
        description=(
            "When true, serve GET /v1/mcp/registry.json listing the built-in "
            "`/mcp` ingress and configured integrations.mcp_servers URLs. "
            "Advertisement-only; /mcp still enforces API-key / allowlists. "
            "Default false returns 404. Editable via config editor ownership."
        ),
    )
    public_base_url: str = Field(
        default="",
        description=(
            "Optional public base URL for the built-in daari server entry "
            "(defaults to the request base URL). "
            "Env: DAARI_INTEGRATIONS__MCP_REGISTRY__PUBLIC_BASE_URL."
        ),
    )


class IntegrationsSettings(BaseModel):
    sourcegraph: IntegrationEndpointSettings = Field(
        default_factory=lambda: IntegrationEndpointSettings(
            url="https://sourcegraph.com",
            triggers=["@sourcegraph"],
        )
    )
    ghe: IntegrationEndpointSettings = Field(
        default_factory=lambda: IntegrationEndpointSettings(
            url="https://api.github.com",
            triggers=["@ghe"],
        )
    )
    gitlab: IntegrationEndpointSettings = Field(
        default_factory=lambda: IntegrationEndpointSettings(
            url="https://gitlab.com/api/v4",
            triggers=["@gitlab"],
        )
    )
    # F5 MCP egress: daari → external MCP servers.
    mcp_servers: list[McpServerSettings] = Field(
        default_factory=list,
        description=(
            "External MCP servers daari can call. Each entry: id, url, optional "
            "token/triggers; `token` accepts `secret://` refs including "
            "`secret://oauth` client-credentials (auto-refresh near expiry; "
            "nested `client_secret` must be env-file/exec/keychain) (#2088); "
            "optional rpm/tpm (0=unlimited) per-server egress "
            "ceilings on tools/call and tools/list (429 + Retry-After + "
            "X-RateLimit-Scope mcp_server:<id>; independent of key-family mcp; "
            "both apply) (#1620). Optional timeout_seconds (0=default) sets the "
            "per-server HTTP timeout for tools/list and tools/call and the "
            "tools/list pagination deadline; 0 keeps the 30s client timeout and "
            "the module list deadline (#1995). Per-server rpm/tpm are editable "
            "via GET/PATCH /v1/daari/config ownership (config editor; id + rpm/tpm "
            "only; secrets omitted) (#1659). Opt-in OBO (#1319): "
            "auth_type=oauth2_token_exchange with token_exchange_endpoint, "
            "client_id, client_secret; optional audience, scopes, "
            "subject_token_type (default access_token)."
        ),
    )
    # MCP ingress tool governance: global default, then per-team (by team name);
    # a virtual key's `metadata.mcp` layers on top (issue #277).
    mcp_policy: McpToolPolicySettings = Field(
        default_factory=McpToolPolicySettings,
        description="Default MCP tool policy for every caller, including the master key.",
    )
    mcp_team_policies: dict[str, McpToolPolicySettings] = Field(
        default_factory=dict,
        description="Per-team MCP tool policy keyed by team name; layered on mcp_policy.",
    )
    # SEP-2663 Tasks for long-running tools/call (#289).
    mcp_tasks: McpTasksSettings = Field(default_factory=McpTasksSettings)
    mcp_tool_search: McpToolSearchSettings = Field(
        default_factory=McpToolSearchSettings,
        description=(
            "Semantic ranking for large MCP tools/list catalogs (#376). Off by default."
        ),
    )
    mcp_list_cache: McpListCacheSettings = Field(
        default_factory=McpListCacheSettings,
        description=(
            "tools/list _meta cache hints (ttlMs, cacheScope) for MCP 2026-07-28 (#979). "
            "cacheScope is public when the catalog is not ACL-filtered; private otherwise."
        ),
    )
    mcp_egress: McpEgressSettings = Field(
        default_factory=McpEgressSettings,
        description=(
            "SSRF / private-network guards and per-server resilience for "
            "integrations.mcp_servers (#1214, #1203). Default denies loopback, "
            "RFC1918, link-local, and metadata addresses; retries use "
            "`upstream.retry`; circuit opens after `failure_threshold` failures."
        ),
    )
    mcp_aggregate_egress: McpAggregateEgressSettings = Field(
        default_factory=McpAggregateEgressSettings,
        description=(
            "Opt-in merge of `integrations.mcp_servers` tools into `/mcp` "
            "`tools/list` / `tools/call` (#1294). Off by default."
        ),
    )
    mcp_guardrails: GuardrailSettings = Field(
        default_factory=GuardrailSettings,
        description=(
            "Guardrail rules applied to MCP tools/call arguments (input_rules) before "
            "execution and to results (output_rules) after, on the /mcp ingress, the "
            "legacy /v1/mcp/query route, and outbound calls to integrations.mcp_servers. "
            "Same shape as top-level `guardrails`; off by default."
        ),
    )
    mcp_oauth: McpOauthSettings = Field(
        default_factory=McpOauthSettings,
        description=(
            "RFC 9728 OAuth protected-resource discovery for MCP clients (#1262). "
            "Off by default."
        ),
    )
    mcp_openapi_proxy: McpOpenApiProxySettings = Field(
        default_factory=McpOpenApiProxySettings,
        description=(
            "Opt-in OpenAPI → MCP tools proxy at POST /mcp/proxy (#1264). "
            "Off by default; specs are allowlisted and SSRF-checked."
        ),
    )
    mcp_registry: McpRegistrySettings = Field(
        default_factory=McpRegistrySettings,
        description=(
            "Opt-in MCP Registry advertisement at GET /v1/mcp/registry.json "
            "(#1277). Off by default."
        ),
    )


class AlertSettings(BaseModel):
    """Operator webhooks for budget thresholds (#333). Empty URL disables."""

    budget_webhook_url: str = ""
    budget_webhook_secret: str = ""
    budget_webhook_secret_previous: str = Field(
        default="",
        description=(
            "Previous budget webhook HMAC secret kept during rotation grace "
            "(#1680). Signing always uses budget_webhook_secret; receivers "
            "should verify against current or previous. Set via "
            "`daari alerts rotate-secret budget`."
        ),
    )
    budget_webhook_secret_rotated_at: str = Field(
        default="",
        description=(
            "ISO-8601 timestamp when budget_webhook_secret_previous was last "
            "set by rotation (#1680). Doctor tips when the previous secret "
            "has been in place a long time."
        ),
    )
    budget_thresholds: list[float] = Field(default_factory=lambda: [0.8, 1.0])
    member_budget_thresholds: list[float] = Field(
        default_factory=list,
        description=(
            "Optional ratios of a key's user_daily_usd_cap. When set, a named "
            "end user on a team key crossing one of these ratios POSTs a "
            "budget webhook with scope=member (#1633). Empty disables member "
            "alerts and leaves key/team alerts unchanged. "
            "Env: DAARI_ALERTS__MEMBER_BUDGET_THRESHOLDS."
        ),
    )
    key_expiry_webhook_url: str = Field(
        default="",
        description=(
            "Opt-in webhook for virtual keys entering the expiring-soon window "
            "(#1546). Empty disables."
        ),
    )
    key_expiry_webhook_secret: str = Field(
        default="",
        description=(
            "HMAC secret for key_expiry webhooks (X-Daari-Signature). "
            "Supports secret:// refs (#1546)."
        ),
    )
    key_expiry_webhook_secret_previous: str = Field(
        default="",
        description=(
            "Previous key_expiry webhook HMAC secret during rotation grace "
            "(#1680). Signing uses key_expiry_webhook_secret; receivers verify "
            "against either. Set via `daari alerts rotate-secret key-expiry`."
        ),
    )
    key_expiry_webhook_secret_rotated_at: str = Field(
        default="",
        description=(
            "ISO-8601 timestamp when key_expiry_webhook_secret_previous was "
            "last set by rotation (#1680)."
        ),
    )
    key_expiry_warn_days: int = Field(
        default=14,
        ge=0,
        description=(
            "Days before expires_at for doctor warnings, Prometheus "
            "expiring_soon gauge, and key_expiry webhooks (#1546). "
            "Env: DAARI_ALERTS__KEY_EXPIRY_WARN_DAYS."
        ),
    )
    responses_completion_webhook_url: str = Field(
        default="",
        description=(
            "Opt-in webhook when a background Responses job reaches a terminal "
            "status (#1892). Empty disables (no network call). Doctor tips "
            "`responses_completion_webhook_secret` when this URL is set without "
            "a signing secret (#1934)."
        ),
    )
    responses_completion_webhook_secret: str = Field(
        default="",
        description=(
            "HMAC secret for Responses completion webhooks "
            "(X-Daari-Signature). Supports secret:// refs (#1892)."
        ),
    )
    responses_completion_webhook_secret_previous: str = Field(
        default="",
        description=(
            "Previous Responses completion webhook HMAC secret during "
            "rotation grace (#1913). Signing uses "
            "responses_completion_webhook_secret; receivers verify against "
            "either. Set via `daari alerts rotate-secret responses`."
        ),
    )
    responses_completion_webhook_secret_rotated_at: str = Field(
        default="",
        description=(
            "ISO-8601 timestamp when responses_completion_webhook_secret_previous "
            "was last set by rotation (#1913)."
        ),
    )
    batches_completion_webhook_url: str = Field(
        default="",
        description=(
            "Org-default webhook when a /v1/batches job reaches a terminal "
            "status (#2069, #2077). Empty disables (no network call). "
            "Per-request `callback_url` on POST /v1/batches overrides this URL "
            "for that job. Doctor tips `batches_completion_webhook_secret` when "
            "this URL is set without a signing secret. Legacy YAML key "
            "`batch_completion_webhook_url` is accepted."
        ),
    )
    batches_completion_webhook_secret: str = Field(
        default="",
        description=(
            "HMAC secret for batches completion webhooks "
            "(X-Daari-Signature). Supports secret:// refs (#2069, #2077)."
        ),
    )
    batches_completion_webhook_secret_previous: str = Field(
        default="",
        description=(
            "Previous batches completion webhook HMAC secret during rotation "
            "grace (#2069, #2077). Signing uses "
            "batches_completion_webhook_secret; receivers verify against either. "
            "Set via `daari alerts rotate-secret batches`."
        ),
    )
    batches_completion_webhook_secret_rotated_at: str = Field(
        default="",
        description=(
            "ISO-8601 timestamp when batches_completion_webhook_secret_previous "
            "was last set by rotation (#2069, #2077)."
        ),
    )
    performance_enabled: bool = Field(
        default=True,
        description=(
            "On-box spike monitor for frontier spend, traffic, p95 latency, "
            "and 5xx rate versus the prior 7 days (#2360). Default on. Set "
            "false to kill the detector, the report section, and webhooks."
        ),
    )
    performance_webhook_url: str = Field(
        default="",
        description=(
            "Optional webhook for a newly opened performance spike (#2360). "
            "Empty still lists open alerts on `daari report` and does not POST."
        ),
    )
    performance_webhook_secret: str = Field(
        default="",
        description=(
            "HMAC secret for performance-spike webhooks (X-Daari-Signature), "
            "same scheme as budget alerts (#2360)."
        ),
    )
    performance_spend_ratio: float = Field(
        default=2.0,
        gt=1,
        description="Last-24h frontier USD must exceed this times the prior-7-day daily average.",
    )
    performance_traffic_ratio: float = Field(
        default=2.0,
        gt=1,
        description="Last-24h request count must exceed this times the prior-7-day daily average.",
    )
    performance_latency_ratio: float = Field(
        default=1.5,
        gt=1,
        description="Last-24h p95 latency must exceed this times the prior-7-day p95.",
    )
    performance_error_rate_ratio: float = Field(
        default=2.0,
        gt=1,
        description="Last-24h 5xx rate must exceed this times the prior-7-day rate.",
    )
    performance_min_baseline_requests: int = Field(
        default=20,
        ge=1,
        description="No spike fires until the prior 7 days contain at least this many samples.",
    )

    @model_validator(mode="before")
    @classmethod
    def _alias_legacy_batch_completion_webhook(cls, data: object) -> object:
        """Map singular batch_* keys from #2069 onto batches_* (#2077)."""
        if not isinstance(data, dict):
            return data
        pairs = (
            ("batches_completion_webhook_url", "batch_completion_webhook_url"),
            ("batches_completion_webhook_secret", "batch_completion_webhook_secret"),
            (
                "batches_completion_webhook_secret_previous",
                "batch_completion_webhook_secret_previous",
            ),
            (
                "batches_completion_webhook_secret_rotated_at",
                "batch_completion_webhook_secret_rotated_at",
            ),
        )
        out = dict(data)
        for new_key, old_key in pairs:
            if not str(out.get(new_key) or "").strip() and str(out.get(old_key) or "").strip():
                out[new_key] = out[old_key]
        return out

    @field_validator("budget_thresholds")
    @classmethod
    def _thresholds(cls, value: list[float]) -> list[float]:
        cleaned = sorted({float(item) for item in value if 0 < float(item) <= 1.0})
        return cleaned or [0.8, 1.0]

    @field_validator("member_budget_thresholds")
    @classmethod
    def _member_thresholds(cls, value: list[float]) -> list[float]:
        return sorted({float(item) for item in value if 0 < float(item) <= 1.0})


class KeyLockoutSettings(BaseModel):
    """Per-key (prefix) soft lockout, independent of the IP throttle (#1684)."""

    enabled: bool = Field(
        default=True,
        description=(
            "When false, invalid attempts are not counted per key prefix. "
            "Env: DAARI_AUTH__KEY_LOCKOUT__ENABLED."
        ),
    )
    max_failures: int = Field(
        default=10,
        ge=0,
        description=(
            "Invalid-auth attempts for one key prefix within window_seconds "
            "before lockout. 0 disables the counter. Matches auth.max_failures. "
            "Env: DAARI_AUTH__KEY_LOCKOUT__MAX_FAILURES."
        ),
    )
    window_seconds: float = Field(
        default=60.0,
        gt=0,
        description=(
            "Sliding window for auth.key_lockout.max_failures. "
            "Env: DAARI_AUTH__KEY_LOCKOUT__WINDOW_SECONDS."
        ),
    )
    lockout_seconds: int = Field(
        default=60,
        ge=1,
        description=(
            "How long a tripped key prefix stays locked (Retry-After). "
            "Env: DAARI_AUTH__KEY_LOCKOUT__LOCKOUT_SECONDS."
        ),
    )


class AuthSettings(BaseModel):
    """Invalid API-key brute-force throttle (#935) and per-key lockout (#1684)."""

    key_lockout: KeyLockoutSettings = Field(default_factory=KeyLockoutSettings)
    resolve_grace_ttl_s: float = Field(
        default=0.0,
        ge=0,
        description=(
            "Seconds to serve a last-known-good virtual key from an in-process "
            "cache when the Postgres VK store raises PostgresBackendUnavailable "
            "(#2163). 0 (default) keeps today's fail-closed behavior. Non-zero "
            "is a revocation-latency trade-off: a revoked key may still auth "
            "until the TTL elapses. Expired keys are never grace-served. "
            "Env: DAARI_AUTH__RESOLVE_GRACE_TTL_S."
        ),
    )
    throttle_enabled: bool = Field(
        default=True,
        description="When false, invalid-key attempts are never rate-limited.",
    )
    max_failures: int = Field(
        default=10,
        ge=0,
        description=(
            "Invalid-key failures per client IP within window_seconds before 429. "
            "0 disables the counter. Env: DAARI_AUTH__MAX_FAILURES."
        ),
    )
    window_seconds: float = Field(
        default=60.0,
        gt=0,
        description="Sliding window for auth.max_failures. Env: DAARI_AUTH__WINDOW_SECONDS.",
    )
    exempt_loopback: bool = Field(
        default=True,
        description="Skip throttling for 127.0.0.1 / ::1 / localhost.",
    )


class SecretsSettings(BaseModel):
    """Runtime refresh for non-oauth ``secret://`` refs (#1204)."""

    refresh_ttl_seconds: float = Field(
        default=300.0,
        ge=0,
        description=(
            "TTL for re-resolving env-file/exec/keychain secret:// refs at use "
            "time. 0 = resolve once at boot (legacy). Default 300s. Env-file "
            "refs also re-resolve when the source file mtime changes. "
            "Env: DAARI_SECRETS__REFRESH_TTL_SECONDS."
        ),
    )


class SecurityAuditSettings(BaseModel):
    """Privacy dials for enterprise audit persistence (#2136)."""

    omit_client_ip: bool = Field(
        default=False,
        description=(
            "When true, new enterprise audit events that would store a "
            "requester IP write the sentinel '[omitted]' for client_ip "
            "(and actor when it would duplicate the IP). Throttle/lockout "
            "in-memory counters still use the real IP. Default false "
            "preserves today's capture (#2136). Env: "
            "DAARI_SECURITY__AUDIT__OMIT_CLIENT_IP."
        ),
    )


class SecuritySettings(BaseModel):
    """Optional at-rest encryption and air-gapped egress controls."""

    audit: SecurityAuditSettings = Field(default_factory=SecurityAuditSettings)
    at_rest_key: str = Field(
        default="",
        description=(
            "Customer-held key for AES-GCM encryption of response-store bodies, "
            "request-log payloads, L0/L1 disk-cache values, files content, and "
            "batch job payloads. Accepts plaintext or secret:// refs. Empty "
            "(default) leaves stores plaintext — no migration required. Env: "
            "DAARI_SECURITY__AT_REST_KEY."
        ),
    )
    at_rest_key_previous: str = Field(
        default="",
        description=(
            "Previous at-rest key kept during rotation so tagged rows still "
            "decrypt. New writes always use at_rest_key. Accepts secret://. "
            "Env: DAARI_SECURITY__AT_REST_KEY_PREVIOUS."
        ),
    )
    offline_mode: bool = Field(
        default=False,
        description=(
            "When true, shared outbound httpx clients (frontier, MCP egress, "
            "TTS, webhooks, enforcement sync, OTel) refuse connections to "
            "non-loopback / non-private hosts unless the hostname is listed in "
            "offline_allow_hosts (#2034). Local Ollama / RFC1918 backends stay "
            "open. Editable via GET/PATCH /v1/daari/config ownership (config "
            "editor; live without restart) (#2076). Env: "
            "DAARI_SECURITY__OFFLINE_MODE."
        ),
    )
    offline_allow_hosts: list[str] = Field(
        default_factory=list,
        description=(
            "Hostnames permitted for egress while offline_mode is on (on-estate "
            "DNS names). Loopback and RFC1918 targets need no entry. Editable "
            "via GET/PATCH /v1/daari/config ownership (config editor; live "
            "without restart) (#2076). Env: DAARI_SECURITY__OFFLINE_ALLOW_HOSTS "
            "(JSON list)."
        ),
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DAARI_", env_nested_delimiter="__")

    server: ServerSettings = Field(default_factory=ServerSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    secrets: SecretsSettings = Field(default_factory=SecretsSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    budgets: BudgetsSettings = Field(default_factory=BudgetsSettings)
    models: ModelsSettings = Field(default_factory=ModelsSettings)
    ollama: OllamaSettings = Field(default_factory=OllamaSettings)
    systemone: SystemOneSettings = Field(default_factory=SystemOneSettings)
    decisions: DecisionsSettings = Field(default_factory=DecisionsSettings)
    mlx: MLXSettings = Field(default_factory=MLXSettings)
    asr: AsrSettings = Field(default_factory=AsrSettings)
    ocr: OcrSettings = Field(default_factory=OcrSettings)
    tts: TtsSettings = Field(default_factory=TtsSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    frontier: FrontierSettings = Field(default_factory=FrontierSettings)
    anthropic: AnthropicSettings = Field(default_factory=AnthropicSettings)
    tools: ToolsSettings = Field(default_factory=ToolsSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    usage: UsageSettings = Field(default_factory=UsageSettings)
    files: FilesSettings = Field(default_factory=FilesSettings)
    batches: BatchesSettings = Field(default_factory=BatchesSettings)
    responses: ResponsesSettings = Field(default_factory=ResponsesSettings)
    idempotency: IdempotencySettings = Field(default_factory=IdempotencySettings)
    pricing: PricingSettings = Field(default_factory=PricingSettings)
    upstream: UpstreamSettings = Field(default_factory=UpstreamSettings)
    trace: TraceSettings = Field(default_factory=TraceSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    learning: LearningSettings = Field(default_factory=LearningSettings)
    context_optimizer: ContextOptimizerSettings = Field(default_factory=ContextOptimizerSettings)
    guardrails: GuardrailSettings = Field(default_factory=GuardrailSettings)
    boundaries: BoundariesSettings = Field(default_factory=BoundariesSettings)
    integrations: IntegrationsSettings = Field(default_factory=IntegrationsSettings)
    enterprise: OrgSettings = Field(default_factory=OrgSettings)
    alerts: AlertSettings = Field(default_factory=AlertSettings)
    skills_system_prefix: str = Field(
        default="",
        description=(
            "Runtime-only: markdown loaded from ~/.daari/skills/ and prepended "
            "as a system prefix. Supports flat *.md files and AAIF Agent Skills "
            "packages (~/.daari/skills/<name>/SKILL.md, directory name = skill "
            "title). Nested depth beyond one level is ignored; empty/unreadable "
            "SKILL.md is skipped. Inventory without starting the daemon: "
            "`daari skills list` (alias `daari skills ls`)."
        ),
    )
    # Named model access groups referenced by virtual keys and teams (#708).
    model_groups: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Named model groups (exact names or globs such as claude-*). "
            "Keys and teams reference them by name; enforcement is the union "
            "of allowed_models and the referenced groups, intersected across "
            "team and key."
        ),
    )

    @model_validator(mode="after")
    def _sso_guardrail_profiles_exist(self) -> Settings:
        """SSO key policies may only name declared guardrails.profiles (#1548)."""
        sso = getattr(getattr(self, "enterprise", None), "sso", None)
        if sso is None:
            return self
        known = set(getattr(self.guardrails, "profiles", None) or {})
        policies = [
            (f"key_mappings.{claim}", policy)
            for claim, policy in (getattr(sso, "key_mappings", None) or {}).items()
        ]
        default = getattr(sso, "default_policy", None)
        if default is not None:
            policies.append(("default_policy", default))
        for label, policy in policies:
            name = str(getattr(policy, "guardrail_profile", None) or "").strip()
            if name and name not in known:
                raise ValueError(
                    f"enterprise.sso.{label}.guardrail_profile: "
                    f"unknown guardrail profile {name!r} (declare it under guardrails.profiles)"
                )
        return self

    @classmethod
    def load(cls, config_path: Path | None = None, *, strict: bool | None = None) -> Settings:
        user, merged = assemble_config(config_path)
        settings = cls.model_validate(merged)
        from daari.config.validate import apply_unknown_key_policy, unknown_config_keys

        apply_unknown_key_policy(unknown_config_keys(user, cls), strict=strict)
        return settings

    @property
    def l0_cache_path(self) -> Path:
        return Path(self.cache.l0.path).expanduser()

    @property
    def l1_cache_path(self) -> Path:
        return Path(self.cache.l1.path).expanduser()

    @property
    def context_store_path(self) -> Path:
        return Path(self.context.path).expanduser()

    @property
    def usage_ledger_path(self) -> Path:
        return Path(self.usage.path).expanduser()

    @property
    def files_store_path(self) -> Path:
        return Path(self.files.path).expanduser()

    @property
    def batches_store_path(self) -> Path:
        return Path(self.batches.path).expanduser()

    @property
    def virtual_keys_path(self) -> Path:
        return Path(self.server.virtual_keys.path).expanduser()

    @property
    def trace_store_path(self) -> Path:
        return Path(self.trace.path).expanduser()

    @property
    def feedback_store_path(self) -> Path:
        return Path(self.learning.path).expanduser()

    @property
    def example_store_path(self) -> Path:
        return Path(self.learning.examples_path).expanduser()

    @property
    def org_cache_root(self) -> Path | None:
        org_id = self.enterprise.resolved_org_id
        if not self.enterprise.enabled or not org_id:
            return None
        if self.enterprise.shared_cache_path:
            return Path(self.enterprise.shared_cache_path).expanduser()
        return Path.home() / ".daari" / "org" / org_id / "cache"

    @property
    def org_shared_cache_root(self) -> Path | None:
        org_id = self.enterprise.resolved_org_id
        if not org_id:
            return None
        if self.enterprise.shared_cache_path:
            return Path(self.enterprise.shared_cache_path).expanduser()
        return Path.home() / ".daari" / "org" / org_id / "shared-cache"

    def resolve_frontier_api_key(self) -> str | None:
        return (
            os.environ.get("DAARI_FRONTIER_API_KEY")
            or os.environ.get("OPENROUTER_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )


def load_user_config(config_path: Path | None = None) -> dict[str, Any]:
    """File + profile + env layers, after the legacy `org` shim. Not defaults."""
    file_data: dict[str, Any] = {}
    path = config_path or Path.home() / ".daari" / "config.yaml"
    if path.is_file():
        with path.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
            if isinstance(loaded, dict):
                file_data = loaded
    user = _deep_merge(_deep_merge(file_data, _load_profile_overrides()), _load_env_overrides())
    if isinstance(user.get("org"), dict):
        user["enterprise"] = _deep_merge(user.get("enterprise", {}), user["org"])
        user.pop("org", None)
    return user


def assemble_config(config_path: Path | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (user layers, defaults-merged tree) ready for validation."""
    user = load_user_config(config_path)
    merged = _deep_merge(_load_defaults_yaml(), user)
    merged["skills_system_prefix"] = _load_skills_system_prefix()
    return user, merged


def _load_defaults_yaml() -> dict[str, Any]:
    path = Path(__file__).parent / "defaults.yaml"
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data if isinstance(data, dict) else {}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _load_env_overrides() -> dict[str, Any]:
    """Load DAARI_* env vars into nested config dict using __ separator."""
    data: dict[str, Any] = {}
    prefix = "DAARI_"
    for key, value in os.environ.items():
        if not key.startswith(prefix):
            continue
        if "__" not in key:
            continue
        path = key[len(prefix) :].lower().split("__")
        cursor: dict[str, Any] = data
        for segment in path[:-1]:
            if segment not in cursor or not isinstance(cursor[segment], dict):
                cursor[segment] = {}
            cursor = cursor[segment]
        cursor[path[-1]] = _coerce_env_value(value)
    org_id = os.environ.get("DAARI_ORG_ID")
    if org_id:
        enterprise = data.setdefault("enterprise", {})
        if isinstance(enterprise, dict):
            enterprise.setdefault("enabled", True)
            enterprise["org_id"] = org_id
    return data


def _load_profile_overrides() -> dict[str, Any]:
    profile_env = (os.environ.get("DAARI_PROFILE") or "").strip()
    profile_path = _resolve_profile_path(profile_env)
    if profile_path is None or not profile_path.is_file():
        return {}
    with profile_path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data if isinstance(data, dict) else {}


def _resolve_profile_path(profile_env: str) -> Path | None:
    profile_root = Path.home() / ".daari" / "profiles"
    if profile_env:
        env_path = Path(profile_env).expanduser()
        if env_path.is_absolute() or "/" in profile_env:
            return env_path
        if env_path.suffix in {".yaml", ".yml"}:
            return profile_root / env_path
        return profile_root / f"{profile_env}.yaml"

    cwd = Path.cwd().resolve()
    cwd_hash = hashlib.sha1(str(cwd).encode("utf-8")).hexdigest()[:12]
    cwd_slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", cwd.name).strip("-").lower() or "project"
    hash_candidate = profile_root / f"{cwd_hash}.yaml"
    slug_candidate = profile_root / f"{cwd_slug}.yaml"
    if hash_candidate.is_file():
        return hash_candidate
    if slug_candidate.is_file():
        return slug_candidate
    return None


def _load_skills_system_prefix() -> str:
    """Load flat ``*.md`` skills and AAIF package dirs (``*/SKILL.md``) (#1937).

    Only immediate children of ``~/.daari/skills/`` are considered — nested
    packages deeper than one level are ignored. Shared with MCP SEP-2640 (#1965).
    """
    from daari.skills.catalog import skills_system_prefix

    return skills_system_prefix()


def _coerce_env_value(raw: str) -> Any:
    lowered = raw.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    try:
        if "." in raw:
            return float(raw)
        return int(raw)
    except ValueError:
        return raw


@lru_cache
def get_settings() -> Settings:
    return Settings.load()
