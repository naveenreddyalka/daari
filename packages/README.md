# packages/

Non-Python daari surfaces live here. Each subfolder is an independent package with its own build tool.

| Package | Language | Phase | Role |
|---------|----------|-------|------|
| `browser-extension/` | TypeScript | C2 | Google search via user browser session |
| `web-ui/` | TypeScript/React | C1+ | Optional localhost stats dashboard |
| `intellij-plugin/` | Kotlin | C2+ | Optional — only if `idea` CLI insufficient |

**Rule:** These packages call the Python daemon over localhost. No routing logic here.

See the [research overview](../docs/research/index.md) for what daemon
metrics can establish and how the proposed routing changes will be evaluated.

See [ADR-0013](../docs/adr/0013-monorepo-structure.md).

Phase A–B: this directory may be empty except this README.
