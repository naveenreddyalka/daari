# Ollama model recipes

daari ships opt-in `daari setup models` recipes that write tier tags without
pulling weights. Pull later with `ollama pull <tag>`.

**Recommended Ollama floor:** **[0.40.26](https://github.com/ollama/ollama/releases/tag/v0.40.26)** (GA, 2026-12-24) — more reliable Muse Glimmer 1.0/1.5 tool calling, MLX prompt cache kept when a client edits a reply before resending (faster Claude Code), faster Responses API streaming of long responses, and `/v1/chat/completions` no longer errors on an earlier tool call with empty arguments. Prior floor **[0.40.25](https://github.com/ollama/ollama/releases/tag/v0.40.25)** (GA, 2026-12-19) stays history: decision models (0.40.23), MolmoWeb2 + OpenAI-compat tool-calling fixes (0.40.24), mlx draft-block verification and Mistral 5 NemoChonk import (0.40.25). Prior floor **[0.40.19](https://github.com/ollama/ollama/releases/tag/v0.40.19)** (GA, 2026-11-26) stays history: faster Inkling 2 short histories, draft proposals, and conversation snapshots, compact MLX Engram history buffers, and a `llama-server` bump. The Metal short-history path on Apple Silicon is the beneficiary; other backends are unchanged for that optimization per upstream.

## Ripple Preview (L5 agentic coding)

Ollama ≥ 0.40.16 ships [Ripple Preview](https://ollama.com/library/ripple-preview)
(65B dense, agentic coding). Apply with:

```bash
daari setup models --ripple
```

Sets `models.l5=ripple-preview` (high-memory L4 is also fine). Plan ~40 GB+
VRAM/RAM quantized. The preview tag/name may change at GA. Doctor tips when
this recipe is configured but the Ollama server is older than 0.40.16.

Ripple also runs on pinned [llama.cpp v1.2.0+](../developer/guides/configuration/llamacpp-local-tier.md)
`llama-server` as a `kind: openai` L5 slot when you prefer a binary floor over
Ollama's library UX (first-stable history: v1.0.0), and on **vLLM ≥ 0.35.0**
(Ripple-65B Preview with the `ripple` reasoning/tool parsers — see
[vLLM local tier](../developer/guides/configuration/vllm-local-tier.md)).

See also the backends guide: [ollama.md](../developer/guides/backends/ollama.md).
