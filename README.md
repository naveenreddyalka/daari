# daari

> **Local-first execution router** — cache, tools, and local models before frontier APIs.

**Status:** v1.5.0 — [docs site](https://naveenreddyalka.github.io/daari/) · [tracker](docs/TRACKING.md) · [release notes](docs/RELEASE-v1.5.0.md)

Route Cursor, Claude Code, and OpenAI-compatible clients through a local daemon. A repeated question can use a cache, a formatting request can use a tool, and a harder task can escalate to a model when policy allows. [Apache 2.0](LICENSE).

**Research:** [When is another model call worth it?](https://naveenreddyalka.github.io/daari/research/paper/) · [Reproduce the observations](https://naveenreddyalka.github.io/daari/research/evidence/) · [Proposed experiments and PRDs](https://naveenreddyalka.github.io/daari/research/)

In our [local development pilot](https://naveenreddyalka.github.io/daari/research/evidence/#paired-local-pilot), trying a smaller model first with executable checks matched the larger model alone on 11 of 24 verified task-seed cases, but used 41 model calls instead of 24. In a separate [JSON Schema study](https://naveenreddyalka.github.io/daari/research/evidence/#json-schema-development-cohort), both fitted routing rules chose the larger model on all 141 validation examples. Neither study shows a cost advantage. The [gateway benchmarks](https://naveenreddyalka.github.io/daari/developer/resources/benchmarks/) measure routing and latency.

## Quick start

**pip:**

```bash
pip install daari
daari onboard --yes --serve
```

**Docker (bundles Ollama):**

```bash
docker compose up
```

First start pulls the L3 model (~2 GB), then daari listens on `http://127.0.0.1:11435` (readiness: `GET /ready`). Prebuilt image: `ghcr.io/naveenreddyalka/daari`. Package: [pypi.org/project/daari](https://pypi.org/project/daari/).

**Docs** — **[Developer documentation](docs/developer/index.md)** (install, concepts, guides, reference). Contributors: [docs/DEVELOPING.md](docs/DEVELOPING.md). Community: [Discussions](https://github.com/naveenreddyalka/daari/discussions) ([templates](docs/gtm/discussions/)).

**One-click demo** (install, serve, smoke curl, stats):

```bash
./scripts/demo.sh
```

Manual steps:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ollama pull llama3.2:3b
daari serve
```

```bash
curl http://127.0.0.1:11435/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"llama3.2:3b","messages":[{"role":"user","content":"Say hi"}]}'
```

Run the same curl twice — the second response should show `"tier": "L0"` in `daari_meta`.

## Feature snapshot

**Routing & caching**
- Local-first routing chain: `L0` exact cache → `L1` semantic cache (with draft injection) → `CCS`/`L2` rules → `Lt` CLI tools → `L3–L5` local models (Ollama or MLX) → `L6` frontier, with confidence-based escalation
- Opt-in compact-to-fit (`routing.compact_to_fit`): trim droppable turns before L6; successful trims record `tokens_before` / `tokens_after` (stats: `compact_to_fit_tokens_dropped`)
- Cache diagnostics: sampled disagreement with fresh answers, response diversity, input normalization, per-category TTLs
- Prompt profiling, per-category policies, latency budgets, warm-model preference and optional category learning from local examples

**Learning (on-device)**
- Implicit outcome capture + explicit accept/reject feedback → `daari learn stats/recommend`
- Optional per-category threshold tuning, opt-in example capture → `daari learn finetune` (MLX LoRA) → `daari learn deploy`
- Opt-in, review-first anonymized stats export (`daari learn export-stats`) — metadata only, never prompts

**Clients (one-click)**
- Cursor (BYOK via tunnel + API-key auth), Claude Code (full tool passthrough), Claude Desktop (third-party gateway mode), ChatGPT Desktop / JetBrains AI Assistant (Ollama-compatible facade), VS Code, any OpenAI/Anthropic SDK
- Per-project profiles (`.daari.yaml`): tier caps, no-frontier, latency budgets per repo

**Observability & spend**
- Per-request traces (`daari trace`), usage ledger with estimated savings (`daari report`, Markdown export), web dashboard (`daari web-ui serve`)
- Monthly/daily frontier budgets with soft warnings, per-client cost attribution, optional pre-frontier PII scrub

**Platform**
- MCP server at `POST /mcp` (`initialize` / `tools/list` / `tools/call`), Sourcegraph/GHE/GitLab providers, org shared cache + collective learning (tracer), gateway API-key auth, MLX backend for Apple Silicon

## Docs

| Doc | Purpose |
|-----|---------|
| [`docs/developer/`](docs/developer/index.md) | **Start here** — get started, concepts, guides, reference, internals |
| [Docs site](https://naveenreddyalka.github.io/daari/) | Published MkDocs |
| [`docs/DEVELOPING.md`](docs/DEVELOPING.md) | Contributor pickup (clone, pytest, CI) |
| [Discussions](https://github.com/naveenreddyalka/daari/discussions) | Q&A, show-and-tell, announce ([templates](docs/gtm/discussions/)) |
| [Roadmap](docs/prd/ROADMAP-v3.md) | Product direction |
| [Research requirements](docs/prd/research/index.md) | Proposed answer scoring, model selection, cascades, code checks and plan reuse |
| [`docs/TRACKING.md`](docs/TRACKING.md) | Living task tracker (maintainers) |
| [`docs/pitch/DEMO.md`](docs/pitch/DEMO.md) | Demo script |
| [`CONTEXT.md`](CONTEXT.md) | Agent handoff |

## Principles

- **Open source** — Apache 2.0; run it, fork it, sell it
- **Local-first** — on-device by default
- **Cost-minimize** — prefer cheaper capable paths; measure the cost of retries too
- **AI optional** — many tasks use IDE/CLI tools, not models

## License

Daari is licensed under the [Apache License 2.0](LICENSE). Decision: [ADR-0016](docs/adr/0016-apache-2-relicense.md).

## Repo

https://github.com/naveenreddyalka/daari
