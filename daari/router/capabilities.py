"""Model capability catalog + tier filtering (issue #113).

Capabilities are declared per model in config (`models.capabilities`) and
optionally probed. The router skips tiers whose model lacks a required
capability (e.g. tools → skip models without `tools`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from daari.gateway.internal import InternalRequest

KNOWN_CAPABILITIES = ("tools", "json", "vision", "audio", "long_context")

# Provider-documented capabilities for shipped frontier ids (issue #355).
# Prefix / vendor-alias lookup lives in `known_model_capabilities`.
# Claude Fable 5.1 / Opus 5 / Sonnet 5: tools, vision, 1M context, JSON
# (https://platform.claude.com/docs/en/models/overview).
# GPT-6 Astra and the GPT-5.6 family: tools, JSON, image input, ≥1M context.
# GPT-6.1 Sol / GPT-6.2 Astra+Sol: same capability set (tools + vision).
# Gemini 3.8 Flash: tools, JSON, native image/audio/video, 1M context
# (https://ai.google.dev/gemini-api/docs/latest-model).
# Gemini 4 Carbon / Argon: same multimodal set (images/audio/video/PDF) +
# 1M context (https://aistudio.google.com/learn/gemini-4-carbon-developer-guide).
# Gemini 4 Hydrogen / Neon: that same set, plus thinking level xhigh
# (https://aistudio.google.com/docs/whats-new-gemini-4-hydrogen,
# https://aistudio.google.com/docs/whats-new-gemini-4-neon).
_FRONTIER_CAPABILITIES: dict[str, frozenset[str]] = {
    name: frozenset({"tools", "json", "vision", "long_context"})
    for name in (
        "claude-fable-5-1",
        "claude-fable-5-2",
        "claude-mythos-5-2",
        "claude-opus-5",
        "claude-opus-5-5",
        "claude-opus-5-6",
        "claude-sonnet-5",
        "claude-sonnet-5-5",
        "claude-sonnet-5-6",
        "claude-haiku-4-5",
        "claude-haiku-5-5",
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.3-astra",
        # Rolling ChatGPT Instant alias (rates in pricing; snapshot moves).
        "chat-latest",
        "gpt-5.6",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
        "gemini-3.8-flash",
        "gemini-4-carbon",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "grok-4.7",
    )
}

# Decisions API model: text + image inputs, typed answers (no chat tools).
_FRONTIER_CAPABILITIES["gpt-6-luna"] = frozenset({"vision", "json"})

# OpenAI chat + Gemini ship input_audio / native audio (#2037). Claude and
# gpt-6-luna (decisions) stay vision-only.
for _audio_model in (
    "gpt-6-astra",
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6.2-astra",
    "gpt-6.2-sol",
    "gpt-6.3-astra",
    "chat-latest",
    "gpt-5.6",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
    "gemini-3.8-flash",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4o-audio-preview",
):
    _FRONTIER_CAPABILITIES[_audio_model] = frozenset(
        {"tools", "json", "vision", "audio", "long_context"}
    )

# Local Ollama multimodal / code-agent tags when config capabilities are empty
# (#2037, #2147).
_LOCAL_CAPABILITIES: dict[str, frozenset[str]] = {
    "lfm3-omni": frozenset({"tools", "json", "vision", "audio"}),
    "lfm3-vl": frozenset({"tools", "json", "vision"}),
    "mimo-v2.6": frozenset({"tools", "json"}),
    "ripple-preview": frozenset({"tools", "json"}),
}

# OpenAI Live API catalog ids — audio in/out; no /v1/live proxy yet (#2394).
_LIVE_CAPABILITIES: frozenset[str] = frozenset({"audio", "live"})
_LIVE_CATALOG_MODELS: tuple[str, ...] = ("gpt-live-1.1", "gpt-live-1")
for _live_model in _LIVE_CATALOG_MODELS:
    _FRONTIER_CAPABILITIES[_live_model] = _LIVE_CAPABILITIES

# OpenRouter Seed-TTS 3.0 — streaming text→audio; discovery + FinOps (#2543).
_TTS_CAPABILITIES: frozenset[str] = frozenset({"audio", "speech", "streaming_tts"})
_TTS_CATALOG_MODELS: tuple[str, ...] = (
    "bytedance-seed/seed-tts-3-0",
    "seed-tts-3-0",
)
_TTS_RESPONSE_FORMATS: tuple[str, ...] = ("mp3", "pcm", "wav")
_TTS_VOICE_COUNT = 502
for _tts_model in _TTS_CATALOG_MODELS:
    _FRONTIER_CAPABILITIES[_tts_model] = _TTS_CAPABILITIES

# OpenAI healthcare model configurations — same multimodal set as parent
# Astra/Sol; always listed on /v1/models for discovery honesty (#2453).
_HEALTHCARE_CATALOG_MODELS: tuple[str, ...] = (
    "gpt-6.2-astra-healthcare",
    "gpt-6.2-sol-healthcare",
    "gpt-6-astra-healthcare",
    "gpt-6.1-sol-healthcare",
    "gpt-6.3-astra-healthcare",
    "gpt-6.1-terra-healthcare",
    "gpt-6-luna-healthcare",
)
_HEALTHCARE_CAPABILITIES: frozenset[str] = frozenset(
    {"tools", "json", "vision", "audio", "long_context"}
)
for _healthcare_model in _HEALTHCARE_CATALOG_MODELS:
    _FRONTIER_CAPABILITIES[_healthcare_model] = _HEALTHCARE_CAPABILITIES


def is_healthcare_model(model_id: str) -> bool:
    """True when ``model_id`` is an OpenAI healthcare configuration (#2453/#2454)."""
    from daari.pricing import matching_model_key

    return matching_model_key(model_id, _HEALTHCARE_CATALOG_MODELS) is not None


class UnsupportedCapability(Exception):
    """The request needs a capability no configured local model declares."""

    def __init__(self, required: set[str]):
        self.required = frozenset(required)
        missing = ", ".join(sorted(self.required))
        super().__init__(f"no configured model supports required capabilities: {missing}")


@dataclass
class CapabilityCatalog:
    # model name -> frozenset of capability strings
    models: dict[str, frozenset[str]] = field(default_factory=dict)
    # Default when a model has no entry: assume basic chat only.
    default: frozenset[str] = field(default_factory=lambda: frozenset())

    def for_model(self, model: str) -> frozenset[str]:
        if model in self.models:
            return self.models[model]
        known = known_model_capabilities(model)
        if known:
            return known
        return self.default

    def supports(self, model: str, required: Iterable[str]) -> bool:
        caps = self.for_model(model)
        return all(cap in caps for cap in required)


def known_model_capabilities(model: str) -> frozenset[str]:
    """Shipped capability tags for a frontier or local model id, or empty.

    Dated snapshots and vendor-prefixed aliases (`anthropic.claude-fable-5-1`)
    resolve through the same longest-key match as pricing. Local Ollama tags
    such as ``lfm3-omni`` are exact / prefix matches (#2037).
    """
    from daari.pricing import matching_model_key

    blob = (model or "").strip()
    if blob:
        local_key = matching_model_key(blob, _LOCAL_CAPABILITIES)
        if local_key is None:
            # matching_model_key may miss bare tags; try exact / prefix.
            lowered = blob.casefold()
            for name, caps in _LOCAL_CAPABILITIES.items():
                if lowered == name or lowered.startswith(f"{name}:"):
                    return caps
        else:
            return _LOCAL_CAPABILITIES[local_key]

    key = matching_model_key(model, _FRONTIER_CAPABILITIES)
    if key is None:
        return frozenset()
    return _FRONTIER_CAPABILITIES[key]


def required_capabilities(request: InternalRequest) -> set[str]:
    """Infer capabilities the request needs from its shape.

    Length / context-window hops use `routing.context_windows` via
    context-window escalation (#385 / #401), not a separate long_context
    char threshold here.
    """
    needed: set[str] = set()
    if request.tools or request.has_tool_calls_in_history:
        needed.add("tools")
    if any(message.images for message in request.messages):
        needed.add("vision")
    if any(message.audio for message in request.messages):
        needed.add("audio")
    if request.sampling.response_format_json:
        needed.add("json")
    return needed


def filter_tiers_by_capability(
    tiers: list[str],
    *,
    tier_models: dict[str, str],
    catalog: CapabilityCatalog,
    required: set[str],
    extra_models: dict[str, list[str]] | None = None,
) -> list[str]:
    """Drop tiers whose model lacks any required capability. Empty required → no-op."""
    if not required:
        return list(tiers)
    extras = extra_models or {}
    kept: list[str] = []
    for tier in tiers:
        candidates = [tier_models.get(tier, ""), *extras.get(tier, [])]
        if any(model and catalog.supports(model, required) for model in candidates):
            kept.append(tier)
    return kept


_TRANSCRIPTION_MODEL_FAMILIES = (
    "whisper",
    "distil-whisper",
    "faster-whisper",
    "gpt-transcribe",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
    "parakeet",
    "canary-",
    "voxtral-mini-transcribe",
    "scribe_v",
    "scribe-v",
    "nova-2",
    "nova-3",
)
_RERANK_MODEL_FAMILIES = (
    "rerank-",
    "rerank_",
    "bge-reranker",
    "jina-reranker",
    "mxbai-rerank",
    "qwen3-reranker",
    "gte-rerank",
    "cohere-rerank",
    "amazon.rerank",
)

_MODALITY_DISCOVERY: dict[str, dict[str, Any]] = {
    "transcriptions": {
        "families": _TRANSCRIPTION_MODEL_FAMILIES,
        "modalities": {"input": ["audio"], "output": ["text"]},
        "accepted_parameters": ["file", "model", "language", "prompt", "response_format"],
    },
    "rerank": {
        "families": _RERANK_MODEL_FAMILIES,
        "modalities": {"input": ["text"], "output": ["scores"]},
        "accepted_parameters": ["query", "documents", "model", "top_n"],
    },
}


def _modality_metadata(modality: str) -> dict[str, Any]:
    spec = _MODALITY_DISCOVERY[modality]
    return {
        "modalities": {key: list(value) for key, value in spec["modalities"].items()},
        "accepted_parameters": list(spec["accepted_parameters"]),
    }


def _is_known_modality_model(model_id: str, modality: str) -> bool:
    from daari.pricing import _model_id_candidates

    families = _MODALITY_DISCOVERY[modality]["families"]
    return any(
        candidate.lower().startswith(families) for candidate in _model_id_candidates(model_id)
    )


def modality_targets(settings: Any, modality: str) -> list[tuple[str, str, str]]:
    """``(model_id, owned_by, via)`` for configured transcription or rerank models (#2780)."""
    declared = {
        str(name)
        for name, caps in (getattr(settings.models, "capabilities", None) or {}).items()
        if isinstance(caps, (list, tuple, set, frozenset)) and modality in caps
    }
    targets: dict[str, tuple[str, str, str]] = {}

    def add(model_id: Any, owned_by: str, via: str, *, explicit: bool = False) -> None:
        text = str(model_id or "").strip()
        if not text or text in targets:
            return
        if explicit or text in declared or _is_known_modality_model(text, modality):
            targets[text] = (text, owned_by, via)

    frontier = getattr(settings, "frontier", None)
    providers: list[tuple[str, str]] = []
    if bool(getattr(frontier, "enabled", False)):
        providers = [
            (str(entry.id), str(entry.model or ""))
            for entry in (getattr(frontier, "providers", None) or [])
        ]
        if not providers:
            providers = [
                (
                    str(getattr(frontier, "provider", "") or "frontier"),
                    str(getattr(frontier, "model", "") or ""),
                )
            ]

    if modality == "transcriptions":
        asr = getattr(settings, "asr", None)
        asr_model = str(getattr(asr, "model", "") or "").strip()
        if str(getattr(asr, "base_url", "") or "").strip():
            add(asr_model, "local", "local", explicit=True)
        elif providers and bool(getattr(asr, "frontier_fallback", False)):
            add(asr_model, providers[0][0], "frontier", explicit=True)

    for model_id in (settings.models.l3, settings.models.l4, settings.models.l5):
        add(model_id, "ollama", "local")
    pool = getattr(getattr(settings, "routing", None), "local_pool", None)
    for entry in getattr(pool, "backends", None) or []:
        if getattr(entry, "kind", "") == "openai":
            add(getattr(entry, "model", ""), "openai", "local")
    for owner, model_id in providers:
        add(model_id, owner, "frontier")
    for model_id in sorted(declared):
        if providers:
            add(model_id, providers[0][0], "frontier")
        else:
            add(model_id, "local", "local")
    return list(targets.values())


_CHAT_ENDPOINTS = ("/v1/chat/completions", "/v1/messages", "/v1/responses")
_SPECIALIZED_ENDPOINTS = (
    ("embed", "/v1/embeddings"),
    ("transcriptions", "/v1/audio/transcriptions"),
    ("speech", "/v1/audio/speech"),
    ("rerank", "/v1/rerank"),
)
# Families that are not general chat models even when configured as a tier.
_NON_CHAT_MARKERS = (
    "embed",
    "tts",
    "transcribe",
    "whisper",
    "rerank",
    "moderation",
    "dall-e",
    "gpt-image",
    "imagen",
    "realtime",
)


def supported_endpoints_for(
    model_id: str,
    caps: Iterable[str],
    settings: Any,
    *,
    chat: bool = False,
) -> list[str]:
    """daari routes that serve ``model_id`` (#2818); empty when unknown.

    ``chat`` marks a model the operator configured on a chat tier, which is
    enough to claim the chat surfaces even without capability tags.
    """
    from daari.gateway.decisions import (
        is_frontier_decisions_model,
        is_local_decisions_model,
    )
    from daari.gateway.extractions import is_frontier_extractions_model

    tags = {str(cap) for cap in caps}
    name = (model_id or "").strip()
    if not name or "live" in tags:
        return []

    embed = getattr(getattr(getattr(settings, "cache", None), "l1", None), "embedding_model", "")
    if name == "daari":
        return [*_CHAT_ENDPOINTS, "/v1/embeddings"] if embed else list(_CHAT_ENDPOINTS)

    endpoints: list[str] = []
    specialized = False
    for tag, endpoint in _SPECIALIZED_ENDPOINTS:
        if tag == "embed":
            if tag in tags or name == embed:
                specialized = True
                # /v1/embeddings only accepts the configured embedding model.
                if name == embed:
                    endpoints.append(endpoint)
        elif tag in tags or (tag == "speech" and "streaming_tts" in tags):
            specialized = True
            endpoints.append(endpoint)
    if specialized:
        return endpoints

    if is_frontier_extractions_model(name):
        return ["/v1/extractions"]
    lowered = name.lower()
    if is_frontier_decisions_model(name):
        if "decisions" in lowered:
            return ["/v1/decisions"]
        # The healthcare variant is catalogued as a chat configuration.
        if is_healthcare_model(name):
            return list(_CHAT_ENDPOINTS)
        return [*_CHAT_ENDPOINTS, "/v1/decisions"]
    if is_local_decisions_model(name, settings=settings):
        systemone = getattr(settings, "systemone", None)
        if not bool(getattr(systemone, "enabled", True)):
            return []
        return ["/v1/decisions", "/v1/extractions"]
    if "decision" in tags or any(marker in lowered for marker in _NON_CHAT_MARKERS):
        return []
    if chat or tags & set(KNOWN_CAPABILITIES):
        return list(_CHAT_ENDPOINTS)
    return []


def openai_model_cards(settings: Any) -> list[dict[str, Any]]:
    """OpenAI-shaped `/v1/models` rows with capability tags (G5 / #244)."""
    import time

    from daari.pricing import is_ollama_cloud_model

    catalog = catalog_from_settings(settings)
    created = int(time.time())
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    windows = _context_windows(settings)

    def add(
        model_id: str,
        owned_by: str,
        caps: Iterable[str],
        *,
        context_length: int | None = None,
    ) -> None:
        if not model_id or model_id in seen:
            return
        seen.add(model_id)
        card: dict[str, Any] = {
            "id": model_id,
            "object": "model",
            "created": created,
            "owned_by": owned_by,
            "capabilities": sorted(set(caps)),
        }
        # Omit unknown windows — never invent 0 (#400).
        if context_length is not None and int(context_length) > 0:
            card["context_length"] = int(context_length)
        # OpenAI facade: lifecycle + shutdown_date + server_tools (#1521 / #1653).
        card.update(openai_lifecycle_fields(model_id, settings))
        card["server_tools"] = anthropic_server_tools(model_id)
        speed = anthropic_speed_capability(model_id, pricing=getattr(settings, "pricing", None))
        if speed is not None:
            card["speed"] = speed
        ultra = openai_ultrafast_capability(model_id, settings=settings)
        flex = openai_flex_capability(
            model_id, pricing=getattr(settings, "pricing", None), settings=settings
        )
        service_tier = {}
        if ultra is not None:
            service_tier.update(ultra)
        if flex is not None:
            service_tier.update(flex)
        if service_tier:
            card["service_tier"] = service_tier
        if is_ollama_cloud_model(model_id):
            card["hosted_on"] = "ollama-cloud"
        if model_id in _LIVE_CATALOG_MODELS or "live" in set(caps):
            card["modalities"] = {"input": ["audio"], "output": ["audio"]}
            # Catalog honesty only — do not claim a working Live WS route.
            card["live_route"] = False
        from daari.pricing import matching_model_key

        if matching_model_key(model_id, ("gpt-6.3-astra",)) is not None:
            card["reasoning"] = {"persistent": True}
            card["modalities"] = {
                "input": ["text", "image", "audio", "video"],
                "output": ["text"],
            }
        if model_id in _TTS_CATALOG_MODELS or "speech" in set(caps):
            card["modalities"] = {"input": ["text"], "output": ["audio"]}
            card["streaming"] = True
            card["response_formats"] = list(_TTS_RESPONSE_FORMATS)
            card["voices"] = {"count": _TTS_VOICE_COUNT}
            from daari.gateway.speech import SPEECH_ACCEPTED_PARAMETERS, speech_languages_for

            card["accepted_parameters"] = list(SPEECH_ACCEPTED_PARAMETERS)
            languages = speech_languages_for(model_id)
            if languages:
                card["languages"] = list(languages)
        cards.append(card)

    local_union: set[str] = set()
    for model_id in (settings.models.l3, settings.models.l4, settings.models.l5):
        local_union |= set(catalog.for_model(model_id))
    # Virtual "daari" can land on any local tier; advertise the largest known window.
    daari_window = max(windows.values()) if windows else None
    add("daari", "daari", local_union, context_length=daari_window)
    add(
        settings.models.l3,
        "ollama",
        catalog.for_model(settings.models.l3),
        context_length=windows.get("L3"),
    )
    add(
        settings.models.l4,
        "ollama",
        catalog.for_model(settings.models.l4),
        context_length=windows.get("L4"),
    )
    add(
        settings.models.l5,
        "ollama",
        catalog.for_model(settings.models.l5),
        context_length=windows.get("L5"),
    )
    chat_ids = {settings.models.l3, settings.models.l4, settings.models.l5}
    embed = settings.cache.l1.embedding_model
    add(embed, "ollama", ("embed",))

    providers = list(getattr(settings.frontier, "providers", None) or [])
    if not providers and getattr(settings.frontier, "model", None):
        from daari.config.settings import FrontierProviderConfig

        providers = [
            FrontierProviderConfig(
                id=settings.frontier.provider,
                model=settings.frontier.model,
                base_url=settings.frontier.base_url,
            )
        ]
    for provider in providers:
        known = known_model_capabilities(provider.model)
        caps = list(known) if known else ["tools", "json"]
        if getattr(provider, "zdr", False):
            caps.append("zdr")
        chat_ids.add(provider.model)
        # Frontier cards: never overwrite with the local context_windows table.
        add(provider.model, provider.id, caps)
    pool = getattr(getattr(settings, "routing", None), "local_pool", None)
    for entry in getattr(pool, "backends", None) or []:
        if getattr(entry, "kind", "") == "openai" and getattr(entry, "model", ""):
            tiers = [str(t).upper() for t in (getattr(entry, "tiers", None) or [])]
            lengths = [windows[t] for t in tiers if t in windows]
            chat_ids.add(entry.model)
            add(
                entry.model,
                "openai",
                catalog.for_model(entry.model),
                context_length=max(lengths) if lengths else None,
            )
    # Local decisions judges when systemone path is live (#1619).
    systemone = getattr(settings, "systemone", None)
    if bool(getattr(systemone, "enabled", True)):
        from daari.gateway.decisions import VISION_LOCAL_MODELS, local_decisions_models

        for model_id in sorted(local_decisions_models(settings)):
            caps = ("decision", "vision") if model_id in VISION_LOCAL_MODELS else ("decision",)
            add(model_id, "ollama", caps)

    # OpenAI Live duration catalog — discovery honesty only (#2394).
    for model_id in _LIVE_CATALOG_MODELS:
        add(model_id, "openai", _LIVE_CAPABILITIES)

    # OpenRouter Seed-TTS 3.0 — discovery honesty for speech filters (#2543).
    for model_id in _TTS_CATALOG_MODELS:
        add(model_id, "openrouter", _TTS_CAPABILITIES)

    # Configured local TTS (#2370). Default listing is unchanged when TTS is off.
    from daari.gateway.speech import local_speech_discovery

    local_speech = local_speech_discovery(settings)
    if local_speech is not None:
        add(str(local_speech["id"]), str(local_speech["owned_by"]), _TTS_CAPABILITIES)
        local_card = next(
            (card for card in cards if card["id"] == local_speech["id"]),
            None,
        )
        if local_card is not None:
            voices = list(local_speech["voices"])
            local_card["voices"] = {"ids": voices, "count": len(voices)}
            local_card["response_formats"] = list(local_speech["response_formats"])
            local_card["accepted_parameters"] = list(local_speech["accepted_parameters"])
            languages = local_speech.get("languages")
            if languages:
                local_card["languages"] = list(languages)
            else:
                local_card.pop("languages", None)

    for modality in _MODALITY_DISCOVERY:
        for model_id, owned_by, _via in modality_targets(settings, modality):
            add(model_id, owned_by, (modality,))
            target_card = next(card for card in cards if card["id"] == model_id)
            target_card["capabilities"] = sorted({*target_card["capabilities"], modality})
            target_card.update(_modality_metadata(modality))

    # OpenAI healthcare configs — discovery honesty (#2453).
    for model_id in _HEALTHCARE_CATALOG_MODELS:
        add(model_id, "openai", _HEALTHCARE_CAPABILITIES)

    alias_sources: dict[str, str] = {}

    def alias_of(source_id: str, alias_id: str) -> None:
        """Copy a tier card onto a :floor / :nitro id (#1733)."""
        source = (source_id or "").strip()
        alias = (alias_id or "").strip()
        if not source or not alias or alias in seen:
            return
        target = next((card for card in cards if card["id"] == source), None)
        if target is None:
            return
        cloned = dict(target)
        cloned["id"] = alias
        alias_sources[alias] = source
        seen.add(alias)
        cards.append(cloned)

    floor_id = (settings.models.l3 or "").strip()
    nitro_id = ""
    for candidate in (settings.models.l5, settings.models.l4, settings.models.l3):
        text = (candidate or "").strip()
        if text:
            nitro_id = text
            break
    alias_of(floor_id, "daari:floor")
    alias_of(nitro_id, "daari:nitro")
    if floor_id:
        alias_of(floor_id, f"{floor_id}:floor")
    if nitro_id:
        alias_of(nitro_id, f"{nitro_id}:nitro")
    for card in cards:
        model_id = str(card["id"])
        if model_id != "daari" and not model_id.endswith((":floor", ":nitro")):
            continue
        caps = set(card["capabilities"])
        if caps & _MODALITY_DISCOVERY.keys():
            card["capabilities"] = sorted(caps - _MODALITY_DISCOVERY.keys())
            card.pop("modalities", None)
            card.pop("accepted_parameters", None)
    reject_retired = getattr(settings.models, "reject_retired", True) is not False
    for card in cards:
        model_id = str(card["id"])
        if reject_retired and card.get("lifecycle") == "retired":
            continue
        source = alias_sources.get(model_id, model_id)
        caps = card["capabilities"]
        if model_id != source:
            # Aliases are routing shortcuts and never reach the specialized routes.
            base = supported_endpoints_for(source, caps, settings, chat=source in chat_ids)
            endpoints = [e for e in base if e in _CHAT_ENDPOINTS]
        else:
            endpoints = supported_endpoints_for(
                model_id, caps, settings, chat=model_id in chat_ids
            )
        if endpoints:
            card["supported_endpoints"] = endpoints
    return cards


def _anthropic_display_name(model_id: str) -> str:
    """Human-readable label for Anthropic-shaped model cards (#454)."""
    if model_id == "daari":
        return "Daari"
    # llama3.2:3b → Llama3.2 3b; keep tags readable without over-formatting.
    spaced = model_id.replace(":", " ").replace("/", " ").replace("-", " ").replace("_", " ")
    return " ".join(part for part in spaced.split() if part) or model_id


# Explicit Anthropic Models API `line` values (#1451). Unknown / local ids → null.
# Do not parse free-form id tokens — only this map (plus dated/vendor aliases).
_ANTHROPIC_MODEL_LINES: dict[str, str] = {
    "claude-sonnet-5-6": "sonnet",
    "claude-sonnet-5-5": "sonnet",
    "claude-sonnet-5": "sonnet",
    "claude-3-5-sonnet": "sonnet",
    "claude-opus-5": "opus",
    "claude-opus-5-5": "opus",
    "claude-opus-5-6": "opus",
    "claude-3-opus": "opus",
    "claude-haiku-4-5": "haiku",
    "claude-haiku-5-5": "haiku",
    "claude-3-5-haiku": "haiku",
    "claude-fable-5-1": "fable",
    "claude-fable-5-2": "fable",
    "claude-mythos-5-1": "mythos",
    "claude-mythos-5-2": "mythos",
}

# Anthropic Fable/Mythos require 30-day retention; not available under ZDR
# unless expressly authorized (#2284).
_RETENTION_REQUIRED_MODELS: tuple[str, ...] = (
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-1",
    "claude-mythos-5-2",
)


def is_retention_required_model(model_id: str) -> bool:
    """True when Anthropic documents a 30-day retention floor for ``model_id``."""
    from daari.pricing import matching_model_key

    return matching_model_key(model_id, _RETENTION_REQUIRED_MODELS) is not None


def anthropic_model_line(model_id: str) -> str | None:
    """Return Anthropic `line` for a known Claude family id, else None."""
    from daari.pricing import matching_model_key

    key = matching_model_key(model_id, _ANTHROPIC_MODEL_LINES)
    if key is None:
        return None
    return _ANTHROPIC_MODEL_LINES[key]


# Models that reject ``thinking: {type: "disabled"}`` with HTTP 400.
# Opus/Sonnet 5.6 thinking is always on (#2739, #2788).
_THINKING_DISABLED_UNSUPPORTED: frozenset[str] = frozenset(
    {"claude-sonnet-5-6", "claude-opus-5-6"}
)


def anthropic_thinking_disabled_supported(model_id: str) -> bool:
    """Whether ``thinking: {type: \"disabled\"}`` is accepted (#1481).

    Anthropic semantics: ``supported: true`` when the model accepts disabled
    (including models that do not support thinking at all); ``false`` only when
    the API rejects ``\"disabled\"`` with 400.
    """
    if not _THINKING_DISABLED_UNSUPPORTED:
        return True
    from daari.pricing import matching_model_key

    return matching_model_key(model_id, {k: True for k in _THINKING_DISABLED_UNSUPPORTED}) is None


# Anthropic documents ``thinking.type: between_tools`` only for Claude Sonnet 5.5.
_THINKING_BETWEEN_TOOLS_SUPPORTED: frozenset[str] = frozenset({"claude-sonnet-5-5"})


def anthropic_thinking_between_tools_supported(model_id: str) -> bool:
    """Whether ``thinking: {type: \"between_tools\"}`` is accepted (#1828).

    ``supported: true`` only for models Anthropic documents (Sonnet 5.5);
    ``false`` when a request that sends it gets a 400 from that model.
    """
    from daari.pricing import matching_model_key

    return (
        matching_model_key(model_id, {k: True for k in _THINKING_BETWEEN_TOOLS_SUPPORTED})
        is not None
    )


def _anthropic_claude_5x(model_id: str) -> bool:
    """True for catalog Claude 5.x ids (server_tools hosts); not Claude 3/4 or locals."""
    from daari.pricing import matching_model_key

    key = matching_model_key(model_id, _ANTHROPIC_MODEL_LINES)
    if key is None:
        return False
    if key.startswith("claude-3") or key.startswith("claude-haiku-4"):
        return False
    return True


def anthropic_server_tools(model_id: str) -> dict[str, Any]:
    """Anthropic ``capabilities.server_tools`` (#1507)."""
    supported = _anthropic_claude_5x(model_id)
    return {
        "supported": supported,
        "web_search": {"supported": supported},
        "code_execution": {"supported": supported},
    }


def _lifecycle_date_only(value: Any) -> str | None:
    """Normalize retires_at / deprecated_at to ``YYYY-MM-DD`` for ``shutdown_date``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    return text[:10] if len(text) >= 10 else text


def _retirement_passed(retires_at: Any, *, today: Any = None) -> bool:
    """True when ``retires_at`` is on or before UTC today (#1653)."""
    from datetime import date, datetime, timezone

    day = _lifecycle_date_only(retires_at)
    if not day:
        return False
    try:
        retire_day = date.fromisoformat(day)
    except ValueError:
        return False
    if today is None:
        today = datetime.now(timezone.utc).date()
    elif isinstance(today, datetime):
        today = today.date()
    return retire_day <= today


def _lifecycle_as_of(settings: Any) -> Any:
    """Operator ``models.lifecycle_as_of`` clock as a date, or None for host UTC (#2439)."""
    from datetime import date

    models = getattr(settings, "models", None) if settings is not None else None
    raw = getattr(models, "lifecycle_as_of", None) if models is not None else None
    day = _lifecycle_date_only(raw)
    if not day:
        return None
    try:
        return date.fromisoformat(day)
    except ValueError:
        return None


_LIFECYCLE_SNAPSHOT_SUFFIX = re.compile(r"^-(\d{4}-\d{2}-\d{2}|\d{8})$")


def matching_lifecycle_key(model_id: str, keys: object) -> str | None:
    """Longest lifecycle key that describes ``model_id``.

    Pricing's ``matching_model_key`` treats any prefix as a match, so chat
    keys swallow speech ids (``gpt-4o-mini`` vs ``gpt-4o-mini-tts``). Lifecycle
    lookup keeps exact ids and dated snapshots only (#2852).
    """
    from daari.pricing import _model_id_candidates

    key_list = list(keys)
    if not model_id or not key_list:
        return None
    matches: list[str] = []
    for candidate in _model_id_candidates(model_id):
        for key in key_list:
            if candidate == key:
                matches.append(key)
                continue
            if candidate.startswith(key) and _LIFECYCLE_SNAPSHOT_SUFFIX.match(
                candidate[len(key) :]
            ):
                matches.append(key)
    if not matches:
        return None
    return max(matches, key=len)


def anthropic_lifecycle_fields(model_id: str, settings: Any = None) -> dict[str, Any]:
    """Lifecycle stage + optional dates for Anthropic model cards (#1507 / #1653).

    Merges shipped OpenAI retirement defaults under operator ``models.lifecycle``.
    When ``retires_at`` is on or before today (or ``models.lifecycle_as_of``),
    ``deprecated`` promotes to ``retired``. ``migrate_to`` is carried through
    when the row names a successor (#2439).
    """
    from daari.config.settings import merged_model_lifecycle

    overrides: dict[str, Any] = {}
    raw = merged_model_lifecycle(settings)
    key = matching_lifecycle_key(model_id, raw) if raw else None
    if key is not None and isinstance(raw.get(key), dict):
        overrides = raw[key]
    stage = str(overrides.get("lifecycle") or "active").strip().lower() or "active"
    if stage not in ("active", "deprecated", "retired"):
        stage = "active"
    deprecated_at = overrides.get("deprecated_at")
    retires_at = overrides.get("retires_at")
    if stage == "deprecated" and _retirement_passed(retires_at, today=_lifecycle_as_of(settings)):
        stage = "retired"
    fields: dict[str, Any] = {
        "lifecycle": stage,
        "deprecated_at": deprecated_at if deprecated_at else None,
        "retires_at": retires_at if retires_at else None,
    }
    migrate_to = str(overrides.get("migrate_to") or "").strip()
    if migrate_to:
        fields["migrate_to"] = migrate_to
    successor = str(overrides.get("successor_model") or migrate_to or "").strip()
    if successor:
        fields["successor_model"] = successor
    source = str(overrides.get("deprecation_source") or "").strip()
    if source:
        fields["deprecation_source"] = source
    return fields


def openai_lifecycle_fields(model_id: str, settings: Any = None) -> dict[str, Any]:
    """OpenAI-shaped lifecycle fields including ``shutdown_date`` (#1653)."""
    fields = anthropic_lifecycle_fields(model_id, settings)
    fields["shutdown_date"] = _lifecycle_date_only(fields.get("retires_at"))
    return fields


def anthropic_speed_capability(
    model_id: str,
    *,
    pricing: Any = None,
    fallback_per_1k: float = 0.002,
) -> dict[str, Any] | None:
    """``capabilities.speed`` for fast-mode ids, including the 2× list rate (#1740)."""
    from daari.pricing import (
        anthropic_fast_mode_spec,
        anthropic_speed_factor,
        resolve_price,
    )

    spec = anthropic_fast_mode_spec(model_id)
    if spec is None:
        return None
    if pricing is None:
        from daari.config.settings import PricingSettings

        pricing = PricingSettings()
    price = resolve_price(model_id, pricing, fallback_per_1k=fallback_per_1k)
    factor = anthropic_speed_factor("fast")
    return {
        "fast": {
            **spec,
            "input_per_1m": price.input_per_1m * factor,
            "output_per_1m": price.output_per_1m * factor,
        }
    }


def openai_flex_capability(
    model_id: str,
    *,
    pricing: Any = None,
    settings: Any = None,
) -> dict[str, Any] | None:
    """``service_tier.flex`` when the id is not flex-capable; else None.

    Capable models omit the key so existing cards stay unchanged.
    """
    from daari.pricing import model_supports_flex

    if model_supports_flex(model_id, pricing=pricing, settings=settings):
        return None
    return {"flex": {"supported": False}}


def openai_ultrafast_capability(
    model_id: str,
    *,
    pricing: Any = None,
    settings: Any = None,
    fallback_per_1k: float = 0.002,
) -> dict[str, Any] | None:
    """``service_tier.ultrafast`` for published Ultrafast ids (#2375)."""
    from daari.pricing import resolve_price, service_tier_factor, ultrafast_mode_spec

    spec = ultrafast_mode_spec(model_id)
    if spec is None:
        return None
    if pricing is None:
        pricing = getattr(settings, "pricing", None) if settings is not None else None
    if pricing is None:
        from daari.config.settings import PricingSettings

        pricing = PricingSettings()
    price = resolve_price(model_id, pricing, fallback_per_1k=fallback_per_1k)
    factor = service_tier_factor("ultrafast", model_id, settings=settings)
    return {
        "ultrafast": {
            **spec,
            "factor": factor,
            "input_per_1m": price.input_per_1m * factor,
            "output_per_1m": price.output_per_1m * factor,
        }
    }


def anthropic_capabilities(model_id: str, settings: Any = None) -> dict[str, Any]:
    """Anthropic Models API ``capabilities`` object (#1481 / #1507 / #1740 / #1828)."""
    thinking_types: dict[str, Any] = {
        "disabled": {
            "supported": anthropic_thinking_disabled_supported(model_id),
        },
        "between_tools": {
            "supported": anthropic_thinking_between_tools_supported(model_id),
        },
    }
    caps: dict[str, Any] = {
        "thinking": {"types": thinking_types},
        "server_tools": anthropic_server_tools(model_id),
        # Async tools (tool_result status: running + wait) on Messages (#2767).
        "async_tools": {"supported": _anthropic_claude_5x(model_id)},
    }
    # Haiku 5.5: adaptive thinking on by default at medium effort (#1520).
    from daari.pricing import matching_model_key

    if matching_model_key(model_id, ("claude-haiku-5-5",)) is not None:
        thinking_types["adaptive"] = {"supported": True, "default": True}
        caps["thinking"]["default_effort"] = "medium"
    if matching_model_key(model_id, ("claude-sonnet-5-6",)) is not None:
        thinking_types["adaptive"] = {"supported": True, "default": True}
        caps["thinking"]["default_effort"] = "medium"
    if is_retention_required_model(model_id):
        caps["retention"] = {
            "required": True,
            "zero_data_retention": False,
            "min_days": 30,
        }
    elif matching_model_key(model_id, ("claude-opus-5-6",)) is not None:
        # Default 30-day retention; ZDR-eligible orgs are not hard-blocked (#2739).
        caps["retention"] = {
            "required": False,
            "zero_data_retention": True,
            "default_days": 30,
        }
    speed = anthropic_speed_capability(
        model_id,
        pricing=getattr(settings, "pricing", None) if settings is not None else None,
    )
    if speed is not None:
        caps["speed"] = speed
    return caps


def anthropic_model_limits(model_id: str) -> dict[str, int]:
    """Published context / max-output limits for Anthropic model cards (#1520)."""
    from daari.pricing import matching_model_key

    if matching_model_key(model_id, ("claude-haiku-5-5",)) is not None:
        return {"context_window": 1_000_000, "max_output_tokens": 128_000}
    return {}


def anthropic_model_cards(settings: Any) -> list[dict[str, Any]]:
    """Anthropic-native `/v1/models` rows from the same catalog as OpenAI (#454)."""
    from datetime import datetime, timezone

    cards: list[dict[str, Any]] = []
    for card in openai_model_cards(settings):
        created = int(card.get("created") or 0)
        created_at = datetime.fromtimestamp(created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        model_id = str(card["id"])
        caps = anthropic_capabilities(model_id, settings)
        # Carry OpenAI/Ollama `decision` tag into Anthropic capabilities (#1658).
        openai_caps = card.get("capabilities") or []
        if "decision" in openai_caps:
            caps = {**caps, "decision": {"supported": True}}
        row: dict[str, Any] = {
            "id": model_id,
            "type": "model",
            "display_name": _anthropic_display_name(model_id),
            "created_at": created_at,
            "line": anthropic_model_line(model_id),
            "capabilities": caps,
            **anthropic_lifecycle_fields(model_id, settings),
        }
        row.update(anthropic_model_limits(model_id))
        if card.get("hosted_on"):
            row["hosted_on"] = card["hosted_on"]
        if card.get("supported_endpoints"):
            row["supported_endpoints"] = list(card["supported_endpoints"])
        openai_caps_set = set(openai_caps)
        if "speech" in openai_caps_set or "streaming_tts" in openai_caps_set:
            speech_caps: dict[str, Any] = {"supported": True}
            if "voices" in card:
                speech_caps["voices"] = card["voices"]
            if "accepted_parameters" in card:
                speech_caps["accepted_parameters"] = card["accepted_parameters"]
            if "response_formats" in card:
                speech_caps["response_formats"] = card["response_formats"]
            if "languages" in card:
                speech_caps["languages"] = card["languages"]
            caps = {**caps, "speech": speech_caps}
            row["capabilities"] = caps
            if "modalities" in card:
                row["modalities"] = card["modalities"]
        for modality in _MODALITY_DISCOVERY:
            if modality in openai_caps_set:
                metadata = _modality_metadata(modality)
                caps = {**caps, modality: {"supported": True, **metadata}}
                row["capabilities"] = caps
                row["modalities"] = metadata["modalities"]
        cards.append(row)
    return cards


def _parse_modality_filter(modality: Any) -> frozenset[str] | None:
    """Parse modality query (repeatable / comma). ``None`` / empty → no filter."""
    if modality is None:
        return None
    parts: list[str] = []
    if isinstance(modality, str):
        parts = [p.strip() for p in modality.split(",")]
    elif isinstance(modality, (list, tuple, set, frozenset)):
        for item in modality:
            parts.extend(str(item).split(","))
    else:
        return None
    aliases = {"speech": "tts"}
    tags = {aliases.get(p.strip().lower(), p.strip().lower()) for p in parts if p and p.strip()}
    return frozenset(tags) if tags else None


def _card_matches_modality(card: dict[str, Any], allowed: frozenset[str] | None) -> bool:
    if not allowed:
        return True
    caps = {str(c).lower() for c in (card.get("capabilities") or [])}
    nested = card.get("capabilities")
    if isinstance(nested, dict):
        caps.update(str(k).lower() for k in nested)
        speech = nested.get("speech")
        if isinstance(speech, dict) and speech.get("supported"):
            caps.add("speech")
    tags = set(caps)
    if "speech" in caps or "streaming_tts" in caps:
        tags.update({"tts", "speech"})
    if "embed" in caps:
        tags.add("embed")
    return bool(allowed & tags)


def _parse_lifecycle_filter(lifecycle: Any) -> frozenset[str]:
    """Parse lifecycle query (repeatable / comma). Default: active+deprecated."""
    if lifecycle is None:
        return frozenset({"active", "deprecated"})
    parts: list[str] = []
    if isinstance(lifecycle, str):
        parts = [p.strip() for p in lifecycle.split(",")]
    elif isinstance(lifecycle, (list, tuple, set, frozenset)):
        for item in lifecycle:
            parts.extend(str(item).split(","))
    else:
        return frozenset({"active", "deprecated"})
    stages = {p.strip().lower() for p in parts if p and p.strip()}
    stages &= {"active", "deprecated", "retired"}
    return frozenset(stages) if stages else frozenset({"active", "deprecated"})


def _filter_cards_by_allowlist(
    cards: list[dict[str, Any]],
    *,
    key_patterns: list[str] | tuple[str, ...] | None,
    team_patterns: list[str] | tuple[str, ...] | None,
) -> list[dict[str, Any]]:
    """Drop cards outside the VK allowlist. Unset patterns → no filter (#1555)."""
    if key_patterns is None and team_patterns is None:
        return cards
    from daari.auth.model_access import model_permitted

    return [
        card
        for card in cards
        if model_permitted(
            str(card.get("id") or ""),
            key_patterns=key_patterns,
            team_patterns=team_patterns,
        )
    ]


def anthropic_models_payload(
    settings: Any,
    *,
    lifecycle: Any = None,
    modality: Any = None,
    key_patterns: list[str] | tuple[str, ...] | None = None,
    team_patterns: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Full Anthropic list-models response body (#454 / #1507 / #1555)."""
    allowed = _parse_lifecycle_filter(lifecycle)
    modalities = _parse_modality_filter(modality)
    data = [
        card
        for card in anthropic_model_cards(settings)
        if str(card.get("lifecycle") or "active") in allowed
        and _card_matches_modality(card, modalities)
    ]
    data = _filter_cards_by_allowlist(data, key_patterns=key_patterns, team_patterns=team_patterns)
    return {
        "data": data,
        "has_more": False,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
    }


def openai_models_payload(
    settings: Any,
    *,
    lifecycle: Any = None,
    modality: Any = None,
    key_patterns: list[str] | tuple[str, ...] | None = None,
    team_patterns: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """OpenAI list-models body with lifecycle + VK allowlist (#1521 / #1555)."""
    allowed = _parse_lifecycle_filter(lifecycle)
    modalities = _parse_modality_filter(modality)
    data = [
        card
        for card in openai_model_cards(settings)
        if str(card.get("lifecycle") or "active") in allowed
        and _card_matches_modality(card, modalities)
    ]
    data = _filter_cards_by_allowlist(data, key_patterns=key_patterns, team_patterns=team_patterns)
    return {"object": "list", "data": data}


def modality_models_payload(
    settings: Any,
    modality: str,
    *,
    lifecycle: Any = None,
    key_patterns: list[str] | tuple[str, ...] | None = None,
    team_patterns: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Transcription or rerank discovery body, filtered like ``/v1/models`` (#2780)."""
    payload = openai_models_payload(
        settings,
        lifecycle=lifecycle,
        modality=modality,
        key_patterns=key_patterns,
        team_patterns=team_patterns,
    )
    via = {model_id: where for model_id, _, where in modality_targets(settings, modality)}
    data = [
        {**card, "modality": modality, "via": via[card["id"]], **_modality_metadata(modality)}
        for card in payload["data"]
        if card["id"] in via
    ]
    return {"object": "list", "data": data}


def _context_windows(settings: Any) -> dict[str, int]:
    raw = getattr(getattr(settings, "routing", None), "context_windows", None) or {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        try:
            length = int(value)
        except (TypeError, ValueError):
            continue
        if length > 0:
            out[str(key).upper()] = length
    return out


def catalog_from_settings(settings: Any) -> CapabilityCatalog:
    raw = getattr(settings.models, "capabilities", None) or {}
    models: dict[str, frozenset[str]] = {}
    for name, caps in raw.items():
        if isinstance(caps, (list, tuple, set, frozenset)):
            models[str(name)] = frozenset(str(c) for c in caps)
    # Sensible defaults for the stock Ollama stack when config is empty.
    # Prefer shipped local/frontier tags (e.g. lfm3-omni → vision+audio) (#2037).
    if not models:
        tier_defaults = (
            (settings.models.l3, frozenset({"tools"})),
            (settings.models.l4, frozenset({"tools", "json", "long_context"})),
            (settings.models.l5, frozenset({"tools", "json", "vision", "long_context"})),
        )
        models = {}
        for model_id, fallback in tier_defaults:
            if not model_id:
                continue
            known = known_model_capabilities(model_id)
            models[str(model_id)] = known if known else fallback
    return CapabilityCatalog(models=models)


def ollama_facade_capabilities(model: str, catalog: CapabilityCatalog) -> list[str]:
    """Ollama-shaped capability list for `/api/tags` and `/api/show` (#547).

    Always includes ``completion``. Adds ``tools`` / ``vision`` from the
    catalog and ``thinking`` when the model is known to accept Ollama ``think``.
    """
    from daari.gateway.sampling import model_supports_thinking

    caps: list[str] = ["completion"]
    declared = catalog.for_model(model)
    if "tools" in declared:
        caps.append("tools")
    if "vision" in declared:
        caps.append("vision")
    if "audio" in declared:
        caps.append("audio")
    if model_supports_thinking(model):
        caps.append("thinking")
    return caps


def ollama_facade_capabilities_for_name(name: str, settings: Any) -> list[str]:
    """Capabilities for a facade model name, including virtual ``daari``."""
    from daari.gateway.decisions import is_local_decisions_model

    catalog = catalog_from_settings(settings)
    if name == "daari":
        union: set[str] = set()
        for model_id in (settings.models.l3, settings.models.l4, settings.models.l5):
            if model_id:
                union.update(ollama_facade_capabilities(model_id, catalog))
        # completion is always present; keep a stable order.
        ordered = ["completion"]
        for cap in ("tools", "vision", "audio", "thinking"):
            if cap in union:
                ordered.append(cap)
        return ordered
    if is_local_decisions_model(name, settings=settings):
        return ["completion", "decision"]
    return ollama_facade_capabilities(name, catalog)


def _context_length_for_model_id(model_id: str, settings: Any) -> int | None:
    """Known context window for a concrete model id; None when unknown (#2104)."""
    if not model_id:
        return None
    windows = _context_windows(settings)
    models = getattr(settings, "models", None)
    for tier, attr in (("L3", "l3"), ("L4", "l4"), ("L5", "l5")):
        if model_id == getattr(models, attr, None) and tier in windows:
            return int(windows[tier])
    # Catalog / Anthropic published limits (never invent).
    limits = anthropic_model_limits(model_id)
    ctx = limits.get("context_window")
    if ctx is not None and int(ctx) > 0:
        return int(ctx)
    return None


def ollama_facade_limits_for_name(name: str, settings: Any) -> dict[str, int]:
    """Context / max-output limits for Ollama ``/api/show`` model_info (#2104).

    Resolves ``routing.virtual_models`` to the first candidate with a known
    window. Omits keys when unknown — never fabricates a number. Max output is
    only set when the catalog publishes one (e.g. Anthropic model cards).
    """
    targets: list[str] = [name]
    virtual = getattr(getattr(settings, "routing", None), "virtual_models", None) or {}
    if name in virtual:
        targets = [str(t) for t in virtual[name] if t] or [name]
    elif name == "daari":
        windows = _context_windows(settings)
        out: dict[str, int] = {}
        if windows:
            out["context_length"] = max(windows.values())
        return out

    context_length: int | None = None
    max_output: int | None = None
    for model_id in targets:
        if context_length is None:
            context_length = _context_length_for_model_id(model_id, settings)
        if max_output is None:
            limits = anthropic_model_limits(model_id)
            raw = limits.get("max_output_tokens")
            if raw is not None and int(raw) > 0:
                max_output = int(raw)
        if context_length is not None and max_output is not None:
            break
    out = {}
    if context_length is not None and context_length > 0:
        out["context_length"] = context_length
    if max_output is not None and max_output > 0:
        out["max_output_tokens"] = max_output
    return out


def suggest_models_for_vram(total_ram_gb: float) -> dict[str, str]:
    """VRAM/RAM-aware stack advisor for `daari doctor --suggest-models`."""
    if total_ram_gb >= 64:
        return {
            "l3": "llama3.2:3b",
            "l4": "llama3.1:8b",
            "l5": "llama3.1:70b",
            "note": "64GB+: full L3/L4/L5 stack fits comfortably.",
        }
    if total_ram_gb >= 32:
        return {
            "l3": "llama3.2:3b",
            "l4": "llama3.1:8b",
            "l5": "qwen2.5:14b",
            "note": "32GB: prefer a 14B L5 over 70B.",
        }
    if total_ram_gb >= 16:
        return {
            "l3": "llama3.2:3b",
            "l4": "llama3.2:3b",
            "l5": "llama3.1:8b",
            "note": "16GB: collapse L3/L4 onto 3B; L5 at 8B.",
        }
    return {
        "l3": "llama3.2:1b",
        "l4": "llama3.2:3b",
        "l5": "llama3.2:3b",
        "note": "<16GB: stay on tiny models; skip L5 upgrades.",
    }


def detect_system_ram_gb() -> float | None:
    """Best-effort total RAM in GiB (macOS/Linux)."""
    try:
        import os

        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return round((pages * page_size) / (1024**3), 1)
    except (ValueError, OSError, AttributeError):
        pass
    try:
        import subprocess

        out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip()
        return round(int(out) / (1024**3), 1)
    except Exception:
        return None
