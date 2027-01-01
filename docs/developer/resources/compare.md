# Compare (short)

For a comparison of research methods rather than product features, see
[prior work](../../research/literature.md) and the [evaluation protocol](../../research/protocol.md).

| | daari | OpenRouter | LiteLLM-style proxy |
|--|-------|------------|---------------------|
| Primary goal | Local $0 + trusted cache | Hosted 400-model marketplace | Many cloud providers, self-host |
| Default inference | On-device | Remote, billed | Remote / Ollama as one backend |
| Agent prompt reread | Exact L0; eligible non-streaming prefix L1 requires matching trailing tool results | Provider prompt-cache, cheaper not free | Optional Redis/Qdrant |
| Same-model provider pick | Honors OpenRouter `provider` on L6 (G2); ZDR fail-closed | Price / latency / throughput + ZDR; Private Endpoints still via OpenRouter API | Fallback between deployments |
| Live provider / hop scoring | Opt-in `routing.virtual_model_selection: performance` (on-box EWMA) or `cost` (blended $/1M, local=0) | Rebuilt default routing (price/TTFT/throughput/errors; `preferred_*` soft knobs) | Fallback between deployments |
| IDE one-click | Cursor/Claude/JB/VS Code | API + playground | DIY |
| Local engine floor | [llama.cpp v1.3.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.3.0) via `kind: openai` (first-stable [v1.0.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.0.0); [guide](../guides/configuration/llamacpp-local-tier.md)) | N/A (hosted) | Optional backend among many |

OpenRouter (Stripe, Aug 2026) is not a clone target. Late Oct 2026 rebuilt
default routing, Private Endpoints, and in-flight CSAM screening (incl. ZDR),
and 16 Nov 2026 Hugging Face Inference Providers routing plus scoped
management keys, are covered on the [OpenRouter compare page](compare-openrouter.md).
Full gap + 90-day plan: [ROADMAP-v3](../../prd/ROADMAP-v3.md).

Buyer pages (when to pick which, licenses named):

- [daari vs LiteLLM](compare-litellm.md) (stable floor **1.116.0**; prior **1.115.1** / **1.115.0** / **1.111.0** / patch **1.111.1** history; LTS **1.108.36**, prior LTS **1.108.35** / **1.108.34** / **1.108.21** history)
- [daari vs Ollama](compare-ollama.md) (recommended floor **0.40.26**; prior **0.40.25** / **0.40.19** history)
- [daari vs OpenRouter](compare-openrouter.md)

Measured head-to-head on this machine:
[vs LiteLLM](benchmark-vs-litellm.md) · [load RPS](benchmark-load.md).

Deep notes: `docs/discovery/04-competitive-landscape.md`.

