# FAQ

**Is daari a LiteLLM replacement?**  
No. LiteLLM optimizes multi-provider cloud access. daari optimizes **local-first** execution and measured cache trust. See [Compare](compare.md).

**Why does Cursor need a tunnel?**  
Cursor BYOK is proxied through Cursor cloud, which blocks private IPs. Claude Code / JetBrains / VS Code use localhost directly.

**Where is my data?**  
Caches, ledger, and traces default under `~/.daari/`. Check client tunnels,
configured endpoints, shared stores and background comparisons as well as
frontier calls before assuming a request stayed on the device.

**Has daari been shown to outperform published routers?**

No. The [working paper](../../research/paper.md) reports diagnostic checks,
and the [study protocol](../../research/protocol.md) describes the comparisons
needed to answer that question.

**How do I dry-run product boundaries?**  
`boundaries.mode: warn` — classifies and annotates without refusing.

**How do I contribute?**  
[DEVELOPING.md](../../DEVELOPING.md), [AGENTS.md](https://github.com/naveenreddyalka/daari/blob/main/AGENTS.md), default pytest suite before PRs.
