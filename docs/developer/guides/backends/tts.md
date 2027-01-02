# Local text-to-speech

**Outcome:** `POST /v1/audio/speech` stays on the machine. Point daari at **Ollama 0.40.9+ Phonon**, **Ollama 0.40.12+ `lfm3-audio`** / **`lfm3-omni`** (18-language ASR/TTS beside Phonon; omni TTS on Linux/Windows/macOS from Ollama 0.40.13), **llama.cpp v1.0.0+ `llama-server`** (drama-3 via `/v1/audio/speech`), Kokoro, openedai-speech, or any OpenAI-compatible TTS server.

## Config

`tts.base_url` is an OpenAI-compatible API root (it includes `/v1`), the same shape as `asr.base_url`. Point it at a local speech stack that already serves `POST /v1/audio/speech`. No TTS package is installed with daari.

```yaml
tts:
  base_url: http://127.0.0.1:11434/v1   # Ollama Phonon (0.40.9+); or Kokoro/openedai-speech
  model: ""    # optional; when set, replaces the client model
  voice: ""    # optional default when the request omits voice
  max_input_chars: 4096   # OpenAI-shaped cap; oversize input → 400 before guardrails/TTS
```

**Ollama Phonon (local-first):** as of Ollama **0.40.9**, the same daemon that serves chat tiers exposes streaming `POST /v1/audio/speech`. Ollama **0.40.11+** adds Phonon's Gradium **voice catalog** (`ollama show phonon` / `/api/show` `voices`) and **language tags**. Set `tts.base_url` to `{ollama.base_url}/v1` (for example `http://127.0.0.1:11434/v1`) and preferably `tts.model: phonon`. daari does not auto-wire this — `daari doctor` tips when TTS is empty and Ollama reports a speech-capable version; when Phonon is already configured it also tips if Ollama is older than **0.40.11** (catalog / language tags) or if `tts.model` is a 40M tag (license).

**Ollama `lfm3-audio` / `lfm3-omni` (beside Phonon):** Ollama **0.40.12+** can list Liquid AI `lfm3-audio` for speech recognition, translation, and TTS in 18 languages; Ollama **0.40.13+** also serves TTS via `lfm3-omni` on Linux/Windows/macOS (LFM Open License — not Phonon's CC BY-NC 40M cliff). Point the same `tts.base_url` at `{ollama.base_url}/v1` and set `tts.model` to `lfm3-audio` or `lfm3-omni`, or run `daari setup models --lfm3-audio` / `--lfm3-omni`. Doctor tips when `/api/tags` lists either tag while TTS is empty, and notes the backend honestly when configured (no false Phonon license / Gradium voice-catalog tips).

**llama.cpp `llama-server` (drama-3):** [llama.cpp v1.0.0+](../configuration/llamacpp-local-tier.md) exposes OpenAI-compatible `POST /v1/audio/speech`. Point `tts.base_url` at `{llama-server}/v1` (for example `http://127.0.0.1:8080/v1`) and set `tts.model: drama-3`. `response_format` is forwarded unchanged to the server (use formats the build advertises — commonly `wav` / `pcm` / `mp3`). This is the same `tts.base_url` proxy path as Phonon/Kokoro; no special case in the gateway.

**Pull recipe:**

```bash
ollama pull phonon                 # 31M English default — Apache-2.0
# Language / multilingual 40M checkpoints (Ollama 0.40.11+) — CC BY-NC 4.0:
ollama pull phonon:40m-fr
ollama pull phonon:40m-de
ollama pull phonon:40m-es
ollama pull phonon:40m-pt
ollama pull phonon:40m-multilingual
```

Then set `tts.model` to the pulled tag (for example `phonon:40m-fr`). The default `phonon` 31M weights stay **Apache-2.0**; the `phonon:40m-*` / `phonon:40m-multilingual` family is **CC BY-NC 4.0** (noncommercial) — procurement and doctor will surface that cliff.

**Discover speech models:** `GET /v1/models?modality=tts` (repeatable / comma, `speech` aliases `tts`) lists speech-capable cards only. Unfiltered `GET /v1/models` is unchanged. Cards carry the `speech` capability plus, where known, `voices` and `accepted_parameters` (`model`, `input`, `voice`, `response_format`) from the local catalog. When the catalog documents them, speech cards also carry a `languages` list of lowercase BCP-47 codes (for example `["en"]` on default Phonon, `["fr"]` on `phonon:40m-fr`). The same list is mirrored on Anthropic `capabilities.speech.languages`. Unknown backends omit the field rather than guessing. When `tts.base_url` is set, the configured local id (for example `phonon`) is included. Key and team allowlists still apply to the filtered listing.

**List voices:** `GET /v1/audio/voices` returns an OpenAI-shaped `{object, data:[{id,…}]}` catalog when `tts.base_url` is set. For Phonon, daari merges the upstream catalog with common OpenAI voice aliases (`alloy`, `echo`, …). On `POST /v1/audio/speech`, those OpenAI names map onto Phonon entries (for example `alloy` → `Zoey`); unknown voices return **400** with the available list. Streaming relay for chunked Phonon audio is unchanged. The local web console (`daari web-ui serve`) fetches the same catalog and lists `data[].id` (and `owned_by`); HTTP **501** or an empty catalog is a quiet empty state, not an error toast.

**Phonon `response_format`:** Ollama Phonon accepts **`wav`** (default) and **`pcm`** only. Stock OpenAI clients often send `mp3`. When the TTS target is Phonon, daari coerces unsupported formats (including the gateway default `mp3`) to `wav`, and keeps `pcm` when the client asks for it. Non-Phonon OpenAI-compatible TTS backends keep the requested format unchanged.

Leave `base_url` empty and the route returns **501**. `daari doctor` stays quiet when Ollama is unreachable or older than 0.40.9. It warns when `tts.base_url` is set but `GET {base}/models` is unreachable.

**OpenAI Speech shutdown (2027-01-06):** OpenAI retires `tts-1`, `tts-1-hd`, and `gpt-4o-mini-tts` (plus dated `gpt-4o-mini-tts-*` snapshots) on **2027-01-06**. The documented replacement cannot run on `POST /v1/audio/speech`. When `tts.base_url` is a frontier hop (`api.openai.com` or OpenRouter) and `models.reject_retired` is true (default), those ids return **410** `model_retired` on and after the shutdown date. A **local** `tts.base_url` (Phonon, Kokoro, llama.cpp, openedai-speech) still serves the same OpenAI-compat ids, so clients can keep posting `"model":"tts-1"` at the on-box door. `daari doctor` `model_lifecycle` flags `tts.model` when that id is deprecated or retired.

Helm fleets can set `tts.baseUrl`. Optional chart values `tts.model` / `tts.voice` mount `DAARI_TTS__MODEL` / `DAARI_TTS__VOICE` so the pod always presents the on-box id (see [Capacity and Helm](../operations/capacity-helm.md)).

## Request

OpenAI JSON body: `model` (required unless `tts.model` is set), `input` (non-empty text, at most `tts.max_input_chars`, default **4096**), optional `voice` (falls back to `tts.voice`, then `alloy`), and `response_format` (for example `mp3`; Phonon targets are coerced to `wav` / `pcm` as above). Longer `input` returns **400** `invalid_request_error` naming the limit before guardrails or upstream. The JSON body itself is bounded by `server.max_body_bytes` (speech is carved out of the 100 MB `/v1/audio/` upload floor used by transcriptions). The response is raw audio bytes with a matching `Content-Type`. When the upstream uses chunked transfer (Ollama Phonon), daari **streams** those bytes to the client as they arrive; backends that send a fixed `Content-Length` stay fully buffered.

Auth, virtual-key request budgets, rate limits, model allowlists, and `X-Daari-Deadline-Ms` apply the same way as other gated routes. A key or team model allowlist is checked against the resolved model before any upstream call. Leave `base_url` empty and the route returns **501** without calling a cloud TTS API.

## Voice cloning (`input_references`)

`POST /v1/audio/speech` accepts an OpenRouter-shaped `input_references` array:

- one to three `input_audio` parts, each with base64 `data` (raw or a `data:audio/...;base64,...` URI) or an `http(s)` `url`, plus an optional following `text` transcript
- at most one `image_url` (JPEG, PNG, or WebP), beside the clips or on its own for image voice design
- an empty array is treated as no reference

Phonon, Kokoro, llama.cpp, and openedai-speech do not clone. When the resolved flags are off, a body that includes references returns **400** `invalid_request_error` naming `supports_voice_cloning`, `supports_multiple_audio_references`, or `supports_image_reference`. The field is refused, not omitted.

Enable cloning only for a backend that accepts references:

```yaml
tts:
  base_url: http://127.0.0.1:8080/v1
  supports_voice_cloning: true
  supports_multiple_audio_references: false
  supports_image_reference: false
  reference_forward: inline   # inline (default) or url
```

`reference_forward: inline` downloads each `http(s)` URL on the gateway and forwards only base64 bytes. The client URL is not sent upstream. Private, loopback, and link-local hosts are refused. `reference_forward: url` forwards the client URL unchanged for a local server that fetches samples itself.

A `tts.base_url` on `openrouter.ai` is the frontier twin: cloning, multiple clips, and image references are advertised automatically, and references are always inlined so the provider never sees the client URL.

`GET /v1/audio/voices` returns those flags on `capabilities`. Speech clone flags are not on `/v1/models` yet; until speech-model discovery lands, the voices payload and the `tts.supports_*` settings are the static capability surface.

Inline data is limited to 20 MiB of base64 and 15 MiB decoded. A download over 15 MiB returns **413**. Transcripts are limited to 10000 characters and URLs to 2048 characters. `server.max_body_bytes` still caps the JSON body.

## Verify

```bash
curl -sS http://127.0.0.1:11435/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"tts-1","input":"hello from daari","voice":"alloy"}' \
  -o /tmp/daari-speech.mp3
```

With `tts.base_url` set, the file is non-empty audio. With nothing configured, the same call returns 501.

## Next

→ [Speech-to-text](asr.md) · [Capacity and Helm](../operations/capacity-helm.md) · [Chargeback](../observability/chargeback.md)
