# daari vs Ollama

Ollama **runs a model**. daari **chooses a path**. daari uses Ollama as the L3–L5 backend; it does not replace it.

The [working paper](../../research/paper.md) explains when choosing a
cheaper path can help and what it would take to verify the result.

| | Ollama | daari |
|--|--------|-------|
| Job | Serve local GGUF/MLX-class models | Route each request to cache, tools, local, or frontier |
| Cache | None | L0 exact + L1 semantic |
| Non-AI work | Still a model call | Lt — git, lint, IDE tools |
| Clients | Ollama API / some IDE plugins | OpenAI + Anthropic + `daari setup <client>` |
| License | MIT | Apache 2.0 |

**Pick Ollama** if you only need “a model on localhost.”

**Pick daari + Ollama** if you already run Ollama and still watch Cursor send the same prompt to a frontier API.

```
ollama pull llama3.2:3b
pip install daari
daari serve
```

Second identical `curl` should show `"tier": "L0"`. Docs: [quickstart](../get-started/quickstart.md).

## Recommended Ollama floor: 0.40.26 GA

Pin local L3–L5 hosts to **[Ollama 0.40.26](https://github.com/ollama/ollama/releases/tag/v0.40.26)** (GA, 2026-12-24) or newer. 0.40.26 makes Muse Glimmer 1.0/1.5 tool calling more reliable, keeps the MLX prompt cache when a client edits a reply before resending (faster Claude Code), streams long Responses API answers faster, and stops `/v1/chat/completions` from erroring when an earlier tool call has empty arguments.

Prior floor **[0.40.25](https://github.com/ollama/ollama/releases/tag/v0.40.25)** (GA, 2026-12-19) stays history: 0.40.23 added local decision models (Nemotron 3.5 Decision 8B, clef-2, d3.1-nano); 0.40.24 added MolmoWeb2 browser agents and OpenAI-compat tool-calling fixes; 0.40.25 drafts the next mlx block behind a lone verification, imports Mistral 5 NemoChonk, and bumps llama.cpp.

Prior floor **[0.40.19](https://github.com/ollama/ollama/releases/tag/v0.40.19)** (GA, 2026-11-26) stays history: it speeds up Inkling 2 short histories, draft proposals, and conversation snapshots, compacts MLX Engram history buffers to trim memory pressure, and ships a `llama-server` bump. Note: the short-history speedup applies to the **Metal** path on Apple Silicon — other backends (CUDA, ROCm, CPU) are unchanged for that optimization per upstream.

