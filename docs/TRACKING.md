# daari — Task tracking

> Last updated: 2026-09-23 (config TLS/auth rows — [#998](https://github.com/naveenreddyalka/daari/issues/998))
> Update this file when phases/tasks complete.  
> Repo layout and request flow: [ARCHITECTURE.md](ARCHITECTURE.md)

## Legend

- [x] done  [ ] pending  [~] in progress  [-] deferred

## GTM

Launch spine and always-on measure/draft rules: [docs/gtm/PLAN.md](gtm/PLAN.md).
Scoreboard lands in [#229](https://github.com/naveenreddyalka/daari/issues/229). Issues #226–#233.

| Item | Status | Notes |
|------|--------|-------|
| Repo listing (description, topics, homepage, Discussions) | [x] | Set 2026-08-26 via `gh repo edit` |
| Honest public copy (#228) | [x] | #234 |
| Scoreboard (#229) | [x] | #237 |
| Launch drafts (#230) | [x] | #236 |
| Comparison SEO (#231) | [x] | #239 |
| Shipping-note generator (#232) | [x] | #240 |
| Discussions welcome (#233) | [x] | templates in `docs/gtm/discussions/`; welcome is #238 |
| Cloud autodev secret (#226) | [ ] | HITL — cycle is a 6s no-op |
| Dual-license (#227) | [x] | Full Apache 2.0 — [ADR-0016](adr/0016-apache-2-relicense.md) |

### Setup / self-service

| Item | Status | Notes |
|------|--------|-------|
| S1 `daari onboard` (#256) | [x] | pip/brew first-run without a git clone |
| S2 Install CI gate (#257) | [x] | `install` job in `.github/workflows/ci.yml` |
| S3 Default pull L3+embed (#258) | [x] | install.sh + doctor require embed when L1 on |
| S4 Cursor tunnel one-liner (#259) | [x] | `daari setup cursor --tunnel --yes --daemonize` |
| S5 `daari service` (#260) | [x] | user systemd / launchd unit files; no CI start; `restart` added in #323 |
| S6 Windows/WSL (#261) | [x] | install-windows.md + scripts/install.ps1 (WSL only) |
| S7 `onboard --serve` (#268) | [x] | background daemon after first-run |

---

## Phase A — Tracer bullet

| Task | Status | Notes |
|------|--------|-------|
| Scaffold (`pyproject.toml`, Typer CLI) | [x] | `cf50264` |
| Config (`Settings`, `~/.daari/config.yaml`) | [x] | |
| Internal model (`InternalRequest` / `InternalResponse`) | [x] | |
| L0 exact cache | [x] | diskcache |
| ProviderRegistry (cache + Ollama) | [x] | |
| OpenAI gateway (`POST /v1/chat/completions`) | [x] | |
| FastAPI server (`daari serve`) | [x] | port 11435 |
| Ollama executor (L3) | [x] | |
| Router L0 → L3 | [x] | |
| Metrics / `daari stats` | [x] | |
| Agent passthrough (exact L0 on identical tools+history) | [x] | ADR-0004 / G1 #223 |
| `X-Daari-No-Cache` / tier override headers | [x] | |
| Ollama-down → 503 | [x] | |
| Eval file GP-01–GP-10 | [x] | |
| Routing eval pytest | [x] | `6768fb8` |
| Live Ollama integration test (optional) | [x] | skipped without `OLLAMA_HOST` |
| Manual Cursor doc | [x] | [setup/cursor.md](setup/cursor.md) |
| Dev pickup docs | [x] | [DEVELOPING.md](DEVELOPING.md) |
| Streaming SSE | [x] | basic OpenAI-style SSE passthrough for stream=true |

**Exit criteria**

| Criterion | Status | Notes |
|-----------|--------|-------|
| Second identical prompt hits L0 | [x] | |
| `daari stats` shows tier breakdown | [x] | |
| Cursor via tunnel setup | [x] | `scripts/tunnel.sh --setup-cursor` + `daari setup cursor --base-url/--tunnel` |
| GP-01–GP-10 pass MVP criteria | [x] | `tests/test_routing_eval.py` |

**Tests:** see [Testing](#testing) below.

---

## Testing

| Layer | Location | CI | Notes |
|-------|----------|-----|-------|
| **Unit** | `tests/unit/` | ✅ | cache keys, semantic similarity, metrics, settings, internal models, confidence, L6 escalation |
| **Integration (mocked)** | `tests/integration/test_gateway_flow.py`, `tests/integration/test_l1_semantic_cache.py`, `tests/integration/test_l6_escalation.py`, `tests/test_phase_a.py`, `tests/test_routing_eval.py` | ✅ | gateway + router + L0/L1 cache + L6; Ollama mocked |
| **Integration (live Ollama)** | `tests/integration/test_ollama_live.py`, `test_sampling_live.py`, `test_client_path_live.py` | skipped | `@pytest.mark.integration`; run with `OLLAMA_HOST=http://127.0.0.1:11434 pytest -m integration` |
| **Benchmark** | `tests/benchmark/` | skipped | `@pytest.mark.benchmark`; L0 vs L3 latency |
| **Setup / doctor** | `tests/test_setup.py`, `tests/test_doctor.py` | ✅ | dry-run, backup, doctor checks |

**Commands**

```bash
pytest                              # default: unit + mocked integration (no live Ollama)
pytest -m "not integration and not benchmark"   # same as CI
pytest -m integration               # live Ollama only (needs OLLAMA_HOST + model pulled)
pytest -m benchmark                 # optional latency checks
./scripts/demo.sh                   # one-click smoke (serve + curl + stats)
```

**CI:** `.github/workflows/ci.yml` — Python 3.12, `pytest -m "not integration and not benchmark"` on push/PR. No secrets.

**Gaps (planned):** L6 live API integration test (optional, requires frontier key/model); richer streaming metadata.

**Count:** 1221 passed (`pytest -m "not integration and not benchmark"`, 2026-09-01)

---

## Phase A.1 — Install & setup

| Task | Status | Notes |
|------|--------|-------|
| `scripts/install.sh` | [x] | venv + pip + Ollama pull; `13a2345` |
| `daari doctor` | [x] | `daari/setup/doctor.py` |
| `daari setup cursor --dry-run` | [x] | |
| `daari setup cursor` (apply + backup) | [x] | `aaf3f06` |
| `daari setup --undo cursor` | [x] | `daari/setup/backup.py` |
| Interactive `daari setup` wizard | [x] | `daari/setup/wizard.py` — **partial vs spec** (see gaps below) |
| `daari setup models` | [x] | `daari/setup/models.py` |
| JSONC patch helpers | [x] | `daari/setup/jsonc.py` |
| Setup tests | [x] | `tests/test_setup.py` |
| `daari install` (Typer) | [x] | wrapper command to `scripts/install.sh` with `--run-doctor`; pip/brew falls back to onboard |
| `daari onboard` | [x] | #256 — first-run without a git clone |
| L6 frontier executor | [x] | `daari/router/frontier.py` — OpenAI-compat httpx |
| Confidence scoring → L6 | [x] | `daari/router/confidence.py` — binary heuristic per routing-spec |

**Exit criteria**

| Criterion | Status | Notes |
|-----------|--------|-------|
| `./install.sh && daari doctor` passes | [x] | CI `install` job: `RUN_DOCTOR=0 ./scripts/install.sh` + `.venv/bin/daari --help`; doctor required checks stay in `tests/test_doctor.py` |
| `daari setup cursor --dry-run` shows diff | [x] | covered by tests |
| Low-confidence response escalates to L6 | [x] | when `frontier.enabled` + API key present |

**Wizard gaps (A.1 spec vs shipped):** single-choice menu (not multi-select); frontier helper writes hints/templates only (no secret capture by design); IntelliJ/Claude deferred to Phase B per setup-spec.

**Key commits:** `13a2345` (scaffold), `aaf3f06` (apply, undo, wizard, models)

---

## Phase B — Full local-first stack

| Task | Status | Notes |
|------|--------|-------|
| L1 semantic cache | [x] | Ollama embeddings + diskcache; router L0 → L1 → L3 |
| L2 rules engine | [x] | JSON/YAML deterministic transforms before model tiers |
| L2-dev developer commands | [x] | regex rules for git/test/lint + readonly command-context prompts |
| CCS command context store | [x] | disk-backed command output reuse with TTL |
| PolicyEngine B.0 | [x] | allow/block + unknown deny/ask outcomes for Lt execution |
| Lt B.0 CLI tools | [x] | `git status`, `git diff`, `pytest`, `eslint` command dispatch |
| L4 medium model | [x] | second local model tier + L3→L4→L6 escalation path |
| `daari setup openai-compat` | [x] | prints OPENAI_* exports + writes `~/.daari/.env.example` |
| Wizard frontier key helper | [x] | optional profile hint + env template (no config secret storage) |
| `daari context clear` | [x] | clears L0/L1/CCS caches |
| `daari setup all` auto-detect run | [x] | detects registered clients and runs applicable recipes |
| `daari setup intellij` | [x] | minimal IntelliJ helper config + dry-run + undo path |
| `daari setup vscode` | [x] | VS Code dry-run/apply/undo recipe with marker + docs |
| `daari setup claude-code` | [x] | minimal env helper + config pointer recipe with dry-run/apply |
| Lt ask/confirm UX | [x] | `daari_meta.confirmation_prompt` + `X-Daari-Confirm: yes` |
| Lt `--yes` support | [x] | `--yes` in prompt text now confirms unknown-policy commands |
| Doctor L4 pull hint | [x] | optional `model_l4` hint with pull command |
| Install optional L4/L5 pull flags | [x] | `daari install --pull-l4 --pull-l5` + `scripts/install.sh` env knobs |
| Eval expansion GP-11–GP-20 | [x] | prompts + regression assertions updated |

**Exit criteria (Phase B — partial)**

| Criterion | Status | Notes |
|-----------|--------|-------|
| Paraphrased prompt hits L1 | [x] | mocked embedder tests |
| L1 metrics in `daari stats` | [x] | tier counter `L1` |
| L0 → CCS → L1 → L2-dev → L2 → Lt → L3/L4 routing order | [x] | with tool_calls bypass caches retained |
| $0-tier rate ≥30% on eval | [x] | Measured 2026-07-23 on GP-01–GP-20 mocked suite: **55%** $0-tier (L0/L1/CCS/L2/Lt) — see `scripts/measure_phase_b_metrics.py` |
| Routing accuracy ≥90% on 20-prompt eval | [x] | Same run: **100%** of eval assertions green (20/20) |

**Tests:** see [Testing](#testing) below.

---

## Phase C bootstrap — in progress

| Task | Status | Notes |
|------|--------|-------|
| Gateway adapter protocol (`daari/gateway/base.py`) | [x] | OpenAI adapter now implements protocol |
| Anthropic gateway adapter (`/v1/messages`) | [x] | non-stream + SSE event streaming (`stream: true`) |
| MCP gateway ingress | [x] | JSON-RPC 2.0 at `POST /mcp`; `/v1/mcp/query` deprecated alias |
| L5 local tier wiring | [~] | config + routing/escalation support; large model remains optional |
| Sourcegraph/GHE provider depth (C3) | [x] | Sourcegraph GraphQL + GHE repo/issue search with configurable base URLs and token envs |
| GitLab self-hosted provider depth (C3) | [x] | REST project/issue search + `@gitlab` trigger + MCP tool support |
| L2-live URL fetch | [x] | simple fetch trigger (`fetch/read/summarize/get <url>`) + L3 summarization |
| SSE metadata enrichment | [x] | stream chunks now include `daari_meta` tier/provider/model |
| Browser extension MVP | [x] | MV3 popup UI in `packages/browser-extension/` sends prompts to local daemon (`:11435`) |
| Browser extension options + error UX | [x] | API base URL options page + popup guidance when daemon is unreachable |
| Browser extension content script | [x] | #171 — site profiles, intercept + boundary header, transparent fallback, session savings in popup |
| Router integration prefixes | [x] | `@sourcegraph` / `@ghe` now route to integration providers before L3 |
| Per-project profiles | [x] | `~/.daari/profiles/<hash|slug>.yaml` + `DAARI_PROFILE` support |
| Skills loader stub | [x] | `~/.daari/skills/*.md` merged into system prompt prefix |
| Anthropic stream fallback | [x] | stream error now emits SSE error and falls back to non-stream response events |
| Web UI MVP dashboard | [x] | `daari web-ui serve` + static dashboard (`packages/web-ui/`) |
| Web UI auto-refresh + tier chart | [x] | dashboard now includes periodic refresh controls and tier distribution bars |
| Web UI export + theme controls | [x] | export current stats as JSON, dark/light toggle, and org-learning summary line |
| Enterprise scaffold | [x] | `daari/enterprise/` added with minimal `OrgSettings` models |
| Enterprise E1 runtime scaffold | [x] | org cache path resolver + `daari serve --org` + `DAARI_ORG_ID` + doctor org check |
| Enterprise E2 org shared cache service | [x] | `daari org-cache serve` + org cache client + router `L0-org/L1-org` lookup + write-through |
| `context clear` stale-cache warning | [x] | prints restart note when daemon is running to avoid stale in-memory cache handles |
| Hot cache reload endpoint | [x] | `POST /v1/daari/reload-caches` reloads cache handles in running daemon; `daari context clear` invokes it automatically |
| Enterprise periodic profile sync | [x] | startup + interval sync via `org.learning_sync_seconds`, plus force-sync endpoint/CLI |
| Org cache retry/backoff hardening | [x] | retries transient org cache failures with exponential backoff |
| L1 semantic threshold + bench hardening | [x] | default threshold tuned to `0.88`; `scripts/bench.sh` now deterministically checks L0 and L1 |
| Doctor embedding-model check | [x] | `daari doctor` now validates `cache.l1.embedding_model` (`nomic-embed-text`) |
| PyPI publish | [x] | `daari==1.2.0` is on [PyPI](https://pypi.org/project/daari/). Trusted publisher registered 2026-08-13; `python scripts/release_pypi.py publish --target pypi` reran the failed v1.2.0 job and `verify` installed from the index. Homebrew tap already pointed at the same tarball. · [#160](https://github.com/naveenreddyalka/daari/issues/160) |
| Cursor setup smoke script | [x] | `scripts/smoke-cursor-dry-run.sh` for CI/local setup dry-run validation |
| Cursor tunnel setup script | [x] | `scripts/tunnel.sh` starts local daemon + cloudflared and prints `/v1` URL |

---

## Cursor E2E BYOK — POC (2026-06-23)

Manual validation: **Cursor Ask + daari model via cloudflared tunnel → local Ollama**.  
Debug log: `~/.daari/cursor-requests.log` (request shape, tier attempts, `content_chunks`).

### Issues found & fixed (shipped 2026-06-23)

| Issue | Symptom | Fix | Status |
|-------|---------|-----|--------|
| Cursor blocks localhost | `Access to private networks is forbidden` | HTTPS tunnel (`scripts/tunnel.sh`) | [x] |
| Array message content (`[{"type":"text",...}]`) | 422 Unprocessable Entity | `content_to_text()` in gateway | [x] |
| Cursor `input_text` content blocks | Empty stream (~20ms), 0 `content_chunks` | `content_to_text()` handles `input_text`, `output_text`, dict blocks | [x] |
| Cursor sends 18 IDE tools on Ask | Ollama returns `tool_calls`, 0 text chunks | Strip `tools` in `_prepare_internal_request()` + plain-text system hint | [x] |
| `tool_calls` left in message history | Ollama 400, empty stream | `sanitize_messages_for_ollama()` when tools stripped | [x] |
| Stream path missing L4→L3 fallback | L4 404 when `llama3.1:8b` not pulled; empty or slow retry | `stream_openai_chunks()` tier chain + fallback (matches non-stream `route()`) | [x] |
| Stream error JSON malformed | Cursor freeze / parse errors | `json.dumps()` for stream errors; initial `role: assistant` chunk | [x] |
| Missing `/v1/models` | Cursor model picker issues | `GET /v1/models`, `GET /v1/models/{id}` | [x] |
| Gateway request logging | Hard to debug Cursor payloads | `~/.daari/cursor-requests.log` via `log_gateway_event()` | [x] |
| Integration tests for above | — | `tests/integration/test_gateway_flow.py`, `tests/unit/test_gateway_content.py` | [x] |

**Verified E2E:** Cursor `user_agent: Cursor/1.0` → daari → Ollama `llama3.2:3b` (L3 fallback) or `llama3.1:8b` (L4 when pulled); `content_chunks` > 0. Release notes: [RELEASE-v1.1.2-cursor-e2e.md](RELEASE-v1.1.2-cursor-e2e.md).

### Testing summary (2026-06-23)

| Layer | Result |
|-------|--------|
| `pytest` (default, mocked) | **1475 passed** (2026-09-03) |
| Manual Cursor Ask E2E | ✅ math question + follow-up |
| Log verification | ✅ `tools_stripped`, `stream_fallback_ok`, `content_chunks` > 0 |

### Next steps (Cursor / BYOK) — migrated to GitHub issues (2026-07-10)

The open rows below moved to the `auto-dev` backlog worked by the autonomous dev loop ([AUTOMATION.md](AUTOMATION.md)):

| Task | Issue |
|------|-------|
| ~~Commit Cursor compat fixes to `main`~~ | done (commit `1d651c6`) |
| ~~Document `cursor-requests.log` in setup/cursor.md~~ | done |
| Tool hallucination after tools stripped | [#1](https://github.com/naveenreddyalka/daari/issues/1) (P1) |
| Ask vs Agent mode split (ADR-0004) | [#2](https://github.com/naveenreddyalka/daari/issues/2) (P1) |
| Cursor-specific tier policy | [#3](https://github.com/naveenreddyalka/daari/issues/3) (P2) |
| Pull L4 in install by default | [#4](https://github.com/naveenreddyalka/daari/issues/4) (P3) |
| Anthropic stream usage + fallback parity | [#5](https://github.com/naveenreddyalka/daari/issues/5) (P2) |
| Org L1 semantic matching depth | [#6](https://github.com/naveenreddyalka/daari/issues/6) (P2) |
| Browser extension E2E coverage | [#7](https://github.com/naveenreddyalka/daari/issues/7) (P3) |
| Tag v1.1.2 release prep | [#8](https://github.com/naveenreddyalka/daari/issues/8) (P3) |
| Automated Cursor E2E test | covered by local watchdog (`scripts/autodev-local.sh`, Cursor-shaped smoke every 2h) |

---

## Autonomous dev loop (2026-07-10)

| Piece | Status | Notes |
|-------|--------|-------|
| Backlog seeded as `auto-dev` issues #1–#8 | [x] | priorities P1–P3, acceptance criteria per issue |
| AGENTS.md agent contract | [x] | repo root |
| Repo public + auto-merge + branch protection on main (CI `test` required) | [x] | via `gh api` |
| Local watchdog (`scripts/autodev-local.sh` + launchd) | [x] | validated live: filed issue #9 on first cycle (caught real live-test regression), Cursor smoke PASS |
| Cloud automation drafts (dev-cycle / pr-review / scout) | [x] | [docs/automations/](https://github.com/naveenreddyalka/daari/tree/main/docs/automations) — create in Agents Window or enable Bugbot |
| CI fallback dev-cycle workflow | [x] | `.github/workflows/autodev.yml`; activates when `CURSOR_API_KEY` secret is set |
| Runbook | [x] | [AUTOMATION.md](AUTOMATION.md) |

### Demo cycle (2026-07-10) — loop verified end-to-end

The first full autonomous cycle ran the same day the loop was built:

1. **Detect** — local watchdog's first run caught a real regression on `main` (live Ollama test asserting removed `daari_meta` default + a prompt failing the confidence heuristic) and filed [#9](https://github.com/naveenreddyalka/daari/issues/9) with logs, labels `auto-dev,regression`.
2. **Fix** — agent picked up #9 per AGENTS.md: branch `autodev/9-live-test-meta-headers`, fix + test runs (live: 1 passed; default: 161 passed), conventional commit.
3. **Gate** — PR [#10](https://github.com/naveenreddyalka/daari/pull/10) opened with `Closes #9`, auto-merge armed; branch protection held it until CI `test` went green.
4. **Merge** — auto-merged as `f12889a`; branch auto-deleted; issue #9 auto-closed.
5. **Validate** — next watchdog cycle on updated `main`: daemon healthy, integration tests PASS, Cursor smoke PASS (8 content chunks). `cycle result: PASS`.

### Loop cycles 2–3: P1 backlog cleared (2026-07-10)

| Issue | Fix | PR | Merge |
|-------|-----|----|-------|
| [#1](https://github.com/naveenreddyalka/daari/issues/1) tool hallucination | strengthened `NO_TOOLS_HINT` leads message list, idempotent | [#11](https://github.com/naveenreddyalka/daari/pull/11) | `4b35cfa` |
| [#2](https://github.com/naveenreddyalka/daari/issues/2) Ask vs Agent split | tool-history detection, `X-Daari-Tools` override, OpenAI `tool_calls` stream deltas | [#12](https://github.com/naveenreddyalka/daari/pull/12) | `f080150` |

### Feature cycle: v1.2 candidate set (2026-07-10)

Scouted against LiteLLM/RouteLLM feature sets; filed as issues #13–#15, implemented TDD-style, all auto-merged the same evening:

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#13](https://github.com/naveenreddyalka/daari/issues/13) | Streaming L0 exact cache read/write + stream metrics (Cursor BYOK is stream-only; the cache never served it before) | [#16](https://github.com/naveenreddyalka/daari/pull/16) | `d4fe1ee` |
| [#14](https://github.com/naveenreddyalka/daari/issues/14) | Persistent usage ledger (`~/.daari/usage/ledger.sqlite3`) + `GET /v1/daari/report` + `daari report` CLI with `estimated_saved_usd` | [#17](https://github.com/naveenreddyalka/daari/pull/17) | `d9736f1` |
| [#15](https://github.com/naveenreddyalka/daari/issues/15) | Frontier daily budget guard (`frontier.daily_budget_usd`, warning `frontier_budget_exceeded`, spend surfaced in report) | [#18](https://github.com/naveenreddyalka/daari/pull/18) | `2e7ec56` |

Default suite grew 162 → 180 tests across these five cycles.

### Feature cycle: prompt intelligence & transparency (2026-07-10, PRD [docs/prd/intelligence.md](prd/intelligence.md))

Filed as issues #19–#22 from the new PRD, implemented TDD-style, all auto-merged, then validated end-to-end by a full `autodev-local.sh` cycle (deploy `ae3b01f`, live Ollama integration tests PASS, Cursor-shaped streaming smoke PASS) plus a live trace fetch (`daari trace` showed profile → l0_lookup → l1_lookup → tier_attempt → served for a real daemon request):

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#19](https://github.com/naveenreddyalka/daari/issues/19) | Prompt profile (category/complexity/token est) + `routing.category_policies` action policies; category in `daari_meta.task_type`, new `complexity` | [#23](https://github.com/naveenreddyalka/daari/pull/23) | `ed43d21` |
| [#20](https://github.com/naveenreddyalka/daari/issues/20) | Per-request decision trace: `TraceStore` sqlite, `daari_meta.trace_id`, `GET /v1/daari/traces[/id]`, `daari trace` CLI (client-facing audit trail) | [#24](https://github.com/naveenreddyalka/daari/pull/24) | `cb80d4a` |
| [#21](https://github.com/naveenreddyalka/daari/issues/21) | Cached-draft injection: L1 near-misses (`cache.l1.draft_threshold`=0.75) seed local and L6 generation as reuse/reformat drafts | [#25](https://github.com/naveenreddyalka/daari/pull/25) | `e4126d4` |
| [#22](https://github.com/naveenreddyalka/daari/issues/22) | Context optimizer: system + last-N history trimming and whitespace squeeze for local models (`context_optimizer.*`), savings traced per prompt | [#26](https://github.com/naveenreddyalka/daari/pull/26) | `ae3b01f` |

Default suite now at 226 tests (180 → 226).

### Loop cycles: original backlog cleared (#3–#6) (2026-07-10)

The remaining seeded issues from the first backlog, implemented TDD-style, auto-merged, and each validated live by a full `autodev-local.sh` cycle (final deploy `a8600cc`, live Ollama integration tests PASS, Cursor-shaped streaming smoke PASS):

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#3](https://github.com/naveenreddyalka/daari/issues/3) | Tier cap for chat: `routing.max_tier_for_chat` + `X-Daari-Tier-Cap` header clamp initial tier, stream chain, and local escalation (latency recipe in docs/setup/cursor.md) | [#28](https://github.com/naveenreddyalka/daari/pull/28) | `9da32c4` |
| [#4](https://github.com/naveenreddyalka/daari/issues/4) | `daari setup cursor` verifies/pulls the L4 model (`--yes` for non-interactive; tunnel.sh passes it); `daari doctor` upgrades `model_l4` to required when Cursor is configured | [#29](https://github.com/naveenreddyalka/daari/pull/29) | `79b3221` |
| [#5](https://github.com/naveenreddyalka/daari/issues/5) | Anthropic stream parity: tier fallback chain, message sanitization, chars/4 usage estimates in `message_start`/`message_delta` | [#30](https://github.com/naveenreddyalka/daari/pull/30) | `a956d33` |
| [#6](https://github.com/naveenreddyalka/daari/issues/6) | Org L1 semantic matching: embeddings stored with entries, `POST /v1/org-cache/similar`, client similarity fallback on key miss (paraphrases now hit `L1-org`) | [#31](https://github.com/naveenreddyalka/daari/pull/31) | `a8600cc` |

Default suite now at 250 tests (226 → 250). Remaining open backlog: #7 (browser-extension E2E), #8 (v1.1.2 release prep — tagging stays human-approved).

### Loop cycles: extension coverage + scouted improvements (#7, #34–#36) (2026-07-10)

After clearing the original backlog, the loop scouted and filed three fresh improvement issues (#34–#36), then implemented all of them plus #7. Each cycle E2E-validated by `autodev-local.sh` (final deploy `984bc99`); markdown export and cache prune also verified live against the running daemon:

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#7](https://github.com/naveenreddyalka/daari/issues/7) | Browser extension DOM tests (jsdom + node --test, 12 tests: send flow, error UX, draft persistence, options); new `extension` CI job | [#33](https://github.com/naveenreddyalka/daari/pull/33) | `aa6602d` |
| [#34](https://github.com/naveenreddyalka/daari/issues/34) | Frontier prompt slimming before L6: strip internal hints, collapse duplicate system prompts, trim history; ledger records actual chars sent (`frontier.slim_prompts`) | [#37](https://github.com/naveenreddyalka/daari/pull/37) | `e27e930` |
| [#35](https://github.com/naveenreddyalka/daari/issues/35) | Client-shareable markdown export: `daari report`/`daari trace` gain `--format markdown` + `--out FILE` | [#38](https://github.com/naveenreddyalka/daari/pull/38) | `78a0066` |
| [#36](https://github.com/naveenreddyalka/daari/issues/36) | Cache TTLs (`cache.l0/l1.ttl_seconds`, category `ttl_seconds` overrides) + `daari cache prune` | [#39](https://github.com/naveenreddyalka/daari/pull/39) | `984bc99` |

Default suite now at 272 pytest tests (250 → 272) + 12 extension tests. Open backlog: #8 (release prep, human-gated).

### v1.1.2 released + CI hardening (2026-07-11)

- CI expanded to four required checks on `main`: `test`, `extension`, `lint` (ruff), `sanity` (runtime-deps install, imports, settings load, CLI entrypoint, app build) — [#41](https://github.com/naveenreddyalka/daari/pull/41), `97cb5e1`.
- **v1.1.2 shipped** (issue [#8](https://github.com/naveenreddyalka/daari/issues/8), user-approved tag): version bump (pyproject + stale `daari.__version__`), consolidated release notes addendum, `python -m build` + `twine check` PASSED (no PyPI upload) — [#42](https://github.com/naveenreddyalka/daari/pull/42), tag [`v1.1.2`](https://github.com/naveenreddyalka/daari/releases/tag/v1.1.2).

### Loop cycles: streaming L1 + scouted improvements (#43–#46) (2026-07-11)

Scout pass filed four issues; all implemented TDD-style, auto-merged, and E2E-validated by `autodev-local.sh` on the final deploy `531e407` (live Ollama integration tests PASS, Cursor streaming smoke PASS; daemon restarted on the new build and `/v1/daari/report` verified live):

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#43](https://github.com/naveenreddyalka/daari/issues/43) | Streaming path L1 parity: semantic hits served as SSE, draft-band injection, post-`[DONE]` L1 write-back — Cursor (all-streaming) finally benefits from the semantic cache | [#47](https://github.com/naveenreddyalka/daari/pull/47) | `1f3d963` |
| [#44](https://github.com/naveenreddyalka/daari/issues/44) | Gateway request log rotation: size-based with numbered backups (`observability.request_log_max_bytes`, default 5 MB / 3 backups) | [#48](https://github.com/naveenreddyalka/daari/pull/48) | `121aa43` |
| [#45](https://github.com/naveenreddyalka/daari/issues/45) | Embedding memoization: in-process LRU in `OllamaEmbedder` keyed by (model, sha256) — repeat L1 lookups skip the Ollama HTTP call (`cache.l1.embed_cache_size`) | [#49](https://github.com/naveenreddyalka/daari/pull/49) | `b3e4596` |
| [#46](https://github.com/naveenreddyalka/daari/issues/46) | Web UI usage & savings dashboard: report totals, per-day tier table, recent traces with step-timeline click-through; jsdom DOM suite added to CI | [#50](https://github.com/naveenreddyalka/daari/pull/50) | `531e407` |

Default suite now at 291 pytest tests (272 → 291) + 12 extension tests + 7 web-ui tests. Open backlog: empty — scout refills it.

### Phase D1 — personal feedback loop (2026-07-11, PRD [docs/prd/learning.md](prd/learning.md))

daari starts learning from outcomes. Everything stays on-device
(`~/.daari/feedback/feedback.sqlite3`) and stores outcome metadata only —
never prompt or completion text. PRD merged as [#52](https://github.com/naveenreddyalka/daari/pull/52).

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#53](https://github.com/naveenreddyalka/daari/issues/53) | Outcome store + implicit capture (every model-tier response, stream + non-stream, not cache hits) + explicit `POST /v1/daari/feedback` / `daari feedback <trace_id> --accept\|--reject` | [#56](https://github.com/naveenreddyalka/daari/pull/56) | `b272153` |
| [#54](https://github.com/naveenreddyalka/daari/issues/54) | `daari learn stats` per-category × tier evidence + `daari learn recommend` (cheapest tier with escalation ≤ 15%, rejects ≤ 10%, min 20 samples) emitting a Settings-valid `routing.category_policies` YAML block; `GET /v1/daari/learn/stats` | [#57](https://github.com/naveenreddyalka/daari/pull/57) | `62dbf24` |
| [#55](https://github.com/naveenreddyalka/daari/issues/55) | Routing tuner: per-category confidence thresholds ±0.05 from outcome evidence, bounded [0.5, 0.9], `learning.tuner_min_samples` gate, `tuner` trace step; off by default (`learning.auto_tune`) | [#58](https://github.com/naveenreddyalka/daari/pull/58) | `518e8ae` |

Live E2E validated 2026-07-11: daemon restarted on `518e8ae`; live doc_qa
request through the gateway → `daari feedback <trace_id> --accept` →
outcome + accept visible in `daari learn stats`; `daari learn recommend`
emitted a valid policy block from live evidence. Default suite now at 329
pytest tests (291 → 329). Remaining Phase D scope (D2 local fine-tuning,
D3 opt-in collective stats) stays on the roadmap.

### Phase D2 — local fine-tuning train (2026-07-12, PRD [docs/prd/learning.md](prd/learning.md))

The models themselves can now improve. Accepted answers — especially L6
frontier answers — become local training data (distillation). Capture is
strictly **opt-in** (`learning.capture_examples`, default off) because unlike
the D1 outcome store it keeps full prompt/completion text; everything stays
under `~/.daari/training/` and is wipeable. PRD merged as [#60](https://github.com/naveenreddyalka/daari/pull/60).

| Issue | Feature | PR | Merge |
|-------|---------|----|-------|
| [#61](https://github.com/naveenreddyalka/daari/issues/61) | `ExampleStore` + router capture (both paths, L3–L6, never cache hits/tool flows); accept promotes to training data, reject deletes; `daari learn examples [--clear]` | [#64](https://github.com/naveenreddyalka/daari/pull/64) | `0144b17` |
| [#62](https://github.com/naveenreddyalka/daari/issues/62) | `daari learn export-dataset`: mlx-lm chat-format train/valid JSONL, deterministic trace_id-hash split, min-examples gate, `--only-accepted` | [#65](https://github.com/naveenreddyalka/daari/pull/65) | `eb7104d` |
| [#63](https://github.com/naveenreddyalka/daari/issues/63) | `daari learn finetune`: plans + runs `mlx_lm lora --train` (LoRA on `mlx-community/Llama-3.2-3B-Instruct-4bit`), auditable run.json, `--dry-run`, clean optional-dep gating | [#66](https://github.com/naveenreddyalka/daari/pull/66) | `1d4cdb5` |

Live E2E validated 2026-07-12 on an isolated temp instance (capture on,
throwaway stores — user config untouched): 10 live Ollama requests captured,
2 accepted + 1 rejected via `/v1/daari/feedback` (reject confirmed deleted),
`export-dataset` produced 8 train / 1 valid chat-format examples, and
`plan_finetune` emitted the exact `mlx_lm lora` command + run.json. Default
suite now at 359 pytest tests (329 → 359). Actual training runs are
user-invoked (`daari learn finetune`, needs `pip install mlx-lm`); serving
MLX adapters through Ollama (fuse/convert to GGUF) is the documented manual
follow-up. Remaining Phase D scope: D3 opt-in collective stats.

### Trust & Efficiency trains (2026-07-12/13, PRD [docs/prd/trust.md](prd/trust.md))

Competitive research (Portkey/LiteLLM/OpenRouter/Requesty/RouteLLM, semantic-
cache postmortems, local-first routers) distilled into five trains. Headline:
daari now **measures semantic-cache false-hit rate** — the metric none of the
compared products ship. PRD merged as [#68](https://github.com/naveenreddyalka/daari/pull/68).

| Issue | Train | PR | Merge |
|-------|-------|----|-------|
| [#69](https://github.com/naveenreddyalka/daari/issues/69) | **Cache trust**: embedding-input normalization (fences/JSON scaffolding stripped, `cache.l1.normalize_inputs`); per-category answer-diversity monitor (`/v1/daari/cache/diversity` + doctor warning); shadow sampling of L1 hits (`cache.l1.shadow_sample_rate`, default 5%) → per-category false-hit rate that auto-raises the L1 threshold; report/`learn stats`/dashboard panels | [#70](https://github.com/naveenreddyalka/daari/pull/70) | `7721b25` |
| [#71](https://github.com/naveenreddyalka/daari/issues/71) | **Token savings**: Anthropic `cache_control` prompt-cache hint on L6 with byte-stable prefix pinned by test; `context_optimizer.compact` — over-limit history summarized by L3 into a pinned recap (memoized per prefix); `frontier.compress_context` — sentence-level relevance pruning before L6 | [#75](https://github.com/naveenreddyalka/daari/pull/75) | `da4fabf` |
| [#72](https://github.com/naveenreddyalka/daari/issues/72) | **Latency-aware routing**: `daari profile` hardware benchmarks; `routing.latency_budget_ms` + category override + `X-Daari-Latency-Budget` with profiled step-down; warm-model preference via TTL-cached `/api/ps` | [#79](https://github.com/naveenreddyalka/daari/pull/79) | `4c365d9` |
| [#73](https://github.com/naveenreddyalka/daari/issues/73) | **Learned routing**: `daari learn train-router` centroid classifier over captured prompts; `routing.learned_router` overrides heuristics when confident (200-sample floor + margin gate); trace `learned_route` | [#79](https://github.com/naveenreddyalka/daari/pull/79) | `4c365d9` |
| [#74](https://github.com/naveenreddyalka/daari/issues/74) | **Budget & client UX**: monthly + soft budgets (`frontier_budget_warning` band before hard cap); per-client ledger attribution (`X-Daari-Client-Id`, Cursor auto-tagged) + `daari report --by-client`; opt-in pre-L6 PII scrub with typed placeholders | [#79](https://github.com/naveenreddyalka/daari/pull/79) | `4c365d9` |

Trains 3–5 were consolidated into [#79](https://github.com/naveenreddyalka/daari/pull/79)
after the stacked branches went stale post-squash (#76–#78 closed as superseded).
Live E2E validated 2026-07-13 on an isolated temp instance (port 11438, live
Ollama, throwaway stores): paraphrase served from L1 with normalization on,
shadow check ran in background (answer similarity 0.984 → agreed, false-hit
rate 0.0 in `learn stats`/report/diversity endpoints), per-client attribution
(`e2e-test`) and budget state in the report, and `benchmark_model` + warm
tracker measured the live 3B model (349 ms wall, 115 tok/s, warm set
detected). Default suite 430 pytest tests (359 → 430); web-ui at 9 DOM tests.
All new behaviors default-safe: normalization + shadow sampling on (read-only
additions), compaction/compression/learned-router/PII-scrub opt-in.

### One-click client setup (2026-07-13, issue [#81](https://github.com/naveenreddyalka/daari/issues/81))

| Item | PR | Merge |
|------|----|-------|
| **Claude Code one-click**: `daari setup claude-code` merges `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_MODEL` into the `env` block of `~/.claude/settings.json` (existing keys preserved, backup + undo); Anthropic gateway now honors the top-level `system` field (string or blocks) that Claude Code sends. **Ollama-compatible facade**: `/api/tags`, `/api/chat` (stream NDJSON + non-stream), `/api/version`, `/api/show`, `/api/ps` — JetBrains AI Assistant, Zed, Continue etc. connect by pasting `http://127.0.0.1:11435`, full router semantics + per-client attribution (`X-Daari-Client-Id`). IntelliJ recipe/docs updated with exact AI Assistant steps; native IntelliJ plugin deferred in favor of the facade. | [#82](https://github.com/naveenreddyalka/daari/pull/82) | `bbe233e` |

Live-verified 2026-07-13 on the running daemon: `/api/tags` lists `daari` +
tier models, non-stream `/api/chat` answered from L3 with `daari_meta`, and the
`intellij` client id landed in the ledger. The tool-passthrough limit noted at
the time was closed the same day by issue #84 (below). Suite: 442 pytest tests.

### Claude Code agent E2E + tunnel hardening (2026-07-13, issues [#84](https://github.com/naveenreddyalka/daari/issues/84)/[#86](https://github.com/naveenreddyalka/daari/issues/86)/[#88](https://github.com/naveenreddyalka/daari/issues/88))

| Item | PR | Merge |
|------|----|-------|
| **Anthropic tool passthrough**: `tools`/`tool_choice` on `/v1/messages`, `tool_use`→`tool_calls` and `tool_result`→`role:tool` conversion, agent flows skip sanitization/context-optimizer, streamed `tool_use` content blocks with `stop_reason: "tool_use"`; `X-Daari-Tools: strip` forces plain chat; one-click uninstall fallback strips daari `ANTHROPIC_*` keys when no backup exists | [#85](https://github.com/naveenreddyalka/daari/pull/85) | `1e2934c` |
| **Gateway API-key auth**: `server.api_key` setting + middleware (Bearer or `x-api-key`, health endpoints exempt); `daari setup cursor --tunnel` auto-generates + persists the key and configures Cursor with it; docs on named Cloudflare tunnels / Tailscale Funnel | [#87](https://github.com/naveenreddyalka/daari/pull/87) | `b594500` |
| **Claude Code live E2E fixes** (first real session surfaced 3 gaps): `OllamaRequestError` preserves Ollama 400 bodies in logs; `num_ctx` sized from prompt chars (4096..32768) so 10-20k-token Claude Code system prompts stop yielding empty streams; tool-call arguments converted JSON-string→object and content-less non-tool messages dropped (both 400'd Ollama); `anthropic_messages_request` shape logging | [#89](https://github.com/naveenreddyalka/daari/pull/89) | `8265b21` |

### Loop cycle 2026-07-22 — full live E2E + per-project profiles ([#91](https://github.com/naveenreddyalka/daari/issues/91))

Regression issue #90 closed as transient: the working tree sat on a dev branch
Jul 13–22 so the watchdog skipped deploys; its own kickstart recovered the
daemon in the same run. Daemon redeployed on `main @ 8265b21`, then the full
live battery passed 11/11 against the running daemon: OpenAI fresh→L3,
repeat→L0, stream SSE+DONE, Anthropic non-stream with `system`, streamed
`tool_use` + `stop_reason`, facade `/api/tags` + `/api/chat`, stats/report/
traces/diversity endpoints. Full suite 474 pytest + ruff + extension/web-ui
npm suites green.

**Per-project profiles** (roadmap Phase C1's last unshipped item): commit a
`.daari.yaml` at the repo root (`routing.max_tier_for_chat`, `no_frontier`,
`latency_budget_ms`, `client_id`); clients opt in with `X-Daari-Project:
/path/inside/repo` on both OpenAI and Anthropic gateways (the Anthropic
gateway also gained `X-Daari-Client-Id` parity). Explicit headers always win;
profiles are mtime-cached and malformed files never break a request. New CLI:
`daari project init` / `daari project show`. Docs:
[setup/project-profiles.md](setup/project-profiles.md).

### Release v1.2.0 + Claude Code live fix (2026-07-23)

| Item | PR | Merge |
|------|----|-------|
| **Release v1.2.0 — Learning, Trust & Clients**: version bump + [RELEASE-v1.2.0.md](RELEASE-v1.2.0.md) covering the 26 commits since v1.1.2 (Phase D learning, Trust trains, one-click clients, gateway auth, per-project profiles); tagged and [published](https://github.com/naveenreddyalka/daari/releases/tag/v1.2.0) | [#93](https://github.com/naveenreddyalka/daari/pull/93) | `6bfc9e3` |
| **Trailing system message fix** (issue [#94](https://github.com/naveenreddyalka/daari/issues/94)): live `claude -p` printed nothing — claude-cli 2.1.215 sends `messages=[user, system]` (SessionStart-hook/plugin content as a 14k-char trailing system-role message) and llama chat templates emit zero tokens in that shape, so L4 and L3 both streamed empty. Captured via a recording proxy; Anthropic gateway now hoists out-of-order system messages ahead of the conversation (stable order, leading-system requests untouched) | [#95](https://github.com/naveenreddyalka/daari/pull/95) | `bab511c` |

Suite: 493 pytest. The #94 regression test replays the captured Claude Code
request shape (top-level `system` + `[user, system]` + tools) and asserts
Ollama receives `[system, system, user]`. Live `claude -p` re-verification
runs on the next watchdog deploy cycle.

### MLX backend + CI hardening (2026-07-23, issue [#97](https://github.com/naveenreddyalka/daari/issues/97))

| Item | PR | Merge |
|------|----|-------|
| **MLX backend** (roadmap C2 optional): `MLXExecutor` speaks OpenAI wire to `mlx_lm.server` and duck-types `OllamaExecutor` (SSE chunks converted to Ollama-style events), so tier loops/caching/escalation/budgets/traces are unchanged; `mlx.models` tier→model map routes only listed tiers to MLX (mixed setups fine, default off); optional `daari doctor` mlx check; [setup/mlx.md](setup/mlx.md) | [#98](https://github.com/naveenreddyalka/daari/pull/98) | `5270dd4` |
| **CI ruff pin**: lint job installed unpinned `ruff>=0.8`; a new ruff release flagged 167 pre-existing issues repo-wide and failed every open PR — pinned to `ruff==0.15.17` (local version, clean) so lint is deterministic and upgrades become deliberate PRs | [#99](https://github.com/naveenreddyalka/daari/pull/99) | `b1c2385` |

Suite: 508 pytest (493 → 508). MLX live smoke is hardware/download-gated
(`pip install mlx-lm` + model fetch) — doctor and docs cover the path.

### Anthropic observability + Phase D3 + adapter deploy (2026-07-23, issue [#101](https://github.com/naveenreddyalka/daari/issues/101))

| Item | PR | Merge |
|------|----|-------|
| **Anthropic stream observability & routing parity** (issue #101): `anthropic_stream_attempt_failed` logs `error_type` (timeouts stringify to `""`), new `anthropic_stream_done` event records winning tier/model/latency/chars, and the Anthropic path now builds the prompt profile so category policies, learned routing, and latency-budget step-down apply like the OpenAI path | [#102](https://github.com/naveenreddyalka/daari/pull/102) | `e4628f4` |
| **Phase D3 — opt-in collective stats** ([learning PRD](prd/learning.md)): `daari learn export-stats` prints the exact metadata-only payload for review (category/tier aggregates, shadow false-hit rates, model IDs — never prompts/IDs); `--upload` gated on `learning.collective_enabled` + `collective_url` with a recursive sensitive-key guard; all defaults off | [#102](https://github.com/naveenreddyalka/daari/pull/102) | `e4628f4` |
| **`daari learn deploy`**: bridges D2c fine-tune runs to executors — mlx backend prints the `mlx_lm server --adapter-path` command + config snippet (long-running, plan-and-print); ollama backend fuses to GGUF and `ollama create`s a named model with `deploy.json` status audit | [#102](https://github.com/naveenreddyalka/daari/pull/102) | `e4628f4` |

Suite: 535 pytest (508 → 535). Live E2E on the redeployed daemon:
`/v1/messages` stream answered via L3 in 2.2s and `anthropic_stream_done`
appeared in cursor-requests.log; `learn export-stats` rendered real
30-day aggregates (metadata only); `learn deploy` printed correct mlx and
ollama plans against a stub run dir.

---

## Phase E2 — Org shared cache (tracer bullet)

| Task | Status | Notes |
|------|--------|-------|
| Org cache HTTP service (`/get`, `/put`, `/stats`) | [x] | `daari/enterprise/service.py` |
| Router shared-cache lookup order (`L0-org`, `L1-org`) | [x] | local L0 -> org L0 -> local L1 -> org L1 |
| Shared write-through from local model responses | [x] | pushes L0 + L1 keys to org cache when configured |
| Config expansion (`org.id`, `shared_cache_url`, token, timeout) | [x] | `Settings.load` maps `org` block into `enterprise` |
| `daari serve --org` org-cache client wiring | [x] | `AppContext.from_settings` instantiates `OrgCacheClient` when URL set |
| Doctor org-cache reachability check | [x] | optional `org_cache` check (`/v1/org-cache/stats`) |
| Tests (service/client/router/config/cli) | [x] | no real network required in CI |
| E3 collective learning | [x] | metadata-only feedback API + profile sync + CLI stats/export |
| Web UI serve CLI smoke test | [x] | `tests/test_setup.py::test_web_ui_serve_mounts_static_assets` |

---

## Deferred / user-owned

- Cursor smoke test on personal device (`daari setup cursor` + chat through daari) — **Ask E2E verified 2026-06-23**; see [Cursor E2E BYOK POC](#cursor-e2e-byok--poc-2026-06-23)
- L4 model pull/install still user-managed (falls back to L3 when unavailable; pull `llama3.1:8b` to use L4 without retry)
- L6 live frontier smoke depends on API key presence
- Cursor follow-up quality / tool hallucination when tools stripped (tracked in open todos above)
- PyPI upload remains **user-gated** (needs PyPI token in repo secrets)

---

## Roadmap v2 (F1–F5) — 2026-07-23/24

Forward plan: [ROADMAP-v2.md](prd/ROADMAP-v2.md). Issues labeled `auto-dev`.

| Train | Status | Notes |
|-------|--------|-------|
| F1 OSS launch | [x] | Docker/compose/`/ready` (#105), MkDocs (#114), PyPI prep (#106, upload user-gated), CHANGELOG + community pack |
| F2 Gateway parity | [x]/[~] | Responses API (#108), Prometheus (#107), guardrails (#110), capability catalog (#113); L6 pool (#109), virtual keys (#111) in flight / merged via auto-dev PRs |
| F3 Ops | [x] | Prometheus + Grafana (#107); OTel export + structured stdout logs + `GET/PATCH /v1/daari/config` (#115) |
| F4 Enterprise scale | [x] | Redis L0 (#112); Postgres ledger/traces + `observability.stateless` (#116); Helm + capacity (#117); org pool + `daari enterprise bootstrap` (#118); SSO/RBAC/audit tracer (#119) |
| F5 Leftovers | [x] | Live sources (#120); MCP egress (#121); Phase B exit metrics recorded above + `scripts/measure_phase_b_metrics.py` (#122); Homebrew formula (#123, sha256 filled after release) |

Suite: 669 pytest (default markers).

### Auto-mode deepeners (2026-07-24) — **reviewed 2026-08-11**

See [HANDOFF-AUTO-2026-07.md](HANDOFF-AUTO-2026-07.md). Built as tracer deepeners with review deferred; the frontier review pass landed as issue #137 (see below).

| Item | Status | Notes |
|------|--------|-------|
| Periodic org policy sync in daemon | [x] | `policy_sync.py` + learning sync loop |
| Config editor persist to disk | [x] | `persist: true` on PATCH; atomic 0600 write |
| D4 `propose-defaults` | [x] | YAML proposal only — never auto-promote |
| Web UI config card | [x] | Bearer field added in #141 |
| Strong-model review | [x] | #137 — see review pass below |
| PyPI upload / Homebrew sha256 | [ ] | User-gated (needs a release tarball) |
| Redis L1 semantic (`cache.backend=redis`) | [x] | #135 — `RedisSemanticCache`, tags `fable-review/135-*` |
| OIDC JWKS admin SSO | [x] | #136 — tags `fable-review/136-*`; HMAC stub retained |
| Web UI Bearer / API key field | [x] | #141 — tags `fable-review/141-*` |
| Live Redis+Postgres compose E2E | [x] | #142 — profile `backends` + `scripts/smoke_backends.py` / `.sh` |
| F6 Product boundaries (scope gate) | [x] | #145 — ADR-0015; B0–B3 + embed B0 (#172); tags `fable-review/boundaries-*` |

### Frontier review pass (2026-08-11, issue #137)

Review of everything built while the deep-review pass was deferred. Defects fixed
in `tests/unit/test_review_hardening_137.py` (15 tests, all previously red):

| Defect | Severity | Fix |
|--------|----------|-----|
| Daemon policy sync applied **unsigned** org config when no signing secret was set (CLI path already failed closed) | high | `sync_policy_once` requires a secret unless `insecure=True` |
| Policy sync accepted plaintext `http://` for config that can disable guardrails and raise budgets | high | `policy_url_is_secure()` — https, or http to loopback only |
| Blocking `httpx` fetch ran on the event loop, stalling in-flight requests for up to the 10s timeout | medium | `asyncio.to_thread` in the sync loop |
| Sync failures were swallowed by `except Exception: pass` — no way to see a broken policy feed | medium | `log_gateway_event("policy_sync_failed"/"policy_sync_skipped")` |
| `daari learn propose-defaults` read a `{category: {accept_rate, n}}` shape that `build_collective_stats` never emits, so every run wrote an empty proposal and reported success | medium | `_flatten_category()` derives accept rate + sample count from the real nested `categories` payload; flat shape still supported |
| `~/.daari/config.yaml` written non-atomically at umask default, next to provider API keys | medium | `write_config_atomically()` — temp file + `os.replace`, mode 0600 (also used by `enterprise bootstrap`) |
| Cached JWKS locked admins out for the full TTL after an IdP key rotation | medium | refetch once with `force=True` on unknown `kid` |
| `PATCH /v1/daari/config` returned 500 on malformed values and half-applied out-of-range ones; `setattr` bypassed pydantic validation | medium | `daari/config/validate.py` validates the whole patch first → 400 |

`validate_assignment` on Settings closed in [#152](https://github.com/naveenreddyalka/daari/issues/152).
EC/ES256 JWKS keys closed in [#151](https://github.com/naveenreddyalka/daari/issues/151).
Redis L1 lost-update is [#150](https://github.com/naveenreddyalka/daari/issues/150).

### Streaming policy parity (#154, #155) (2026-08-11)

A feature-gap audit found that boundaries, guardrails, and frontier escalation ran
only in `Router.route()`. Both streaming entry points were separate code paths that
called none of them — so for every supported IDE client, which streams by default,
those features were inert. Reproduced before the fix: the same prompt with
`boundaries.mode = "block"` returned `tier='boundary'` with zero upstream calls
through `route()`, but streamed model output with no refusal.

| Defect | Severity | Fix |
|--------|----------|-----|
| Boundary gate never ran on either stream path — a `block`-mode refusal was silently skipped for all IDE traffic | high | `_apply_input_policy()` shared by `route()` and both stream paths |
| Input guardrails never ran on either stream path | high | same shared gate; refusals emitted as well-formed terminal streams (OpenAI `[DONE]`, Anthropic `message_stop`) |
| Output guardrails never ran on streams, so a leaked secret reached the client **and** was written to L0/L1 | high | `_apply_output_policy()` runs over accumulated text before flush and before cache write-back |
| `_stream_tier_chain` was local-model-only, so a streaming request could never reach the org pool or L6 | high | streams call `_maybe_escalate(..., local_ladder=False)` — org pool and frontier now reachable |

`local_ladder=False` is deliberate: `_stream_tier_chain` has already chosen and
fallen back through the local tiers, so re-running L4/L5 non-streamed would only
duplicate work. Non-streaming keeps the full local ladder.

Covered by `tests/unit/test_stream_policy_parity.py` (11 tests, 5 previously red).

### Streaming tier parity (#155) (2026-08-11)

Follow-up that closed the rest of the streaming gap.

| Defect | Severity | Fix |
|--------|----------|-----|
| Deterministic tiers (`Lt` shell tools, L2 rules, live fetch, integrations) were unreachable while streaming — the same prompt got a model answer instead of tool output | high | `_resolve_deterministic_tier()` extracted from `_route_impl` and called from both stream paths |
| Escalated streams buffered the whole frontier answer before emitting, so first-token latency was non-streaming latency | medium | `FrontierExecutor.stream()` relays upstream SSE; the router relays it chunk-by-chunk |

`_route_impl` is now three named steps (deterministic tiers → generation →
escalation) rather than one long function, which is what let the stream paths
reuse the same logic instead of reimplementing a subset of it.

The relay is skipped, falling back to the buffered path, when the complete text
is needed first: output guardrails must see the whole answer to redact it, and
the org pool has to be tried before paying for frontier. Both are explicit
checks in `_can_relay_frontier_stream()`.

Covered by `tests/unit/test_stream_tier_parity.py` (7 tests, 4 previously red),
including a `MockTransport` case proving the SSE decoder skips blank, malformed,
and `[DONE]` lines.

### Real token accounting and per-model pricing (#156, #157) (2026-08-11)

Every token count in daari was `len(chars) // 4`, and every cost was that
estimate multiplied by one flat `frontier.price_per_1k_tokens`. Two compounding
approximations fed the savings report, the `/v1/daari/report` endpoint, the
Prometheus spend gauges, and the budget cutoff that decides whether to escalate.

| Defect | Severity | Fix |
|--------|----------|-----|
| Providers report real usage (Ollama `prompt_eval_count`/`eval_count`, OpenAI `usage`) and none of it was read | high | `daari/observability/tokens.py` readers; captured into `DaariMeta.input_tokens`/`output_tokens` on both non-streaming and streaming paths |
| Clients received chars/4 in the `usage` block with no way to tell it was a guess | medium | real counts when reported; `daari_meta.usage_estimated` says which it was |
| One flat rate priced every model and both directions, so a gpt-4o output token and a gpt-4o-mini input token cost the same | high | `daari/pricing.py` with per-model, per-direction USD/1M rates; `pricing.models` in config |
| Ledger stored only chars, so spend could not be recomputed per model after the fact | medium | `usage`/`client_usage` gain `model`, `provider`, `input_tokens`, `output_tokens` |

Output tokens cost 4-5x input tokens at every major provider, so pricing both
directions at one blended rate was the largest single source of error.

The ledger migration rebuilds `usage` and `client_usage` rather than using
`ALTER TABLE ADD COLUMN`: the upsert needs `(day, tier, model)` as its conflict
target and SQLite cannot alter a primary key in place. Existing rows are copied
across with `model = ''`, which prices them at the fallback rate — historical
rows never had a model recorded, so no precision is lost that existed before.

Unpriced models still work: they fall back to the flat rate and `daari doctor`
prints a warning naming the model, so silently-wrong spend is visible rather
than discovered on a bill. The shipped price table is a dated convenience
default and `pricing.models` always overrides it.

Covered by `tests/unit/test_token_accounting.py` (15 tests) plus an
integration test asserting reported counts survive from executor to both the
API `usage` block and the ledger columns.

### L1 hit verification before serving (#168) (2026-08-11)

daari measured its semantic-cache false-hit rate but still served any hit above
a cosine threshold. Correct and incorrect similarity distributions overlap, so a
threshold cannot separate the two cases: "what is 15% of 200" and "what is 15%
of 300" are textually near-identical with different answers, while "how do I
list files" and "how can I list files" are further apart with the same answer.
Embedding distance ranks those two pairs in the wrong order.

`cache.l1.verify` (`none | lexical | model`, default `lexical`) adds a second
stage between the cosine match and the response. The lexical verifier rejects
differing numbers, differing or reordered units, flipped negations, swapped
opposites, and substituted content words; rejections fall through to generation
and increment `daari_cache_false_hits_avoided_total`.

Two deliberate choices worth knowing:

- **Entries without stored prompt text are not served.** Caches written before
  this change have no text to verify against, and serving them unverified would
  preserve exactly the false hits this exists to prevent. They are re-learned on
  the next miss, so the cost is a one-time warm-up.
- **Additions pass, substitutions do not.** Extra words are filler; a swapped
  word may change the answer.

The known limitation is honest and tracked rather than hidden: a lexical stage
cannot distinguish a harmless synonym substitution ("fix" for "resolve") from a
meaningful one ("staging" for "production"), because both are one-word swaps. It
errs toward regeneration and loses those hits. `verify = "model"` is the path to
recovering them.

`evals/cache/verification.jsonl` labels 36 pairs and runs in CI as a gate:
paraphrase retention and near-miss rejection both floor at 90%, currently 100%
each, with synonym retention reported but ungated at 0/6. Verification costs
0.007 ms per call against the hundreds of milliseconds a hit saves.

Covered by `tests/unit/test_l1_verification.py` (21 tests) and
`tests/unit/test_l1_verification_corpus.py` (4 gates).

---

### Per-key frontier budgets ([#158](https://github.com/naveenreddyalka/daari/issues/158))

Virtual-key budgets were compared against **global** frontier spend. The
middleware said so in its own comment: the ledger had no per-client frontier
helper, so it used the global figure "conservatively". The effect was that one
key's traffic exhausted every other key's allowance, and a key with a small cap
could be blocked by spend it never caused — while per-key budgets were a headline
feature of the virtual-keys work ([#111](https://github.com/naveenreddyalka/daari/issues/111)).

`UsageLedger.frontier_spend_usd_for_client()` now answers the question directly,
over `day` or `month`, priced per model like the global figure. No migration was
needed: `client_usage` already gained the model and token columns in #156.

Two behaviors changed beyond the isolation fix:

- **Monthly caps now do something.** Only the daily window was ever checked, so
  `--monthly-budget` was silently inert.
- **The 402 names what tripped.** The body carries `window`, `budget_usd`, and
  `spend_usd`, so a client can tell "I am out of budget" from "the org is out of
  budget" instead of inferring it.

The global caps still apply as an outer ceiling through the router's
`_frontier_budget_state()`, unchanged — a per-key allowance cannot be used to
exceed the org cap.

Covered by `tests/unit/test_virtual_key_budgets.py` (11 tests), including
two-key isolation and attribution for keys created without `--client-id`.

---

### Upstream retries and per-tier timeouts ([#159](https://github.com/naveenreddyalka/daari/issues/159))

Every upstream call got exactly one attempt, so a single transient 429, connection
reset, or 503 failed the request outright. Worse, the frontier pool advanced to
the next provider on *any* exception, spending a provider slot on a blip that a
200 ms backoff would have cleared.

`daari/router/retry.py` adds bounded exponential backoff with equal jitter, wired
into Ollama, MLX, and frontier calls. Three properties matter more than the
backoff itself:

- **Only transient failures retry.** 408, 429, 5xx, connect and read timeouts.
  A 401 or malformed body fails immediately, because retrying it only delays an
  error the caller has to see.
- **The retry budget never outlives the request timeout.** A backoff that would
  land past the deadline is not attempted, so retries cannot turn a slow request
  into a hung one.
- **Retries sit below the ledger write.** One client request stays one ledger
  row, so a flaky upstream cannot inflate request counts or spend.

`Retry-After` is honored when present, in both seconds and HTTP-date form, and
overrides the computed backoff. Jitter spreads retries from requests that failed
together, which otherwise return in lockstep and rebuild the load that caused the
failure.

Timeouts are now per-tier rather than a hardcoded 120s: `upstream.local_timeout_seconds`
defaults to 120s (a cold local model is genuinely slow) and
`upstream.frontier_timeout_seconds` to 90s (a hosted API silent for 90s usually
stays silent).

Each retry becomes an `upstream_retry` trace step carrying the status and delay,
and increments `daari_upstream_retries_total`. A rising counter means backoff is
absorbing instability the client never saw.

Covered by `tests/unit/test_upstream_retry.py` (35 tests) and
`tests/unit/test_upstream_retry_wiring.py` (14 tests).

---

### Test isolation: a flake and a hazard

`tests/integration/test_redis_l1_gateway.py` failed roughly one run in ten while
passing in isolation. Two independent causes, found by reproducing it rather than
by reading the test:

**The flake was `cache.l1.shadow_sample_rate`.** It ships at 0.05, so one in
twenty L1 hits spawns a background task that re-executes the request to audit the
cached answer. The test asserted its mock executor ran exactly once. Because the
audit runs as a task, whether it had incremented that counter by assertion time
was a race — the cache assertions always passed, which is why the failure surfaced
as a call count and looked unrelated to caching. The shared fixture now pins the
rate to 0; tests that exercise shadow sampling set it themselves, and the shipped
default is asserted separately so disabling it for tests cannot quietly disable it
for users.

**The hazard was `~/.daari`.** Six settings defaulted there, including the
command-context store that a locally running `daari serve` writes, its L1 cache,
and — worst — the real virtual-keys database. The suite was reading and writing a
live daemon's state, and a developer's actual credential store. `HOME` is now
redirected per test, which fixes the whole class rather than the six paths found
today.

Verified by 25 consecutive full-suite runs with no failures, against two failures
in the preceding 22. Guarded by `tests/unit/test_fixture_isolation.py` (8 tests),
which walks the settings tree and fails on any path escaping to the real home.

---

### Sampling parameters ([#161](https://github.com/naveenreddyalka/daari/issues/161))

`ChatCompletionRequest` declared six fields and set `extra="ignore"`, so `max_tokens`,
`top_p`, `stop`, `seed`, and `response_format` were accepted with a 200 and dropped.
A client asking for a bounded or deterministic answer got neither, and no error. The
other three surfaces were worse: the Anthropic endpoint parsed the `max_tokens` that
API *requires* and never used it, the Responses endpoint did the same with
`max_output_tokens`, and the Ollama facade read `temperature` out of `options` and
discarded `num_predict` beside it.

`daari/gateway/sampling.py` now owns one `SamplingParams` model with a reader per
surface, and each executor maps it on the way out. Three rules shaped it:

- **Unset means absent.** Sending `None` for an omitted parameter would override the
  backend's own default, so unset keys never reach a payload.
- **What cannot be honored is reported.** `presence_penalty`, `n > 1`, `logprobs`, and
  `tool_choice: required` become a `daari_meta.warning`. Appended, not assigned: a
  low-confidence answer already sets a warning, and that is when a client most needs
  to know what else was dropped.
- **Only honored parameters split the cache.** Sampling is in the cache key, so a
  16-token answer cannot be served to a request asking for 500, while a parameter that
  never reached the model does not fragment the cache. Requests that set nothing keep
  hitting pre-#161 entries.

Two bugs the mocked tests could not have found, both caught by asserting on the wire:
`max_completion_tokens` is present-but-`None` in a parsed body, so `get(key, default)`
read the `None` and never fell back to `max_tokens`; and Ollama matches `stop`
case-sensitively, which broke a test rather than the mapping.

Covered by `tests/unit/test_sampling_params.py` (mapping), `test_sampling_end_to_end.py`
(values reach the wire, across all four surfaces), and `tests/integration/test_sampling_live.py`,
which confirms against a real `llama3.2:3b` that the cap truncates, a shared seed
reproduces, a stop sequence ends generation, and JSON mode parses.

---

### PyPI and Homebrew ([#160](https://github.com/naveenreddyalka/daari/issues/160))

v1.1.1, v1.1.2, and v1.2.0 all built and then failed `invalid-publisher` because
no trusted publisher was registered. That is one form under a PyPI account — no
API, no token — so it waited on a human. On 2026-08-13 the pending publisher was
added with the OIDC claims `publish.yml` sends, and
`python scripts/release_pypi.py publish --target pypi` reran the failed job from
the `v1.2.0` tag so the upload matched the tag rather than `main`.
`verify --version 1.2.0` then installed into a throwaway venv and ran
`daari --help`. The Homebrew formula and tap were already filled from the earlier
prep; the `formula` job in `publish.yml` did not run on the rerun because it was
added after the tag, and had nothing left to write.

---

### Multimodal images ([#164](https://github.com/naveenreddyalka/daari/issues/164))

`content_to_text` kept only text blocks, so an `image_url` part was accepted with
a 200 and the model answered as if no picture was sent. The capability check then
looked for the substring `"image_url"` in that already-flattened text, so `vision`
could never fire.

Images now live on `Message.images`. Ollama gets them as `images: [b64]`; OpenAI-
compatible backends get `image_url` content parts. A stack with no vision-capable
model returns 422 rather than a confident wrong answer. Cache keys hash the image
bytes; a request with no images keeps its pre-#164 key.

### Embeddings endpoint ([#163](https://github.com/naveenreddyalka/daari/issues/163))

`OllamaEmbedder` already ran in-process for L1, but there was no `POST /v1/embeddings`,
so any app that wanted a vector had to point at a second host. The endpoint is
OpenAI-shaped (string or batch), served by `cache.l1.embedding_model`, cached in L0
under an `__embed__:` key, listed on `/v1/models`, and recorded as tier `embed`.
`model: daari` aliases the configured embedder; anything else is 400.

### Native Anthropic L6 egress ([#166](https://github.com/naveenreddyalka/daari/issues/166))

`provider: anthropic` used to POST an OpenAI-shaped body at `/chat/completions` and
sprinkle `cache_control` on system strings. That is not the Anthropic API, so
Claude keys 400'd and prompt-cache billing never applied. `FrontierExecutor` now
selects a native Messages path when `provider` is `anthropic`/`claude` or
`anthropic.com` is in `base_url`: `x-api-key` + `anthropic-version: 2023-06-01`,
system text in the top-level `system` field, `tool_use`/`tool_result` blocks,
image sources, and `cache_control: ephemeral` on the last system block. Stream
deltas parse `content_block_delta` / `text_delta`. OpenAI-compatible providers
are unchanged.

Ingress gained `POST /v1/messages/count_tokens` — a local `estimate_tokens` of
system + messages + tools, not an L6 call. Claude-family clients use it for
context budgeting.

Covered by `tests/unit/test_anthropic_egress.py` and
`tests/integration/test_anthropic_egress_live.py` (skipped without
`ANTHROPIC_API_KEY`).

### MCP JSON-RPC server ([#162](https://github.com/naveenreddyalka/daari/issues/162))

`POST /v1/mcp/query` was a bespoke body, not JSON-RPC, so no real MCP client could
connect even though the README claimed `tools/list` / `tools/call`. `POST /mcp` is
now a streamable-HTTP JSON-RPC 2.0 endpoint: `initialize`, `notifications/*` (202),
`tools/list`, `tools/call`, with parse/invalid/method-not-found codes. Tools are
`route`, `stats`, and registered `integration:` / `mcp:` providers, each with an
`inputSchema`. Auth is the existing master / virtual-key middleware. The old query
path stays as a deprecated alias (`Deprecation: true`, `Link: </mcp>`).

Covered by `tests/unit/test_mcp_server.py`. Client config:
[MCP guide](developer/guides/clients/mcp.md).

### Responses API completeness ([#165](https://github.com/naveenreddyalka/daari/issues/165))

The adapter was text-only: `function_call` input items were skipped, tool-call
output items were never emitted, and there was no conversation state. Agent
frameworks moving off Assistants (sunset 2026-08-26) could not use this surface.

`function_call` / `function_call_output` now map to internal `tool_calls` /
`role=tool`. Non-stream output emits `function_call` items; streams emit
`response.function_call_arguments.delta`. `previous_response_id` prepends the
stored conversation (sqlite next to the trace store). `store: false` skips
persistence. `background: true` returns `queued` and `GET /v1/responses/{id}`
polls to `completed`. `include` is 400; `metadata` is echoed.

Covered by `tests/integration/test_responses_api.py`, including a call through
the official OpenAI `AsyncOpenAI.responses` client.

### Distributed rate limiting ([#169](https://github.com/naveenreddyalka/daari/issues/169))

Virtual-key RPM used to be a SQLite `INSERT` + `COUNT` on every request — no TPM,
no global cap, no concurrency gate, and no shared counters across replicas. One
runaway agent loop could saturate the local GPU.

`daari/auth/rate_limit.py` now owns one limiter with Redis counters when
`cache.backend: redis` and SQLite otherwise. RPM and TPM apply per key and per
model (`rate_limit.rpm` / `tpm` / `model_rpm` / `model_tpm`; a virtual key's
`--rpm` / `--tpm` override the defaults). `max_in_flight` plus `queue_size`
bounds concurrency; overflow is 503 + `Retry-After`. Successful and rejected
responses carry `X-RateLimit-Limit` / `Remaining` / `Reset`. `/metrics` exposes
the configured limits and current in-flight / queued gauges. The Redis path
never opens SQLite.

Covered by `tests/unit/test_rate_limit.py`.

### Local backend pool ([#170](https://github.com/naveenreddyalka/daari/issues/170))

Local tiers accepted one Ollama URL. A dead or overloaded host failed every
request until restart — no health checks, no load balancing, and circuit
breakers existed only for frontier providers.

`routing.local_pool.backends` is a per-tier host list (empty still means
`ollama.base_url`). A background loop probes `/api/version` (or MLX
`/v1/models`) without blocking requests. Pick is `least_outstanding` or
`round_robin`, with warm-model hosts preferred. Each host has a
`CircuitBreaker`. `/ready` is `ready`, `degraded` (200, some hosts down), or
`not_ready` (503). The chosen host is `daari_meta.backend_id`, a `backend_pick`
trace step, and `daari_backend_*` Prometheus series. All hosts down is a typed
`backend_unavailable` 503.

Covered by `tests/unit/test_local_pool.py`.

### Redis L1 lost-update ([#150](https://github.com/naveenreddyalka/daari/issues/150))

`RedisSemanticCache` stored the whole entry list under one key and did an
unsynchronized GET/SET. Two replicas that loaded the same list each appended
and the later SET dropped the earlier write — the opposite of sharing
nearest-neighbor hits.

Puts (and TTL prune) now go through `WATCH`/`MULTI` optimistic locking with
five retries, then a last-snapshot write that never raises into the request
path. `max_entries` eviction still applies to the merged list. No new
dependency.

Covered by `tests/unit/test_redis_semantic.py`.

### OTel GenAI semantic conventions ([#167](https://github.com/naveenreddyalka/daari/issues/167))

OTel export used to emit ad-hoc `daari.*` attributes with everything
stringified — no `gen_ai.*` names, so daari traces joined nothing in
Langfuse/Grafana/Datadog.

Root spans are now `chat {model}` with `gen_ai.operation.name`, `provider.name`,
`request.model`, `response.model`, `response.finish_reasons`, `usage.*` (real
provider counts only — estimates are flagged `daari.usage_estimated`, never
reported as measurements), and `error.type`. Metrics:
`gen_ai.client.token.usage`, `gen_ai.client.operation.duration`, and for
streams `gen_ai.server.time_to_first_token` / `time_per_output_token`.
daari facts stay under `daari.*`; numbers are numbers. Startup installs OTLP
providers when `OTEL_EXPORTER_OTLP_ENDPOINT` is set and nothing configured
OTel first. Conventions are Development status and may shift.

Covered by `tests/unit/test_otel_genai.py`; wire-verified by
`scripts/smoke_otel_genai.py` against an in-process OTLP collector.

### Live product benchmark ([#189](https://github.com/naveenreddyalka/daari/issues/189))

`scripts/bench.sh` was a curl smoke with UUID prompts — it could not back a
routing or cache-trust claim. `scripts/bench_live.py` now runs the labeled
corpora (`evals/routing/prompts.jsonl`, `evals/cache/verification.jsonl`)
against a hermetic `daari serve` + real Ollama (fresh cold-cache instance per
phase), reports $0-tier rate, routing accuracy, L1 paraphrase retention /
near-miss rejection, p50/p95 per tier, and frontier USD avoided from
provider-reported tokens, and publishes
[developer/resources/benchmarks.md](developer/resources/benchmarks.md) with
commit, hardware, model IDs, and date. Never calls a paid API by default
(`X-Daari-No-Frontier`; expected-L6 rows excluded unless `--allow-frontier`).
Reproduce guide:
[developer/guides/observability/live-benchmark.md](developer/guides/observability/live-benchmark.md).

First honest run found a real trust bug: the #168 lexical verifier is bypassed
on the serve path (router calls `nearest()`, never `get()`), so near-misses
serve from L1 — filed as
[#206](https://github.com/naveenreddyalka/daari/issues/206) (P1).

Pure logic covered by `tests/unit/test_bench_live.py`; the live path runs via
`pytest -m benchmark` or the script itself, skipping cleanly without Ollama.

### L1 verifier restored on the serve path ([#206](https://github.com/naveenreddyalka/daari/issues/206))

The #168 lexical verifier only ran inside `SemanticCache.get()`, but the
draft-band refactor (`779a146`) had switched the router to `nearest()` — so no
live request was ever verified and near-misses served from cache ("15% of 300"
got the answer for "15% of 200"). `nearest_with_source()` now returns the
stored prompt text and both serve paths (non-streaming and streaming) apply
`verify_for_serving()` before serving; a vetoed hit falls back to the draft
band instead. Live bench: near-miss rejection 17% → 100%; retention dips to
61% because the verifier vetoed benign synonym substitutions — recovered in
[#208](https://github.com/naveenreddyalka/daari/issues/208) (SYN 6/6, near-miss
still 18/18).

Covered by `tests/unit/test_l1_verify_serve_path.py` (router-level, both
paths, veto + paraphrase + draft fallback + avoided-counter).

### Competitive comparison bench ([#190](https://github.com/naveenreddyalka/daari/issues/190))

`scripts/bench_compare.py` answers "why daari" with the #189 corpus run three
ways on the same machine: raw Ollama, daari with caches (hermetic cold
daemon), daari with `X-Daari-No-Cache`. Publishes
[developer/resources/benchmark-comparison.md](developer/resources/benchmark-comparison.md)
(linked from the benchmarks page and mkdocs nav) with per-prompt latency,
tier, implied frontier USD (gpt-4o rates priced onto recorded tokens — never
billed), and aggregates: median cache-hit speedup, total USD avoided, $0-tier
rate. Prompt IDs match #189 so rows join. Default run never calls a paid API;
`--live-frontier` exists but is not required to publish.

Pure logic covered by `tests/unit/test_bench_compare.py`; live path via
`pytest -m benchmark` or the script, skipping cleanly without Ollama.

### Client-path live E2E pack ([#191](https://github.com/naveenreddyalka/daari/issues/191))

`tests/integration/test_client_path_live.py` exercises the surfaces an IDE
client actually sends against real Ollama: OpenAI streaming and Anthropic
`/v1/messages` streaming each yield more than one chunk; a vision request on
a text-only stack returns 422; `POST /v1/embeddings` returns a vector whose
length matches the embedder (`nomic-embed-text`). Sampling (`max_tokens`
binds, seed reproduces) stays in `test_sampling_live.py`. The color-conditioned
vision check skips unless a vision-capable model is pulled. Default suite
stays green (`@pytest.mark.integration`).

Note: stock capability defaults tag L5 as `vision` even when L5 is collapsed
onto a text-only 3B — the live 422 test declares the catalog explicitly.

### daari vs LiteLLM ([#214](https://github.com/naveenreddyalka/daari/issues/214))

`scripts/bench_vs_litellm.py` runs the #189 routing corpus through a default
LiteLLM OpenAI-compat proxy (same Ollama, no paid providers) and a hermetic
`daari serve`. Publishes
[developer/resources/benchmark-vs-litellm.md](developer/resources/benchmark-vs-litellm.md)
joined by prompt ID. LiteLLM is not a runtime dependency: skip without it, or
`--spawn` into a throwaway venv. Covered by `tests/unit/test_bench_vs_litellm.py`.

### Load harness ([#215](https://github.com/naveenreddyalka/daari/issues/215))

`scripts/bench_load.py` measures achieved RPS and p50/p95 on a hermetic
`daari serve`: a warmed L0 replay mix, a unique no-cache generate mix
(`max_tokens` capped), and a tool-bearing **agent** mix (G1 / #223) that
reports L0 hit rate and implied frontier input $ avoided. Publishes
[developer/resources/benchmark-load.md](developer/resources/benchmark-load.md)
with commit, hardware, concurrency, RPS, p95, and errors. No vegeta/k6
dependency. Capacity guide now points at the measured page. Covered by
`tests/unit/test_bench_load.py` (reporter + skip).

### OIDC ES256 JWKS ([#151](https://github.com/naveenreddyalka/daari/issues/151))

`verify_oidc_token` dispatches on JWK `kty` (`RSA` → RS256/384/512, `EC` →
ES256/384/512). Unsupported `kty` raises `ValueError` naming the type. JWKS
documents that mix `use: enc` and `use: sig` prefer the signing key. Covered
by `tests/unit/test_oidc_jwks.py`.

### Discussions welcome GTM-6 ([#233](https://github.com/naveenreddyalka/daari/issues/233))

Templates under [gtm/discussions/](gtm/discussions/README.md) (welcome, show-report,
setup-help) plus `gh discussion create` instructions. Welcome thread is
[#238](https://github.com/naveenreddyalka/daari/discussions/238). README and
CONTRIBUTING link Discussions. Do not post a second welcome. Covered by
`tests/unit/test_gtm_discussions.py`.

### OpenRouter gap roadmap (2026-08-26)

Stripe agreed to acquire OpenRouter. Forward plan is
[prd/ROADMAP-v3.md](prd/ROADMAP-v3.md): do not clone the 400-model marketplace;
win agent token economics (G1 prefix cache — exact L0 on identical `tools` +
history; L1 still off) and honor OpenRouter’s `provider` object on L6 (G2/G3).

### OpenRouter L6 slot G3 ([#225](https://github.com/naveenreddyalka/daari/issues/225))

Documented `id: openrouter` slot (`openrouter/auto`, `OPENROUTER_API_KEY`).
Outbound calls send `HTTP-Referer` / `X-Title`. L6 meta has upstream
`cost_usd` vs `daari_cost_usd: 0`. Local `:floor` / `:nitro` aliases pick
the smallest capable or warmest local tier. Live chat test skips without
the key. Covered by `tests/unit/test_openrouter_slot.py`.

### OpenRouter provider object G2 ([#224](https://github.com/naveenreddyalka/daari/issues/224))

OpenAI and Anthropic adapters parse the client `provider` object onto
`InternalRequest`. `zdr: true` with no `frontier.providers[].zdr` slot is
HTTP 400. OpenRouter L6 slots receive the object on the outbound body.
`daari_meta` records `provider_prefs`, `cost_usd`, and `cached_tokens`.
Covered by `tests/unit/test_provider_object.py` (mocked HTTP, no live key).

### Browser extension content script ([#171](https://github.com/naveenreddyalka/daari/issues/171))

MV3 content script + site profiles intercept in-page chat widgets, route to
local daari with `X-Daari-Boundary-Profile`, and fall through when the daemon
is down or the boundary refuses. Popup shows session tier / estimated savings.
Shipped demos: ports 8765 (fintech) and 8766 (docs support). See
`packages/browser-extension/README.md`.

### Cost-of-pass + agent $0-tier G4 ([#243](https://github.com/naveenreddyalka/daari/issues/243))

`scripts/bench_live.py` retries each routing row until the observed tier
matches (or `--cost-of-pass-cap`) and publishes a **Cost of pass** table
(attempts, ms, implied $). A separate tool-bearing corpus
(`evals/routing/agent.jsonl`, AG-01–AG-08) reports the share of agent
prompts that never left the device. Linked from
[developer/guides/observability/live-benchmark.md](developer/guides/observability/live-benchmark.md).
Reporter tests live in `tests/unit/test_bench_live.py` (default suite).

First live run (2026-08-27, Apple M4 Pro, Ollama 0.18.2): **agent $0-tier
100%** of 8 tool-bearing prompts; routing 16/19; cost-of-pass missed GP-10 /
GP-12 / GP-19 at cap 3. Page:
[developer/resources/benchmarks.md](developer/resources/benchmarks.md).

### Availability G5 ([#244](https://github.com/naveenreddyalka/daari/issues/244))

A context-length error on L3 remaps to L4/L5 (then compress+retry L3) and
records `context_length_failover` on the request trace.
`GET /v1/models` (and retrieve) include `capabilities` for local models and
configured L6 slots (`zdr` when the provider is tagged). The live
`max_tokens` check uses `usage.completion_tokens` + `finish_reason` —
supersedes the brittle `"twenty" not in text` assertion that filed
[#213](https://github.com/naveenreddyalka/daari/issues/213) /
[#217](https://github.com/naveenreddyalka/daari/issues/217) /
[#220](https://github.com/naveenreddyalka/daari/issues/220). Covered by
`tests/unit/test_context_length_failover.py`,
`tests/unit/test_models_catalog.py`, `tests/unit/test_max_tokens_bind.py`.

### Agent prefix cache G1 ([#223](https://github.com/naveenreddyalka/daari/issues/223))

ADR-0004 no longer skips L0 on `tools` / tool history. Identical agent
turns hit exact L0 (full messages + tools schema are already in the key);
changing only the last tool result misses. L1 and Lt stay off for agent
turns. Load harness `agent` mix publishes RPS / L0 hit rate / implied
frontier $ on
[developer/resources/benchmark-load.md](developer/resources/benchmark-load.md).

### Settings validate_assignment ([#152](https://github.com/naveenreddyalka/daari/issues/152))

Runtime-mutated settings models (`RoutingSettings`, `FrontierSettings`,
`CacheSettings` + L0/L1, `BoundariesSettings`, `ObservabilitySettings`) use
`validate_assignment` and field constraints (`ge`/`le`, `Literal` modes).
`setattr` of an out-of-range value raises `ValidationError`. Config PATCH
still returns 400 via `daari/config/validate.py`.

### Boundaries B2/B3 + embed B0 ([#172](https://github.com/naveenreddyalka/daari/issues/172))

B0 can cosine-score topics/examples with the L1 embedder and falls back to
lexical matching when embeddings fail. Ambiguous cases take an N-vote local
quorum (B2, `quorum_votes`) and an optional frontier judge (B3) that will not
spend past `frontier_judge_daily_budget_usd`. Enabling B3 without a frontier
warns at startup. Labeled fixtures in `evals/boundaries/fixtures.jsonl` gate
CI on false-refuse = 0. Covered by `tests/unit/test_boundaries.py`.

### Routing eval harness ([#173](https://github.com/naveenreddyalka/daari/issues/173))

Labeled corpus is `evals/routing/prompts.jsonl` (plus agent.jsonl). Live
numbers live on
[developer/resources/benchmarks.md](developer/resources/benchmarks.md).
CI gates $0-tier ≥30% and routing accuracy ≥80% via
`daari.eval.routing_score` (published headline + mocked GP-01–20).
ROADMAP-v2 Phase B “never measured” row is retired. Covered by
`tests/unit/test_routing_score.py`.

### IdP-minted virtual keys ([#176](https://github.com/naveenreddyalka/daari/issues/176))

`enterprise.sso.key_mappings` maps an IdP claim (`groups`, `department`, …)
to budget, RPM, tier cap, team, and boundary profile. First verified SSO
session mints the key; later sessions resync. The key is revoked when the
mapped claim disappears. Unmapped claims use `default_policy` or `403`
(`deny_unmapped`). Audit records include the claim. Documented next to
`daari enterprise bootstrap` in
[developer/guides/configuration/auth-and-keys.md](developer/guides/configuration/auth-and-keys.md).
Covered by `tests/unit/test_sso_key_mappings.py`.

### Multi-window budgets and teams ([#174](https://github.com/naveenreddyalka/daari/issues/174))

Virtual keys store `budget_windows: [{duration, max_usd}]` and optional `team_id`.
A `teams` table holds inherited caps; the tighter of key vs team wins per
duration. `daari keys create --team` / `--window`, `daari keys team-create`,
and `daari report --by-team`. 402s include `reset_at` and `scope`. Flat
`daily_budget_usd` / `monthly_budget_usd` rows migrate to `day`/`month`
windows. Covered by `tests/unit/test_budget_windows.py`,
`tests/unit/test_virtual_key_budgets.py`.

### Lexical synonym allowlist ([#208](https://github.com/naveenreddyalka/daari/issues/208))

`LexicalVerifier` normalizes British/American spelling and a small curated
verb/adj allowlist (fix/resolve, start/launch, create/write, cause/trigger,
fast/quick) before the content-word substitution check. SYN-01–06 retain;
all 18 near-miss rows still veto. Covered by
`tests/unit/test_l1_verification_corpus.py`.

### Stalled auto-merge watch ([#200](https://github.com/naveenreddyalka/daari/issues/200))

<!-- tracking:#200 -->

Conflicted auto-merge PRs never get CI (`DIRTY` / empty checks). AGENTS.md
now requires merging `origin/main` before open and checking
`mergeStateStatus` after `--auto`. `scripts/autodev_pr_watch.py` comments
on the PR and files `auto-dev,regression` once; `autodev-cycle` runs it on
the same 6h schedule (no `CURSOR_API_KEY` required). Covered by
`tests/unit/test_autodev_pr_watch.py`.

### Local watchdog readiness poll ([#181](https://github.com/naveenreddyalka/daari/issues/181))

<!-- tracking:#181 -->

Issue #181 filed false positives: a single 5s `/health` probe marked the
daemon unreachable while the same cycle's Cursor smoke passed once serve
finished booting; a transient Ollama disconnect failed live integration tests
without a retry. `scripts/autodev_local.py` polls `/ready` (then `/health`) with
30s bounded backoff; `autodev-local.sh` kickstarts then waits, and retries
integration tests once after 3s. Covered by `tests/unit/test_autodev_local.py`.

### daari onboard ([#256](https://github.com/naveenreddyalka/daari/issues/256))

<!-- tracking:#256 -->

`daari onboard --yes` is the pip/brew first-run: probe Ollama (print
https://ollama.com/download if down), pull L3 + embed when missing, run
doctor, print `daari serve`. `daari install` still runs `scripts/install.sh`
in a clone and falls back to onboard when that file is absent. Covered by
`tests/unit/test_onboard.py`. Remaining setup train: #257–#261.

### Default model stack ([#258](https://github.com/naveenreddyalka/daari/issues/258))

<!-- tracking:#258 -->

`scripts/install.sh` pulls L3 + `nomic-embed-text` unless `MINIMAL=1`.
`daari install --minimal` / `daari onboard --minimal` skip embed. When L1 is
enabled, `daari doctor` fails if the embedding model is missing. Covered by
`tests/test_doctor.py` and `tests/unit/test_install_default_stack.py`.

### Install CI gate ([#257](https://github.com/naveenreddyalka/daari/issues/257))

<!-- tracking:#257 -->

The `install` GitHub Actions job runs `RUN_DOCTOR=0 ./scripts/install.sh` on a
fresh checkout (no Ollama, no model pulls) and asserts `.venv/bin/daari --help`.
`tests/unit/test_install_sh.py` execs the script with a fake `python3.12` /
`ollama` and requires the job to stay in `ci.yml`. Doctor required checks
remain in `tests/test_doctor.py` (already on the `test` job).

### Cursor tunnel one-liner ([#259](https://github.com/naveenreddyalka/daari/issues/259))

<!-- tracking:#259 -->

`daari setup cursor --tunnel --yes --daemonize` starts `daari serve` if
`/health` is down, opens cloudflared, writes the public `/v1` URL into
Cursor, and returns without waiting on the tunnel. Missing `cloudflared`
prints `brew install cloudflared`. `scripts/tunnel.sh --setup-cursor`
delegates to the same command. Covered by
`tests/unit/test_cursor_oneclick.py`.

### User service install ([#260](https://github.com/naveenreddyalka/daari/issues/260))

<!-- tracking:#260 -->

`daari service install` writes a user systemd unit (`~/.config/systemd/user/daari.service`)
or launchd plist (`~/Library/LaunchAgents/com.daari.gateway.plist`). Logs go to
`~/.daari/serve.log`. `status` / `uninstall` operate on those files only — CI
does not start a real service. Native Windows is refused with a WSL pointer
(#261). Covered by `tests/unit/test_service.py`.

### Windows / WSL first-run ([#261](https://github.com/naveenreddyalka/daari/issues/261))

<!-- tracking:#261 -->

Honest Windows path is WSL2. `docs/developer/get-started/install-windows.md`
and `scripts/install.ps1` install via pip inside WSL and run
`daari onboard --yes`. They do not claim a native-Windows daemon.
Covered by `tests/unit/test_install_windows.py`.

### Onboard --serve ([#268](https://github.com/naveenreddyalka/daari/issues/268))

<!-- tracking:#268 -->

`daari onboard --yes --serve` starts the daemon in the background after a
successful first-run (`ensure_local_daemon`) and prints the `/v1` URL plus
`GET /ready`. Serve is skipped when Ollama is down. Default remains
`--no-serve`. Covered by `tests/unit/test_onboard.py`.

### Stale agent:working sweep ([#272](https://github.com/naveenreddyalka/daari/issues/272))

<!-- tracking:#272 -->

A dev-cycle agent that dies mid-issue leaves `agent:working` behind, and the
picker skips the issue forever. `scripts/autodev_pr_watch.py` now sweeps the
label from open issues untouched for 24h with no open PR referencing them
(branch `autodev/<n>-` or `#<n>` in the PR title/body), leaving a marker
comment. Runs in the existing `stall-watch` job. Covered by
`tests/unit/test_autodev_pr_watch.py`.

### Relicense to Apache 2.0 ([#227](https://github.com/naveenreddyalka/daari/issues/227))

<!-- tracking:#227 -->

Human decision: whole tree Apache 2.0, not the NC/fleet hybrid. Recorded in
[ADR-0016](adr/0016-apache-2-relicense.md). Public copy, PyPI classifier, and
Homebrew `license` match. v1.3.0 as tagged stays PolyForm NC.

### Agent prefix L1 ([#269](https://github.com/naveenreddyalka/daari/issues/269))

<!-- tracking:#269 -->

G1b turns L1 back on for agent turns, but only over the **stable prefix**
(system + tools + history minus trailing `tool` results). The trailing tool
results are hashed into the L1 lookup context, so an identical prefix with a
different last tool result can never serve the previous answer; an identical
prefix and tool result can hit L0 or prefix-L1 (`nearest_agent_prefix` /
`put_agent_prefix` on `SemanticCache`). Turns that emit tool calls are
still never stored as answers. ADR-0004 amended. Covered by
`tests/integration/test_agent_prefix_l1.py`.

### Service install --now ([#270](https://github.com/naveenreddyalka/daari/issues/270))

<!-- tracking:#270 -->

`daari service install --now` writes the same user unit as S5 and then enables
and starts it (`systemctl --user daemon-reload` + `enable --now`, or
`launchctl load -w <plist>`). `daari service uninstall --now` disables/unloads
before removing the file. Commands go through an injectable `runner`
(`default_runner`), so tests never touch a real service manager; a non-zero
exit raises `ServiceCommandError` and the CLI exits 1. Without `--now`
behavior is unchanged. Covered by `tests/unit/test_service.py`.

### OpenAI-compat local backend kind ([#275](https://github.com/naveenreddyalka/daari/issues/275))

<!-- tracking:#275 -->

`routing.local_pool.backends[].kind: openai` binds an OpenAI-compat executor
(`POST /v1/chat/completions`, stream converted to Ollama events) and probes
`GET /v1/models`. The slot `model` is sent to the server; capability tags on
that name apply the same as Ollama models. Failures trip the existing circuit
breaker. Covered by `tests/unit/test_openai_executor.py` and
`tests/unit/test_local_pool.py`.

### SSE keepalive heartbeat on streaming routes ([#276](https://github.com/naveenreddyalka/daari/issues/276))

<!-- tracking:#276 -->

`server.sse_keepalive_seconds` (default 10, `0` disables) drives a shared
`stream_with_keepalive()` helper that emits SSE comment frames (`: keepalive`)
while waiting for the first model chunk on `/v1/chat/completions`,
`/v1/messages`, `/v1/responses`, and the Ollama NDJSON facade (blank-line
no-op). Keepalives stop after the first upstream chunk. Covered by
`tests/unit/test_streaming_keepalive.py` and keepalive integration cases in
`tests/integration/test_gateway_flow.py`.

### Backlog picker off the search index ([#291](https://github.com/naveenreddyalka/daari/issues/291))

<!-- tracking:#291 -->

`scripts/autodev_backlog.py` picks the next `auto-dev` issue (`--pick`) or
lists all eligible ones (`--list`) through the GraphQL **repository
connection** only — never `search(` — because GitHub's search index lagged the
repository on 2026-08-30 and the dev cycle silently exited on a "empty"
backlog. Pick rules match AGENTS.md: P1 > P2 > P3, oldest first, skipping
`agent:working` and issues with an open linked PR (shared matcher from
`autodev_pr_watch.py`). The `autodev.yml` prompt now calls the script (edit
authorized by #291), `autodev-local.sh` regression dedupe uses a
repository-connection query with exact-title matching, and the surviving
search-backed callsites in `autodev_pr_watch.py` carry audit comments
explaining why their failure modes are safe. Covered by
`tests/unit/test_autodev_backlog.py`.

### MCP tool governance ([#277](https://github.com/naveenreddyalka/daari/issues/277))

<!-- tracking:#277 -->

`daari/gateway/mcp_policy.py` resolves a glob-style `allow` / `deny` tool
policy per caller: `integrations.mcp_policy` (global default, governs the
master key and open installs too) → `integrations.mcp_team_policies[<team>]`
→ the virtual key's `metadata.mcp`. Denies accumulate, the narrowest `allow`
wins, deny beats allow. `POST /mcp` returns JSON-RPC error `-32003` for a
denied `tools/call`, the legacy `/v1/mcp/query` returns HTTP 403
(`MCP_ERR_TOOL_DENIED`), and `tools/list` on both routes is filtered to the
caller's allowed tools. Every ingress `tools/call` — allowed or denied —
writes an `mcp.tools/call` row to the enterprise audit log (key/team, tool,
decision, transport) and never the arguments. The egress client sends
`Mcp-Method` / `Mcp-Name` (MCP 2026-07-28) on outbound requests; the ingress
honours the same headers for policy when a client supplies them. Covered by
`tests/unit/test_mcp_policy.py`, `tests/integration/test_mcp_governance.py`
and an egress header case in `tests/unit/test_mcp_egress.py`.

### Claude Desktop one-click setup recipe ([#279](https://github.com/naveenreddyalka/daari/issues/279))

<!-- tracking:#279 -->

`daari setup claude-desktop [--dry-run] [--force]` (`daari/clients/claude_desktop/recipe.py`)
writes a Claude Desktop third-party-inference configuration into the app's
saved-configuration library (`~/Library/Application Support/Claude-3p/configLibrary/daari.json`
on macOS; `%LOCALAPPDATA%` / `~/.config` equivalents elsewhere) using the
documented flat keys: `inferenceProvider=gateway`, `inferenceGatewayBaseUrl`
(server root — the app appends `/v1/messages`), `inferenceGatewayApiKey`,
`inferenceGatewayAuthScheme=x-api-key`, and a pinned `inferenceModels` entry
for `daari`. Backup + `daari setup --undo claude-desktop` restore (or removal
when the recipe created the file), idempotent apply, registered in
`default_registry()` so `daari setup all` includes it and skips cleanly when
Claude Desktop is not installed. Docs: `docs/developer/guides/clients/claude-desktop.md`
(manual Import-configuration fallback + MDM note), cross-linked from the MCP
guide. Covered by `tests/unit/test_claude_desktop_recipe.py`.

### Cost-split and savings response headers ([#278](https://github.com/naveenreddyalka/daari/issues/278))

<!-- tracking:#278 -->

`daari/gateway/cost_headers.py` puts `x-daari-response-cost` (USD spent; `0`
for every local tier, provider `usage.cost` or `pricing.models` × tokens for
L6), `x-daari-response-cost-avoided` (frontier-implied USD for a $0 serve, on
the `daari report` chars/4 × `usage.frontier_price_per_1k_tokens` basis),
`x-daari-tier` and `x-daari-cache` (`hit|miss|draft`) on every non-streaming
`/v1/chat/completions` and `/v1/messages` response. `DaariMeta.draft` now
records L1 draft injection so the cache header can say `draft`. Streams get
tier/cache through a `StreamOutcome` the router fills before its first chunk
and a `DeferredHeadersStreamingResponse` that holds the HTTP start line until
that chunk (or the keepalive frame) is ready; cost headers are never sent on
streams. Contract documented in `docs/developer/reference/headers.md`.
Covered by `tests/unit/test_cost_headers.py` and
`tests/integration/test_cost_headers.py`.

### Honor reasoning_effort ([#297](https://github.com/naveenreddyalka/daari/issues/297))

<!-- tracking:#297 -->

`ChatCompletionRequest.reasoning_effort` is declared (no longer dropped by
`extra="ignore"`). `SamplingParams` carries it to frontier via
`openai_payload()`, and maps it to Ollama's top-level `think`
(`minimal` → omit; `low`/`medium`/`high` → same) when the local model name
looks thinking-capable (`gpt-oss`, `qwen3`, `thinking`, `deepseek-r1`);
other models ignore it without error. Optional
`routing.reasoning_effort_escalation` (default false) lets `high` mark the
profile complex and floor tier selection at L4. `daari_meta.reasoning_effort`
and the profile trace step record the value. Covered by
`tests/unit/test_reasoning_effort.py`, `tests/unit/test_sampling_params.py`,
and cases in `tests/integration/test_gateway_flow.py`.

### Stall classification for action_required / suppressed CI ([#294](https://github.com/naveenreddyalka/daari/issues/294))

<!-- tracking:#294 -->

`scripts/autodev_pr_watch.py` now inspects Actions workflow runs for the PR
head SHA when auto-merge is enabled and the check rollup is empty, and
classifies the stall as `conflict` (`DIRTY` / `mergeable=CONFLICTING`),
`awaiting-approval` (latest run `conclusion=action_required`),
`no-ci-triggered` (no runs for the SHA — typical of `GITHUB_TOKEN`-authored
PRs), or `unknown`. The filed issue/comment body states the classification
and the matching remedy (merge main; Approve and run with run URL;
close/reopen or different token). Marker `<!-- autodev-pr-stall -->` and
conflict-path merge-main guidance are unchanged. Covered by
`tests/unit/test_autodev_pr_watch.py`.

### Upgrade and config migration guide ([#287](https://github.com/naveenreddyalka/daari/issues/287))

<!-- tracking:#287 -->

`docs/developer/guides/operations/upgrade.md` (nav: Operations) is the
operator runbook for moving a fleet N → N+1: pip / Homebrew / Docker / Helm
(`helm upgrade --atomic`) steps with the restart each needs, the config
compatibility policy, the per-store survival table for `~/.daari/`
(diskcache/Redis L0+L1 disposable and version-agnostic; `.sqlite3` ledgers,
virtual keys, audit durable with additive in-place migrations; Postgres
create-if-missing only), rollback, and fleet ordering (gateway first; the
HMAC-signed policy bundle has no schema version and laptops ignore unknown
keys, so skew is tolerated both ways). Config claims are pinned by three new
tests in `tests/unit/test_settings.py`: unknown top-level YAML section fails
`Settings.load()` (`BaseSettings` `extra="forbid"`), unknown nested key is
ignored, wrong type fails. Cross-linked from `capacity-helm.md`.

### Secret references for provider and org keys ([#288](https://github.com/naveenreddyalka/daari/issues/288))

<!-- tracking:#288 -->

Secret-bearing config values accept `secret://` URIs resolved once at daemon
startup: `secret://env-file/<path>#<KEY>`, `secret://exec/<command>` (covers
`op`/`vault`/`aws` CLIs), and `secret://keychain/<service>/<account>` (macOS
`security`, Linux `secret-tool`) — all shell-outs, no new runtime dependency.
Resolution lives in `daari/security/secret_refs.py`, is wired into
`create_app()` (fatal on failure, message names the ref and config path, never
the value), and registers resolved values so `log_gateway_event()` redacts
them. `daari doctor` gains a `secret_refs` check verifying every configured
ref resolves. Plain strings unchanged. Covered by
`tests/unit/test_secret_refs.py` and `tests/test_doctor.py`.

### Signed ghcr images with SBOM and provenance ([#295](https://github.com/naveenreddyalka/daari/issues/295))

<!-- tracking:#295 -->

`.github/workflows/docker.yml` (edit authorized by #295) now signs every image
pushed on `main`/`v*` with cosign keyless (GitHub OIDC; `id-token: write`
scoped to the build job only, signing by digest so all tags are covered) and
attaches a Syft SBOM plus SLSA provenance via `docker/build-push-action`
(`sbom: true`, `provenance: true`). PR builds still build without pushing and
skip signing. Verify instructions (`cosign verify` with the expected identity
and issuer, SBOM/provenance inspection) live in the docker-compose operations
guide. Covered by `tests/unit/test_docker_supply_chain.py`.

### MCP Tasks extension ([#289](https://github.com/naveenreddyalka/daari/issues/289))

<!-- tracking:#289 -->

`POST /mcp` advertises `io.modelcontextprotocol/tasks` on protocol
`2026-07-28+`. Clients that opt in via `_meta` get a `taskId` for eligible
long-running `tools/call`s (`route` by default, or all tools when
`threshold_ms > 0`); `tasks/get` / `tasks/update` / `tasks/cancel` poll and
cooperatively cancel. Non-opt-in callers keep blocking behavior. Task state
lives in-process with a diskcache directory (`integrations.mcp_tasks.path`).
Governance audits still run before task creation. Docs:
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_tasks.py`.

### `daari service restart` + Cursor tunnel hint label fix ([#323](https://github.com/naveenreddyalka/daari/issues/323))

<!-- tracking:#323 -->

`daari service restart` (`restart_service()` in `daari/setup/service.py`) runs
`systemctl --user restart daari.service` on Linux and
`launchctl kickstart -k gui/<uid>/com.daari.gateway` on macOS, refuses native
Windows like its siblings, and raises `ServiceNotInstalledError` (CLI exit 1
with the install hint) when no unit/plist exists. The `daari setup cursor
--secure` post-key message used to name `com.daari.serve` — the dev-watchdog
plist in `scripts/launchd/`, not the user service — and now says
`daari service restart` via `restart_hint()`. Docs: install stay-up section,
upgrade guide restart steps, CLI reference row, AUTOMATION.md label note.
Covered by `tests/unit/test_service.py` (`TestRestart`, CLI cases) and
`test_setup_cursor_secure_hint_points_at_service_restart`.

### Shadow evals for tier decisions ([#318](https://github.com/naveenreddyalka/daari/issues/318))

<!-- tracking:#318 -->

`routing.shadow_sample_rate` (default 0) samples responses served by a local
tier (not cache hits, not tool flows) and replays them in a background task at
`routing.shadow_compare_tier` — empty = highest configured local tier, `L6`
only while `routing.shadow_daily_usd > 0` (in-memory daily estimate via
`cost_usd`, never the ledger). Answer similarity uses the L1 shadow-check
embedder/cosine path; `FeedbackStore.record_tier_shadow` / `tier_shadow_stats`
(new `tier_shadow_checks` table, additive) give per-category samples, agree
rate, divergence rate, compare/served tier counts. Replays are executor-only:
no cache write, no ledger row, no learned-routing outcome; served responses are
never delayed or altered. Surfaced in `daari learn stats` ("Tier divergence"),
`daari report` + `/v1/daari/report` (`tier_divergence`),
`/v1/daari/learn/stats` (`tier_shadow`), Prometheus
`daari_tier_shadow_samples_total{agreed}`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_tier_shadow.py` and
`test_shadow_sampled_tier_decision_records_divergence` in the gateway flow suite.

### MCP guardrails on tools/call arguments and results ([#317](https://github.com/naveenreddyalka/daari/issues/317))

<!-- tracking:#317 -->

`integrations.mcp_guardrails` (same `GuardrailSettings` shape as chat, off by
default) feeds a `GuardrailEngine` through `daari/gateway/mcp_guardrails.py`.
`input_rules` run over flattened `tools/call` arguments before execution;
`output_rules` run over every text item of the result after, including task
results before they are stored. An input trip is JSON-RPC `-32003` with
`data.{tool,rule,direction}` on `/mcp` and HTTP 403 `MCP_ERR_GUARDRAIL_BLOCKED`
on `/v1/mcp/query`; an output block swaps the result for `block_message`
(`isError: true`), redact rewrites in place. The egress client checks outbound
arguments before posting and scrubs inbound results. Every trip writes an
`mcp.guardrail` audit row (tool, rule, direction, action, transport — never the
payload). `GuardrailEngine` gained `check_input_text` / `check_output_text`
so chat and MCP share one rule evaluator. Docs:
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_guardrails.py` and
`tests/integration/test_mcp_guardrails.py`.

### Streaming usage accounting counts once ([#320](https://github.com/naveenreddyalka/daari/issues/320))

**Status:** Done (2026-09-02). Locked the "one ledger row per streamed request"
contract with `tests/integration/test_streaming_usage.py` across the OpenAI SSE
path, `/v1/messages`, the `/api/chat` NDJSON facade, and client cancellation,
for backends that report usage on a final chunk, as running totals, or not at
all. Defects the tests surfaced and fixed: streamed `/v1/messages` never wrote a
ledger row (or a metrics sample) and emitted chars/4 usage even when Ollama
reported real counts; `OpenAICompatExecutor.stream` dropped the `usage` block
(and never asked for it — now sends `stream_options.include_usage`); the Ollama
facade's final line hard-coded `prompt_eval_count`/`eval_count` to 0; and the
OpenAI stream's client-visible `usage` chunk ignored reported counts. Running
totals are handled by keeping the last report, never summing. Docs:
[savings-report.md](developer/guides/observability/savings-report.md).

### Budget-remaining response headers ([#319](https://github.com/naveenreddyalka/daari/issues/319))

<!-- tracking:#319 -->

`daari/auth/budgets.py` gained `WindowStatus` / `budget_status` /
`tightest_window` / `reset_epoch` / `window_header_label`
(`first_exceeded_window` now builds on them). The auth middleware evaluates
every effective key+team window once per request and, for virtual keys with at
least one budget, adds `x-daari-budget-remaining` / `-limit` / `-window`
(`1d`, `1mo`, `7d`, `12h`) / `-reset` (epoch seconds = `reset_at`) / `-scope`
(`key`|`team`) for the window with the least USD left — on every 2xx, streams
included. The budget-exhausted `402` keeps its body and status (pinned since
#174/#158) and now carries the same headers with remaining `0` plus
`Retry-After` until reset. No budget ⇒ no headers; master key unchanged.
Rendering lives in `daari/gateway/budget_headers.py` next to the #308 cost
headers (shared `usd_string`). Docs: headers reference "Budget headers",
budgets-frontier guide. Covered by `tests/unit/test_budget_headers.py` and the
`test_budget_headers_*` / `test_no_budget_means_no_budget_headers` cases in
the gateway flow suite.

### `secret://oauth` resolver — client-credentials upstream auth ([#321](https://github.com/naveenreddyalka/daari/issues/321))

**Status:** Done (2026-09-02). New `secret://oauth/<token-url>?client_id=…&client_secret=<secret-ref>`
scheme in `daari/security/secret_refs.py` performs an RFC 6749
client-credentials grant (HTTP Basic by default, `auth=post` optional; `scope`,
`audience`, `resource` passthrough) and caches the access token until
`expires_in` minus `refresh_margin` (default 60s), serialising concurrent
refreshes behind one lock. The client secret must itself be an
env-file/exec/keychain ref — inline secrets are rejected. Tokens resolve to a
`RefreshableSecret` (`str` subclass carrying its ref) so the values written
into settings stay plain strings everywhere; `current_secret()` re-mints on
read and is wired into `ProviderSlot.pick_key` (every L6 attempt) and the org
cache/learning clients' bearer headers. A failed refresh raises
`SecretRefError` naming the endpoint (never the secret) and the frontier pool
fails over instead of sending a stale token. No new dependency (httpx already
in tree). Docs: [auth-and-keys.md](developer/guides/configuration/auth-and-keys.md#oauth-client-credentials-secretoauth).
Covered by `tests/unit/test_secret_refs_oauth.py`.

### Virtual key expiry (`expires_at` + SSO `key_ttl`) ([#331](https://github.com/naveenreddyalka/daari/issues/331))

<!-- tracking:#331 -->
**Status:** Done (2026-09-03). Virtual keys gain an additive `expires_at` column
(NULL = never; existing keys unaffected). `daari keys create --expires 30d|12h|ISO`
sets it; `keys list` shows expiry and `active` / `expired` / `revoked`. Auth
rejects expired keys with 401 `key_expired` (distinct from invalid/revoked) and
writes `auth.key_expired`. SSO `key_policy.key_ttl` mints a TTL; `find_sso_key`
treats an expired SSO key as absent so the next login remints. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_key_expiry.py`.

### Issue auto-labeler — intended labels applied at filing time ([#330](https://github.com/naveenreddyalka/daari/issues/330))

**Status:** Done (2026-09-03). `scripts/apply_intended_labels.py` parses the
`**Intended labels:**` first line of an issue body, intersects it with a hard
allowlist (`auto-dev`, `P1`–`P3`, `bug`, `regression`, `documentation`,
`enhancement` — never `agent:working`) and adds the missing ones via
`gh api`; it never creates labels and is idempotent. The explicitly authorized
`.github/workflows/issue-labeler.yml` runs it on `issues: opened, edited` with
`issues: write` as its only permission. Removes the last recurring human step
in the dev loop: prd-cycle refills are pickable by `autodev_backlog.py` the
moment they are filed. Docs: [AUTOMATION.md](AUTOMATION.md#issue-labels).
Covered by `tests/unit/test_apply_intended_labels.py` (parser, allowlist,
idempotence, CLI, workflow shape).

### Budget alert webhooks at soft thresholds ([#333](https://github.com/naveenreddyalka/daari/issues/333))

<!-- tracking:#333 -->
**Status:** Done (2026-09-03). `alerts.budget_webhook_url` + `budget_thresholds`
(default `[0.8, 1.0]`) POST a JSON payload when a request pushes a key/team
window across a ratio. Delivery is a background task; failures log
`budget.alert_failed` and never delay the response. In-memory dedupe per
`(scope, id, window, threshold, reset_epoch)` until reset (multi-replica
caveat documented). Audit `budget.alert`; Prometheus
`daari_budget_alerts_total{scope,threshold}`. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#operator-alerts).
Covered by `tests/unit/test_budget_alerts.py`.

### Retention policy and prune for traces, ledger, audit, shadow, tasks ([#332](https://github.com/naveenreddyalka/daari/issues/332))

<!-- tracking:#332 -->
**Status:** Done (2026-09-03). `observability.retention.{traces,ledger,audit,shadow,tasks}_days`
defaults to 0 (keep forever). `daari prune [--dry-run]` and a daily
`daari serve` background sweep delete older rows on SQLite and Postgres
(traces + ledger). Audit prune writes a `retention.prune` summary row after
the delete. Sweep failures log `retention.sweep_failed` and never raise.
Docs: [traces-stats.md](developer/guides/observability/traces-stats.md),
[upgrade.md](developer/guides/operations/upgrade.md). Covered by
`tests/unit/test_retention.py`.

### Draft v1.4.0 release notes and version bump ([#334](https://github.com/naveenreddyalka/daari/issues/334))

<!-- tracking:#334 -->
**Status:** Done (2026-09-03). Prep-only release package: `docs/RELEASE-v1.4.0.md`
(Apache 2.0 + cosign/SBOM lead, human tag/release steps at top, upgrade notes
→ [upgrade.md](developer/guides/operations/upgrade.md) #316), `pyproject.toml` /
`daari.__version__` / README / CHANGELOG bumped to **1.4.0**, `docs/RELEASING.md`
verified against `docker.yml` cosign + SBOM + provenance. **No** git tag, GitHub
release, or PyPI/ghcr publish from the agent. Covered by
`tests/unit/test_release_v140_prep.py`.

### Skip human-gated stall re-picks ([#342](https://github.com/naveenreddyalka/daari/issues/342))

<!-- tracking:#342 -->
**Status:** Done (2026-09-06). Stall findings comments carry
`<!-- autodev-blocked: <classification> run=<id> -->` (helpers in
`scripts/autodev_pr_watch.py`). `scripts/autodev_backlog.py::pick` skips
issues whose body has `autodev-pr-stall` when the latest blocked marker
matches the referenced PR's current fingerprint; a new CI run, cleared
block, or closed/merged PR re-eligibilizes the issue. At most one
findings comment per distinct fingerprint (`post_blocked_findings_if_new`).
Covered by `tests/unit/test_autodev_backlog.py` and
`tests/unit/test_autodev_pr_watch.py`.

### Opt-in budget window rollover ([#344](https://github.com/naveenreddyalka/daari/issues/344))

<!-- tracking:#344 -->
**Status:** Done (2026-09-06). Per-window `rollover: true` (default off) carries
unused headroom into the next period's effective limit, capped at
`rollover_cap_multiple` (default 2×). Carry is persisted on
`budget_window_state` in the SQLite and Postgres usage ledgers. Headers, 402
bodies, and budget alert webhooks use the effective limit. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_budget_rollover.py`.

### Audit log list and JSONL export ([#345](https://github.com/naveenreddyalka/daari/issues/345))

<!-- tracking:#345 -->
**Status:** Done (2026-09-06). `daari audit list` (`--limit`/`--actor`/
`--action` prefix/`--since`/`--json`) and `daari audit export --format jsonl`
stream newest-first rows from `enterprise.audit_path` in seq batches. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_audit_cli.py`.

### Shipped pricing and capability tables for the September 2026 frontier lineup ([#355](https://github.com/naveenreddyalka/daari/issues/355))

<!-- tracking:#355 -->
**Status:** Done (2026-09-07). Default `pricing.models` now includes Claude
Fable 5.1 ($10/$50, cache $0.25), Opus 5, Sonnet 5, Haiku 4.5, GPT-6 Astra
($10/$50, cache $1), the GPT-5.6 family (Sol promo through 2026-11-30), and
Gemini 3.8 Flash intro rate ($0.75/$3.75, cache $0.075 through 2026-12-31).
Dated and vendor-prefixed ids (`claude-fable-5-1-20260901`,
`anthropic.claude-fable-5-1`) resolve via longest key. Known frontier
capabilities advertise tools/json/vision/long_context. GPT-6 Astra's >272K
input surcharge is documented as out of scope. Existing 2024 entries are
unchanged. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#shipped-list-prices-captured-2026-09-07).
Covered by `tests/unit/test_token_accounting.py` and
`tests/unit/test_capabilities.py`.

### Session affinity across tool-turn continuations ([#356](https://github.com/naveenreddyalka/daari/issues/356))

<!-- tracking:#356 -->
**Status:** Done (2026-09-07). `routing.session_affinity` (default off) pins the
served tier for a session. Tool-result continuations and an unchanged user-turn
prefix replay the pin; a new human turn re-routes. Session key is
`X-Daari-Session` or OpenAI `user`, else a conversation-prefix hash, with
`routing.session_affinity_ttl_seconds` (default 1800). Tier cap, an open
circuit, a down model, confidence escalation, and context-length failover
override the pin (`session_pin` / `session_pin_override`). Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#session-affinity).
Covered by `tests/unit/test_session_affinity.py` and
`tests/integration/test_gateway_flow.py`.

### Stall escalation for a stuck agent loop ([#357](https://github.com/naveenreddyalka/daari/issues/357))

<!-- tracking:#357 -->
**Status:** Done (2026-09-07). `routing.stall_escalation` (default off; repeats
3, window 6) reads the request's tool history only. N identical calls (name +
normalized arguments) in the last window, or N consecutive error tool results,
bump the heuristic tier by one. `X-Daari-Tier-Cap` and
`routing.max_tier_for_chat` still win. Logged as `stall_escalation` with
pattern and count. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#stall-escalation).
Covered by `tests/unit/test_stall.py` and
`tests/integration/test_gateway_flow.py`.

### MCP egress follows tools/list nextCursor ([#358](https://github.com/naveenreddyalka/daari/issues/358))

<!-- tracking:#358 -->
**Status:** Done (2026-09-07). Egress `tools/list` follows `nextCursor` until
absent, aggregates tools in first-seen order, and de-duplicates by name.
A page cap (20) and a 15s listing timeout stop an infinite-cursor upstream.
Single-page servers are unchanged. Guardrail result checks see the aggregated
catalog. Covered by `tests/unit/test_mcp_egress.py`.

### ChatGPT Desktop via Ollama facade generate/embed ([#343](https://github.com/naveenreddyalka/daari/issues/343))

<!-- tracking:#343 -->
**Status:** Done (2026-09-06). Ollama facade gains `/api/generate`
(stream NDJSON + non-stream, same router/ledger path as `/api/chat`) and
`/api/embed` + legacy `/api/embeddings` (shared `embeddings_api` helper with
`/v1/embeddings`). Unknown Ollama 0.34 fields are ignored (`extra="ignore"`).
Recipe: [chatgpt-desktop.md](developer/guides/clients/chatgpt-desktop.md)
(11435 vs 11434). Covered by `tests/integration/test_ollama_compat.py`.

### PR-watch auto-drain of BEHIND auto-merge PRs ([#368](https://github.com/naveenreddyalka/daari/issues/368))

<!-- tracking:#368 -->
**Status:** Done (2026-09-08). `scripts/autodev_pr_watch.py` merges `origin/main`
into `BEHIND` auto-merge PRs (keep-both `docs/TRACKING.md`), skips a second
attempt after a failed push marker, and approves first-party
`action_required` workflow runs. `autodev.yml` uses `AUTODEV_GH_TOKEN` when
set so new PRs are not attributed to `github-actions[bot]` (GitHub's
2026-06-11 bot-PR approval gate has no repo-level opt-out). Covered by
`tests/unit/test_autodev_pr_watch.py` and `tests/unit/test_autodev_backlog.py`.

### Pre-dispatch context-window escalation ([#385](https://github.com/naveenreddyalka/daari/issues/385))

<!-- tracking:#385 -->
**Status:** Done (2026-09-09). `routing.context_window_escalation` (default on)
compares `prompt_tokens_est` to per-tier `routing.context_windows` × buffer
0.95 and picks the cheapest higher local tier that fits before the first hop.
Unknown windows are left alone; `X-Daari-Tier-Cap` still wins. Trace/event
`context_window_escalation`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#context-window-escalation).
Covered by `tests/unit/test_context_window.py`.

### OpenRouter cost_tier body mapping ([#388](https://github.com/naveenreddyalka/daari/issues/388))

<!-- tracking:#388 -->
**Status:** Done (2026-09-09). OpenAI / Anthropic / Responses accept `cost_tier`
and `plugins: [{id: "auto-router", cost_tier}]`. Map `low`→L3, `medium`→L4,
`high`→L5, `xhigh`/`max`→L6 onto `meta.tier_cap`. `X-Daari-Tier-Cap` wins;
unknown values log `cost_tier_ignored`. Anthropic now also reads the header.
Docs: [routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_cost_tier.py` and `tests/integration/test_gateway_flow.py`.

### Vision hop for tool-result images ([#397](https://github.com/naveenreddyalka/daari/issues/397))

<!-- tracking:#397 -->
**Status:** Done (2026-09-09). Anthropic `tool_result` image blocks populate
`Message.images` (OpenAI `role=tool` parts already did). `required_capabilities`
then requires `vision` and the existing catalog filter hops off text-only L3.
Event `modality_escalation`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_multimodal.py` and `tests/integration/test_anthropic_tools.py`.

### Honor response_format json_schema ([#398](https://github.com/naveenreddyalka/daari/issues/398))

<!-- tracking:#398 -->
**Status:** Done (2026-09-09). `type: json_schema` is stored on `SamplingParams`
and passed to Ollama as `format` (the schema object) and to OpenAI-compat as
`response_format`. Requires the `json` capability like `json_object`.
Malformed schemas log `json_schema_ignored` and are dropped. Covered by
`tests/unit/test_sampling_params.py`.

<!-- tracking-append: add the next ### section above ### Docs: spend export --tier filter ([#825](https://github.com/naveenreddyalka/daari/issues/825))

<!-- tracking:#825 -->
**Status:** Done (2026-09-20). Chargeback guide documents `daari spend export
--tier` with `asr` / `embed` examples. Covered by
`tests/unit/test_chargeback_docs.py`.

<!-- tracking-append: add the next ### section above ### Cache invalidate --help documents --token ([#826](https://github.com/naveenreddyalka/daari/issues/826))

<!-- tracking:#826 -->
**Status:** Done (2026-09-20). CLI help contract asserts `daari cache invalidate
--help` mentions `--token` for SSO daemon auth. Covered by
`tests/unit/test_cache_invalidate_cli_help.py`.

### Docs: cache invalidate --token ([#828](https://github.com/naveenreddyalka/daari/issues/828))

<!-- tracking:#828 -->
**Status:** Done (2026-09-20). `cli.md` and org-cache guide document
`cache invalidate --token` for SSO/master Bearer. Covered by
`tests/unit/test_cache_invalidate_docs.py`.

### Unit tests for ASR frontier_fallback findings ([#834](https://github.com/naveenreddyalka/daari/issues/834))

<!-- tracking:#834 -->
**Status:** Done (2026-09-20). Direct unit coverage for
`asr_frontier_fallback_findings`. Covered by
`tests/unit/test_config_validate.py`.

## How to update; on conflict keep both -->

### Budget alert fleet dedupe via Redis ([#369](https://github.com/naveenreddyalka/daari/issues/369))

<!-- tracking:#369 -->
**Status:** Done (2026-09-08). When `cache.backend=redis`, `BudgetAlerter`
claims each `(scope, id, window, threshold, reset_epoch)` crossing with
`SET NX EX` (TTL through window reset) before the webhook POST, so replicas
notify once. No Redis keeps the in-process `_seen` path. Redis errors still
deliver and log `budget.alert_dedupe_degraded`. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#operator-alerts).
Covered by `tests/unit/test_budget_alerts.py`.

### Subtask/phase routing from tool history ([#374](https://github.com/naveenreddyalka/daari/issues/374))

<!-- tracking:#374 -->
**Status:** Done (2026-09-09). `routing.phase_routing` (default off; window 6)
classifies the last N tool-call names as explore / implement / verify and
applies a configurable tier delta (defaults `explore: -1`, floor L3;
`implement`/`verify: 0`). Stall escalation beats a phase downgrade; session
affinity pins the phase-adjusted served tier; `X-Daari-Tier-Cap` and
`routing.max_tier_for_chat` still cap. Trace/event `phase_route`. Non-agent
requests are unchanged. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#phase-routing).
Covered by `tests/unit/test_phase_routing.py` and
`tests/integration/test_gateway_flow.py`.

### Incremental streaming output guardrails ([#375](https://github.com/naveenreddyalka/daari/issues/375))

<!-- tracking:#375 -->
**Status:** Done (2026-09-09). `guardrails.stream_mode` (`buffered` default |
`incremental`) with `stream_holdback_chars` (default 256). Incremental mode
scans SSE deltas through a holdback window so secrets spanning chunks never
leak, keeps L6 frontier relay eligible, records hits like the buffered path,
and caches only scanned text. Tool-call streams stay exempt. Docs:
[guardrails.md](developer/guides/features/guardrails.md). Covered by
`tests/unit/test_stream_guardrails.py`, `tests/unit/test_stream_policy_parity.py`,
and `tests/integration/test_gateway_flow.py`.

### MCP semantic tool search ([#376](https://github.com/naveenreddyalka/daari/issues/376))

<!-- tracking:#376 -->
**Status:** Done (2026-09-09). `integrations.mcp_tool_search` (default off;
`min_catalog_size` 40, `top_k` 40) ranks aggregated egress `tools/list`
catalogs by local embedding similarity when over the threshold. Query is
trailing text after `@mcp … tools/list`, else recent user/tool message text.
Governance allow/deny runs before ranking; embed failures log
`mcp_tool_search_degraded` and return the unranked catalog. Tool embeddings
are cached per `(server, name, description hash)`. Docs:
[mcp.md](developer/guides/clients/mcp.md#semantic-tool-search). Covered by
`tests/unit/test_mcp_egress.py`.

### Zero-downtime virtual key rotation ([#377](https://github.com/naveenreddyalka/daari/issues/377))

<!-- tracking:#377 -->
**Status:** Done (2026-09-09). `daari keys rotate <key_id> [--grace 24h]`
mints a new secret for the same key identity; budgets/team/policies/RPM/TPM
untouched. Old secret authenticates until grace ends (`--grace 0` immediate),
then rejects as expired via the #331 path. Both secrets share one budget and
rate-limit bucket. `keys.rotate` audit row (no secret material). `keys list`
shows `grace_until`. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_key_rotate.py`.

### Tamper-evident audit hash chain ([#378](https://github.com/naveenreddyalka/daari/issues/378))

<!-- tracking:#378 -->
**Status:** Done (2026-09-09). Every new audit row stores `prev_hash` /
`row_hash` (SHA-256 over canonical seq/ts/actor/role/action/detail/prev_hash;
genesis `0`×64). `daari audit verify [--json]` walks oldest-first; legacy
(null-hash) rows counted; exits non-zero on `hash_mismatch` / `seq_gap`.
Export JSONL includes both hash fields. Retention prune re-anchors the chain.
Docs: [auth-and-keys.md](developer/guides/configuration/auth-and-keys.md).
Covered by `tests/unit/test_audit_cli.py`.

### Streamed usage.cost on the final usage chunk ([#386](https://github.com/naveenreddyalka/daari/issues/386))

<!-- tracking:#386 -->
**Status:** Done (2026-09-09). The OpenAI `chat.completion.chunk` usage object
and Anthropic `message_delta.usage` include `cost` (USD float). Local / L0 / L1
are `$0`; L6 uses the same `cost_usd()` / provider-reported figure as
`x-daari-response-cost` on non-stream responses. Stream cost headers stay
absent (usage is unknown at the HTTP start line). Docs:
[headers.md](developer/reference/headers.md). Covered by
`tests/unit/test_stream_usage_cost.py`, `tests/integration/test_streaming_usage.py`,
and `tests/integration/test_gateway_flow.py`.

### Scan chat tool-result messages ([#387](https://github.com/naveenreddyalka/daari/issues/387))

<!-- tracking:#387 -->
**Status:** Done (2026-09-09). Opt-in `guardrails.scan_tool_results` (default
off). When on, OpenAI `role=tool` and Anthropic-converted `tool_result`
contents run through input + output-style rules before the model hop: `block`
refuses with `block_message` (stream or JSON); `redact` rewrites the tool
message in place so execute and cache keys never see the secret.
System/user/assistant unchanged; MCP `tools/call` scanning unchanged. Docs:
[guardrails.md](developer/guides/features/guardrails.md). Covered by
`tests/unit/test_guardrails.py` and `tests/unit/test_stream_policy_parity.py`.

### Skip re-profiling on tool-result continuations ([#389](https://github.com/naveenreddyalka/daari/issues/389))

<!-- tracking:#389 -->
**Status:** Done (2026-09-09). Opt-in `routing.classify_user_turn` (default
off). Tool-result continuations reuse the prior user-turn category/complexity
instead of re-running `build_prompt_profile`; `prompt_tokens_est` still
reflects full message size. Phase routing and stall escalation still inspect
tool history; a new user message re-profiles. Trace/event
`classify_user_turn` with `reused: true`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#classify-user-turn).
Covered by `tests/unit/test_session_affinity.py`.

### Streamed usage cached_tokens ([#399](https://github.com/naveenreddyalka/daari/issues/399))

<!-- tracking:#399 -->
**Status:** Done (2026-09-09). Final OpenAI stream usage always includes
`prompt_tokens_details.cached_tokens` (`0` when unknown; L0/L1 equals
`prompt_tokens`; L6 from `daari_meta.cached_tokens`). Anthropic
`message_delta.usage` adds `cache_read_input_tokens` only when known and
non-zero. Docs: [headers.md](developer/reference/headers.md). Covered by
`tests/unit/test_stream_usage_cost.py`, `tests/integration/test_streaming_usage.py`,
and `tests/integration/test_gateway_flow.py`.

### Advertise context_windows on GET /v1/models ([#400](https://github.com/naveenreddyalka/daari/issues/400))

<!-- tracking:#400 -->
**Status:** Done (2026-09-09). Local tier cards from `openai_model_cards` /
`GET /v1/models` include `context_length` from `routing.context_windows`
when known (omit if missing). Frontier/L6 cards are not overwritten.
Docs: [routing-tiers.md](developer/concepts/routing-tiers.md#context-window-escalation).
Covered by `tests/unit/test_models_catalog.py` and
`tests/integration/test_gateway_flow.py`.

### Derive length hops from context_windows only ([#401](https://github.com/naveenreddyalka/daari/issues/401))

<!-- tracking:#401 -->
**Status:** Done (2026-09-09). Removed the 24k-char `long_context` inference
from `required_capabilities`. Prompt length hops solely via
`routing.context_windows` × buffer (#385), so capability filter and
context-window escalation no longer disagree. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#context-window-escalation).
Covered by `tests/unit/test_capabilities.py` and
`tests/unit/test_context_window.py`.

### Stall issues get Intended-labels + post-create label retry ([#409](https://github.com/naveenreddyalka/daari/issues/409))

<!-- tracking:#409 -->
**Status:** Done (2026-09-10). `autodev_pr_watch._cli_create_issue` prefixes
`**Intended labels: \`auto-dev\`, \`regression\`**` on stall issue bodies so
`issue-labeler` (#330) applies them even when a PAT silently drops `--label`
at create time (#408). Also retries `gh issue edit --add-label` after create
(failure logged, not fatal). Cleanup: merged `origin/main` into PR #404 to
unpark #398. Covered by `tests/unit/test_autodev_pr_watch.py`.

### End-user spend attribution and per-user caps ([#410](https://github.com/naveenreddyalka/daari/issues/410))

<!-- tracking:#410 -->
**Status:** Done (2026-09-10). Usage ledger `user_usage` table records the
OpenAI `user` (or `unknown`) per virtual-key `client_id`. `daari usage
--by-user` / `GET /v1/daari/report` `users` array group spend. Optional
`user_daily_usd_cap` on a key returns the same 402 shape with `scope: user`
when that named user exceeds it; requests without `user` are never capped.
Docs: [budgets-frontier.md](developer/guides/configuration/budgets-frontier.md),
[savings-report.md](developer/guides/observability/savings-report.md).
Covered by `tests/unit/test_user_usage.py` and
`tests/integration/test_gateway_flow.py`.

### Context-threshold pricing for gpt-6-astra ([#411](https://github.com/naveenreddyalka/daari/issues/411))

<!-- tracking:#411 -->
**Status:** Done (2026-09-10). `ModelPrice` optional
`input_threshold_tokens` / `above_input_per_1m` / `above_output_per_1m`;
`cost_usd` selects the tier from prompt token count. Default table encodes
gpt-6-astra at 272K → 2× input / 1.5× output. Cost headers and the budget
ledger share that path. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_threshold_pricing.py`.

### Redact secrets from gateway error details ([#412](https://github.com/naveenreddyalka/daari/issues/412))

<!-- tracking:#412 -->
**Status:** Done (2026-09-10). Client-facing `HTTPException` / error-envelope
text in gateway modules runs through `safe_detail` / `routing_failure_detail`
(`daari/gateway/client_errors.py`), which apply `redact_secrets()`. Upstream
`httpx` failures on the 503 path are summarized as host + status (no URLs).
Covered by `tests/unit/test_gateway_error_redaction.py`.

### Harness-aware profiling ignores catalogs ([#418](https://github.com/naveenreddyalka/daari/issues/418))

<!-- tracking:#418 -->
**Status:** Done (2026-09-11). `routing.harness_aware_profile` (default on)
drops `role=system` text and recognized Codex/Claude Code blocks
(`<environment_context>`, `<recommended_plugins>`, `<system-reminder>`) from
category/complexity. `prompt_tokens_est` still counts the full request so
context-window escalation sees size. Event `harness_profile` with
`stripped_chars`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#harness-aware-profiling).
Covered by `tests/unit/test_prompt_profile.py`.

### Close stall issues when the PR merges ([#419](https://github.com/naveenreddyalka/daari/issues/419))

<!-- tracking:#419 -->
**Status:** Done (2026-09-11). `scripts/autodev_pr_watch.py` closes open
issues whose body contains `autodev-pr-stall` once the referenced PR is
`MERGED` or `CLOSED`, with a one-line comment. Open PRs are left alone.
Covered by `tests/unit/test_autodev_pr_watch.py`.

### Honor Anthropic output_format json_schema ([#420](https://github.com/naveenreddyalka/daari/issues/420))

<!-- tracking:#420 -->
**Status:** Done (2026-09-11). `/v1/messages` `output_format.type == json_schema`
(with `schema` or `json_schema.schema`) is stored on `SamplingParams.json_schema`
and forwarded the same way as OpenAI #398. Malformed payloads log
`json_schema_ignored` and are dropped. Covered by
`tests/unit/test_sampling_params.py`.

### Agent UA shortcut for classify_user_turn ([#421](https://github.com/naveenreddyalka/daari/issues/421))

<!-- tracking:#421 -->
**Status:** Done (2026-09-11). When `routing.classify_user_turn` is false
(default), User-Agents matching `cursor` / `claude-code` / `claude code` /
`codex` still reuse category/complexity on tool-result continuations via
`routing.classify_user_turn_agents` (default on). Set agents false to disable;
explicit `classify_user_turn: true` still applies to every client. Event
`classify_user_turn` includes `source: ua` vs `source: config`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#classify-user-turn).
Covered by `tests/unit/test_classify_user_turn.py`.

### Merge multiple SSO JWKS URLs ([#422](https://github.com/naveenreddyalka/daari/issues/422))

<!-- tracking:#422 -->
**Status:** Done (2026-09-11). `enterprise.sso.jwks_urls` (list) combines with
singular `jwks_url`; tokens validate against any configured JWKS. Unknown kid
on one document tries the next; all miss → existing 401. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md).
Covered by `tests/unit/test_oidc_jwks.py`.

### Honor service_tier for pricing and L6 forward ([#430](https://github.com/naveenreddyalka/daari/issues/430))

<!-- tracking:#430 -->
**Status:** Done (2026-09-11). OpenAI/Anthropic `service_tier` is stored on
`SamplingParams`, forwarded on L6 OpenAI and Anthropic payloads, and
multiplies `cost_usd` (`flex` 0.5×, `priority` 2×, standard/default/auto 1×).
Unknown values log `service_tier_ignored`. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#service-tier-pricing).
Covered by `tests/unit/test_service_tier.py`.

### Preserve Anthropic thinking blocks on L6 replay ([#431](https://github.com/naveenreddyalka/daari/issues/431))

<!-- tracking:#431 -->
**Status:** Done (2026-09-11). Inbound `thinking` / `redacted_thinking` blocks
with text, signature, or redacted `data` are stored on `Message.thinking_blocks`
and replayed on Anthropic L6 `/v1/messages` assistant turns. Empty blocks are
omitted (Kong parity). `content_to_text` and `sanitize_messages_for_ollama`
strip them so local tiers stay plain text. Covered by
`tests/unit/test_anthropic_gateway.py`.

### Circuit-breaker state on /ready and stats ([#432](https://github.com/naveenreddyalka/daari/issues/432))

<!-- tracking:#432 -->
**Status:** Done (2026-09-11). `LocalBackendPool.readiness()` / `snapshot()`
include `circuit` (`closed`|`open`|`half_open`) per backend; `/ready` and
`GET /v1/daari/stats` expose it (`backends: []` when no pool). Prometheus
backend series carry a `circuit` label. `/health` stays `{status: ok}`.
Covered by `tests/unit/test_local_pool.py`.

### OpenAI Batch API local drain ([#433](https://github.com/naveenreddyalka/daari/issues/433))

<!-- tracking:#433 -->
**Status:** Done (2026-09-12). `POST/GET /v1/batches` and
`POST /v1/batches/{id}/cancel` — OpenAI-shaped jobs
(`validating` → `in_progress` → `completed` / `failed` / `cancelled`).
Inline `requests` (chat bodies or JSONL-line objects) drain sequentially
through the existing router; concurrent batch jobs capped at 1. Cancel
marks remaining items skipped. `input_file_id` accepted; file upload is a
follow-up (fails validation without inline requests). Covered by
`tests/unit/test_batches.py` and `tests/integration/test_gateway_flow.py`.

### Anthropic cache_control TTL write rates ([#434](https://github.com/naveenreddyalka/daari/issues/434))

<!-- tracking:#434 -->
**Status:** Done (2026-09-12). System/tool `cache_control.ttl` (`5m`/`1h`)
is preserved on L6 Anthropic payloads; default auto-hint stays ephemeral
without TTL. `ModelPrice.cache_write_1h_per_1m` + `cost_usd(...,
cache_write_tokens, cache_ttl)` bill 1h writes distinctly; missing TTL keeps
today's input rate. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#anthropic-cache_control-ttl-write-rates).
Covered by `tests/unit/test_cache_ttl_pricing.py`.

### Batch items carry creating-key governance ([#441](https://github.com/naveenreddyalka/daari/issues/441))

<!-- tracking:#441 -->
**Status:** Done (2026-09-12). `POST /v1/batches` snapshots key id, `client_id`,
tier cap, `no_frontier`, user, and boundary profile onto `BatchJob.governance`.
Items route with that meta (L5 cap / `no_frontier` never reach L6); per-key/team
and per-user budget checks fail frontier-capable items with a 402-shaped
`error` while siblings continue; ledger rows carry `client_id`/`user`; output
guardrails apply via the shared router path. Covered by
`tests/unit/test_batches.py` and `tests/integration/test_gateway_flow.py`.

### OpenAI Files API for Batch JSONL ([#442](https://github.com/naveenreddyalka/daari/issues/442))

<!-- tracking:#442 -->
**Status:** Done (2026-09-12). `POST/GET/DELETE /v1/files` and
`GET /v1/files/{id}/content` — OpenAI-shaped file objects on disk under
`files.path` (default `~/.daari/files`, `files.max_bytes`).
`POST /v1/batches` with `input_file_id` parses JSONL (bad lines report
`errors.data[].line`); completed jobs set `output_file_id` /
`error_file_id` while keeping inline `results`. Adds runtime dep
`python-multipart` for multipart upload. Covered by
`tests/unit/test_files_api.py`, `tests/unit/test_batches.py`, and
`tests/integration/test_gateway_flow.py`.

### Durable batch jobs across restarts ([#443](https://github.com/naveenreddyalka/daari/issues/443))

<!-- tracking:#443 -->
**Status:** Done (2026-09-12). `BatchStore` persists jobs/items/results to
SQLite (`batches.path`, default `~/.daari/batches/jobs.sqlite3`). Restart
reloads unfinished work and resumes pending items (mid-flight retried once);
past-`expires_at` jobs become `expired` with remaining items skipped.
Multi-replica caveat documented in
[batches.md](developer/guides/features/batches.md). Covered by
`tests/unit/test_batches.py`.

### Batch drain yields to interactive traffic ([#444](https://github.com/naveenreddyalka/daari/issues/444))

<!-- tracking:#444 -->
**Status:** Done (2026-09-12). Batch worker waits while interactive HTTP
in-flight > 0 (`batches.yield_to_interactive`, default true;
`batches.idle_poll_seconds`). Emits `batch.waiting_for_idle` once per wait
episode; cancel still wins while waiting. Docs:
[batches.md](developer/guides/features/batches.md). Covered by
`tests/unit/test_batches.py`.

### One-command client onboarding ([#445](https://github.com/naveenreddyalka/daari/issues/445))

<!-- tracking:#445 -->
**Status:** Done (2026-09-12). `daari configure <client>` writes the same
settings as `daari setup` (claude-code, vscode, claude-desktop, …), backs up
modified files, is idempotent / `--dry-run` safe, and prints a one-line verify
curl. Unknown clients list supported names and exit 1. Client docs link the
fast path. Covered by `tests/unit/test_configure_cli.py`.

### Batch and Files reads scoped to creating key ([#452](https://github.com/naveenreddyalka/daari/issues/452))

<!-- tracking:#452 -->
**Status:** Done (2026-09-13). `FileStore` records `owner_key_id` (nullable for
master/no-auth) and persists it in `index.json`. Virtual-key auth scopes
`GET/DELETE /v1/files` and content downloads to the caller's files (404 for
cross-tenant / ownerless); master sees everything. `GET /v1/batches` and
get/cancel use `BatchGovernance.key_id` the same way. Batch
`output_file_id` / `error_file_id` inherit the job owner. Covered by
`tests/unit/test_files_api.py`, `tests/unit/test_batches.py`, and
`tests/integration/test_gateway_flow.py`.

### Stored Responses scoped to creating key ([#453](https://github.com/naveenreddyalka/daari/issues/453))

<!-- tracking:#453 -->
**Status:** Done (2026-09-13). `ResponseStore` gains `owner_key_id` (migrates
legacy rows to master-only). Virtual-key `GET /v1/responses/{id}` and
`previous_response_id` reject cross-tenant ids with the same not-found shapes;
master/no-auth unrestricted. Background polls keep the create-time owner.
Covered by `tests/unit/test_response_store.py`,
`tests/unit/test_responses_tenancy.py`, and
`tests/integration/test_gateway_flow.py`.

### Anthropic-native GET /v1/models ([#454](https://github.com/naveenreddyalka/daari/issues/454))

<!-- tracking:#454 -->
**Status:** Done (2026-09-13). `GET /v1/models` returns Anthropic list shape
(`type`/`display_name`/`created_at`, `has_more`/`first_id`/`last_id`) when the
request carries `anthropic-version` or bare `x-api-key` (Claude Code / Desktop
+ `daari configure claude-desktop` verify hint). Bearer / no Anthropic headers
keep the OpenAI card shape. Same catalog ids as `openai_model_cards`. Covered by
`tests/unit/test_anthropic_gateway.py` and
`tests/integration/test_gateway_flow.py`.

### Forward client anthropic-beta / anthropic-version on L6 ([#455](https://github.com/naveenreddyalka/daari/issues/455))

<!-- tracking:#455 -->
**Status:** Done (2026-09-13). Anthropic `/v1/messages` captures inbound
`anthropic-beta` and `anthropic-version` onto `RequestMeta`. The L6 Anthropic
leg forwards beta verbatim when present and lets client `anthropic-version`
override the pinned `2023-06-01` default; absent beta is not injected. Local
tiers unaffected. Covered by `tests/unit/test_anthropic_gateway.py` and
`tests/unit/test_anthropic_egress.py`.

### Files store retention, expires_after, and size cap ([#456](https://github.com/naveenreddyalka/daari/issues/456))

<!-- tracking:#456 -->
**Status:** Done (2026-09-13). `POST /v1/files` accepts OpenAI `expires_after`
(`created_at` + seconds); objects expose `expires_at`; expired files 404 and
are deleted on access or `daari prune` / retention sweep. `files.retention_days`
(default 0) sets fallback expiry including batch output/error files;
`files.max_total_bytes` (default 0) rejects over-cap uploads with 413 naming
cap and usage. Covered by `tests/unit/test_files_api.py` and
`tests/unit/test_retention.py`.

### Redis outage resilience ([#463](https://github.com/naveenreddyalka/daari/issues/463))

<!-- tracking:#463 -->
**Status:** Done (2026-09-14). All Redis clients use
`cache.redis_timeout_seconds` (default 2s) for socket connect/command timeouts.
Rate-limit Redis errors log one `rate_limit.degraded` event and fall back to
per-replica SQLite (or `rate_limit.fail_open`); counting recovers when Redis
answers again. `/ready` probes Redis when `cache.backend=redis` (degraded-but-200).
Docs: [auth-and-keys.md](developer/guides/configuration/auth-and-keys.md),
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_rate_limit.py` and `tests/integration/test_ready_probe.py`.

### Audit coverage: lifecycle, failed auth, tenancy ([#464](https://github.com/naveenreddyalka/daari/issues/464))

<!-- tracking:#464 -->
**Status:** Done (2026-09-14). CLI audits `keys.create` / `keys.revoke` /
`teams.create` / `teams.update` (new `daari keys team-update`). Invalid-key
401s record flood-safe `auth.invalid_key` (prefix + path). Cross-tenant
file/batch/response denials record `tenancy.denied`. Hash chain +
`daari audit verify` unchanged. Docs catalog in
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_audit_coverage.py`.

### Cross-replica Batches and Files via Postgres ([#465](https://github.com/naveenreddyalka/daari/issues/465))

<!-- tracking:#465 -->
**Status:** Done (2026-09-14). `batches.backend` / `files.backend` default
`sqlite`; `postgres` reuses `observability.postgres_url` for shared jobs and
file BYTEA content. Drain uses claim + heartbeat (`claim_ttl_seconds`) so one
replica executes a job and crashed workers are reclaimed. Helm sets both
backends when `postgres.enabled`. Docs:
[batches.md](developer/guides/features/batches.md). Covered by
`tests/unit/test_postgres_batches_files.py`.

### Region-pinned frontier fallback ([#466](https://github.com/naveenreddyalka/daari/issues/466))

<!-- tracking:#466 -->
**Status:** Done (2026-09-14). `FrontierProviderConfig.region` plus virtual-key /
team `region_pin` filter L6 slots fail-closed (`RegionUnavailable`). Escalation
soft-locals with `region_pin_unavailable` when possible; L6 responses expose
`daari_meta.region` and `x-daari-region`. CLI: `--region-pin` on keys/teams.
Docs: [data-residency.md](developer/guides/configuration/data-residency.md).
Covered by `tests/unit/test_region_pin.py`.

### Request-count quotas per key/team window ([#467](https://github.com/naveenreddyalka/daari/issues/467))

<!-- tracking:#467 -->
**Status:** Done (2026-09-15). Budget windows accept `max_requests` alongside
USD (`--window-requests 1d=5000`, YAML/SSO `max_requests`). Exceeding returns
`402` with `quota: "requests"` plus `x-daari-quota-requests-*` headers.
Counting is ledger-backed (`requests − cache_hits`); local tiers count, L0/L1
cache hits do not. Team inheritance matches USD (tighter wins per dimension).
`daari keys list` surfaces `req used/cap` next to USD. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_request_quotas.py`.

### Session-cumulative cost-avoided rollup ([#475](https://github.com/naveenreddyalka/daari/issues/475))

<!-- tracking:#475 -->
**Status:** Done (2026-09-15). `x-daari-session-cost-avoided` is the running
sum of per-response `x-daari-response-cost-avoided` for `X-Daari-Session`,
TTL matching session-affinity pins. Omitted without a session id. Streaming
final usage includes `session_cost_avoided` when usage is requested.
Covered by `tests/unit/test_cost_headers.py` and
`tests/integration/test_cost_headers.py`.

### Never-empty PRD and autodev refill ([#474](https://github.com/naveenreddyalka/daari/issues/474))

<!-- tracking:#474 -->
**Status:** Done (2026-09-15). Empty backlog is a refill trigger, not a stop.
`.github/workflows/prd-cycle.yml` runs daily at 14:00 UTC. Autodev and
`AGENTS.md` must file 3–5 `auto-dev` issues (features or performance /
usability / testability / benchmarking / documentation / tooling) when
`--pick` is empty, then implement. `docs/automations/prd-cycle.md` forbids
no-delta filing. Covered by `tests/unit/test_autodev_backlog.py`.

### Helm chart image pin + multi-replica SQLite warnings ([#476](https://github.com/naveenreddyalka/daari/issues/476))

<!-- tracking:#476 -->
**Status:** Done (2026-09-15). Chart `appVersion` / `image.tag` track
`daari.__version__` (1.4.0). Defaults are `replicaCount` / HPA min `1` until
`postgres.enabled`; NOTES + `DAARI_FLEET_REPLICAS` / `daari doctor`
`fleet_artifacts` warn on multi-replica + SQLite artifacts. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md),
[batches.md](developer/guides/features/batches.md). Covered by
`tests/unit/test_helm_chart.py` and `tests/test_doctor.py`.

### Hermetic benchmark suite beyond L0 ([#477](https://github.com/naveenreddyalka/daari/issues/477))

<!-- tracking:#477 -->
**Status:** Done (2026-09-15). `tests/benchmark/test_hermetic_paths.py` adds
no-Ollama ceilings for ExactCache get, `budget_status`, SQLite
`RateLimiter.check`, and `BatchStore.create` (still `@pytest.mark.benchmark`).
Docs: [benchmark-load.md](developer/resources/benchmark-load.md),
[live-benchmark.md](developer/guides/observability/live-benchmark.md).

### Doctor flags fleet SQLite artifacts + stale Helm tag ([#478](https://github.com/naveenreddyalka/daari/issues/478))

<!-- tracking:#478 -->
**Status:** Done (2026-09-15). `fleet_artifacts` also trips on
`cache.backend=redis` or `observability.backend=postgres` with sqlite
batches/files; warning names the postgres settings to flip. Optional
`helm_image_tag` compares checkout chart `image.tag` to
`daari.__version__`. Docs: [doctor-health.md](developer/guides/operations/doctor-health.md).
Covered by `tests/test_doctor.py`.

### Cross-replica Responses via Postgres ([#481](https://github.com/naveenreddyalka/daari/issues/481))

<!-- tracking:#481 -->
**Status:** Done (2026-09-15). `responses.backend` defaults to `sqlite`;
`postgres` reuses `observability.postgres_url` so `store: true`,
`previous_response_id`, and background polling work across replicas.
Owner scoping (#453) unchanged. Helm sets `DAARI_RESPONSES__BACKEND` with
batches/files. Docs: [batches.md](developer/guides/features/batches.md).
Covered by `tests/unit/test_postgres_responses.py`.

### Fleet-shared session pins + cost-avoided via Redis ([#482](https://github.com/naveenreddyalka/daari/issues/482))

<!-- tracking:#482 -->
**Status:** Done (2026-09-15). When `cache.backend: redis`, session affinity
pins and the session cost-avoided accumulator use Redis (TTL =
`session_affinity_ttl_seconds`); Redis errors fail open to in-process and
log `session_affinity.degraded`. Docs: [routing-tiers.md](developer/concepts/routing-tiers.md),
[headers.md](developer/reference/headers.md). Covered by
`tests/unit/test_session_affinity_redis.py`.

### Fleet-shared audit log via Postgres ([#483](https://github.com/naveenreddyalka/daari/issues/483))

<!-- tracking:#483 -->
**Status:** Done (2026-09-15). `enterprise.audit_backend: sqlite|postgres`
(default sqlite); postgres reuses `observability.postgres_url` with one
serialized hash chain (`daari audit verify` is fleet-global). Helm sets
`DAARI_ENTERPRISE__AUDIT_BACKEND`. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_postgres_audit.py`.

### Signed budget alert webhooks ([#484](https://github.com/naveenreddyalka/daari/issues/484))

<!-- tracking:#484 -->
**Status:** Done (2026-09-15). `alerts.budget_webhook_secret` (supports
`secret://`) adds Stripe-style `X-Daari-Timestamp` + `X-Daari-Signature`
(HMAC-SHA256 over `timestamp + "." +` exact body bytes). Unset keeps
unsigned POSTs. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md#operator-alerts).
Covered by `tests/unit/test_budget_alerts.py`.

### W3C trace-context propagation ([#485](https://github.com/naveenreddyalka/daari/issues/485))

<!-- tracking:#485 -->
**Status:** Done (2026-09-15). When OTel is on, inbound `traceparent` /
`tracestate` parent the GenAI span tree; outbound Ollama / OpenAI-compat /
MLX / frontier calls inject the same context. Disabled / missing packages
stay no-op. Docs:
[otel-genai.md](developer/guides/observability/otel-genai.md#trace-context-propagation).
Covered by `tests/unit/test_otel_genai.py`.

### Fleet-shared profile pins via Redis ([#495](https://github.com/naveenreddyalka/daari/issues/495))

<!-- tracking:#495 -->
**Status:** Done (2026-09-15). `ProfilePinStore` uses the same Redis path as
session pins when `cache.backend: redis` (TTL =
`session_affinity_ttl_seconds`); Redis errors fail open and log
`session_affinity.degraded`. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#session-affinity).
Covered by `tests/unit/test_session_affinity_redis.py`.

### Doctor warns on sqlite audit and unsigned budget webhooks ([#496](https://github.com/naveenreddyalka/daari/issues/496))

<!-- tracking:#496 -->
**Status:** Done (2026-09-15). `fleet_artifacts` also flags
`enterprise.audit_backend=sqlite` under fleet signals; new optional
`budget_webhook_secret` warns when a webhook URL lacks a signing secret.
Docs/NOTES mention responses + audit. Covered by `tests/test_doctor.py`.

### Stored Responses retention ([#497](https://github.com/naveenreddyalka/daari/issues/497))

<!-- tracking:#497 -->
**Status:** Done (2026-09-15). `responses.retention_days` (default `0` =
forever) prunes SQLite and Postgres stored Responses via `daari prune` /
daily sweep. Docs: [batches.md](developer/guides/features/batches.md).
Covered by `tests/unit/test_response_store.py`,
`tests/unit/test_retention.py`, `tests/unit/test_postgres_responses.py`.

### Request-quota soft warning and budget alerts ([#498](https://github.com/naveenreddyalka/daari/issues/498))

<!-- tracking:#498 -->
**Status:** Done (2026-09-16). Request-count quotas reuse
`frontier.soft_budget_ratio` for a soft band before the hard `402`:
`x-daari-quota-requests-warning: soft` and
`daari_meta.warning=request_quota_warning`. `BudgetAlerter` fires on
request-quota threshold crossings with `quota: "requests"` payload fields.
Docs: [budgets-frontier.md](developer/guides/configuration/budgets-frontier.md),
[headers.md](developer/reference/headers.md). Covered by
`tests/unit/test_request_quotas.py` and `tests/unit/test_budget_alerts.py`.

### L0 exact-cache singleflight ([#499](https://github.com/naveenreddyalka/daari/issues/499))

<!-- tracking:#499 -->
**Status:** Done (2026-09-16). Concurrent identical L0 cold misses share one
upstream fill via in-process singleflight; waiters get the same body; cache
writes once. Upstream errors clear the in-flight slot so retries work.
Docs: [routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_l0_singleflight.py`.

### Stream L0 singleflight ([#506](https://github.com/naveenreddyalka/daari/issues/506))

<!-- tracking:#506 -->
**Status:** Done (2026-09-16). Streaming cold misses join the same
in-process singleflight map as non-stream fills; waiters replay the leader
body as SSE; cache writes once. Mixed stream + `route()` coalesce.
Docs: [routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_l0_singleflight.py`.

### Responses input_tokens endpoint ([#507](https://github.com/naveenreddyalka/daari/issues/507))

<!-- tracking:#507 -->
**Status:** Done (2026-09-16). `POST /v1/responses/input_tokens` returns a
local `input_tokens` estimate (instructions + input + tools) via
`estimate_tokens` — same pattern as Anthropic `count_tokens`, no L6 hop.
Docs: [clients-and-gateways.md](developer/concepts/clients-and-gateways.md),
[http-api.md](developer/reference/http-api.md). Covered by
`tests/unit/test_responses_input_tokens.py`.

### Prometheus TTFT histogram ([#508](https://github.com/naveenreddyalka/daari/issues/508))

<!-- tracking:#508 -->
**Status:** Done (2026-09-16). Stream path records time-to-first-token into
`daari_ttft_ms` (by tier) on `/metrics`. Non-stream requests omit TTFT.
Docs: [metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_prometheus.py`, `tests/unit/test_ttft_metrics.py`.

### Request-quota soft warn on Anthropic/Responses ([#509](https://github.com/naveenreddyalka/daari/issues/509))

<!-- tracking:#509 -->
**Status:** Done (2026-09-16). Soft request-quota band sets
`daari_meta.warning=request_quota_warning` on Anthropic Messages and
Responses (with `X-Daari-Meta`), matching OpenAI chat. Header soft warn was
already middleware-wide. Docs:
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_request_quotas.py`.

### Doctor fleet cache without Redis ([#510](https://github.com/naveenreddyalka/daari/issues/510))

<!-- tracking:#510 -->
**Status:** Done (2026-09-16). `daari doctor` warns (`fleet_cache`) when
`DAARI_FLEET_REPLICAS>1` without `cache.backend=redis` (L0/session/singleflight
per-pod). Single-replica stays quiet. Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/test_doctor.py`.

### L1 semantic-cache cold-miss singleflight ([#517](https://github.com/naveenreddyalka/daari/issues/517))

<!-- tracking:#517 -->
**Status:** Done (2026-09-16). Concurrent Ask-path L1 lookups/fills for the
same normalized embed key share one nearest + upstream via in-process
singleflight; agent turns stay on exact-L0 coalescing only. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_l1_singleflight.py`.

### Virtual-key RPM soft warning ([#518](https://github.com/naveenreddyalka/daari/issues/518))

<!-- tracking:#518 -->
**Status:** Done (2026-09-16). RPM/TPM usage at or above
`frontier.soft_budget_ratio` (still under the hard cap) sets
`x-daari-ratelimit-warning: soft` and optional `daari_meta.warning=
rate_limit_warning`. Hard `429` + existing rate-limit headers unchanged.
Docs: [headers.md](developer/reference/headers.md),
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md).
Covered by `tests/unit/test_rate_limit.py`.

### Prometheus TTFT Grafana panel ([#516](https://github.com/naveenreddyalka/daari/issues/516))

<!-- tracking:#516 -->
**Status:** Done (2026-09-16). Grafana overview dashboard charts stream TTFT
p50/p95 by tier via `daari_ttft_ms`. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Report request-quota soft-band ([#519](https://github.com/naveenreddyalka/daari/issues/519))

<!-- tracking:#519 -->
**Status:** Done (2026-09-16). `GET /v1/daari/report` and `daari report`
expose `request_quotas` (used/cap/remaining/soft); `keys list` marks soft
windows. Docs: [savings-report.md](developer/guides/observability/savings-report.md),
[budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_request_quotas.py`.

### L0 singleflight hermetic ceiling ([#520](https://github.com/naveenreddyalka/daari/issues/520))

<!-- tracking:#520 -->
**Status:** Done (2026-09-16). Hermetic `@pytest.mark.benchmark` burst:
N concurrent identical L0 cold misses → exactly one upstream under a wall
ceiling. Docs: [benchmark-load.md](developer/resources/benchmark-load.md).
Covered by `tests/benchmark/test_hermetic_paths.py`.

### Soft-warning Prometheus counters ([#526](https://github.com/naveenreddyalka/daari/issues/526))

<!-- tracking:#526 -->
**Status:** Done (2026-09-16). `/metrics` exposes
`daari_soft_warnings_total{kind="request_quota"|"rate_limit"}` when soft
headers are set; hard 402/429 do not increment. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_soft_warning_metrics.py`.

### Report CLI JSON format ([#527](https://github.com/naveenreddyalka/daari/issues/527))

<!-- tracking:#527 -->
**Status:** Done (2026-09-16). `daari report --format json` dumps the same
payload as `GET /v1/daari/report` (including `request_quotas` / `frontier`).
Docs: [savings-report.md](developer/guides/observability/savings-report.md).
Covered by `tests/unit/test_render_markdown.py`.

### L1 singleflight hermetic ceiling ([#528](https://github.com/naveenreddyalka/daari/issues/528))

<!-- tracking:#528 -->
**Status:** Done (2026-09-16). Hermetic `@pytest.mark.benchmark` burst: N
concurrent same-embed-key L1 cold misses (distinct L0 keys) → exactly one
embed before fill and one upstream under a wall ceiling. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### TTFT-aware local tier preference ([#529](https://github.com/naveenreddyalka/daari/issues/529))

<!-- tracking:#529 -->
**Status:** Done (2026-09-16). Opt-in `routing.ttft_aware` (default off)
prefers a faster local tier with better recent stream TTFT percentile when
`ttft_min_samples` are present. Docs: [routing-tiers.md](developer/concepts/routing-tiers.md),
[config.md](developer/reference/config.md). Covered by
`tests/unit/test_ttft_aware_routing.py`.

### Doctor soft_budget_ratio=0 warning ([#530](https://github.com/naveenreddyalka/daari/issues/530))

<!-- tracking:#530 -->
**Status:** Done (2026-09-16). `daari doctor` warns (`soft_budget_ratio`) when
`frontier.soft_budget_ratio` is 0 while request quotas or rate_limit RPM/TPM
are configured. Quiet when ratio > 0 or no caps. Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_soft_budget_ratio.py`.

### Soft-warning Grafana panel ([#537](https://github.com/naveenreddyalka/daari/issues/537))

<!-- tracking:#537 -->
**Status:** Done (2026-09-16). Grafana overview charts
`daari_soft_warnings_total` by kind. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Route preview dry-run ([#538](https://github.com/naveenreddyalka/daari/issues/538))

<!-- tracking:#538 -->
**Status:** Done (2026-09-16). `POST`/`GET /v1/daari/route/preview` and
`daari route preview` return the would-be initial local tier plus
heuristic / phase / latency_budget / ttft_preference reason fields, without
calling Ollama or frontier. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md). Covered by
`tests/unit/test_route_preview.py`.

### Hard-reject Prometheus counters ([#551](https://github.com/naveenreddyalka/daari/issues/551))

<!-- tracking:#551 -->
**Status:** Done (2026-09-16). `/metrics` exposes
`daari_rejects_total{kind="budget"|"request_quota"|"rate_limit"}` on hard
402/429 only; soft warning headers unchanged. Grafana hard-rejects panel.
Docs: [metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_reject_metrics.py`.

### Harness strip parity for Claude Code / Codex ([#541](https://github.com/naveenreddyalka/daari/issues/541))

<!-- tracking:#541 -->
**Status:** Done (2026-09-16). `strip_harness_text` matches LiteLLM Codex
reminder markers (`user_instructions`, `environments_instructions`, agents.md
envelope) plus existing Claude Code blocks; fixtures assert category/complexity
and router tier stay on the user task. Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md#harness-aware-profiling).
Covered by `tests/unit/test_harness_strip_parity.py`.

### Postgres virtual keys / teams ([#544](https://github.com/naveenreddyalka/daari/issues/544))

<!-- tracking:#544 -->
**Status:** Done (2026-09-16). `server.virtual_keys.backend=postgres` shares
keys/teams via `observability.postgres_url`; factory wires app/SSO/CLI;
Helm + doctor fleet warnings list the auth store. Docs:
[config.md](developer/reference/config.md). Covered by
`tests/unit/test_postgres_virtual_keys.py`.

### Helm graceful rollout lifecycle ([#545](https://github.com/naveenreddyalka/daari/issues/545))

<!-- tracking:#545 -->
**Status:** Done (2026-09-16). Chart defaults:
`terminationGracePeriodSeconds=60`, `lifecycle.preStopSleepSeconds=5`
(omit when 0), rollingUpdate `maxUnavailable: 0` / `maxSurge: 1`. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### Team-level aggregate RPM/TPM ([#546](https://github.com/naveenreddyalka/daari/issues/546))

<!-- tracking:#546 -->
**Status:** Done (2026-09-16). `Team.rpm`/`tpm` (0 = unlimited) with SQLite
migration + Postgres schema, `daari keys team-create/update --rpm/--tpm`, and
gateway checks of `rpm:team:{id}` / `tpm:team:{id}` after per-key counters
(same Redis/SQLite backend). Soft-warn header + `Retry-After` on 429 match
key limits. `daari report --by-team` shows configured limits. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md),
[virtual-keys.md](developer/guides/features/virtual-keys.md). Covered by
`tests/unit/test_team_rate_limits.py`.

### Keys/teams export and import ([#548](https://github.com/naveenreddyalka/daari/issues/548))

<!-- tracking:#548 -->
**Status:** Done (2026-09-16). `daari keys export --json [--out FILE]` writes a
versioned document (teams + key hashes, never plaintext). `daari keys import
FILE [--dry-run]` upserts by `team_id`/`key_id` and refuses unknown schema
versions. Round-trip preserves rotated-key grace. Docs:
[upgrade.md](developer/guides/operations/upgrade.md#virtual-keys-backup--restore).
Covered by `tests/unit/test_keys_export_import.py`.

### Package version discovery ([#552](https://github.com/naveenreddyalka/daari/issues/552))

<!-- tracking:#552 -->
**Status:** Done (2026-09-16). `daari --version` prints `daari.__version__`.
`GET /health` returns `{"status":"ok","version":"…"}` (status unchanged for
probes). Docs: [upgrade.md](developer/guides/operations/upgrade.md),
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_version_discovery.py`.

### Rate-limit Redis degraded gauge ([#553](https://github.com/naveenreddyalka/daari/issues/553))

<!-- tracking:#553 -->
**Status:** Done (2026-09-16). `/metrics` exposes
`daari_rate_limit_degraded{mode="sqlite_fallback"|"fail_open"}` (1 while Redis
counting is degraded, 0 after recover). Docs + Grafana panel:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_rate_limit.py`.

### Helm securityContext and PDB ([#554](https://github.com/naveenreddyalka/daari/issues/554))

<!-- tracking:#554 -->
**Status:** Done (2026-09-16). Chart defaults: non-root uid 1000, drop ALL
caps, `readOnlyRootFilesystem` with emptyDir mounts for `~/.daari` and `/tmp`.
Optional `podDisruptionBudget` (off by default). Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### SSO RBAC: analyst read / admin mutate ([#555](https://github.com/naveenreddyalka/daari/issues/555))

<!-- tracking:#555 -->
**Status:** Done (2026-09-17). When SSO is on, mutating admin routes
(`reload-caches`, config PATCH, org-learning sync) require `admin_min_role`;
ops reads (stats / traces / report / audit) allow `analyst+`. Master API key
remains admin. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/integration/test_oidc_sso_gateway.py`.

### TTFT preference Prometheus counter ([#539](https://github.com/naveenreddyalka/daari/issues/539))

<!-- tracking:#539 -->
**Status:** Done (2026-09-17). `daari_ttft_preference_total{from,to}` increments
when `routing.ttft_aware` rewrites the heuristic local tier. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_ttft_aware_routing.py`.

### Soft rate-limit warn hermetic burst ([#540](https://github.com/naveenreddyalka/daari/issues/540))

<!-- tracking:#540 -->
**Status:** Done (2026-09-17). `@pytest.mark.benchmark` burst: N concurrent
soft-band RPM requests (memory limiter + frozen window) → all 200 with soft
header under a wall ceiling. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### Ollama facade capability advertisement ([#547](https://github.com/naveenreddyalka/daari/issues/547))

<!-- tracking:#547 -->
**Status:** Done (2026-09-17). `/api/tags` and `/api/show` advertise
Ollama-shaped `capabilities` (`completion`, plus `tools` / `vision` /
`thinking` from the catalog). Docs:
[intellij.md](developer/guides/clients/intellij.md). Covered by
`tests/integration/test_ollama_compat.py`.

### Helm ServiceMonitor for /metrics ([#570](https://github.com/naveenreddyalka/daari/issues/570))

<!-- tracking:#570 -->
**Status:** Done (2026-09-17). Optional `serviceMonitor.enabled` (default
false) renders a Prometheus Operator ServiceMonitor scraping the chart
Service `/metrics` on port `http`. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### Grafana TTFT preference panel ([#571](https://github.com/naveenreddyalka/daari/issues/571))

<!-- tracking:#571 -->
**Status:** Done (2026-09-17). Overview dashboard adds **TTFT preference by
from→to** on `rate(daari_ttft_preference_total[5m])`. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### SSO analyst GET config ([#572](https://github.com/naveenreddyalka/daari/issues/572))

<!-- tracking:#572 -->
**Status:** Done (2026-09-17). When SSO is on, `GET /v1/daari/config` allows
`analyst+`; `PATCH` still requires `admin_min_role`. Docs:
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/integration/test_oidc_sso_gateway.py`.

### ChatGPT Desktop capabilities note ([#573](https://github.com/naveenreddyalka/daari/issues/573))

<!-- tracking:#573 -->
**Status:** Done (2026-09-17). Recipe notes `/api/tags` and `/api/show`
advertise `completion` / `tools` / `vision` / `thinking` from the catalog.
Docs: [chatgpt-desktop.md](developer/guides/clients/chatgpt-desktop.md).

### Hermetic TTFT preference burst ([#574](https://github.com/naveenreddyalka/daari/issues/574))

<!-- tracking:#574 -->
**Status:** Done (2026-09-17). `@pytest.mark.benchmark` burst: N concurrent
`_choose_initial_tier` preference rewrites (seeded TTFT) → all faster tier,
counter ≥ N, wall ceiling. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### Helm orgPool Deployment env ([#581](https://github.com/naveenreddyalka/daari/issues/581))

<!-- tracking:#581 -->
**Status:** Done (2026-09-17). `orgPool.enabled` wires
`DAARI_ROUTING__ORG_POOL__ENABLED` + `BASE_URL` into the Deployment. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### ServiceMonitor bearer auth for /metrics ([#582](https://github.com/naveenreddyalka/daari/issues/582))

<!-- tracking:#582 -->
**Status:** Done (2026-09-17). Optional `serviceMonitor.bearerTokenSecret`
(`name` + `key`) renders Prometheus Operator `authorization` Bearer
credentials on the ServiceMonitor endpoint so scrapes work when the master
API key protects `/metrics`. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### Grafana backend pool and concurrency panels ([#583](https://github.com/naveenreddyalka/daari/issues/583))

<!-- tracking:#583 -->
**Status:** Done (2026-09-17). Overview dashboard adds **Backend pool health
& outstanding** (`daari_backend_up` / `_outstanding` / request rate) and
**Concurrency gate** (`daari_rate_limit_in_flight` vs `_max` / `_queued`).
Docs: [metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Doctor Redis PING and GET /ready ([#584](https://github.com/naveenreddyalka/daari/issues/584))

<!-- tracking:#584 -->
**Status:** Done (2026-09-17). Optional `redis` check PINGs `cache.redis_url`
when `cache.backend=redis`; optional `ready` check hits `GET /ready` when the
daemon is up and warns on `degraded` / `not_ready`. Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_redis_ready.py`.

### Hermetic hard-reject burst ceiling ([#585](https://github.com/naveenreddyalka/daari/issues/585))

<!-- tracking:#585 -->
**Status:** Done (2026-09-17). `@pytest.mark.benchmark` burst: N concurrent
chat requests after RPM exhausted → all 429, `daari_rejects_total` ≥ N, wall
ceiling. Docs: [benchmark-load.md](developer/resources/benchmark-load.md).
Covered by `tests/benchmark/test_hermetic_paths.py`.

### Stats + web-ui soft_warnings / rejects ([#593](https://github.com/naveenreddyalka/daari/issues/593))

<!-- tracking:#593 -->
**Status:** Done (2026-09-17). `GET /v1/daari/stats` returns `soft_warnings`
and `rejects` maps (empty `{}` when zero); web-ui tables render both by kind.
Docs: [metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md),
[web-ui README](https://github.com/naveenreddyalka/daari/blob/main/packages/web-ui/README.md). Covered by
`tests/unit/test_stats_cliff_counters.py` and web-ui DOM tests.

### Optional Prometheus metrics scrape port ([#594](https://github.com/naveenreddyalka/daari/issues/594))

<!-- tracking:#594 -->
**Status:** Done (2026-09-17). `observability.metrics_port` (0 = off) binds a
scrape-only `127.0.0.1` listener with the same `/metrics` body and no API key;
main-port auth unchanged. Docs: [config.md](developer/reference/config.md),
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_metrics_port.py`.

### Anthropic SSE L0 exact-cache parity ([#600](https://github.com/naveenreddyalka/daari/issues/600))

<!-- tracking:#600 -->
**Status:** Done (2026-09-17). `stream_anthropic_events` performs the same
exact L0 lookup (and org-L0 when enabled) as the OpenAI stream path before
the model tier chain; hits emit `daari_meta.tier=L0` / `L0-org`, record
cache-hit metrics / usage ledger, and skip upstream. Successful Anthropic
streams write back exact L0. Agent turns keep exact-key semantics; no new
L1. ADR-0004 negative note updated. Covered by
`tests/unit/test_anthropic_stream_l0.py`.

### Grafana panels for retries / false-hits / budget alerts ([#601](https://github.com/naveenreddyalka/daari/issues/601))

<!-- tracking:#601 -->
**Status:** Done (2026-09-17). Bundled Grafana dashboard adds rate panels for
`daari_upstream_retries_total`, `daari_cache_false_hits_avoided_total`, and
`daari_budget_alerts_total`. Docs note in
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Helm Service port for metrics_port scrapes ([#602](https://github.com/naveenreddyalka/daari/issues/602))

<!-- tracking:#602 -->
**Status:** Done (2026-09-17). Chart `observability.metricsPort` (0 = off)
wires `DAARI_OBSERVABILITY__METRICS_PORT`, containerPort, and Service port
`metrics`; ServiceMonitor scrapes `metrics` (no bearer) when set, else API
`http` (+ optional bearer). Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

### Prometheus counters for MCP tool ingress ([#603](https://github.com/naveenreddyalka/daari/issues/603))

<!-- tracking:#603 -->
**Status:** Done (2026-09-17). `daari_mcp_tool_calls_total{tool,outcome}` for
MCP ingress (`ok` / `deny` / `error` / `guardrail`); no-op when
`observability.prometheus=false`. Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_mcp_prometheus.py`.

### Expose agent_turn on daari_meta ([#604](https://github.com/naveenreddyalka/daari/issues/604))

<!-- tracking:#604 -->
**Status:** Done (2026-09-17). `DaariMeta.agent_turn` is set `true` on agent
turns (tools / tool history); omitted for plain chat via `exclude_none`.
ADR-0004 checklist item checked. Covered by
`tests/unit/test_agent_turn_meta.py`.

### Hermetic hard 402 budget/quota burst ([#592](https://github.com/naveenreddyalka/daari/issues/592))

<!-- tracking:#592 -->
**Status:** Done (2026-09-17). `@pytest.mark.benchmark` bursts: N concurrent
chat requests after USD budget or `max_requests` exhausted → all 402,
`daari_rejects_total{kind="budget"|"request_quota"}` ≥ N, wall ceiling,
upstream must not run. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### Helm NOTES ServiceMonitor bearer and orgPool ([#595](https://github.com/naveenreddyalka/daari/issues/595))

<!-- tracking:#595 -->
**Status:** Done (2026-09-17). Post-install `NOTES.txt` echoes ServiceMonitor
`/metrics` scrape + Bearer/`bearerTokenSecret` when enabled, and org pool env
(including `baseUrl`) when `orgPool.enabled`. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_chart.py`.

---

### Time-boxed autodev dev-cycle loop ([#611](https://github.com/naveenreddyalka/daari/issues/611))

<!-- tracking:#611 -->
**Status:** Done (2026-09-17). `autodev-cycle` exports
`AUTODEV_DEADLINE_EPOCH` (job start + 50 min) and raises `timeout-minutes`
to 60; the agent loops pick → PR → auto-merge and stops picking with under
10 min left, exiting 0 instead of being killed mid-wait. Documented in
`docs/automations/dev-cycle.md` and `docs/AUTOMATION.md`. Contract test
`test_workflow_time_boxes_loop_before_job_timeout`.

### Doctor metrics_auth when API key protects /metrics ([#596](https://github.com/naveenreddyalka/daari/issues/596))

<!-- tracking:#596 -->
**Status:** Done (2026-09-17). Optional `metrics_auth` check: daemon up +
prometheus on + `server.api_key` set and unauthenticated `GET /metrics` → 401
warns with Bearer / `serviceMonitor.bearerTokenSecret` guidance; quiet when
prometheus off, no api_key, or scrape already open. Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_metrics_auth.py`.

### Team budget remaining Prometheus gauges ([#616](https://github.com/naveenreddyalka/daari/issues/616))

<!-- tracking:#616 -->
**Status:** Done (2026-09-17). `GET /metrics` exposes
`daari_team_budget_remaining_usd` / `_limit_usd` / `_remaining_hours` per team
USD window (scrape-time snapshot via `list_teams` + ledger). Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_prometheus.py`.

### Team rate-limit scope headers and gauges ([#617](https://github.com/naveenreddyalka/daari/issues/617))

<!-- tracking:#617 -->
**Status:** Done (2026-09-17). `X-RateLimit-Scope: key|team|model` on
success and 429 when a counter is active; `/metrics` exposes
`daari_team_rate_limit_remaining` / `_limit` for teams with rpm/tpm.
Docs: [headers.md](developer/reference/headers.md),
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md),
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_team_rate_limits.py` and
`tests/unit/test_prometheus.py`.

### RFC 7662 POST /introspect ([#618](https://github.com/naveenreddyalka/daari/issues/618))

<!-- tracking:#618 -->
**Status:** Done (2026-09-17). Authenticated `POST /introspect` (JSON or form
`token`) returns RFC 7662 `active` payloads for master/virtual keys without
leaking secrets; inactive tokens → `{"active": false}` / 200; no caller auth →
401. Docs: [mcp.md](developer/guides/clients/mcp.md),
[auth-and-keys.md](developer/guides/configuration/auth-and-keys.md). Covered by
`tests/unit/test_introspect.py`.

### Grafana MCP tool ingress panels ([#619](https://github.com/naveenreddyalka/daari/issues/619))

<!-- tracking:#619 -->
**Status:** Done (2026-09-17). Overview dashboard adds **MCP tool ingress by
outcome** (`sum by (outcome) (rate(daari_mcp_tool_calls_total[5m]))`). Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Hermetic soft request-quota warn burst ([#620](https://github.com/naveenreddyalka/daari/issues/620))

<!-- tracking:#620 -->
**Status:** Done (2026-09-17). Hermetic `@pytest.mark.benchmark` guard: N
concurrent soft-band request-quota requests (VK ledger prefilled to
`soft_budget_ratio`) all return 200 with `x-daari-quota-requests-warning:
soft`, `daari_soft_warnings_total{kind="request_quota"}` ≥ N under a wall
ceiling, and no hard 402. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### Soft USD budget warn header + soft_warnings{kind=budget} ([#626](https://github.com/naveenreddyalka/daari/issues/626))

<!-- tracking:#626 -->
**Status:** Done (2026-09-17). Soft-band USD windows emit
`x-daari-budget-warning: soft` and `daari_meta.warning=budget_warning`;
`daari_soft_warnings_total{kind="budget"}` increments on 2xx (hard 402 does
not). Hermetic concurrent soft-band burst under a wall ceiling. Docs:
[headers.md](developer/reference/headers.md),
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md),
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/unit/test_soft_warning_metrics.py` and
`tests/benchmark/test_hermetic_paths.py`.

### Grafana team budget and rate-limit remaining panels ([#627](https://github.com/naveenreddyalka/daari/issues/627))

<!-- tracking:#627 -->
**Status:** Done (2026-09-17). Overview dashboard adds **Team budget remaining
(USD)** (`daari_team_budget_remaining_usd` / `_limit_usd`) and **Team
rate-limit remaining** (`daari_team_rate_limit_remaining` / `_limit`). Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Stats tier p50/p95 latency ([#628](https://github.com/naveenreddyalka/daari/issues/628))

<!-- tracking:#628 -->
**Status:** Done (2026-09-17). `GET /v1/daari/stats` tier objects include
`p50_ms` / `p95_ms` from latency histogram buckets (same helper as TTFT).
Web-ui tier table already rendered these fields; DOM test pins non-dash
values. Docs: [web-ui README](https://github.com/naveenreddyalka/daari/blob/main/packages/web-ui/README.md). Covered by
`tests/unit/test_stats_cliff_counters.py` and web-ui DOM tests.

### Web-ui local pool backends ([#629](https://github.com/naveenreddyalka/daari/issues/629))

<!-- tracking:#629 -->
**Status:** Done (2026-09-17). Dashboard **Local pool backends** table renders
`stats.backends` (`id`, healthy, circuit, outstanding) with an empty-state
row when the pool is empty. Docs: [web-ui README](https://github.com/naveenreddyalka/daari/blob/main/packages/web-ui/README.md).
Covered by web-ui DOM tests.

### OTel daari.agent_turn on GenAI root spans ([#630](https://github.com/naveenreddyalka/daari/issues/630))

<!-- tracking:#630 -->
**Status:** Done (2026-09-17). `export_trace()` stamps boolean
`daari.agent_turn` on the GenAI root span when `daari_meta.agent_turn` is
set (true/false); omitted when unset. Docs:
[otel-genai.md](developer/guides/observability/otel-genai.md). Covered by
`tests/unit/test_otel_genai.py`.

### Grafana soft USD budget warnings panel ([#636](https://github.com/naveenreddyalka/daari/issues/636))

<!-- tracking:#636 -->
**Status:** Done (2026-09-17). Overview dashboard adds **Soft USD budget
warnings** (`rate(daari_soft_warnings_total{kind="budget"}[5m])`). Docs:
[metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md).
Covered by `tests/unit/test_grafana_dashboard.py`.

### Doctor soft_budget_ratio covers USD windows ([#637](https://github.com/naveenreddyalka/daari/issues/637))

<!-- tracking:#637 -->
**Status:** Done (2026-09-17). `daari doctor` warns when
`frontier.soft_budget_ratio=0` while any VK/team USD budget window is set
(same advisory as request-quota/RPM). Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_soft_budget_ratio.py`.

### Document USD soft budget warning in budgets guide ([#638](https://github.com/naveenreddyalka/daari/issues/638))

<!-- tracking:#638 -->
**Status:** Done (2026-09-17). `budgets-frontier.md` documents soft USD band →
`x-daari-budget-warning: soft`, `daari_meta.warning=budget_warning`, and
`daari_soft_warnings_total{kind="budget"}`, parallel to request-quota soft
band. Docs: [budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).

### Stats backend_summary counts ([#639](https://github.com/naveenreddyalka/daari/issues/639))

<!-- tracking:#639 -->
**Status:** Done (2026-09-17). `GET /v1/daari/stats` adds `backend_summary`
(`total` / `healthy` / `unhealthy` / `open_circuit`) derived from
`backends`. Docs: [traces-stats.md](developer/guides/observability/traces-stats.md),
[web-ui README](https://github.com/naveenreddyalka/daari/blob/main/packages/web-ui/README.md). Covered by
`tests/unit/test_local_pool.py`.

### Assert backend_summary on empty stats cliff maps ([#647](https://github.com/naveenreddyalka/daari/issues/647))

<!-- tracking:#647 -->
**Status:** Done (2026-09-18). `test_stats_includes_empty_cliff_maps` asserts
`backend_summary == {total:0, healthy:0, unhealthy:0, open_circuit:0}` so the
shared stats contract cannot drop the field on non-pool installs.

### Note backend_summary on architecture stats surface ([#648](https://github.com/naveenreddyalka/daari/issues/648))

<!-- tracking:#648 -->
**Status:** Done (2026-09-18). `docs/ARCHITECTURE.md` API table notes
`soft_warnings` / `rejects` and `backend_summary` on `GET /v1/daari/stats`.

### Prune shipped ENTERPRISE.md gap rows after soft-budget drain ([#649](https://github.com/naveenreddyalka/daari/issues/649))

<!-- tracking:#649 -->
**Status:** Done (2026-09-18). `docs/prd/ENTERPRISE.md` drops shipped night-of-17
rows (Anthropic L0 → hermetic 402) plus soft-budget follow-ons; changelog
bullet; watch rows only. Docs-only.

### Note agent_turn on daari_meta in architecture ([#653](https://github.com/naveenreddyalka/daari/issues/653))

<!-- tracking:#653 -->
**Status:** Done (2026-09-18). `docs/ARCHITECTURE.md` package map notes
`DaariMeta.agent_turn` (ADR-0004) on agent tool-history turns.

### Web-ui backend_summary counts ([#654](https://github.com/naveenreddyalka/daari/issues/654))

<!-- tracking:#654 -->
**Status:** Done (2026-09-18). Dashboard renders `backend_summary` (total /
healthy / unhealthy / open_circuit) above the local pool backends table.
Covered by `packages/web-ui/test/dashboard.test.js`.

### Expand package-map observability for stats cliff maps ([#656](https://github.com/naveenreddyalka/daari/issues/656))

<!-- tracking:#656 -->
**Status:** Done (2026-09-18). `package-map.md` `observability/` row notes
stats `soft_warnings` / `rejects` and `backend_summary` (link to traces-stats).

### Note stats tier p50/p95 in traces-stats ([#655](https://github.com/naveenreddyalka/daari/issues/655))

<!-- tracking:#655 -->
**Status:** Done (2026-09-18). `traces-stats.md` documents optional
`tiers.*.p50_ms` / `p95_ms` on `GET /v1/daari/stats`.

### Note daari stats JSON includes backend_summary ([#664](https://github.com/naveenreddyalka/daari/issues/664))

<!-- tracking:#664 -->
**Status:** Done (2026-09-18). `daari stats` CLI docstring notes the payload
includes `soft_warnings` / `rejects` and `backend_summary`.

### Document POST /introspect in architecture API table ([#657](https://github.com/naveenreddyalka/daari/issues/657))

<!-- tracking:#657 -->
**Status:** Done (2026-09-18). `docs/ARCHITECTURE.md` HTTP API table lists
`POST /introspect` (RFC 7662 virtual-key introspection).

### Mention backend_summary in metrics-prometheus.md ([#663](https://github.com/naveenreddyalka/daari/issues/663))

<!-- tracking:#663 -->
**Status:** Done (2026-09-18). `metrics-prometheus.md` notes
`backend_summary` on `GET /v1/daari/stats` (link to traces-stats).

### Assert POST /introspect in architecture API table ([#665](https://github.com/naveenreddyalka/daari/issues/665))

<!-- tracking:#665 -->
**Status:** Done (2026-09-18). `tests/unit/test_architecture_introspect.py`
asserts `docs/ARCHITECTURE.md` lists `POST /introspect` (RFC 7662).

### Note agent_turn in traces-stats meta section ([#666](https://github.com/naveenreddyalka/daari/issues/666))

<!-- tracking:#666 -->
**Status:** Done (2026-09-18). `traces-stats.md` `daari_meta` list includes
`agent_turn`.


### Cross-link backend_summary from savings-report ([#673](https://github.com/naveenreddyalka/daari/issues/673))

<!-- tracking:#673 -->
**Status:** Done (2026-09-18). `savings-report.md` links to traces-stats
`backend_summary` for local pool pressure beside spend.

### Emphasize open_circuit count on web-ui when > 0 ([#667](https://github.com/naveenreddyalka/daari/issues/667))

<!-- tracking:#667 -->
**Status:** Done (2026-09-18). Dashboard open-circuit metric uses `metric-warn`
when `backend_summary.open_circuit > 0`. Covered by
`packages/web-ui/test/dashboard.test.js`.

### Note soft_warnings/rejects on architecture metrics row ([#674](https://github.com/naveenreddyalka/daari/issues/674))

<!-- tracking:#674 -->
**Status:** Done (2026-09-18). `docs/ARCHITECTURE.md` `metrics.py` package row
mentions `soft_warnings` / `rejects` and `backend_summary` on stats.

### Assert daari stats CLI help mentions backend_summary ([#675](https://github.com/naveenreddyalka/daari/issues/675))

<!-- tracking:#675 -->
**Status:** Done (2026-09-18). `daari stats --help` contract test asserts
`backend_summary` appears in Typer help. Covered by
`tests/unit/test_stats_cli_help.py`.

### Repair metrics-prometheus series table after prose insert ([#679](https://github.com/naveenreddyalka/daari/issues/679))

<!-- tracking:#679 -->
**Status:** Done (2026-09-18). Moved mid-table `soft_warnings` / `backend_summary`
prose below the contiguous Series table in `metrics-prometheus.md`. Covered by
`tests/unit/test_metrics_prometheus_docs.py`.

### Sync CLI reference with Typer catalog ([#681](https://github.com/naveenreddyalka/daari/issues/681))

<!-- tracking:#681 -->
**Status:** Done (2026-09-18). `cli.md` lists all top-level Typer commands;
learn stale names removed; `route preview` documented. Covered by
`tests/unit/test_cli_reference_catalog.py`.

### Regenerate http-api.md to include POST /introspect ([#680](https://github.com/naveenreddyalka/daari/issues/680))

<!-- tracking:#680 -->
**Status:** Done (2026-09-18). Committed `http-api.md` includes
`| POST | /introspect |`; `test_gen_reference` asserts generator + on-disk.

### Assert daari doctor --help mentions --suggest-models ([#683](https://github.com/naveenreddyalka/daari/issues/683))

<!-- tracking:#683 -->
**Status:** Done (2026-09-18). `daari doctor --help` contract test asserts
`--suggest-models` appears in Typer help. Covered by
`tests/unit/test_doctor_cli_help.py`.
### Note soft_warnings/rejects cliff maps in traces-stats ([#682](https://github.com/naveenreddyalka/daari/issues/682))

<!-- tracking:#682 -->
**Status:** Done (2026-09-18). `traces-stats.md` documents `soft_warnings` /
`rejects` on `GET /v1/daari/stats` with a metrics-prometheus cross-link.
Covered by `tests/unit/test_traces_stats_docs.py`.

### Grafana tier-shadow samples panel ([#689](https://github.com/naveenreddyalka/daari/issues/689))

<!-- tracking:#689 -->
**Status:** Done (2026-09-18). Overview dashboard adds **Tier shadow
agree/disagree** on `daari_tier_shadow_samples_total`; metrics-prometheus
intro mentions the panel. Covered by `tests/unit/test_grafana_dashboard.py`.

### Contract-test boundary_decisions_total Prometheus export ([#691](https://github.com/naveenreddyalka/daari/issues/691))

<!-- tracking:#691 -->
**Status:** Done (2026-09-18). `test_boundary_decisions_counter` asserts
`daari_boundary_decisions_total{stage,label}` in `render_prometheus()`. Covered
by `tests/unit/test_prometheus.py`.

### Grafana boundary decisions panel ([#690](https://github.com/naveenreddyalka/daari/issues/690))

<!-- tracking:#690 -->
**Status:** Done (2026-09-18). Overview dashboard adds **Boundary decisions
by stage** on `daari_boundary_decisions_total`. Covered by
`tests/unit/test_grafana_dashboard.py`.


---

### Cross-link tier_shadow series in metrics-prometheus ([#693](https://github.com/naveenreddyalka/daari/issues/693))

<!-- tracking:#693 -->
**Status:** Done (2026-09-18). Series table row for
`daari_tier_shadow_samples_total{agreed}` with routing-tiers link; contract
test asserts presence. Covered by `tests/unit/test_metrics_prometheus_docs.py`.

### Assert prune --help documents retention stores ([#692](https://github.com/naveenreddyalka/daari/issues/692))

<!-- tracking:#692 -->
**Status:** Done (2026-09-18). `daari prune --help` contract test asserts
traces, ledger, audit, shadow, and tasks appear in Typer help. Covered by
`tests/unit/test_prune_cli_help.py`.

### Fix route preview stale --json in cli.md ([#699](https://github.com/naveenreddyalka/daari/issues/699))
### Assert report --help documents format and breakdown flags ([#701](https://github.com/naveenreddyalka/daari/issues/701))

<!-- tracking:#701 -->
**Status:** Done (2026-09-18). `daari report --help` contract test asserts
format, by-client, by-team, and by-user. Covered by
`tests/unit/test_report_cli_help.py`.

### Assert context clear --help documents L0/L1/CCS ([#700](https://github.com/naveenreddyalka/daari/issues/700))

<!-- tracking:#700 -->
**Status:** Done (2026-09-18). `daari context clear --help` contract test
asserts l0, l1, and ccs appear in Typer help. Covered by
`tests/unit/test_context_clear_cli_help.py`.

### Fix route preview stale --json in cli.md ([#699](https://github.com/naveenreddyalka/daari/issues/699))

<!-- tracking:#699 -->
**Status:** Done (2026-09-18). `cli.md` documents `--model` /
`--latency-budget-ms` for `route preview` (not `--json`). Covered by
`tests/unit/test_cli_reference_catalog.py`.

### Per-key and per-team model allowlists ([#708](https://github.com/naveenreddyalka/daari/issues/708))

<!-- tracking:#708 -->
**Status:** Done (2026-09-18). `VirtualKey` and `Team` take optional
`allowed_models` globs plus named `model_groups` from settings. Team and key
lists intersect. Denied gateway calls (chat, responses, embeddings, Anthropic
messages, Ollama facade) return 403 `model_not_allowed` and an
`auth.model_denied` audit row. Frontier fallback skips models outside the
list. Unset keeps the previous unrestricted behavior. Covered by
`tests/unit/test_model_allowlists.py`.

### Config validate and strict nested keys ([#710](https://github.com/naveenreddyalka/daari/issues/710))

<!-- tracking:#710 -->
**Status:** Done (2026-09-18). `daari config validate` reports unknown keys
(top-level and nested), type errors, and out-of-range values. `Settings.load`
warns on unknown nested keys via `daari.config` and fails when
`DAARI_STRICT_CONFIG=1` or `daari serve --strict`. `daari doctor` mentions
them on `config_keys`. Covered by `tests/unit/test_config_validate.py`.

### Per-request spend rows and chargeback export ([#709](https://github.com/naveenreddyalka/daari/issues/709))

<!-- tracking:#709 -->
**Status:** Done (2026-09-18). Opt-in `usage.spend` writes one row per completed
request (SQLite by default, Postgres when `observability.backend` is postgres).
`daari spend export --since --format csv|jsonl` streams rows; `spend_days`
prunes them. Off by default, the day ledger is unchanged. Covered by
`tests/unit/test_spend_export.py`.

### Master key overlap rotation ([#711](https://github.com/naveenreddyalka/daari/issues/711))

<!-- tracking:#711 -->
**Status:** Done (2026-09-18). `server.api_key` accepts a string or a list.
Every entry is checked with a constant-time compare. `secret://` refs resolve
per entry. An `auth.master_key_overlap` audit row stores the count, never the
secrets. `daari doctor` warns when more than two keys are active. Covered by
`tests/unit/test_master_key_overlap.py`.

### Responses cancel and delete ([#713](https://github.com/naveenreddyalka/daari/issues/713))

<!-- tracking:#713 -->
**Status:** Done (2026-09-18). `POST /v1/responses/{id}/cancel` is idempotent
(in-flight background jobs stay `cancelled`; terminal objects return 200).
`DELETE /v1/responses/{id}` removes the row so later GET is 404. Tenancy
matches GET (cross-key 404 + audit, master can act on any row). SQLite and
Postgres stores both implement `delete`. Covered by
`tests/unit/test_responses_tenancy.py`, `tests/unit/test_response_store.py`,
and `tests/unit/test_postgres_responses.py`.

### Per-provider and per-tier retry/timeout ([#712](https://github.com/naveenreddyalka/daari/issues/712))

<!-- tracking:#712 -->
**Status:** Done (2026-09-18). Each `frontier.providers` entry accepts optional
`timeout_s`, `retry_attempts`, and `retry_backoff_s`; unset fields inherit
`upstream.frontier_timeout_seconds` / `upstream.retry`. `models.timeout_s`
overrides the local timeout per L3/L4/L5. Failover spends one hop's budget
then advances; one timeout does not shrink the next slot. Route preview
returns `policy` and `chain`. Covered by
`tests/unit/test_provider_retry_timeout.py`.

### Local-first audio transcriptions ([#715](https://github.com/naveenreddyalka/daari/issues/715))

<!-- tracking:#715 -->
**Status:** Done (2026-09-18). `POST /v1/audio/transcriptions` forwards the
OpenAI multipart form to `asr.base_url` when set. With no local ASR the route
returns 501 unless `asr.frontier_fallback` is true, frontier is enabled, and a
key is present. Auth, request quotas, and rate limits apply; a successful
transcription counts as one request. Covered by
`tests/unit/test_audio_transcriptions.py`.

### Optional KEDA request-rate autoscaling ([#716](https://github.com/naveenreddyalka/daari/issues/716))

<!-- tracking:#716 -->
**Status:** Done (2026-09-18). `autoscaling.keda.enabled` (default false) renders
a KEDA ScaledObject on `sum(rate(daari_requests_total[1m]))` with a configurable
threshold. CPU HPA is unchanged. `minReplicaCount` above 1 is refused while
`postgres.enabled` is false. Covered by `tests/unit/test_helm_chart.py`.

### Daily request caps beside rpm ([#717](https://github.com/naveenreddyalka/daari/issues/717))

<!-- tracking:#717 -->
**Status:** Done (2026-09-19). `VirtualKey.rpd` and `Team.rpd` (0 = unlimited) use the
existing rate-limit backends on a 86400-second UTC day window, separate from rpm.
Key and team caps both apply; the tighter remaining counter wins. `daari keys
create/update --rpd` and `team-create/update --rpd` persist it, and export/import
round-trips it. A deny is 429 naming `rpd`. Covered by
`tests/unit/test_daily_request_caps.py`.

### Cross-link boundary decisions in the boundaries guide ([#702](https://github.com/naveenreddyalka/daari/issues/702))

<!-- tracking:#702 -->
**Status:** Done (2026-09-19). The boundaries guide Observe subsection links
`daari_boundary_decisions_total` and `metrics-prometheus.md`. Covered by
`tests/unit/test_boundaries_docs.py`.

### Document escalations and errors series ([#703](https://github.com/naveenreddyalka/daari/issues/703))

<!-- tracking:#703 -->
**Status:** Done (2026-09-19). metrics-prometheus intro names the Grafana
**Escalations & errors** panel, and the series table rows
`daari_escalations_total` with companion `daari_errors_total`. Covered by
`tests/unit/test_metrics_prometheus_docs.py`.

### Surface rpd on introspect and keys list ([#730](https://github.com/naveenreddyalka/daari/issues/730))

<!-- tracking:#730 -->
**Status:** Done (2026-09-19). `POST /introspect` includes `rpd` when the key's
day cap is set, and `daari keys list` prints an `rpd` column. Zero stays
omitted, matching rpm. Covered by `tests/unit/test_introspect.py` and
`tests/unit/test_virtual_keys.py`.

### Scrape team rpd remaining ([#731](https://github.com/naveenreddyalka/daari/issues/731))

<!-- tracking:#731 -->
**Status:** Done (2026-09-19). `team_rate_gauges` emits `kind="rpd"` on the
86400-second window for teams with a day cap. Prometheus renders it next to
rpm/tpm. Covered by `tests/unit/test_rate_limit.py` and
`tests/unit/test_prometheus.py`.

### Doctor warns when rpm has no daily cap ([#732](https://github.com/naveenreddyalka/daari/issues/732))

<!-- tracking:#732 -->
**Status:** Done (2026-09-19). `daari doctor` warns when a key or team has
`rpm > 0` and `rpd == 0`, naming both `rpd` and the key or team. A set day
cap, or no rpm, stays quiet. Covered by
`tests/unit/test_doctor_soft_budget_ratio.py`.

### Document rpd on keys guides ([#733](https://github.com/naveenreddyalka/daari/issues/733))

<!-- tracking:#733 -->
**Status:** Done (2026-09-19). Virtual-keys examples include `--rpd` (`0` =
unlimited) and the config reference notes the day cap is per key/team, not a
`rate_limit` field, with a link to the auth guide. Covered by
`tests/unit/test_rpd_docs.py`.

### Transcription model allowlists ([#739](https://github.com/naveenreddyalka/daari/issues/739))

<!-- tracking:#739 -->
**Status:** Done (2026-09-19). `POST /v1/audio/transcriptions` returns 403 `model_not_allowed` when the resolved model (`asr.model`, else the form model) is outside the key or team allowlist, and does not call the ASR upstream. Unset allowlists stay unrestricted.

### Daily-cap Retry-After ([#738](https://github.com/naveenreddyalka/daari/issues/738))

<!-- tracking:#738 -->
**Status:** Done (2026-09-19). An `rpd` 429 sets `Retry-After` to the seconds until the UTC day boundary. rpm/tpm still use `rate_limit.retry_after_seconds`.

### Team rpd on stats and dashboard ([#741](https://github.com/naveenreddyalka/daari/issues/741))

<!-- tracking:#741 -->
**Status:** Done (2026-09-19). `GET /v1/daari/stats` includes `team_rate_limits` (`team`, `kind`, `limit`, `remaining`), including `rpd`. The web dashboard renders one row per entry. Covered by `tests/unit/test_stats_team_rate_limits.py` and `packages/web-ui/test/dashboard.test.js`.

### Doctor ASR probe ([#740](https://github.com/naveenreddyalka/daari/issues/740))

<!-- tracking:#740 -->
**Status:** Done (2026-09-19). `daari doctor` warns when `asr.base_url` is unreachable and when `asr.frontier_fallback` is set without frontier or a resolvable key. Unconfigured ASR stays quiet. Covered by `tests/unit/test_doctor_asr.py`.

### Per-key rpd scrape ([#742](https://github.com/naveenreddyalka/daari/issues/742))

<!-- tracking:#742 -->
**Status:** Done (2026-09-19). Prometheus emits `daari_key_rate_limit_remaining` / `_limit` for keys with `rpd > 0`, labeled by key name. A scrape does not consume the cap. Covered by `tests/unit/test_prometheus.py`.

### Per-key rpd on stats and dashboard ([#749](https://github.com/naveenreddyalka/daari/issues/749))

<!-- tracking:#749 -->
**Status:** Done (2026-09-19). `GET /v1/daari/stats` includes `key_rate_limits` for keys with `rpd > 0`. A stats read does not consume the cap. The dashboard renders one row per entry. Covered by `tests/unit/test_stats_key_rate_limits.py`.

### Per-key rpd Grafana panel ([#750](https://github.com/naveenreddyalka/daari/issues/750))

<!-- tracking:#750 -->
**Status:** Done (2026-09-19). Overview Grafana charts `daari_key_rate_limit_remaining` vs `_limit` under **Key rate-limit remaining**, legend by key name and kind. Covered by `tests/unit/test_grafana_dashboard.py`.

### Transcription chargeback rows ([#751](https://github.com/naveenreddyalka/daari/issues/751))

<!-- tracking:#751 -->
**Status:** Done (2026-09-19). A successful transcription writes a spend row with tier `asr` or `L6` and the caller's key and team, so chargeback export can tell local ASR from frontier fallback. Allowlist 403 and unconfigured 501 do not write a row. Covered by `tests/unit/test_audio_transcriptions.py`.

### Chargeback guide names transcription tiers ([#756](https://github.com/naveenreddyalka/daari/issues/756))

<!-- tracking:#756 -->
**Status:** Done (2026-09-19). The chargeback guide states that a successful transcription exports as `asr` or `L6`, and that allowlist 403 / unconfigured 501 write no row. Covered by `tests/unit/test_chargeback_docs.py`.

### Embedding chargeback rows ([#755](https://github.com/naveenreddyalka/daari/issues/755))

<!-- tracking:#755 -->
**Status:** Done (2026-09-19). `POST /v1/embeddings` writes a spend row with tier `embed` and the caller's key and team. An unknown model returns 400 and writes no row. Covered by `tests/unit/test_embeddings.py`.

### Tenant cache scope ([#768](https://github.com/naveenreddyalka/daari/issues/768))

<!-- tracking:#768 -->
**Status:** Done (2026-09-19). Virtual keys and teams take an optional `cache_scope` (`global` default, `team`, `key`). Team and key scopes fold `team_id` or `key_id` into L0, Redis L0, and L1; `global` keeps today's cache hashes. Covered by `tests/unit/test_cache_scope.py`.

### Embed and ASR latency ([#762](https://github.com/naveenreddyalka/daari/issues/762))

<!-- tracking:#762 -->
**Status:** Done (2026-09-19). Embedding cache misses and local or frontier transcriptions record a positive `latency_ms` on the `embed`, `asr`, and `L6` histograms. Covered by `tests/unit/test_embeddings.py` and `tests/unit/test_audio_transcriptions.py`.

### Helm Ollama base URL ([#763](https://github.com/naveenreddyalka/daari/issues/763))

<!-- tracking:#763 -->
**Status:** Done (2026-09-19). `ollama.baseUrl` sets `DAARI_OLLAMA__BASE_URL` for the embedder and L1. Empty leaves the image default. Distinct from `orgPool`. Covered by `tests/unit/test_helm_chart.py`.

### Doctor embed probe ([#764](https://github.com/naveenreddyalka/daari/issues/764))

<!-- tracking:#764 -->
**Status:** Done (2026-09-19). When L1 is on, `daari doctor` posts one embed request and fails the check if the endpoint errors or returns no vector. L1 off skips the probe. Covered by `tests/unit/test_doctor_embeddings.py`.

### Audio upload TPM ([#765](https://github.com/naveenreddyalka/daari/issues/765))

<!-- tracking:#765 -->
**Status:** Done (2026-09-19). Multipart `POST /v1/audio/transcriptions` charges TPM from `len(file_bytes) // 4` instead of 1. JSON chat and embeddings still use the character estimate. A TPM denial is still 429 with `Retry-After`. Covered by `tests/unit/test_rate_limit.py`.

### Client disconnect cancels upstream ([#769](https://github.com/naveenreddyalka/daari/issues/769))

<!-- tracking:#769 -->
**Status:** Done (2026-09-19). Non-streaming chat, Anthropic, and Responses calls cancel the router task when the client disconnects, so the executor sees `CancelledError`. Closing a stream stops the upstream generator and records `daari_cancelled_requests_total{phase}` plus a `request_cancelled` gateway event. Cancelled requests do not add a second ledger row. Covered by `tests/unit/test_client_disconnect.py`.

### Selective cache invalidation ([#770](https://github.com/naveenreddyalka/daari/issues/770))

<!-- tracking:#770 -->
**Status:** Done (2026-09-19). `ExactCache` and `RedisExactCache` delete by served model or entry hash (Redis `DELETE`, not a no-op). L1 filters on `context_key` / `answer_hash`. `POST /v1/daari/cache/invalidate` and `daari cache invalidate` return removed counts and log `cache_invalidate`. Redis `daari cache prune` says expiry is TTL and does not scan. Covered by `tests/unit/test_cache_invalidate.py`.

### Request log retention ([#772](https://github.com/naveenreddyalka/daari/issues/772))

<!-- tracking:#772 -->
**Status:** Done (2026-09-19). `observability.retention.request_log_days` (default 0) folds `cursor-requests.log` into `prune_all`. Rotated backups that are entirely old are deleted; the active file keeps newer lines. `daari prune` prints a `request_log` line. Covered by `tests/unit/test_retention.py`.

### Request deadline across hops ([#771](https://github.com/naveenreddyalka/daari/issues/771))

<!-- tracking:#771 -->
**Status:** Done (2026-09-19). Optional `X-Daari-Deadline-Ms` (wins) and `upstream.request_deadline_seconds` bound the escalation chain. Each upstream call uses `min(tier timeout, remaining)`; a spent budget returns 504 naming the deadline, records `daari_request_deadline_exceeded_total`, and does not call frontier. Streaming applies the budget to time-to-first-token only. Covered by `tests/unit/test_request_deadline.py`.

### Helm local ASR base URL ([#757](https://github.com/naveenreddyalka/daari/issues/757))

<!-- tracking:#757 -->
**Status:** Done (2026-09-19). `asr.baseUrl` (empty by default) sets `DAARI_ASR__BASE_URL` on the Deployment when non-empty, so a cluster can point transcriptions at an on-box whisper/vLLM server. Covered by `tests/unit/test_helm_chart.py`.

### Audio translations ([#758](https://github.com/naveenreddyalka/daari/issues/758))

<!-- tracking:#758 -->
**Status:** Done (2026-09-19). `POST /v1/audio/translations` forwards multipart audio to `{asr.base_url}/audio/translations` and returns JSON `text`. Unconfigured ASR is 501 with no upload; `response_format` other than `json` is 400. Covered by `tests/unit/test_audio_translations.py`.

### Batch Ollama embeddings ([#766](https://github.com/naveenreddyalka/daari/issues/766))

<!-- tracking:#766 -->
**Status:** Done (2026-09-20). Cache-miss list inputs go out as one `POST /api/embed` with `input` string[]; L0 hits stay off the wire. Single-string embed is a batch of one. A 404 on `/api/embed` falls back to per-string `/api/embeddings`. Covered by `tests/unit/test_embed_batch.py`.

### Helm request deadline and log retention ([#786](https://github.com/naveenreddyalka/daari/issues/786))

<!-- tracking:#786 -->
**Status:** Done (2026-09-20). `upstream.requestDeadlineSeconds` and `observability.retention.requestLogDays` set `DAARI_UPSTREAM__REQUEST_DEADLINE_SECONDS` and `DAARI_OBSERVABILITY__RETENTION__REQUEST_LOG_DAYS` when non-empty. Defaults omit both. Covered by `tests/unit/test_helm_chart.py`.

### Cancel embed and ASR on disconnect ([#787](https://github.com/naveenreddyalka/daari/issues/787))

<!-- tracking:#787 -->
**Status:** Done (2026-09-20). Embeddings and audio transcription/translation wrap upstream work in `await_unless_disconnected` and return 499 with `daari_cancelled_requests_total{phase=embed|asr|translation}`. Covered by `tests/unit/test_client_disconnect.py`.

### Grafana cancelled and deadline panels ([#788](https://github.com/naveenreddyalka/daari/issues/788))

<!-- tracking:#788 -->
**Status:** Done (2026-09-20). Overview dashboard charts `daari_cancelled_requests_total` by phase and `daari_request_deadline_exceeded_total`; metrics docs list the deadline series. Covered by `tests/unit/test_grafana_dashboard.py`.

### Cache invalidate by team or key scope ([#790](https://github.com/naveenreddyalka/daari/issues/790))

<!-- tracking:#790 -->
**Status:** Done (2026-09-20). L0 `put` persists optional `scope` (`team:<id>` /
`key:<id>`); `invalidate(team_id=…)` / `invalidate(key_id=…)` drop matching L0
rows and L1 rows whose `context_key` contains that segment. CLI
`--team` / `--key` and admin `team_id` / `key_id` wired. Covered by
`tests/unit/test_cache_invalidate.py`.

### Ollama /api/show thinking controls ([#789](https://github.com/naveenreddyalka/daari/issues/789))

<!-- tracking:#789 -->
**Status:** Done (2026-09-20). When facade capabilities include `thinking`,
`POST /api/show` also returns `thinking: {values, default}` with levels
`low`/`medium`/`high` (aligned with `ollama_think`; no `max`). Plain models
omit the object; `/api/tags` stays capability-string-only. Covered by
`tests/unit/test_ollama_show_thinking.py`.

### Cancel Ollama facade non-stream on disconnect ([#797](https://github.com/naveenreddyalka/daari/issues/797))

<!-- tracking:#797 -->
**Status:** Done (2026-09-20). Non-stream `/api/chat` and `/api/generate` wrap
`router.route` in `await_unless_disconnected` (phase `chat`) and return 499 on
disconnect. Streaming NDJSON unchanged. Covered by
`tests/unit/test_client_disconnect.py`.

### Cancel MCP tools/call on disconnect ([#798](https://github.com/naveenreddyalka/daari/issues/798))

<!-- tracking:#798 -->
**Status:** Done (2026-09-20). Router-backed MCP `tools/call` and legacy
`/v1/mcp/query` wrap work in `await_unless_disconnected` (phase `mcp`) and
return 499 on disconnect. Background MCP tasks stay unwrapped. Covered by
`tests/unit/test_client_disconnect.py`.

### Audio translation TPM uses upload bytes ([#796](https://github.com/naveenreddyalka/daari/issues/796))

<!-- tracking:#796 -->
**Status:** Done (2026-09-20). Multipart `POST /v1/audio/translations` charges
TPM from `len(file_bytes) // 4` like transcriptions; chat/embeddings stay on
the character estimate. Covered by `tests/unit/test_rate_limit.py`.

### Document cache invalidate --team/--key and refresh http-api ([#800](https://github.com/naveenreddyalka/daari/issues/800))

<!-- tracking:#800 -->
**Status:** Done (2026-09-20). `org-cache.md` documents `--team` / `--key` and
admin `team_id` / `key_id`. Regenerated `http-api.md` lists
`POST /v1/audio/translations` and `POST /v1/daari/cache/invalidate`. Covered by
`tests/unit/test_gen_reference.py`.

### Document request deadline header and config ([#799](https://github.com/naveenreddyalka/daari/issues/799))

<!-- tracking:#799 -->
**Status:** Done (2026-09-20). `headers.md` documents `X-Daari-Deadline-Ms`
(504 / `request_deadline_exceeded`; stream = TTFT-only). `config.md` lists
`upstream.request_deadline_seconds`. Covered by `tests/unit/test_deadline_docs.py`.

### Distinct chargeback tier for audio translations ([#807](https://github.com/naveenreddyalka/daari/issues/807))

<!-- tracking:#807 -->
**Status:** Done (2026-09-20). Local `/v1/audio/translations` spend/ledger
rows use tier `translation` (frontier stays `L6`); transcriptions stay `asr`.
Chargeback guide updated. Covered by `tests/unit/test_audio_translations.py`.

### Redis L0 age prune when TTL is off ([#806](https://github.com/naveenreddyalka/daari/issues/806))

<!-- tracking:#806 -->
**Status:** Done (2026-09-20). When `cache.l0.ttl_seconds == 0`, Redis L0
`prune` deletes keys whose stored `t` is older than 7 days; when TTL is on,
prune stays no-scan. CLI reports the count. Covered by
`tests/unit/test_redis_cache.py`.

### Hermetic happy-path chat leaves cancel counter at zero ([#808](https://github.com/naveenreddyalka/daari/issues/808))

<!-- tracking:#808 -->
**Status:** Done (2026-09-20). Non-stream `/v1/chat/completions` with a fast
executor returns 200 and does not increment `daari_cancelled_requests_total`
for phase `chat`. Covered by `tests/unit/test_client_disconnect.py`.

### Request deadline on audio and embeddings ([#814](https://github.com/naveenreddyalka/daari/issues/814))

<!-- tracking:#814 -->
**Status:** Done (2026-09-20). `X-Daari-Deadline-Ms` (and
`upstream.request_deadline_seconds`) binds on `/v1/audio/transcriptions`,
`/v1/audio/translations`, and `/v1/embeddings`; upstream httpx timeouts use
`nonstream_timeout` / remaining budget. Exhaustion returns 504
`request_deadline_exceeded` and increments `daari_request_deadline_exceeded_total`.
Covered by `tests/unit/test_request_deadline.py`.

### Request deadline on Ollama facade ([#815](https://github.com/naveenreddyalka/daari/issues/815))

<!-- tracking:#815 -->
**Status:** Done (2026-09-20). `/api/chat` and `/api/generate` accept
`X-Daari-Deadline-Ms` into `RequestMeta.deadline_ms` so the router binds the
same wall-clock budget as OpenAI chat. Already-spent budgets return 504 before
NDJSON streaming starts. Covered by `tests/unit/test_request_deadline.py`.

### Daemon cache invalidate Bearer under SSO ([#816](https://github.com/naveenreddyalka/daari/issues/816))

<!-- tracking:#816 -->
**Status:** Done (2026-09-20). `daari cache invalidate` sends
`Authorization: Bearer` (master key or `--token`) when SSO admin gate is
active; missing credentials yield a clear "SSO token required" error.
Covered by `tests/unit/test_cache_invalidate.py`.

### Config validate ASR frontier_fallback ([#817](https://github.com/naveenreddyalka/daari/issues/817))

<!-- tracking:#817 -->
**Status:** Done (2026-09-20). `daari config validate` reports when
`asr.frontier_fallback` is true but frontier is disabled or no API key
resolves (empty `asr.base_url` — fallback-only path). Covered by
`tests/unit/test_config_validate.py`.

### Request deadline on MCP tools/call ([#827](https://github.com/naveenreddyalka/daari/issues/827))

<!-- tracking:#827 -->
**Status:** Done (2026-09-20). MCP `tools/call` (JSON-RPC `/mcp` and legacy
query) binds `X-Daari-Deadline-Ms` before tool execution; exhaustion returns
504 `request_deadline_exceeded`. Covered by `tests/unit/test_mcp_server.py`.

### Docs: deadline header on audio and embeddings ([#824](https://github.com/naveenreddyalka/daari/issues/824))

<!-- tracking:#824 -->
**Status:** Done (2026-09-20). `docs/developer/reference/headers.md` lists
audio transcriptions/translations and embeddings among
`X-Daari-Deadline-Ms` surfaces. Covered by `tests/unit/test_deadline_docs.py`.

### Docs: spend export --tier filter ([#825](https://github.com/naveenreddyalka/daari/issues/825))

<!-- tracking:#825 -->
**Status:** Done (2026-09-20). Chargeback guide documents `daari spend export
--tier` with `asr` / `embed` examples. Covered by
`tests/unit/test_chargeback_docs.py`.

### Spend export --tier filter ([#818](https://github.com/naveenreddyalka/daari/issues/818))

<!-- tracking:#818 -->
**Status:** Done (2026-09-20). `daari spend export --tier` filters chargeback
rows by the ledger `tier` column (combinable with `--key` / `--team`). Covered
by `tests/unit/test_spend_export.py`.

### Client guides document /api/show thinking controls ([#809](https://github.com/naveenreddyalka/daari/issues/809))

<!-- tracking:#809 -->
**Status:** Done (2026-09-20). ChatGPT Desktop and IntelliJ guides note that
`/api/show` returns `thinking` controls (`low`/`medium`/`high`, default
`medium`) when the capability is advertised. Covered by
`tests/unit/test_thinking_controls_docs.py`.

### Cache invalidate --help documents --token ([#826](https://github.com/naveenreddyalka/daari/issues/826))

<!-- tracking:#826 -->
**Status:** Done (2026-09-20). CLI help contract asserts `daari cache invalidate
--help` mentions `--token` for SSO daemon auth. Covered by
`tests/unit/test_cache_invalidate_cli_help.py`.

### Docs: cache invalidate --token ([#828](https://github.com/naveenreddyalka/daari/issues/828))

<!-- tracking:#828 -->
**Status:** Done (2026-09-20). `cli.md` and org-cache guide document
`cache invalidate --token` for SSO/master Bearer. Covered by
`tests/unit/test_cache_invalidate_docs.py`.
### Unit tests for ASR frontier_fallback findings ([#834](https://github.com/naveenreddyalka/daari/issues/834))

<!-- tracking:#834 -->
**Status:** Done (2026-09-20). Direct unit coverage for
`asr_frontier_fallback_findings`. Covered by
`tests/unit/test_config_validate.py`.

### Batch RPM/TPM/RPD + tenant meta on drain ([#840](https://github.com/naveenreddyalka/daari/issues/840))

<!-- tracking:#840 -->
**Status:** Done (2026-09-20). Batch drain charges virtual-key RPM/TPM/RPD
(and team caps), copies `key_id` / `team_id` / `cache_scope` onto item
`RequestMeta`, and records structured 429 / 403 item failures for rate
limit and model allowlist denials. Master / no-auth batches stay open.
Covered by `tests/unit/test_batches.py`.

### Helm master key, rate limits, frontier ([#842](https://github.com/naveenreddyalka/daari/issues/842))

<!-- tracking:#842 -->
**Status:** Done (2026-09-20). Chart values `server.apiKeySecret`,
`rateLimit.*`, and `frontier.*` wire `DAARI_SERVER__API_KEY`,
`DAARI_RATE_LIMIT__*`, and frontier enable/secret env; NOTES and
capacity-helm document multi-replica combos. Covered by
`tests/unit/test_helm_chart.py`.

### L1 namespace includes embedding model ([#845](https://github.com/naveenreddyalka/daari/issues/845))

<!-- tracking:#845 -->
**Status:** Done (2026-09-20). L1 `context_key` folds in `cache.l1.embedding_model`
so switching embedders yields clean misses; trim prefers dropping stale-model
rows. `upgrade.md` updated. Covered by `tests/unit/test_semantic_cache.py`.

### MCP virtual-key governance on tools/call ([#839](https://github.com/naveenreddyalka/daari/issues/839))

<!-- tracking:#839 -->
**Status:** Done (2026-09-20). MCP `tools/call` (route + provider execute)
applies `apply_auth_claims_to_meta` so virtual keys carry `tier_cap`,
`cache_scope`, `key_id`, and `team_id`; disallowed models return the same
403 `model_not_allowed` shape and audit rows as chat; spend and L0 cache
scope follow the key. Covered by `tests/unit/test_mcp_vk_governance.py`.

### Embedding L0 honors cache_scope ([#841](https://github.com/naveenreddyalka/daari/issues/841))

<!-- tracking:#841 -->
**Status:** Done (2026-09-20). `POST /v1/embeddings` and Ollama `/api/embed`
apply virtual-key `cache_scope` / `key_id` / `team_id` to embed L0 keys so
scoped tenants do not share vectors; `daari cache invalidate --key/--team`
removes those entries. Covered by `tests/unit/test_embeddings.py`.

### CLI models warm preload ([#843](https://github.com/naveenreddyalka/daari/issues/843))

<!-- tracking:#843 -->
**Status:** Done (2026-09-20). `daari models warm` loads configured L3–L5 and
the embed model via Ollama generate/embeddings; `onboard --warm` runs it after
pull; doctor optional `warm_models` hints when the daemon is up but `/api/ps`
is cold. Covered by `tests/unit/test_models_warm.py`.
### Opt-in frontier failover when local pool is down ([#846](https://github.com/naveenreddyalka/daari/issues/846))

<!-- tracking:#846 -->
**Status:** Done (2026-09-20). `routing.local_pool.frontier_fallback` (default
false) escalates chat to L6 when every local backend for the chosen tier is
unavailable, respecting `no_frontier`, allowlists, budgets, and PII scrub.
Event `local_pool_frontier_fallback`. Covered by
`tests/unit/test_local_pool.py`.

### Local-first POST /v1/audio/speech TTS ([#847](https://github.com/naveenreddyalka/daari/issues/847))

<!-- tracking:#847 -->
**Status:** Done (2026-09-20). `tts.base_url` proxies OpenAI-shaped
`POST /v1/audio/speech` to a local TTS server; unconfigured returns 501
`tts_unavailable`. Virtual-key allowlists, RPM, deadlines, and disconnect
cancel apply; spend ledger uses tier `tts`. Covered by
`tests/unit/test_speech.py`.

### Per-key priority classes on the admission gate ([#848](https://github.com/naveenreddyalka/daari/issues/848))

<!-- tracking:#848 -->
**Status:** Done (2026-09-20). Virtual keys/teams accept `priority`
(`high`|`normal`|`low`); the global in-flight gate admits by priority then
FIFO. Batch drain acquires at `low`. Covered by
`tests/unit/test_rate_limit.py`.

### Export gateway events as OTLP logs ([#849](https://github.com/naveenreddyalka/daari/issues/849))

<!-- tracking:#849 -->
**Status:** Done (2026-09-20). Opt-in `observability.otlp_logs` emits each
`log_gateway_event` as an OTel LogRecord (event name + attributes) on the
same OTLP endpoint as traces/metrics, correlated with the active span when
present; fail-open. Covered by `tests/unit/test_otel_logs.py`.

### Docs: MCP tools/call honors X-Daari-Deadline-Ms ([#835](https://github.com/naveenreddyalka/daari/issues/835))

<!-- tracking:#835 -->
**Status:** Done (2026-09-20). MCP guide documents `tools/call` +
`X-Daari-Deadline-Ms` / 504 `request_deadline_exceeded`; headers contract
asserts the same. Covered by `tests/unit/test_deadline_docs.py`.

### CLI reference mentions spend export --tier ([#836](https://github.com/naveenreddyalka/daari/issues/836))

<!-- tracking:#836 -->
**Status:** Done (2026-09-20). `cli.md` lists `spend export` with `--tier` and
links the chargeback guide. Covered by `tests/unit/test_chargeback_docs.py`.

### Grafana deadline panel covers audio/embed/MCP ([#837](https://github.com/naveenreddyalka/daari/issues/837))

<!-- tracking:#837 -->
**Status:** Done (2026-09-20). Overview panel description and metrics docs note
deadlines are not chat-only (audio, embeddings, MCP `tools/call`); panel still
scrapes `daari_request_deadline_exceeded_total`. Covered by
`tests/unit/test_grafana_dashboard.py`.

### Skip resolved stall issues in autodev --pick ([#857](https://github.com/naveenreddyalka/daari/issues/857))

<!-- tracking:#857 -->
**Status:** Done (2026-09-20). Stall tickets whose referenced PR is no longer
open (merged/closed) are skipped by `autodev_backlog.py --pick` so they cannot
block the backlog after conflict repair. Covered by
`tests/unit/test_autodev_backlog.py`.

### CLI --priority for admission QoS ([#868](https://github.com/naveenreddyalka/daari/issues/868))

<!-- tracking:#868 -->
**Status:** Done (2026-09-21). `daari keys create` / `team-create` accept
`--priority high|normal|low`; list shows `prio`; Postgres VK schema stores
`priority` on keys and teams. Covered by `tests/unit/test_keys_priority_cli.py`.

### Doctor warns when request deadline unset ([#867](https://github.com/naveenreddyalka/daari/issues/867))

<!-- tracking:#867 -->
**Status:** Done (2026-09-21). Optional doctor check `request_deadline` fails when
`upstream.request_deadline_seconds` is unset or `<= 0`, passes with a positive
value. Documented in doctor-health. Covered by
`tests/unit/test_doctor_deadline.py`.

### Helm exposes tts.baseUrl ([#870](https://github.com/naveenreddyalka/daari/issues/870))

<!-- tracking:#870 -->
**Status:** Done (2026-09-21). Chart `tts.baseUrl` mounts `DAARI_TTS__BASE_URL`
when set; empty default omits the env. Documented in capacity-helm. Covered by
`tests/unit/test_helm_chart.py`.

### Doctor probes TTS reachability ([#869](https://github.com/naveenreddyalka/daari/issues/869))

<!-- tracking:#869 -->
**Status:** Done (2026-09-21). Optional doctor check `tts` probes
`{tts.base_url}/models` when configured; unreachable fails optionally; empty
config stays quiet (501 path). Documented in doctor-health. Covered by
`tests/unit/test_doctor_tts.py`.


### Docs: virtual-keys --priority ([#877](https://github.com/naveenreddyalka/daari/issues/877))

<!-- tracking:#877 -->
**Status:** Done (2026-09-21). Virtual-keys guide documents admission
`--priority high|normal|low` and the list `prio` column. Covered by
priority docs contract tests.

### Docs: speech under X-Daari-Deadline-Ms ([#871](https://github.com/naveenreddyalka/daari/issues/871))

<!-- tracking:#871 -->
**Status:** Done (2026-09-21). `headers.md` lists `POST /v1/audio/speech` among
deadline-honoring routes; `test_deadline_docs` asserts it. Covered by
`tests/unit/test_deadline_docs.py`.



### Doctor surfaces local_pool frontier failover ([#879](https://github.com/naveenreddyalka/daari/issues/879))

<!-- tracking:#879 -->
**Status:** Done (2026-09-21). Optional doctor check calls
`local_pool_frontier_fallback_findings` and fails when failover is on without
frontier.enabled. Documented in doctor-health. Covered by
`tests/unit/test_doctor_local_pool_failover.py`.

### Doctor warns otlp_logs without OTEL endpoint ([#878](https://github.com/naveenreddyalka/daari/issues/878))

<!-- tracking:#878 -->
**Status:** Done (2026-09-21). Optional doctor check `otlp_logs` fails when
`observability.otlp_logs` is true without `OTEL_EXPORTER_OTLP_ENDPOINT`.
Documented in doctor-health. Covered by `tests/unit/test_doctor_otlp_logs.py`.



### Docs: otlp_logs in otel-genai guide ([#881](https://github.com/naveenreddyalka/daari/issues/881))

<!-- tracking:#881 -->
**Status:** Done (2026-09-21). Contract test asserts otel-genai documents
`otlp_logs` and `OTEL_EXPORTER_OTLP_ENDPOINT` beside traces/metrics. Covered by
`tests/unit/test_otel_docs.py`.

### Docs: capacity-helm documents tts.baseUrl ([#880](https://github.com/naveenreddyalka/daari/issues/880))

<!-- tracking:#880 -->
**Status:** Done (2026-09-21). Contract test asserts capacity-helm mentions
`tts.baseUrl` and `DAARI_TTS__BASE_URL`. Covered by
`tests/unit/test_capacity_helm_docs.py`.

### Helm observability.otlpLogs + OTEL endpoint ([#888](https://github.com/naveenreddyalka/daari/issues/888))

<!-- tracking:#888 -->
**Status:** Done (2026-09-21). Chart `observability.otlpLogs` /
`otlpEndpoint` mount `DAARI_OBSERVABILITY__OTLP_LOGS` and
`OTEL_EXPORTER_OTLP_ENDPOINT`; defaults omit both. Documented in
capacity-helm. Covered by `tests/unit/test_helm_chart.py`.

### Helm localPool.frontierFallback ([#887](https://github.com/naveenreddyalka/daari/issues/887))

<!-- tracking:#887 -->
**Status:** Done (2026-09-21). Chart `localPool.frontierFallback` mounts
`DAARI_ROUTING__LOCAL_POOL__FRONTIER_FALLBACK` when true; default omits env.
Documented in capacity-helm. Covered by `tests/unit/test_helm_chart.py`.

### Docs: local text-to-speech backend guide ([#890](https://github.com/naveenreddyalka/daari/issues/890))

<!-- tracking:#890 -->
**Status:** Done (2026-09-21). New `backends/tts.md`; overview and
clients-and-gateways link it for `/v1/audio/speech`. Covered by
`tests/unit/test_tts_docs.py`.

### TTS disconnect cancelled_requests phase=tts ([#889](https://github.com/naveenreddyalka/daari/issues/889))

<!-- tracking:#889 -->
**Status:** Done (2026-09-21). Unit coverage for speech disconnect 499 +
`daari_cancelled_requests_total{phase="tts"}`; metrics-prometheus lists `tts`.
Covered by `tests/unit/test_client_disconnect.py` and
`tests/unit/test_metrics_prometheus_docs.py`.

### Helm tts.model and tts.voice ([#900](https://github.com/naveenreddyalka/daari/issues/900))

<!-- tracking:#900 -->
**Status:** Done (2026-09-21). Chart `tts.model` / `tts.voice` mount
`DAARI_TTS__MODEL` / `DAARI_TTS__VOICE` when set; empty defaults omit env.
Also wires `tts.baseUrl` so capacity-helm matches. Covered by
`tests/unit/test_helm_chart.py`.

### Doctor scoped_cache_fleet check ([#891](https://github.com/naveenreddyalka/daari/issues/891))

<!-- tracking:#891 -->
**Status:** Done (2026-09-21). Optional doctor check fails when multi-replica
fleets use disk cache with non-global virtual-key/team `cache_scope`. Documented
in doctor-health. Covered by `tests/unit/test_doctor_scoped_cache_fleet.py`.

### Docs: capacity-helm observability.otlpLogs ([#898](https://github.com/naveenreddyalka/daari/issues/898))

<!-- tracking:#898 -->
**Status:** Done (2026-09-21). Contract test asserts capacity-helm mentions
`otlpLogs`, `DAARI_OBSERVABILITY__OTLP_LOGS`, and
`OTEL_EXPORTER_OTLP_ENDPOINT`. Covered by
`tests/unit/test_capacity_helm_docs.py`.

### Docs: capacity-helm localPool.frontierFallback ([#897](https://github.com/naveenreddyalka/daari/issues/897))

<!-- tracking:#897 -->
**Status:** Done (2026-09-21). Contract test asserts capacity-helm mentions
`localPool.frontierFallback` and
`DAARI_ROUTING__LOCAL_POOL__FRONTIER_FALLBACK`. Covered by
`tests/unit/test_capacity_helm_docs.py`.

### Docs: scoped_cache_fleet in org-cache guide ([#899](https://github.com/naveenreddyalka/daari/issues/899))

<!-- tracking:#899 -->
**Status:** Done (2026-09-21). Org-cache guide documents Redis requirement for
multi-replica `cache_scope` and links doctor `scoped_cache_fleet`. Covered by
`tests/unit/test_scoped_cache_fleet_docs.py`.
### Helm tts.baseUrl render contract ([#906](https://github.com/naveenreddyalka/daari/issues/906))

<!-- tracking:#906 -->
**Status:** Done (2026-09-21). Helm unit tests assert empty default omits
`DAARI_TTS__BASE_URL` and set `tts.baseUrl` renders it. Covered by
`tests/unit/test_helm_chart.py`.


### Docs: doctor-health scoped_cache_fleet row ([#908](https://github.com/naveenreddyalka/daari/issues/908))

<!-- tracking:#908 -->
**Status:** Done (2026-09-21). Contract test asserts the doctor-health
`scoped_cache_fleet` row names `cache.backend` / Redis and `cache_scope`.
Covered by `tests/unit/test_scoped_cache_fleet_docs.py`.

### Docs: mkdocs nav lists TTS guide ([#905](https://github.com/naveenreddyalka/daari/issues/905))

<!-- tracking:#905 -->
**Status:** Done (2026-09-21). Contract test asserts `mkdocs.yml` lists
`developer/guides/backends/tts.md` beside the ASR guide. Covered by
`tests/unit/test_tts_docs.py`.

### Docs: TTS guide names Helm tts.model/voice ([#907](https://github.com/naveenreddyalka/daari/issues/907))

<!-- tracking:#907 -->
**Status:** Done (2026-09-21). `backends/tts.md` names Helm `tts.model` /
`tts.voice` and `DAARI_TTS__MODEL` / `DAARI_TTS__VOICE`. Covered by
`tests/unit/test_tts_docs.py`.


### Helm asr.frontierFallback ([#914](https://github.com/naveenreddyalka/daari/issues/914))

<!-- tracking:#914 -->
**Status:** Done (2026-09-21). Chart `asr.frontierFallback` mounts
`DAARI_ASR__FRONTIER_FALLBACK=true` when enabled; default false omits env.
Documented in capacity-helm. Covered by `tests/unit/test_helm_chart.py`.

### Helm asr.model ([#913](https://github.com/naveenreddyalka/daari/issues/913))

<!-- tracking:#913 -->
**Status:** Done (2026-09-21). Chart `asr.model` mounts `DAARI_ASR__MODEL`
when set; empty default omits env. Documented in capacity-helm. Covered by
`tests/unit/test_helm_chart.py`.


### Docs: ASR guide names Helm asr.baseUrl ([#916](https://github.com/naveenreddyalka/daari/issues/916))

<!-- tracking:#916 -->
**Status:** Done (2026-09-21). `backends/asr.md` names Helm `asr.baseUrl` and
`DAARI_ASR__BASE_URL`. Covered by `tests/unit/test_asr_docs.py`.

### Docs: cancelled_requests phase includes mcp ([#915](https://github.com/naveenreddyalka/daari/issues/915))

<!-- tracking:#915 -->
**Status:** Done (2026-09-21). metrics-prometheus lists `mcp` among
`daari_cancelled_requests_total` phases. Covered by
`tests/unit/test_metrics_prometheus_docs.py`.


### Docs: doctor-health ASR frontier_fallback row ([#917](https://github.com/naveenreddyalka/daari/issues/917))

<!-- tracking:#917 -->
**Status:** Done (2026-09-21). Contract test asserts the doctor-health `asr`
row names `asr.base_url` and `frontier_fallback`. Covered by
`tests/unit/test_doctor_health_asr_docs.py`.
### Docs: capacity-helm asr.model contract ([#926](https://github.com/naveenreddyalka/daari/issues/926))

<!-- tracking:#926 -->
**Status:** Done (2026-09-21). Contract test asserts capacity-helm mentions
`asr.model` and `DAARI_ASR__MODEL`. Covered by
`tests/unit/test_capacity_helm_docs.py`.

### Docs: ASR guide names Helm asr.frontierFallback ([#925](https://github.com/naveenreddyalka/daari/issues/925))

<!-- tracking:#925 -->
**Status:** Done (2026-09-21). `backends/asr.md` names Helm
`asr.frontierFallback` and `DAARI_ASR__FRONTIER_FALLBACK`. Covered by
`tests/unit/test_asr_docs.py`.

### Docs: ASR guide names Helm asr.model ([#924](https://github.com/naveenreddyalka/daari/issues/924))

<!-- tracking:#924 -->
**Status:** Done (2026-09-21). `backends/asr.md` names Helm `asr.model` and
`DAARI_ASR__MODEL`. Covered by `tests/unit/test_asr_docs.py`.

### Request body size cap with early 413 ([#933](https://github.com/naveenreddyalka/daari/issues/933))

<!-- tracking:#933 -->
**Status:** Done (2026-09-21). `server.max_body_bytes` (default 10 MiB) rejects
oversized bodies with 413 before buffering; OpenAI/Anthropic error shapes;
upload routes use a higher floor; `daari_rejects_total{kind="body_too_large"}`.
Covered by `tests/unit/test_body_limit.py` and
`tests/integration/test_gateway_flow.py`.

### Native TLS and optional mTLS for daari serve ([#932](https://github.com/naveenreddyalka/daari/issues/932))

<!-- tracking:#932 -->
**Status:** Done (2026-09-21). `server.tls` + `--tls-cert/--tls-key/--tls-client-ca`
wire uvicorn HTTPS/mTLS; `secret://` key refs materialize to temp PEM files;
doctor warns on auth + non-loopback without TLS; Helm `tls.enabled` +
`existingSecret`; SECURITY.md documents native vs reverse-proxy TLS.
Covered by `tests/unit/test_server_tls.py`, `test_doctor_tls.py`,
`test_helm_chart.py`.

### Auth throttle for invalid API keys ([#935](https://github.com/naveenreddyalka/daari/issues/935))

<!-- tracking:#935 -->
**Status:** Done (2026-09-21). Per-IP invalid-key counter (`auth.max_failures` /
`window_seconds`) returns 429 + Retry-After; Redis when cache.backend=redis,
in-process otherwise, fail-open; loopback exempt; `auth.throttled` audit +
`daari_rejects_total{kind="auth_throttled"}`. Covered by
`tests/unit/test_auth_throttle.py`.
### Frontier tool parity — streamed tool-calls, tool_choice, output_format ([#934](https://github.com/naveenreddyalka/daari/issues/934))

<!-- tracking:#934 -->
**Status:** Done (2026-09-21). Frontier SSE relays `delta.tool_calls` / Anthropic
tool blocks; `tool_choice` and `output_format`/`json_schema` reach L6 payloads;
OpenAI + Anthropic gateways preserve escalated tool turns. Covered by
`tests/unit/test_frontier_tool_parity.py` and
`tests/integration/test_gateway_flow.py`.
### CORS allowlist and default security headers ([#938](https://github.com/naveenreddyalka/daari/issues/938))

<!-- tracking:#938 -->
**Status:** Done (2026-09-22). `server.cors_origins` enablelist + OPTIONS 204;
baseline `X-Content-Type-Options` / `X-Frame-Options` / `Referrer-Policy`
(toggle `security_headers`); Helm `corsOrigins` / `securityHeaders.enabled`;
SECURITY.md + web-ui README. Covered by `tests/unit/test_cors_security_headers.py`.


### Lifetime spend caps and temporary budget boosts ([#936](https://github.com/naveenreddyalka/daari/issues/936))

<!-- tracking:#936 -->
**Status:** Done (2026-09-22). `BudgetWindow` accepts `lifetime`/`total` (all-time
ledger sum, no rollover); `daari keys budget-boost` / `team-budget-boost` grant
audited auto-expiring increases; `daari keys show` lists active boosts; expiry
audited at enforcement. Covered by `tests/unit/test_lifetime_budget_boosts.py`.

### Passthrough parallel_tool_calls, logit_bias, top_logprobs ([#940](https://github.com/naveenreddyalka/daari/issues/940))

<!-- tracking:#940 -->
**Status:** Done (2026-09-22). Declared on `ChatCompletionRequest` + `SamplingParams`;
forwarded in `openai_payload()` / cache fingerprint; local `unsupported_locally`
notes. Covered by `tests/unit/test_sampling_params.py`.

### Skip rate-limit body buffer on safe HTTP methods ([#939](https://github.com/naveenreddyalka/daari/issues/939))

<!-- tracking:#939 -->
**Status:** Done (2026-09-22). GET/HEAD/OPTIONS skip `request.body()` (TPM=0);
POST/PUT/PATCH/DELETE unchanged. Covered by `tests/unit/test_rate_limit.py`.

### Capacity-helm documents asr.frontierFallback ([#927](https://github.com/naveenreddyalka/daari/issues/927))

<!-- tracking:#927 -->
**Status:** Done (2026-09-22). Contract test locks `asr.frontierFallback` and
`DAARI_ASR__FRONTIER_FALLBACK` in capacity-helm.md. Covered by
`tests/unit/test_capacity_helm_docs.py`.
### ASR guide links capacity-helm ([#928](https://github.com/naveenreddyalka/daari/issues/928))

<!-- tracking:#928 -->
**Status:** Done (2026-09-22). `backends/asr.md` Next links capacity-helm; contract
test locks the path. Covered by `tests/unit/test_asr_docs.py`.

### MCP tool and task stats on /v1/daari/stats and web-ui ([#941](https://github.com/naveenreddyalka/daari/issues/941))

<!-- tracking:#941 -->
**Status:** Done (2026-09-22). Stats payload includes `mcp_tool_calls` +
`mcp_tasks` snapshot; web-ui panel; `McpTaskStore.snapshot()`. Covered by
`tests/unit/test_stats_mcp.py` and `packages/web-ui/test/dashboard.test.js`.

### `daari migrate` dry-run and policy/store schema skew ([#942](https://github.com/naveenreddyalka/daari/issues/942))

<!-- tracking:#942 -->
**Status:** Done (2026-09-22). `daari migrate` / `--dry-run` inspects or opens
ledger, virtual-keys, audit, responses, and mcp-tasks via existing `_migrate`
paths; policy bundles gain integer `schema` (`POLICY_SCHEMA=1`) with unknown
majors refused; `daari doctor` warns on pending migrate (`--strict` required).
No Alembic. Docs: upgrade guide. Covered by
`tests/unit/test_migrate_schema.py`.

### Doctor probes integrations.mcp_servers ([#963](https://github.com/naveenreddyalka/daari/issues/963))

<!-- tracking:#963 -->
**Status:** Done (2026-09-22). Optional `mcp:<id>` doctor rows POST a lightweight
JSON-RPC `initialize` to each configured egress URL (Bearer when token set);
empty list adds no rows. Covered by `tests/unit/test_doctor_mcp_servers.py`.

### Reuse httpx.AsyncClient for MCP egress ([#964](https://github.com/naveenreddyalka/daari/issues/964))

<!-- tracking:#964 -->
**Status:** Done (2026-09-22). `McpEgressProvider` lazily reuses one
`httpx.AsyncClient` per instance (`aclose()` for teardown). Covered by
`tests/unit/test_mcp_egress.py`.

### Honor and echo X-Request-ID ([#965](https://github.com/naveenreddyalka/daari/issues/965))

<!-- tracking:#965 -->
**Status:** Done (2026-09-22). Chat completions resolve sanitized inbound
`X-Request-ID` (or generate one), echo it on the response, and prefer it for
spend ledger `request_id`. Covered by `tests/unit/test_request_id.py`.

### Docs: capacity-helm documents tts.model and tts.voice ([#962](https://github.com/naveenreddyalka/daari/issues/962))

<!-- tracking:#962 -->
**Status:** Done (2026-09-22). Doc contract asserts `capacity-helm.md` names
`tts.model` / `tts.voice` and `DAARI_TTS__MODEL` / `DAARI_TTS__VOICE`. Covered by
`tests/unit/test_capacity_helm_docs.py`.

### Drain stuck PRs first; watcher survives label-permission errors ([#983](https://github.com/naveenreddyalka/daari/issues/983))

<!-- tracking:#983 -->
**Status:** Done (2026-09-22). `apply_sweep` logs and skips label edits the
PAT cannot perform instead of aborting `stall-watch`; the dev-cycle prompt
drains open `autodev/*` PRs (update-branch → wait → `gh pr merge --squash`;
resolve `DIRTY` conflicts) in priority order before picking new work. Covered
by `test_apply_sweep_survives_label_edit_failure` and
`test_workflow_drains_stuck_prs_before_picking`.
### Reuse pooled httpx.AsyncClient across upstream hops ([#971](https://github.com/naveenreddyalka/daari/issues/971))

<!-- tracking:#971 -->
**Status:** Done (2026-09-22). Ollama, OpenAI-compat, MLX, frontier, embedder,
TTS, and ASR reuse a long-lived `httpx.AsyncClient` with configurable
`upstream.pool_max_connections` / `upstream.pool_keepalive_connections`;
per-request timeouts unchanged. Covered by `tests/unit/test_http_pool.py`.

### Forward X-Request-ID on all upstream hops ([#977](https://github.com/naveenreddyalka/daari/issues/977))

<!-- tracking:#977 -->
**Status:** Done (2026-09-22). Middleware binds the resolved id; `inject_trace_headers`
forwards `X-Request-ID` on Ollama, OpenAI-compat, MLX, frontier, ASR, TTS,
embeddings, and MCP egress. Covered by `tests/unit/test_request_id.py`.


### Honor Idempotency-Key on chat and Responses ([#714](https://github.com/naveenreddyalka/daari/issues/714))

<!-- tracking:#714 -->
**Status:** Done (2026-09-22). `Idempotency-Key` on `POST /v1/chat/completions`
and `POST /v1/responses` replays the original status/body for the same
principal + body hash within TTL (default 24h) without a second router call;
mismatched body returns 409 `idempotency_conflict`; in-flight duplicates wait.
SQLite default / postgres when configured; `daari prune` sweeps expired rows.
Covered by `tests/unit/test_idempotency.py`.

### SSE keepalive for the entire stream lifetime ([#972](https://github.com/naveenreddyalka/daari/issues/972))

<!-- tracking:#972 -->
**Status:** Done (2026-09-22). `stream_with_keepalive` emits heartbeats between
chunks for the full stream (not only TTFT); optional
`server.stream_idle_timeout_seconds` ends hung streams with an in-band error.
Covered by `tests/unit/test_streaming_keepalive.py`.

### In-band stream_incomplete + breaker on truncated streams ([#973](https://github.com/naveenreddyalka/daari/issues/973))

<!-- tracking:#973 -->
**Status:** Done (2026-09-23). OpenAI and Anthropic streams that die after
emitting deltas append a `stream_incomplete` in-band error before stream end,
log `stream_incomplete` via `log_gateway_event`, and trip the serving host's
circuit breaker; partial streams stay out of L0/L1. Covered by
`tests/unit/test_stream_incomplete.py`.

### Pre-first-token host failover for streamed local requests ([#974](https://github.com/naveenreddyalka/daari/issues/974))

<!-- tracking:#974 -->
**Status:** Done (2026-09-23). Streaming local requests that fail before the
first chunk retry the next healthy host in the same tier (OpenAI and Anthropic
paths); post-first-token behavior unchanged; breakers record failure/success.
Covered by `tests/unit/test_stream_host_failover.py`.

### Pooled Postgres connections for fleet stores ([#975](https://github.com/naveenreddyalka/daari/issues/975))

<!-- tracking:#975 -->
**Status:** Done (2026-09-23). Spend/batches/files/responses share a per-DSN
`psycopg_pool.ConnectionPool` (`observability.postgres_pool_min/max`, default
1/4); pools close on app shutdown. Covered by `tests/unit/test_pg_pool.py`.

### Echo X-Request-ID on Anthropic, Responses, Ollama, embeddings, audio ([#978](https://github.com/naveenreddyalka/daari/issues/978))

<!-- tracking:#978 -->
**Status:** Done (2026-09-23). Middleware echoes `X-Request-ID` on every
response; Anthropic/Responses/Ollama bind the id on `RequestMeta`;
embeddings/ASR/TTS spend rows carry the same `request_id`. Covered by
`tests/unit/test_request_id.py`.

### MCP tools/list ttlMs and cacheScope hints ([#979](https://github.com/naveenreddyalka/daari/issues/979))

<!-- tracking:#979 -->
**Status:** Done (2026-09-23). `tools/list` (JSON-RPC + legacy) emits `_meta`
with configurable `ttlMs` (`integrations.mcp_list_cache.ttl_ms`, default
60000) and `cacheScope` (`public` unfiltered / `private` when ACL-filtered).
Covered by `tests/unit/test_mcp_server.py`.

### RetryPolicy on ASR, TTS, and embedding HTTP ([#980](https://github.com/naveenreddyalka/daari/issues/980))

<!-- tracking:#980 -->
**Status:** Done (2026-09-23). Transcriptions, speech, and Ollama embed HTTP
go through `run_upstream` with `RetryPolicy.from_settings(upstream.retry)`;
transient 5xx/connect retry, non-retryable 4xx fail fast. Covered by
`tests/unit/test_modality_retry.py`.

### OpenAI input_audio content blocks ([#981](https://github.com/naveenreddyalka/daari/issues/981))

<!-- tracking:#981 -->
**Status:** Done (2026-09-23). `extract_audio` keeps `input_audio` parts on
`Message.audio`; L6 OpenAI payloads rebuild them; when `asr.base_url` is set,
inline clips are transcribed into the local-tier prompt. Docs:
[asr.md](developer/guides/backends/asr.md#chat-input_audio-blocks). Covered by
`tests/unit/test_input_audio.py`.

### Docs: server.cors_origins and security_headers ([#966](https://github.com/naveenreddyalka/daari/issues/966))

<!-- tracking:#966 -->
**Status:** Done (2026-09-23). `docs/developer/reference/config.md` documents
`server.cors_origins` and `server.security_headers`. Covered by
`tests/unit/test_cors_security_headers_docs.py`.

### Responses API input_audio ([#997](https://github.com/naveenreddyalka/daari/issues/997))

<!-- tracking:#997 -->
**Status:** Done (2026-09-23). Responses message content extracts `input_audio`
onto `Message.audio` and runs the same ASR inject path as chat. Docs:
[asr.md](developer/guides/backends/asr.md#chat-input_audio-blocks). Covered by
`tests/unit/test_responses_input_audio.py`.

### Accept service_tier on OpenAI and Anthropic HTTP ingress ([#1005](https://github.com/naveenreddyalka/daari/issues/1005))

<!-- tracking:#1005 -->
**Status:** Done (2026-09-23). `ChatCompletionRequest` and `AnthropicRequest`
declare `service_tier` so it survives validation and reaches
`openai_payload()` / `to_anthropic_payload()`. Covered by
`tests/unit/test_service_tier.py`.

### Non-stream frontier OpenAI includes tools ([#1006](https://github.com/naveenreddyalka/daari/issues/1006))

<!-- tracking:#1006 -->
**Status:** Done (2026-09-23). `_openai_payload` forwards `tools` on both
stream and non-stream L6 OpenAI calls so agent loops with `stream: false`
get tool schemas. Covered by `tests/unit/test_frontier_tool_parity.py` and
`tests/integration/test_gateway_flow.py`.

### Preserve json_schema name and strict ([#1008](https://github.com/naveenreddyalka/daari/issues/1008))

<!-- tracking:#1008 -->
**Status:** Done (2026-09-23). `SamplingParams` keeps client `name`/`strict` and
forwards them on openai-kind `response_format`; Ollama `format` stays
schema-only. Covered by `tests/unit/test_sampling_params.py`.

### Ollama facade think/format/keep_alive ([#1011](https://github.com/naveenreddyalka/daari/issues/1011))

<!-- tracking:#1011 -->
**Status:** Done (2026-09-23). Facade chat/generate declare and forward
`think`, `format`, and `keep_alive` onto local Ollama payloads. Docs:
[chatgpt-desktop.md](developer/guides/clients/chatgpt-desktop.md). Covered by
`tests/integration/test_ollama_compat.py`.

### Doctor CORS web-ui origin advisory ([#999](https://github.com/naveenreddyalka/daari/issues/999))

<!-- tracking:#999 -->
**Status:** Done (2026-09-23). Optional `cors_origins` doctor check tips empty
allowlists and warns when the web-ui origin is missing. Covered by
`tests/unit/test_doctor_cors_origins.py`.

### Docs: server body/TLS and auth throttle rows ([#998](https://github.com/naveenreddyalka/daari/issues/998))

<!-- tracking:#998 -->
**Status:** Done (2026-09-23). `config.md` documents `server.max_body_bytes`,
`server.tls.*`, and `auth.*` throttle knobs without wiping the `rpd` footnote.
Covered by `tests/unit/test_config_server_tls_auth_docs.py`.

### Forward remaining OpenAI chat params ([#1007](https://github.com/naveenreddyalka/daari/issues/1007))

<!-- tracking:#1007 -->
**Status:** Done (2026-09-23). `ChatCompletionRequest` / `SamplingParams` declare
`store`, `metadata`, `prediction`, `modalities`, `audio`, `verbosity`,
`web_search_options`; `openai_payload()` also emits `logprobs` / `n`; local
tiers warn via always-on `x-daari-warning` (no `X-Daari-Meta` required).
Covered by `tests/unit/test_remaining_openai_chat_params.py`.

### Anthropic thinking, metadata, and top_k parity ([#1009](https://github.com/naveenreddyalka/daari/issues/1009))

<!-- tracking:#1009 -->
**Status:** Done (2026-09-23). `/v1/messages` accepts `thinking` / `metadata`;
`to_anthropic_payload` forwards them plus `top_k`; thinking budgets map to
Ollama `think` via `reasoning_effort`. Docs:
[claude-code.md](developer/guides/clients/claude-code.md#thinking-budgets).
Covered by `tests/unit/test_anthropic_thinking_parity.py`.

### Map Responses-native sampling shapes ([#1012](https://github.com/naveenreddyalka/daari/issues/1012))

<!-- tracking:#1012 -->
**Status:** Done (2026-09-23). `from_responses_body` maps `reasoning.effort`,
`text.format` (json_object / json_schema with name/strict), `tool_choice`,
`parallel_tool_calls`, `service_tier`; logs `responses_truncation_ignored`.
Docs: [clients-and-gateways.md](developer/concepts/clients-and-gateways.md).
Covered by `tests/unit/test_responses_sampling.py` and
`tests/integration/test_responses_api.py`.

### Default dropped-parameter visibility ([#1013](https://github.com/naveenreddyalka/daari/issues/1013))

<!-- tracking:#1013 -->
**Status:** Done (2026-09-23). Local tiers set `daari_meta.dropped_params` and
emit always-on `x-daari-dropped-params` (plus `dropped_params` log event);
stream sets the header via `StreamOutcome` when the served tier is not L6.
Docs: [headers.md](developer/reference/headers.md). Covered by
`tests/unit/test_dropped_params.py`.

### MCP empty resources/list and prompts/list ([#1014](https://github.com/naveenreddyalka/daari/issues/1014))

<!-- tracking:#1014 -->
**Status:** Done (2026-09-23). `initialize` advertises empty `resources` /
`prompts` capabilities; list methods return `[]`. Docs:
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_server.py`.

### Hermetic stream host failover ceilings ([#1015](https://github.com/naveenreddyalka/daari/issues/1015))

<!-- tracking:#1015 -->
**Status:** Done (2026-09-23). Benchmark pins pre-first-token failover under
`STREAM_FAILOVER_CEILING_S` (0.500s) and happy-path under
`STREAM_HAPPY_PATH_CEILING_S` (0.200s). Covered by
`tests/benchmark/test_hermetic_paths.py`.

### Integration coverage for chat input_audio L6 ([#1000](https://github.com/naveenreddyalka/daari/issues/1000))

<!-- tracking:#1000 -->
**Status:** Done (2026-09-24). Gateway integration pin: chat `input_audio`
escalates to mocked L6 with OpenAI payload preserving the block; optional
`asr.base_url` path injects the transcript into the local-tier prompt. Covered
by `tests/integration/test_gateway_flow.py`.

### L1 semantic embed includes audio tokens ([#1001](https://github.com/naveenreddyalka/daari/issues/1001))

<!-- tracking:#1001 -->
**Status:** Done (2026-09-24). `extract_embed_text` appends
`ContentAudio.cache_token()` when messages carry audio so different clips with
the same caption cannot share an L1 hit; text-only embed strings unchanged.
Docs: [caching-and-trust.md](developer/concepts/caching-and-trust.md). Covered
by `tests/unit/test_semantic_cache.py`.

### L1 semantic embed includes image tokens ([#1029](https://github.com/naveenreddyalka/daari/issues/1029))

<!-- tracking:#1029 -->
**Status:** Done (2026-09-24). `extract_embed_text` appends
`ContentImage.cache_token()` when messages carry images (parity with audio
#1001); text-only and audio-only embed strings unchanged. Docs:
[caching-and-trust.md](developer/concepts/caching-and-trust.md). Covered by
`tests/unit/test_semantic_cache.py`.

### Agent prefix L1 folds multimodal tokens ([#1030](https://github.com/naveenreddyalka/daari/issues/1030))

<!-- tracking:#1030 -->
**Status:** Done (2026-09-24). `agent_prefix_text` shares `_message_embed_chunk`
with `extract_embed_text` so image/audio cache tokens differentiate agent-turn
L1 prefixes; text-only prefixes unchanged. Covered by
`tests/unit/test_semantic_cache.py`.

### Ollama facade logprobs / top_logprobs ([#1031](https://github.com/naveenreddyalka/daari/issues/1031))

<!-- tracking:#1031 -->
**Status:** Done (2026-09-24). Facade chat/generate accept top-level `logprobs`
and `top_logprobs`, map them onto `SamplingParams` (local dropped-params /
L6 OpenAI forward). Docs:
[chatgpt-desktop.md](developer/guides/clients/chatgpt-desktop.md). Covered by
`tests/unit/test_sampling_params.py` and
`tests/integration/test_ollama_compat.py`.

### Integration coverage for x-daari-dropped-params ([#1032](https://github.com/naveenreddyalka/daari/issues/1032))

<!-- tracking:#1032 -->
**Status:** Done (2026-09-24). Gateway integration pin: local chat sets
`x-daari-dropped-params` for unsupported knobs; L6 omits the header. Covered by
`tests/integration/test_gateway_flow.py`.

### Integration pin: distinct audio clips miss L1 ([#1033](https://github.com/naveenreddyalka/daari/issues/1033))

<!-- tracking:#1033 -->
**Status:** Done (2026-09-24). Router L1 integration (mocked embedder): same
caption with clip-B misses after clip-A is stored; caption+clip-A still hits.
Covered by `tests/integration/test_l1_semantic_cache.py`.

### Integration pin: distinct images miss L1 ([#1039](https://github.com/naveenreddyalka/daari/issues/1039))

<!-- tracking:#1039 -->
**Status:** Done (2026-09-24). Router L1 integration (mocked embedder): same
caption with image-B misses after image-A is stored; caption+image-A still hits.
Covered by `tests/integration/test_l1_semantic_cache.py`.

### ExactCache L0 multimodal key differentiation ([#1040](https://github.com/naveenreddyalka/daari/issues/1040))

<!-- tracking:#1040 -->
**Status:** Done (2026-09-24). `normalize_messages` keeps audio tokens (parity
with images) so `cache_key` differs for same caption with distinct clips;
text-only keys still match a no-media request. Covered by
`tests/unit/test_exact_multimodal_keys.py`.

### Integration pin: facade generate logprobs ([#1041](https://github.com/naveenreddyalka/daari/issues/1041))

<!-- tracking:#1041 -->
**Status:** Done (2026-09-24). `/api/generate` maps `logprobs` / `top_logprobs`
onto SamplingParams and local dropped-params (parity with chat #1031);
malformed `top_logprobs` ignored. Covered by
`tests/integration/test_ollama_compat.py`.

### Agent-prefix L1 misses when multimodal tokens differ ([#1042](https://github.com/naveenreddyalka/daari/issues/1042))

<!-- tracking:#1042 -->
**Status:** Done (2026-09-24). Router agent-prefix L1 integration: same tools
and suffix with image-B miss after image-A is stored; image-A replay (fresh
tool_call id) still hits. Covered by `tests/integration/test_agent_prefix_l1.py`.

### Docs: agent-prefix multimodal fold in caching-and-trust ([#1043](https://github.com/naveenreddyalka/daari/issues/1043))

<!-- tracking:#1043 -->
**Status:** Done (2026-09-24). Trust concept doc states agent-prefix L1 shares
`_message_embed_chunk` with embed text for image/audio tokens. Covered by
`tests/unit/test_caching_trust_docs.py`.

### Agent-prefix L1 misses when audio clips differ ([#1049](https://github.com/naveenreddyalka/daari/issues/1049))

<!-- tracking:#1049 -->
**Status:** Done (2026-09-24). Router agent-prefix L1 integration: same tools
and suffix with clip-B miss after clip-A is stored; clip-A replay (fresh
tool_call id) still hits (parity with image pin #1042). Covered by
`tests/integration/test_agent_prefix_l1.py`.

### OpenAI POST /v1/moderations L6 passthrough ([#1050](https://github.com/naveenreddyalka/daari/issues/1050))

<!-- tracking:#1050 -->
**Status:** Done (2026-09-24). `POST /v1/moderations` forwards OpenAI-shaped
`{input, model?}` to the configured frontier when enabled+keyed; returns 501
when frontier is off (never invents scores). Docs: http-api.md. Covered by
`tests/unit/test_moderations.py`.

### Cohere-compatible POST /v1/rerank ([#1051](https://github.com/naveenreddyalka/daari/issues/1051))

<!-- tracking:#1051 -->
**Status:** Done (2026-09-24). `POST /v1/rerank` accepts Cohere/LiteLLM-shaped
`query` + `documents` (+ optional `top_n`/`model`) and forwards to configured
frontier; 501 when frontier is off. Docs: http-api.md. Covered by
`tests/unit/test_rerank.py`.

### Key governance + spend for moderations/rerank ([#1058](https://github.com/naveenreddyalka/daari/issues/1058))

<!-- tracking:#1058 -->
**Status:** Done (2026-09-24). `/v1/moderations` and `/v1/rerank` honor
`no_frontier` / local `tier_cap` (403 `frontier_not_allowed`), model allowlists
(`reject_disallowed_model`), and write usage + spend ledger rows attributed to
key/team. Covered by `tests/unit/test_moderations.py` and
`tests/unit/test_rerank.py`.

### Guardrails on embeddings/audio/moderations/rerank ([#1059](https://github.com/naveenreddyalka/daari/issues/1059))

<!-- tracking:#1059 -->
**Status:** Done (2026-09-24). Shared `apply_endpoint_input_policy` /
`apply_endpoint_output_policy` apply chat guardrails to embeddings, TTS, ASR
(prompt + transcript; frontier fallback honors no_frontier), moderations, and
rerank. Covered by `tests/unit/test_guardrails_endpoints.py`.

### Retry + slot failover + region_pin for moderations/rerank ([#1060](https://github.com/naveenreddyalka/daari/issues/1060))

<!-- tracking:#1060 -->
**Status:** Done (2026-09-24). Moderations and rerank use `run_upstream` with
provider retry policy, iterate frontier slots in chat order on failure, and
filter by virtual-key `region_pin` (400 when none match). Covered by
`tests/unit/test_moderations.py` and `tests/unit/test_rerank.py`.

### OpenRouter region_pin → us/eu hosts ([#1052](https://github.com/naveenreddyalka/daari/issues/1052))

<!-- tracking:#1052 -->
**Status:** Done (2026-09-24). `region_pin` `us`/`eu` keeps global OpenRouter
slots eligible and rewrites L6 base URL to `https://{us|eu}.openrouter.ai/api/v1`
for the attempt (restored after). Docs: compare-openrouter.md. Covered by
`tests/unit/test_openrouter_region.py`.

### ASR frontier fallback honors no_frontier and region_pin ([#1061](https://github.com/naveenreddyalka/daari/issues/1061))

<!-- tracking:#1061 -->
**Status:** Done (2026-09-24). ASR frontier fallback reuses `resolve_l6_targets`
so `no_frontier` keys never upload audio, `region_pin` filters slots (400 when
none match), and eligible slots fail over in pool order. Covered by
`tests/unit/test_audio_transcriptions.py`.

### Response cost headers on embeddings and audio ([#1062](https://github.com/naveenreddyalka/daari/issues/1062))

<!-- tracking:#1062 -->
**Status:** Done (2026-09-24). Embeddings, speech, transcriptions/translations,
moderations, and rerank emit the same `x-daari-response-cost*` header set as
chat, matching spend_ledger amounts. Covered by `tests/unit/test_cost_headers.py`,
`test_embeddings.py`, `test_speech.py`, `test_audio_transcriptions.py`,
`test_moderations.py`, and `test_rerank.py`.

### OpenAI images/generations L6 passthrough ([#1064](https://github.com/naveenreddyalka/daari/issues/1064))

<!-- tracking:#1064 -->
**Status:** Done (2026-09-24). `POST /v1/images/generations` is a governed L6
passthrough (`no_frontier`, model allowlist, `region_pin`, `run_upstream`
retry/slot failover, usage+spend rows). Covered by `tests/unit/test_images.py`.

### Idempotency-Key on embeddings, audio, moderations, and rerank ([#1065](https://github.com/naveenreddyalka/daari/issues/1065))

<!-- tracking:#1065 -->
**Status:** Done (2026-09-25). `Idempotency-Key` replays embeddings, TTS
(binary), ASR/translations (multipart form+file digest), moderations, and
rerank without a second upstream call; same key + different body → 409
`idempotency_conflict`. Docs: headers.md, config.md. Covered by
`tests/unit/test_idempotency.py`.

### Honor or declare Ollama 0.34 tool_search and response_compaction ([#1066](https://github.com/naveenreddyalka/daari/issues/1066))

<!-- tracking:#1066 -->
**Status:** Done (2026-09-25). Facade `/api/chat` and `/api/generate` forward
`tool_search` / `response_compaction` on local Ollama hops; cache and
non-Ollama tiers declare them via `daari_meta.dropped_params`. Docs:
chatgpt-desktop.md. Covered by `tests/integration/test_ollama_compat.py`.

### Week/weekly/rpw budget duration aliases ([#1067](https://github.com/naveenreddyalka/daari/issues/1067))

<!-- tracking:#1067 -->
**Status:** Done (2026-09-25). `normalize_duration` accepts `week` / `weekly` /
`rpw` / `1w` as ISO calendar weeks (`period_id` like `2026-W38`); header label
`1w`; CLI `--window week=10` persists. Docs: budgets-frontier.md. Covered by
`tests/unit/test_budget_windows.py`, `test_budget_rollover.py`,
`test_virtual_keys.py`.

### ExactCache L0 router pin for distinct audio clips ([#1053](https://github.com/naveenreddyalka/daari/issues/1053))

<!-- tracking:#1053 -->
**Status:** Done (2026-09-25). Router integration: L1 off + ExactCache on;
caption+clip-A stores L0, caption+clip-B misses, clip-A hits L0. Covered by
`tests/integration/test_l1_semantic_cache.py`.

### Integration pins for moderations and rerank ([#1068](https://github.com/naveenreddyalka/daari/issues/1068))

<!-- tracking:#1068 -->
**Status:** Done (2026-09-25). Hermetic ASGI coverage for `POST /v1/moderations`
and `POST /v1/rerank`: OpenAPI path registration, auth middleware on
(401 without key / 200 mocked happy path), and frontier-disabled / no-key
→ 501 `not_implemented`. Covered by
`tests/integration/test_moderations_rerank.py`.

### Idempotency-Key on images/generations ([#1082](https://github.com/naveenreddyalka/daari/issues/1082))

<!-- tracking:#1082 -->
**Status:** Done (2026-09-25). `Idempotency-Key` replays
`POST /v1/images/generations` without a second upstream call; same key +
different body → 409 `idempotency_conflict`. Docs: headers.md, config.md.
Covered by `tests/unit/test_idempotency.py`.

### Guardrails on images/generations ([#1083](https://github.com/naveenreddyalka/daari/issues/1083))

<!-- tracking:#1083 -->
**Status:** Done (2026-09-25). Input guardrails run on the images `prompt`
before upstream (`block` → 400 `guardrail_blocked`; `redact` mutates prompt).
Covered by `tests/unit/test_guardrails_endpoints.py`.

### Response cost headers on images/generations ([#1084](https://github.com/naveenreddyalka/daari/issues/1084))

<!-- tracking:#1084 -->
**Status:** Done (2026-09-25). `POST /v1/images/generations` emits the same
`x-daari-response-cost*` / tier header set as other modality routes, matching
spend_ledger. Docs: headers.md. Covered by `tests/unit/test_images.py`.

### Integration pins for images/generations ([#1081](https://github.com/naveenreddyalka/daari/issues/1081))

<!-- tracking:#1081 -->
**Status:** Done (2026-09-25). Hermetic ASGI coverage for
`POST /v1/images/generations`: OpenAPI path, auth middleware on
(401 without key / 200 mocked happy path), frontier-disabled / no-key → 501.
Covered by `tests/integration/test_images.py`.

### Doctor probe for images/generations ([#1092](https://github.com/naveenreddyalka/daari/issues/1092))

<!-- tracking:#1092 -->
**Status:** Done (2026-09-25). When `frontier.enabled` and a key resolves,
`daari doctor` dry-checks OpenAPI for `POST /v1/images/generations`; frontier
on without a key warns that the route returns 501. Docs: doctor-health.md.
Covered by `tests/unit/test_doctor_images_generations.py`,
`test_doctor_health_images_docs.py`.

### Images edits/variations surface honesty ([#1090](https://github.com/naveenreddyalka/daari/issues/1090))

<!-- tracking:#1090 -->
**Status:** Done (2026-09-25). OpenAPI audit: only
`POST /v1/images/generations` exists (no edits/variations routes). Docs state
edits/variations are not supported. Covered by
`tests/unit/test_images_surface_docs.py`.

### Images cost headers in shared suite ([#1091](https://github.com/naveenreddyalka/daari/issues/1091))

<!-- tracking:#1091 -->
**Status:** Done (2026-09-25). Shared `tests/unit/test_cost_headers.py`
modality matrix pins `tier=images` / zero reported cost for
`POST /v1/images/generations`, matching the route helper.

### Images edits L6 passthrough ([#1097](https://github.com/naveenreddyalka/daari/issues/1097))

<!-- tracking:#1097 -->
**Status:** Done (2026-09-25). `POST /v1/images/edits` is a governed multipart
L6 passthrough (frontier gate, allowlists, `region_pin`, guardrails on prompt,
spend/cost headers). Binary multipart bodies no longer crash rate-limit JSON
parse. Docs: clients-and-gateways.md. Covered by
`tests/unit/test_images_edits.py`, `test_images_surface_docs.py`.

### SSO bearers control-plane only ([#1103](https://github.com/naveenreddyalka/daari/issues/1103))

<!-- tracking:#1103 -->
**Status:** Done (2026-09-25). Verified SSO access tokens are accepted only on
`/v1/daari/*` and `/v1/org-learning/*`; inference routes return
`401 sso_key_required` and audit `auth.sso_key_required`. Docs note in
auth-and-keys.md. Covered by
`tests/integration/test_oidc_sso_gateway.py::test_sso_bearer_rejected_on_inference_routes`.

### Images variations L6 passthrough ([#1098](https://github.com/naveenreddyalka/daari/issues/1098))

<!-- tracking:#1098 -->
**Status:** Done (2026-09-25). `POST /v1/images/variations` is a governed
multipart L6 passthrough (frontier gate, allowlists, `region_pin`, spend/cost
headers). Docs: clients-and-gateways.md + regenerated http-api.md. Covered by
`tests/unit/test_images_variations.py`, `test_images_surface_docs.py`.

### Endpoint-family RPM/TPM on virtual keys ([#1099](https://github.com/naveenreddyalka/daari/issues/1099))

<!-- tracking:#1099 -->
**Status:** Done (2026-09-25). Virtual-key metadata `rate_families` (and
`daari keys create --rate-family`) adds per-modality RPM/TPM counters so
images cannot starve chat on a shared key. Docs: auth-and-keys + config.md.
Covered by `tests/unit/test_rate_families.py`.

### Coordinated graceful shutdown ([#1104](https://github.com/naveenreddyalka/daari/issues/1104))

<!-- tracking:#1104 -->
**Status:** Done (2026-09-25). SIGTERM/SIGINT flips `/ready` to
`503 shutting_down` (liveness `/health` stays 200), admission drain rejects
new in-flight arrivals with 503 + Retry-After while queued/admitted work
finishes, `daari serve --graceful-timeout` / Helm `gracefulTimeoutSeconds`
wire uvicorn `timeout_graceful_shutdown`, and lifespan awaits budget-alert
tasks before closing pools. Docs: upgrade.md + capacity-helm.md. Covered by
`tests/unit/test_graceful_shutdown.py`,
`tests/integration/test_gateway_flow.py::test_shutdown_drain_ready_flip_inflight_and_reject`.

### Cache-read/cache-write token dimensions ([#1105](https://github.com/naveenreddyalka/daari/issues/1105))

<!-- tracking:#1105 -->
**Status:** Done (2026-09-26). Anthropic `cache_read_input_tokens` /
`cache_creation_input_tokens` land on `DaariMeta` and feed
`cost_usd(cache_write_tokens=…)`. OTel emits `gen_ai.token.type`
`cache_read` / `cache_creation` plus span attrs. Usage + spend ledgers
persist both dims (sqlite+postgres migrate); spend export includes
`cache_write_tokens`. Covered by `tests/unit/test_cache_token_dimensions.py`,
`tests/unit/test_otel_genai.py::test_cache_read_and_creation_token_dims`.

### Per-modality token/spend metrics ([#1106](https://github.com/naveenreddyalka/daari/issues/1106))

<!-- tracking:#1106 -->
**Status:** Done (2026-09-26). `daari_tokens_total{modality,tier,direction}`
plus additive modality labels on `daari_requests_total`; images /
moderations / rerank call `metrics.record`; OTel
`gen_ai.operation.name` follows modality; Grafana panels for tokens and
requests by modality. Covered by `tests/unit/test_modality_metrics.py`,
`tests/unit/test_otel_genai.py::test_operation_name_reflects_non_chat_modality`.

### Request-time team selection with membership ([#1107](https://github.com/naveenreddyalka/daari/issues/1107))

<!-- tracking:#1107 -->
**Status:** Done (2026-09-26). Optional `X-Daari-Team` selects among teams the
authenticated subject is entitled to (`team_members` table, sqlite+postgres);
pinned keys require `metadata.allow_team_override`; non-members get 403 +
audit. SSO mint/refresh re-syncs entitlements; CLI
`daari keys team-members`. Covered by `tests/unit/test_team_selection.py`.

### Shared USD budget per named model_group ([#1109](https://github.com/naveenreddyalka/daari/issues/1109))

<!-- tracking:#1109 -->
**Status:** Done (2026-09-26). Keys/teams attach `model_group_budgets` (metadata)
keyed by `settings.model_groups`; org-wide L6 spend for matching models shares
one window; gateway 402 / soft `budget_warning` before escalate; report
`model_group_spend` + spend export `model_group` column. Covered by
`tests/unit/test_model_group_budgets.py`.

### Doctor probes for moderations and rerank ([#1110](https://github.com/naveenreddyalka/daari/issues/1110))

<!-- tracking:#1110 -->
**Status:** Done (2026-09-26). `daari doctor` dry-checks OpenAPI for
`POST /v1/moderations` and `POST /v1/rerank` when frontier can escalate
(skip/501 tip when disabled or missing key), mirroring images. Covered by
`tests/unit/test_doctor_moderations_rerank.py`.

### Config live-vs-file ownership honesty ([#1111](https://github.com/naveenreddyalka/daari/issues/1111))

<!-- tracking:#1111 -->
**Status:** Done (2026-09-26). `GET /v1/daari/config` returns per-field
`ownership` (`source`/`editable`/`diverged`/`file_value`); PATCH without
`persist` returns a runtime-only warning + audit `runtime_only`; persist
still returns `persisted_to`. Covered by `tests/unit/test_config_ownership.py`.

### Pre-auth request-header allow/block policy ([#1112](https://github.com/naveenreddyalka/daari/issues/1112))

<!-- tracking:#1112 -->
**Status:** Done (2026-09-26). `server.header_policy` (default off) screens
required headers, deny exact/regex rules, and optional allowlists before
`require_api_key`; open probes stay exempt; denies emit `header_policy_error`
+ `log_gateway_event` / audit. Doctor warns when enabled but empty/malformed.
Covered by `tests/unit/test_header_policy.py` and
`tests/unit/test_doctor_header_policy.py`.

### Team-level model_max_budget with key overrides ([#1113](https://github.com/naveenreddyalka/daari/issues/1113))

<!-- tracking:#1113 -->
**Status:** Done (2026-09-26). Teams/keys accept `model_max_budget`
`{model_or_pattern: usd|window}` (bare float = daily); key overlays team map;
pre-check before L6 soft/hard via `soft_budget_ratio`; report exposes
`team_model_spend`. Covered by `tests/unit/test_model_max_budget.py`.

### Anthropic-native moderations ingress ([#1100](https://github.com/naveenreddyalka/daari/issues/1100))

<!-- tracking:#1100 -->
**Status:** Done (2026-09-26). `POST /v1/messages/moderations` accepts OpenAI
`input` or Anthropic `messages` bodies and reuses L6 moderations governance
(501 when frontier off / no key). Rate family maps to `moderations`. Covered by
`tests/unit/test_anthropic_moderations.py`.

### Integration pins for images edits ([#1101](https://github.com/naveenreddyalka/daari/issues/1101))

<!-- tracking:#1101 -->
**Status:** Done (2026-09-26). Hermetic ASGI pins for `POST /v1/images/edits`:
OpenAPI path, auth middleware (401 without key / 200 mocked), frontier-disabled
→ 501. Covered by `tests/integration/test_images_edits.py`.

### Frontier model-aware parameter compatibility ([#1129](https://github.com/naveenreddyalka/daari/issues/1129))

<!-- tracking:#1129 -->
**Status:** Done (2026-09-26). Per-model frontier param-compat table (longest-prefix
lookup) strips unsupported sampler knobs for `gpt-6-astra`, floors
`reasoning_effort=none` → `minimal`, and warns + logs `frontier.tools_transport`
when tools hit chat completions. Covered by
`tests/unit/test_frontier_param_compat.py`.

### Subject erasure across stores ([#1130](https://github.com/naveenreddyalka/daari/issues/1130))

<!-- tracking:#1130 -->
**Status:** Done (2026-09-26). `daari erase --key|--team|--user [--dry-run|--yes]`
sweeps spend, usage, request log, responses, files, batches, idempotency, and
scoped caches; audit appends `compliance.erase` (hash chain intact). Guide:
`docs/developer/guides/operations/erasure.md`. Covered by
`tests/unit/test_erasure.py`.

### Full-state backup/restore CLI ([#1131](https://github.com/naveenreddyalka/daari/issues/1131))

<!-- tracking:#1131 -->
**Status:** Done (2026-09-26). `daari backup create|restore` archives durable
sqlite/JSONL/dir stores with a versioned manifest; postgres backends listed with
`pg_dump` commands; doctor hints when no recent backup; guide
`docs/developer/guides/operations/backup-restore.md`. Covered by
`tests/unit/test_backup_restore.py`.

### Spend user_id + team-member chargeback ([#1132](https://github.com/naveenreddyalka/daari/issues/1132))

<!-- tracking:#1132 -->
**Status:** Done (2026-09-26). Spend rows gain nullable `user_id` (sqlite +
postgres migrate); `daari spend export --user` filters; `daari spend report
--team T --by-user` rolls member×spend. Guide:
`docs/developer/guides/observability/chargeback.md`. Covered by
`tests/unit/test_spend_user_attribution.py`.

### Responses reasoning items across turns ([#1133](https://github.com/naveenreddyalka/daari/issues/1133))

<!-- tracking:#1133 -->
**Status:** Done (2026-09-26). `/v1/responses` accepts, stores, and replays
`type: reasoning` items on `previous_response_id` chains; output emits
reasoning when `InternalResponse.reasoning_content` is set;
`include=[reasoning.encrypted_content]` allowlisted. Covered by
`tests/unit/test_responses_reasoning.py` and
`tests/integration/test_responses_api.py`.

### Responses reject hosted tool types ([#1135](https://github.com/naveenreddyalka/daari/issues/1135))

<!-- tracking:#1135 -->
**Status:** Done (2026-09-26). `POST /v1/responses` returns 400 for non-`function`
tools (`web_search`, `mcp`, …) with an explicit allowlist; docs note in
`clients-and-gateways.md`. Covered by `tests/unit/test_responses_hosted_tools.py`.

### Batches + L0/L1 cache in prune_all ([#1136](https://github.com/naveenreddyalka/daari/issues/1136))

<!-- tracking:#1136 -->
**Status:** Done (2026-09-27). `observability.retention.batches_days` (default 0)
and `cache_prune` fold BatchStore / PostgresBatchStore and L0/L1 `prune()` into
`prune_all`. Dry-run counts without deleting. Guide:
`docs/developer/guides/observability/traces-stats.md`. Covered by
`tests/unit/test_retention.py`.

### Responses prompt_cache_key / retention on L6 ([#1137](https://github.com/naveenreddyalka/daari/issues/1137))

<!-- tracking:#1137 -->
**Status:** Done (2026-09-27). `ResponsesRequest` declares `prompt_cache_key`,
`prompt_cache_retention`, and `prompt_cache_options`; they reach L6 via
`SamplingParams.openai_payload()` and are named in `dropped_params` on local
tiers. Docs note in `clients-and-gateways.md`. Covered by
`tests/unit/test_responses_prompt_cache.py`.

### Policy-sync drift hash and policy-status ([#1138](https://github.com/naveenreddyalka/daari/issues/1138))

<!-- tracking:#1138 -->
**Status:** Done (2026-09-27). Successful policy apply records `policy_hash`,
`applied_at`, and redacted `source_url` (in-memory + `~/.daari/policy-sync-state.json`).
`daari enterprise policy-status` prints them and exits 1 when configured but
never applied. Covered by `tests/unit/test_policy_status.py`.

### Responses stream resume via starting_after ([#1139](https://github.com/naveenreddyalka/daari/issues/1139))

<!-- tracking:#1139 -->
**Status:** Done (2026-09-27). `GET /v1/responses/{id}?stream=true` replays
terminal stored output as Responses SSE with `sequence_number`;
`starting_after` skips earlier events; non-terminal background returns 409;
plain GET stays JSON. Covered by `tests/unit/test_responses_stream_resume.py`.

### Responses create-stream sequence_number ([#1151](https://github.com/naveenreddyalka/daari/issues/1151))

<!-- tracking:#1151 -->
**Status:** Done (2026-09-27). `POST /v1/responses` stream events include
contiguous `sequence_number` (keepalives excluded); resume remains a
synthesized 0-based replay. Covered by
`tests/unit/test_responses_stream_resume.py`.

### Responses Last-Event-ID stream resume ([#1152](https://github.com/naveenreddyalka/daari/issues/1152))

<!-- tracking:#1152 -->
**Status:** Done (2026-09-27). Resume SSE frames emit `id: <seq>`;
`Last-Event-ID` acts as `starting_after` when the query is omitted (query
wins; invalid/negative ignored). Covered by
`tests/unit/test_responses_stream_resume.py`.

### Responses compact endpoint ([#1153](https://github.com/naveenreddyalka/daari/issues/1153))

<!-- tracking:#1153 -->
**Status:** Done (2026-09-27). `POST /v1/responses/compact` summarizes via
the router from `previous_response_id` / `input`, stores a shorter
conversation, and documents the route. Covered by
`tests/unit/test_responses_compact.py`.

### Anthropic hoist only on local Ollama ([#1154](https://github.com/naveenreddyalka/daari/issues/1154))

<!-- tracking:#1154 -->
**Status:** Done (2026-09-27). Trailing system hoist moved from the Anthropic
gateway into `OllamaExecutor._payload` so Anthropic/frontier egress preserves
mid-conversation system turns. Covered by
`tests/unit/test_anthropic_hoist.py`.

### Responses stream resume http-api docs ([#1155](https://github.com/naveenreddyalka/daari/issues/1155))

<!-- tracking:#1155 -->
**Status:** Done (2026-09-27). `http-api.md` documents `GET
/v1/responses/{id}` query params `stream` / `starting_after` and 409 for
non-terminal status. Covered by
`tests/unit/test_responses_stream_resume_docs.py`.

### OpenAPI + doctor for Responses stream resume ([#1161](https://github.com/naveenreddyalka/daari/issues/1161))

<!-- tracking:#1161 -->
**Status:** Done (2026-09-27). OpenAPI documents `stream` /
`starting_after` descriptions and 409 on GET responses; doctor dry-check
pins them. Covered by `tests/unit/test_doctor_responses_stream_resume.py`.

### Doctor tip for enterprise policy-status ([#1163](https://github.com/naveenreddyalka/daari/issues/1163))

<!-- tracking:#1163 -->
**Status:** Done (2026-09-27). Optional `policy_status` doctor check warns
when `policy_sync_url` is set but never applied; docs mention it. Covered by
`tests/unit/test_doctor_policy_status.py`.

### Responses stream resume Last-Event-ID in http-api ([#1162](https://github.com/naveenreddyalka/daari/issues/1162))

<!-- tracking:#1162 -->
**Status:** Done (2026-09-27). `http-api.md` resume section documents
`Last-Event-ID` and `sequence_number`. Covered by
`tests/unit/test_responses_stream_resume_docs.py`.

### Responses compact/create govern like chat ([#1169](https://github.com/naveenreddyalka/daari/issues/1169))

<!-- tracking:#1169 -->
**Status:** Done (2026-09-27). Compact and `POST /v1/responses` share
`RequestMeta` auth claims, `model_max_budget` 402, and rate-family `chat`
bucketing for `/v1/responses/...` subpaths. Covered by
`tests/unit/test_responses_compact.py`, `tests/unit/test_model_max_budget.py`,
`tests/unit/test_rate_families.py`, and
`tests/integration/test_responses_api.py`.

### Erasure reaches Redis/Postgres/user_id/traces ([#1170](https://github.com/naveenreddyalka/daari/issues/1170))

<!-- tracking:#1170 -->
**Status:** Done (2026-09-27). Subject erase covers spend `user_id` (and
legacy `client_id`), Redis L0/L1, Postgres batches, and traces; cache
dry-run reports candidates or `unknown`. Covered by
`tests/unit/test_erasure.py` and `docs/developer/guides/operations/erasure.md`.

### OTel gen_ai.conversation.id from session ([#1175](https://github.com/naveenreddyalka/daari/issues/1175))

<!-- tracking:#1175 -->
**Status:** Done (2026-09-27). `export_trace` stamps
`gen_ai.conversation.id` from `RequestMeta.session_id` (`X-Daari-Session`)
when set; never synthesizes. Covered by `tests/unit/test_otel_genai.py` and
`tests/unit/test_otel_docs.py`.

### Backup catalog honesty + restore interlock ([#1171](https://github.com/naveenreddyalka/daari/issues/1171))

<!-- tracking:#1171 -->
**Status:** Done (2026-09-27). PG batches/files catalogued as external with
`pg_dump` hints; rotated request logs archived; restore refuses when
`/health` succeeds unless `--i-know-server-is-stopped`. Covered by
`tests/unit/test_backup_restore.py`.

### Spend user_id on modalities + Responses ([#1172](https://github.com/naveenreddyalka/daari/issues/1172))

<!-- tracking:#1172 -->
**Status:** Done (2026-09-27). Images/embeddings/moderations/speech/
transcriptions/rerank binders pass request `user` into spend `user_id`;
`ResponsesRequest`/`CompactRequest` accept `user` on RequestMeta. Covered by
`tests/unit/test_spend_user_attribution.py`.

### Config-driven frontier param compat + stream warnings ([#1173](https://github.com/naveenreddyalka/daari/issues/1173))

<!-- tracking:#1173 -->
**Status:** Done (2026-09-27). `frontier.param_compat` merges over the builtin
table; Anthropic egress applies the strip; streamed L6 attaches dropped-param
warnings to daari_meta / stream headers. Covered by
`tests/unit/test_frontier_param_compat.py`.

### Optional encrypted backup archives ([#1176](https://github.com/naveenreddyalka/daari/issues/1176))

<!-- tracking:#1176 -->
**Status:** Done (2026-09-27). `backup create --encrypt openssl|age` wraps the
tarball via host CLI; restore decrypts with passphrase/identity env or flags;
doctor hints when recent backups are all plaintext. Covered by
`tests/unit/test_backup_restore.py`.

### Embed Postgres dumps into backup archive ([#1177](https://github.com/naveenreddyalka/daari/issues/1177))

<!-- tracking:#1177 -->
**Status:** Done (2026-09-28). When `pg_dump` is on PATH, postgres-backed
stores are dumped into `stores/pg/*.sql` and marked `backend=embedded` with
size/hash; missing/failed dumps stay `external` unless `--require-pg-dump`.
Restore documents extract paths and applies dumps with `--restore-pg` +
`psql`. Covered by `tests/unit/test_backup_restore.py`.

### Helm sessionAffinity + policySync knobs ([#1178](https://github.com/naveenreddyalka/daari/issues/1178))

<!-- tracking:#1178 -->
**Status:** Done (2026-09-28). Chart values expose `routing.sessionAffinity`
(+ TTL) and `enterprise.policySync` (url + signingSecret); Deployment emits
`DAARI_ROUTING__SESSION_AFFINITY*` / `DAARI_ENTERPRISE__POLICY_SYNC_URL` /
`CONFIG_SIGNING_SECRET`. NOTES + capacity-helm document them. Covered by
`tests/unit/test_helm_chart.py` and `tests/unit/test_capacity_helm_docs.py`.

### Hermetic ceilings for Responses compact + stream resume ([#1179](https://github.com/naveenreddyalka/daari/issues/1179))

<!-- tracking:#1179 -->
**Status:** Done (2026-09-28). Benchmark suite pins SQLite ResponseStore
compact put+get and stream append + `starting_after` resume ceilings in
`tests/benchmark/test_hermetic_paths.py` (still skipped by default CI).

### Responses stream resume starting_after gateway pin ([#1164](https://github.com/naveenreddyalka/daari/issues/1164))

<!-- tracking:#1164 -->
**Status:** Done (2026-09-28). Hermetic gateway ASGI pin in
`tests/integration/test_responses_api.py` for
`GET ?stream=true&starting_after=` skip semantics and 409 on non-terminal;
unit coverage also asserts 409 with a cursor. Covered by those tests.

### Keep committed config.md in sync with Settings ([#1165](https://github.com/naveenreddyalka/daari/issues/1165))

<!-- tracking:#1165 -->
**Status:** Done (2026-09-28). Regenerated `docs/developer/reference/config.md`
from `render_config_reference()`; hermetic equality test fails on drift.
Non-Settings rpd / rate_families footnotes live in the generator after the
table. Covered by `tests/unit/test_gen_reference.py`.

### Gateway ASGI pin for header_policy deny ([#1197](https://github.com/naveenreddyalka/daari/issues/1197))

<!-- tracking:#1197 -->
**Status:** Done (2026-09-28). Hermetic gateway pin asserts denied chat returns
`header_policy_error` and `/health` stays exempt when policy is enabled.
Covered by `tests/integration/test_header_policy_gateway.py`.

### CLI docs for backup --encrypt and --restore-pg ([#1193](https://github.com/naveenreddyalka/daari/issues/1193))

<!-- tracking:#1193 -->
**Status:** Done (2026-09-28). `cli.md` documents `backup create --encrypt`
openssl/age, `--require-pg-dump`, restore decrypt env, and `--restore-pg`,
with a pointer to the backup-restore guide. Covered by
`tests/unit/test_backup_cli_docs.py`.

### Docs: operator guide for server.header_policy ([#1194](https://github.com/naveenreddyalka/daari/issues/1194))

<!-- tracking:#1194 -->
**Status:** Done (2026-09-28). Auth-and-keys guide documents
`server.header_policy` knobs, `header_policy_error` deny shape, and open-probe
exemptions. Covered by `tests/unit/test_header_policy_docs.py`.

### Stall-watch survives issue write failures ([#1207](https://github.com/naveenreddyalka/daari/issues/1207))

<!-- tracking:#1207 -->
**Status:** Done (2026-09-28). `apply_resolved_stalls` and `apply_sweep` route
every `gh issue` side effect through `_issue_write`, which logs a `warning:`
and continues when the token lacks Issues write instead of aborting the
`stall-watch` job. `AUTOMATION.md` lists Issues among the `AUTODEV_GH_TOKEN`
permissions. Covered by `tests/unit/test_autodev_pr_watch.py`.

### Docs-site strict build green ([#1208](https://github.com/naveenreddyalka/daari/issues/1208))

<!-- tracking:#1208 -->
**Status:** Done (2026-09-28). `mkdocs.yml` uses `pymdownx.slugs.slugify` so
GitHub-style anchors (`#providers--fallback`) resolve on the site; links to
repo files outside `docs/` (`SECURITY.md`, `LICENSE`, workflows, web-ui
README) and to bare directories now use GitHub URLs or a concrete page.
`mkdocs build --strict` passes with zero warnings.

### Per-key/team MCP server allowlists ([#1201](https://github.com/naveenreddyalka/daari/issues/1201))

<!-- tracking:#1201 -->
**Status:** Done (2026-09-28). `McpServerPolicy` layers
`integrations.mcp_policy.servers` → team → `metadata.mcp.servers` (deny wins,
key over team). Denied egress servers are filtered from `tools/list`, blocked
on `tools/call` with `data.server` in the existing denial shape, audited with
the server id, and never POSTed by the egress client. CLI
`--mcp-server-allow`/`--mcp-server-deny`, `keys show`, and `daari doctor`
(`mcp_server_policy`) surface the grants. Covered by
`tests/unit/test_mcp_policy.py`, `tests/unit/test_mcp_egress.py`,
`tests/integration/test_mcp_governance.py`, `tests/unit/test_virtual_keys.py`.

### MCP tools/call metering + mcp rate family ([#1202](https://github.com/naveenreddyalka/daari/issues/1202))

<!-- tracking:#1202 -->
**Status:** Done (2026-09-28). Non-`route` MCP `tools/call` (provider/egress
included) writes usage + spend rows attributed to key/team; `/mcp` maps to a
dedicated `mcp` rate-limit family so ceilings do not consume `chat`. Docs:
MCP guide metering section + auth-and-keys family list. Covered by
`tests/unit/test_mcp_vk_governance.py`, `tests/unit/test_rate_families.py`.

### MCP egress resilience — spans, retry, circuit breaker ([#1203](https://github.com/naveenreddyalka/daari/issues/1203))

<!-- tracking:#1203 -->
**Status:** Done (2026-09-29). MCP egress POSTs emit an OTel client span
(`mcp.tools/call` / `mcp.tools/list`) with server id and tool name, retry
transient failures via `run_upstream`/`RetryPolicy` (`upstream.retry`), and trip
a per-server `CircuitBreaker` (`integrations.mcp_egress.failure_threshold` /
`cooldown_seconds`) with fail-fast + `daari_mcp_egress_total` circuit labels.
Covered by `tests/unit/test_mcp_egress_resilience.py`.

### MCP server/discover + per-request protocol _meta ([#1213](https://github.com/naveenreddyalka/daari/issues/1213))

<!-- tracking:#1213 -->
**Status:** Done (2026-09-29). `POST /mcp` implements `server/discover`
(`supportedVersions`, capabilities, `serverInfo`) and honors
`params._meta["io.modelcontextprotocol/protocolVersion"]` without a prior
`initialize`. Unsupported versions return JSON-RPC `-32022` with
`data.supported` / `data.requested`. Legacy `initialize` unchanged. Covered by
`tests/unit/test_mcp_server.py`.

### MCP egress SSRF / private-network guards ([#1214](https://github.com/naveenreddyalka/daari/issues/1214))

<!-- tracking:#1214 -->
**Status:** Done (2026-09-29). Before MCP egress POST, URLs are resolved and
checked (`http`/`https` only; deny loopback, RFC1918, link-local, metadata).
`integrations.mcp_egress.allow_private_networks` opts in for lab/docker.
Doctor fails closed without probing blocked URLs. Covered by
`tests/unit/test_egress_url.py`, `tests/unit/test_mcp_egress.py`,
`tests/unit/test_doctor_mcp_servers.py`.

### GTM: scoreboard refreshed, v1.4.0 note, honest copy ([#1222](https://github.com/naveenreddyalka/daari/issues/1222))

<!-- tracking:#1222 -->
**Status:** Done (2026-09-29). First scoreboard refresh since the 2026-08-26
seed: 3 stars, 4 unique viewers / 14d, PyPI 135 / 30d. `DEFAULT_SHIPPED` /
`DEFAULT_WAITING` now reflect Apache 2.0, v1.4.0, green docs site, and the
four launch drafts. `docs/gtm/drafts/shipping-note.md` regenerated for 1.4.0;
the generator no longer leaves a stray `**` in the headline. Welcome
Discussion #238 retitled to Apache 2.0 with the Homebrew tap command. Covered
by `tests/unit/test_gtm_shipping_note.py`, `tests/unit/test_gtm_scoreboard.py`.

### GTM measure on a schedule ([#1223](https://github.com/naveenreddyalka/daari/issues/1223))

<!-- tracking:#1223 -->
**Status:** Done (2026-09-29). `.github/workflows/gtm-scoreboard.yml` runs
weekly (Mon 14:00 UTC): refreshes `docs/gtm/SCOREBOARD.md` + `REPORT.md`,
opens an auto-merging `docs(gtm): scoreboard <date>` PR when they changed, and
files a `gtm,regression` issue on a 14-day viewer drought (deduped by title).
Shell only, `AUTODEV_GH_TOKEN` fallback to `GITHUB_TOKEN`. PLAN.md Measure row
and AUTOMATION.md components table point at it.

### Scoreboard names the PAT permission on 403 ([#1226](https://github.com/naveenreddyalka/daari/issues/1226))

<!-- tracking:#1226 -->
**Status:** Done (2026-09-29). `scripts/gtm_scoreboard.py` catches a failed
`gh api` call and exits 1 with one line naming the endpoint and the fix
(Administration: read on the fine-grained PAT). AUTOMATION.md lists it next to
Issues write. Covered by `tests/unit/test_gtm_scoreboard.py`.

### Refreshable secret:// resolution ([#1204](https://github.com/naveenreddyalka/daari/issues/1204))

<!-- tracking:#1204 -->
**Status:** Done (2026-09-29). Non-oauth `secret://` refs
(env-file/exec/keychain) resolve to `RefreshableSecret` when
`secrets.refresh_ttl_seconds` > 0 (default 300); env-file also re-resolves on
source mtime change. TTL 0 keeps boot-only plain strings. Boot failures stay
fatal. Doctor hints when refresh is disabled without oauth refs. Docs:
auth-and-keys rotation runbook. Covered by
`tests/unit/test_secret_refs_refresh.py`, `tests/test_doctor.py`.

### Helm header_policy knobs + MCP deny pin ([#1205](https://github.com/naveenreddyalka/daari/issues/1205))

<!-- tracking:#1205 -->
**Status:** Done (2026-09-29). Chart `server.headerPolicy` (disabled by
default) mounts `DAARI_SERVER__HEADER_POLICY__*` env; ASGI pin proves `/mcp`
is denied pre-auth while health/ready stay open. Docs cross-link capacity-helm
and auth-and-keys. Covered by `tests/unit/test_helm_chart.py`,
`tests/integration/test_header_policy_gateway.py`.

### Honor Anthropic output_config.effort ([#1230](https://github.com/naveenreddyalka/daari/issues/1230))

<!-- tracking:#1230 -->
**Status:** Done (2026-09-29). `AnthropicRequest` / `SamplingParams` keep
`output_config`; L6 `to_anthropic_payload` forwards it; effort maps to local
`reasoning_effort` / Ollama `think` when adaptive or without `budget_tokens`
(budget still wins); Opus 4.5 injects `effort-2025-11-24` beta. Docs:
[claude-code.md](developer/guides/clients/claude-code.md#effort-output_config).
Covered by `tests/unit/test_anthropic_output_config.py`.

### Per-key/team MCP client allowlists ([#1215](https://github.com/naveenreddyalka/daari/issues/1215))

<!-- tracking:#1215 -->
**Status:** Done (2026-09-29). Nested `mcp.clients` allow/deny (global/team/key)
gates `initialize` / `server/discover` / `tools/list` / `tools/call` by
clientInfo / OAuth client_id / User-Agent; unset = passthrough. CLI
`--mcp-client-allow/deny`. Docs: [mcp.md](developer/guides/clients/mcp.md#client-allowlists).
Covered by `tests/unit/test_mcp_policy.py`,
`tests/integration/test_mcp_governance.py`.

### Scheduled encrypted backups via Helm CronJob ([#1216](https://github.com/naveenreddyalka/daari/issues/1216))

<!-- tracking:#1216 -->
**Status:** Done (2026-09-29). Optional chart `backup.*` CronJob (off by
default) runs `daari backup create --encrypt` with encrypt secret + retain
prune + PVC; values document schedule/encrypt/retain/secret keys. Docs add
systemd user-timer equivalent. Covered by `tests/unit/test_helm_chart.py`,
[backup-restore.md](developer/guides/operations/backup-restore.md#scheduled-backups-1216).

### Spend report --by-tool ([#1217](https://github.com/naveenreddyalka/daari/issues/1217))

<!-- tracking:#1217 -->
**Status:** Done (2026-09-29). Spend rows keep `provider` (MCP metering ids);
`daari spend report --by-tool` rolls USD/requests by provider-or-model.
`--by-user` unchanged. Docs: chargeback.md. Covered by
`tests/unit/test_spend_report_by_tool.py`.

### MCP in-flight activity + admin force-abort ([#1231](https://github.com/naveenreddyalka/daari/issues/1231))

<!-- tracking:#1231 -->
**Status:** Done (2026-09-30). In-process registry tracks `tools/call` with
`request_id`, key/principal, method, tool, `started_at`; cleared on
completion/cancel. Admin `GET /v1/daari/mcp/activity` lists in-flight work;
`POST .../activity/{request_id}/abort` cancels the awaitable (idempotent when
finished; 404 unknown), writes `mcp.activity.abort` audit. Covered by
`tests/unit/test_mcp_activity.py`.

### Reject Mcp-Method / Mcp-Name body mismatches ([#1233](https://github.com/naveenreddyalka/daari/issues/1233))

<!-- tracking:#1233 -->
**Status:** Done (2026-09-30). When `Mcp-Method` / `Mcp-Name` are present on
`POST /mcp` they must match JSON-RPC `method` / `params.name`; mismatch → HTTP
400 + JSON-RPC `-32023` (`HEADER_MISMATCH`). Absent headers unchanged. Docs:
mcp.md. Covered by `tests/unit/test_mcp_header_match.py`.

### Hermetic http-api.md equality ([#1195](https://github.com/naveenreddyalka/daari/issues/1195))

<!-- tracking:#1195 -->
**Status:** Done (2026-09-30). `test_committed_http_api_md_matches_generator`
fails if committed `http-api.md` drifts from `render_api_reference()`; regenerated
to match. Covered by `tests/unit/test_gen_reference.py`.

### Doctor-health plaintext backup encrypt tip ([#1196](https://github.com/naveenreddyalka/daari/issues/1196))

<!-- tracking:#1196 -->
**Status:** Done (2026-09-30). `doctor-health.md` documents the optional
`backup` check and plaintext → `--encrypt openssl|age` tip with a link to
backup-restore. Covered by `tests/unit/test_doctor_health_backup_docs.py`.

### Responses server-side MCP tools ([#1232](https://github.com/naveenreddyalka/daari/issues/1232))

<!-- tracking:#1232 -->
**Status:** Done (2026-09-30). Opt-in `integrations.mcp_egress.server_side_responses`
lets Responses accept `type: mcp` tools that resolve to configured
`mcp_servers` (`server_label`); daari lists tools, runs egress `tools/call` on
model tool rounds (SSRF/policy/metering unchanged), and continues the turn.
Default off keeps the #1135 honesty 400. Covered by
`tests/unit/test_responses_server_side_mcp.py`.

### Docs: cli.md pins spend report --by-tool ([#1245](https://github.com/naveenreddyalka/daari/issues/1245))

<!-- tracking:#1245 -->
**Status:** Done (2026-09-30). CLI catalog `spend` row mentions `report`,
`--by-tool`, and `--by-user` with a link to chargeback.md. Covered by
`tests/unit/test_chargeback_docs.py`.

### Hermetic pin for Claude Code output_config.effort ([#1246](https://github.com/naveenreddyalka/daari/issues/1246))

<!-- tracking:#1246 -->
**Status:** Done (2026-09-30). Unit test reads `claude-code.md` Effort section
and asserts `output_config`, effort levels, `xhigh`/`max`→`high`, and
`anthropic-beta: effort-2025-11-24`. Covered by
`tests/unit/test_claude_code_effort_docs.py`.

### Docs: doctor header_policy empty-rules tip ([#1247](https://github.com/naveenreddyalka/daari/issues/1247))

<!-- tracking:#1247 -->
**Status:** Done (2026-09-30). `doctor-health.md` troubleshoot row covers
doctor `header_policy` when enabled with empty required/deny/allow, linking
auth-and-keys. Covered by `tests/unit/test_doctor_health_header_policy_docs.py`.

### Hermetic pin for secrets.refresh_ttl_seconds runbook ([#1248](https://github.com/naveenreddyalka/daari/issues/1248))

<!-- tracking:#1248 -->
**Status:** Done (2026-09-30). Unit tests pin auth-and-keys Refresh/rotation
(default 300, boot-only `0` / env, mtime vs TTL, doctor `secret_refs`) and the
`secrets.refresh_ttl_seconds` config.md row. Covered by
`tests/unit/test_secret_refresh_docs.py`.

### Hermetic pin for MCP activity + force-abort ([#1253](https://github.com/naveenreddyalka/daari/issues/1253))

<!-- tracking:#1253 -->
**Status:** Done (2026-09-30). Unit test pins mcp.md activity list/abort
(`/v1/daari/mcp/activity`, `/abort`, 404, `mcp.activity.abort`). Covered by
`tests/unit/test_mcp_activity_docs.py`.

### Hermetic pin for Responses server_side_responses ([#1254](https://github.com/naveenreddyalka/daari/issues/1254))

<!-- tracking:#1254 -->
**Status:** Done (2026-09-30). Unit tests pin mcp.md
`server_side_responses` / `type: mcp` / `server_label` / honesty 400 and the
config.md knob. Covered by `tests/unit/test_responses_server_side_mcp_docs.py`.

### Anthropic output_config.format structured outputs ([#1260](https://github.com/naveenreddyalka/daari/issues/1260))

<!-- tracking:#1260 -->
**Status:** Done (2026-09-30). `SamplingParams.from_anthropic_body` honors
`output_config.format` (`type: json_schema`) for local schema enforcement,
prefers it over legacy `output_format`, logs `json_schema_ignored` on
malformed format, and L6 still forwards full `output_config`. Covered by
`tests/unit/test_anthropic_output_config.py` and
`tests/unit/test_claude_code_effort_docs.py`.

### Messages server-side MCP mcp_servers + mcp_toolset ([#1261](https://github.com/naveenreddyalka/daari/issues/1261))

<!-- tracking:#1261 -->
**Status:** Done (2026-09-30). Opt-in `integrations.mcp_egress.server_side_messages`
accepts Anthropic `mcp_servers` + `mcp_toolset` against configured
`integrations.mcp_servers` ids; lists/calls via egress; fails closed when
disabled; unknown labels → 400. Covered by
`tests/unit/test_messages_server_side_mcp.py` and
`tests/unit/test_messages_server_side_mcp_docs.py`.

### MCP RFC 9728 oauth-protected-resource discovery ([#1262](https://github.com/naveenreddyalka/daari/issues/1262))

<!-- tracking:#1262 -->
**Status:** Done (2026-09-30). Opt-in `integrations.mcp_oauth.protected_resource`
serves `/.well-known/oauth-protected-resource` (+ `/mcp` scoped), shapes
unauthenticated `/mcp` 401 with `WWW-Authenticate`, doctor tip when auth is on
without metadata. Covered by `tests/unit/test_mcp_oauth_protected_resource.py`
and `tests/unit/test_mcp_oauth_docs.py`.

### OpenAI-compatible POST /v1/ocr ([#1263](https://github.com/naveenreddyalka/daari/issues/1263))

<!-- tracking:#1263 -->
**Status:** Done (2026-10-01). `POST /v1/ocr` accepts LiteLLM/Mistral-shaped
`document` bodies (URL or base64), prefers `ocr.base_url` then
`ocr.vision_model` (Ollama multimodal) else L6 passthrough, returns structured
`pages` payloads, meters spend/usage, and uses the `ocr` rate-limit family.
Covered by `tests/unit/test_ocr.py`.

### MCP OpenAPI /mcp/proxy schema discovery ([#1264](https://github.com/naveenreddyalka/daari/issues/1264))

<!-- tracking:#1264 -->
**Status:** Done (2026-10-01). Opt-in `integrations.mcp_openapi_proxy` exposes
`POST /mcp/proxy` for OpenAPI→MCP `tools/list` and proxied `tools/call` under
existing SSRF egress guards and the `mcp` rate family. Covered by
`tests/unit/test_mcp_openapi_proxy.py`.

### Docs pin: Mcp-Method/Name HEADER_MISMATCH ([#1255](https://github.com/naveenreddyalka/daari/issues/1255))

<!-- tracking:#1255 -->
**Status:** Done (2026-10-01). Hermetic mcp.md pin for `Mcp-Method` /
`Mcp-Name` / `HEADER_MISMATCH` / `-32023`. Covered by
`tests/unit/test_mcp_header_match_docs.py`.

### Docs pin: Helm scheduled encrypted backups ([#1256](https://github.com/naveenreddyalka/daari/issues/1256))

<!-- tracking:#1256 -->
**Status:** Done (2026-10-01). Hermetic backup-restore.md pin for Helm
`CronJob` / `backup.enabled` / `backup.schedule` / `--encrypt openssl`.
Covered by `tests/unit/test_backup_cronjob_docs.py`.

### Docs pin: mcp_tool_calls / mcp_tasks stats ([#1257](https://github.com/naveenreddyalka/daari/issues/1257))

<!-- tracking:#1257 -->
**Status:** Done (2026-10-01). Hermetic mcp.md pin for `/v1/daari/stats`,
`mcp_tool_calls`, and `mcp_tasks`. Covered by
`tests/unit/test_mcp_stats_docs.py`.

### Doctor tip when OCR knobs unset ([#1276](https://github.com/naveenreddyalka/daari/issues/1276))

<!-- tracking:#1276 -->
**Status:** Done (2026-10-01). Optional doctor `ocr` tip when both
`ocr.base_url` and `ocr.vision_model` are empty (L6 fallthrough). Covered by
`tests/unit/test_doctor_ocr.py` and `test_doctor_health_ocr_docs.py`.

### MCP Registry GET /v1/mcp/registry.json ([#1277](https://github.com/naveenreddyalka/daari/issues/1277))

<!-- tracking:#1277 -->
**Status:** Done (2026-10-01). Opt-in `integrations.mcp_registry.enabled`
serves auth-agnostic `GET /v1/mcp/registry.json` listing built-in `/mcp` and
configured `mcp_servers` URLs. Covered by `tests/unit/test_mcp_registry.py`.

### Docs pin: POST /v1/ocr modality ([#1274](https://github.com/naveenreddyalka/daari/issues/1274))

<!-- tracking:#1274 -->
**Status:** Done (2026-10-01). Hermetic clients-and-gateways.md pin for
`POST /v1/ocr` / `document` / local vision / L6. Covered by
`tests/unit/test_ocr_docs.py`.

### Docs pin: OpenAPI /mcp/proxy cues ([#1275](https://github.com/naveenreddyalka/daari/issues/1275))

<!-- tracking:#1275 -->
**Status:** Done (2026-10-01). Hermetic mcp.md pin for `/mcp/proxy`,
`mcp_openapi_proxy`, `tools/list`, and SSRF / `allow_private_networks`.
Covered by `tests/unit/test_mcp_openapi_proxy_docs.py`.

### Docs pin: http-api OCR and /mcp/proxy rows ([#1278](https://github.com/naveenreddyalka/daari/issues/1278))

<!-- tracking:#1278 -->
**Status:** Done (2026-10-01). Hermetic http-api.md pin for `POST /v1/ocr`
and `POST /mcp/proxy` catalog rows. Covered by
`tests/unit/test_http_api_ocr_mcp_proxy_docs.py`.

### Docs pin: MCP registry.json cues ([#1284](https://github.com/naveenreddyalka/daari/issues/1284))

<!-- tracking:#1284 -->
**Status:** Done (2026-10-01). Hermetic mcp.md pin for `mcp_registry`,
`/v1/mcp/registry.json`, and `mcp_servers`. Covered by
`tests/unit/test_mcp_registry_docs.py`.

### Docs pin: http-api MCP registry row ([#1285](https://github.com/naveenreddyalka/daari/issues/1285))

<!-- tracking:#1285 -->
**Status:** Done (2026-10-01). Hermetic http-api.md pin for
`GET /v1/mcp/registry.json` catalog row. Covered by
`tests/unit/test_http_api_mcp_registry_docs.py`.

### POST /v1/systemone decision-model facade ([#1291](https://github.com/naveenreddyalka/daari/issues/1291))

<!-- tracking:#1291 -->
**Status:** Done (2026-10-01). Opt-in (default on) `POST /v1/systemone`
proxies Ollama 0.35+ TypeSafe/Jev decision models via `ollama.base_url`;
same `/v1/*` auth; preserves `answers`/`usage` and adds `daari_meta`;
meters usage/metrics; malformed → 400; Ollama down → 503
`backend_unavailable`; `systemone.enabled=false` → 501. Docs: ollama.md +
regenerated http-api.md. Covered by `tests/unit/test_systemone.py`.

### Optional decision-model complexity classifier ([#1292](https://github.com/naveenreddyalka/daari/issues/1292))

<!-- tracking:#1292 -->
**Status:** Done (2026-10-01). Opt-in `routing.decision_classifier`
(default off) runs an Ollama `/v1/systemone` difficulty hop before the
heuristic local tier pick; maps choice/score → L3–L5; timeout/failure
falls back to heuristics with a degraded event; `daari_meta.decision` +
trace step record model/answer/tier. Covered by
`tests/unit/test_decision_classifier.py`.

### MCP local OAuth authorize/token mint ([#1293](https://github.com/naveenreddyalka/daari/issues/1293))

<!-- tracking:#1293 -->
**Status:** Done (2026-10-02). Opt-in `integrations.mcp_oauth.local_as`
exposes AS metadata + `POST /oauth/token` (client_credentials), mints
short-lived HS256 Bearer JWTs bound to API/virtual keys, usable on `/mcp`;
bad/expired → 401 + existing challenge; discovery lists local issuer when
`authorization_servers` empty. Docs: mcp.md + regenerated config.md.
Covered by `tests/unit/test_mcp_oauth_token_mint.py` and
`tests/unit/test_mcp_oauth_docs.py`.

### MCP aggregate egress tools/list on /mcp ([#1294](https://github.com/naveenreddyalka/daari/issues/1294))

<!-- tracking:#1294 -->
**Status:** Done (2026-10-02). Opt-in `integrations.mcp_aggregate_egress.enabled`
merges `mcp_servers` tools into `/mcp` `tools/list` as `{server_id}__{tool}`;
`tools/call` routes via egress; server/tool policy filter; per-server list
failures degrade with `mcp_aggregate_egress_list_failed`. Docs: mcp.md +
regenerated config.md. Covered by `tests/unit/test_mcp_aggregate_egress.py`
and `tests/unit/test_mcp_aggregate_egress_docs.py`.

### Escalate web_search_options to L6 (no silent local drop) ([#1295](https://github.com/naveenreddyalka/daari/issues/1295))

<!-- tracking:#1295 -->
**Status:** Done (2026-10-02). Chat `web_search_options` skips local tiers and
escalates to L6 (payload forwarded); no-frontier / frontier-off / budget →
clear 4xx/501 with `web_search_unavailable`; `daari_meta.warning` /
trace reason `web_search_required`. Docs: clients-and-gateways.md. Covered by
`tests/unit/test_web_search_escalate.py`.

### Docs: hermetic pin for mcp_openapi_proxy and mcp_registry config ([#1286](https://github.com/naveenreddyalka/daari/issues/1286))

<!-- tracking:#1286 -->
**Status:** Done (2026-10-02). Hermetic config.md pin for
`integrations.mcp_openapi_proxy.enabled`, `integrations.mcp_registry.enabled`,
`/mcp/proxy`, and `/v1/mcp/registry.json`. Covered by
`tests/unit/test_mcp_proxy_registry_config_docs.py`.

### Doctor tip when mcp_registry.enabled ([#1287](https://github.com/naveenreddyalka/daari/issues/1287))

<!-- tracking:#1287 -->
**Status:** Done (2026-10-02). Optional doctor tip when
`integrations.mcp_registry.enabled` advertises `GET /v1/mcp/registry.json`
(auth-agnostic) while `/mcp` still enforces keys; absent when disabled.
Docs: doctor-health.md. Covered by `tests/unit/test_doctor_mcp_registry.py`.

### Docs: hermetic pin for web_search_options escalate note ([#1305](https://github.com/naveenreddyalka/daari/issues/1305))

<!-- tracking:#1305 -->
**Status:** Done (2026-10-02). Hermetic clients-and-gateways.md pin for
`web_search_options` escalate / fail-closed wording from #1295. Covered by
`tests/unit/test_web_search_escalate_docs.py`.

### Docs: refresh ENTERPRISE.md after web_search escalate + MCP P2 wave ([#1304](https://github.com/naveenreddyalka/daari/issues/1304))

<!-- tracking:#1304 -->
**Status:** Done (2026-10-02). `docs/prd/ENTERPRISE.md` marks #1291–#1295
Shipped, keeps hot-reload (#6) Open, updates inward theme so web_search is
no longer a silent local drop, and adds a 2026-10-02 changelog line.

### Doctor tip when mcp_aggregate_egress.enabled ([#1306](https://github.com/naveenreddyalka/daari/issues/1306))

<!-- tracking:#1306 -->
**Status:** Done (2026-10-02). Optional doctor tip when
`integrations.mcp_aggregate_egress.enabled` merges egress tools into `/mcp`
tools/list as `{server_id}__{tool}` with policy/SSRF still enforced; absent
when disabled. Docs: doctor-health.md. Covered by
`tests/unit/test_doctor_mcp_aggregate_egress.py`.

### Unit pin WebSearchUnavailable HTTP status mapping ([#1307](https://github.com/naveenreddyalka/daari/issues/1307))

<!-- tracking:#1307 -->
**Status:** Done (2026-10-02). Direct unit coverage for
`_web_search_unavailable_response` status table (`no_frontier`→403,
`frontier_disabled`→501, `frontier_budget_exceeded`→402, `tier_cap:L3`→403)
and `web_search_unavailable` error type/code. Covered by
`tests/unit/test_web_search_unavailable_status.py`.

### Doctor tip when mcp_oauth.local_as mints tokens ([#1312](https://github.com/naveenreddyalka/daari/issues/1312))

<!-- tracking:#1312 -->
**Status:** Done (2026-10-02). Optional doctor tip when
`integrations.mcp_oauth.local_as` mints via `POST /oauth/token` while `/mcp`
still requires a Bearer; absent when disabled. Docs: doctor-health.md.
Covered by `tests/unit/test_doctor_mcp_oauth_local_as.py`.

### Doctor tip when decision_classifier.enabled ([#1313](https://github.com/naveenreddyalka/daari/issues/1313))

<!-- tracking:#1313 -->
**Status:** Done (2026-10-02). Optional doctor tip when
`routing.decision_classifier.enabled` runs an Ollama `/v1/systemone`
difficulty hop before heuristic tier pick (fallback on timeout/failure);
absent when disabled. Docs: doctor-health.md. Covered by
`tests/unit/test_doctor_decision_classifier.py`.

### RFC 8693 OBO token exchange for egress mcp_servers ([#1319](https://github.com/naveenreddyalka/daari/issues/1319))

<!-- tracking:#1319 -->
**Status:** Done (2026-10-02). Opt-in per `integrations.mcp_servers` entry:
`auth_type: oauth2_token_exchange` with `token_exchange_endpoint`,
`client_id`, `client_secret`, optional `audience` / `scopes` /
`subject_token_type`. On tools/list and tools/call, exchanges the inbound
Authorization bearer (RFC 8693), caches until expiry, and attaches only the
exchanged token upstream. Fail closed: missing subject → 401; exchange error
or SSRF-blocked endpoint → 502 (`log_gateway_event`; secrets never logged).
Doctor tip `mcp_token_exchange` when any server uses OBO. Docs: mcp.md,
config.md, doctor-health.md. Covered by
`tests/unit/test_mcp_token_exchange.py`.

### Refuse weak or unset master key at serve ([#1320](https://github.com/naveenreddyalka/daari/issues/1320))

<!-- tracking:#1320 -->
**Status:** Done (2026-10-02). ``daari serve`` refuses empty/whitespace or
denylisted master keys (`sk-1234` / `changeme` / `daari-local` / …) before
bind unless `server.dangerously_permit_weak_or_unset_api_key` is true.
Doctor tip `master_key_strength` when the escape hatch is on or the key is
unset while virtual keys / `mcp_oauth.local_as` imply auth. Docs:
auth-and-keys.md, config.md, doctor-health.md. Covered by
`tests/unit/test_refuse_weak_master_key.py`.


### Doctor tip when decision_classifier model missing from Ollama ([#1321](https://github.com/naveenreddyalka/daari/issues/1321))

<!-- tracking:#1321 -->
**Status:** Done (2026-10-02). When `routing.decision_classifier.enabled` is
true, doctor probes Ollama `/api/tags` for `routing.decision_classifier.model`
(default `nimble`); missing → optional tip with `ollama pull <model>`. Quiet
when the tag is present or Ollama is unreachable (existing `ollama` check).
Docs: doctor-health.md. Covered by
`tests/unit/test_doctor_decision_classifier_model.py`.


### Extend /v1/daari/config ownership to decision_classifier + MCP knobs ([#1322](https://github.com/naveenreddyalka/daari/issues/1322))

<!-- tracking:#1322 -->
**Status:** Done (2026-10-03). Config editor ownership covers
`routing.decision_classifier.*` and MCP leaves (`mcp_oauth.local_as` /
`protected_resource`, `mcp_aggregate_egress.enabled`, `mcp_registry.enabled`)
with `source`/`editable` metadata; PATCH validates types, updates live Settings,
and deep-merges yaml on `persist`. Secrets stay non-editable. Docs: config.md,
http-api.md. Covered by `tests/unit/test_config_ownership.py`.


### Hermetic pin for systemone facade docs ([#1314](https://github.com/naveenreddyalka/daari/issues/1314))

<!-- tracking:#1314 -->
**Status:** Done (2026-10-03). Unit pins assert ollama.md and http-api.md
mention `POST /v1/systemone` and `systemone.enabled` so the decision-model
facade cannot drift without CI failure. Covered by
`tests/unit/test_systemone_docs.py`.


### Hermetic pin for decision_classifier config rows ([#1315](https://github.com/naveenreddyalka/daari/issues/1315))

<!-- tracking:#1315 -->
**Status:** Done (2026-10-03). Unit pin asserts config.md lists
`routing.decision_classifier.enabled` / `.model` / `.timeout_seconds` and
timeout fallback cues. Covered by `tests/unit/test_decision_classifier_docs.py`.


### ASGI pin web_search_options when frontier disabled → 501 ([#1316](https://github.com/naveenreddyalka/daari/issues/1316))

<!-- tracking:#1316 -->
**Status:** Done (2026-10-03). ASGI chat with `web_search_options` and
`frontier.enabled=false` returns 501 `web_search_unavailable` /
`frontier_disabled`; absent-web_search local path unchanged. Covered by
`tests/unit/test_web_search_escalate.py`.


### Hermetic pin doctor-health MCP/decision rows ([#1323](https://github.com/naveenreddyalka/daari/issues/1323))

<!-- tracking:#1323 -->
**Status:** Done (2026-10-03). Unit pins assert doctor-health.md rows for
`mcp_aggregate_egress`, `mcp_oauth_local_as`, and `decision_classifier`
include the tip config path and route cue. Covered by
`tests/unit/test_doctor_health_mcp_aggregate_egress_docs.py`,
`tests/unit/test_doctor_health_mcp_oauth_local_as_docs.py`, and
`tests/unit/test_doctor_health_decision_classifier_docs.py`.


### Local watchdog serve after weak master-key gate ([#1328](https://github.com/naveenreddyalka/daari/issues/1328))

<!-- tracking:#1328 -->
**Status:** Done (2026-10-03). Watchdog `com.daari.serve` launchd unit sets
`DAARI_SERVER__DANGEROUSLY_PERMIT_WEAK_OR_UNSET_API_KEY=true` so #1320 does
not KeepAlive crash-loop sandbox serve. Cursor smoke is skipped when the
daemon is already unreachable; filed issues include `serve.err.log` tail.
Re-run `scripts/autodev-local.sh --install` to reload the plist. Covered by
`tests/unit/test_autodev_local.py`.


### Watchdog dedupe local E2E issues by failure list ([#1337](https://github.com/naveenreddyalka/daari/issues/1337))

<!-- tracking:#1337 -->
**Status:** Done (2026-10-03). Filing skips when an open `regression` issue
has the same title **or** the same `## Failures` bullets, so SHA-stamped
watchdog tickets no longer duplicate. Covered by
`tests/unit/test_autodev_local.py`.


### Hermetic pin http-api config ownership classifier/MCP ([#1338](https://github.com/naveenreddyalka/daari/issues/1338))

<!-- tracking:#1338 -->
**Status:** Done (2026-10-03). Unit pin asserts http-api.md `/v1/daari/config`
ownership names `decision_classifier` and MCP knobs. Covered by
`tests/unit/test_http_api_config_ownership_docs.py`.


### Watchdog skip live integration when daemon unreachable ([#1339](https://github.com/naveenreddyalka/daari/issues/1339))

<!-- tracking:#1339 -->
**Status:** Done (2026-10-03). Local watchdog skips `pytest -m integration` with
`SKIP: live integration (daemon unreachable)` when serve is already down, even
if Ollama `/api/tags` answers. Covered by `tests/unit/test_autodev_local.py`.


### Opt-in compact-to-fit before L6 ([#1340](https://github.com/naveenreddyalka/daari/issues/1340))

<!-- tracking:#1340 -->
**Status:** Done (2026-10-03). `routing.compact_to_fit` (default off) trims
oldest unprotected chat turns before frontier escalate. System messages and
tool-call payloads are never dropped; if the remainder still exceeds the cap,
history stays oversized. Covered by `tests/unit/test_compact_to_fit.py`.


### Watchdog sandbox master-key hatch docs ([#1341](https://github.com/naveenreddyalka/daari/issues/1341))

<!-- tracking:#1341 -->
**Status:** Done (2026-10-03). auth-and-keys.md documents the watchdog
`DAARI_SERVER__DANGEROUSLY_PERMIT_WEAK_OR_UNSET_API_KEY` plist hatch and
`scripts/autodev-local.sh --install` reload. Covered by
`tests/unit/test_watchdog_sandbox_key_docs.py`.


### Extend /v1/daari/config ownership to compact_to_fit knobs ([#1348](https://github.com/naveenreddyalka/daari/issues/1348))

<!-- tracking:#1348 -->
**Status:** Done (2026-10-03). Config editor GET/PATCH expose
`routing.compact_to_fit.enabled` / `.max_messages` / `.max_tokens` with
source/editable metadata; PATCH validates bool / positive int / non-negative
int. Default remains off. Covered by `tests/unit/test_config_ownership.py`.


### Doctor tip when compact_to_fit.enabled ([#1349](https://github.com/naveenreddyalka/daari/issues/1349))

<!-- tracking:#1349 -->
**Status:** Done (2026-10-03). Optional `daari doctor` row `compact_to_fit`
when `routing.compact_to_fit.enabled` is true (advisory, not a failure);
silent when off. Covered by `tests/unit/test_doctor_compact_to_fit.py`.


### daari_meta and stats when compact_to_fit trims ([#1351](https://github.com/naveenreddyalka/daari/issues/1351))

<!-- tracking:#1351 -->
**Status:** Done (2026-10-03). Successful history trims before L6 set
`daari_meta.compact_to_fit` (`messages_before` / `messages_after`) and
increment `/v1/daari/stats` `compact_to_fit_applied`. Unchanged or
fail-closed (tool-protected) history does not claim a trim. Covered by
`tests/unit/test_compact_to_fit.py`.


### Opt-in fail-closed MCP when key has no MCP grant ([#1352](https://github.com/naveenreddyalka/daari/issues/1352))

<!-- tracking:#1352 -->
**Status:** Done (2026-10-03). `integrations.mcp_policy.require_key_access_defined`
(default false) fail-closes virtual keys whose `metadata.mcp` lacks
`allow` / `deny` / `servers.allow|deny`: empty `tools/list`, `tools/call`
deny. Master key and flag-off unchanged. Doctor tip
`mcp_require_key_access`. Docs: mcp.md, config.md. Covered by
`tests/unit/test_mcp_require_key_access.py`,
`tests/unit/test_doctor_mcp_require_key_access.py`,
`tests/integration/test_mcp_governance.py`.


### Hermetic pin compact_to_fit in config and routing-tiers ([#1350](https://github.com/naveenreddyalka/daari/issues/1350))

<!-- tracking:#1350 -->
**Status:** Done (2026-10-03). Unit pins assert `config.md` lists the three
`routing.compact_to_fit.*` keys with fail-closed / tool-payload wording, and
`routing-tiers.md` documents compact before L6 with the same rules. Covered by
`tests/unit/test_compact_to_fit_docs.py`.


### Config ownership for mcp_policy.require_key_access_defined ([#1359](https://github.com/naveenreddyalka/daari/issues/1359))

<!-- tracking:#1359 -->
**Status:** Done (2026-10-03). GET/PATCH `/v1/daari/config` exposes
`integrations.mcp_policy.require_key_access_defined` with ownership metadata;
PATCH validates bool and persists. Covered by
`tests/unit/test_config_ownership.py`.


### Hermetic pin require_key_access_defined in mcp and config ([#1360](https://github.com/naveenreddyalka/daari/issues/1360))

<!-- tracking:#1360 -->
**Status:** Done (2026-10-04). Unit pins assert `config.md` lists
`integrations.mcp_policy.require_key_access_defined` with empty tools/list
or tools/call deny / metadata.mcp grant wording, and `mcp.md` documents
fail-closed grants with master-key unchanged. Covered by
`tests/unit/test_mcp_require_key_access_docs.py`.


### Hermetic pin compact_to_fit_applied in stats docs ([#1361](https://github.com/naveenreddyalka/daari/issues/1361))

<!-- tracking:#1361 -->
**Status:** Done (2026-10-04). `traces-stats.md` documents
`compact_to_fit_applied` incrementing only when a trim changes message
count. Covered by `tests/unit/test_compact_to_fit_stats_docs.py`.


### ASGI pin servers-only MCP grant under require_key_access_defined ([#1362](https://github.com/naveenreddyalka/daari/issues/1362))

<!-- tracking:#1362 -->
**Status:** Done (2026-10-04). Flag on + `metadata.mcp.servers.allow` keeps a
non-empty first-party `tools/list`; `clients` alone still fail-closes.
Covered by `tests/integration/test_mcp_governance.py`.


### Mark compact live-tune and MCP grant rows shipped in ENTERPRISE.md ([#1363](https://github.com/naveenreddyalka/daari/issues/1363))

<!-- tracking:#1363 -->
**Status:** Done (2026-10-04). ENTERPRISE.md rows 19–23 are Shipped; path
retargeted to live config reload then remaining gaps. Changelog line for
this pass.


### Hermetic pin compact_to_fit_applied Prometheus series ([#1369](https://github.com/naveenreddyalka/daari/issues/1369))

<!-- tracking:#1369 -->
**Status:** Done (2026-10-04). `metrics-prometheus.md` lists
`daari_compact_to_fit_applied_total` for actual compact-to-fit trims.
Covered by `tests/unit/test_metrics_prometheus_docs.py`.


### Hermetic pin ENTERPRISE compact and MCP grant rows shipped ([#1370](https://github.com/naveenreddyalka/daari/issues/1370))

<!-- tracking:#1370 -->
**Status:** Done (2026-10-04). Unit pin asserts ENTERPRISE.md gap rows for
compact ownership, doctor tip, docs pin, meta/stats, and MCP grant
fail-closed stay `Shipped` and do not say `File this run`. Covered by
`tests/unit/test_enterprise_prd_docs.py`.


### Hermetic pin daari_meta.compact_to_fit on traces-stats ([#1371](https://github.com/naveenreddyalka/daari/issues/1371))

<!-- tracking:#1371 -->
**Status:** Done (2026-10-04). `traces-stats.md` documents
`daari_meta.compact_to_fit` (`messages_before` / `messages_after`) with
`X-Daari-Meta: true`. Covered by `tests/unit/test_compact_to_fit_stats_docs.py`.


### Hermetic pin mcp.md servers-only grant vs clients-only ([#1372](https://github.com/naveenreddyalka/daari/issues/1372))

<!-- tracking:#1372 -->
**Status:** Done (2026-10-04). Unit pin asserts mcp.md treats
`servers.allow`/`servers.deny` as a grant under
`require_key_access_defined` and a `clients` block alone as not a tool
grant. Covered by `tests/unit/test_mcp_require_key_access_docs.py`.


### Hermetic pin http-api compact_to_fit ownership leaves ([#1373](https://github.com/naveenreddyalka/daari/issues/1373))

<!-- tracking:#1373 -->
**Status:** Done (2026-10-04). Unit pin asserts http-api.md documents
`routing.compact_to_fit` on GET/PATCH `/v1/daari/config` ownership.
Covered by `tests/unit/test_http_api_config_ownership_docs.py`.


### Prometheus pin compact_to_fit_applied series increment ([#1379](https://github.com/naveenreddyalka/daari/issues/1379))

<!-- tracking:#1379 -->
**Status:** Done (2026-10-04). `render_prometheus` emits
`daari_compact_to_fit_applied_total 0` on empty metrics and `1` after
`record_compact_to_fit_applied()`. Covered by
`tests/unit/test_prometheus.py`.


### MCP initialize fail-closed without key grant ([#1389](https://github.com/naveenreddyalka/daari/issues/1389))

<!-- tracking:#1389 -->
**Status:** Done (2026-10-04). When `require_key_access_defined` is true,
virtual keys with no MCP grant fail `initialize` (HTTP 403, JSON-RPC
`-32003`). Granted keys, master key, and flag-off still handshake.
`tools/list` empty catalog and `tools/call` deny unchanged. Covered by
`tests/unit/test_mcp_require_key_access.py` and
`tests/integration/test_mcp_governance.py`.


### CLI pin daari stats --help for compact_to_fit_applied ([#1380](https://github.com/naveenreddyalka/daari/issues/1380))

<!-- tracking:#1380 -->
**Status:** Done (2026-10-04). `daari stats --help` names
`compact_to_fit_applied` alongside other stats JSON keys. Covered by
`tests/unit/test_stats_cli_help.py`.


### Docs pin headers.md X-Daari-Meta compact_to_fit ([#1381](https://github.com/naveenreddyalka/daari/issues/1381))

<!-- tracking:#1381 -->
**Status:** Done (2026-10-04). `headers.md` documents `compact_to_fit`
(`messages_before` / `messages_after`) on `X-Daari-Meta`. Covered by
`tests/unit/test_compact_to_fit_stats_docs.py`.


### HTTP pin require_key_access_defined ownership ([#1382](https://github.com/naveenreddyalka/daari/issues/1382))

<!-- tracking:#1382 -->
**Status:** Done (2026-10-04). Unit pin asserts http-api.md documents
`require_key_access_defined` on GET/PATCH `/v1/daari/config` ownership.
Covered by `tests/unit/test_http_api_config_ownership_docs.py`.


### Docs pin cli.md stats compact_to_fit_applied ([#1383](https://github.com/naveenreddyalka/daari/issues/1383))

<!-- tracking:#1383 -->
**Status:** Done (2026-10-04). `cli.md` `stats` row names
`compact_to_fit_applied` on `GET /v1/daari/stats` JSON. Covered by
`tests/unit/test_stats_cli_help.py`.


### MCP grant fail-closed dedicated counter ([#1390](https://github.com/naveenreddyalka/daari/issues/1390))

<!-- tracking:#1390 -->
**Status:** Done (2026-10-04). `mcp_grant_denied` / `daari_mcp_grant_denied_total`
increments on initialize, tools/list, and tools/call when
`require_key_access_defined` fail-closed applies. Ordinary tool-name deny
does not. Series present at 0 when unused. Covered by
`tests/unit/test_prometheus.py` and `tests/unit/test_mcp_require_key_access.py`.


### Grafana compact_to_fit_applied overview panel ([#1391](https://github.com/naveenreddyalka/daari/issues/1391))

<!-- tracking:#1391 -->
**Status:** Done (2026-10-04). Overview dashboard charts
`daari_compact_to_fit_applied_total` under **Compact-to-fit applied**.
Covered by `tests/unit/test_grafana_dashboard.py`.


### Stats for tokens dropped by compact_to_fit ([#1392](https://github.com/naveenreddyalka/daari/issues/1392))

<!-- tracking:#1392 -->
**Status:** Done (2026-10-04). When compact-to-fit actually trims, increment
`compact_to_fit_tokens_dropped` / `daari_compact_to_fit_tokens_dropped_total`
by `tokens_before - tokens_after`. Meta includes `tokens_before` /
`tokens_after`. Covered by `tests/unit/test_compact_to_fit.py` and
`tests/unit/test_prometheus.py`.


### Refresh compare-litellm for LiteLLM 1.104 GA ([#1393](https://github.com/naveenreddyalka/daari/issues/1393))

<!-- tracking:#1393 -->
**Status:** Done (2026-10-04). `compare-litellm.md` notes 1.104 GA parity for
master-key refuse, compact-to-fit, and MCP grant fail-closed; stdio MCP
marked N/A/watch. Covered by `tests/unit/test_compare_litellm_1104.py`.


### Grafana compact_to_fit_tokens_dropped overview panel ([#1400](https://github.com/naveenreddyalka/daari/issues/1400))

<!-- tracking:#1400 -->
**Status:** Done (2026-10-05). Overview dashboard charts
`daari_compact_to_fit_tokens_dropped_total` under **Compact-to-fit tokens
dropped**. Covered by `tests/unit/test_grafana_dashboard.py`.


### Grafana mcp_grant_denied overview panel ([#1401](https://github.com/naveenreddyalka/daari/issues/1401))

<!-- tracking:#1401 -->
**Status:** Done (2026-10-05). Overview dashboard charts
`daari_mcp_grant_denied_total` under **MCP grant denied**. Covered by
`tests/unit/test_grafana_dashboard.py`.


### CLI pin stats help for compact_to_fit_tokens_dropped ([#1402](https://github.com/naveenreddyalka/daari/issues/1402))

<!-- tracking:#1402 -->
**Status:** Done (2026-10-05). `daari stats --help` and `cli.md` mention
`compact_to_fit_tokens_dropped`. Covered by
`tests/unit/test_stats_cli_help.py`.


### ENTERPRISE operate-gates rows marked shipped ([#1403](https://github.com/naveenreddyalka/daari/issues/1403))

<!-- tracking:#1403 -->
**Status:** Done (2026-10-05). PRD rows 24–28 (Grafana compact, grant counter,
initialize refuse, token-drop stats, compare-litellm 1.104) marked Shipped;
inward theme and path no longer treat those as open. Covered by
`tests/unit/test_enterprise_prd_docs.py`.


### compact_to_fit trace step tokens_before/after ([#1404](https://github.com/naveenreddyalka/daari/issues/1404))

<!-- tracking:#1404 -->
**Status:** Done (2026-10-05). Successful compact-to-fit trims record
`tokens_before` / `tokens_after` on the `compact_to_fit` trace step; no-op
paths still omit the step. Covered by `tests/unit/test_compact_to_fit.py`.


### routing-tiers compact_to_fit tokens_before/after ([#1410](https://github.com/naveenreddyalka/daari/issues/1410))

<!-- tracking:#1410 -->
**Status:** Done (2026-10-05). routing-tiers.md notes `tokens_before` /
`tokens_after` and `compact_to_fit_tokens_dropped` when a trim changes
message count. Covered by `tests/unit/test_compact_to_fit_docs.py`.


### doctor compact_to_fit tip mentions token-drop stats ([#1411](https://github.com/naveenreddyalka/daari/issues/1411))

<!-- tracking:#1411 -->
**Status:** Done (2026-10-05). Optional `compact_to_fit` doctor tip names
`tokens_before` / `tokens_after` and `compact_to_fit_tokens_dropped` when
compact is enabled. Covered by `tests/unit/test_doctor_compact_to_fit.py`.


### CLI pin trace compact_to_fit token fields ([#1412](https://github.com/naveenreddyalka/daari/issues/1412))

<!-- tracking:#1412 -->
**Status:** Done (2026-10-05). `cli.md` `trace` row documents `compact_to_fit`
`tokens_before` / `tokens_after`. Covered by
`tests/unit/test_cli_reference_catalog.py`.


### HTTP API pin traces compact_to_fit token fields ([#1413](https://github.com/naveenreddyalka/daari/issues/1413))

<!-- tracking:#1413 -->
**Status:** Done (2026-10-05). http-api.md notes `compact_to_fit` trace step
`tokens_before` / `tokens_after` when a trim ran. Covered by
`tests/unit/test_http_api_traces_compact_docs.py`.


### ARCHITECTURE pin compact_to_fit token fields ([#1418](https://github.com/naveenreddyalka/daari/issues/1418))

<!-- tracking:#1418 -->
**Status:** Done (2026-10-05). ARCHITECTURE.md routing overview names
`routing.compact_to_fit` and `tokens_before` / `tokens_after`. Covered by
`tests/unit/test_architecture_introspect.py`.


### README pin compact-to-fit in feature snapshot ([#1419](https://github.com/naveenreddyalka/daari/issues/1419))

<!-- tracking:#1419 -->
**Status:** Done (2026-10-05). README routing snapshot mentions compact-to-fit
`tokens_before` / `tokens_after` and `compact_to_fit_tokens_dropped`. Covered by
`tests/unit/test_gtm_public_copy.py`.


### Docs: compare-litellm compact-to-fit token telemetry ([#1420](https://github.com/naveenreddyalka/daari/issues/1420))

<!-- tracking:#1420 -->
**Status:** Done (2026-10-05). compare-litellm 1.104 compact row names
`tokens_before` / `tokens_after` and `compact_to_fit_tokens_dropped`. Covered by
`tests/unit/test_compare_litellm_1104.py`.


### Web-ui shows compact_to_fit tokens on traces ([#1421](https://github.com/naveenreddyalka/daari/issues/1421))

<!-- tracking:#1421 -->
**Status:** Done (2026-10-06). Trace detail panel surfaces `compact_to_fit`
`tokens_before` / `tokens_after` when the step is present (plus full JSON).
Covered by `packages/web-ui/test/dashboard.test.js`.


### Docs: config.md pin compact_to_fit FinOps token fields ([#1422](https://github.com/naveenreddyalka/daari/issues/1422))

<!-- tracking:#1422 -->
**Status:** Done (2026-10-06). `routing.compact_to_fit.enabled` description
documents `tokens_before` / `tokens_after` and `compact_to_fit_tokens_dropped`
(via settings Field + gen_reference). Covered by
`tests/unit/test_compact_to_fit_docs.py`.


### Web-ui stats show compact_to_fit_tokens_dropped and mcp_grant_denied ([#1429](https://github.com/naveenreddyalka/daari/issues/1429))

<!-- tracking:#1429 -->
**Status:** Done (2026-10-06). Dashboard summary cards render
`compact_to_fit_tokens_dropped` and `mcp_grant_denied` from
`/v1/daari/stats` (zeros when absent). Covered by
`packages/web-ui/test/dashboard.test.js`.


### Config ownership for observability.structured_json_logs ([#1430](https://github.com/naveenreddyalka/daari/issues/1430))

<!-- tracking:#1430 -->
**Status:** Done (2026-10-06). GET/PATCH `/v1/daari/config` exposes
`observability.structured_json_logs` with ownership metadata; PATCH
validates bool and updates live `configure_request_log` without restart.
Covered by `tests/unit/test_config_ownership.py`.


### Doctor tip for observability.structured_json_logs ([#1431](https://github.com/naveenreddyalka/daari/issues/1431))

<!-- tracking:#1431 -->
**Status:** Done (2026-10-06). `daari doctor` emits an optional tip when
`observability.structured_json_logs` is on (stdout JSON); quiet when off.
Covered by `tests/unit/test_doctor_structured_json_logs.py`.


### Docs: pin compact_to_fit_tokens_dropped in savings-report ([#1432](https://github.com/naveenreddyalka/daari/issues/1432))

<!-- tracking:#1432 -->
**Status:** Done (2026-10-06). Savings-report guide points operators at
`compact_to_fit_tokens_dropped` and trace `tokens_before` / `tokens_after`.
Covered by `tests/unit/test_savings_report_compact_docs.py`.


### Docs: LiteLLM 1.105 RC watch in compare-litellm ([#1433](https://github.com/naveenreddyalka/daari/issues/1433))

<!-- tracking:#1433 -->
**Status:** Done (2026-10-06). compare-litellm notes LiteLLM 1.105 as RC/watch
(M365 MCP catalog, Straiker, Lens/agent traces) while keeping 1.104 GA as
the stable floor. Covered by `tests/unit/test_compare_litellm_1104.py`.


### Require master key for config writes when SSO is off ([#1441](https://github.com/naveenreddyalka/daari/issues/1441))

<!-- tracking:#1441 -->
**Status:** Done (2026-10-06). With SSO off and a master key set, virtual keys
get 403 on `PATCH /v1/daari/config` (and other `_require_admin_role` surfaces);
master key still succeeds. `GET` stays viewer-style for virtual keys. Sandbox
(no master key) stays open; `daari doctor` warns `config_editor_ungoverned`.
Covered by `tests/unit/test_config_admin_master_key.py`.


### Add gpt-6.1-sol pricing, capabilities, and param compat ([#1442](https://github.com/naveenreddyalka/daari/issues/1442))

<!-- tracking:#1442 -->
**Status:** Done (2026-10-06). Shipped `$2/$10` (cached `$0.10`, cache write
`$2.50`) for `gpt-6.1-sol` with capabilities + GPT-6 family param compat; no
invented above-272K surcharge. Covered by
`tests/unit/test_gpt_6_1_sol_pricing.py`.


### Forward systemone multimodal images + rate family ([#1443](https://github.com/naveenreddyalka/daari/issues/1443))

<!-- tracking:#1443 -->
**Status:** Done (2026-10-06). `POST /v1/systemone` accepts and forwards
Ollama 0.35.1+ `images` (base64 list); `rate_limit_family` maps the path to
`systemone`. Covered by `tests/unit/test_systemone.py`,
`tests/unit/test_rate_families.py`.


### Add claude-sonnet-5-5 pricing, capabilities, and param compat ([#1450](https://github.com/naveenreddyalka/daari/issues/1450))

<!-- tracking:#1450 -->
**Status:** Done (2026-10-06). Shipped `$2/$10` (cached `$0.20`, 1h cache write
`$4.00`) for `claude-sonnet-5-5` with Claude 5.x capabilities and strip of
non-default `temperature`/`top_p`/`top_k`. Covered by
`tests/unit/test_claude_sonnet_5_5_pricing.py`.


### Web-ui: escape DOM, CSP, session key storage ([#1444](https://github.com/naveenreddyalka/daari/issues/1444))

<!-- tracking:#1444 -->
**Status:** Done (2026-10-06). Dashboard renders API fields via `textContent`,
ships a restrictive CSP meta, and keeps the Bearer key in memory /
`sessionStorage` (opt-in) instead of `localStorage`. Covered by
`packages/web-ui/test/dashboard.test.js`.


### OCR modality Prometheus label, guardrails, OTel span ([#1445](https://github.com/naveenreddyalka/daari/issues/1445))

<!-- tracking:#1445 -->
**Status:** Done (2026-10-06). `ocr` is a first-class Prometheus modality;
OCR page markdown runs through output guardrails; upstream calls emit a
`daari.ocr` CLIENT span. Covered by `tests/unit/test_ocr.py`,
`tests/unit/test_modality_metrics.py`.


### Anthropic Models API `line` on native /v1/models ([#1451](https://github.com/naveenreddyalka/daari/issues/1451))

<!-- tracking:#1451 -->
**Status:** Done (2026-10-06). Anthropic-shaped model cards include nullable
`line` from an explicit Claude family map; local/unknown ids stay null.
Covered by `tests/unit/test_anthropic_gateway.py`.


### Prometheus latency and outcome series for decision classifier ([#1452](https://github.com/naveenreddyalka/daari/issues/1452))

<!-- tracking:#1452 -->
**Status:** Done (2026-10-07). `daari_decision_classifier_total{outcome}` and
`daari_decision_classifier_latency_ms` for the optional `/v1/systemone`
difficulty hop (`success` / `heuristic_fallback` / `error` / `skipped`).
Covered by `tests/unit/test_decision_classifier.py`,
`tests/unit/test_prometheus.py`.


### Classify fatal serve config and stop KeepAlive crash-loop spam ([#1453](https://github.com/naveenreddyalka/daari/issues/1453))

<!-- tracking:#1453 -->
**Status:** Done (2026-10-07). Watchdog classifies `master_key` / hard refuse
stderr, skips kickstart, unloads serve for the cycle, and includes the
reason in regression issue bodies. Covered by
`tests/unit/test_autodev_local.py`.


### compact_to_fit counts images/audio and protects multimodal turns ([#1454](https://github.com/naveenreddyalka/daari/issues/1454))

<!-- tracking:#1454 -->
**Status:** Done (2026-10-07). `estimate_tokens` adds per-image / per-audio
heuristics; image-only and audio-only turns are protected like tool pairs.
Covered by `tests/unit/test_compact_to_fit.py`.


### Watchdog cursor smoke overwrites stale success JSON ([#1425](https://github.com/naveenreddyalka/daari/issues/1425))

<!-- tracking:#1425 -->
**Status:** Done (2026-10-07). Cursor-shaped smoke runs via
`autodev_local.py cursor-smoke` and always rewrites `smoke-latest.json`,
including on `ConnectError`, so FAIL logs cannot show a prior cycle's
`status_code: 200` / `content_chunks > 0`. Daemon crash-loop root cause
remains covered by #1453. Covered by `tests/unit/test_autodev_local.py`.


### grok-4.7 pricing, capabilities, and param compat ([#1466](https://github.com/naveenreddyalka/daari/issues/1466))

<!-- tracking:#1466 -->
**Status:** Done (2026-10-07). Lab $2/$6 + $0.50 cache read for `grok-4.7`
(LiteLLM 1.105 RC day-one); capabilities match other frontier chat IDs; no
sampler strip (none published). Covered by `tests/unit/test_grok_4_7_pricing.py`.


### claude-opus-5-5 pricing, capabilities, and param compat ([#1467](https://github.com/naveenreddyalka/daari/issues/1467))

<!-- tracking:#1467 -->
**Status:** Done (2026-10-07). Lab $4/$20 + cache rates for `claude-opus-5-5`
(LiteLLM 1.104); capabilities + Anthropic `line: opus`; sampler strip matches
Sonnet 5.5. Covered by `tests/unit/test_claude_opus_5_5_pricing.py`.


### MCP OAuth mint/deny audit_log events ([#1468](https://github.com/naveenreddyalka/daari/issues/1468))

<!-- tracking:#1468 -->
**Status:** Done (2026-10-07). `POST /oauth/token` records
`mcp_oauth.token_minted` / `mcp_oauth.token_denied` via the enterprise audit
sink (kind, expires_in, scope, token fingerprint — never the raw token).
Covered by `tests/unit/test_mcp_oauth_token_mint.py`.


### OpenAI-compatible /v1/decisions on local models + gpt-6-luna ([#1474](https://github.com/naveenreddyalka/daari/issues/1474))

<!-- tracking:#1474 -->
**Status:** Done (2026-10-07). `POST /v1/decisions` accepts the OpenAI
Decisions beta shape; local decision models (`nimble`/`clef`/…) run via the
systemone executor; `gpt-6-luna` passes through L6 with `no_frontier` /
`region_pin` fences. Pricing $0.10/1M input (no output), `decisions` rate
family, cost headers + usage ledger. Covered by `tests/unit/test_decisions.py`.


### MCP proxy response cost headers ([#1469](https://github.com/naveenreddyalka/daari/issues/1469))

<!-- tracking:#1469 -->
**Status:** Done (2026-10-07). Successful `/mcp/proxy` `tools/call` responses
emit the standard `x-daari-response-cost*` set via `modality_response_headers`
(zero USD when no model tokens). `tools/list` omits cost headers. Covered by
`tests/unit/test_mcp_openapi_proxy.py`.


### MCP OAuth scope enforcement + RFC 7009 revocation ([#1475](https://github.com/naveenreddyalka/daari/issues/1475))

<!-- tracking:#1475 -->
**Status:** Done (2026-10-08). Local AS mint rejects scopes outside
`scopes_supported` (`invalid_scope` + audit); `/mcp` requires the `mcp` scope
claim (403 + audit); `POST /oauth/revoke` denylists by `jti` until remaining
`exp`; AS metadata advertises `revocation_endpoint`. Covered by
`tests/unit/test_mcp_oauth_token_mint.py`.


### OTel, guardrails, and retry on /mcp/proxy + /v1/systemone (+ OCR input) ([#1476](https://github.com/naveenreddyalka/daari/issues/1476))

<!-- tracking:#1476 -->
**Status:** Done (2026-10-08). `/mcp/proxy` and `/v1/systemone` emit OTel client
spans and wrap upstream HTTP in `run_upstream`; MCP guardrails screen proxy
tool args/results; systemone screens `state`/`questions` (+ answer output);
OCR applies input guardrails before dispatch. Covered by
`tests/unit/test_mcp_openapi_proxy.py`, `tests/unit/test_systemone.py`,
`tests/unit/test_ocr.py`.


### Read-only keys/teams/spend admin plane ([#1477](https://github.com/naveenreddyalka/daari/issues/1477))

<!-- tracking:#1477 -->
**Status:** Done (2026-10-08). Admin-gated `GET /v1/daari/keys` and
`GET /v1/daari/teams` return redacted inventories (id/alias/team/budgets/tier
caps/expiry + current spend; never secrets or hashes). Web-ui adds Keys and
Teams sections plus spend breakdown from `report.teams` /
`report.model_group_spend`. Covered by `tests/unit/test_admin_read_plane.py`
and `packages/web-ui/test/dashboard.test.js`.


### Responses multi-agent beta fields (#1478)

<!-- tracking:#1478 -->
**Status:** Done (2026-10-08). `ResponsesRequest.multi_agent` is declared and
forwarded on the L6 OpenAI payload (plus `OpenAI-Beta:
responses_multi_agent=v1`); local / no-frontier paths return an honest 400.
`unsupported_responses_tools` is wired at ingress. Covered by
`tests/unit/test_responses_multi_agent.py`.


### Anthropic capabilities.thinking.types.disabled ([#1481](https://github.com/naveenreddyalka/daari/issues/1481))

<!-- tracking:#1481 -->
**Status:** Done (2026-10-08). Anthropic-native `/v1/models` cards include
`capabilities.thinking.types.disabled.supported` (true by default, including
local ids). Covered by `tests/unit/test_anthropic_gateway.py`.


### Age-encrypt backup create/restore round-trip ([#1482](https://github.com/naveenreddyalka/daari/issues/1482))

<!-- tracking:#1482 -->
**Status:** Done (2026-10-08). Hermetic age encrypt/restore covers virtual keys,
spend, and audit when `age` is on PATH, and skips when it is not. Missing
recipient and missing identity stay fail-closed with `BackupError`. Covered by
`tests/unit/test_backup_restore.py`.


### Grafana panels for decision classifier series ([#1483](https://github.com/naveenreddyalka/daari/issues/1483))

<!-- tracking:#1483 -->
**Status:** Done (2026-10-08). Overview dashboard charts
`daari_decision_classifier_total` by outcome and
`daari_decision_classifier_latency_ms` p50/p95. Covered by
`tests/unit/test_grafana_dashboard.py`.


### Decisions-path input-only rates for gpt-6-luna ([#1484](https://github.com/naveenreddyalka/daari/issues/1484))

<!-- tracking:#1484 -->
**Status:** Done (2026-10-08). Chat/Responses keep $0.10 / $0.50 for
`gpt-6-luna`. `POST /v1/decisions` bills that id input-only ($0.10, $0 output,
$0 cache read/write) via `billing_path="decisions"`. Covered by
`tests/unit/test_gpt_6_luna_decisions_pricing.py` and
`tests/unit/test_decisions.py`.


### Guardrails + OTel + local retry on /v1/decisions ([#1497](https://github.com/naveenreddyalka/daari/issues/1497))

<!-- tracking:#1497 -->
**Status:** Done (2026-10-08). `/v1/decisions` screens flattened input+questions
and answer text via endpoint guardrails, opens `daari.decisions` OTel spans,
routes the local Ollama hop through `_post_systemone` retry, and binds optional
OpenAI-shaped `user` onto spend context. Covered by `tests/unit/test_decisions.py`.


### Normalize gpt-6-luna-decisions aliases on /v1/decisions ([#1485](https://github.com/naveenreddyalka/daari/issues/1485))

<!-- tracking:#1485 -->
**Status:** Done (2026-10-08). `normalize_decisions_model` maps
`gpt-6-luna` / `gpt-6-luna-decisions` / `openai/gpt-6-luna-decisions` to the
frontier Decisions target; unknown ids return 400. Covered by
`tests/unit/test_decisions.py`.


### Add claude-haiku-5-5 pricing + reprice sonnet/opus-5-5 cache reads ([#1505](https://github.com/naveenreddyalka/daari/issues/1505))

<!-- tracking:#1505 -->
**Status:** Done (2026-10-09). `claude-haiku-5-5` catalog with ≤100K rates and
100K-threshold scaling (cache read $0.05 / 1h write $1.00 above); Sonnet/Opus
5.5 cache reads halved to $0.10 / $0.20; capabilities, Anthropic `line: haiku`,
and sampler strip. Covered by `tests/unit/test_claude_haiku_5_5_pricing.py`.


### Bill gpt-6-luna chat/responses cached input at $0.01/MTok ([#1506](https://github.com/naveenreddyalka/daari/issues/1506))

<!-- tracking:#1506 -->
**Status:** Done (2026-10-09). Chat/Responses `gpt-6-luna` sets
`cached_input_per_1m: 0.01` so prompt-cache hits are not billed at the $0.10
input rate; Decisions overlay still zeros cache/output. Covered by
`tests/unit/test_gpt_6_luna_decisions_pricing.py`.


### Fleet-durable MCP OAuth revoked-jti denylist ([#1498](https://github.com/naveenreddyalka/daari/issues/1498))

<!-- tracking:#1498 -->
**Status:** Done (2026-10-09). Revoked JTIs use Redis (`cache.backend=redis`) or
Postgres (`observability.postgres_url`, `memory:` in tests); single-pod keeps
in-process. Doctor warns on multi-replica `local_as` without a shared store;
denylist is TTL-bound and not backup-critical. Covered by
`tests/unit/test_revoked_jti_store.py`.


### Paginate + audit GET /v1/daari/keys and /teams ([#1499](https://github.com/naveenreddyalka/daari/issues/1499))

<!-- tracking:#1499 -->
**Status:** Done (2026-10-09). Admin inventories accept `limit`/`offset`
(default cap 100, max 500) and return `total`/`has_more`; successful GETs
emit `admin.keys.list` / `admin.teams.list` audit events. Covered by
`tests/unit/test_admin_read_plane.py`.


### Meter multi_agent subagent token usage on L6 ([#1500](https://github.com/naveenreddyalka/daari/issues/1500))

<!-- tracking:#1500 -->
**Status:** Done (2026-10-09). OpenAI aggregated top-level `usage` (includes
subagents) stays the metered total; when nested `agent_usages` /
`usage_by_agent` under-count relative to top-level, parent+nested tokens and
cost are summed before ledger write. Per-agent rows land on
`daari_meta.agent_usage` for attribution without double-billing. Covered by
`tests/unit/test_responses_multi_agent.py`.


### Anthropic server_tools + lifecycle on /v1/models ([#1507](https://github.com/naveenreddyalka/daari/issues/1507))

<!-- tracking:#1507 -->
**Status:** Done (2026-10-09). Anthropic-native model cards expose
`lifecycle` / `deprecated_at` / `retires_at` and
`capabilities.server_tools` (Claude 5.x true; locals false). List honors
`lifecycle` query (default active+deprecated; `retired` only when requested).
Covered by `tests/unit/test_anthropic_gateway.py`.


### Decisions model/user budget 402 + user_id ledger ([#1518](https://github.com/naveenreddyalka/daari/issues/1518))

<!-- tracking:#1518 -->
**Status:** Done (2026-10-09). `POST /v1/decisions` applies the same
`model_group` / `model_max_budget` / `user_daily_usd_cap` 402 pre-checks as
chat before any local or frontier call. `usage_ledger.record` carries
`user_id` from the request body so `/v1/daari/report` `users` attributes
decisions traffic. Covered by `tests/unit/test_decisions.py`.


### Decisions L0 exact cache for typed judgments ([#1508](https://github.com/naveenreddyalka/daari/issues/1508))

<!-- tracking:#1508 -->
**Status:** Done (2026-10-09). Identical `POST /v1/decisions` requests
(normalized model + input + questions) hit the shared L0 exact cache with
`daari_meta.tier=L0` / `cache_hit=true`. Default-on via
`decisions.cache_enabled` (requires `cache.l0.enabled`);
`X-Daari-No-Cache: true` bypasses. Guardrail blocks never write. Prom
records L0 hits with `modality=decisions`. Covered by
`tests/unit/test_decisions.py` and
`tests/integration/test_gateway_flow.py`.


### Map OpenAI chat-latest rolling alias in catalog ([#1509](https://github.com/naveenreddyalka/daari/issues/1509))

<!-- tracking:#1509 -->
**Status:** Done (2026-10-09). `chat-latest` prices at the published ChatGPT
Instant rates ($5 / $0.50 cached / $30) as a rolling alias (snapshot moves;
prefer `gpt-6-astra` for pins). Capabilities + `/v1/models` when configured
as a frontier provider. Covered by `tests/unit/test_chat_latest_pricing.py`.


### Alias service_tier fast to 2.0× (OpenAI Fast mode) ([#1527](https://github.com/naveenreddyalka/daari/issues/1527))

<!-- tracking:#1527 -->
**Status:** Done (2026-10-09). `service_tier: "fast"` (OpenAI Fast mode,
former Priority) multiplies `cost_usd` at 2.0× like `priority`; no
`service_tier_ignored`. Chat + Responses HTTP models forward `fast`
unchanged. Docs: budgets-frontier service-tier note. Covered by
`tests/unit/test_service_tier.py`.


### Ultrafast service_tier (6×) with model + EU gating ([#1519](https://github.com/naveenreddyalka/daari/issues/1519))

<!-- tracking:#1519 -->
**Status:** Done (2026-10-09). `service_tier: "ultrafast"` bills at 6×
Standard for `gpt-6.1-sol` / `gpt-6-astra`; unsupported models and
EU-pinned Astra clear the tier with `daari_meta.warning`
(`ultrafast_unsupported_model` / `ultrafast_eu_unsupported`). Docs:
budgets-frontier. Covered by `tests/unit/test_service_tier.py`.


### claude-haiku-5-5 fidelity (budget_tokens, 5m write, cards) ([#1520](https://github.com/naveenreddyalka/daari/issues/1520))

<!-- tracking:#1520 -->
**Status:** Done (2026-10-09). Haiku 5.5 egress maps `budget_tokens`
thinking to adaptive + `output_config.effort` with a `daari_meta` warning;
5m cache writes bill $0.125 / $0.625 (above 100K); Anthropic `/v1/models`
cards advertise 1M context, 128K max output, adaptive default medium.
Covered by `tests/unit/test_claude_haiku_5_5_pricing.py`.


### OpenAI /v1/models lifecycle + server_tools and retired routing ([#1521](https://github.com/naveenreddyalka/daari/issues/1521))

<!-- tracking:#1521 -->
**Status:** Done (2026-10-10). OpenAI-shaped list/retrieve cards expose the
same `lifecycle` / `server_tools` data as the Anthropic facade; `lifecycle`
query filter works on both shapes. Catalog `retired` models fail closed with
HTTP 410 (`models.reject_retired`, default true); `deprecated` models still
serve with `daari_meta.warning=model_deprecated`. Covered by
`tests/unit/test_openai_models_lifecycle.py`.


### Pooled Postgres revoked-jti denylist hot path ([#1522](https://github.com/naveenreddyalka/daari/issues/1522))

<!-- tracking:#1522 -->
**Status:** Done (2026-10-10). `PostgresRevokedJtiStore` uses the shared
`psycopg_pool` (#975); `is_revoked` / `revoke` prune on the same checkout
(interval-throttled DELETE) so MCP token validation no longer opens two raw
connections per lookup. Redis + in-process backends unchanged. Covered by
`tests/unit/test_revoked_jti_store.py`.


### Honor Idempotency-Key on POST /v1/decisions ([#1528](https://github.com/naveenreddyalka/daari/issues/1528))

<!-- tracking:#1528 -->
**Status:** Done (2026-10-10). `Idempotency-Key` replays local and frontier
`POST /v1/decisions` responses from the on-box store without a second
route/upstream call; same key + different body → 409 `idempotency_conflict`;
missing key is a no-op. Docs: headers.md, config.md. Covered by
`tests/unit/test_idempotency.py`.


### Reject stream=true on POST /v1/decisions ([#1529](https://github.com/naveenreddyalka/daari/issues/1529))

<!-- tracking:#1529 -->
**Status:** Done (2026-10-10). `stream: true` on Decisions returns HTTP 400
(`invalid_request`) stating streaming is unsupported; `stream: false` /
omitted continue to succeed. OpenAPI does not advertise a stream field.
Covered by `tests/unit/test_decisions.py`.


### Paginate GET /v1/daari/audit with limit/offset ([#1530](https://github.com/naveenreddyalka/daari/issues/1530))

<!-- tracking:#1530 -->
**Status:** Done (2026-10-10). Audit list clamps `limit`/`offset` like keys/teams
and returns `entries`, `total`, `limit`, `offset`, `has_more` (default cap 100).
SQLite + Postgres audit stores gain `count()` and `list(offset=)`. Covered by
`tests/unit/test_admin_read_plane.py`.


### OpenAI regional-processing 10% uplift when region_pin set ([#1531](https://github.com/naveenreddyalka/daari/issues/1531))

<!-- tracking:#1531 -->
**Status:** Done (2026-10-10). `cost_usd` applies 1.10× for us/eu `region_pin`
on OpenAI models released on or after 2026-03-05 (chat, Responses headers,
Decisions input-only, spend ledger). Unset pin unchanged. Docs:
budgets-frontier, data-residency. Covered by
`tests/unit/test_regional_pricing.py`.


### Refresh ENTERPRISE.md after Oct 7–10 drain ([#1470](https://github.com/naveenreddyalka/daari/issues/1470))

<!-- tracking:#1470 -->
**Status:** Done (2026-10-10). Living PRD marks rows 55–59 Shipped, rewrites
stand + next-5 for ops-docs / hot-reload / MCP allowlist, and drops watch
rows that already landed. Covered by `tests/unit/test_enterprise_prd_docs.py`.


### Doctor + Helm + auth-and-keys coverage for /v1/decisions ([#1501](https://github.com/naveenreddyalka/daari/issues/1501))

<!-- tracking:#1501 -->
**Status:** Done (2026-10-10). Doctor `decisions` tip for systemone/frontier
gaps; Helm values comment for decisions/systemone via ollama+frontier;
auth-and-keys lists `decisions` rate family. Covered by
`tests/unit/test_doctor_decisions.py`, `test_doctor_health_decisions_docs.py`,
`test_auth_and_keys_decisions_family.py`.


### Filter GET /v1/models by virtual-key allowlist ([#1555](https://github.com/naveenreddyalka/daari/issues/1555))

<!-- tracking:#1555 -->
**Status:** Done (2026-10-10). OpenAI and Anthropic `/v1/models` list payloads
honor key ∪ team `allowed_models` / model groups (master / unrestricted VK
unchanged). Retrieve returns 404 outside the allowlist; lifecycle filters
compose. Docs: virtual-keys. Covered by
`tests/unit/test_models_catalog_allowlist.py`.


### Track last_used_at on virtual keys + status/idle filters ([#1545](https://github.com/naveenreddyalka/daari/issues/1545))

<!-- tracking:#1545 -->
**Status:** Done (2026-10-10). SQLite + Postgres VK stores gain nullable
`last_used_at` (throttled touch on successful auth). Surfaced on CLI list/show
and `GET /v1/daari/keys`; `--status` / `?status=` and `--idle-days` /
`?idle_days=` filter inventory. Docs: virtual-keys. Covered by
`tests/unit/test_vk_last_used.py`.


### Proactive key-expiry signals — doctor, Prometheus, webhook ([#1546](https://github.com/naveenreddyalka/daari/issues/1546))

<!-- tracking:#1546 -->
**Status:** Done (2026-10-10). `daari doctor` warns on keys expiring within
`alerts.key_expiry_warn_days` (default 14) and counts expired-but-not-revoked.
Prometheus `daari_virtual_keys{status=...}` gauge refreshes on scrape. Opt-in
signed `key_expiry` webhook (Redis-deduped, fail-open). Covered by
`tests/unit/test_doctor_key_expiry.py` and `tests/unit/test_key_expiry_alerts.py`.


### Retired-model audit, reject metric, doctor lifecycle ([#1549](https://github.com/naveenreddyalka/daari/issues/1549))

<!-- tracking:#1549 -->
**Status:** Done (2026-10-10). Retired 410s write `models.retired_denied` audit
rows and increment `daari_rejects_total{kind="retired"}`. `daari doctor`
errors on configured retired tier/frontier/pool models and tips on deprecated.
Covered by `tests/unit/test_model_lifecycle_signals.py`.


### Decisions L0 cache_scope tenancy isolation test ([#1554](https://github.com/naveenreddyalka/daari/issues/1554))

<!-- tracking:#1554 -->
**Status:** Done (2026-10-10). Hermetic ASGI test: two `cache_scope=key` VKs
miss each other's identical `/v1/decisions` bodies; same key hits L0. Optional
same-team hit / cross-team miss for `cache_scope=team`. Covered by
`tests/unit/test_decisions_cache_scope.py`.


### Doctor tip for unsigned key_expiry webhooks ([#1563](https://github.com/naveenreddyalka/daari/issues/1563))

<!-- tracking:#1563 -->
**Status:** Done (2026-10-10). Optional doctor `key_expiry_webhook_secret`
warns when `alerts.key_expiry_webhook_url` is set without a signing secret.
Covered by `tests/test_doctor.py`.


### Grafana panels for virtual_keys lifecycle and retired rejects ([#1564](https://github.com/naveenreddyalka/daari/issues/1564))

<!-- tracking:#1564 -->
**Status:** Done (2026-10-11). Stock Grafana overview adds **Virtual keys by
status** (`daari_virtual_keys{status}`) and **Retired model rejects**
(`daari_rejects_total{kind="retired"}`). Covered by
`tests/unit/test_grafana_dashboard.py`.


### Hermetic scrape refreshes daari_virtual_keys gauge ([#1566](https://github.com/naveenreddyalka/daari/issues/1566))

<!-- tracking:#1566 -->
**Status:** Done (2026-10-11). ASGI/`prometheus_text_for_app` pin: mixed
active / expiring_soon / expired / revoked keys appear on GET `/metrics`;
enabled key_expiry alerter posts once on scrape. Covered by
`tests/unit/test_metrics_virtual_keys.py`.


### Docs: key_expiry webhook + warn_days next to budget alerts ([#1565](https://github.com/naveenreddyalka/daari/issues/1565))

<!-- tracking:#1565 -->
**Status:** Done (2026-10-11). Operator guides document
`key_expiry_webhook_url` / `_secret` / `warn_days`, payload
`event: key_expiry`, `X-Daari-Signature` reuse, doctor `key_expiry`, and
`daari_virtual_keys`. Covered by `tests/unit/test_key_expiry_docs.py`.


### Docs: keys list --status / --idle-days in cli.md ([#1571](https://github.com/naveenreddyalka/daari/issues/1571))

<!-- tracking:#1571 -->
**Status:** Done (2026-10-11). CLI reference documents `keys list --status`
and `--idle-days` plus `last_used_at` throttle. Covered by
`tests/unit/test_keys_list_cli_docs.py`.


### Pin keys list --help for --status and --idle-days ([#1572](https://github.com/naveenreddyalka/daari/issues/1572))

<!-- tracking:#1572 -->
**Status:** Done (2026-10-11). Unit test asserts `daari keys list --help`
mentions `--status` and `--idle-days`. Covered by
`tests/unit/test_keys_list_cli_help.py`.


### Stats virtual_keys lifecycle counts ([#1573](https://github.com/naveenreddyalka/daari/issues/1573))

<!-- tracking:#1573 -->
**Status:** Done (2026-10-11). `GET /v1/daari/stats` includes `virtual_keys`
(`active` / `expired` / `expiring_soon` / `revoked`) matching the Prom gauge.
Docs: metrics-prometheus / traces-stats. Covered by
`tests/unit/test_stats_virtual_keys.py`.


### Pin Grafana dashboard panel ids unique ([#1574](https://github.com/naveenreddyalka/daari/issues/1574))

<!-- tracking:#1574 -->
**Status:** Done (2026-10-11). Unit pin asserts every panel `id` in
`deploy/grafana/daari-dashboard.json` is unique. Covered by
`tests/unit/test_grafana_dashboard.py`.


### Doctor-health docs name key_expiry checks ([#1575](https://github.com/naveenreddyalka/daari/issues/1575))

<!-- tracking:#1575 -->
**Status:** Done (2026-10-11). Doc pin asserts `doctor-health.md` names
`key_expiry` and `key_expiry_webhook_secret`. Covered by
`tests/unit/test_doctor_key_expiry_docs.py`.

### Keys export/import round-trips last_used_at, priority, cache_scope ([#1581](https://github.com/naveenreddyalka/daari/issues/1581))

<!-- tracking:#1581 -->
**Status:** Done (2026-10-11). `daari keys export` / `import` carry
`last_used_at`, `priority`, and `cache_scope` (additive on schema 1; older
docs default). Docs: virtual-keys.md backup section. Covered by
`tests/unit/test_keys_export_import.py`.

### RBAC analyst floors on route preview / diversity / learn / feedback ([#1588](https://github.com/naveenreddyalka/daari/issues/1588))

<!-- tracking:#1588 -->
**Status:** Done (2026-10-11). `GET/POST /v1/daari/route/preview`,
`GET /v1/daari/cache/diversity`, `GET /v1/daari/learn/stats`, and
`POST /v1/daari/feedback` require `analyst` via `_require_role` (same SSO-off
viewer convention as stats). Docs: auth-and-keys role matrix. Covered by
`tests/unit/test_daari_admin_role_floors.py` and SSO RBAC matrix.

### Doctor tip for empty VK allowlist∩catalog ([#1582](https://github.com/naveenreddyalka/daari/issues/1582))

<!-- tracking:#1582 -->
**Status:** Done (2026-10-11). `daari doctor` emits optional `vk_empty_allowlist`
when an active virtual key's non-empty `allowed_models` / `model_groups` match
zero effective catalog cards. Covered by
`tests/unit/test_doctor_vk_empty_allowlist.py`.

### Local decision-model guardrail check ([#1589](https://github.com/naveenreddyalka/daari/issues/1589))

<!-- tracking:#1589 -->
**Status:** Done (2026-10-11). Guardrail `kind: decision` evaluates a local
`/v1/systemone` predicate (no frontier egress); `on_error` warn/block.
Docs: guardrails.md decision-model checks. Covered by
`tests/unit/test_guardrails_decision.py`.

### Configurable local decisions catalog ([#1590](https://github.com/naveenreddyalka/daari/issues/1590))

<!-- tracking:#1590 -->
**Status:** Done (2026-10-11). Built-in local decisions catalog adds
`drex-1.5` / `microsoft-decision-1`; `decisions.local_models` extends it
(PATCH/ownership). Doctor tip `decisions_local_models`. Docs: ollama.md.
Covered by `tests/unit/test_decisions_local_catalog.py`.

### Helm NetworkPolicy + topology spread ([#1591](https://github.com/naveenreddyalka/daari/issues/1591))

<!-- tracking:#1591 -->
**Status:** Done (2026-10-12). Optional `networkPolicy.enabled` (default
off) renders ingress/egress NetworkPolicy; `affinity` /
`topologySpreadConstraints` pass through to the Deployment. Docs:
capacity-helm.md. Covered by `tests/unit/test_helm_chart.py`.

### Per-key concurrency + named per-model rate map ([#1592](https://github.com/naveenreddyalka/daari/issues/1592))

<!-- tracking:#1592 -->
**Status:** Done (2026-10-12). `VirtualKey`/`Team.max_in_flight` and
`rate_limit.models` (exact/longest-prefix) with Redis/SQLite gauges;
rejects kinds `concurrency` vs `key_concurrency`/`team_concurrency`.
Docs: auth-and-keys.md. Covered by `tests/unit/test_rate_limit.py`.

### Team cache_scope/priority in keys export/import ([#1595](https://github.com/naveenreddyalka/daari/issues/1595))

<!-- tracking:#1595 -->
**Status:** Done (2026-10-12). `export_document` / `import_document` round-trip
team `cache_scope` and `priority` (SQLite + Postgres); legacy docs default
to global/normal. Docs: virtual-keys.md Backup. Covered by
`tests/unit/test_keys_export_import.py`.

### Web UI keys/teams last_used_at, priority, cache_scope ([#1596](https://github.com/naveenreddyalka/daari/issues/1596))

<!-- tracking:#1596 -->
**Status:** Done (2026-10-12). Admin keys table shows `last_used_at` (or
"never"), `priority`, and `cache_scope`; teams table shows `priority` and
`cache_scope`. XSS-safe text cells. Covered by
`packages/web-ui/test/dashboard.test.js`.

### Web UI keys status and idle_days filters ([#1597](https://github.com/naveenreddyalka/daari/issues/1597))

<!-- tracking:#1597 -->
**Status:** Done (2026-10-12). Virtual keys section filters via
`status` / `idle_days` query params on `GET /v1/daari/keys`; status line
reflects filter and `has_more`. Covered by
`packages/web-ui/test/dashboard.test.js`.

### Bench Decisions / System One vs LiteLLM ([#1599](https://github.com/naveenreddyalka/daari/issues/1599))

<!-- tracking:#1599 -->
**Status:** Done (2026-10-12). `bench_vs_litellm` corpus adds `/v1/decisions`
and `/v1/systemone` scenarios; skips LiteLLM when the peer lacks the route;
report section with ms + speedup. Covered by
`tests/unit/test_bench_vs_litellm.py`.

### Guardrails decision-rule data plane ([#1610](https://github.com/naveenreddyalka/daari/issues/1610))

<!-- tracking:#1610 -->
**Status:** Done (2026-10-12). Decision predicates offload via
`asyncio.to_thread` / async client; incremental streams defer decision rules
to final flush; chat blocks write `guardrail.blocked` audit rows;
`daari_guardrail_trips_total` gains a `kind` label; optional per-rule
`timeout_seconds`. Covered by `tests/unit/test_guardrails_decision.py`.

### Teams metadata export/import + Postgres parity ([#1611](https://github.com/naveenreddyalka/daari/issues/1611))

<!-- tracking:#1611 -->
**Status:** Done (2026-10-12). Team `metadata_json` (`max_in_flight`,
`model_group_budgets`, `model_max_budget`) round-trips through keys
export/import; Postgres `create_team` / export / import persist the same
fields. Covered by `tests/unit/test_keys_export_import.py`.

### Audit budget / rate-limit / concurrency rejects ([#1616](https://github.com/naveenreddyalka/daari/issues/1616))

<!-- tracking:#1616 -->
**Status:** Done (2026-10-12). Hard 402/429/503 control-plane rejects write
`budget.exceeded`, `rate_limit.exceeded`, and `concurrency.exceeded` audit
rows (scope detail, no prompts/secrets). Covered by
`tests/unit/test_reject_audit.py`.

### Operable concurrency caps — CLI/admin/Helm/gauges ([#1612](https://github.com/naveenreddyalka/daari/issues/1612))

<!-- tracking:#1612 -->
**Status:** Done (2026-10-13). `--max-in-flight` on `keys create` /
`team-create`; list/`export --json` + admin/web-ui expose the cap; Helm
`rateLimit.maxInFlight` / `rateLimit.models`; scrape
`daari_in_flight{scope,id}` / `_max`. Covered by
`tests/unit/test_keys_max_in_flight_cli.py`,
`tests/unit/test_metrics_in_flight_scopes.py`,
`tests/unit/test_helm_chart.py`.

### Helm external netpol egress + scheduling knobs ([#1613](https://github.com/naveenreddyalka/daari/issues/1613))

<!-- tracking:#1613 -->
**Status:** Done (2026-10-13). NetworkPolicy Redis/Postgres egress when
`rateLimit.redisUrl` / `postgres.url` are set; `extraEgress`; Deployment
`priorityClassName` / `nodeSelector` / `tolerations` / `initContainers` /
`extraEnv`. Docs: capacity-helm.md. Covered by
`tests/unit/test_helm_chart.py`, `tests/unit/test_capacity_helm_docs.py`.

### Hermetic RPM window clock for flake-free tests ([#1614](https://github.com/naveenreddyalka/daari/issues/1614))

<!-- tracking:#1614 -->
**Status:** Done (2026-10-13). Counter backends bucket via `_wall_time()`
(monkeypatchable); `test_rpm_returns_429` freezes mid-window and at :59.9.
Covered by `tests/unit/test_rate_limit_clock.py`,
`tests/unit/test_virtual_keys.py`.

### Soft rate-limit warning with concurrency gauge binding ([#1617](https://github.com/naveenreddyalka/daari/issues/1617))

<!-- tracking:#1617 -->
**Status:** Done (2026-10-13). Soft RPM/TPM warning header and metric stay
when a tighter per-key/team/model `max_in_flight` gauge wins
`X-RateLimit-*` headers. Docs: headers.md. Covered by
`tests/unit/test_soft_warning_metrics.py`.

### Idempotency-Key on POST /v1/systemone ([#1618](https://github.com/naveenreddyalka/daari/issues/1618))

<!-- tracking:#1618 -->
**Status:** Done (2026-10-13). `Idempotency-Key` replays systemone with the
same semantics as `/v1/decisions` (identical body replay, 409 on mismatch,
in-flight wait). Docs: headers.md, http-api.md. Covered by
`tests/unit/test_idempotency.py`.

### Helm PrometheusRule alert pack ([#1630](https://github.com/naveenreddyalka/daari/issues/1630))

<!-- tracking:#1630 -->
**Status:** Done (2026-10-13). Opt-in `prometheusRules` PrometheusRule for
backend/budget/errors/queue/guardrails/key-expiry; thresholds in values.
Docs: metrics-prometheus.md. Covered by `tests/unit/test_helm_chart.py`.

### Local decisions catalog on /v1/models and /api/tags ([#1619](https://github.com/naveenreddyalka/daari/issues/1619))

<!-- tracking:#1619 -->
**Status:** Done (2026-10-13). When `systemone.enabled`, built-in +
`decisions.local_models` ids appear on OpenAI `/v1/models` and Ollama
`/api/tags` with capability `decision`; VK allowlists still filter.
Docs: ollama.md, config.md. Covered by `tests/unit/test_models_catalog.py`,
`tests/unit/test_ollama_decisions_tags.py`.

### Per-server MCP rpm/tpm ceilings ([#1620](https://github.com/naveenreddyalka/daari/issues/1620))

<!-- tracking:#1620 -->
**Status:** Done (2026-10-14). Optional `rpm` / `tpm` on each
`integrations.mcp_servers[]` entry (0 = unlimited) enforced on egress
`tools/call` and `tools/list` with 429, `Retry-After`, and
`X-RateLimit-Scope: mcp_server:<id>`. Independent of key-family `mcp`
ceilings (both apply). Doctor tip `mcp_server_rate_limits`; config.md +
mcp.md. Covered by `tests/unit/test_mcp_server_rate_limits.py`.

### Fleet-durable request/event log backend ([#1631](https://github.com/naveenreddyalka/daari/issues/1631))

<!-- tracking:#1631 -->
**Status:** Done (2026-10-14). `observability.request_log.backend`
`jsonl|postgres` (default jsonl); postgres writes land in
`daari_request_log` via `observability.postgres_url`, best-effort.
Retention prune, backup catalog, doctor fleet warnings, and Helm
`postgres.enabled` cover the shared backend. Covered by
`tests/unit/test_postgres_request_log.py`.

### MCP proxy/task Prometheus parity ([#1632](https://github.com/naveenreddyalka/daari/issues/1632))

<!-- tracking:#1632 -->
**Status:** Done (2026-10-14). Register `mcp` modality so `/mcp/proxy`
spans use `gen_ai.operation.name=mcp`; proxy tools/call bumps
`daari_mcp_tool_calls_total` (`proxy.<name>`) and modality request
series; MCP tasks emit `daari_mcp_tasks_total` + OTel spans; Grafana
MCP panel includes proxy/task queries. Covered by
`tests/unit/test_mcp_proxy_metrics.py`.

### Helm Grafana overview dashboard ConfigMap ([#1636](https://github.com/naveenreddyalka/daari/issues/1636))

<!-- tracking:#1636 -->
**Status:** Done (2026-10-14). Opt-in `grafanaDashboard.enabled` renders a
ConfigMap embedding `files/grafana/daari-dashboard.json` with
`grafana_dashboard: "1"` sidecar labels; capacity-helm + metrics docs.
Covered by `tests/unit/test_helm_chart.py`.

### Helm optional image.digest pin ([#1637](https://github.com/naveenreddyalka/daari/issues/1637))

<!-- tracking:#1637 -->
**Status:** Done (2026-10-14). Optional `image.digest` (empty default); when set,
Deployment + backup CronJob use `repository@sha256:…` (digest wins over tag).
NOTES + capacity-helm document cosign verify via RELEASING.md. Covered by
`tests/unit/test_helm_chart.py`.

### Grafana scoped in-flight panels ([#1638](https://github.com/naveenreddyalka/daari/issues/1638))

<!-- tracking:#1638 -->
**Status:** Done (2026-10-14). Overview dashboard panel for
`daari_in_flight` / `daari_in_flight_max` with legend by `scope`/`id`;
metrics-prometheus docs list the series next to the global gate. Covered by
`tests/unit/test_grafana_dashboard.py`.

### Prometheus cache invalidate counters ([#1639](https://github.com/naveenreddyalka/daari/issues/1639))

<!-- tracking:#1639 -->
**Status:** Done (2026-10-14). `daari_cache_invalidate_total{scope,result}` plus
`daari_cache_invalidate_entries_removed_total{layer}` on admin invalidate;
metrics-prometheus.md. Covered by `tests/unit/test_cache_invalidate_metrics.py`.

### Subject erasure for Postgres request/event log ([#1651](https://github.com/naveenreddyalka/daari/issues/1651))

<!-- tracking:#1651 -->
**Status:** Done (2026-10-14). `daari erase` deletes matching `daari_request_log`
rows when `observability.request_log.backend=postgres` (dry-run counts only);
JSONL path unchanged. Covered by `tests/unit/test_erasure.py`,
`tests/unit/test_postgres_request_log.py`.

### Postgres outage fail-closed auth + budget degrade ([#1652](https://github.com/naveenreddyalka/daari/issues/1652))

<!-- tracking:#1652 -->
**Status:** Done (2026-10-14). Postgres VK unreachable → `503` /
`postgres_unavailable` (never open); usage-ledger spend errors soft-allow with
`X-Daari-Budget-Degraded` + `daari_budget_degraded`; `/ready` + doctor PG
probes; outage matrix in auth-and-keys.md. Covered by
`tests/unit/test_postgres_outage.py`.

### Default OpenAI model lifecycle + shutdown_date ([#1653](https://github.com/naveenreddyalka/daari/issues/1653))

<!-- tracking:#1653 -->
**Status:** Done (2026-10-14). Shipped `_DEFAULT_MODEL_LIFECYCLE` for the
2026-10-23 and 2027-01-14 OpenAI waves (operator overrides win); OpenAI
`/v1/models` cards expose `shutdown_date`; stock `frontier.model` →
`gpt-6-luna`; doctor flags deprecated defaults; retired wave models 410
without operator config. Covered by `tests/unit/test_default_model_lifecycle.py`.

### MCP per-server 429 audit + reject metrics ([#1654](https://github.com/naveenreddyalka/daari/issues/1654))

<!-- tracking:#1654 -->
**Status:** Done (2026-10-15). Per-server MCP rpm/tpm 429s (ingress HTTP and
chat soft path) bump `daari_rejects_total{kind="rate_limit"}` and write
`rate_limit.exceeded` audit with `bucket=mcp_server:<id>`; Retry-After /
X-RateLimit-Scope unchanged. Covered by `tests/unit/test_mcp_server_rate_limits.py`.

### Postgres store schema visibility in migrate + doctor ([#1655](https://github.com/naveenreddyalka/daari/issues/1655))

<!-- tracking:#1655 -->
**Status:** Done (2026-10-15). `daari migrate --dry-run` lists
`postgres.request-log` / `virtual-keys` / `audit` with schema version status
(unreachable reported, not omitted); apply is additive/idempotent; doctor
`store_migrate` warns on PG lag; upgrade.md documents migrate-before-rollout.
Covered by `tests/unit/test_migrate_schema.py`.

### Enterprise audit row for admin cache invalidate ([#1657](https://github.com/naveenreddyalka/daari/issues/1657))

<!-- tracking:#1657 -->
**Status:** Done (2026-10-15). Successful `POST /v1/daari/cache/invalidate`
writes `cache.invalidate` audit (actor, role, scope, l0/l1 removed); error
path bumps Prom `result=error` without a success audit row; auth-and-keys
catalog lists the action. Covered by `tests/unit/test_cache_invalidate.py`.

### Anthropic /v1/models decision capability parity ([#1658](https://github.com/naveenreddyalka/daari/issues/1658))

<!-- tracking:#1658 -->
**Status:** Done (2026-10-15). Local decisions ids on Anthropic-shaped
`GET /v1/models` (and retrieve) expose `capabilities.decision.supported`;
OpenAI/Ollama tags unchanged; non-decision cards keep thinking/server_tools
only. Docs: ollama.md, config.md. Covered by
`tests/unit/test_models_catalog.py`.

### MCP server rpm/tpm in config editor + Helm ([#1659](https://github.com/naveenreddyalka/daari/issues/1659))

<!-- tracking:#1659 -->
**Status:** Done (2026-10-15). Config editor ownership exposes
`integrations.mcp_servers` as `{id, rpm, tpm}` ceiling rows (secrets omitted);
PATCH merges ceilings by id; Helm `integrations.mcpServers` renders
`DAARI_INTEGRATIONS__MCP_SERVERS`. Docs: mcp.md, http-api.md, config.md.
Covered by `tests/unit/test_config_ownership.py`, `tests/unit/test_helm_chart.py`.

### Grafana + PrometheusRule for cache_invalidate ([#1660](https://github.com/naveenreddyalka/daari/issues/1660))

<!-- tracking:#1660 -->
**Status:** Done (2026-10-15). Overview dashboard panels for
`daari_cache_invalidate_total` and entries-removed; opt-in
`DaariCacheInvalidateErrors` alert; metrics-prometheus.md alert-pack table.
Covered by `tests/unit/test_grafana_dashboard.py`, `tests/unit/test_helm_chart.py`.

### Label gateway errors by HTTP status ([#1661](https://github.com/naveenreddyalka/daari/issues/1661))

<!-- tracking:#1661 -->
**Status:** Done (2026-10-15). `record_error(status=…)` buckets into
`errors_by_status`; Prometheus emits `daari_errors_total{status}`; stats +
web-ui Errors breakdown; `DaariErrorRateHigh` uses `sum(rate(...))`.
Covered by `tests/unit/test_metrics.py`, `tests/unit/test_prometheus.py`,
web-ui dashboard tests.

### CLI: mention virtual_keys in daari stats --help ([#1583](https://github.com/naveenreddyalka/daari/issues/1583))

<!-- tracking:#1583 -->
**Status:** Done (2026-10-15). `daari stats` docstring lists `virtual_keys`
lifecycle counts alongside cliff maps / backend_summary / compact-to-fit.
Covered by `tests/unit/test_stats_cli_help.py`.

### Docs: LiteLLM 1.105 RC Decisions vs daari ([#1584](https://github.com/naveenreddyalka/daari/issues/1584))

<!-- tracking:#1584 -->
**Status:** Done (2026-10-15). compare-litellm RC watch notes Decisions API
in 1.105 RC and on-box `/v1/decisions` + `/v1/systemone`; 1.104 remains GA
floor. Covered by `tests/unit/test_compare_litellm_1104.py`.

### Docs pin: virtual-keys.md GET /v1/models allowlist ([#1585](https://github.com/naveenreddyalka/daari/issues/1585))

<!-- tracking:#1585 -->
**Status:** Done (2026-10-15). Hermetic pin that virtual-keys.md documents
filtered `GET /v1/models` against key/team allowlists. Covered by
`tests/unit/test_virtual_keys_priority_docs.py`.

### Lifecycle 410 on every inference facade ([#1676](https://github.com/naveenreddyalka/daari/issues/1676))

<!-- tracking:#1676 -->
**Status:** Done (2026-10-15). `reject_retired_model` gates Ollama
`/api/chat` + `/api/generate`, `/v1/decisions`, `/v1/embeddings`,
`/v1/ocr`, and `/v1/systemone` with the existing retired-model 410 shape;
deprecated ids keep working. Covered by
`tests/unit/test_lifecycle_facade_410.py`.

### W3C traceresponse reply header ([#1682](https://github.com/naveenreddyalka/daari/issues/1682))

<!-- tracking:#1682 -->
**Status:** Done (2026-10-15). OTel middleware emits W3C `traceresponse`
(`00-<trace-id>-<child-id>-<flags>`) when inbound/active span context
exists; absent when otel off or no context. Docs: otel-genai.md. Covered by
`tests/unit/test_otel_genai.py`, `tests/unit/test_otel_docs.py`.

### Team-scoped admin reads ([#1677](https://github.com/naveenreddyalka/daari/issues/1677))

<!-- tracking:#1677 -->
**Status:** Done (2026-10-15). `?team_id=` on `/v1/daari/traces`, `/stats`,
`/report`; VK/SSO analysts restricted to their team (cross-team → 403);
SQLite + Postgres trace stores filter by `team_id`. Docs: auth-and-keys.md.
Covered by `tests/unit/test_team_scoped_admin_reads.py`.

### Consistent cross-store backup ([#1678](https://github.com/naveenreddyalka/daari/issues/1678))

<!-- tracking:#1678 -->
**Status:** Done (2026-10-15). `daari backup create --consistent` refuses a
live `/health`, checkpoints SQLite WAL, and embeds one shared `pg_dump`
(`stores/pg/consistent.sql`). Fast path unchanged. Docs: guarantees matrix in
backup-restore.md. Covered by `tests/unit/test_backup_restore.py`.

### Doctor TLS for remote Postgres/Redis ([#1679](https://github.com/naveenreddyalka/daari/issues/1679))

<!-- tracking:#1679 -->
**Status:** Done (2026-10-16). `daari doctor` warns on non-localhost
`observability.postgres_url` without `sslmode=require+` and on
`redis://` remote `cache.redis_url` (prefer `rediss://`); localhost/unix
sockets stay quiet. Docs: config.md + Helm values TLS examples +
doctor-health. Covered by `tests/unit/test_doctor_data_plane_tls.py`.

### Webhook signing-secret rotation ([#1680](https://github.com/naveenreddyalka/daari/issues/1680))

<!-- tracking:#1680 -->
**Status:** Done (2026-10-16). `daari alerts rotate-secret` moves current→
previous with audit row; dual digests on `X-Daari-Signature` during grace;
doctor tips stale previous (~7d). Docs: budgets-frontier + doctor-health.
Covered by `tests/unit/test_webhook_secret_rotation.py`.

### Per-key invalid-auth lockout ([#1684](https://github.com/naveenreddyalka/daari/issues/1684))

<!-- tracking:#1684 -->
**Status:** Done (2026-10-16). `auth.key_lockout` counts invalid attempts by
key prefix (independent of the IP throttle), returns 429 `auth_key_locked`
with `Retry-After`, and writes `auth.key_locked`. Redis fail-open; loopback
follows `auth.exempt_loopback`. Docs: config.md, auth-and-keys.md. Covered by
`tests/unit/test_key_lockout.py`.

### HTTP GET /v1/daari/events ([#1683](https://github.com/naveenreddyalka/daari/issues/1683))

<!-- tracking:#1683 -->
**Status:** Done (2026-10-16). Newest-first `GET /v1/daari/events` over the
postgres request log (`limit`/`offset`/`cursor`, optional `team_id`/`key_id`,
default 100, max 1000). JSONL-only returns 501. Docs: http-api.md,
traces-stats.md. Covered by `tests/unit/test_request_log_events_http.py`.

### Grafana errors by HTTP status ([#1685](https://github.com/naveenreddyalka/daari/issues/1685))

<!-- tracking:#1685 -->
**Status:** Done (2026-10-16). Overview dashboard adds "Errors by HTTP status"
(`sum by (status) (rate(daari_errors_total[5m]))`). Helm copy stays identical
to `deploy/grafana/daari-dashboard.json`. Covered by
`tests/unit/test_grafana_dashboard.py`.

### ChatGPT Desktop configure recipe ([#1686](https://github.com/naveenreddyalka/daari/issues/1686))

<!-- tracking:#1686 -->
**Status:** Done (2026-10-16). `daari configure chatgpt-desktop` and
`daari setup chatgpt-desktop` print the Ollama host (port 11435, no `/v1`),
the 11434 reminder, and `X-Daari-Client-Id: chatgpt-desktop`. App preferences
are not written. Docs: chatgpt-desktop.md. Covered by
`tests/unit/test_configure_cli.py`.

### Decisions bench cache-hit scenario ([#1634](https://github.com/naveenreddyalka/daari/issues/1634))

<!-- tracking:#1634 -->
**Status:** Done (2026-10-16). `docs/BENCHMARKS.md` documents DEC-01/SYS-01
and DEC-02 (identical `/v1/decisions` twice, cold vs warm). `bench_vs_litellm.py`
registers DEC-02. Covered by `tests/unit/test_bench_vs_litellm.py`.

### Per-member budget threshold webhooks ([#1633](https://github.com/naveenreddyalka/daari/issues/1633))

<!-- tracking:#1633 -->
**Status:** Done (2026-10-16). `alerts.member_budget_thresholds` (empty by
default) POSTs `scope=member` when a named user crosses a ratio of
`user_daily_usd_cap` on a team key. Redis dedupe fail-open matches team
alerts; signing reuses `X-Daari-Signature`. Docs: budgets-frontier, config.md.
Covered by `tests/unit/test_budget_alerts.py`.

### LiteLLM 1.106 decision-model guardrail watch ([#1598](https://github.com/naveenreddyalka/daari/issues/1598))

<!-- tracking:#1598 -->
**Status:** Done (2026-10-16). `compare-litellm.md` watches LiteLLM 1.106's
decision-model guardrail and states daari does not ship one yet (heuristic
guardrails + `/v1/decisions`). Comparison floor stays 1.104.0 GA. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Retired-model 410 on remaining doors ([#1701](https://github.com/naveenreddyalka/daari/issues/1701))

<!-- tracking:#1701 -->
**Status:** Done (2026-10-16). Images (generate/edit/variation), speech,
transcriptions, moderations, rerank, and MCP tools/call provider paths return
410 `model_retired` with `models.retired_denied` and `kind="retired"`. Batch
items fail at validation (410) before admission. Chat 410s before RPM or
in-flight slots. Covered by `tests/unit/test_lifecycle_modality_doors.py` and
`tests/integration/test_gateway_flow.py`.

### Anthropic Opus fast mode ([#1702](https://github.com/naveenreddyalka/daari/issues/1702))

<!-- tracking:#1702 -->
**Status:** Done (2026-10-16). `speed: "fast"` is forwarded on Anthropic
egress for claude-opus-5-5, and for opus-5 / opus-4.8 only with the
`fast-mode-2026-02-01` beta; other models are cleared with a daari_meta
warning. Spend, cost headers, and stream usage bill 2× from provider
`usage.speed`, and the spend row stores `usage_speed`. Covered by
`tests/unit/test_anthropic_fast_mode.py`.

### Ollama cloud model spend ([#1707](https://github.com/naveenreddyalka/daari/issues/1707))

<!-- tracking:#1707 -->
**Status:** Done (2026-10-16). Model ids ending in `:cloud` are metered from
`pricing.models` on chat, the Ollama facade, cost headers, and budget/report
spend. Unpriced cloud ids warn from `daari doctor` and `daari_meta.warning`
and use the flat fallback instead of $0. Other L3–L5 models stay $0. Covered
by `tests/unit/test_ollama_cloud_pricing.py`.

### Scoped admin reads ([#1703](https://github.com/naveenreddyalka/daari/issues/1703))

<!-- tracking:#1703 -->
**Status:** Done (2026-10-16). Team-scoped analysts get 404 on another team's
trace detail. Scoped report totals and frontier spend come from that team's
client rows; request quotas and `team_model_spend` stay on that team;
`model_group_spend` is omitted because it is org-wide. Scoped stats zero
fleet `tiers` / `errors` / `total_requests`. Admin reads without `team_id`
stay fleet-wide. Covered by `tests/unit/test_team_scoped_admin_reads.py`.

### Key-prefix lockout unlock ([#1704](https://github.com/naveenreddyalka/daari/issues/1704))

<!-- tracking:#1704 -->
**Status:** Done (2026-10-16). Admin `POST /v1/daari/keys/unlock` and
`daari keys unlock-prefix` clear in-process and Redis lockout state and write
`auth.key_unlocked`. Doctor tips when lockout is disabled and lists Redis
locked prefixes. A configured budget (or key-expiry) webhook receives one
signed `key_locked` event per prefix. Docs: auth-and-keys.md, doctor-health.md.
Covered by `tests/unit/test_key_lockout.py`.

### Consistent backup as the deployed default ([#1705](https://github.com/naveenreddyalka/daari/issues/1705))

<!-- tracking:#1705 -->
**Status:** Done (2026-10-16). Helm `backup.consistent` (null) passes
`--consistent` on the CronJob when `postgres.enabled`. Doctor mentions
`--consistent` and warns when a Postgres-backed config's newest archive lacks
the marker. Restore prints a warning for a non-consistent archive on a
Postgres fleet. Docs: backup-restore.md restore drill coherence step.
Covered by `tests/unit/test_backup_restore.py` and `tests/unit/test_helm_chart.py`.

### Doctor --strict cleartext data plane ([#1708](https://github.com/naveenreddyalka/daari/issues/1708))

<!-- tracking:#1708 -->
**Status:** Done (2026-10-16). `daari doctor --strict` makes remote Postgres
without strong `sslmode`, remote `redis://`, and remote `http://` webhooks /
OTLP / MCP URLs required failures (exit 1). Soft mode stays optional
warnings. Docs: doctor-health.md. Covered by
`tests/unit/test_doctor_data_plane_tls.py`.

### Codex CLI configure recipe ([#1709](https://github.com/naveenreddyalka/daari/issues/1709))

<!-- tracking:#1709 -->
**Status:** Done (2026-10-17). `daari configure codex` and `daari setup codex`
print the OpenAI-compatible base URL (`/v1`), the `ollama launch codex` host
(no `/v1`), `X-Daari-Client-Id: codex`, and a curl against `/v1/models`.
Codex config files are not written. Docs: codex.md. Covered by
`tests/unit/test_configure_cli.py`.

### Gzip JSON responses over 16 KiB ([#1710](https://github.com/naveenreddyalka/daari/issues/1710))

<!-- tracking:#1710 -->
**Status:** Done (2026-10-17). Buffered `application/json` larger than 16 KiB
is gzip-compressed off the event loop when the client sends
`Accept-Encoding: gzip` (`Content-Encoding` and `Vary: Accept-Encoding`).
SSE and bodies at or under 16 KiB stay plain. Covered by
`tests/unit/test_gzip_json.py`.

### Admin events audit and team filters ([#1711](https://github.com/naveenreddyalka/daari/issues/1711))

<!-- tracking:#1711 -->
**Status:** Done (2026-10-17). `GET /v1/daari/events` writes `admin.events.list`
(actor, role, limit, team scope, returned count; no event bodies).
`GET /v1/daari/keys`, `/teams`, and `/audit` accept optional `team_id`;
a pinned caller requesting another team receives 403. Unscoped admins
still see the full inventory when the filter is omitted. Docs: http-api.md.
Covered by `tests/unit/test_admin_team_filter.py`.

### Docs: LiteLLM 1.105.0 GA in compare-litellm ([#1640](https://github.com/naveenreddyalka/daari/issues/1640))

<!-- tracking:#1640 -->
**Status:** Done (2026-10-17). compare-litellm treats LiteLLM 1.105.0 as GA
(Decisions routes, `litellm.agent()`, Lens) and contrasts that cloud agent
plane with on-box `multi_agent` ledger attribution. 1.106 stays a prerelease
watch. Covered by `tests/unit/test_compare_litellm_1104.py`.

### OpenCode print-only configure recipe ([#1724](https://github.com/naveenreddyalka/daari/issues/1724))

<!-- tracking:#1724 -->
**Status:** Done (2026-10-17). `daari configure opencode` and `daari setup opencode`
print an OpenCode v2 `providers` snippet (`settings.baseURL` ending in `/v1`,
package `@opencode/ai/providers/openai-compatible`, `{env:DAARI_API_KEY}`) plus
the older `provider.daari.options.baseURL` key and `X-Daari-Client-Id: opencode`.
Config files are not written. Docs: opencode.md. Covered by
`tests/unit/test_configure_cli.py`.

### MCP list resultType on protocol 2026-07-28 ([#1730](https://github.com/naveenreddyalka/daari/issues/1730))

<!-- tracking:#1730 -->
**Status:** Done (2026-10-17). When the negotiated protocol is `2026-07-28`
or newer, `tools/list`, `resources/list`, and `prompts/list` include
`resultType: complete` plus `_meta.ttlMs` and `_meta.cacheScope` (`private`
when a tool or server policy filters the catalog). Older protocols keep the
previous payload shape. Covered by `tests/unit/test_mcp_server.py`.

### Ollama :cloud ids count as remote egress ([#1736](https://github.com/naveenreddyalka/daari/issues/1736))

<!-- tracking:#1736 -->
**Status:** Done (2026-10-17). `no_frontier`, a local `tier_cap`, and
`region_pin` skip Ollama `:cloud` hosts. A cloud-only stack fails with
403 `frontier_not_allowed` (or 400 `region_unavailable` for a pin).
`frontier.scrub_pii` scrubs before a permitted `:cloud` hop. Docs:
auth-and-keys.md. Covered by `tests/unit/test_ollama_cloud_egress.py`.

### Doctor skips ollama pull for :cloud models ([#1731](https://github.com/naveenreddyalka/daari/issues/1731))

<!-- tracking:#1731 -->
**Status:** Done (2026-10-17). L3/L4/L5, the embedding model, and
decisions-catalog ids ending in `:cloud` stay successful without a local
`/api/tags` hit. The detail says the id runs through Ollama cloud
(ollama.com), not a local blob. A missing non-cloud model still suggests
`ollama pull`. Docs: doctor-health.md. Covered by
`tests/unit/test_doctor_ollama_cloud.py`.

### Ready schema_ok when a local store lags the binary ([#1727](https://github.com/naveenreddyalka/daari/issues/1727))

<!-- tracking:#1727 -->
**Status:** Done (2026-10-17). `GET /ready` includes boolean `schema_ok`.
A configured local SQLite file whose `PRAGMA user_version` is behind
`STORE_SCHEMA_VERSIONS` sets `schema_ok` false and returns HTTP 503
`not_ready`. Missing files stay ok. `user_version` 0 matches expected
version 1. `daari doctor` check `schema_ok` reports the same mismatch.
Docs: doctor-health.md. Covered by `tests/unit/test_ready_schema_ok.py`.

### Floor and nitro catalog cards ([#1733](https://github.com/naveenreddyalka/daari/issues/1733))

<!-- tracking:#1733 -->
**Status:** Done (2026-10-17). `GET /v1/models` includes `daari:floor` and
`daari:nitro`, plus `<l3>:floor` and `<nitro-target>:nitro`. Each card copies
capabilities, context length, lifecycle, and `server_tools` from the target
tier (floor = L3, nitro = L5 else L4 else L3) and keeps the alias id.
Unknown ids stay stubs. Covered by `tests/unit/test_floor_nitro_model_cards.py`.

### Per-model budget rows include reset_at ([#1732](https://github.com/naveenreddyalka/daari/issues/1732))

<!-- tracking:#1732 -->
**Status:** Done (2026-10-17). `team_model_spend` rows include `reset_at`
from `WindowStatus.reset_at` (ISO-8601 UTC). Lifetime windows keep an empty
reset, the same as `reset_at("lifetime")`. Existing spend fields and team
scoping are unchanged. Covered by `tests/unit/test_model_max_budget.py`.

### Doctor warns when Ollama is older than the q2_0 floor ([#1734](https://github.com/naveenreddyalka/daari/issues/1734))

<!-- tracking:#1734 -->
**Status:** Done (2026-10-17). When `GET /api/version` is below 0.40.6,
optional check `ollama_q2_0` names the running version and says `q2_0` GGUF
tensors need Ollama 0.40.6 or newer. 0.40.6+ and a missing or unparseable
version stay quiet. Tag checks are unchanged. Docs: doctor-health.md.
Covered by `tests/unit/test_doctor_ollama_q2_floor.py`.

### Streamed Anthropic fast mode bills from usage.speed ([#1737](https://github.com/naveenreddyalka/daari/issues/1737))

<!-- tracking:#1737 -->
**Status:** Done (2026-10-17). The Anthropic frontier stream relay reads
`usage.speed` from `message_start`, falling back to `message_delta`. Fast
streams bill at 2× in the usage-chunk `cost`, `x-daari-response-cost` on the
stream, and the spend ledger `usage_speed` column. A missing speed stays on
the standard rate. Covered by `tests/unit/test_anthropic_fast_mode.py`.

### Events and lockout inventory in CLI and web-ui ([#1738](https://github.com/naveenreddyalka/daari/issues/1738))

<!-- tracking:#1738 -->
**Status:** Done (2026-10-18). `daari events list` reads the postgres request
log with `--team`, `--kind`, `--limit`, and `--cursor`. `GET /v1/daari/lockouts`
lists locked prefixes with `expires_in_seconds` and writes `admin.lockouts.list`.
`daari keys lockouts` prints that inventory. The web-ui Events panel honors
team filter and cursor pagination, and locked prefixes sit next to keys with
unlock wired to `POST /v1/daari/keys/unlock`. Docs: http-api.md. Covered by
`tests/unit/test_events_lockouts_admin.py` and
`packages/web-ui/test/dashboard.test.js`.

### Retry Anthropic 529 and degrade fast mode ([#1739](https://github.com/naveenreddyalka/daari/issues/1739))

<!-- tracking:#1739 -->
**Status:** Done (2026-10-18). 529 is retryable with the same backoff and
`Retry-After` path as 429. A fast-mode 429/529 is retried once at
`speed: standard`; the reply's `usage_speed` is kept and `daari_meta.warning`
notes `fast_degraded_to_standard`. 429 and 529 do not open the frontier
circuit. Covered by `tests/unit/test_upstream_retry.py`,
`tests/unit/test_anthropic_fast_mode.py`, and `tests/unit/test_frontier_pool.py`.

### Opus fast-mode capability on catalog cards ([#1740](https://github.com/naveenreddyalka/daari/issues/1740))

<!-- tracking:#1740 -->
**Status:** Done (2026-10-18). Anthropic model cards include
`capabilities.speed.fast` (`supported`, `beta_header`, and 2× `input_per_1m`
/ `output_per_1m`) for Opus 5.5 (GA, no beta header), Opus 5, and Opus 4.8
(beta header required). Other ids omit `speed`. OpenAI `/v1/models` cards and
retrieve stubs carry the same `speed` extras. Covered by
`tests/unit/test_fast_mode_capability.py`.

### Gemini CLI configure does not point the native API at daari ([#1725](https://github.com/naveenreddyalka/daari/issues/1725))

<!-- tracking:#1725 -->
**Status:** Done (2026-10-18). `daari configure gemini-cli` and
`daari setup gemini-cli` exit 0, write no config files, and say the native
Gemini API is not a daari surface. They name `codex` and `opencode` as the
OpenAI-compatible path. Docs: gemini-cli.md. Covered by
`tests/unit/test_configure_cli.py`.

### GET /ready status values ([#1726](https://github.com/naveenreddyalka/daari/issues/1726))

<!-- tracking:#1726 -->
**Status:** Done (2026-10-18). `docs/developer/guides/operations/ready.md`
lists `ready` 200, `degraded` 200, `not_ready` 503, and `shutting_down` 503,
names checks `cache`, `model_backend`, `redis`, and `postgres`, and states
`/health` is liveness. Linked from the operations nav. Covered by
`tests/unit/test_ready_status_docs.py`.

### Adaptive thinking drops legacy keys ([#1757](https://github.com/naveenreddyalka/daari/issues/1757))

<!-- tracking:#1757 -->
**Status:** Done (2026-10-18). Outbound `thinking` objects with `type: adaptive`
keep only `type`. Dropped key names land on the param-compat dropped-params
and warning path. `type: enabled` still carries `budget_tokens`. Assistant
message thinking blocks are unchanged. Covered by
`tests/unit/test_frontier_param_compat.py`.

### Anthropic fast-mode rate-limit headers ([#1756](https://github.com/naveenreddyalka/daari/issues/1756))

<!-- tracking:#1756 -->
**Status:** Done (2026-10-18). Non-streaming `POST /v1/messages` and the
streaming fallback copy the six `anthropic-fast-*-tokens-*` headers from an
Anthropic L6 response. Unrelated upstream headers are not copied. Missing
headers stay absent. Covered by `tests/unit/test_anthropic_fast_rate_headers.py`.

### MCP tools/call resultType for protocol 2026-07-28 ([#1755](https://github.com/naveenreddyalka/daari/issues/1755))

<!-- tracking:#1755 -->
**Status:** Done (2026-10-18). Modern `tools/call` JSON-RPC results include
`resultType: "complete"` on success and `isError` tool results when the
per-request protocol is `2026-07-28` or newer. The default `2025-03-26`
protocol omits the field. Call results do not advertise `ttlMs` or
`cacheScope`. Covered by `tests/unit/test_mcp_server.py`.

### Fast-mode rate-limit header docs ([#1764](https://github.com/naveenreddyalka/daari/issues/1764))

<!-- tracking:#1764 -->
**Status:** Done (2026-10-18). `docs/developer/guides/operations/fast-mode-headers.md`
names the six `anthropic-fast-*-tokens-*` headers and states they are copied
only from an Anthropic L6 Messages response. Omitted headers stay absent.
Other upstream headers are not copied. Covered by
`tests/unit/test_fast_mode_header_docs.py`.

### LiteLLM 1.106.0 GA comparison floor ([#1758](https://github.com/naveenreddyalka/daari/issues/1758))

<!-- tracking:#1758 -->
**Status:** Done (2026-10-18). `compare-litellm.md` treats LiteLLM 1.106.0
(18 Oct 2026) as GA and keeps the decision-model guardrail as not shipped.
1.107.0-rc.1 is the prerelease watch. The stable floor is 1.106.0 GA.
Covered by `tests/unit/test_compare_litellm_1104.py`.

### Trailing empty user turns on Messages (#1768)

<!-- tracking:#1768 -->
**Status:** Done (2026-10-18). `POST /v1/messages` accepts a trailing user
message whose content is `null`, `""`, or `[]` and keeps that turn last on
the internal request and the outbound Anthropic `messages` list. A non-trailing
empty user turn is still dropped. Covered by
`tests/unit/test_anthropic_trailing_empty_user.py`.

### Chat completions copy fast-mode rate-limit headers ([#1766](https://github.com/naveenreddyalka/daari/issues/1766))

<!-- tracking:#1766 -->
**Status:** Done (2026-10-18). Non-streaming `POST /v1/chat/completions` and
the streaming response copy present `anthropic-fast-*-tokens-*` headers when
Anthropic L6 captured them before the first body chunk. Unrelated upstream
headers are dropped. An OpenAI-provider L6 response does not gain them.
Covered by `tests/unit/test_chat_fast_rate_headers.py`.

### count_tokens includes image and document blocks ([#1769](https://github.com/naveenreddyalka/daari/issues/1769))

<!-- tracking:#1769 -->
**Status:** Done (2026-10-18). `POST /v1/messages/count_tokens` adds one local
token per Anthropic `image` / `document` block and per OpenAI `image_url`
block. Text-only bodies stay on `estimate_tokens` of system, message text, and
tools JSON. The handler still returns `input_tokens` and does not call L6.
Covered by `tests/unit/test_count_tokens_media.py`.

### Frontier web-search call fee ([#1770](https://github.com/naveenreddyalka/daari/issues/1770))

<!-- tracking:#1770 -->
**Status:** Done (2026-10-18). Each Responses `web_search_call` with action
`search` (or a missing action) and each Anthropic
`usage.server_tool_use.web_search_requests` adds $0.01 on top of token cost.
When both shapes are present the larger count is billed once. `open_page` and
`find_in_page` are not searches. Covered by `tests/unit/test_web_search_cost.py`.

### Frontier HTTP failures record provider request ids ([#1771](https://github.com/naveenreddyalka/daari/issues/1771))

<!-- tracking:#1771 -->
**Status:** Done (2026-10-18). A non-2xx frontier response (stream or
non-stream) logs `frontier_http_error` with `provider_request_id` from the
first present header among `request-id`, `x-request-id`, and
`anthropic-request-id`. The field is omitted when none of those headers are
present. `upstream_retry` steps copy the same id. Success responses are
unchanged. Covered by `tests/unit/test_frontier_provider_request_id.py`.

### Speed ignored when L6 is not Anthropic ([#1772](https://github.com/naveenreddyalka/daari/issues/1772))

<!-- tracking:#1772 -->
**Status:** Done (2026-10-18). A request that sets `speed` while the serving
L6 slot is not Anthropic sets `daari_meta.warning` to `speed_ignored` and
logs `speed_ignored` with the requested speed and provider id. An existing
budget, quota, or rate-limit warning is kept, and the event still fires.
Anthropic slots still forward `speed` and do not set `speed_ignored`.
Covered by `tests/unit/test_speed_ignored_non_anthropic.py`.

### Streamed fast mode degrades on 429/529 ([#1774](https://github.com/naveenreddyalka/daari/issues/1774))

<!-- tracking:#1774 -->
**Status:** Done (2026-10-18). A streamed Anthropic Messages call with
`speed: fast` that receives 429 or 529 before any SSE body is consumed is
retried once at `speed: standard`. The stream carries
`fast_degraded_to_standard` on `daari_meta` and `x-daari-warning`, and the
existing soft-warning metric records that note. Billing follows the
provider-reported `usage.speed`. A fast success is not retried. Covered by
`tests/unit/test_anthropic_fast_mode.py`.

### Session pins break on cloud-fenced tiers ([#1775](https://github.com/naveenreddyalka/daari/issues/1775))

<!-- tracking:#1775 -->
**Status:** Done (2026-10-19). `_session_pin_tier` drops a continuation pin
when the request is fenced (`no_frontier`, tier cap, or `region_pin`) and the
pinned tier has no non-cloud host. The override logs `session_pin_override`
with reason `cloud_fenced`, normal tier choice runs, and the session re-pins
to the tier that served the reply. Covered by
`tests/unit/test_session_affinity.py`.

### Catalog marks Ollama :cloud ids as remote ([#1776](https://github.com/naveenreddyalka/daari/issues/1776))

<!-- tracking:#1776 -->
**Status:** Done (2026-10-19). OpenAI and Anthropic `GET /v1/models` cards for
`:cloud` ids set `hosted_on` to `ollama-cloud`. Ollama `/api/tags` and
`/api/show` set `details.family` to `ollama-cloud` and add capability `remote`.
Local ids keep family `daari` and omit both markers. Covered by
`tests/unit/test_cloud_catalog_marker.py`.

### OpenAPI MCP proxy stamps resultType ([#1777](https://github.com/naveenreddyalka/daari/issues/1777))

<!-- tracking:#1777 -->
**Status:** Done (2026-10-19). `POST /mcp/proxy` `tools/call` reuses
`_stamp_call_result_type`, so protocol `2026-07-28` results include
`resultType: complete` on success and on upstream `isError` responses. Older
protocol versions stay unstamped. Covered by
`tests/unit/test_mcp_openapi_proxy.py`.

### Configurable systemone upstream ([#1778](https://github.com/naveenreddyalka/daari/issues/1778))

<!-- tracking:#1778 -->
**Status:** Done (2026-10-19). `systemone.base_url` (empty by default) overrides
`ollama.base_url` for `POST /v1/systemone`, the local `/v1/decisions` path,
decision-guardrail predicates, and the difficulty hop. Empty both bases keep
the existing Ollama 503. Doctor's decisions tip names `ollama default` or the
explicit base URL. The field is on the config-editor ownership/PATCH subset.
Covered by `tests/unit/test_systemone_upstream.py`.

### MCP task results stamp resultType ([#1765](https://github.com/naveenreddyalka/daari/issues/1765))

<!-- tracking:#1765 -->
**Status:** Done (2026-10-19). `tasks/get`, `tasks/update`, and `tasks/cancel`
include `resultType: complete` when the per-request protocol (else the
`tools/list` default) is `>= 2026-07-28`. Older protocols omit the field.
Existing task fields stay. Covered by `tests/unit/test_mcp_tasks.py`.

### Doctor names the resolved systemone root for the classifier ([#1793](https://github.com/naveenreddyalka/daari/issues/1793))

<!-- tracking:#1793 -->
**Status:** Done (2026-10-19). When `systemone.base_url` is set, the
`decision_classifier` tip names that root instead of Ollama, and
`decision_classifier_model` probes `GET {base}/v1/models`. A miss does not
suggest `ollama pull`. An empty base keeps the Ollama tag check. Covered by
`tests/unit/test_doctor_decision_classifier.py` and
`tests/unit/test_doctor_decision_classifier_model.py`.

### Doctor probes the configured systemone catalog ([#1792](https://github.com/naveenreddyalka/daari/issues/1792))

<!-- tracking:#1792 -->
**Status:** Done (2026-10-19). When `systemone.base_url` is set,
`decisions_local_models` reads `GET {base}/v1/models` and matches catalog ids.
A miss names that root and does not suggest `ollama pull`. An empty base still
reads Ollama `/api/tags`. Unreachable upstreams stay quiet. Covered by
`tests/unit/test_decisions_local_catalog.py`.

### L0 cache fingerprint includes Anthropic speed ([#1798](https://github.com/naveenreddyalka/daari/issues/1798))

<!-- tracking:#1798 -->
**Status:** Done (2026-10-19). `SamplingParams.honored_fields()` includes
`speed` when set, so fast and standard Anthropic Messages bodies no longer
share an L0 entry. An omitted `speed` stays out of the fingerprint. Covered by
`tests/unit/test_sampling_params.py`.

### L1 semantic context key includes Anthropic speed ([#1804](https://github.com/naveenreddyalka/daari/issues/1804))

<!-- tracking:#1804 -->
**Status:** Done (2026-10-19). `semantic_context_key` appends `speed:` only when
`sampling.speed` is set, and `l1_flight_key` inherits that segment. Fast and
standard prompts no longer share an L1 hit. An unset speed keeps the previous
context key. Covered by `tests/unit/test_semantic_cache.py`.

### Systemone meta names the resolved upstream ([#1794](https://github.com/naveenreddyalka/daari/issues/1794))

<!-- tracking:#1794 -->
**Status:** Done (2026-10-19). An empty `systemone.base_url` keeps
`daari_meta.executor` and `provider_id` as `ollama`. A configured base labels
both `openai-compat`, and `systemone_ok` records the same `upstream`. A
non-JSON or non-object body from that host returns 502 naming the host and
not Ollama. Covered by `tests/unit/test_systemone_upstream.py`.

### Systemone HTTP failures record upstream request ids ([#1795](https://github.com/naveenreddyalka/daari/issues/1795))

<!-- tracking:#1795 -->
**Status:** Done (2026-10-20). `systemone_upstream_http` includes
`upstream_request_id` from `request-id` / `x-request-id` /
`anthropic-request-id` (same precedence as frontier) when present; omits the
key when absent. Client status and body stay unchanged. Covered by
`tests/unit/test_systemone_upstream.py`.

### Helm systemone.baseUrl and NetworkPolicy egress ([#1799](https://github.com/naveenreddyalka/daari/issues/1799))

<!-- tracking:#1799 -->
**Status:** Done (2026-10-20). Chart `systemone.enabled` / `systemone.baseUrl`
mount `DAARI_SYSTEMONE__ENABLED` (when false) and `DAARI_SYSTEMONE__BASE_URL`.
NetworkPolicy `$wantLocal` includes `systemone.baseUrl`. Documented in
capacity-helm. Covered by `tests/unit/test_helm_chart.py`,
`tests/unit/test_capacity_helm_docs.py`.

### Systemone optional upstream api_key Bearer ([#1800](https://github.com/naveenreddyalka/daari/issues/1800))

<!-- tracking:#1800 -->
**Status:** Done (2026-10-20). `systemone.api_key` (empty by default,
`secret://` resolvable) sends `Authorization: Bearer` on the facade,
local `/v1/decisions`, decision-guardrail predicates, the difficulty hop,
and doctor catalog probes when set; omitted otherwise. Not exposed on
config-editor reads; resolved values are registered with `redact_secrets`.
Covered by `tests/unit/test_systemone_upstream.py` and
`tests/unit/test_decision_classifier.py`.

### Systemone upstream circuit breaker + classifier pool ([#1801](https://github.com/naveenreddyalka/daari/issues/1801))

<!-- tracking:#1801 -->
**Status:** Done (2026-10-20). Per-base circuit breaker on `_post_systemone`:
when open the facade/decisions return 503 + `Retry-After`, the classifier
falls back to heuristics, and guardrail predicates raise into their
`on_error` path — no upstream attempt. `classify_via_systemone` reuses the
shared pooled client and retry policy. Prometheus
`daari_systemone_breaker_total{event=…}`. Covered by
`tests/unit/test_systemone_upstream.py` and
`tests/unit/test_decision_classifier.py`.

### Spend export model / usage-speed filters + Grafana panels ([#1802](https://github.com/naveenreddyalka/daari/issues/1802))

<!-- tracking:#1802 -->
**Status:** Done (2026-10-20). `daari spend export --model` (SQL LIKE) and
`--usage-speed fast|standard` compose with key/team/user/tier/time filters.
Grafana overview adds cloud-vs-local spend share
(`daari_frontier_spend_usd` + L6/local request rates) and fast-mode request
rate (`daari_soft_warnings_total{kind="fast_degraded_to_standard"}`). Covered
by `tests/unit/test_spend_export.py` and `tests/unit/test_grafana_dashboard.py`.

### Scrape schema_ok + web console banner ([#1805](https://github.com/naveenreddyalka/daari/issues/1805))

<!-- tracking:#1805 -->
**Status:** Done (2026-10-20). `/metrics` exposes `daari_schema_ok` (1/0) from
`local_sqlite_schema_status` when Prometheus is enabled. The web console shows
a text-only banner when `/ready` reports `schema_ok: false`. Covered by
`tests/unit/test_prometheus.py` and `packages/web-ui/test/dashboard.test.js`.

### Web-ui events key/kind filters + payload column ([#1806](https://github.com/naveenreddyalka/daari/issues/1806))

<!-- tracking:#1806 -->
**Status:** Done (2026-10-20). Events panel sends non-empty `key_id` / `kind`
(resetting the cursor) and renders a text payload cell (`JSON.stringify`, no
HTML injection). Covered by `packages/web-ui/test/dashboard.test.js`.

### Helm systemone.apiKeySecret ([#1820](https://github.com/naveenreddyalka/daari/issues/1820))

<!-- tracking:#1820 -->
**Status:** Done (2026-10-20). Chart `systemone.apiKeySecret` mounts
`DAARI_SYSTEMONE__API_KEY` via `secretKeyRef` (same shape as frontier). Covered
by `tests/unit/test_helm_chart.py` and `tests/unit/test_capacity_helm_docs.py`.

### Budget alert reset_at + model-cap crossings ([#1807](https://github.com/naveenreddyalka/daari/issues/1807))

<!-- tracking:#1807 -->
**Status:** Done (2026-10-20). Webhook payloads include ISO `reset_at` alongside
`reset_epoch`; `model_max_budget` threshold crossings fire with `scope: model`
and `model_pattern` (dedupe per pattern). Covered by
`tests/unit/test_budget_alerts.py`.

### Gateway flow pins systemone.base_url ([#1808](https://github.com/naveenreddyalka/daari/issues/1808))

<!-- tracking:#1808 -->
**Status:** Done (2026-10-20). Mocked gateway flow asserts `POST /v1/systemone`
hits `{systemone.base_url}/v1/systemone` when that root differs from
`ollama.base_url`. Covered by `tests/integration/test_gateway_flow.py`.

### HTTP spend export with model / usage-speed filters ([#1821](https://github.com/naveenreddyalka/daari/issues/1821))

<!-- tracking:#1821 -->
**Status:** Done (2026-10-20). `GET /v1/daari/spend/export` is analyst-gated with
CLI-parity filters (`model` LIKE, `usage_speed`, key/team/user/tier, since/until),
JSON + optional CSV, audit row, and admin pagination. Covered by
`tests/unit/test_spend_export.py` and `tests/unit/test_chargeback_docs.py`.

### Systemone breaker state on stats / doctor / metrics / console ([#1822](https://github.com/naveenreddyalka/daari/issues/1822))

<!-- tracking:#1822 -->
**Status:** Done (2026-10-20). Per-upstream systemone breaker state (open/closed +
rejects) on metrics snapshot, `/v1/daari/stats`, `daari_systemone_breaker_state`
gauge, doctor tip (no network), and web-ui next to pool `open_circuit`. Covered by
`tests/unit/test_systemone_upstream.py` and `packages/web-ui/test/dashboard.test.js`.

### Grafana + alert-pack for schema_ok and systemone breaker ([#1823](https://github.com/naveenreddyalka/daari/issues/1823))

<!-- tracking:#1823 -->
**Status:** Done (2026-10-21). Overview dashboard gains a `daari_schema_ok` stat
panel and a systemone breaker events timeseries; PrometheusRule adds
`DaariSchemaLagged` and `DaariSystemoneBreakerSpike`. Covered by
`tests/unit/test_grafana_dashboard.py` and `tests/unit/test_helm_chart.py`.

### Events since/until windows across store, API, console, CLI ([#1824](https://github.com/naveenreddyalka/daari/issues/1824))

<!-- tracking:#1824 -->
**Status:** Done (2026-10-21). `query_events` / `GET /v1/daari/events` /
`daari events list` / web-ui events view accept `since`/`until` (audit
`parse_since` at the edges); CLI also gains `--key`. Covered by
`tests/unit/test_request_log_events_http.py`,
`tests/unit/test_events_lockouts_admin.py`, and
`packages/web-ui/test/dashboard.test.js`.

### Cache invalidate by Anthropic speed selector ([#1826](https://github.com/naveenreddyalka/daari/issues/1826))

<!-- tracking:#1826 -->
**Status:** Done (2026-10-21). `ExactCache` / `RedisExactCache` / `SemanticCache`
`invalidate` accept optional `speed`; L0 persists a `speed:` segment on put; admin
`POST /v1/daari/cache/invalidate` and `daari cache invalidate --speed` forward it;
metrics/audit `scope` is `speed` when that filter is primary. Covered by
`tests/unit/test_cache_invalidate.py` and `tests/unit/test_cache_invalidate_metrics.py`.

### Promote shipped clients into configure first-wave ([#1827](https://github.com/naveenreddyalka/daari/issues/1827))

<!-- tracking:#1827 -->
**Status:** Done (2026-10-21). `CONFIGURE_CLIENTS` lists every registry recipe
(cursor + claude-code first); help / unknown-client messages and verification
hints cover Cursor Bearer and ChatGPT Desktop `X-Daari-Client-Id`. Covered by
`tests/unit/test_configure_cli.py`.

### Anthropic thinking.types.between_tools catalog + local degrade ([#1828](https://github.com/naveenreddyalka/daari/issues/1828))

<!-- tracking:#1828 -->
**Status:** Done (2026-10-21). Anthropic `/v1/models` cards include
`capabilities.thinking.types.between_tools.supported` (true only for Claude
Sonnet 5.5). Local tiers map `between_tools` to no think and signal
`thinking.between_tools` in `dropped_params`; L6 forwards the thinking dict
unchanged. Covered by `tests/unit/test_anthropic_gateway.py` and
`tests/unit/test_anthropic_thinking_parity.py`.

### Systemone breaker truth for operators ([#1842](https://github.com/naveenreddyalka/daari/issues/1842))

<!-- tracking:#1842 -->
**Status:** Done (2026-10-21). `daari doctor` reads live daemon
`/v1/daari/stats` breaker state (in-process fallback); `GET /ready` exposes
`systemone_breaker` (degraded by default, `breaker_fails_ready` for 503);
admin `POST /v1/daari/systemone/breaker/reset` closes circuits with audit.
Covered by `tests/unit/test_systemone_upstream.py`.

### LiteLLM 1.107.0 compromise advisory; GA floor 1.106.2 ([#1848](https://github.com/naveenreddyalka/daari/issues/1848))

<!-- tracking:#1848 -->
**Status:** Done (2026-10-21). `compare-litellm.md` pins the stable floor at
**1.106.2 GA** and rewrites the 1.107 section as a do-not-install supply-chain
advisory (Aikido link; daari does not depend on LiteLLM). Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Anthropic API 2026-10-21: no default temperature; strip sampling ([#1849](https://github.com/naveenreddyalka/daari/issues/1849))

<!-- tracking:#1849 -->
**Status:** Done (2026-10-21). `AnthropicRequest.temperature` defaults to
`None` (no injected 0.7). Under `anthropic-version: 2026-10-21`, L6 Anthropic
payloads omit `temperature` / `top_p` / `top_k` with drops in
`daari_meta.dropped_params`. Claude Code guide documents the version change.
Covered by `tests/unit/test_anthropic_thinking_parity.py` and
`tests/integration/test_gateway_flow.py`.

### OpenAI prompt-cache write rates by TTL (30m / 12h) ([#1843](https://github.com/naveenreddyalka/daari/issues/1843))

<!-- tracking:#1843 -->
**Status:** Done (2026-10-21). GPT-5.6+ prices include `cache_write_30m_per_1m`
(1.25× input) and `cache_write_12h_per_1m` (2.5×). `request_cache_ttl` reads
`prompt_cache_options` / breakpoints; ledger and `daari_meta.cost_usd` bill
writes at the TTL rate. Covered by `tests/unit/test_openai_cache_ttl_pricing.py`.

### Forward anthropic-user-profile-id + end-user map ([#1844](https://github.com/naveenreddyalka/daari/issues/1844))

<!-- tracking:#1844 -->
**Status:** Done (2026-10-22). Client `anthropic-user-profile-id` is captured on
`/v1/messages` and OpenAI-shape chat; optional `anthropic.user_profiles` maps
user / key_id / team_id / client_id when the client omits the header (client
wins). Forwarded on the L6 Anthropic hop and audited via request log +
`daari_meta.anthropic_user_profile_id`. Covered by
`tests/unit/test_anthropic_user_profile.py`.

### Team-scope cache invalidate + offline CLI audit ([#1845](https://github.com/naveenreddyalka/daari/issues/1845))

<!-- tracking:#1845 -->
**Status:** Done (2026-10-22). Team-pinned SSO admins have invalidate rewritten
to their team (mismatch → 403); unpinned admins unchanged. Offline
`daari cache invalidate` writes `cache.invalidate` with `offline: true`.
Covered by `tests/unit/test_cache_invalidate.py`; org-cache guide documents
the scoping rule.

### Ollama /api/show 0.40.7 renderer/parser/template_source ([#1846](https://github.com/naveenreddyalka/daari/issues/1846))

<!-- tracking:#1846 -->
**Status:** Done (2026-10-22). Facade `POST /api/show` returns Ollama 0.40.7
fields `renderer`, `parser`, and `template_source` (stubs `""` / `""` /
`"model"`) for every virtual model; `/api/tags` unchanged. Covered by
`tests/unit/test_ollama_show_0407_fields.py`; IntelliJ and ChatGPT Desktop
facade recipes note the parity.

### Web console spend export download ([#1850](https://github.com/naveenreddyalka/daari/issues/1850))

<!-- tracking:#1850 -->
**Status:** Done (2026-10-22). Packaged web UI **Spend export** panel calls
`GET /v1/daari/spend/export` (since / csv|jsonl / model / usage_speed) with the
session API key and downloads a file; 403 shows an analyst-key message.
Covered by `packages/web-ui/test/dashboard.test.js`; chargeback guide points at
the control.

### soft_warning when local strips thinking.between_tools ([#1851](https://github.com/naveenreddyalka/daari/issues/1851))

<!-- tracking:#1851 -->
**Status:** Done (2026-10-22). Local-tier drops of `thinking.between_tools` call
`record_soft_warning("thinking_between_tools_stripped")` (stats + Prometheus);
L6 Anthropic forward does not. Covered by
`tests/unit/test_anthropic_thinking_parity.py`; metrics-prometheus guide lists
the kind.

### Prometheus counters for gzip JSON compression ([#1830](https://github.com/naveenreddyalka/daari/issues/1830))

<!-- tracking:#1830 -->
**Status:** Done (2026-10-22). `GzipJsonMiddleware` records
`daari_gzip_total{result,reason?}` plus uncompressed/compressed byte counters
on `/metrics`; skip reasons are `below_min` / `not_json` / `already_encoded` /
`streaming`. Covered by `tests/unit/test_gzip_json.py`; metrics-prometheus
guide lists the series.

### Optional Flint L4 coding model recipe ([#1852](https://github.com/naveenreddyalka/daari/issues/1852))

<!-- tracking:#1852 -->
**Status:** Done (2026-10-22). `daari setup models --flint` / wizard offers an
opt-in Flint L4 recipe (`models.l4=flint`, Ollama ≥ 0.40.8; Mac-first in rc0);
doctor tips when L4 is Flint on an older Ollama. Covered by
`tests/test_setup.py`; ollama backend guide notes the recipe.

### Streamed L6 cache-write + TTL billing ([#1865](https://github.com/naveenreddyalka/daari/issues/1865))

<!-- tracking:#1865 -->
**Status:** Done (2026-10-22). Frontier stream recall keeps `cache_write_tokens`
(and cached reads); OpenAI streams request `include_usage`; `stream_usage_cost`
applies request TTL (30m / 12h) so streamed cost matches non-stream. Spend /
usage ledger and cost headers get the write dims. Covered by
`tests/unit/test_openai_cache_ttl_pricing.py`.

### Anthropic user-profile enforcement sync ([#1866](https://github.com/naveenreddyalka/daari/issues/1866))

<!-- tracking:#1866 -->
**Status:** Done (2026-10-22). `daari anthropic enforcement-sync` / `enforcement-list`
poll Anthropic Admin API for `restricted`/`banned` profiles, persist status keyed
by profile id / mapped end user, emit `anthropic.enforcement_started|ended`
events, optional signed webhook, Prometheus
`daari_anthropic_enforced_profiles`, doctor tip, and
`GET /v1/daari/anthropic/enforcement`. Covered by
`tests/unit/test_anthropic_enforcement.py`.

### Degrade OpenAI service_tier on org/project restriction ([#1867](https://github.com/naveenreddyalka/daari/issues/1867))

<!-- tracking:#1867 -->
**Status:** Done (2026-10-23). When OpenAI returns a scoped `service_tier`
policy 400 (`error.param=service_tier`), L6 retries once without the tier on
stream and non-stream; stamps `service_tier_degraded` on `daari_meta` /
`x-daari-warning`, records soft_warning + Prometheus counter, and bills from
the response `service_tier` (never the requested restricted tier). Other 400s
passthrough. Covered by `tests/unit/test_service_tier_degrade.py`.

### Fleet-shared systemone breaker via Redis ([#1868](https://github.com/naveenreddyalka/daari/issues/1868))

<!-- tracking:#1868 -->
**Status:** Done (2026-10-23). When `cache.backend=redis`, systemone breaker
open/close + reject counts are shared across replicas (short TTL); process-local
dict remains the default; Redis errors fail open. Admin reset clears shared
state fleet-wide and audit notes `backend`. `/ready`, stats, and doctor read
the shared snapshot. Covered by `tests/unit/test_systemone_breaker_redis.py`.

### soft_warning when 2026-10-21 strips sampling params ([#1869](https://github.com/naveenreddyalka/daari/issues/1869))

<!-- tracking:#1869 -->
**Status:** Done (2026-10-23). L6 Anthropic stream/non-stream payload build
records `record_soft_warning("anthropic_sampling_stripped")` (stats +
Prometheus) when API version `2026-10-21` omits `temperature`/`top_p`/`top_k`,
and logs gateway event `anthropic_sampling_stripped` with the param list.
Legacy version / clean payloads do not increment. Covered by
`tests/unit/test_anthropic_thinking_parity.py`; metrics-prometheus guide lists
the kind.

### Web console spend-export team/until + breaker reset ([#1871](https://github.com/naveenreddyalka/daari/issues/1871))

<!-- tracking:#1871 -->
**Status:** Done (2026-10-23). Packaged web UI spend export adds optional team
and until inputs (query params on `/v1/daari/spend/export`); Local pool card
gains a Reset breaker control posting `/v1/daari/systemone/breaker/reset` with
admin 403 messaging. Covered by `packages/web-ui/test/dashboard.test.js`;
chargeback + doctor-health note the console controls.

### Grafana panels for gzip and cache-write TTL ([#1872](https://github.com/naveenreddyalka/daari/issues/1872))

<!-- tracking:#1872 -->
**Status:** Done (2026-10-23). Overview Grafana adds gzip outcome rate +
uncompressed/compressed byte panels and cache-write tokens by TTL
(`daari_cache_write_tokens_total{ttl}` for `30m`/`12h`/`1h`/`unset`). Covered by
`tests/unit/test_grafana_dashboard.py` and
`tests/unit/test_cache_write_ttl_metrics.py`; metrics-prometheus guide lists
the series + panels.

### vLLM local-tier security floor ≥0.32.0 ([#1873](https://github.com/naveenreddyalka/daari/issues/1873))

<!-- tracking:#1873 -->
**Status:** Done (2026-10-23). `vllm-local-tier.md` recommends vLLM **≥0.32.0**
with a short security rationale and link to the GitHub release; aligns with
`systemone.base_url` 0.32+ wording in the config reference. Covered by
`tests/unit/test_vllm_local_tier_docs.py`.

### Fleet-coordinate Responses background cancel ([#1874](https://github.com/naveenreddyalka/daari/issues/1874))

<!-- tracking:#1874 -->
**Status:** Done (2026-10-23). When `cache.backend=redis`, cancel/delete sets a
shared Redis flag so the owning pod's cooperative watcher stops the in-flight
background task; single-process stays local-only. Covered by
`tests/unit/test_responses_fleet_cancel.py` and docs contracts; ops note in
batches multi-replica + clients-and-gateways.

### Anthropic org enforcement webhook ingest ([#1875](https://github.com/naveenreddyalka/daari/issues/1875))

<!-- tracking:#1875 -->
**Status:** Done (2026-10-23). Opt-in `POST /v1/daari/webhooks/anthropic/org`
verifies Anthropic Standard Webhooks (`whsec_`) signatures, applies
`user_profile.enforcement_action_opened|resolved` against
`anthropic.user_profiles`, updates the enforcement cache, and emits gateway
events. Mis-signed → 401; disabled → 404. Covered by
`tests/unit/test_anthropic_org_webhooks.py` and
`docs/developer/guides/features/anthropic-enforcement-webhooks.md`.

### Bill served service_tier after degrade ([#1885](https://github.com/naveenreddyalka/daari/issues/1885))

<!-- tracking:#1885 -->
**Status:** Done (2026-10-24). After OpenAI `service_tier` degrade, spend ledger
and stream/non-stream cost headers bill the **served** tier (not the requested
priority/flex factor). Stream bill meta carries `last_stream_service_tier`.
Covered by `tests/unit/test_service_tier_degrade.py` and
`tests/integration/test_gateway_flow.py`.

### OpenAI Decisions GA parity ([#1886](https://github.com/naveenreddyalka/daari/issues/1886))

<!-- tracking:#1886 -->
**Status:** Done (2026-10-24). `POST /v1/decisions` accepts top-level / content-part
`input_json`, per-question instruction content arrays (incl. images), and a
400-question ceiling; local hops fold evidence into systemone; frontier forwards
GA shape; decisions billing honors $0.01/1M cached input. Covered by
`tests/unit/test_decisions.py` and `tests/unit/test_gpt_6_luna_decisions_pricing.py`.

### Built-in d3 decisions catalog + Flint Linux/Windows recipe ([#1887](https://github.com/naveenreddyalka/daari/issues/1887))

<!-- tracking:#1887 -->
**Status:** Done (2026-10-24). Built-in local decisions catalog adds Ollama 0.40.9
`d3` / `d3:2b` / `d3:4b` / `d3:9b` / `d3:27b`; Flint L4 recipe note drops Mac-first
and floors at 0.40.9 for Linux/Windows/macOS. Covered by
`tests/unit/test_decisions_local_catalog.py` and `tests/test_setup.py`.

### Stream /v1/audio/speech + Ollama Phonon tip ([#1888](https://github.com/naveenreddyalka/daari/issues/1888))

<!-- tracking:#1888 -->
**Status:** Done (2026-10-24). TTS relay streams chunked upstream audio
(StreamingResponse) while Content-Length backends stay buffered; doctor tips
`tts.base_url: {ollama.base_url}/v1` when Ollama ≥0.40.9 and TTS is empty (no
auto-wire). Docs/settings mention Phonon. Covered by
`tests/unit/test_speech.py`, `tests/unit/test_doctor_tts.py`,
`tests/unit/test_tts_docs.py`.

### Dashboard + alerts for tier degrade / sampling strip / enforced profiles ([#1889](https://github.com/naveenreddyalka/daari/issues/1889))

<!-- tracking:#1889 -->
**Status:** Done (2026-10-24). Grafana panels for `service_tier_degraded`,
`anthropic_sampling_stripped`, and `daari_anthropic_enforced_profiles`; Helm
PrometheusRule warnings/critical for the same series. Covered by
`tests/unit/test_grafana_dashboard.py` and `tests/unit/test_helm_chart.py`.

### Anthropic 2026-10-21 document + citations strip ([#1891](https://github.com/naveenreddyalka/daari/issues/1891))

<!-- tracking:#1891 -->
**Status:** Done (2026-10-24). Version-keyed sanitizer omits top-level assistant
`document` blocks and non-empty user/`search_result` `citations` arrays under
`anthropic-version` `2026-10-21`; nested tool documents and
`citations: {enabled: true}` stay. Soft_warnings
`anthropic_document_stripped` / `anthropic_citations_stripped`. Covered by
`tests/unit/test_anthropic_content_strip.py` and
`tests/integration/test_gateway_flow.py`.

### Responses background completion webhooks ([#1892](https://github.com/naveenreddyalka/daari/issues/1892))

<!-- tracking:#1892 -->
**Status:** Done (2026-10-24). `alerts.responses_completion_webhook_url` /
`responses_completion_webhook_secret` (default off) POST a signed payload when
a background Responses job hits completed/failed/cancelled; reuse budget
`sign_webhook` helpers; soft-fail when URL unset. Covered by
`tests/unit/test_responses_completion_webhook.py`.

### Nemotron 3.5 Bolt E4B local VLM recipe ([#1893](https://github.com/naveenreddyalka/daari/issues/1893))

<!-- tracking:#1893 -->
**Status:** Done (2026-10-24). `daari setup models --nemotron-bolt` sets
`models.l3=nemotron-3.5-bolt:e4b` without pulling; wizard offers the recipe;
doctor tips on missing model / Ollama older than 0.40.10; ollama.md documents it.
Covered by `tests/test_setup.py` and `tests/unit/test_doctor_nemotron_bolt.py`.

### Distrust eMudhra/emSign on egress TLS ([#1907](https://github.com/naveenreddyalka/daari/issues/1907))

<!-- tracking:#1907 -->
**Status:** Done (2026-10-24). Default `upstream.distrust_emudhra_ca` filters
eMudhra/emSign roots from the CA bundle used by shared httpx pools, MCP egress,
and org-cache clients (LiteLLM 1.106.3 / Kong / Portkey parity). `daari doctor`
`egress_tls_trust` tips when the knob is off while certifi still ships them.
Covered by `tests/unit/test_egress_tls_trust.py` and
`tests/unit/test_doctor_egress_tls_trust.py`.

### Web-ui enforcement inventory + cache invalidate ([#1894](https://github.com/naveenreddyalka/daari/issues/1894))

<!-- tracking:#1894 -->
**Status:** Done (2026-10-24). Dashboard lists synced Anthropic enforcement
profiles and an admin form posts `POST /v1/daari/cache/invalidate` with
model/team/key scope. XSS-safe text rendering; jsdom happy/failure paths.
Covered by `packages/web-ui/test/dashboard.test.js`.

### Postgres schema_ok skew gate + migrate --downgrade ([#1895](https://github.com/naveenreddyalka/daari/issues/1895))

<!-- tracking:#1895 -->
**Status:** Done (2026-10-24). `store_schema_status` combines SQLite
`user_version` with Postgres migrate probes; `/ready` sets `schema_ok` false
(and 503 `not_ready`) when required PG tables/columns are missing. Connect
failures stay on `checks.postgres` (degraded). Doctor `schema_ok` names the
lagging PG store and points at `daari migrate`. `daari migrate --downgrade`
reverses `PG_LATEST_ADDITIVE` columns (dry-run supported; noop when nothing
to reverse). Docs: ready.md, doctor-health.md, upgrade.md. Covered by
`tests/unit/test_ready_postgres_schema_ok.py` and migrate downgrade cases in
`tests/unit/test_migrate_schema.py`.

### Fleet-share frontier / local / MCP breakers via Redis ([#1908](https://github.com/naveenreddyalka/daari/issues/1908))

<!-- tracking:#1908 -->
**Status:** Done (2026-10-24). When `cache.backend=redis`, frontier / local-pool
/ MCP egress `CircuitBreaker` open state and reject counters are shared across
pods (`daari:breaker:{family}:{id}`, `daari:breaker_rejects:{…}`); process-local
unchanged without Redis; Redis errors fail open. Local-pool stats/`/ready`
expose shared `circuit` + `rejects`. Covered by
`tests/unit/test_pool_breaker_redis.py`; doctor-health documents key prefixes.

### Phonon voice catalog + OpenAI voice map ([#1909](https://github.com/naveenreddyalka/daari/issues/1909))

<!-- tracking:#1909 -->
**Status:** Done (2026-10-24). `GET /v1/audio/voices` lists Phonon/OpenAI TTS
voices when `tts.base_url` is set; OpenAI common names map onto Phonon catalog
entries on speech; unknown voices return 400. Doctor tips 0.40.11+ catalog;
TTS guide documents list + map. Streaming relay unchanged. Covered by
`tests/unit/test_speech.py`, `tests/unit/test_doctor_tts.py`,
`tests/unit/test_tts_docs.py`.

### compare-litellm: pin GA floor at 1.106.3 ([#1910](https://github.com/naveenreddyalka/daari/issues/1910))

<!-- tracking:#1910 -->
**Status:** Done (2026-10-24). Compare page pins LiteLLM **1.106.3** as the GA
floor (cosign key `e82a3c6`, eMudhra CA drop); keeps 1.107.0 do-not-install.
Points at daari `upstream.distrust_emudhra_ca`. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Per-end-user RPD alongside user_daily_usd_cap ([#1911](https://github.com/naveenreddyalka/daari/issues/1911))

<!-- tracking:#1911 -->
**Status:** Done (2026-10-25). Virtual keys persist `user_rpd` (0 = unlimited);
gateway middleware enforces per attributed OpenAI `user` on chat + decisions
(429, `X-RateLimit-Scope: user`); doctor lists keys with end-user RPD; key/team
unbounded-rpd tip unchanged. Covered by `tests/unit/test_user_rpd.py`.

### Harden Responses completion webhook delivery ([#1913](https://github.com/naveenreddyalka/daari/issues/1913))

<!-- tracking:#1913 -->
**Status:** Done (2026-10-25). Completion webhooks run off the event loop with
one retry on 5xx/transport, Redis SET NX fleet claim, Prometheus
`daari_responses_webhooks_total{result=...}`, and `rotate-secret responses`
(+ doctor stale-previous). Covered by
`tests/unit/test_responses_completion_webhook.py`.

### Harden Anthropic org enforcement webhook ingest ([#1914](https://github.com/naveenreddyalka/daari/issues/1914))

<!-- tracking:#1914 -->
**Status:** Done (2026-10-25). Org webhook ingest dedupes `webhook-id` via
Redis SET NX, runs profile fetch off the event loop (`asyncio.to_thread`),
records `anthropic.enforcement_webhook` audit rows, exposes
`daari_org_enforcement_webhooks_total{result=...}`, and shares enforcement
state via Redis when `cache.backend=redis`. Covered by
`tests/unit/test_anthropic_org_webhooks.py`.

### Bound /v1/audio/speech body + input length ([#1916](https://github.com/naveenreddyalka/daari/issues/1916))

<!-- tracking:#1916 -->
**Status:** Done (2026-10-25). `/v1/audio/speech` uses `server.max_body_bytes`
(not the 100 MB upload floor); `tts.max_input_chars` (default 4096) returns
400 `invalid_request_error` before guardrails/TTS. TTS guide documents both.
Covered by `tests/unit/test_body_limit.py`, `tests/unit/test_speech.py`.

### Docker image scrub of eMudhra/emSign roots + compare floor 1.106.4 ([#1929](https://github.com/naveenreddyalka/daari/issues/1929))

<!-- tracking:#1929 -->
**Status:** Done (2026-10-25). Final-stage Dockerfile rewrites certifi
`cacert.pem` via `filter_ca_bundle` and deselects `mozilla/emSign*` in the
system CA store (`update-ca-certificates --fresh`). Compare page pins LiteLLM
**1.106.4** GA floor (image-scan hygiene); keeps 1.107.0 do-not-install.
Covered by `tests/unit/test_docker_supply_chain.py`,
`tests/unit/test_compare_litellm_1104.py`.

### Client-visible content-strip warnings + Decisions reported cost ([#1917](https://github.com/naveenreddyalka/daari/issues/1917))

<!-- tracking:#1917 -->
**Status:** Done (2026-10-25). Document/citations strips append kinds to
`compat.warnings` (client `daari_meta.warning`); Grafana + PrometheusRule
cover both strip kinds; Decisions billing honors `usage.cost` when reported;
unknown-model 400 lists the live local catalog. Covered by
`tests/unit/test_anthropic_content_strip.py`, `tests/unit/test_decisions.py`,
`tests/integration/test_gateway_flow.py`.

### Gateway-flow coverage for the 10-24/25 wave ([#1930](https://github.com/naveenreddyalka/daari/issues/1930))

<!-- tracking:#1930 -->
**Status:** Done (2026-10-25). Hermetic integration coverage for streamed TTS
spend, Responses completion webhooks, org enforcement ingest, Decisions
`input_json`+image L0, Anthropic stream `cache_creation_input_tokens` spend,
`user_rpd` isolation, fleet-shared breakers, and `/ready` `schema_ok`. Covered
by `tests/integration/test_wave_gateway_coverage.py`,
`tests/integration/test_ready_probe.py`, `tests/unit/test_speech.py`.

### Dimension-grouped spend reports + service_tier ledger ([#1931](https://github.com/naveenreddyalka/daari/issues/1931))

<!-- tracking:#1931 -->
**Status:** Done (2026-10-25). Spend ledger persists `service_tier`;
`daari spend report --group-by` + `--bucket day|month` and
`GET /v1/daari/spend/report` expose multi-dim rollups; chargeback guide has
Anthropic-parity example. Covered by `tests/unit/test_spend_grouped_report.py`,
`tests/unit/test_chargeback_docs.py`.

### Per-family breaker state, alerts, and reset ([#1932](https://github.com/naveenreddyalka/daari/issues/1932))

<!-- tracking:#1932 -->
**Status:** Done (2026-10-25). Prometheus exports `daari_breaker_state` /
`daari_breaker_total` across frontier, local_pool, mcp_egress, and systemone
(systemone gauges kept); `/v1/daari/stats` includes a `breakers` inventory;
`POST /v1/daari/breakers/reset` (admin) closes circuits; doctor
`fleet_breakers` tip; Grafana panel + PrometheusRule for open >5m; web-ui
fleet inventory with per-target reset. Covered by
`tests/unit/test_fleet_breaker_inventory.py`.

### Anthropic metadata.user_id fences + keys user_rpd ([#1933](https://github.com/naveenreddyalka/daari/issues/1933))

<!-- tracking:#1933 -->
**Status:** Done (2026-10-26). `/v1/messages` attributes end users from
`metadata.user_id` for `user_rpd` and `user_daily_usd_cap` (OpenAI top-level
`user` still wins); `GET /v1/daari/keys` + web-ui expose `user_rpd` /
`user_daily_usd_cap`; virtual-keys guide documents Anthropic attribution.
Covered by `tests/unit/test_user_rpd.py`, `tests/unit/test_admin_read_plane.py`.

### Doctor: responses completion webhook needs signing secret ([#1934](https://github.com/naveenreddyalka/daari/issues/1934))

<!-- tracking:#1934 -->
**Status:** Done (2026-10-26). Optional doctor
`responses_completion_webhook_secret` warns when
`alerts.responses_completion_webhook_url` is set without a signing secret
(`secret://` ok); config reference notes the tip. Covered by
`tests/test_doctor.py`.

### Grafana panels + alerts for webhook counters ([#1935](https://github.com/naveenreddyalka/daari/issues/1935))

<!-- tracking:#1935 -->
**Status:** Done (2026-10-26). Overview Grafana charts
`daari_responses_webhooks_total` and `daari_org_enforcement_webhooks_total`
rate by `result`; Helm PrometheusRule alerts on `result="error"` for ~5m
(Anthropic enforced-profiles alert kept). Covered by
`tests/unit/test_grafana_dashboard.py`, `tests/unit/test_helm_chart.py`.

### Phonon multilingual tags + CC BY-NC doctor tip ([#1936](https://github.com/naveenreddyalka/daari/issues/1936))

<!-- tracking:#1936 -->
**Status:** Done (2026-10-26). Doctor tips Ollama ≥0.40.11 for Phonon voice
catalog / language tags when TTS points at Phonon on an older daemon, and
warns that `phonon:40m-*` / multilingual is CC BY-NC 4.0 while default
`phonon` 31M stays Apache-2.0. TTS guide lists pull tags + license split.
Covered by `tests/unit/test_doctor_tts.py`, `tests/unit/test_tts_docs.py`.

### AAIF Agent Skills packages (subdir SKILL.md) ([#1937](https://github.com/naveenreddyalka/daari/issues/1937))

<!-- tracking:#1937 -->
**Status:** Done (2026-10-26). Skills loader reads flat `~/.daari/skills/*.md`
and immediate `*/SKILL.md` AAIF packages (directory name = title); deeper
nests and empty/unreadable files are skipped. Config reference documents the
layout. Covered by `tests/unit/test_settings.py`.

### Hermetic TTS speech path micro-benchmark ([#1938](https://github.com/naveenreddyalka/daari/issues/1938))

<!-- tracking:#1938 -->
**Status:** Done (2026-10-26). `@pytest.mark.benchmark` hermetic ceilings for
streamed `/v1/audio/speech` finalize (spend/ledger) and `GET /v1/audio/voices`
Phonon fallback catalog build — mocked TTS HTTP, no Ollama. Docs:
[benchmark-load.md](developer/resources/benchmark-load.md). Covered by
`tests/benchmark/test_speech_path.py`.

### Phonon response_format coerce to wav/pcm ([#1952](https://github.com/naveenreddyalka/daari/issues/1952))

<!-- tracking:#1952 -->
**Status:** Done (2026-10-26). When TTS target is Phonon, unsupported OpenAI
formats (including default `mp3`) become `wav`; explicit `pcm` is kept.
Non-Phonon backends unchanged. Docs: [tts.md](developer/guides/backends/tts.md).
Covered by `tests/unit/test_speech.py`, `tests/unit/test_tts_docs.py`.

### Responses background job lease + in_progress ([#1957](https://github.com/naveenreddyalka/daari/issues/1957))

<!-- tracking:#1957 -->
**Status:** Done (2026-10-26). Background Responses rows gain `queued` →
`in_progress` → terminal with `job_owner` / `lease_expires_at` on SQLite and
Postgres stores. Owning pod heartbeats the lease; GET poll of an expired lease
reclaims as `failed` (`orphan_reclaimed`) and logs
`responses.job_lease_reclaimed`. Cancel of an orphan stays single-webhook.
Covered by `tests/unit/test_responses_job_lease.py`,
`tests/integration/test_responses_job_lease.py`.

### Phonon response_format coerce warning + counter ([#1961](https://github.com/naveenreddyalka/daari/issues/1961))

<!-- tracking:#1961 -->
**Status:** Done (2026-10-26). When Phonon coerces an unsupported OpenAI
`response_format` to `wav`/`pcm`, speech responses set `X-Daari-Warning`,
increment `daari_tts_phonon_format_coerced_total{requested,served}`, and log
`tts_phonon_format_coerced`. No warning/counter for explicit wav/pcm or
non-Phonon TTS. Covered by `tests/unit/test_speech.py`.

### Optional at-rest encryption for payload stores ([#1958](https://github.com/naveenreddyalka/daari/issues/1958))

<!-- tracking:#1958 -->
**Status:** Done (2026-10-27). Opt-in `security.at_rest_key` /
`at_rest_key_previous` (AES-GCM, `secret://` ok) seals response-store bodies,
request-log payloads, and L0/L1 disk-cache values; plaintext rows still read.
Doctor reports on/off; docs: [at-rest-encryption.md](developer/resources/at-rest-encryption.md).
Covered by `tests/unit/test_at_rest_encryption.py`.

### Helm webhook URL and signing-secret knobs ([#1959](https://github.com/naveenreddyalka/daari/issues/1959))

<!-- tracking:#1959 -->
**Status:** Done (2026-10-27). Chart `webhooks.*` mounts per-family URL +
`secretKeyRef` envs (budget, keyExpiry, keyLockout/enforcement,
responsesCompletion, orgIngest) including rotation previous secrets. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md). Covered by
`tests/unit/test_helm_webhooks.py`.

### Integration fence for 10-25/26 gateway wave ([#1960](https://github.com/naveenreddyalka/daari/issues/1960))

<!-- tracking:#1960 -->
**Status:** Done (2026-10-27). Hermetic ASGI cases for grouped spend
`group_by`/`bucket` (+ bad bucket 400), frontier breaker inventory + admin
reset (403 without), Anthropic `metadata.user_id` sharing OpenAI `user_rpd`,
AAIF `SKILL.md` package prefix (nested ignored), and Phonon `mp3`→`wav` coerce
with `phonon:40m-fr` forward. Covered by
`tests/integration/test_wave_gateway_coverage.py`.

### Day-one gpt-6.1-terra rates and param compat ([#1963](https://github.com/naveenreddyalka/daari/issues/1963))

<!-- tracking:#1963 -->
**Status:** Done (2026-10-27). Catalogs `gpt-6.1-terra` at $1 / $0.05 cached /
$5 with 30m/12h cache writes and ≥272K surcharge ($2 / $7.50); capabilities +
param_compat (Responses tools; `reasoning.effort=none` allowed). Keeps
`gpt-5.6-terra`. Docs: [budgets-frontier.md](developer/guides/configuration/budgets-frontier.md).
Covered by `tests/unit/test_gpt_6_1_terra_pricing.py`.

### Web UI grouped spend report controls ([#1964](https://github.com/naveenreddyalka/daari/issues/1964))

<!-- tracking:#1964 -->
**Status:** Done (2026-10-27). Console `group_by` / `bucket` controls call
`GET /v1/daari/spend/report` and render `rows` (incl. `service_tier`); API 400
detail surfaces in status. Docs: [chargeback.md](developer/guides/observability/chargeback.md).
Covered by `packages/web-ui/test/dashboard.test.js`.

### MCP SEP-2640 skills/list and skill:// resources ([#1965](https://github.com/naveenreddyalka/daari/issues/1965))

<!-- tracking:#1965 -->
**Status:** Done (2026-10-27). `POST /mcp` serves `skills/list` / `skills/get`
and `resources/list`+`resources/read` for flat + AAIF on-box skills
(`skill://`); grant deny counters match other MCP list methods. Docs:
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_skills_sep2640.py`.

### Built-in d1 decisions catalog ([#1983](https://github.com/naveenreddyalka/daari/issues/1983))

<!-- tracking:#1983 -->
**Status:** Done (2026-10-27). Built-in local decisions catalog adds Ollama
0.40.12 Liquid AI `d1` / `d1:2b` / `d1-omni` alongside d3. Docs:
[ollama.md](developer/guides/backends/ollama.md). Covered by
`tests/unit/test_decisions_local_catalog.py`.

### Helm at-rest encryption key secretKeyRef ([#1977](https://github.com/naveenreddyalka/daari/issues/1977))

<!-- tracking:#1977 -->
**Status:** Done (2026-10-28). Chart `security.atRestKeySecret` /
`atRestKeyPreviousSecret` mount `DAARI_SECURITY__AT_REST_KEY` (+ `_PREVIOUS`)
via `secretKeyRef`; empty defaults omit envs. Docs:
[capacity-helm.md](developer/guides/operations/capacity-helm.md),
[at-rest-encryption.md](developer/resources/at-rest-encryption.md). Covered by
`tests/unit/test_helm_at_rest.py`.

### Seal files and batches payload stores at rest ([#1978](https://github.com/naveenreddyalka/daari/issues/1978))

<!-- tracking:#1978 -->
**Status:** Done (2026-10-28). Files + batches stores seal content/payloads with
the same AES-GCM `daari-atr1:` envelope as #1958 (both backends); plaintext rows
remain readable. Doctor + settings copy name the new stores. Docs:
[at-rest-encryption.md](developer/resources/at-rest-encryption.md). Covered by
`tests/unit/test_at_rest_encryption.py`.

### MCP SEP-2640 skills extension conformance ([#1979](https://github.com/naveenreddyalka/daari/issues/1979))

<!-- tracking:#1979 -->
**Status:** Done (2026-10-28). `initialize` / `server/discover` advertise
`extensions["io.modelcontextprotocol/skills"]` (`directoryRead: false`);
`skills/list`+`skills/get` return frontmatter + sha256/size manifests;
`resources/read` serves package supporting files under `skill://<id>/…`. Docs:
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_skills_sep2640.py`.

### Gateway-flow fence for the 10-26/27 wave ([#1980](https://github.com/naveenreddyalka/daari/issues/1980))

<!-- tracking:#1980 -->
**Status:** Done (2026-10-28). `tests/integration/test_wave_gateway_coverage.py`
adds hermetic cases for at-rest Responses sealing + wrong-key refusal,
`gpt-6.1-terra` base and ≥272K spend/cost headers, and SEP-2640 skills doors
under MCP grant governance. Covered by the same module (default suite).

### Optional LFM3 L3 local-agent recipe ([#1984](https://github.com/naveenreddyalka/daari/issues/1984))

<!-- tracking:#1984 -->
**Status:** Done (2026-10-28). `daari setup models --lfm3` / wizard offers an
opt-in LFM3 L3 recipe (`models.l3=lfm3`, Ollama ≥ 0.40.12; Apple-first,
Linux/Windows coming soon); dry-run leaves config untouched. Docs:
[ollama.md](developer/guides/backends/ollama.md). Covered by
`tests/test_setup.py`.

### Doctor tip for unused d1 / lfm3 on Ollama ([#1985](https://github.com/naveenreddyalka/daari/issues/1985))

<!-- tracking:#1985 -->
**Status:** Done (2026-10-28). Doctor tips when Ollama/systemone lists `d1` /
`d1:2b` / `d1-omni` missing from the decisions catalog, or lists `lfm3` while
`models.l3` is elsewhere; quiet when wired or unreachable. Docs:
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_unused_d1_lfm3.py`.

### Recognize lfm3-audio as local ASR/TTS beside Phonon ([#1986](https://github.com/naveenreddyalka/daari/issues/1986))

<!-- tracking:#1986 -->
**Status:** Done (2026-10-28). Doctor tips when Ollama `/api/tags` lists
`lfm3-audio` while `asr.base_url` / `tts.base_url` are empty; configured
`*.model: lfm3-audio` notes the backend honestly without Phonon CC BY-NC or
Gradium voice-catalog tips. Docs: [tts.md](developer/guides/backends/tts.md),
[asr.md](developer/guides/backends/asr.md),
[doctor-health.md](developer/guides/operations/doctor-health.md). Covered by
`tests/unit/test_doctor_lfm3_audio.py`.

### Per-rule custom denial messages ([#1994](https://github.com/naveenreddyalka/daari/issues/1994))

<!-- tracking:#1994 -->
**Status:** Done (2026-10-29). Optional `message` (≤512 chars) on each
guardrail rule; when a block hits, that text replaces engine
`block_message` on chat, modality endpoints, and MCP ingress/egress.
Empty/unset falls back as before; warn/redact unchanged. Docs:
[guardrails.md](developer/guides/features/guardrails.md). Covered by
`tests/unit/test_guardrails.py`, `tests/unit/test_guardrails_endpoints.py`,
`tests/unit/test_mcp_guardrails.py`, and
`tests/integration/test_gateway_flow.py`.

### Per-server MCP egress request timeout ([#1995](https://github.com/naveenreddyalka/daari/issues/1995))

<!-- tracking:#1995 -->
**Status:** Done (2026-10-29). `integrations.mcp_servers[].timeout_seconds`
(default 0) sets the per-server HTTP timeout for tools/list and tools/call
and the tools/list pagination deadline; 0 keeps the 30s client timeout and
module list deadline. Expiry uses the existing breaker +
`integration_request_failed` path. Docs: [config.md](developer/reference/config.md),
[mcp.md](developer/guides/clients/mcp.md). Covered by
`tests/unit/test_mcp_egress_timeout.py`.

### Request-fact signals + signal overrides ([#1996](https://github.com/naveenreddyalka/daari/issues/1996))

<!-- tracking:#1996 -->
**Status:** Done (2026-10-29). Bounded `daari_meta.signals` (has_images,
has_tools, tool_count, approx_context_tokens bucket, client_agent, category,
complexity, phase) on routed responses + request-log `signals` event.
Opt-in `routing.signal_overrides` (first match) applies category / max_tier /
tier_pin; traced, logged, counted (`daari_signal_override_total{rule}`). Docs:
[routing-tiers.md](developer/concepts/routing-tiers.md),
[config.md](developer/reference/config.md). Covered by
`tests/unit/test_signal_overrides.py` and
`tests/integration/test_gateway_flow.py`.

### Opt-in team label on request/error Prometheus series ([#1997](https://github.com/naveenreddyalka/daari/issues/1997))

<!-- tracking:#1997 -->
**Status:** Done (2026-10-29). `observability.team_metrics` (default false)
adds a bounded `team` label to `daari_requests_total` /
`daari_errors_total` when on; off keeps exposition byte-identical. Teams
come from the virtual-key store (unknown/empty → `"-"`); latency histograms
stay team-less. Docs: [metrics-prometheus.md](developer/guides/observability/metrics-prometheus.md),
[config.md](developer/reference/config.md). Covered by
`tests/unit/test_team_metrics.py`.

### llama.cpp v0.8.0 local-tier guide + landscape refresh ([#1998](https://github.com/naveenreddyalka/daari/issues/1998))

<!-- tracking:#1998 -->
**Status:** Done (2026-10-29). New
[llamacpp-local-tier.md](developer/guides/configuration/llamacpp-local-tier.md)
pins llama.cpp v0.8.0, `llama-server` + daari `kind: openai` config, LFM3/d1
vs Ollama 0.40.12 Apple-only / 0.40.13 Linux notes, and watch-only
`/v1/realtime` + `/tts`. Landscape dated row in
[04-competitive-landscape.md](discovery/04-competitive-landscape.md).
Covered by `tests/unit/test_llamacpp_local_tier_docs.py`.

### Docs: LiteLLM 1.109.0-dev.1 watch; GA floor 1.106.5 ([#2002](https://github.com/naveenreddyalka/daari/issues/2002))

<!-- tracking:#2002 -->
**Status:** Done (2026-10-29). `compare-litellm.md` watches LiteLLM
**v1.109.0-dev.1** as **prerelease** (mid-stream fallback,
`LITELLM_OFFLINE_MODE`, `agent_access_default_deny`, `pricing_provider`,
Admin Chat UI) with on-box stance; stable floor stays **1.106.5 GA**.
Covered by `tests/unit/test_compare_litellm_1104.py`.

### Mid-stream fallback continuation ([#2003](https://github.com/naveenreddyalka/daari/issues/2003))

<!-- tracking:#2003 -->
**Status:** Done (2026-10-29). Opt-in `routing.stream_fallback_continue`
(default off) continues a streaming hop after mid-stream upstream death on
the next local/L6 slot with partial replay; honors no-frontier; metrics
`daari_stream_fallback_continue_total`. Docs: routing-tiers + config
ownership. Covered by `tests/unit/test_stream_fallback_continue.py` and
`tests/integration/test_gateway_flow.py`.

### Opt-in agent_access_default_deny for multi_agent keys ([#2004](https://github.com/naveenreddyalka/daari/issues/2004))

<!-- tracking:#2004 -->
**Status:** Done (2026-10-30). `server.virtual_keys.agent_access_default_deny`
(default false) fail-closes Responses `multi_agent.enabled` with HTTP 403 when
the virtual key (or team) lacks `metadata.agents_access` /
`allowed_agents` / `agents` grant. Stats/Prometheus
`agent_access_denied` / `daari_agent_access_denied_total`, request-log
`agent_access_denied`, doctor tip when deny is on and zero grants. Docs:
virtual-keys, auth-and-keys, compare-litellm, config, doctor-health,
metrics/traces. Covered by `tests/unit/test_agent_access_default_deny.py`,
`tests/unit/test_doctor_agent_access_default_deny.py`, and
`tests/integration/test_gateway_flow.py`.

### Optional pricing_provider / alias_of catalog alias ([#2005](https://github.com/naveenreddyalka/daari/issues/2005))

<!-- tracking:#2005 -->
**Status:** Done (2026-10-30). `pricing.models` entries may set `alias_of` or
`pricing_provider` to inherit shipped/configured catalog rates (longest-key
match); explicit rate fields still override. Doctor warns on unknown aliases;
ledger / report / cost headers use resolved rates. No remote cost-map fetch.
Docs: budgets-frontier, config.md (file ownership, not live editor). Covered by
`tests/unit/test_pricing_provider_alias.py` and
`tests/integration/test_cost_headers.py`.

### Optional lfm3-vl multimodal L4 recipe ([#2006](https://github.com/naveenreddyalka/daari/issues/2006))

<!-- tracking:#2006 -->
**Status:** Done (2026-10-30). `daari setup models --lfm3-vl` / wizard opt-in
sets `models.l4=lfm3-vl` without pulling weights (Ollama ≥ 0.40.12;
Apple-first). Doctor tip `ollama_lfm3_vl_unused` when the host lists the tag
but L4 is unwired. Docs: ollama.md. Covered by `tests/test_setup.py` and
`tests/unit/test_doctor_lfm3_vl_unused.py`.

### LFM3 platform notes ride Ollama 0.40.13 Linux/Windows GA ([#2012](https://github.com/naveenreddyalka/daari/issues/2012))

<!-- tracking:#2012 -->
**Status:** Done (2026-10-30). `LFM3_RECIPE_NOTE`, `--lfm3` CLI help, and
`ollama.md` state Linux/Windows/macOS with Ollama ≥ 0.40.13 (Apple from
0.40.12); recipe floor stays ≥ 0.40.12. Doctor TTS/ASR speech tips recognize
`lfm3-omni` beside `lfm3-audio` (honest configured note; no Phonon CC BY-NC /
Gradium tips). Docs: tts.md. Covered by `tests/test_setup.py`,
`tests/unit/test_doctor_lfm3_audio.py`, and `tests/unit/test_tts_docs.py`.

### Validate signal_overrides match keys and buckets ([#2013](https://github.com/naveenreddyalka/daari/issues/2013))

<!-- tracking:#2013 -->
**Status:** Done (2026-10-30). `SignalOverrideRule` rejects unknown match keys,
non-`str|bool|int|None` values, non-bucket `approx_context_tokens`, empty
`match`, and lever-less rules (message names rule `id`).
`CONTEXT_TOKEN_BUCKETS` is the single source with `context_token_bucket`.
`daari config validate` surfaces the id. Docs: routing-tiers. Covered by
`tests/unit/test_signal_overrides.py`.

### Config ownership + PATCH for routing.signal_overrides ([#2014](https://github.com/naveenreddyalka/daari/issues/2014))

<!-- tracking:#2014 -->
**Status:** Done (2026-10-30). `GET/PATCH /v1/daari/config` ownership exposes
`routing.signal_overrides` as a full list replacement; invalid rules 400;
VK without master 403; live router + audit + persist. Docs: config.md,
http-api, routing-tiers. Covered by `tests/unit/test_config_ownership.py`.

### Docs: LiteLLM GA floor 1.106.6; note 1.108.0-rc.1 ([#2019](https://github.com/naveenreddyalka/daari/issues/2019))

<!-- tracking:#2019 -->
**Status:** Done (2026-10-31). compare-litellm stable floor is **1.106.6 GA**;
1.108.0-rc.1 called out as parity-only prerelease (not a feature cut);
1.109-dev watch keeps the same floor. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Config ownership + PATCH for observability.team_metrics ([#2021](https://github.com/naveenreddyalka/daari/issues/2021))

<!-- tracking:#2021 -->
**Status:** Done (2026-10-31). `observability.team_metrics` is an ownership
leaf; GET/PATCH `/v1/daari/config` toggles the scrape `team` label live
(default false; non-bool rejected). Docs: config.md, http-api,
metrics-prometheus. Covered by `tests/unit/test_config_ownership.py`.

### Named virtual models with ordered failover ([#2023](https://github.com/naveenreddyalka/daari/issues/2023))

<!-- tracking:#2023 -->
**Status:** Done (2026-10-31). `routing.virtual_models` maps a client-facing
name to an ordered candidate list (local tier / configured models.* id / L6
provider id). On typed BackendUnavailable the router continues to the next
candidate; L6 candidates still honor no_frontier, allowlists, budgets, and
PII scrub. `daari_meta.virtual_model` / `virtual_candidate` and
`daari_virtual_model_failover_total` record hops (no per-candidate labels).
Doctor warns on empty/unknown ids. Docs: routing-tiers, config.md. Covered by
`tests/unit/test_virtual_models.py` and a gateway-flow assertion.


### Hour bucket on spend report rollups ([#2030](https://github.com/naveenreddyalka/daari/issues/2030))

<!-- tracking:#2030 -->
**Status:** Done (2026-10-31). `bucket=hour` on spend grouped reports (store,
HTTP, CLI) emits UTC `YYYY-MM-DDTHH` keys via `_bucket_expr` for sqlite and
postgres TEXT `ts`. Invalid-bucket errors list day/month/hour; minute grain
stays out of scope. Docs: chargeback. Covered by
`tests/unit/test_spend_grouped_report.py`.

### Doctor tip: body cap vs Anthropic 128 MB Messages ([#2031](https://github.com/naveenreddyalka/daari/issues/2031))

<!-- tracking:#2031 -->
**Status:** Done (2026-10-31). Doctor `body_cap_below_provider` tips when an
Anthropic frontier/BYOK path is configured and `server.max_body_bytes` is
below 32 MiB (quiet when 0 or ≥ 32 MiB, or no Anthropic path). Docs:
config.md, capacity-helm, doctor-health. Covered by
`tests/unit/test_doctor_body_cap.py`.

### gpt-oss-safeguard recipe for local decision guardrails ([#2032](https://github.com/naveenreddyalka/daari/issues/2032))

<!-- tracking:#2032 -->
**Status:** Done (2026-10-31). `daari setup models --safeguard` writes a sample
`kind: decision` input rule targeting `gpt-oss-safeguard:20b` (no weight pull;
`--dry-run` prints the plan). Recipe note covers VRAM (20b ≈ 16 GB; 120b =
H100-class) and that the rule's `statement` carries the operator policy.
Doctor tip `ollama_safeguard_unused` when the host lists a safeguard tag but
no decision rule uses it. Docs: guardrails, ollama, doctor-health. Covered by
`tests/test_setup.py` and `tests/unit/test_doctor_safeguard_unused.py`.

### Anthropic Analytics spend reconcile ([#2033](https://github.com/naveenreddyalka/daari/issues/2033))

<!-- tracking:#2033 -->
**Status:** Done (2026-10-31). `daari spend reconcile --provider anthropic`
fetches `/v1/organizations/analytics/cost` (+ usage) with beta header
`analytics-usage-cost-2026-08-24`, compares model/day provider `amount` to the
local Anthropic-served ledger rollup, prints drift %, and exits nonzero over
`--threshold-pct`. Admin key via `anthropic.analytics_api_key` (secret://) or
frontier fallback; 31-day window enforced. Docs: chargeback. Covered by
`tests/unit/test_analytics_reconcile.py`.

### Offline mode fail-closed off-box egress ([#2034](https://github.com/naveenreddyalka/daari/issues/2034))

<!-- tracking:#2034 -->
**Status:** Done (2026-10-31). `security.offline_mode` (+ `offline_allow_hosts`)
refuses non-loopback/non-private egress from shared httpx clients; validate
names off-box surfaces; doctor reports state; refused attempts log
`security.offline_egress_refused`. Docs: config.md, security.md. Covered by
`tests/unit/test_offline_mode.py`.

### lfm3-omni recipe and audio capability routing ([#2037](https://github.com/naveenreddyalka/daari/issues/2037))

<!-- tracking:#2037 -->
**Status:** Done (2026-11-01). `daari setup models --lfm3-omni` wires tts/asr to
Ollama `/v1` + `lfm3-omni` (optional L4 chat path in recipe note). 
`required_capabilities` demands `audio` for `input_audio`; fail-closed 422 when
no local/frontier candidate declares it; `lfm3-omni` ships vision+audio in the
capability map. Doctor tip `ollama_lfm3_omni_unused`. Docs: ollama modality
matrix + routing-tiers. Covered by `tests/unit/test_lfm3_omni_audio.py`.

### OpenRouter CSAM screening and Private Endpoints compare ([#2038](https://github.com/naveenreddyalka/daari/issues/2038))

<!-- tracking:#2038 -->
**Status:** Done (2026-11-01). `compare-openrouter.md` adds Private Endpoints vs
local tiers and CSAM in-flight screening vs on-box guardrails (with announcement
links); compare index + landscape OpenRouter row dated for the late-Oct 2026
delta. Covered by `tests/unit/test_compare_openrouter_csam_private.py`.

### Docs: MCP SEP-3392 Beta lifecycle for skills and tasks ([#2039](https://github.com/naveenreddyalka/daari/issues/2039))

<!-- tracking:#2039 -->
**Status:** Done (2026-11-01). `mcp.md` labels Skills and Tasks as SEP-3392
**Beta** (Tasks → Core), links the Skills overview + `specification/beta/`
path, and keeps SEP-2640 as the historical surface id. Covered by
`tests/unit/test_mcp_sep3392_beta_docs.py`.

### Docs: LFM3-VL platform notes for Ollama 0.40.13 ([#2040](https://github.com/naveenreddyalka/daari/issues/2040))

<!-- tracking:#2040 -->
**Status:** Done (2026-11-01). `LFM3_VL_RECIPE_NOTE`, `--lfm3-vl` help, and
`ollama.md` state Linux/Windows/macOS with Ollama ≥ 0.40.13 (Apple from
0.40.12); recipe floor stays ≥ 0.40.12. Covered by
`tests/test_setup.py` and `tests/unit/test_lfm3_vl_platform_docs.py`.

### Per-key/team signal_overrides binding ([#2050](https://github.com/naveenreddyalka/daari/issues/2050))

<!-- tracking:#2050 -->
**Status:** Done (2026-11-01). `VirtualKey` / `Team` accept optional
`signal_overrides` (same `SignalOverrideRule` validation as
`routing.signal_overrides`, stored in metadata). Precedence key → team →
global; metrics/events carry `scope`. CLI `--signal-override` + admin
inventory. Covered by `tests/unit/test_key_team_signal_overrides.py`.

### Config ownership + PATCH for routing.virtual_models ([#2051](https://github.com/naveenreddyalka/daari/issues/2051))

<!-- tracking:#2051 -->
**Status:** Done (2026-11-01). `routing.virtual_models` on the ownership
allowlist; GET inventory + PATCH full map replacement (empty names/lists
400; unknown candidates soft). Router reloads without restart. Covered by
`tests/unit/test_config_ownership.py`.

### Performance-aware virtual-model candidate selection ([#2052](https://github.com/naveenreddyalka/daari/issues/2052))

<!-- tracking:#2052 -->
**Status:** Done (2026-11-02). Opt-in `routing.virtual_model_selection:
performance` reorders virtual-model candidates by in-process EWMA of latency
and error rate (default `ordered` unchanged). Breaker-open candidates skipped;
failover counter unchanged; `daari_virtual_model_selection_total{mode}` added;
stats expose `virtual_model_performance`. Docs: routing-tiers + compare-openrouter
honesty line. Covered by `tests/unit/test_virtual_models.py`.

### Speed-scoped lifecycle shield for Opus 4.8 fast removal ([#2053](https://github.com/naveenreddyalka/daari/issues/2053))

<!-- tracking:#2053 -->
**Status:** Done (2026-11-02). Parallel Anthropic speed-lifecycle table seeds
`claude-opus-4-8` / `claude-opus-4.8` fast deprecated 2026-10-30, removed
2026-11-30, migrate to `claude-opus-5-5`. Pre-removal requests warn via
`daari_meta` / gate; post-removal default HTTP 400; opt-in
`models.degrade_deprecated_speed` strips speed with soft_warning
`deprecated_speed_degraded` (standard billing). Doctor tip on config or recent
fast spend. Covered by `tests/unit/test_anthropic_speed_lifecycle.py`.

### Tokens-per-day (TPD) quota for keys and teams ([#2056](https://github.com/naveenreddyalka/daari/issues/2056))

<!-- tracking:#2056 -->
**Status:** Done (2026-11-02). `VirtualKey`/`Team` persist optional `tpd` /
`user_tpd` (0 = unlimited) with CLI + admin inventory parity to RPD.
`RateLimiter.check` enforces UTC-day token ceilings from estimated request
tokens; tightest of key/team/user wins; 429 + headers use `kind`/`scope`
`tpd`. Soft-band reuses existing rate-limit soft warnings. Prometheus key/team
gauges emit `kind="tpd"`. Doctor tips when tpd is set (estimator honesty;
zero-token never debits). Docs: auth-and-keys, metrics-prometheus,
compare-litellm watch note. Covered by `tests/unit/test_tpd.py`.

### Docs: OpenRouter rebuilt performance-router honesty ([#2057](https://github.com/naveenreddyalka/daari/issues/2057))

<!-- tracking:#2057 -->
**Status:** Done (2026-11-02). `compare-openrouter.md` subsection for the
2026-10-28 rebuilt default routing (price/TTFT/throughput/errors, published
deltas, `preferred_*` soft knobs) with daari stance: ordered virtual-models
failover plus shipped `routing.virtual_model_selection: performance` on-box
EWMA (#2052); no Private Endpoints / CSAM claim. `compare.md` matrix row
aligned. Covered by `tests/unit/test_compare_openrouter_performance_router.py`.

### Docs: LiteLLM 1.109.0-dev.2 watch refresh ([#2058](https://github.com/naveenreddyalka/daari/issues/2058))

<!-- tracking:#2058 -->
**Status:** Done (2026-11-03). `compare-litellm.md` 1.109-dev section cites
**v1.109.0-dev.2**; GA floor stays **1.106.6**; mid-stream
`routing.stream_fallback_continue` marked shipped on-box; watch bullets for
RPD/TPD, `x-litellm-priority`, cosign rotation under `e82a3c6`, and Anthropic
`drop_params`/`speed` vs `models.degrade_deprecated_speed`. No Lens / Admin
Chat UI parity; 1.107.0 remains do-not-install. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Optional X-Daari-Priority request admission header ([#2060](https://github.com/naveenreddyalka/daari/issues/2060))

<!-- tracking:#2060 -->
**Status:** Done (2026-11-03). Honor `X-Daari-Priority: high|normal|low` on the
in-flight gate (same path as key/team `--priority`). Lowering is free; boost
above the key/team ceiling requires
`server.virtual_keys.allow_request_priority_boost` (default false). Invalid
values soft-warn via `x-daari-warning: invalid_x_daari_priority`; changes log
`admission_priority`. Docs: headers, auth-and-keys, config, virtual-keys,
compare-litellm watch pointer. Covered by
`tests/unit/test_request_priority_header.py`.

### Signed completion webhooks for /v1/batches ([#2069](https://github.com/naveenreddyalka/daari/issues/2069))

<!-- tracking:#2069 -->
**Status:** Done (2026-11-03). Settings-driven batch completion webhooks
(`alerts.batch_completion_webhook_*`) mirror Responses webhooks; optional
per-request `callback_url` on `POST /v1/batches`. Terminal states
(completed/failed/cancelled/expired) POST a signed payload (id, status,
request_counts) via `sign_webhook` / `X-Daari-Signature`, honor
`assert_offline_url_allowed(..., surface="webhook")`, Redis SET NX dedupe
(fail-open), and `log_gateway_event`. Covered by
`tests/unit/test_batch_completion_webhook.py`.

### Per-key / per-team service-tier allowlist ([#2070](https://github.com/naveenreddyalka/daari/issues/2070))

<!-- tracking:#2070 -->
**Status:** Done (2026-11-03). `VirtualKey` / `Team.allowed_service_tiers`
(persisted in `metadata_json` on sqlite + postgres) intersect
key∩team (most restrictive). Disallowed OpenAI/Responses `service_tier` or
Anthropic `speed` → 403 `service_tier_not_allowed`, or opt-in degrade via
`degrade_disallowed_service_tier` with
`daari_meta.warning=service_tier_not_allowed_degraded`. Denials log
`log_gateway_event("service_tier_not_allowed")`. Covered by
`tests/unit/test_service_tier_allowlist.py`.

### lfm3-audio speech-only setup recipe ([#2071](https://github.com/naveenreddyalka/daari/issues/2071))

<!-- tracking:#2071 -->
**Status:** Done (2026-11-03). `daari setup models --lfm3-audio` wires tts/asr
to Ollama `/v1` + `lfm3-audio` without pulling weights; does not set
`models.l4` or chat audio/vision capabilities (speech-only vs omni). Wizard
offers audio before omni. Docs: ollama modality matrix + TTS guide. Covered by
`tests/unit/test_lfm3_audio_speech_recipe.py`.

### Docs: LiteLLM LTS 1.108 pilot and Tuesday cadence ([#2075](https://github.com/naveenreddyalka/daari/issues/2075))

<!-- tracking:#2075 -->
**Status:** Done (2026-11-04). `compare-litellm.md` 1.108 section keeps GA floor
**1.106.6**, notes 1.108.0-rc.1 remains prerelease, names the one-month **1.108
LTS pilot** (week of 2026-11-02) and Tuesday RC/stable cadence, and states
daari's local-first / no LiteLLM runtime stance. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### Config ownership + PATCH for security.offline_mode ([#2076](https://github.com/naveenreddyalka/daari/issues/2076))

<!-- tracking:#2076 -->
**Status:** Done (2026-11-04). `GET/PATCH /v1/daari/config` ownership exposes
`security.offline_mode` and `security.offline_allow_hosts` (secrets omitted);
PATCH updates live Settings and re-invokes
`configure_offline_mode_from_settings` so refusals apply without restart. Docs:
config, http-api, security. Covered by `tests/unit/test_config_ownership.py`.

### Org-default batches completion webhook ([#2077](https://github.com/naveenreddyalka/daari/issues/2077))

<!-- tracking:#2077 -->
**Status:** Done (2026-11-04). Canonical
`alerts.batches_completion_webhook_*` (legacy `batch_*` keys still load)
plus doctor tip when URL is set without a secret, offline_mode findings /
allow-hosts parity with Responses, and `daari alerts rotate-secret batches`.
Delivery + per-request `callback_url` override from #2069 unchanged. Covered by
`tests/unit/test_batches_completion_webhook.py` and
`tests/unit/test_batch_completion_webhook.py`.

### Request tags for signal_overrides ([#2078](https://github.com/naveenreddyalka/daari/issues/2078))

<!-- tracking:#2078 -->
**Status:** Done (2026-11-04). `X-Daari-Tags` and/or `metadata.tags` stamp
request tags (union); `signal_overrides` match on `tags`/`tag` via set
intersection. Tags appear on `daari_meta.signals` / the `signals` request-log
event. Docs: routing-tiers. Covered by
`tests/unit/test_request_tags_signal_overrides.py`.

### OTel cost and tenant span attributes ([#2085](https://github.com/naveenreddyalka/daari/issues/2085))

<!-- tracking:#2085 -->
**Status:** Done (2026-11-04). GenAI root spans export `daari.cost.usd` when
`daari_meta.cost_usd` is set (L6 / Ollama `:cloud`), plus `daari.key_id` /
`daari.team_id` for authenticated requests (ids only). Unpriced local and
anonymous requests omit the attrs. Docs: otel-genai attribute table. Covered
by `tests/unit/test_otel_genai.py`.

### Latency SLO bucketing for performance virtual models ([#2086](https://github.com/naveenreddyalka/daari/issues/2086))

<!-- tracking:#2086 -->
**Status:** Done (2026-11-04). Opt-in `routing.virtual_model_latency_slo_ms`
buckets performance-mode candidates into within-SLO vs over-SLO (cold starts
count as within); ordered mode ignores the map. Snapshot marks demoted
candidates with `slo_demoted`. Docs: routing-tiers + config. Covered by
`tests/unit/test_virtual_models.py`.

### Docs: vLLM 0.33.0 GA upgrade notes ([#2087](https://github.com/naveenreddyalka/daari/issues/2087))

<!-- tracking:#2087 -->
**Status:** Done (2026-11-05). `vllm-local-tier.md` keeps the ≥0.32.0 security
floor and adds a **0.33.0 upgrade notes** subsection (CUDA 13.0-only /
cu129 gone, PyTorch 2.14, `vllm/vllm` image alias, ROCm 10.0 default) with
the GA release link. `systemone.base_url` 0.32+ wording unchanged. Covered by
`tests/unit/test_vllm_local_tier_docs.py`.

### Docs: MCP client-credentials upstream auth ([#2088](https://github.com/naveenreddyalka/daari/issues/2088))

<!-- tracking:#2088 -->
**Status:** Done (2026-11-05). `mcp.md` documents machine-to-machine upstream
auth via `token: secret://oauth:…` (auto-refresh, nested client-secret ref),
cross-links OBO vs fixed service identity; `config.md` `integrations.mcp_servers`
notes `secret://` / `secret://oauth`; auth-and-keys cross-link. Covered by
`tests/unit/test_mcp_client_credentials_docs.py`.

### Anthropic message-threads create/continue passthrough ([#2093](https://github.com/naveenreddyalka/daari/issues/2093))

<!-- tracking:#2093 -->
**Status:** Done (2026-11-05). `/v1/messages` accepts `thread` create/continue;
L6 Anthropic egress forwards it and preserves client `anthropic-beta` (no
invented betas). Local/non-Anthropic: create ignored with warning; continue
fail-closed (400) unless `anthropic.thread_continue_soft`. L0/L1 cache keys
include thread material; gateway event `anthropic_message_thread`. Claude Code
guide notes L6 passthrough. Covered by
`tests/unit/test_anthropic_message_threads.py`.

### Web UI: TPD / user_tpd on admin inventory ([#2094](https://github.com/naveenreddyalka/daari/issues/2094))

<!-- tracking:#2094 -->
**Status:** Done (2026-11-05). Admin keys table shows `tpd` and `user_tpd`;
teams table shows `tpd` next to `rpd`. Rate-limit card copy mentions tpd
alongside rpd. Covered by `packages/web-ui/test/dashboard.test.js`.

### Grafana: virtual-model selection by mode ([#2095](https://github.com/naveenreddyalka/daari/issues/2095))

<!-- tracking:#2095 -->
**Status:** Done (2026-11-05). Overview dashboard charts
`daari_virtual_model_selection_total` by `mode`; metrics guide lists the panel.
Covered by `tests/unit/test_grafana_dashboard.py`.

### Observability: rate_limit soft/reject kinds by scope ([#2096](https://github.com/naveenreddyalka/daari/issues/2096))

<!-- tracking:#2096 -->
**Status:** Done (2026-11-06). Soft warnings and hard rejects for limiter
cliffs use `rate_limit_rpm` / `tpm` / `rpd` / `tpd` instead of rolled-up
`rate_limit`; concurrency kinds unchanged. Metrics guide migration note;
Grafana soft/reject panel descriptions. Covered by
`tests/unit/test_tpd.py`, `test_soft_warning_metrics.py`, `test_reject_metrics.py`.

### Gateway: omit temperature default (Ollama 0.40.14 parity) ([#2102](https://github.com/naveenreddyalka/daari/issues/2102))

<!-- tracking:#2102 -->
**Status:** Done (2026-11-06). Chat completions / InternalRequest /
Responses no longer inject `temperature=0.7` when the client omitted it;
explicit values still forward. Cache keys distinguish omitted vs `0.7`.
`ollama.md` notes ≥0.40.14 sampler-default parity. Covered by
`tests/unit/test_temperature_omit_default.py`.

### Alerts: batches webhook family in rotation CLI and doctor ([#2103](https://github.com/naveenreddyalka/daari/issues/2103))

<!-- tracking:#2103 -->
**Status:** Done (2026-11-06). `daari alerts rotate-secret batches` round-trip
tests (current→previous + audit), CLI unknown-family rejection lists
`batches`, doctor stale-previous tip covers the batches family, and
budgets/doctor-health docs list the family alongside budget / key-expiry /
responses. Covered by `tests/unit/test_batches_completion_webhook.py`.

### Facade: report context and output-token limits on /api/show ([#2104](https://github.com/naveenreddyalka/daari/issues/2104))

<!-- tracking:#2104 -->
**Status:** Done (2026-11-06). Ollama-compat `POST /api/show` populates
`daari-router.context_length` / `details.context_length` / `num_ctx` from
`routing.context_windows` (and virtual-model targets); catalog-known max
output via `daari-router.max_output_tokens`, top-level `max_output_tokens`,
and `num_predict`. Unknown limits omitted. Docs: ollama.md facade section.
Covered by `tests/unit/test_ollama_show_limits.py`.

### Responses: preserve prior assistant refusal parts ([#2105](https://github.com/naveenreddyalka/daari/issues/2105))

<!-- tracking:#2105 -->
**Status:** Done (2026-11-06). `_content_to_text` inlines `refusal` parts so
multi-turn Responses replays keep the refusal wording across tier hops
(Ollama 0.40.14 parity). Dropped readable parts (`input_file`) surface as
`daari_meta.warning=dropped_content_parts:…` instead of silence. Covered by
`tests/unit/test_responses_refusal_parts.py`.

### Observability: service_tier_not_allowed deny/degrade counters ([#2110](https://github.com/naveenreddyalka/daari/issues/2110))

<!-- tracking:#2110 -->
**Status:** Done (2026-11-06). Hard 403 bumps
`daari_rejects_total{kind="service_tier_not_allowed"}`; opt-in degrade bumps
`daari_soft_warnings_total{kind="service_tier_not_allowed_degraded"}` (also
`/v1/daari/stats`). Metrics guide kind table updated. Covered by
`tests/unit/test_service_tier_metrics.py`.

### Admin + web-ui: surface allowed_service_tiers ([#2111](https://github.com/naveenreddyalka/daari/issues/2111))

<!-- tracking:#2111 -->
**Status:** Done (2026-11-07). `redact_key` / `redact_team` expose
`allowed_service_tiers` and `degrade_disallowed_service_tier`; admin keys/teams
tables render allowlist (`*` when unrestricted) and degrade flag. Covered by
`tests/unit/test_admin_read_plane.py` and `packages/web-ui/test/dashboard.test.js`.

### Frontier: route Codex PATs (`at-`) to Codex backend ([#2112](https://github.com/naveenreddyalka/daari/issues/2112))

<!-- tracking:#2112 -->
**Status:** Done (2026-11-07). L6 uses `frontier.codex_base_url` (default
`https://chatgpt.com/backend-api/codex`) when the frontier API key starts with
`at-`; `sk-` keys keep `frontier.base_url`. Empty `codex_base_url` opts out.
Docs: config.md + Codex client guide. Covered by
`tests/unit/test_codex_pat_routing.py`.

### Observability: Prometheus counter for X-Daari-Priority admission ([#2113](https://github.com/naveenreddyalka/daari/issues/2113))

<!-- tracking:#2113 -->
**Status:** Done (2026-11-07). Gateway records
`daari_admission_priority_total{outcome=raised|lowered|ignored|baseline}` from
`resolve_request_admission_priority` / `admission_priority_outcome`. Overview
Grafana panel + metrics guide PromQL. Covered by
`tests/unit/test_admission_priority_metrics.py`.

### Docs: LiteLLM GA floor 1.108.0 LTS; note 1.109.0-rc.1 ([#2122](https://github.com/naveenreddyalka/daari/issues/2122))

<!-- tracking:#2122 -->
**Status:** Done (2026-11-07). `compare-litellm.md` promotes the stable floor to
**1.108.0 GA / LTS pilot** (2026-11-04 tag), notes **1.106.7** as the final
1.106.x patch, keeps the 1.107.0 compromise advisory, and watches
**1.109.0-rc.1** (not GA). Covered by `tests/unit/test_compare_litellm_1104.py`.

### Observability: virtual-model latency SLO demotion counters ([#2123](https://github.com/naveenreddyalka/daari/issues/2123))

<!-- tracking:#2123 -->
**Status:** Done (2026-11-07). Performance-mode selections with a configured
latency SLO bump `daari_virtual_model_slo_demotion_total{outcome}` —
`demoted` when ≥1 over-SLO candidate ranks behind a within-SLO peer,
`within` when no demotion occurred (ratio companion). No virtual-model name
label (operator-defined cardinality); inventory snapshot keeps per-candidate
`slo_demoted`. Also on `/v1/daari/stats`. Metrics guide lists the series.
Covered by `tests/unit/test_virtual_models.py`.

### Observability: opt-in request tags on OTel GenAI spans ([#2124](https://github.com/naveenreddyalka/daari/issues/2124))

<!-- tracking:#2124 -->
**Status:** Done (2026-11-07). `observability.otel_include_request_tags`
(default false) copies non-empty `req_meta.tags` onto the root GenAI span as
`daari.request.tags` (string array; never invented). Flag off keeps today's
span shape. Docs: otel-genai + config. Covered by
`tests/unit/test_otel_genai.py` and `test_otel_docs.py`.

### Config ownership + PATCH for routing.virtual_model_latency_slo_ms ([#2125](https://github.com/naveenreddyalka/daari/issues/2125))

<!-- tracking:#2125 -->
**Status:** Done (2026-11-07). `routing.virtual_model_latency_slo_ms` on the
ownership allowlist; GET inventory + PATCH full map replacement (unknown
virtual-model keys / non-positive ms → 400; empty map clears). Router reloads
without restart; ordered mode may still store the map. Covered by
`tests/unit/test_config_ownership.py`.

### Stats/Prom for Anthropic message-threads create/continue ([#2133](https://github.com/naveenreddyalka/daari/issues/2133))

<!-- tracking:#2133 -->
**Status:** Done (2026-11-07). `daari_anthropic_message_thread_total{kind}` and
`/v1/daari/stats` `anthropic_message_thread` map count create / continue /
continue_soft_ignored / continue_rejected (fixed four-kind enum). Covered by
`tests/unit/test_anthropic_message_threads.py`.

### Observability: opt-in user_agent on OTel GenAI spans ([#2134](https://github.com/naveenreddyalka/daari/issues/2134))

<!-- tracking:#2134 -->
**Status:** Done (2026-11-08). `observability.otel_include_user_agent`
(default false) copies a non-empty `req_meta.user_agent` onto the root GenAI
span as `user_agent.original` (Portkey/OTel parity; never invented). Flag off
keeps today's span shape. Docs: otel-genai + config. Covered by
`tests/unit/test_otel_genai.py` and `test_otel_docs.py`.

### Admin/web-ui: surface virtual_model_latency_slo_ms ([#2135](https://github.com/naveenreddyalka/daari/issues/2135))

<!-- tracking:#2135 -->
**Status:** Done (2026-11-08). `GET /v1/daari/stats` exposes
`virtual_model_latency_slo_ms` (empty map when unset). Web-ui inventory table +
config-editor read-only view render the map or empty-state copy. Covered by
`tests/unit/test_stats_virtual_model_latency_slo.py` and
`packages/web-ui/test/dashboard.test.js`.

### Security: opt-in omit client_ip from enterprise audit ([#2136](https://github.com/naveenreddyalka/daari/issues/2136))

<!-- tracking:#2136 -->
**Status:** Done (2026-11-08). `security.audit.omit_client_ip` (default false)
writes sentinel `[omitted]` for durable `client_ip` / actor on
`auth.throttled` audit rows; throttle/lockout in-memory counters unchanged.
Doctor tip when enabled. Covered by `tests/unit/test_audit_omit_client_ip.py`.

### Auth: per-key and per-team client IP allowlist ([#2144](https://github.com/naveenreddyalka/daari/issues/2144))

<!-- tracking:#2144 -->
**Status:** Done (2026-11-08). Optional `allowed_ips` (IP/CIDR) on virtual keys
and teams; gateway denies with 403 `ip_not_allowed` + audit + reject counter.
CLI `--allowed-ip` on keys/team create/update. Covered by
`tests/unit/test_ip_allowlist.py` and `tests/integration/test_gateway_flow.py`.

### Admin: revoke every SSO key for a subject ([#2145](https://github.com/naveenreddyalka/daari/issues/2145))

<!-- tracking:#2145 -->
**Status:** Done (2026-11-09). `daari keys revoke-subject` and
`POST /v1/daari/keys/revoke-subject` revoke all live keys whose `client_id` is
`<subject>` or `sso:<subject>`, clear team memberships, audit per key, and
emit a summary gateway event. Idempotent. Covered by
`tests/unit/test_revoke_subject.py` and `tests/integration/test_gateway_flow.py`.

### Decisions: AutoTrust (autotrust-jev) local catalog ([#2146](https://github.com/naveenreddyalka/daari/issues/2146))

<!-- tracking:#2146 -->
**Status:** Done (2026-11-09). Built-in local decisions catalog adds
`autotrust-jev` / `:9b` / `:35b` / `:27b-vl` (Ollama ≥ 0.40.15,
Apple-silicon-only this release). Recipe note + ollama.md + unused-host
doctor hints. Covered by `tests/unit/test_decisions_local_catalog.py`,
`tests/unit/test_decisions.py`, and `tests/integration/test_gateway_flow.py`.

### Setup: MiMo V2.6 L4 code/agent recipe ([#2147](https://github.com/naveenreddyalka/daari/issues/2147))

<!-- tracking:#2147 -->
**Status:** Done (2026-11-09). `daari setup models --mimo` sets
`models.l4=mimo-v2.6` (Ollama ≥ 0.40.15) with dry-run support, capability
card (`tools`/`json`), doctor unused tip, wizard/CLI surfacing, and ollama.md
note (incl. Qwen3/Qwen3.5 YaRN docs mention). Covered by
`tests/unit/test_mimo_l4_recipe.py`.

### Observability: Grafana service_tier_not_allowed panels ([#2152](https://github.com/naveenreddyalka/daari/issues/2152))

<!-- tracking:#2152 -->
**Status:** Done (2026-11-09). Overview Grafana adds dedicated panels for
`daari_rejects_total{kind="service_tier_not_allowed"}` and
`daari_soft_warnings_total{kind="service_tier_not_allowed_degraded"}` (Helm
copy kept in sync). Covered by `tests/unit/test_grafana_dashboard.py`.

### Routing: W3C baggage → request tags ([#2153](https://github.com/naveenreddyalka/daari/issues/2153))

<!-- tracking:#2153 -->
**Status:** Done (2026-11-09). Opt-in `routing.baggage_to_tags` maps W3C
`baggage` member keys to `baggage:<key>` tags (union with `X-Daari-Tags` /
`metadata.tags`) on chat / Anthropic / Responses. Covered by
`tests/unit/test_baggage_to_tags.py` and `tests/integration/test_gateway_flow.py`.

### Admin + web-ui: surface allowed_ips ([#2154](https://github.com/naveenreddyalka/daari/issues/2154))

<!-- tracking:#2154 -->
**Status:** Done (2026-11-10). `redact_key` / `redact_team` expose `allowed_ips`;
admin keys/teams tables render the CIDR allowlist (`*` when unrestricted).
`PATCH /v1/daari/keys/{key_id}` and `PATCH /v1/daari/teams/{team_id}` accept
`allowed_ips` (invalid CIDR → 400; empty/`null` clears to unrestricted). Covered
by `tests/unit/test_admin_read_plane.py`, `tests/unit/test_admin_ip_allowlist_patch.py`,
and `packages/web-ui/test/dashboard.test.js`.

### Frontier: OpenAI AU/IN/JP residency pins + 1.10× ([#2155](https://github.com/naveenreddyalka/daari/issues/2155))

<!-- tracking:#2155 -->
**Status:** Done (2026-11-10). `_REGIONAL_PROCESSING_PINS` adds `au`/`in`/`jp`
(same 1.10× model-gate as us/eu). Data-residency guide documents OpenAI
`au`/`in`/`jp` hosts with storage-vs-processing honesty; budgets-frontier
uplift sentence updated. Covered by `tests/unit/test_regional_pricing.py`.

### Routing: reasoning_effort lever on signal_overrides ([#2162](https://github.com/naveenreddyalka/daari/issues/2162))

<!-- tracking:#2162 -->
**Status:** Done (2026-11-10). `signal_overrides` rules accept optional
`reasoning_effort` (`minimal`/`low`/`medium`/`high`); applied only when the
client omitted effort, before tier selection. Covered by
`tests/unit/test_signal_overrides.py` and
`tests/integration/test_gateway_flow.py`.

### Auth: resolve grace TTL across Postgres blips ([#2163](https://github.com/naveenreddyalka/daari/issues/2163))

<!-- tracking:#2163 -->
**Status:** Done (2026-11-10). Opt-in `auth.resolve_grace_ttl_s` (default 0 =
fail-closed) serves last-known-good virtual keys from an in-process cache when
Postgres raises `PostgresBackendUnavailable`; expired/unknown keys never
grace-serve; `auth_grace_served` + `daari_auth_grace_served_total`. Covered by
`tests/unit/test_auth_resolve_grace.py`.

### Routing: cost-aware virtual-model selection mode ([#2164](https://github.com/naveenreddyalka/daari/issues/2164))

<!-- tracking:#2164 -->
**Status:** Done (2026-11-10). Opt-in `routing.virtual_model_selection: cost`
orders virtual-model candidates by blended $/1M from the in-tree pricing table
(3:1 input:output); local/unpriced → 0 with config-order ties. Latency-SLO
bucketing still demotes over-SLO peers ahead of cost. Metrics/events record
`mode=cost`. Docs: routing-tiers, config, compare-openrouter. Covered by
`tests/unit/test_virtual_models.py` and
`tests/integration/test_gateway_flow.py`.

### Observability: Grafana panels for virtual-model SLO demotions ([#2169](https://github.com/naveenreddyalka/daari/issues/2169))

<!-- tracking:#2169 -->
**Status:** Done (2026-11-10). Overview Grafana adds **Virtual-model SLO
demotion by outcome** on `daari_virtual_model_slo_demotion_total` rate by
`outcome` (`demoted`/`within`); Helm-embedded dashboard kept in sync. Docs
line under metrics-prometheus Grafana. Covered by
`tests/unit/test_grafana_dashboard.py`.

### Docs: promote LiteLLM LTS floor to 1.108.2; watch 1.110.0-dev.1 ([#2170](https://github.com/naveenreddyalka/daari/issues/2170))

<!-- tracking:#2170 -->
**Status:** Done (2026-11-11). `compare-litellm.md` stable comparison floor is
**1.108.2 GA / LTS** (2026-11-06 tag); prior LTS GA **1.108.0** retained in
narrative; **1.110.0-dev.1** noted as prerelease watch only; compromised
1.107.0 advisory unchanged. Covered by `tests/unit/test_compare_litellm_1104.py`.

### Docs: OpenRouter Auto and Auto Code local-first positioning ([#2171](https://github.com/naveenreddyalka/daari/issues/2171))

<!-- tracking:#2171 -->
**Status:** Done (2026-11-11). `compare-openrouter.md` positions Auto Router +
Auto Code (2026-11-06) vs on-box virtual-model selection modes,
`signal_overrides`, and latency SLO; does not clone the hosted marketplace; L6
may still point at those slugs. Covered by
`tests/unit/test_compare_openrouter_auto.py`.

### MCP egress Streamable HTTP Accept + SSE (#2181)

<!-- tracking:#2181 -->
**Status:** Done (2026-11-11). Egress JSON-RPC POSTs send
`Accept: application/json, text/event-stream`; SSE `message` events are parsed
to the matching JSON-RPC id; plain JSON unchanged. Covered by
`tests/unit/test_mcp_egress.py`.

### Faithful MCP egress tools/call results ([#2180](https://github.com/naveenreddyalka/daari/issues/2180))

<!-- tracking:#2180 -->
**Status:** Done (2026-11-11). Egress `tools/call` extracts `content[]` text
items (JSON fallback, not Python repr); drops the hard `[:4000]` slice for
`integrations.mcp_egress.max_result_chars` (default 2 MiB); truncation emits
`daari_meta.warning`, `mcp_egress_result_truncated` log, and Prometheus counter;
output guardrails via `check_tool_result`. Covered by
`tests/unit/test_mcp_egress.py`.

### Config ownership + PATCH for observability.otel_include_request_tags ([#2172](https://github.com/naveenreddyalka/daari/issues/2172))

<!-- tracking:#2172 -->
**Status:** Done (2026-11-11). `observability.otel_include_request_tags` is an
ownership leaf; GET inventory + PATCH bool (default false). Hot-applies to
settings and the live router without restart. Covered by
`tests/unit/test_config_ownership.py`.

### Observability: split request cost into input and output ([#2182](https://github.com/naveenreddyalka/daari/issues/2182))

<!-- tracking:#2182 -->
**Status:** Done (2026-11-12). `cost_breakdown()` returns input/output USD
(billable + cached-read + cache-write on the input side; multipliers on both);
`cost_usd()` is their sum. Headers `x-daari-cost-input-usd` /
`x-daari-cost-output-usd` (incl. stream), `daari_meta.cost_input_usd` /
`cost_output_usd`, and OTel `daari.cost.input_usd` /
`daari.cost.output_usd`. Local tiers report 0/0. Covered by
`tests/unit/test_cost_breakdown.py`.

### Guardrails: opt-in log_blocked_content forensics ([#2183](https://github.com/naveenreddyalka/daari/issues/2183))

<!-- tracking:#2183 -->
**Status:** Done (2026-11-12). `guardrails.log_blocked_content` (and MCP twin)
default false; when on, block hits include secret-redacted text capped at 4 KiB
in gateway/audit events for chat, endpoint, and MCP paths. Warn/redact stay
content-free. Config docs note the privacy trade-off. Covered by
`tests/unit/test_log_blocked_content.py`.

### Guardrails: prebuilt OpenAI/Anthropic/Gemini credential patterns ([#2186](https://github.com/naveenreddyalka/daari/issues/2186))

<!-- tracking:#2186 -->
**Status:** Done (2026-11-12). Built-in `kind: secret` patterns recognize
OpenAI (`sk-` / `sk-proj-`), Anthropic (`sk-ant-`), and Gemini (`AIza`) shapes
(prefix + length) on input and output; hit rules named `secret:openai_key` /
`secret:anthropic_key` / `secret:gemini_key`. Guardrails guide names the
builtins. Covered by `tests/unit/test_provider_secret_patterns.py`.

### Config ownership + PATCH for guardrails.log_blocked_content ([#2187](https://github.com/naveenreddyalka/daari/issues/2187))

<!-- tracking:#2187 -->
**Status:** Done (2026-11-12). `guardrails.log_blocked_content` is an ownership
leaf; GET inventory + PATCH bool (default false). Hot-applies to settings and
the live guardrail engine without restart. Covered by
`tests/unit/test_config_ownership.py`.

### reasoning_effort none disables adaptive thinking on Claude 5.5 ([#2188](https://github.com/naveenreddyalka/daari/issues/2188))

<!-- tracking:#2188 -->
**Status:** Done (2026-11-12). For Claude 5.5 (sonnet/opus/haiku), OpenAI
`reasoning_effort: none` and Anthropic `output_config.effort: none` map to
`thinking: {type: disabled}` on the L6 Messages payload so adaptive-default
models do not keep thinking on. Non-none efforts keep adaptive; gpt-6-astra /
gpt-6.1-sol none→minimal floor unchanged. Covered by
`tests/unit/test_frontier_param_compat.py`.

### Observability: Prometheus and stats counters for input/output cost USD ([#2189](https://github.com/naveenreddyalka/daari/issues/2189))

<!-- tracking:#2189 -->
**Status:** Done (2026-11-13). Process-lifetime `daari_cost_input_usd_total` /
`daari_cost_output_usd_total` counters (and `cost_input_usd` /
`cost_output_usd` on `GET /v1/daari/stats`) accumulate the Kong 2.3.0
input/output split from `_ledger_record` and stream ledger paths; local/zero
paths add 0/0; multipliers match `cost_breakdown()`. Covered by
`tests/unit/test_cost_usd_metrics.py`.

### Default drop_block thinking binding on preserved-thinking Claude ([#2196](https://github.com/naveenreddyalka/daari/issues/2196))

<!-- tracking:#2196 -->
**Status:** Done (2026-11-13). L6 Anthropic egress that replays thinking blocks
on Fable/Mythos (any) or Sonnet/Haiku/Opus ≥ 5.5 merges
`thinking-binding-controls-2026-08-01` and sets
`thinking.block_binding.prefix_mismatch_behavior=drop_block` by default
(`frontier.thinking_binding_drop_block`, kill-switchable). Older models and
requests without thinking blocks stay untouched; client `anthropic-beta` is
merged. Covered by `tests/unit/test_thinking_binding_drop_block.py`.

### Server-side tool fees beyond web search ([#2197](https://github.com/naveenreddyalka/daari/issues/2197))

<!-- tracking:#2197 -->
**Status:** Done (2026-11-13). `pricing.server_tools` ships per-call defaults for
`web_search` ($0.01), `web_fetch` ($0), `file_search` ($0.0025), and
`code_execution` ($0); operator keys merge over defaults. Responses output
items and Anthropic `server_tool_use` counts bill via `server_tool_fees`
(web_search keeps the #1770 max-not-sum rule). Totals stay outside tier /
region / speed multipliers; `daari_meta.tool_usage` + spend context carry
per-tool counts. Covered by `tests/unit/test_server_tool_cost.py`.

### Opt-in in-flight budget reservation ([#2198](https://github.com/naveenreddyalka/daari/issues/2198))

<!-- tracking:#2198 -->
**Status:** Done (2026-11-14). `budgets.reserve_in_flight` (default false)
pre-charges estimated request cost against active USD windows at admission;
settled + reserved over the cap returns the existing `budget_exceeded` 402.
Reservations release on completion, error, and stream abort. Local L1–L5 /
configured local models reserve $0. Prometheus
`daari_budget_reservation_denied_total` (+ rejects kind `budget_reservation`).
Covered by `tests/unit/test_budget_reserve_in_flight.py`.

### Opt-in cardinality-capped per-key Prometheus label ([#2199](https://github.com/naveenreddyalka/daari/issues/2199))

<!-- tracking:#2199 -->
**Status:** Done (2026-11-14). `observability.key_metrics` (default false) adds a
`key` (key_id) label on `daari_requests_total` / `daari_tokens_total` /
`daari_cost_*_usd_total`; `key_metrics_max_keys` (default 100) caps distinct
ids with `-overflow`; unauthenticated → `-`; latency stays key-less. Doctor tip
+ Grafana **Top keys** panel. Covered by `tests/unit/test_key_metrics.py`.

### Claude Fable 5.2 and Mythos 5.2 catalog rates ([#2204](https://github.com/naveenreddyalka/daari/issues/2204))

<!-- tracking:#2204 -->
**Status:** Done (2026-11-14). `_DEFAULT_MODEL_PRICES` ships `claude-fable-5-2`
and `claude-mythos-5-2` at $8/$40 (0.025× cache read, 2× 1h write); Fable 5.2
GA fast mode at $16/$80 without beta; frontier caps + `line` fable/mythos.
Covered by token-accounting, fast-mode, capabilities, and models-catalog pins.

### Drop Fable/Mythos 5.2 thinking on model-switch failover ([#2205](https://github.com/naveenreddyalka/daari/issues/2205))

<!-- tracking:#2205 -->
**Status:** Done (2026-11-14). When failover / mid-conversation leaves
`claude-fable-5-2` / `claude-mythos-5-2` for another Claude id, assistant
thinking / redacted_thinking blocks are cleared before the next Anthropic
call (onto-5.2 and within-pair preserve; non-Anthropic targets unchanged).
Soft-warning `fable_mythos_52_thinking_stripped`. Covered by
`tests/unit/test_fable_mythos_52_thinking_strip.py`.

### Require computer_toolset_20260801 on Fable/Mythos 5.2 ([#2206](https://github.com/naveenreddyalka/daari/issues/2206))

<!-- tracking:#2206 -->
**Status:** Done (2026-11-14). Non-Bedrock Anthropic egress for
`claude-fable-5-2` / `claude-mythos-5-2` rejects legacy `computer_20251124` /
`computer_20250124` with a clear 400 naming `computer_toolset_20260801`
(not a compatible rename — schema + agent-loop change). Bedrock bases and
non-5.2 models unchanged. Covered by
`tests/unit/test_computer_toolset_52_gate.py`.

### Config ownership + PATCH for routing.baggage_to_tags ([#2207](https://github.com/naveenreddyalka/daari/issues/2207))

<!-- tracking:#2207 -->
**Status:** Done (2026-11-15). `routing.baggage_to_tags` is an ownership leaf;
GET inventory + PATCH bool (default false). Hot-applies to settings without
restart so subsequent requests pick up the mesh-identity → tags bridge.
Covered by `tests/unit/test_config_ownership.py`.

### OpenAI encrypted reasoning on /v1/messages ([#2214](https://github.com/naveenreddyalka/daari/issues/2214))

<!-- tracking:#2214 -->
**Status:** Done (2026-11-15). Messages→OpenAI frontier hops use Responses with
`include=[reasoning.encrypted_content]`; encrypted payloads round-trip as
`redacted_thinking` blocks signed `daari_encrypted_reasoning:` (stream +
non-stream). OpenAI-opaque blocks are dropped on Anthropic and local tiers.
Covered by `tests/unit/test_openai_encrypted_reasoning_messages.py`.

### Responses truncation auto/disabled ([#2215](https://github.com/naveenreddyalka/daari/issues/2215))

<!-- tracking:#2215 -->
**Status:** Done (2026-11-15). `POST /v1/responses` honors `truncation`:
`auto` engages compact-to-fit against the serving tier window (reports via
`daari_meta.compact_to_fit`); `disabled`/omitted returns OpenAI-shaped 400
`context_length_exceeded`. OpenAI Responses upstream hops forward the value
unchanged. Covered by `tests/unit/test_responses_truncation.py`.

### stream_fallback_continue refuses after tool_calls ([#2303](https://github.com/naveenreddyalka/daari/issues/2303))

<!-- tracking:#2303 -->
**Status:** Done (2026-11-16). Opt-in midstream continue is text-only: after any
`tool_calls` delta was delivered, daari fails closed with `stream_incomplete`
and does not hop to the next local tier or L6 (LiteLLM #51683 class). Covered by
`tests/unit/test_stream_fallback_continue.py`.

### Doctor tip for stream_fallback_continue ([#2305](https://github.com/naveenreddyalka/daari/issues/2305))

<!-- tracking:#2305 -->
**Status:** Done (2026-11-16). `daari doctor` tips when
`routing.stream_fallback_continue` is on (text-only midstream continue; fail
closed after tool_calls). Quiet when off. Covered by
`tests/unit/test_doctor_stream_fallback_continue.py`.

### Per-team frontier credential binding (team BYOK) ([#2216](https://github.com/naveenreddyalka/daari/issues/2216))

<!-- tracking:#2216 -->
**Status:** Done (2026-11-16). Teams and virtual keys accept opt-in
`frontier_api_key` / `frontier_pool` bindings (plain or `secret://`); L6 signs
with the bound credential, unbound falls back to the global key; admin reads
redact the secret; doctor tips on unresolvable bindings; fail closed on bad
refs. Covered by `tests/unit/test_team_frontier_byok.py`.

### Ripple Preview L5 agentic-coding recipe ([#2217](https://github.com/naveenreddyalka/daari/issues/2217))

<!-- tracking:#2217 -->
**Status:** Done (2026-11-16). `daari setup models --ripple` sets
`models.l5=ripple-preview` (Ollama ≥ 0.40.16; 65B dense / ~40 GB+ quantized;
preview tag may change at GA). Doctor tips when configured on an older Ollama.
Covered by `tests/unit/test_ripple_l5_recipe.py`.

### Frontier: OpenAI CA/SG/KR/GB/AE residency pins + 1.10× ([#2220](https://github.com/naveenreddyalka/daari/issues/2220))

<!-- tracking:#2220 -->
**Status:** Done (2026-11-16). `_REGIONAL_PROCESSING_PINS` adds `ca`/`sg`/`kr`/
`gb`/`ae` (same 1.10× model-gate as us/eu/au/in/jp). Data-residency guide
documents the five hosts with storage-vs-processing honesty (CA/SG/KR/GB
storage-only; AE processing for listed chat/Responses/embeddings); budgets-
frontier uplift sentence updated. Covered by `tests/unit/test_regional_pricing.py`.

### Frontier: Anthropic auto_caching top-level cache_control ([#2221](https://github.com/naveenreddyalka/daari/issues/2221))

<!-- tracking:#2221 -->
**Status:** Done (2026-11-16). Opt-in `frontier.auto_caching` injects top-level
`cache_control: {type: ephemeral}` on Anthropic-bound L6 payloads; client-
supplied top-level wins; block-level `prompt_cache` unchanged; non-Anthropic
paths do not leak the field. Covered by `tests/unit/test_anthropic_auto_caching.py`.

### Opt-in failover on any HTTP 5xx ([#2222](https://github.com/naveenreddyalka/daari/issues/2222))

<!-- tracking:#2222 -->
**Status:** Done (2026-11-17). `upstream.retry.failover_on_http_5xx` (default
false) treats any HTTP 500–599 as retryable/failover-eligible (Kong `http_5xx`
parity), including 501/522. Default allowlist unchanged; 429/529 still do not
open the circuit. Covered by `tests/unit/test_upstream_retry.py`.

### Require Fable/Mythos 5.2-compatible advisor model ([#2223](https://github.com/naveenreddyalka/daari/issues/2223))

<!-- tracking:#2223 -->
**Status:** Done (2026-11-17). Fable/Mythos 5.2 executors reject `advisor_20260301`
tools whose `model` is not `claude-fable-5-2` / `claude-mythos-5-2` with HTTP 400
before L6 egress; absent or already-5.2 advisors and non-5.2 executors unchanged.
Covered by `tests/unit/test_advisor_model_52_gate.py`.

### Honest stop_reason on /v1/messages ([#2232](https://github.com/naveenreddyalka/daari/issues/2232))

<!-- tracking:#2232 -->
**Status:** Done (2026-11-17). Frontier Anthropic maps upstream `stop_reason` onto
`InternalResponse.finish_reason` (`end_turn`→`stop`, `max_tokens`→`length`,
`tool_use`→`tool_calls`; `pause_turn`/`refusal` preserved). Non-stream and
streamed `/v1/messages` map back; OpenAI chat reports `length` on L6 truncation.
Covered by `tests/unit/test_stop_reason_honesty.py` and gateway-flow cases.

### Guardrails scan tool_call arguments + opt-in system ([#2233](https://github.com/naveenreddyalka/daari/issues/2233))

<!-- tracking:#2233 -->
**Status:** Done (2026-11-18). When `guardrails.scan_tool_results` is on, assistant
`tool_calls.function.arguments` are scanned with the same input+output rules as
`role=tool` payloads (stage=`tool_arguments`; redact keeps valid JSON). New
opt-in `guardrails.scan_system` (default off) includes system message content in
the input scan (stage=`system`); PII scrub still skips system prompts. Covered by
`tests/unit/test_guardrails.py`.

### Streamed L0 skips tool-bearing responses ([#2234](https://github.com/naveenreddyalka/daari/issues/2234))

<!-- tracking:#2234 -->
**Status:** Done (2026-11-18). Non-stream L0/L1 put excludes responses with
`tool_calls` (parity with stream put guards). Streamed OpenAI/Anthropic L0 hits
also skip legacy tool-bearing entries so a text-only replay cannot drop tools.
Pure-text `stream_cache_hit` unchanged. Covered by
`tests/unit/test_stream_l0_tool_calls.py`.

### Docs: LiteLLM 1.109.0 GA floor + 1.108.5 LTS; disk-cache positioning ([#2235](https://github.com/naveenreddyalka/daari/issues/2235))

<!-- tracking:#2235 -->
**Status:** Done (2026-11-18). `compare-litellm.md` stable comparison floor is
**1.109.0** (2026-11-11 tag); live LTS patch **1.108.5** (2026-11-10); five
action-required migration items listed as upgrade-cost evidence; disk-cache
backend removal vs daari diskcache L0/L1 noted with LiteLLM [#48114](https://github.com/BerriAI/litellm/pull/48114).
Covered by `tests/unit/test_compare_litellm_1104.py`.

### Coding-router recipe (Auto Code twin) ([#2238](https://github.com/naveenreddyalka/daari/issues/2238))

<!-- tracking:#2238 -->
**Status:** Done (2026-11-18). Tutorial `docs/developer/tutorials/coding-router.md`
composes `virtual_models` + `virtual_model_selection: cost` + code
`signal_overrides` / `reasoning_effort` + optional
`virtual_model_latency_slo_ms`; compare-openrouter Auto Code section links it;
doctor informational tip when a code-category signal rule exists but
`virtual_models` is empty. Covered by `tests/unit/test_coding_router_recipe.py`.

### Gemini 4 Carbon and Argon catalog rates ([#2239](https://github.com/naveenreddyalka/daari/issues/2239))

<!-- tracking:#2239 -->
**Status:** Done (2026-11-18). `_DEFAULT_MODEL_PRICES` ships `gemini-4-carbon`
and `gemini-4-argon` at post-intro standard $4/$20 (cache read $0.20); dict
comment documents intro $2/$10 through 2026-11-30 + AI Studio pricing URL.
`_FRONTIER_CAPABILITIES` lists both with tools/json/vision/audio/long_context.
Bare and `models/`-prefixed ids covered by token-accounting, capabilities, and
models-catalog pins.

### Client credential-field hygiene vs LiteLLM #51254 ([#2252](https://github.com/naveenreddyalka/daari/issues/2252))

<!-- tracking:#2252 -->
**Status:** Done (2026-11-18). Hermetic chat + Messages ASGI pins prove
credential smuggle fields never reach OpenAI/Anthropic upstream payloads and
never trigger `secret://` resolution; compare-litellm floor is **1.109.1** /
LTS **1.108.6** with a hygiene row citing #51254. Covered by
`tests/unit/test_client_credential_hygiene.py` and compare-litellm pins.

### Per-model daily rpd/tpd with virtual-model failover ([#2240](https://github.com/naveenreddyalka/daari/issues/2240))

<!-- tracking:#2240 -->
**Status:** Done (2026-11-19). `ModelRateLimitSettings` + globals
`rate_limit.model_rpd` / `model_tpd` enforce per-key-per-model UTC-day
request/token caps; virtual-model walks skip exhausted frontier peers with
`daari_virtual_model_daily_quota_skip_total` (distinct from hard 429s); doctor
tips when frontier virtual candidates lack model-scope daily caps and
key-level rpd/tpd are unset. Covered by
`tests/unit/test_model_daily_rpd_tpd.py`.

### Stream abort / missing finish_reason fail visibly ([#2241](https://github.com/naveenreddyalka/daari/issues/2241))

<!-- tracking:#2241 -->
**Status:** Done (2026-11-19). Upstream `finish_reason`/`done_reason`/`stop_reason`
`abort`, and streams that yield content/tool deltas then end without a
terminal reason, surface in-band `stream_incomplete` (same shape as mid-stream
relay death) so breakers and failover can run — no synthesized client `stop`.
OpenAI-compat / MLX / frontier chat legs raise `StreamTerminalError`; Ollama
`done: true` without `done_reason` stays a clean stop. Covered by
`tests/unit/test_stream_abort_finish_reason.py` and gateway-flow cases.

### Bill frontier image generations/edits from upstream usage ([#2249](https://github.com/naveenreddyalka/daari/issues/2249))

<!-- tracking:#2249 -->
**Status:** Done (2026-11-19). `/v1/images/generations|edits|variations` price
from upstream `usage` (incl. `input_tokens_details` text/image split) via the
catalog; `gpt-image-2.6-sunburst` / `gpt-image-2.6-flare` ship at $5/$30 text
in/out with $8 image-input when details are present. No-usage paths
(dall-e-2/3) use a documented per-image estimate and emit
`images_cost_estimated`. Image spend records as L6 so key/team budgets 402
like chat. `frontier.images_default_model` defaults to `gpt-image-2.6-flare`.
Covered by `tests/unit/test_images.py`.

### Bill frontier ASR from usage or duration rates ([#2250](https://github.com/naveenreddyalka/daari/issues/2250))

<!-- tracking:#2250 -->
**Status:** Done (2026-11-20). `/v1/audio/transcriptions` frontier fallback
prices from upstream `usage` tokens when present, else audio duration ×
`pricing.models.*.usd_per_minute` (file-size estimate + `asr_cost_estimated`
event when duration is unknown). Catalog ships whisper-1 / gpt-transcribe
minute rates and gpt-4o-*-transcribe token + minute rates. Local ASR stays
$0; frontier spend decrements key/team budgets and cost headers. Covered by
`tests/unit/test_audio_transcriptions.py`.

### Honor tool_choice allowed_tools across Anthropic and local ([#2251](https://github.com/naveenreddyalka/daari/issues/2251))

<!-- tracking:#2251 -->
**Status:** Done (2026-11-20). Nested and flat OpenAI `allowed_tools`
`tool_choice` layouts parse; Anthropic and local OpenAI-compat paths filter
the declared tools list and map mode to `auto`/`any`/`tool` (local degrades
to `"auto"`/`"required"`). OpenAI frontier keeps verbatim passthrough. L0/L1
cache fingerprints include the allowed subset. Covered by
`tests/unit/test_allowed_tools.py`.

### Reject failed/cancelled previous_response_id chains ([#2255](https://github.com/naveenreddyalka/daari/issues/2255))

<!-- tracking:#2255 -->
**Status:** Done (2026-11-20). `POST /v1/responses` (and compact) return 400
when `previous_response_id` points at a `failed` or `cancelled` store row,
logging `responses.previous_response_rejected`. Completed priors stay
chainable even if a later failed sibling exists. Docs:
[clients-and-gateways.md](developer/concepts/clients-and-gateways.md).
Covered by `tests/unit/test_responses_failed_prior.py`.

### Declare Responses max_tool_calls via dropped_params ([#2256](https://github.com/naveenreddyalka/daari/issues/2256))

<!-- tracking:#2256 -->
**Status:** Done (2026-11-20). `max_tool_calls` is a first-class Responses
field on `ResponsesRequest` / `SamplingParams`; never forwarded on chat or
Anthropic bridges; always listed in `daari_meta.dropped_params` when set.
Docs: [clients-and-gateways.md](developer/concepts/clients-and-gateways.md),
[compare-litellm.md](developer/resources/compare-litellm.md). Covered by
`tests/unit/test_responses_max_tool_calls.py`.

### Claude Managed Agents self-hosted recipe ([#2257](https://github.com/naveenreddyalka/daari/issues/2257))

<!-- tracking:#2257 -->
**Status:** Done (2026-11-20). Setup guide for pointing self-hosted CMA
inference at daari's Anthropic facade; hermetic pin that
`metadata.user_id=cma-server` returns 2xx; `anthropic-managed-agents-*`
headers collected/logged and never rejected; doctor tip when the facade is
up (no partnership claim). Docs:
[claude-managed-agents.md](developer/guides/clients/claude-managed-agents.md).
Covered by `tests/unit/test_cma_gateway.py`.

### Promote LiteLLM LTS floor to 1.108.7 ([#2258](https://github.com/naveenreddyalka/daari/issues/2258))

<!-- tracking:#2258 -->
**Status:** Done (2026-11-20). Compare doc live LTS patch is **1.108.7**
(Responses `max_tool_calls` action-required + failed-turn
`previous_response_id` rebuild) with daari local-first answers; GA floor
stays **1.109.1**; disk-cache differentiator retained. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### MCP cancellation notifications ([#2265](https://github.com/naveenreddyalka/daari/issues/2265))

<!-- tracking:#2265 -->
**Status:** Done (2026-11-21). Ingress honors `notifications/cancelled` by
aborting the matching in-flight JSON-RPC `tools/call` (unknown/finished ids
ignored); egress emits best-effort `notifications/cancelled` on abort before
re-raising `CancelledError`. Events: `mcp.request_cancelled`,
`mcp.egress_cancelled`. Covered by `tests/unit/test_mcp_cancellation.py`.

### Settle spend for abandoned frontier streams ([#2266](https://github.com/naveenreddyalka/daari/issues/2266))

<!-- tracking:#2266 -->
**Status:** Done (2026-11-21). Client `aclose` mid-relay settles the usage
ledger from text already sent (`usage_estimated=True`,
`stream_abandon_settled` event) on OpenAI and Anthropic stream paths; local
tiers record request counts without frontier cost. Covered by
`tests/unit/test_stream_abandon_spend.py`.

### Session pins scoped by conversation prefix ([#2267](https://github.com/naveenreddyalka/daari/issues/2267))

<!-- tracking:#2267 -->
**Status:** Done (2026-11-21). Tool-result turns only replay a pin when
`prefix_hash` matches; pins are stored per prefix under the session/user key
so a shared session cannot clobber a parent loop; mismatch logs
`session_pin_prefix_mismatch`. Covered by
`tests/unit/test_session_affinity.py`.

### llama.cpp v1.0.0 local-tier guide refresh ([#2268](https://github.com/naveenreddyalka/daari/issues/2268))

<!-- tracking:#2268 -->
**Status:** Done (2026-11-21). Guide pins v1.0.0 with security opt-ins, TTS
(`drama-3` via `tts.base_url`), FP8 KV / MoE cache capacity notes, Ripple
cross-link; compare + landscape floors updated. Covered by
`tests/unit/test_llamacpp_local_tier_docs.py`.

### POST /v1/extractions OpenRouter twin ([#2271](https://github.com/naveenreddyalka/daari/issues/2271))

<!-- tracking:#2271 -->
**Status:** Done (2026-11-21). Extractions envelope (`fields`) with fail-closed
schema 400s; local systemone path (`daari_meta.tier=local`, `cost_usd=0`);
frontier OpenRouter `/api/alpha/extractions` with ledger spend; doctor tip.
Covered by `tests/unit/test_extractions.py` and
`tests/unit/test_doctor_extractions.py`.

### Bill refused or safeguard failover legs ([#2272](https://github.com/naveenreddyalka/daari/issues/2272))

<!-- tracking:#2272 -->
**Status:** Done (2026-11-22). Virtual-model and ordered frontier-pool walks
failover on `finish_reason` `refusal` / `content_filter` and add the discarded
L6 leg's `cost_usd` onto the serving attempt (local refused legs stay $0).
Spend ledger / `daari_meta` reflect the sum. Covered by
`tests/unit/test_refused_leg_spend.py`.

### Grafana panels for input/output cost USD ([#2273](https://github.com/naveenreddyalka/daari/issues/2273))

<!-- tracking:#2273 -->
**Status:** Done (2026-11-22). Overview dashboard + Helm copy add **Input /
output cost USD** (`increase` of `daari_cost_input_usd_total` /
`daari_cost_output_usd_total`); metrics guide cross-links the panel. Covered by
`tests/unit/test_grafana_cost_split_panels.py`.

### GPT-6.2 param_compat strip, floor, tools_transport ([#2374](https://github.com/naveenreddyalka/daari/issues/2374))

<!-- tracking:#2374 -->
**Status:** Done (2026-11-22). Builtin `_FRONTIER_PARAM_COMPAT` entries for
`gpt-6.2-astra` / `gpt-6.2-sol` strip `temperature` / `top_p` / `logprobs`,
floor `reasoning_effort=none` → `low`, and warn + log `frontier.tools_transport`
when tools hit chat completions (Responses-required). Covered by
`tests/unit/test_gpt_6_2_param_compat.py`.

### Promote LiteLLM LTS floor to 1.108.8 ([#2274](https://github.com/naveenreddyalka/daari/issues/2274))

<!-- tracking:#2274 -->
**Status:** Done (2026-11-22). Compare doc live LTS patch is **1.108.8**
(Azure Decisions, file-id ownership spelling, `mcp_all` scope grant) with
daari local-first answers; prior 1.108.x notes condensed; GA floor stays
**1.109.1**; 1.110-dev remains hold-for-stable. Covered by
`tests/unit/test_compare_litellm_1104.py`.

### MCP egress re-resolve secret:// tokens near use ([#2281](https://github.com/naveenreddyalka/daari/issues/2281))

<!-- tracking:#2281 -->
**Status:** Done (2026-11-22). Egress `_resolve_authorization` passes static
`server.token` through `current_secret()`; refresh failure fail-closed with
`mcp_credential_refresh_failed`; remint logs `mcp_credential_refreshed`.
Covered by `tests/unit/test_mcp_egress_secret_refresh.py`.

### Bill frontier OCR from pages processed ([#2282](https://github.com/naveenreddyalka/daari/issues/2282))

<!-- tracking:#2282 -->
**Status:** Done (2026-11-23). `/v1/ocr` frontier leg prices from
`usage_info.pages_processed` × `pricing.models.*.usd_per_page` (pages array
length fallback); catalog ships `mistral-ocr-latest` at $0.001/page (Mistral
list, checked 2026-11-23). Local and vision legs stay $0; frontier spend is
L6 so key/team budgets 402 like chat. Covered by `tests/unit/test_ocr.py`.

### OpenRouter reasoning object on chat/completions ([#2283](https://github.com/naveenreddyalka/daari/issues/2283))

<!-- tracking:#2283 -->
**Status:** Done (2026-11-23). `from_openai_body` maps OpenRouter `reasoning`
(`effort` / `max_tokens` / `enabled` / `exclude`); flat `reasoning_effort`
wins; `exclude` strips assistant `reasoning` on chat non-stream + stream while
usage stays; `reasoning.context` / `reasoning.mode` always in `dropped_params`.
Covered by `tests/unit/test_openrouter_reasoning_object.py`.

### Fable/Mythos 5.1+5.2 param_compat ([#2384](https://github.com/naveenreddyalka/daari/issues/2384))

<!-- tracking:#2384 -->
**Status:** Done (2026-11-23). Builtin `_FRONTIER_PARAM_COMPAT` for
`claude-fable-5-1` / `claude-fable-5-2` / `claude-mythos-5-2` strips
`temperature` / `top_p` / `top_k` (including defaults), floors effort `none` →
`low` without emitting `thinking.disabled`, maps budget thinking to adaptive +
effort, and degrades forced `tool_choice` any/tool → auto. Claude 5.5
none→disabled unchanged. Compare-litellm watch for pinning API version
`2026-10-21`. Covered by `tests/unit/test_fable_mythos_param_compat.py`.

### ZDR honesty for retention-required Claude models ([#2284](https://github.com/naveenreddyalka/daari/issues/2284))

<!-- tracking:#2284 -->
**Status:** Done (2026-11-23). Capability metadata marks Fable/Mythos 5.1/5.2 as
retention-required; `provider.zdr` against those models returns HTTP 400 unless
listed in `models.retention_authorized`; doctor tips zdr slots that conflict.
Covered by `tests/unit/test_zdr_retention_required.py`.

### Honor X-Daari-Deadline-Ms on OCR and image routes ([#2287](https://github.com/naveenreddyalka/daari/issues/2287))

<!-- tracking:#2287 -->
**Status:** Done (2026-11-24). `/v1/ocr` and `/v1/images/{generations,edits,variations}`
bind `X-Daari-Deadline-Ms` (wins) else `upstream.request_deadline_seconds`; spent
budget returns **504** `request_deadline_exceeded` without upstream HTTP.
Covered by `tests/unit/test_request_deadline.py` and `tests/unit/test_deadline_docs.py`.

### Prometheus counters for server-side tool fee spend ([#2288](https://github.com/naveenreddyalka/daari/issues/2288))

<!-- tracking:#2288 -->
**Status:** Done (2026-11-24). `daari_server_tool_cost_usd_total{tool}` + stats
`server_tool_cost_usd` accumulate frontier tool fees by `pricing.server_tools`
key on the same `_ledger_record` path as spend `tool_cost_usd`; zero-fee tools
omit. Covered by `tests/unit/test_server_tool_cost_metrics.py`.

### Grafana panel for budget reservation denials ([#2289](https://github.com/naveenreddyalka/daari/issues/2289))

<!-- tracking:#2289 -->
**Status:** Done (2026-11-24). Overview dashboard + Helm copy add **Budget
reservation denials** (`rate(daari_budget_reservation_denied_total[5m])`);
panel notes flat series when `budgets.reserve_in_flight` is off and the
`kind="budget_reservation"` rejects twin; metrics guide cross-links. Covered by
`tests/unit/test_grafana_dashboard.py`.

### Doctor tip for reserve_in_flight without USD windows ([#2290](https://github.com/naveenreddyalka/daari/issues/2290))

<!-- tracking:#2290 -->
**Status:** Done (2026-11-24). `daari doctor` optional tip
`budget_reserve_in_flight` when the flag is on and `_has_usd_budget_windows` is
false; quiet when the flag is off or USD windows exist. Covered by
`tests/unit/test_doctor_budget_reserve_in_flight.py`.

### Time-bounded catalog rates (effective_to + baseline) ([#2297](https://github.com/naveenreddyalka/daari/issues/2297))

<!-- tracking:#2297 -->
**Status:** Done (2026-11-25). Pricing entries accept optional `effective_to`
(ISO 8601 UTC) + `baseline` rate set; on/after the boundary cost resolution
bills baseline rates. Malformed windows keep top-level rates with a
rate-limited `pricing_effective_to_ignored` warning. `gpt-5.6` /
`gpt-5.6-sol` ship promo $4/$20 through 2026-11-30 and baseline $5/$30
(cached $0.50, 30m/12h writes 1.25×/2.5× baseline input; window corrected
in #2468 / #2393). Covered by `tests/unit/test_pricing_effective_to.py`.

### Preserve Responses output order / multi-reasoning (#2298) ([#2298](https://github.com/naveenreddyalka/daari/issues/2298))

<!-- tracking:#2298 -->
**Status:** Done (2026-11-25). Frontier Responses path carries ordered
`output_items` on `InternalResponse` (every reasoning with summary +
encrypted_content, every function_call, every message). Facade prefers
that list so interleaved agentic turns survive; `_conversation_after`
keeps each reasoning adjacent to the call it preceded. Flat chat-shaped
results unchanged. Covered by `tests/unit/test_responses_output_order.py`.

### Surface local-tier thinking (#2299) ([#2299](https://github.com/naveenreddyalka/daari/issues/2299))

<!-- tracking:#2299 -->
**Status:** Done (2026-11-25). `OllamaExecutor` captures `message.thinking`
and `OpenAICompatExecutor` captures `message.reasoning_content` into
`InternalResponse.reasoning_content`; stream deltas emit
`reasoning_content` (and OpenRouter `reasoning`). Chat completions,
Responses reasoning items, and Messages `thinking` blocks surface it;
cache keeps reasoning out of answer content. Covered by
`tests/unit/test_local_thinking_capture.py`.

### Grafana panel for stream_fallback_continue (#2304) ([#2304](https://github.com/naveenreddyalka/daari/issues/2304))

<!-- tracking:#2304 -->
**Status:** Done (2026-11-25). Overview dashboard + Helm copy add **Stream
fallback continue (midstream)**
(`rate(daari_stream_fallback_continue_total[5m])`); description notes
opt-in `routing.stream_fallback_continue` and distinguishes ordinary tier
fallback. Covered by `tests/unit/test_grafana_dashboard.py`.

### Per-key tool-name allowlist subset for mcp_servers ([#1288](https://github.com/naveenreddyalka/daari/issues/1288))

<!-- tracking:#1288 -->
**Status:** Done (2026-11-25). `mcp_policy.server_tools` /
`mcp_team_policies.<team>.server_tools` / virtual-key
`metadata.mcp.server_tools` map an `mcp_servers` id to tool-name globs;
effective catalog = server tools ∩ servers.allow/deny ∩ subset, empty list
fails closed, unset preserves prior behavior, key over team over global per
server. Honored on `/mcp` `tools/list` + `tools/call` (incl. aggregated
`{id}__{tool}` and coarse `mcp_<id>` stubs via `RequestMeta.mcp_server_tools`
→ egress `mcp_tool_denied`), Responses `type: mcp`, and Messages
`mcp_servers` / `mcp_toolset`. `daari keys create --mcp-server-tools
id=tool,tool`; `server_tools` counts as an MCP grant for
`require_key_access_defined`. Docs: [mcp.md](developer/guides/clients/mcp.md#per-server-tool-allowlists),
[config.md](developer/reference/config.md). Covered by
`tests/unit/test_mcp_policy.py`, `tests/integration/test_mcp_governance.py`,
`tests/unit/test_responses_server_side_mcp.py`,
`tests/unit/test_messages_server_side_mcp.py`, `tests/unit/test_virtual_keys.py`,
`tests/unit/test_mcp_server_tools_docs.py`.

### End-user inventory + per-user block / cap overrides (#1547) ([#1547](https://github.com/naveenreddyalka/daari/issues/1547))

<!-- tracking:#1547 -->
**Status:** Done (2026-11-25). `GET /v1/daari/users` (admin / master key)
pages the ledger-derived end-user inventory (`limit`/`offset`/`has_more`,
`blocked` and `user_id` filters) with per-user requests, `client_ids`,
`first_seen`/`last_seen`, and `spend.today_usd`/`lifetime_usd`.
`PATCH /v1/daari/users/{user_id}` sets `blocked` (+`reason`) and
`user_usd_cap`; both stores (`VirtualKeyStore` SQLite + Postgres, additive
`end_user_overrides` table) back it. Every inference facade that binds
`user` / `metadata.user_id` (chat, Responses, Messages, decisions, batches,
images, OCR, moderations, rerank, extractions) calls `reject_end_user`:
blocked → **403** `end_user_blocked`, cap over → **402** `budget_exceeded`
(`scope=user`, cross-key spend) replacing the key's `user_daily_usd_cap`.
CLI `daari users list|block|unblock|cap`. Audit `admin.users.*` /
`users.*`. Covered by `tests/unit/test_end_users.py` and
`tests/integration/test_gateway_flow.py`.

### GPT-5.6 / Sol promo window ends 2026-11-30 ([#2468](https://github.com/naveenreddyalka/daari/issues/2468))

<!-- tracking:#2468 -->
**Status:** Done (2026-11-25). `gpt-5.6` / `gpt-5.6-sol` `effective_to`
moves from 2026-11-21 to 2026-11-30 to match the live OpenAI Sol model card:
promo $4/$20 (cached $0.40) through Nov 29, baseline $5/$30 (cached $0.50)
on/after Nov 30. Clock-dependent catalog tests now pin `now`. Covered by
`tests/unit/test_pricing_effective_to.py`.


### Hot-reload Settings from config.yaml ([#1234](https://github.com/naveenreddyalka/daari/issues/1234))

<!-- tracking:#1234 -->
**Status:** Done (2026-11-25). `POST /v1/daari/reload-config` (admin /
master-key gate shared with `PATCH /v1/daari/config`) re-reads
`config.yaml` + profile + env, live-applies the safe editor subset through
the shared `apply_live_config` path, and returns `{ok, changed_keys,
requires_restart}`; unsafe keys (bind, TLS, backends, stores) are reported,
never swapped. Invalid YAML / schema / `secret://` failures → **400** with
prior settings kept. Clears ephemeral PATCH overrides, records
`config.reload` audit. Unix `SIGHUP` on `daari serve` runs the same path
(`server.sighup_reload`, default on; no-op on Windows / non-main-thread
loops); `serve` re-applies CLI flags on reload. Covered by
`tests/unit/test_config_hot_reload.py` and
`tests/integration/test_gateway_flow.py`.

### Named guardrail profiles bindable per key/team ([#1548](https://github.com/naveenreddyalka/daari/issues/1548))

<!-- tracking:#1548 -->
**Status:** Done (2026-11-25). `guardrails.profiles.<name>` reuses the
`GuardrailSettings` shape (`enabled` defaults true inside a profile; nesting
rejected). Keys/teams bind via `metadata.guardrail_profile`
(`daari keys create|update|team-create|team-update --guardrail-profile`, SSO
`key_mappings.*.guardrail_profile`); router resolves key → team → global per
request on chat, Anthropic, and Responses paths, including buffered /
incremental streams. Unknown names exit 1 on the CLI and fail Settings
validation for SSO mappings; a missing profile at request time keeps the global
engine and logs `guardrail_profile_unknown`. `policy_sync` distributes
`guardrails.profiles`. Covered by `tests/unit/test_guardrail_profiles.py` and
`tests/integration/test_gateway_flow.py::test_guardrail_profiles_bound_per_key_and_team`.

### Claude Opus 4.5 deprecation lifecycle (retires 2027-01-22 → Opus 5.5) ([#2439](https://github.com/naveenreddyalka/daari/issues/2439))

<!-- tracking:#2439 -->
**Status:** Done (2026-11-25). `_DEFAULT_MODEL_LIFECYCLE` pins
`claude-opus-4-5` / `claude-opus-4-5-20251101` as `deprecated`
(`deprecated_at` 2026-11-23, `retires_at` 2027-01-22, `migrate_to`
`claude-opus-5-5`) from the Anthropic 2026-11-23 release notes. Lifecycle
fields carry `migrate_to` onto OpenAI (`shutdown_date`) and Anthropic
(`retires_at`) `/v1/models` cards; Chat/Messages/Responses serve with
`daari_meta.warning=model_deprecated` even with an empty operator
`models.lifecycle`; on/after the cutover default `models.reject_retired`
returns 410. New `models.lifecycle_as_of` operator clock (YYYY-MM-DD) for
staged cutovers / hermetic tests. Doctor `model_lifecycle` tip names
shutdown + `migrate_to`. Docs: config, doctor-health, compare-litellm.
Covered by `tests/unit/test_opus_45_lifecycle.py`.
### Gemini 4 Carbon / Argon intro window through 2026-11-30 ([#2469](https://github.com/naveenreddyalka/daari/issues/2469))

<!-- tracking:#2469 -->
**Status:** Done (2026-11-25). `gemini-4-carbon` / `gemini-4-argon` ship
the introductory $2/$10 (cached $0.10) with `effective_to: 2026-12-01` and
a `baseline` of list $4/$20 (cached $0.20), so turns before Dec 1 UTC no
longer bill 2× list. `models/`-prefixed ids resolve the same window. Covered
by `tests/unit/test_pricing_effective_to.py`.

### Promote LiteLLM floor to 1.111.0 GA + 1.108.17 LTS ([#2465](https://github.com/naveenreddyalka/daari/issues/2465), [#2442](https://github.com/naveenreddyalka/daari/issues/2442), [#2362](https://github.com/naveenreddyalka/daari/issues/2362), [#2349](https://github.com/naveenreddyalka/daari/issues/2349), [#2324](https://github.com/naveenreddyalka/daari/issues/2324))

<!-- tracking:#2465 -->
Also closes #2442, #2362, #2349, #2324 (superseded floors folded in).
**Status:** Done (2026-11-25). `compare-litellm.md` stable comparison floor
is **1.111.0 GA** (2026-11-25; per-model TPM/RPM maps vs `rate_limit.models`
/ `model_rpd`, attribute access groups as an honest gap, customer portal
non-goal, native `/v1/messages`, refused-leg + seconds billing, prefix-scoped
pins) with the 1.111.0-rc.1 watch folded in (Customer Management,
performance alerts / `rate_limited_by` vs `X-RateLimit-Scope`, Hydrogen,
Web IQ `/v1/search` N/A, non-root image = `USER daari`). New **1.110.0 GA
(history)** section: Rust-only router + deleted Python core (pure-Python /
pdb positioning), SpendLogs ledger default vs SQLite ledger, FIPS watch row,
Skills Hub, deprecation alerts vs lifecycle catalog, Redis v2 removal;
matrix gains Router core / Spend accounting / FIPS rows. Live LTS patch is
**1.108.17** (2026-11-24) with 1.108.16 (DCR opt-in, `anthropic-version`
sampling, Gradium / Gnani / Perplexity / `gemini-decision-1` non-goals),
1.108.11, and 1.108.10 (wildcard `base_model` pricing vs
`matching_model_key`, PDF-URL async) notes retained. `compare.md` LTS line
updated. Covered by `tests/unit/test_compare_litellm_1104.py`.
### Cache: never store truncated, paused, or refused turns ([#2330](https://github.com/naveenreddyalka/daari/issues/2330))

<!-- tracking:#2330 -->
**Status:** Done (2026-11-25). One `_cacheable_turn()` gate
(`is_cacheable_finish_reason`) now fronts every L0 / L1 / agent-prefix / org
put — non-stream, chat stream, and `/v1/messages` stream. Turns ending in
`length` / `max_tokens`, `pause_turn`, `refusal`, or `content_filter` are served
with their honest finish reason but never cached, so an identical repeat
re-executes instead of replaying a truncated answer as `stop`. Non-stream
Ollama `done_reason=length` now surfaces as `finish_reason=length` so the gate
can see local truncation. `tool_calls` finishes unchanged (#2234). Docs:
caching-and-trust. Covered by `tests/unit/test_cache_finish_reason_gate.py`
and `tests/integration/test_gateway_flow.py`.
### Observability: Prometheus and stats for OpenAI regional processing 1.10× uplift by region ([#2323](https://github.com/naveenreddyalka/daari/issues/2323))

<!-- tracking:#2323 -->
**Status:** Done (2026-11-25). `_ledger_record` calls
`metrics.record_regional_processing(region, uplift_usd)` on every L6 settle
where `regional_processing_factor(region_pin, served_model)` returns 1.10
(residency pin `us`/`eu`/`au`/`in`/`jp`/`ca`/`sg`/`kr`/`gb`/`ae` on a
post-2026-03-05 OpenAI model); `uplift_usd` is `billed - billed / 1.10`, so
provider-reported and daari-priced totals attribute the same surcharge share.
Unpinned, pre-cutoff, non-OpenAI, and local serves never increment. Exposed as
`daari_regional_processing_applied_total{region}` /
`daari_regional_processing_uplift_usd_total{region}` (HELP/TYPE always
emitted; label series only once recorded) and as region → count / USD maps
`regional_processing_applied` / `regional_processing_uplift_usd` on
`GET /v1/daari/stats` (team-scoped stats zero them). No new dependencies.
Docs: metrics-prometheus, traces-stats. Covered by
`tests/unit/test_regional_uplift_metrics.py`.

### Observability: Prometheus and stats counters for frontier binding outcomes ([#2316](https://github.com/naveenreddyalka/daari/issues/2316))

<!-- tracking:#2316 -->
**Status:** Done (2026-11-25). `daari_frontier_binding_total{source,outcome}`
(and `frontier_binding` `"<source>:<outcome>"` map on `GET /v1/daari/stats`)
counts team/key BYOK bindings where `FrontierPool` consumes them:
`signed` per L6 attempt signed with the bound credential, `pin_unmatched`
when `frontier_pool` names no configured slot, `unresolvable` when the
`secret://` ref fails or resolves empty. `source` (`key` | `team`) is stamped
on `RequestMeta.frontier_api_key_source` / `frontier_pool_source` by
`apply_auth_claims_to_meta`; global-key traffic never increments; fixed enum
labels, emits `0` when unused; the 502 fail-closed contract is unchanged.
`daari.auth.frontier_binding.record_frontier_binding(metrics, outcome=, source=)`
is the shared sink for chat / Responses / Messages today and the L6 modality
doors (#2313) once they bind. Covered by
`tests/unit/test_frontier_binding_metrics.py`.

### Analytics reconcile excludes tenant-credential spend ([#2315](https://github.com/naveenreddyalka/daari/issues/2315))

<!-- tracking:#2315 -->
**Status:** Done (2026-11-25). `daari spend reconcile` compares only rows
whose `credential_source` is `global` (or legacy empty) against the operator's
Anthropic analytics totals, so team/key BYOK spend billed to another org no
longer inflates drift. `ReconcileResult.excluded` (rows / USD / tokens /
by-source) and a CLI summary line report what was left out; `--credential
global|team|key|all` picks the scope. Ships the minimal `credential_source`
ledger column (SQLite + Postgres migration, `SpendContext`, router L6 record
site via `RequestMeta.frontier_credential_source`, key over team) that #2314
also defines. Drift math unchanged for global-only ledgers. Covered by
`tests/unit/test_analytics_reconcile.py` and
`tests/unit/test_spend_credential_source.py`.

### Team/key BYOK signs modality + passthrough L6 doors ([#2313](https://github.com/naveenreddyalka/daari/issues/2313))

<!-- tracking:#2313 -->
**Status:** Done (2026-11-25). `resolve_l6_targets()` takes a `FrontierBinding`
(`frontier_binding_from_request()` derives it from auth claims with the same
key-over-team precedence as chat): a bound `frontier_api_key` replaces
`slot.pick_key()`, a bound `frontier_pool` filters to the named slot, and an
unknown pin or unresolvable ref raises `FrontierBindingError`, which images
(generations/edits/variations), ASR frontier fallback, OCR, moderations,
rerank, and decisions surface as 502 `frontier_binding_error` — never a silent
fallback to the global key. Unbound requests are byte-for-byte unchanged.
Extractions (#2412) can reuse the same helper. Docs: virtual-keys guide.
Covered by `tests/unit/test_team_frontier_byok_doors.py`.
### Observability: Prometheus and stats counters for Responses truncation auto and rejected ([#2306](https://github.com/naveenreddyalka/daari/issues/2306))

<!-- tracking:#2306 -->
**Status:** Done (2026-11-25). `apply_responses_truncation` records
`responses_truncation_auto` (+ `responses_truncation_tokens_dropped`,
`tokens_before - tokens_after`) when `truncation: "auto"` actually compacts,
and `responses_truncation_rejected` on every `context_length_exceeded` 400
(omitted / `disabled`, or `auto` that still cannot fit). Exposed on
`GET /v1/daari/stats` and as `daari_responses_truncation_auto_total` /
`daari_responses_truncation_rejected_total` /
`daari_responses_truncation_tokens_dropped_total` (emitted at 0 when unused;
team-scoped stats zero them like compact-to-fit). HTTP contract unchanged.
Docs: metrics-prometheus, traces-stats. Covered by
`tests/unit/test_responses_truncation.py` and `tests/unit/test_prometheus.py`.

### Spend rows record credential source + frontier slot (team BYOK invoices) ([#2314](https://github.com/naveenreddyalka/daari/issues/2314))

<!-- tracking:#2314 -->
**Status:** Done (2026-11-25). `spend_requests` gains additive
`credential_source` (`global` | `team` | `key`; empty off-frontier and on
pre-migration rows) and `frontier_slot_id` columns on SQLite (`_migrate()`)
and Postgres (`ADD COLUMN IF NOT EXISTS`). `FrontierPool` stamps the winning
slot + signing credential on `daari_meta` and the request's `SpendContext`
(key-over-team precedence via `binding_credential_source`, mirrored from
`effective_binding`); router L6 record sites copy them onto every billed row,
including relayed streams. `daari_meta.credential_source` /
`frontier_slot_id` surface on frontier-served replies. Export/CSV, `--group-by
credential_source,frontier_slot_id`, and a **frontier spend by credential**
rollup in `daari report` / `GET /v1/daari/report`
(`frontier_credential_spend`) expose the split. Docs: chargeback guide.
Covered by `tests/unit/test_spend_credential_source.py`.

### Cost-true multi_agent nested usage per declared subagent model ([#1553](https://github.com/naveenreddyalka/daari/issues/1553))

<!-- tracking:#1553 -->
**Status:** Done (2026-11-25). `nested_agent_usages` copies a subagent's
declared `model` (aliases `model_id`, `agent.model`, and per-output-item
`agent.model`) onto each row. New `pricing.multi_agent_cost_breakdown` bills
every nested row that carries tokens at its own `resolve_price` rate (parent
model when undeclared) and the parent remainder — plus cached-read /
cache-write dims — at the parent rate, with service-tier / residency / speed
multipliers on all rows; each priced row gets `cost_usd`. `_ledger_record`
uses it on the catalog-billed L6 path (provider `usage.cost` still wins), so
`daari_meta.cost_usd` / `cost_input_usd` / `cost_output_usd`, cost headers,
budgets, and the spend ledger agree. #1500 undercount-sum metering is
unchanged. Docs: budgets-frontier (Responses multi_agent subagent pricing),
compare-litellm. Covered by `tests/unit/test_responses_multi_agent.py` and
`tests/unit/test_token_accounting.py`.

### Bounded + paginated report clients/users rollups ([#1552](https://github.com/naveenreddyalka/daari/issues/1552))

<!-- tracking:#1552 -->
**Status:** Done (2026-11-25). `UsageLedger.by_client` / `by_user` (SQLite and
Postgres) take `limit` (default 100, max 500; `None` = every row for
in-process team totals) and `offset`, sorted by requests desc.
`GET /v1/daari/report` accepts `clients_limit` / `clients_offset` /
`users_limit` / `users_offset` and returns `clients_total` / `clients_limit` /
`clients_offset` / `clients_has_more` plus the `users_*` twins (same meta
shape as keys/teams inventories); `teams` and `totals` still roll up every
row, and team-scoped totals count only that team's clients. Docs: http-api
(`## Report rollups`), savings-report. Covered by
`tests/unit/test_report_rollup_pagination.py` and
`tests/integration/test_gateway_flow.py`.

### Observability: Prometheus and stats counters for Anthropic auto_caching applied vs client-preserved ([#2322](https://github.com/naveenreddyalka/daari/issues/2322))

<!-- tracking:#2322 -->
**Status:** Done (2026-11-25). `to_anthropic_payload` takes an optional
`metrics` hook (wired from `FrontierExecutor.metrics`) and records
`auto_caching_applied` when `frontier.auto_caching` injects top-level
`cache_control` on an Anthropic L6 hop, or `auto_caching_client_preserved`
when a caller-supplied top-level `cache_control` is forwarded verbatim (dial
on or off). Non-Anthropic executors never build the Anthropic body, so they
increment neither. Exposed on `GET /v1/daari/stats` and as
`daari_auto_caching_applied_total` /
`daari_auto_caching_client_preserved_total` (emitted at 0 when unused;
team-scoped stats zero them like compact-to-fit). HELP text names both
outcomes. No wire-shape change. Docs: metrics-prometheus, traces-stats.
Covered by `tests/unit/test_anthropic_auto_caching.py` and
`tests/unit/test_prometheus.py`.

### Doctor tip for frontier.auto_caching without an Anthropic L6 slot ([#2321](https://github.com/naveenreddyalka/daari/issues/2321))

<!-- tracking:#2321 -->
**Status:** Done (2026-11-25). `daari doctor` optional tip
`frontier_auto_caching` when the flag is on and no L6 slot is Anthropic-shaped
(`infer_frontier_kind` on the scalar provider or pool entry `id`/`base_url`);
quiet when the flag is off or an Anthropic slot exists. Docs: doctor-health,
budgets-frontier. Covered by `tests/unit/test_doctor_frontier_auto_caching.py`.


### vLLM 0.34.0 local-tier guide refresh ([#2333](https://github.com/naveenreddyalka/daari/issues/2333))

<!-- tracking:#2333 -->
**Status:** Done (2026-11-26). `vllm-local-tier.md` gains 0.34.0 upgrade notes
(V1 runner removed, block-size 64, extensible KV / gpu_memory_utilization 1.0
opt-outs, ROCm 7.2 dropped, huggingface_hub ≥2); ASR guide names
Nemotron-3.5-Transcribe and Canary-1B-v2; Ollama Ripple recipe notes vLLM
0.34+ as a serving alternative. ≥0.32.0 security floor unchanged. Covered by
`tests/unit/test_vllm_local_tier_docs.py`.

### Doctor tip when upstream.retry.failover_on_http_5xx is on ([#2336](https://github.com/naveenreddyalka/daari/issues/2336))

<!-- tracking:#2336 -->
**Status:** Done (2026-11-26). Optional tip when
`upstream.retry.failover_on_http_5xx` is true — any HTTP 500–599 (incl.
501/522) burns retries; quiet when the dial is off (default). Covered by
`tests/unit/test_doctor_failover_on_http_5xx.py`.

### Frontier streamed legs surface honest finish_reason ([#2331](https://github.com/naveenreddyalka/daari/issues/2331))

<!-- tracking:#2331 -->
**Status:** Done (2026-11-26). `FrontierExecutor.stream` yields a typed
`{finish_reason}` terminal event for Anthropic `message_delta.stop_reason`,
OpenAI chat `choices[].finish_reason`, and Responses
`incomplete_details.reason` (`max_output_tokens` → `length`). The L6 relay
and mid-stream continue hop call `resolve_stream_finish_reason` instead of
hardcoding `stop`. Covered by `tests/unit/test_stream_frontier_finish_reason.py`
and gateway-flow fixtures for chat + Messages.
### Responses status incomplete with incomplete_details ([#2332](https://github.com/naveenreddyalka/daari/issues/2332))

<!-- tracking:#2332 -->
**Status:** Done (2026-11-26). `/v1/responses` maps `finish_reason`
`length`/`max_tokens` → `status: incomplete` +
`incomplete_details.reason=max_output_tokens`, and `content_filter`/`refusal`
→ `content_filter`. Non-stream, stream (`response.incomplete`), and GET
replay all carry it; completed turns stay byte-identical aside from the
new fields. Incomplete is terminal for cancel/lease; chaining still
allowed (not in the failed/cancelled refuse set — see #2255 for failed).
Covered by `tests/unit/test_responses_incomplete_status.py`.

### Claude text-watermark sampling caveat ([#2340](https://github.com/naveenreddyalka/daari/issues/2340))

<!-- tracking:#2340 -->
**Status:** Done (2026-11-27). Claude Code guide lists Opus 4.6, Opus 4.5,
Opus 3, Sonnet 4.6, Sonnet 4.5, and Haiku 4.5: omit `temperature` / `top_p` /
`top_k` when a detectable mark is required. daari does not inject those knobs
on client legs; client-supplied values are passed through and may drop the
mark. daari does not ship watermark detection; Compliance API / detector
access is Anthropic-side. Docs:
[claude-code.md](developer/guides/clients/claude-code.md#text-watermark-sampling).
Covered by `tests/unit/test_claude_watermark_docs.py`.

### OpenRouter HF Inference Providers and scoped management keys ([#2339](https://github.com/naveenreddyalka/daari/issues/2339))

<!-- tracking:#2339 -->
**Status:** Done (2026-11-27). `compare-openrouter.md` notes that Hugging Face
Inference Providers chat routing now goes through OpenRouter (optional L6
`base_url`; local tiers unchanged; `X-HF-Session-Id` affinity is the existing
session pin, not a new feature) and that scoped management keys are an
OpenRouter control-plane strength. The on-box counterpart is virtual keys,
team BYOK, and grants — not a clone of OpenRouter management keys. daari does
not broker HF Inference Providers. The compare index one-liner points at the
same page. Covered by
`tests/unit/test_compare_openrouter_hf_management_keys.py`.

### Observability: Prometheus and stats for finish_reason and stop_reason outcomes ([#2338](https://github.com/naveenreddyalka/daari/issues/2338))

<!-- tracking:#2338 -->
**Status:** Done (2026-11-27). `daari_finish_reason_total{reason}` (and
`finish_reason` reason → count on `GET /v1/daari/stats` / `daari stats`)
counts each turn the router settles on chat, messages, and responses.
`reason` is `stop`, `tool_calls`, `length`, `pause_turn`, `refusal`,
`content_filter`, or `other`. Anthropic `stop_reason` aliases collapse onto
the same labels (`end_turn` / `stop_sequence` → `stop`, `max_tokens` →
`length`, `tool_use` → `tool_calls`) so truncation, pause, and refusal stay
distinct from a finished turn. Unknown tokens bucket as `other`. Recorded in
`route()` for non-stream and on the stream terminal (`stream_openai_chunks`
for chat and responses, `message_delta` for messages). Aborted streams that
never emit a terminal do not increment. Emits `0` unlabeled until the first
settled turn; team-scoped stats zero the map. Wire-format mapping and
Responses `incomplete` status are unchanged. Docs: metrics-prometheus,
traces-stats. Covered by `tests/unit/test_finish_reason_metrics.py`.


### Web UI inventory pagination and report.users ([#1551](https://github.com/naveenreddyalka/daari/issues/1551))

<!-- tracking:#1551 -->
**Status:** Done (2026-11-27). The same-box console follows `has_more` on
`GET /v1/daari/keys` and `/teams` (`limit=50`, offset, 20-page cap) and shows
`total` when the page meta includes it. The report panel renders
`report.users` (client, user, requests, savings) with an empty state when the
array is absent. Covered by `packages/web-ui/test/dashboard.test.js`.



### Successor model and deprecation exposure ([#2346](https://github.com/naveenreddyalka/daari/issues/2346))

<!-- tracking:#2346 -->
**Status:** Done (2026-11-27). Lifecycle rows accept optional `successor_model`
and `deprecation_source` (unknown keys still kept). Doctor `model_lifecycle`
names `successor: …` when one is known. `GET /v1/daari/report` and
`daari report` include a `deprecations` section: models with a lifecycle date
and ledger traffic, request counts split by key and team, plus date, source,
and successor. Reject/degrade behavior is unchanged. Covered by
`tests/unit/test_deprecation_exposure.py`.



### Per-key/team zero_retention ([#2347](https://github.com/naveenreddyalka/daari/issues/2347))

<!-- tracking:#2347 -->
**Status:** Done (2026-11-27). Keys and teams accept metadata `zero_retention: true`.
Either side true enforces (a key cannot loosen a team). Those tenants get
Responses `store: false` even when the request asks to store, so
`previous_response_id` chains return the existing not-found 400. L0, org,
semantic, and agent-prefix cache puts are skipped; reads are unchanged.
Doctor `zero_retention` reports how many keys and teams have the dial on.
Covered by `tests/unit/test_zero_retention.py`.



### HTTP 5xx failover counters by status ([#2337](https://github.com/naveenreddyalka/daari/issues/2337))

<!-- tracking:#2337 -->
**Status:** Done (2026-11-27). `daari_http_5xx_failover_total{status}` and
stats `http_5xx_failover` count retries taken only because
`upstream.retry.failover_on_http_5xx` made a 5xx outside the default
RETRYABLE_STATUS set retryable (501/522). Default-set retries (503) stay on
`upstream_retries` only. Covered by `tests/unit/test_upstream_retry.py`.


### rate_limited_by on every 429 ([#2361](https://github.com/naveenreddyalka/daari/issues/2361))

<!-- tracking:#2361 -->
**Status:** Done (2026-11-27). Hard RPM/TPM/RPD/TPD denials, MCP server
ceilings, concurrency 503s, and invalid-key throttle/lockout 429s emit
`rate_limited_by` and `X-Daari-Rate-Limited-By` with enum-like values
(`key_rpm`, `team_tpm`, `mcp_server_rpm`, `concurrency`, `key_lockout`, …).
Existing `Retry-After` / `X-RateLimit-*` unchanged. compare-litellm names
the header next to LiteLLM's. Covered by `tests/unit/test_rate_limited_by.py`.

### On-box performance spike alerts ([#2360](https://github.com/naveenreddyalka/daari/issues/2360))

<!-- tracking:#2360 -->
**Status:** Done (2026-11-27). The last 24h is compared with the prior 7 days
for frontier spend, request count, p95 latency, and 5xx rate. Spikes only.
`alerts.performance_enabled` defaults on; an empty webhook URL lists open
alerts on `daari report` without a POST. A signed webhook and
`daari_performance_alerts_total{kind}` fire once per resource, kind, and UTC
day. Covered by `tests/unit/test_performance_alerts.py`.

### Long tool-name governance fence ([#2369](https://github.com/naveenreddyalka/daari/issues/2369))

<!-- tracking:#2369 -->
**Status:** Done (2026-11-28). Hermetic tests prove MCP allow/deny,
`server_tools`, chat `allowed_tools`, and Messages bridge match full tool
names longer than 64 chars (no truncate / fail-open). Granted long names
round-trip on the local tier. compare-litellm cites LiteLLM #47434/#52717.
Covered by `tests/unit/test_long_tool_name_governance.py`.

### GPT-6.2 chat-leg system→developer prompt cache ([#2385](https://github.com/naveenreddyalka/daari/issues/2385))

<!-- tracking:#2385 -->
**Status:** Done (2026-11-29). `/chat/completions` (and Messages→OpenAI
bridge) converts leading `system` to `developer` for GPT-6.2 via
`FrontierParamCompat.system_as_developer` (operator-overridable). Composes
with sampler strips. Covered by
`tests/unit/test_gpt_6_2_chat_system_as_developer.py`.

### Background Responses completion_window discounts ([#2377](https://github.com/naveenreddyalka/daari/issues/2377))

<!-- tracking:#2377 -->
**Status:** Done (2026-11-29). Responses `background: true` with
`completion_window` `2h` / `8h` bills **0.70×** / **0.60×** Standard via
`background_completion_window_factor`. GPT-6.2 `service_tier: flex` clears with
`flex_unsupported_use_background`. Spend rows + `daari report --group-by
completion_window` surface the window. Covered by
`tests/unit/test_background_completion_window.py`.

### MCP Events Extension relay SEP-3415 ([#2368](https://github.com/naveenreddyalka/daari/issues/2368))

<!-- tracking:#2368 -->
**Status:** Done (2026-11-28). Egress `initialize` caches
`capabilities.extensions`; ingress advertises
`io.modelcontextprotocol/events` only when a bound egress server does.
`events/list` and `events/poll` relay with opaque cursors and
`mcp_events_*` audit events; grant fail-closed returns empty catalogs.
`events/stream` / `events/subscribe` return not-supported; unknown methods
stay `-32601`. Covered by `tests/unit/test_mcp_events_sep3415.py`.

### GPT-6.2 Astra and Sol catalog rates ([#2367](https://github.com/naveenreddyalka/daari/issues/2367))

<!-- tracking:#2367 -->
**Status:** Done (2026-11-28). `_DEFAULT_MODEL_PRICES` pins `gpt-6.2-astra`
($8/$40, cached $0.40, writes $10/$20; ≥272K → $16/$60) and `gpt-6.2-sol`
($2/$10, cached $0.10, writes $2.50/$5; ≥272K → $4/$15). Capabilities match
the GPT-6 family (tools, JSON, vision, audio, long_context). 12h prompt-cache
TTL bills `cache_write_12h_per_1m`. Covered by
`tests/unit/test_gpt_6_2_pricing.py`.

### GPT-6.2 store:false prompt-cache placement ([#2376](https://github.com/naveenreddyalka/daari/issues/2376))

<!-- tracking:#2376 -->
**Status:** Done (2026-11-28). L6 Responses payloads for GPT-6.2+ with
hardcoded `store: false` emit leading system text as the first `input`
item with `role: "developer"` (Chat/Messages bridges included). Distinct
per-turn `instructions` stay top-level so continuations do not double-bill
the stable prefix. Covered by
`tests/unit/test_gpt_6_2_prompt_cache_placement.py`.

### GPT-6.2 Ultrafast allowlist + 3× promo ([#2375](https://github.com/naveenreddyalka/daari/issues/2375))

<!-- tracking:#2375 -->
**Status:** Done (2026-11-28). `_ULTRAFAST_MODELS` includes `gpt-6.2-astra` /
`gpt-6.2-sol`; Astra-class EU pins still clear with
`ultrafast_eu_unsupported`. GPT-6.2 Ultrafast bills **3×** Standard before
2027-03-01 PT (via `speed_lifecycle_as_of` / `now`), then **6×** list.
`/v1/models` cards advertise `service_tier.ultrafast` only for allowlisted
ids (`eu_supported` false for Astra). Covered by
`tests/unit/test_gpt_6_2_ultrafast.py`.

### Gemini 4 Hydrogen catalog ([#2359](https://github.com/naveenreddyalka/daari/issues/2359))

<!-- tracking:#2359 -->
**Status:** Done (2026-11-27). `_DEFAULT_MODEL_PRICES` includes
`gemini-4-hydrogen` at $1.50 / $7.50 with cache read $0.075. The longer key
wins over a `gemini-4` prefix. Capabilities match Carbon/Argon (tools, JSON,
vision, audio, 1M). `reasoning_effort=xhigh` is accepted and forwarded;
local Ollama think still omits it. Priority on this id bills 1.8×; flex
stays 0.5×. Covered by `tests/unit/test_gemini_4_hydrogen.py`.

### Typed overload envelopes ([#2348](https://github.com/naveenreddyalka/daari/issues/2348))

<!-- tracking:#2348 -->
**Status:** Done (2026-11-27). When routing exhausts on HTTP 429 or 529,
OpenAI-shaped routes return 503 `error.type=server_is_overloaded` and
`/v1/messages` returns 529 `error.type=overloaded_error`, both with
`Retry-After` (upstream value, else 1s). Other failures stay
`Routing failed:`. Terminal overload on a stream emits the same typed frame
before close. Messages still go through `safe_detail`. Covered by
`tests/unit/test_overload_envelopes.py`.


### Scope POST /introspect to self for virtual keys ([#2386](https://github.com/naveenreddyalka/daari/issues/2386))

<!-- tracking:#2386 -->
**Status:** Done (2026-11-29). Virtual-key callers of `POST /introspect` may
only self-introspect; cross-key and master-token probes return
`{"active": false}` and write `auth.introspect_denied` (caller `key_id`, no
token material). Master callers keep full introspection. Compare-litellm cites
litellm#52838/#52925. Covered by `tests/unit/test_introspect.py`.

### Fence no-duplicate stream delivery ([#2387](https://github.com/naveenreddyalka/daari/issues/2387))

<!-- tracking:#2387 -->
**Status:** Done (2026-11-29). Hermetic fences prove local mid-die + later tier
never duplicates buffered deltas (continue ON = once-then-continue; OFF =
buffer discarded), frontier prefetch death keeps partials + `stream_incomplete`
with one upstream call, and midstream-continue L6 hop failure fails closed.
Compare-litellm cites litellm#52461/#52616. Covered by
`tests/unit/test_stream_fallback_continue.py` and
`tests/unit/test_stream_incomplete.py`.

### Deferred tool schema protocol ([#2392](https://github.com/naveenreddyalka/daari/issues/2392))

<!-- tracking:#2392 -->
**Status:** Done (2026-11-29). Responses + Messages honor `defer_loading` and
`tool_search` / `openrouter:tool_search` / `tool_search_tool_regex` aliases:
deferred schemas are withheld until search loads them. `deferred_tools.scope`
accepts `all|mcp`; `client` returns 400. MCP grants filter the deferred
catalog. Chat Completions lists `defer_loading` / `deferred_tools` in
`dropped_params` (no silent bridge). Docs note OpenRouter/Gemini parity;
Interactions Genie stays watch. Covered by
`tests/unit/test_deferred_tools.py` and gateway flow integration.

### Sol promo end-date honesty ([#2393](https://github.com/naveenreddyalka/daari/issues/2393))

<!-- tracking:#2393 -->
**Status:** Done (2026-11-29). Ops/docs pin OpenAI's official Sol promo end
**2026-11-30** (not the stale community 2026-11-21). Catalog stays at promo
$4/$20 with `effective_to: 2026-11-30` (no early flip). Hermetic pin test
guards settings/budgets/enterprise/compare. Covered by
`tests/unit/test_sol_promo_end_date.py`.

### GPT-Live-1.1 catalog duration rates ([#2394](https://github.com/naveenreddyalka/daari/issues/2394))

<!-- tracking:#2394 -->
**Status:** Done (2026-11-30). `_DEFAULT_MODEL_PRICES` pins `gpt-live-1.1` and
`gpt-live-1` at $0.05/min active and $0.02/min standby (`billing_unit:
per_minute`). `/v1/models` marks Live audio in/out with `live_route: false`
(no `/v1/live` proxy). Docs note Live WS remains watch and backend tokens bill
separately. Covered by `tests/unit/test_gpt_live_pricing.py`.

### Exhausted-key discovery stays open ([#2395](https://github.com/naveenreddyalka/daari/issues/2395))

<!-- tracking:#2395 -->
**Status:** Done (2026-11-30). Virtual keys past hard USD windows still get 200
on `GET /v1/models` and `POST /v1/messages/count_tokens` while chat/Messages
402. Immune to litellm#51675 / 1.112-dev. Covered by
`tests/unit/test_exhausted_key_discovery.py`.

### Messages catalog rates with forwarded Anthropic credentials ([#2396](https://github.com/naveenreddyalka/daari/issues/2396))

<!-- tracking:#2396 -->
**Status:** Done (2026-11-30). Hermetic fence: Messages + key BYOK Anthropic
credential still bills `_DEFAULT_MODEL_PRICES` / `cost_usd` (not silent $0);
budget windows advance; unknown catalog ids use the flat fallback. compare-litellm
notes immunity to litellm#52313. Covered by
`tests/unit/test_messages_forwarded_credential_catalog_rates.py`.

### Responses previous_response_id server-tool replay fence ([#2402](https://github.com/naveenreddyalka/daari/issues/2402))

<!-- tracking:#2402 -->
**Status:** Done (2026-12-01). Prove `previous_response_id` follow-ups never
replay undeclared `server_tool_use` / tool-search / `web_search_call` blocks
after a web_search-escalated Responses turn (litellm #50821 / 1.108.14 LTS
class). compare-litellm notes immunity. Covered by
`tests/unit/test_responses_server_tool_replay.py`.

### Refuse previous_response_id on chat and Messages ([#2420](https://github.com/naveenreddyalka/daari/issues/2420))

<!-- tracking:#2420 -->
**Status:** Done (2026-11-30). `POST /v1/chat/completions` and `POST /v1/messages`
return 400 `invalid_request_error` when `previous_response_id` is set, naming
the field and pointing at `/v1/responses` (OpenAI envelope on chat, Anthropic
`type: error` on Messages). The request is not dispatched. `/v1/responses`
still chains. Batch chat items use the same refusal. Covered by
`tests/unit/test_previous_response_id_wrong_door.py`.

### PRD cycle files to the dev-loop pace

<!-- tracking:prd-backlog-cap -->
**Status:** Done (2026-12-01). The daily scan counts eligible auto-dev
issues. At 20 or more it files zero. From 8 through 19 it files at most one
real product delta. Under 8 it still always files 3–5, including the
empty-backlog refill. Pinned Shipped rows in `docs/prd/ENTERPRISE.md` stay
Shipped. Covered by `tests/unit/test_autodev_backlog.py`.

### Team/key BYOK signs POST /v1/extractions ([#2412](https://github.com/naveenreddyalka/daari/issues/2412))

<!-- tracking:#2412 -->
**Status:** Done (2026-11-30). Frontier legs of `POST /v1/extractions` resolve
the upstream credential through `frontier_binding_from_request()` (same
key-over-team binding as the other modality doors): a bound key replaces
`pick_key()`, a pool pin filters to the named slot, and an unknown pin or
unresolvable ref returns 502 `frontier_binding_error`. Spend rows record
`credential_source` (`global` | `team` | `key`) and `frontier_slot_id` for
those legs. Unbound keys keep the org frontier key. Chat L6 signing is
unchanged. Docs: virtual-keys guide. Covered by
`tests/unit/test_extractions_byok.py` and
`tests/unit/test_team_frontier_byok_doors.py`.

### Speech input_references voice cloning ([#2411](https://github.com/naveenreddyalka/daari/issues/2411))

<!-- tracking:#2411 -->
**Status:** Done (2026-11-30). `POST /v1/audio/speech` accepts OpenRouter-shaped
`input_references` (one to three `input_audio` parts, optional transcript, one
`image_url`). Backends without clone flags return 400 instead of dropping the
field. Inline forward downloads URLs and sends only base64; OpenRouter roots
always inline. `GET /v1/audio/voices` advertises the static capability until
speech models show up on `/v1/models`. Covered by `tests/unit/test_speech.py`
and `tests/unit/test_tts_docs.py`.

### Flex wind-down capability gate ([#2404](https://github.com/naveenreddyalka/daari/issues/2404))

<!-- tracking:#2404 -->

**Status:** Done (2026-12-01). Catalog `supports_flex` plus a post-2026-11-17
launch default gates Flex. `service_tier: flex` on a non-flex-capable model
degrades to `standard` with `dropped_params` and
`flex_unsupported_use_background`. The 0.5× factor applies only when the
model is flex-capable and an upstream `service_tier`, when present, confirms
flex. Doctor `flex_service_tier` tips config pins. Covered by
`tests/unit/test_flex_wind_down.py`.

### Tenant BYOK auth stays off the shared breaker ([#2463](https://github.com/naveenreddyalka/daari/issues/2463))

<!-- tracking:#2463 -->
**Status:** Done (2026-11-30). A 401/403 raised while `request.meta.frontier_api_key`
was the credential sent does not call `slot.breaker.record_failure()` on execute
or stream. The caller still fails over and sees the auth error. House-key
401/403 and tenant-bound 5xx/timeouts still count as hard provider failures.
Trace step `frontier_auth_failed_tenant_credential` distinguishes the
tenant-auth case. Covered by `tests/unit/test_frontier_pool.py` and
`tests/unit/test_team_frontier_byok.py`.

### Grafana panel for server-side tool fees

<!-- tracking:#2448 -->
**Status:** Done (2026-11-30). Overview dashboard + Helm copy add **Server-side
tool fee USD** (`sum by (tool)` of
`increase(daari_server_tool_cost_usd_total[$__rate_interval])`); metrics guide
cross-links the panel. Covered by `tests/unit/test_grafana_dashboard.py`.

### Honor Cache-Control no-cache / no-store ([#2419](https://github.com/naveenreddyalka/daari/issues/2419))

<!-- tracking:#2419 -->
**Status:** Done (2026-12-04). Chat, Responses, Messages, and decisions honor
RFC 9111 `Cache-Control: no-cache` (skip reads, allow puts) and `no-store`
(skip reads and puts); `X-Daari-No-Cache: true` remains a full bypass.
`x-daari-cache: bypass` reports the opt-out. Covered by
`tests/unit/test_cache_control.py`.

### Gemini 4 Neon catalog rates and capabilities ([#2426](https://github.com/naveenreddyalka/daari/issues/2426))

<!-- tracking:#2426 -->
**Status:** Done (2026-12-04). `_DEFAULT_MODEL_PRICES` ships `gemini-4-neon` at
$3 / $15 with cache read $0.15; longer key wins over a `gemini-4` prefix.
Capabilities match Carbon/Argon/Hydrogen (tools, JSON, vision, audio, 1M).
`reasoning_effort=xhigh` is accepted and forwarded. Budgets + compare docs
list Neon beside Carbon/Argon/Hydrogen. Covered by
`tests/unit/test_gemini_4_neon.py`.

### Bill frontier TTS from returned audio duration ([#2421](https://github.com/naveenreddyalka/daari/issues/2421))

<!-- tracking:#2421 -->
**Status:** Done (2026-12-04). `/v1/audio/speech` no longer books
`output_tokens = audio_bytes // 4`. Frontier TTS (OpenAI / OpenRouter
`tts.base_url`) derives duration from the returned payload — wav/pcm from
header or fixed PCM rate; mp3/opus/aac/flac via bitrate/container estimates —
and bills token-priced models (`gpt-4o-mini-tts`) at 20 audio tokens/s with
catalog rates; `tts-1` / `tts-1-hd` keep per-character billing. Local TTS stays
$0 while still recording duration-derived tokens. Streaming settles spend from
collected bytes at end-of-stream. Covered by
`tests/unit/test_speech_billing.py`.

### Operator data-policy floor for marketplace legs ([#2418](https://github.com/naveenreddyalka/daari/issues/2418))

<!-- tracking:#2418 -->
**Status:** Done (2026-12-04). `frontier.providers[].provider_floor` optionally
sets `zdr`, `data_collection: deny`, `only`, and `ignore` on every OpenRouter
leg for that slot. Client prefs may tighten but never weaken (intersect `only`,
union `ignore`); floor `zdr: true` reuses fail-closed `ZdrUnavailable` when no
slot declares zdr. Merged prefs land in the OpenRouter payload and
`daari_meta.provider_prefs`. `daari doctor` tips when an OpenRouter slot has no
floor. Covered by `tests/unit/test_provider_floor.py`.

### Batch drain refuses linked billing user_profile ([#2410](https://github.com/naveenreddyalka/daari/issues/2410))

<!-- tracking:#2410 -->
**Status:** Done (2026-12-03). Anthropic linked billing does not cover Message
Batches; daari fail-closes `billing_policy.bill_to=user_profile` on OpenAI
batch create snapshots and per-item drain with `invalid_request_error` (sibling
items still run). `bill_to=self` / omitted policies drain normally. Batches
guide + chargeback note: linked billing is Messages/chat only; batches stay
platform-paid. Covered by `tests/unit/test_batch_linked_billing.py`.

### Linked billing refuses customer-paid + billable code_execution ([#2409](https://github.com/naveenreddyalka/daari/issues/2409))

<!-- tracking:#2409 -->
**Status:** Done (2026-12-02). When `billing_policy.bill_to=user_profile` and
the request carries billable Anthropic/OpenAI `code_execution` (or
`code_interpreter`) tools, Messages and chat/completions return 400
`invalid_request_error` before any frontier hop; platform-paid
(`bill_to=self` / omitted) and customer-paid without code_execution still
forward. `log_gateway_event("linked_billing_code_execution_refused")` records
the deny. Covered by `tests/unit/test_linked_billing_code_execution.py`.

### Anthropic linked billing — billing_policy + ledger bill_to ([#2403](https://github.com/naveenreddyalka/daari/issues/2403))

<!-- tracking:#2403 -->
**Status:** Done (2026-12-02). `billing_policy` on Messages and chat/completions
validates `{type: billing_policy, bill_to: self|user_profile}` (malformed →
400/422, never silent drop) and forwards verbatim on the Anthropic L6 leg with
the `user-profiles-billing-2026-10-01` beta; OpenAI/local legs never emit it.
Spend rows gain `bill_to` (`platform` | `user_profile`); customer-paid legs
keep catalog cost on the spend ledger but zero usage tokens so org USD budget
windows ignore them, and analytics reconcile always excludes
`bill_to=user_profile` from expected spend. Linked-billing upstream refusals
(`user_profile_not_billable` and kin) surface verbatim — never fall back to
platform billing. Covered by `tests/unit/test_anthropic_linked_billing.py`.

### Ollama facade tool calling 0.40.17 ([#2405](https://github.com/naveenreddyalka/daari/issues/2405))

<!-- tracking:#2405 -->
**Status:** Done (2026-11-30). `/api/chat` accepts tools, assistant tool_calls,
and role:tool results, preserves unmodeled JSON Schema keywords, and emits
Ollama `message.tool_calls` with the tool stop on `done_reason`. Per-key/team
governance matches chat completions. `/api/show` still advertises `tools` only
for capable tiers. Facade guides note 0.40.17 parity for deferred tool-loading
clients. Covered by `tests/unit/test_ollama_chat_tools.py`.

### Omit X-Daari-* response headers dial ([#2427](https://github.com/naveenreddyalka/daari/issues/2427))

<!-- tracking:#2427 -->
**Status:** Done (2026-12-05). `server.include_daari_headers` (default true;
`DAARI_SERVER__INCLUDE_DAARI_HEADERS`) is LiteLLM `include_litellm_headers`
parity. When false, ASGI middleware strips every `x-daari-*` header from
success, stream, and error responses; status, body, and non-daari headers stay
untouched. Opt-in `X-Daari-Meta` / `daari_meta` body field is unchanged. Doctor
tip `include_daari_headers` when the dial is off. Covered by
`tests/unit/test_include_daari_headers.py`.

### Image modality provider.zdr / data_collection ([#2429](https://github.com/naveenreddyalka/daari/issues/2429))

<!-- tracking:#2429 -->
**Status:** Done (2026-12-05). `/v1/images/generations` and `/v1/images/edits`
accept an optional OpenRouter-shaped `provider` object (`zdr`,
`data_collection`, …) via shared `provider_prefs` helpers (not forked).
Marketplace/OpenRouter slots forward the payload; non-marketplace slots strip
honestly (`x-daari-dropped-params: provider` + warning). `zdr: true` fails
closed when a marketplace leg would forward but no slot declares zdr.
Request-log events record `provider_prefs`. No in-tree video modality route —
video is a follow-up once that door exists; `apply_modality_provider` is
reusable. Covered by `tests/unit/test_images_provider_prefs.py`.

### Priority + cached image token billing ([#2428](https://github.com/naveenreddyalka/daari/issues/2428))

<!-- tracking:#2428 -->
**Status:** Done (2026-12-05). Image generation/edit billing applies
`service_tier_factor` (Priority / Flex / Ultrafast / standard) to text, image,
cached-text, cached-image, and output components. gpt-image family cached image
tokens bill at $2/1M (via shared `pricing` helpers); missing cache details do
not crash. `cost_breakdown` / `cost_usd` accept `image_tokens` /
`cached_image_tokens` for multimodal chat/Responses. Covered by
`tests/unit/test_priority_image_pricing.py`.

### Responses honor reasoning.exclude ([#2434](https://github.com/naveenreddyalka/daari/issues/2434))

<!-- tracking:#2434 -->
**Status:** Done (2026-12-05). `POST /v1/responses` strips reasoning output
items (summary and `encrypted_content`) when `reasoning.exclude` is true;
`include: [reasoning.encrypted_content]` does not override exclude. Usage is
unchanged. The response store keeps the full reasoning item for
`previous_response_id` chains; only client-facing create/stream emission
strips. Covered by `tests/unit/test_responses_reasoning_exclude.py`.

### Anthropic EFS honesty for retention_authorized ([#2440](https://github.com/naveenreddyalka/daari/issues/2440))

<!-- tracking:#2440 -->
**Status:** Done (2026-12-05). `models.retention_authorized` docs name Anthropic
Enterprise Frontier Safeguards (customer-owned Sealed Safety Data) and the
`external_storage.failed` / `external_storage.recovered` operator signals.
`daari doctor` tips when the list is non-empty so ZDR overrides are not a
silent lie without an EFS workspace. Covered by
`tests/unit/test_zdr_retention_required.py`.

### ZDR retention-required refuse counters ([#2441](https://github.com/naveenreddyalka/daari/issues/2441))

<!-- tracking:#2441 -->
**Status:** Done (2026-12-06). Chat and Messages paths that raise
`ZdrRetentionConflict` bump `daari_rejects_total{kind="zdr_retention_required"}`
(and the matching `/v1/daari/stats` `rejects` map). Authorized overrides and
non-retention models leave the counter flat. Covered by
`tests/unit/test_zdr_retention_metrics.py`.

### Deadline header on remaining L6 modality doors ([#2447](https://github.com/naveenreddyalka/daari/issues/2447))

<!-- tracking:#2447 -->
**Status:** Done (2026-12-06). `/v1/moderations`, `/v1/rerank`, `/v1/extractions`,
and `/v1/decisions` honor `X-Daari-Deadline-Ms` (and config default) via
`bind_request_deadline` + `post_l6` `nonstream_timeout` guard so a spent budget
returns 504 without an upstream call. Covered by
`tests/unit/test_request_deadline.py`.

### OpenAI healthcare model configuration catalog ([#2453](https://github.com/naveenreddyalka/daari/issues/2453))

<!-- tracking:#2453 -->
**Status:** Done (2026-12-06). Ships `gpt-6.2-astra-healthcare`,
`gpt-6.2-sol-healthcare`, `gpt-6-astra-healthcare`, and
`gpt-6.1-sol-healthcare` with published Standard short/long rates, honest
absence of cache-write fields on older ids, `supports_flex: false`, Fast 2×
via `service_tier`, `/v1/models` discovery cards, and parent param_compat
inheritance. Promo window documented through at least 2026-12-31 (no invented
baseline). Covered by `tests/unit/test_openai_healthcare_pricing.py`.

### Healthcare PHI/BAA doctor honesty ([#2454](https://github.com/naveenreddyalka/daari/issues/2454))

<!-- tracking:#2454 -->
**Status:** Done (2026-12-06). Docs + optional `daari doctor` tip when a
frontier pin or VK allowlist selects an OpenAI healthcare model id: BAA/PHI
authorization is separate from the model id, and the medical search index
requires Responses web search. Builtin pricing catalog alone stays quiet.
Covered by `tests/unit/test_doctor_healthcare_phi.py`.

### Responses configuration_update / additional_tools (#2455)

<!-- tracking:#2455 -->
**Status:** Done (2026-12-06). GPT-6.2 append-only `configuration_update` and
`additional_tools` input items are kept as ordered passthrough markers and
forwarded on the L6 Responses payload (not silently dropped). Local tiers
ignore them with `daari_meta.warning=responses_prefix_items_ignored:…`. Unknown
item types emit one `responses_input_item_dropped` gateway event. Covered by
`tests/unit/test_responses_configuration_update.py`.

### Refresh chat-latest catalog note for 2026-11-24 snapshot ([#2456](https://github.com/naveenreddyalka/daari/issues/2456))

<!-- tracking:#2456 -->
**Status:** Done (2026-12-07). Catalog comment + budgets-frontier row note the
2026-11-24 ChatGPT Instant rolling refresh; rates stay $5/$0.50/$30; production
guidance prefers `gpt-6.2-astra` / `gpt-6.2-sol` over `chat-latest`. Covered by
`tests/unit/test_chat_latest_pricing.py`.

### Honor context_management on /v1/responses ([#2464](https://github.com/naveenreddyalka/daari/issues/2464))

<!-- tracking:#2464 -->
**Status:** Done (2026-12-07). Typed `context_management` on Responses; compaction
entries engage on-box compact-to-fit locally with `daari_meta.compact_to_fit`;
unknown shapes warn locally and forward verbatim on L6 Responses payloads.
Covered by `tests/unit/test_responses_context_management.py`.

### Honor output_delivery on /v1/audio/speech ([#2470](https://github.com/naveenreddyalka/daari/issues/2470))

<!-- tracking:#2470 -->
**Status:** Done (2026-12-07). OpenRouter-shaped `output_delivery`: omitted /
`stream` keep raw audio; `url` parks bytes in FileStore (≤24h) and returns
`{url, expires_at, media_type}`; ZDR / disabled FileStore fall back to stream;
unknown values 400. Covered by `tests/unit/test_speech.py`.

### GET /v1/batches/{id}/results JSONL convenience ([#2471](https://github.com/naveenreddyalka/daari/issues/2471))

<!-- tracking:#2471 -->
**Status:** Done (2026-12-07). OpenRouter-shaped `GET /v1/batches/{id}/results`
returns completed output JSONL with the same tenancy checks as retrieve;
incomplete → 404; drained/missing FileStore entry → 503. Covered by
`tests/unit/test_batch_results.py`.

### 11-25 evening promo-window + speech/batches wire-shape fence ([#2472](https://github.com/naveenreddyalka/daari/issues/2472))

<!-- tracking:#2472 -->
**Status:** Done (2026-12-08). Hermetic cross-door pins for Sol/gpt-5.6 promo on
2026-11-29 → baseline on 2026-11-30, Carbon/Argon intro on 2026-11-25 → list on
2026-12-01, speech `output_delivery=url` JSON (+ ZDR stream fallback), and
`GET /v1/batches/{id}/results` happy path. Covered by
`tests/integration/test_promo_speech_batches_wave.py`.

### BYOK frontier_is_exclusive fail-closed ([#2510](https://github.com/naveenreddyalka/daari/issues/2510))

<!-- tracking:#2510 -->
**Status:** Done (2026-12-08). Teams/keys accept `frontier_is_exclusive` (default
false). Exclusive BYOK misses fail closed with 404 naming the exclusivity miss
and `exclusive_miss` binding metrics — no shared-pool fallthrough. Non-exclusive
bindings keep multi-slot fallthrough. Covered by
`tests/unit/test_frontier_is_exclusive.py`.

### Per-key / per-team required customer headers ([#2511](https://github.com/naveenreddyalka/daari/issues/2511))

<!-- tracking:#2511 -->
**Status:** Done (2026-12-09). Teams/keys accept `required_headers` (also via
`metadata.required_headers`). Effective required set is the union of global
`server.header_policy.required` + team + key; missing/empty → 400
`header_required`; open probes stay exempt. Covered by
`tests/unit/test_required_headers_per_key.py`.

### OAuth secret://oauth extra_token_params ([#2512](https://github.com/naveenreddyalka/daari/issues/2512))

<!-- tracking:#2512 -->
**Status:** Done (2026-12-09). Client-credentials mint accepts
`extra_token_params` (JSON query) or `extra.<name>` multi-key form; values merge
into the token POST body. Reserved keys (`grant_type`, `client_id`,
`client_secret`) cannot be overridden; non-strings rejected. Covered by
`tests/unit/test_oauth_extra_token_params.py`.

### Gateway: Codex `compaction_trigger` on chat-completions / Messages / Responses bridge ([#2514](https://github.com/naveenreddyalka/daari/issues/2514))

<!-- tracking:#2514 -->
**Status:** Done (2026-12-09). `/v1/chat/completions`, `/v1/messages`, and
`/v1/responses` accept `compaction_trigger` without 400 (benign/malformed values
ignored cleanly). When `routing.compact_to_fit` is enabled, a present trigger
runs on-box compact-to-fit (respecting numeric/dict token thresholds) and records
`compact_to_fit` telemetry (`daari_meta.compact_to_fit`, `compact_to_fit_applied`,
`compact_to_fit_tokens_dropped`). On L6 escalation, OpenAI chat and Responses
legs forward `compaction_trigger` verbatim while Anthropic L6 and uncompacted
local legs declare `"compaction_trigger"` in `dropped_params`. Covered by
`tests/unit/test_compaction_trigger.py` and
`tests/integration/test_gateway_flow.py`.

### Security: `TRUSTED_CUSTOM_HOSTS` allowlist for frontier custom base URLs ([#2529](https://github.com/naveenreddyalka/daari/issues/2529))

<!-- tracking:#2529 -->
**Status:** Done (2026-12-09). Frontier L6 base URL resolution now runs through
`validate_egress_url` before connect, blocking loopback/RFC1918/link-local/metadata
hosts by default with `log_gateway_event("frontier_egress_url_blocked", ...)` and
HTTP 403 on gateway escalation. Added `frontier.trusted_custom_hosts` (merged with
`TRUSTED_CUSTOM_HOSTS` env var) for exact-hostname VPC/PrivateLink allowlisting,
plus a `daari doctor` check (`_check_frontier_egress_hosts`). Public cloud defaults
continue working without allowlist entries. Covered by
`tests/unit/test_frontier_trusted_custom_hosts.py` and
`tests/integration/test_gateway_flow.py`.

### Routing: `allow_provisional_providers` dial on marketplace / OpenRouter legs ([#2513](https://github.com/naveenreddyalka/daari/issues/2513))

<!-- tracking:#2513 -->
**Status:** Done (2026-12-09). Added `allow_provisional_providers` (default `true`)
on `frontier`, `frontier.providers[].provider_floor`, and `guardrails` /
`guardrails.profiles.*`, plus `frontier.provisional_providers` and per-slot
`provisional: bool`. When `false`, OpenRouter / marketplace escalations act as a
floor (clients cannot override `false` to `true`), exclude provisional slots
(failing closed with `ProvisionalProvidersUnavailable` / HTTP 400 when all
matching marketplace slots are provisional), and compose `provider.ignore` with
client `only` / `ignore` prefs while leaving non-OpenRouter L6 slots unaffected.
Covered by `tests/unit/test_allow_provisional_providers.py` and
`tests/integration/test_gateway_flow.py`.

### Auth: app groups with shared budgets and usage ([#2530](https://github.com/naveenreddyalka/daari/issues/2530))

<!-- tracking:#2530 -->
**Status:** Done (2026-12-10). Added `daari/auth/app_groups.py` (`app_groups` table on
SQLite and Postgres virtual-key stores) with CRUD via `/v1/daari/app-groups` and
`daari app-groups` CLI (`create`/`list`/`show`/`update`/`delete`). `budget_status`
evaluates app-group USD and request caps alongside key and team caps so the tightest
cap wins and exhausted app groups return HTTP 402 with `scope="app_group"` and
`app_group_id`. Spend rows (`spend_requests.app_group_id`, `group_by=app_group`),
`/v1/daari/stats`, and `/v1/daari/report` attribute app groups; `daari doctor`
(`_check_app_groups`) warns when an app group has members with zero/invalid budget.
Covered by `tests/unit/test_app_groups.py` and
`tests/integration/test_gateway_flow.py`.

### Auth: filter GET /v1/daari/keys by creator_user_id ([#2531](https://github.com/naveenreddyalka/daari/issues/2531))

<!-- tracking:#2531 -->
**Status:** Done (2026-12-11). Virtual keys now persist `creator_user_id` in metadata on
SSO mint/refresh (`daari/enterprise/sso_keys.py`), CLI `keys create --creator-user-id`,
and `VirtualKeyStore.create()` / `PostgresVirtualKeyStore.create()`. `GET /v1/daari/keys`
supports `?creator_user_id=...` filtering and includes `creator_user_id` on redacted key
rows only when the caller has creator-view permission (master key / unscoped org admin,
or explicit `can_view_creators=true`); callers without creator-view permission receive
HTTP 403 when filtering by `creator_user_id` and see `creator_user_id` omitted from list
and patch responses. Covered by `tests/unit/test_keys_creator_filter.py` and
`tests/integration/test_gateway_flow.py`.

### Docs: promote LiteLLM LTS floor to 1.108.20 and validate Anthropic tool_use_id ([#2532](https://github.com/naveenreddyalka/daari/issues/2532))

<!-- tracking:#2532 -->
**Status:** Done (2026-12-11). Promoted the live LiteLLM LTS comparison floor to
**1.108.20** (2026-11-27) in `docs/developer/resources/compare-litellm.md` and
`docs/developer/resources/compare.md` (with `1.108.17` retained in history, stable GA
floor kept at **1.111.0**, and **1.112** / **1.113** noted as pre-release holds).
Hardened `daari/gateway/anthropic.py` so non-string `tool_use_id` / `tool_use.id` on
`POST /v1/messages` returns HTTP 400 instead of raising a 500 `ValidationError`.
Covered by `tests/unit/test_anthropic_tool_call_id_validation.py` and
`tests/unit/test_compare_litellm_1104.py`.

### Docs: Ollama 0.40.19 GA floor — Inkling-2 short-history and MLX Engram notes ([#2533](https://github.com/naveenreddyalka/daari/issues/2533))

<!-- tracking:#2533 -->
**Status:** Done (2026-12-11). Pinned the recommended Ollama floor to **0.40.19** GA
(2026-11-26) in `docs/developer/resources/compare-ollama.md`,
`docs/developer/resources/compare.md`, `docs/developer/guides/backends/ollama.md`, and
`docs/setup/ollama.md` with notes on Inkling 2 short histories / draft proposals /
conversation snapshots, compact MLX Engram history buffers, `llama-server` bump, and the
Metal-only short-history caveat. Covered by `tests/unit/test_ollama_04019_floor_docs.py`.

### Auth: BYOK `frontier_is_byok_only` — block shared capacity for the whole frontier provider ([#2541](https://github.com/naveenreddyalka/daari/issues/2541))

<!-- tracking:#2541 -->
**Status:** Done (2026-12-11). Added `frontier_is_byok_only` across `frontier_binding`,
`VirtualKeyStore` / `PostgresVirtualKeyStore`, `AuthClaims` / `RequestMeta`, admin read
redaction, and `/v1/daari/keys/{id}` / `/v1/daari/teams/{id}` PATCH (rejecting `true`
without a bound credential/pool or with fallback-only credentials with HTTP 400). In
`FrontierPool.execute` and `stream`, once a bound credential fails or exhausts a provider
family, remaining shared slots for that same provider are skipped (`byok_only_skip`) while
unrelated providers may continue; if none remain, the pool fails closed with HTTP 404
(`byok_only_miss`) and `credential_source` attribution. Covered by
`tests/unit/test_frontier_is_byok_only.py` and `tests/integration/test_gateway_flow.py`.

### Routing: `allow_safety_retention_openai` dial for ZDR marketplace / `openai/*` legs ([#2540](https://github.com/naveenreddyalka/daari/issues/2540))

<!-- tracking:#2540 -->
**Status:** Done (2026-12-11). Added `allow_safety_retention_openai` across
`ProviderPreferences`, `ProviderFloorConfig`, `frontier`, `guardrails` / profiles, and
per-key/team metadata plus `safety_retention` slot tagging on `FrontierProviderConfig` /
`ProviderSlot` / `openrouter_slot`. Under ZDR for `openai/*` or OpenAI-hosted targets,
`false` excludes Safety Retention endpoints and fails closed with HTTP 400
(`ZdrSafetyRetentionUnavailable`) while forwarding
`provider.allow_safety_retention_openai: false` on OpenRouter legs; `true` or unset keeps
prior ZDR slot selection. Operator floors may tighten but never weaken stricter client/key
preferences; `daari doctor` tips when `provider_floor.zdr` is enabled with the dial unset.
Covered by `tests/unit/test_allow_safety_retention_openai.py` and
`tests/integration/test_gateway_flow.py`.

### Release v1.5.0 — publish current main to PyPI

<!-- tracking:v1.5.0 -->
**Status:** Done (2026-12-11). Package version, Helm `appVersion` / `image.tag`, changelog, and [RELEASE-v1.5.0.md](RELEASE-v1.5.0.md) move the installable release from v1.4.0 (2026-09-08) to the tree on main. Maintainer directed the tag and GitHub release, which publishes PyPI (`publish.yml`) and the ghcr image (`docker.yml`).

### Batches: preserve ChatAnnotation citation variants on create and /results ([#2542](https://github.com/naveenreddyalka/daari/issues/2542))

<!-- tracking:#2542 -->
**Status:** Done (2026-12-12). `ChatMessage.annotations` and `InternalResponse.annotations`
plus `normalize_chat_annotations()` keep OpenRouter `file` / `url_citation` /
`web_search_citation` (and unknown `type` values) through chat completion payloads and
batch create → `/results` JSONL. Local legs emit `annotations: []` (not `null`). Documented
in `docs/developer/guides/features/batches.md` and
`docs/developer/resources/compare-openrouter.md`. Covered by
`tests/unit/test_batch_chat_annotations.py`.

### Pricing: Seed-TTS 3.0 catalog rates and speech capabilities ([#2543](https://github.com/naveenreddyalka/daari/issues/2543))

<!-- tracking:#2543 -->
**Status:** Done (2026-12-13). Shipped `bytedance-seed/seed-tts-3-0` (alias
`seed-tts-3-0`) at OpenRouter day-one **$20/M characters** with
`han_character_weight: 2`; `price_speech` bills frontier legs from billable
input characters (Han×2), not audio-byte token math. `/v1/models` cards mark
streaming TTS, `mp3`/`pcm`/`wav`, and voice count. Documented in
`compare-openrouter.md` and `budgets-frontier.md`. Covered by
`tests/unit/test_seed_tts_pricing.py`.

### Auth: BYOK `frontier_is_required` — block shared capacity for covered models ([#2552](https://github.com/naveenreddyalka/daari/issues/2552))

<!-- tracking:#2552 -->
**Status:** Done (2026-12-13). Added `frontier_is_required` and optional
`frontier_allowed_models` across `frontier_binding`, `VirtualKeyStore` /
`PostgresVirtualKeyStore`, `AuthClaims` / `RequestMeta`, admin read redaction,
and `/v1/daari/keys/{id}` / `/v1/daari/teams/{id}` PATCH. Coverage is the
explicit list when set, otherwise the binding layer's `allowed_models`; unset
means every model. In `FrontierPool.execute` and `stream`, after a bound
credential fails, shared slots for that provider are skipped only when their
model is covered (`is_required_skip`); uncovered models keep today's
fallthrough, and unrelated providers still continue. If nothing remains, the
pool fails closed (`is_required_miss`, HTTP 404) with `credential_source`
attribution. Precedence: `frontier_is_exclusive` fails closed first;
`frontier_is_byok_only` wins over `frontier_is_required` and blocks the whole
provider family. Covered by `tests/unit/test_frontier_is_required.py` and
`tests/integration/test_gateway_flow.py`.

### Routing: `allow_safety_retention_google` / `allow_safety_retention_other` dials for ZDR marketplace legs ([#2553](https://github.com/naveenreddyalka/daari/issues/2553))

<!-- tracking:#2553 -->
**Status:** Done (2026-12-14). Added `allow_safety_retention_google` and
`allow_safety_retention_other` alongside the OpenAI dial across
`ProviderPreferences`, `ProviderFloorConfig`, `frontier`, `guardrails` / profiles,
and per-key/team metadata. Under ZDR for `google/*` / Google-hosted or other-class
targets, `false` excludes Safety Retention endpoints and fails closed with HTTP 400
(`ZdrSafetyRetentionUnavailable`) while forwarding the matching
`provider.allow_safety_retention_*` dial on OpenRouter legs; `true` or unset keeps
prior ZDR slot selection. Operator floors may tighten but never weaken stricter
client/key preferences; `daari doctor` tips when `provider_floor.zdr` is enabled with
any dial unset. Covered by `tests/unit/test_allow_safety_retention_google_other.py`
and `tests/integration/test_gateway_flow.py`.

### Responses: emit and preserve `tool_search_call` output items ([#2554](https://github.com/naveenreddyalka/daari/issues/2554))

<!-- tracking:#2554 -->
**Status:** Done (2026-12-14). Deferred / `tool_search` model turns now emit
OpenRouter-shaped `tool_search_call` output items (`call_id`, `execution: server`,
`arguments`) from `/v1/responses` non-stream and stream paths instead of coercing
to `function_call`. Forwarded marketplace `output_items` that already contain
`tool_search_call` are preserved end-to-end; stored-response SSE replay emits
`response.output_item.added` / `.done` for the type. Unknown alignment-rejected
variants that embed `tool_search_call` are not stripped. Covered by
`tests/unit/test_responses_tool_search_call.py`.

### Spend: bill cancelled native Responses streams with provider-reported usage ([#2555](https://github.com/naveenreddyalka/daari/issues/2555))

<!-- tracking:#2555 -->
**Status:** Done (2026-12-15). `/v1/responses` stream and background cancel set
`responses_cancel_provider_usage_only` so `_settle_abandoned_stream` bills
catalog rates only when the frontier already has provider usage
(`usage_estimated=false`, cost counters updated); cancel before usage skips
invented spend (`stream_abandon_skipped`) while cancel metrics still increment.
Chat/messages abandon (#2266) still estimates from relayed text. Covered by
`tests/unit/test_responses_cancel_spend.py`.

### Batches: preserve BatchImageGeneration response schemas on create and /results ([#2564](https://github.com/naveenreddyalka/daari/issues/2564))

<!-- tracking:#2564 -->
**Status:** Done (2026-12-16). `POST /v1/batches` accepts
`endpoint=/v1/images/generations` and image-generation bodies (`prompt`, `n`,
`size`, …) without stripping those fields. Drain runs the L6 images door and
persists `BatchImageGenerationResponse`-compatible objects (`created`,
`expires_at`, `data` with `url` / `b64_json` / `revised_prompt`) on
`GET /v1/batches/{id}` and `/results`. Unknown `BatchResult` variants are
forwarded; non-object siblings are skipped. Covered by
`tests/unit/test_batch_image_generation.py`.

### Spend: skip usage and spend rows for pre-authentication refusals ([#2563](https://github.com/naveenreddyalka/daari/issues/2563))

<!-- tracking:#2563 -->
**Status:** Done (2026-12-16). Missing, malformed, unknown, and expired
credentials mark a pre-auth refusal so the usage ledger and opt-in spend log
write no `$0` row and do not stamp `last_used_at`. Authenticated budget
refusals still audit `budget.exceeded` and increment reject metrics. Covered by
`tests/unit/test_preauth_spend_skip.py`.

### Docs: promote LiteLLM LTS floor to 1.108.21 and note 1.111.1 pre-auth spend silence ([#2565](https://github.com/naveenreddyalka/daari/issues/2565))

<!-- tracking:#2565 -->
**Status:** Done (2026-12-16). Promoted the live LiteLLM LTS comparison floor to
**1.108.21** (2026-11-28) in `docs/developer/resources/compare-litellm.md` and
`docs/developer/resources/compare.md`, with **1.108.20** / **1.108.17** retained
in history. Stable GA floor stays **1.111.0**; patch **1.111.1** (2026-11-29)
is noted for the same pre-auth / zero-cost spend-row silence. **1.112** /
**1.113** remain pre-release holds. daari already skips usage and spend rows
for pre-authentication refusals (`tests/unit/test_preauth_spend_skip.py`).
Covered by `tests/unit/test_compare_litellm_10821.py`.

### Pricing: hermetic pin Gemini 4 Carbon/Argon list rates on/after 2026-12-01 ([#2566](https://github.com/naveenreddyalka/daari/issues/2566))

<!-- tracking:#2566 -->
**Status:** Done (2026-12-16). Frozen-clock tests bill Carbon/Argon intro
$2/$10 (cache $0.10) on 2026-11-30 and list $4/$20 (cache $0.20) on/after
2026-12-01. `budgets-frontier.md` now shows the post-cliff list columns.
Covered by `tests/unit/test_gemini4_carbon_argon_cliff.py`.

### Execution routing research ([#2650](https://github.com/naveenreddyalka/daari/issues/2650))

<!-- tracking:#2650 -->
**Status:** Documentation reviewed (2026-12-16). [Working paper](research/paper.md),
[baseline evidence](research/evidence.md), [study protocol](research/protocol.md)
and [R0–R5 requirements](prd/research/index.md). The proposed routing
features and controlled task comparisons have not shipped.

### R0 offline ledger fixture ([#2655](https://github.com/naveenreddyalka/daari/issues/2655))

<!-- tracking:#2655 -->
**Status:** First fixture implemented (2026-12-16). [Replay the synthetic
example](research/index.md#try-the-accounting-example) to reconcile a
discarded answer, check, retry and timeout. Covered by
`tests/unit/test_research_ledger.py`. No live measurements or routing changes.

### R4 recorded check evidence ([#2657](https://github.com/naveenreddyalka/daari/issues/2657))

<!-- tracking:#2657 -->
**Status:** [Offline replay](prd/research/code.md#replay-the-decision-rule)
implemented (2026-12-16). `tests/unit/test_code_checks.py` covers stale
records, failure attribution and the separation of public checks from
final grades. No isolated runner or real candidate execution is included.

### Paired local development pilot ([#2660](https://github.com/naveenreddyalka/daari/issues/2660))

<!-- tracking:#2660 -->
**Status:** Implemented and run (2026-12-16). [Reproduce two paired runs](research/evidence.md#paired-local-pilot)
with R0 reconciliation, R1–R3 offline decisions and the R4 constrained
Docker evaluator. The 24 task-seed cases do not qualify for learned
routing. No gateway change. Coverage: `tests/unit/test_local_pilot.py`,
`test_research_decision.py` and `test_isolated_eval.py`.

### Read-only plan simulation ([#2661](https://github.com/naveenreddyalka/daari/issues/2661))

<!-- tracking:#2661 -->
**Status:** [R5 offline experiment](research/evidence.md#read-only-plan-experiment)
implemented and run (2026-12-16). Typed reuse passed the selected
changed-state examples but missed the simulated cost gate. Tests:
`tests/unit/test_plan_pilot.py`. No live cache behavior changed.

### CLI: daari skills list ([#1954](https://github.com/naveenreddyalka/daari/issues/1954))

<!-- tracking:#1954 -->
**Status:** Done (2026-12-17). `daari skills list` (alias `ls`) prints discovered
skill titles, kind (`flat` | `package`), and path using the same discovery rules
as the loader. Empty dirs print a one-liner. Covered by
`tests/unit/test_skills_list_cli.py`. Docs: CLI and config references.

### Web UI: TTS voices catalog ([#1953](https://github.com/naveenreddyalka/daari/issues/1953))

<!-- tracking:#1953 -->
**Status:** Done (2026-12-17). The stats dashboard fetches `GET /v1/audio/voices`
and lists `data[].id` / `owned_by`. HTTP 501 or an empty catalog is a quiet
empty state. Covered by `tests/unit/test_web_ui_audio_voices.py` and
`packages/web-ui/test/dashboard.test.js`. Docs: TTS guide and web-ui README.

### Deflake speech url delivery expires_at bound ([#2639](https://github.com/naveenreddyalka/daari/issues/2639))

<!-- tracking:#2639 -->
**Status:** Done (2026-12-17). `test_output_delivery_url_stores_in_filestore`
asserts `before <= expires_at <= after + 86400` so a handler-side clock tick
does not flake CI. A frozen-clock sibling covers the one-second tick. Covered
by `tests/unit/test_speech.py`.

### Observability: TTS Prometheus volume counters ([#1955](https://github.com/naveenreddyalka/daari/issues/1955))

<!-- tracking:#1955 -->
**Status:** Done (2026-12-17). Successful speech finalize increments
`daari_tts_requests_total` and `daari_tts_audio_bytes_total` with `voice` +
`format` labels (stream and buffered). Overview Grafana adds **TTS volume by
voice / format**. Covered by `tests/unit/test_speech.py` and
`tests/unit/test_grafana_dashboard.py`.

### Observability: schema_ok HELP covers Postgres skew ([#1966](https://github.com/naveenreddyalka/daari/issues/1966))

<!-- tracking:#1966 -->
**Status:** Done (2026-12-17). `daari_schema_ok` HELP and the Overview Grafana
**Schema ok** panel description name both SQLite and Postgres store backends
(gauge semantics unchanged). Covered by `tests/unit/test_prometheus.py` and
`tests/unit/test_grafana_dashboard.py`.

### Observability: Phonon response_format coerce Prometheus counter ([#1967](https://github.com/naveenreddyalka/daari/issues/1967))

<!-- tracking:#1967 -->
**Status:** Done (2026-12-17). Document and pin render-path coverage for
`daari_tts_phonon_format_coerced_total{requested,served}` (incremented on Phonon
`response_format` rewrites since #1961). Metrics guide series table + unit tests
on the Prometheus render path. Audio bytes unchanged. Covered by
`tests/unit/test_prometheus.py`, `tests/unit/test_speech.py`,
`tests/unit/test_metrics_prometheus_docs.py`.

### Observability: orphan reclaim + at-rest decrypt counters ([#1981](https://github.com/naveenreddyalka/daari/issues/1981))

<!-- tracking:#1981 -->
**Status:** Done (2026-12-18). `daari_responses_jobs_reclaimed_total` on lease
orphan reclaim; `daari_at_rest_decrypt_failures_total{store}` on ciphertext open
failures. Overview Grafana panels + PrometheusRule (critical decrypt, warn
sustained reclaim). Covered by `tests/unit/test_responses_job_lease.py`,
`tests/unit/test_at_rest_encryption.py`, `tests/unit/test_prometheus.py`,
`tests/unit/test_grafana_dashboard.py`, `tests/unit/test_helm_chart.py`.

### Observability: Decisions L0 cache-hit Prometheus counter ([#1987](https://github.com/naveenreddyalka/daari/issues/1987))

<!-- tracking:#1987 -->
**Status:** Done (2026-12-18). `decisions_cache_hits` on stats snapshot;
`daari_decisions_cache_hits_total` on `/metrics` (increments in
`_serve_decisions_cache_hit`). Distinct from chat L0 so FinOps can page typed
judgment reuse. Metrics guide series table. Covered by
`tests/unit/test_prometheus.py`, `tests/unit/test_decisions.py`,
`tests/unit/test_metrics_prometheus_docs.py`.

### Observability: Grafana panel for signal_override by rule ([#2015](https://github.com/naveenreddyalka/daari/issues/2015))

<!-- tracking:#2015 -->
**Status:** Done (2026-12-18). Overview **Signal overrides by rule** panel on
`sum by (rule) (rate(daari_signal_override_total[5m]))` in both dashboard
copies; capacity-helm + metrics guide mention. Covered by
`tests/unit/test_grafana_dashboard.py`.

### Observability: Grafana panels for team-labeled rates ([#2020](https://github.com/naveenreddyalka/daari/issues/2020))

<!-- tracking:#2020 -->
**Status:** Done (2026-12-18). Overview **Requests by team** /
**Errors by team** panels on `sum by (team) (rate(daari_*_total[5m]))` in both
dashboard copies; descriptions + metrics guide note
`observability.team_metrics` (default off). Covered by
`tests/unit/test_grafana_dashboard.py`.

### Doctor: tip when team_metrics on with empty teams store ([#2022](https://github.com/naveenreddyalka/daari/issues/2022))

<!-- tracking:#2022 -->
**Status:** Done (2026-12-18). `daari doctor` advisory when
`observability.team_metrics` is on and the teams store has zero teams
(`team="-"` collapse); quiet when off or a team exists. Covered by
`tests/unit/test_doctor_team_metrics.py`.

### Gateway-flow fence for the 10-29/30 wave ([#2041](https://github.com/naveenreddyalka/daari/issues/2041))

<!-- tracking:#2041 -->
**Status:** Done (2026-12-18). Hermetic fence for mid-stream fallback
continuation, `agent_access_default_deny` 403, pricing `alias_of` cost/meta,
and opt-in `observability.team_metrics` Prometheus `team=` labels. Covered by
`tests/integration/test_wave_1029_1030_gateway.py`.

### Guard Lt live-fetch against SSRF ([#2676](https://github.com/naveenreddyalka/daari/issues/2676))

<!-- tracking:#2676 -->
**Status:** Done (2026-12-18). `_run_live_fetch` validates prompt-supplied URLs
with `validate_egress_url` before each hop (no blind redirects); blocked
targets return `Lt-fetch` with `warning=egress_blocked` and no network I/O;
`frontier.trusted_custom_hosts` / `TRUSTED_CUSTOM_HOSTS` still allowlist.
Covered by `tests/unit/test_live_fetch_egress.py`.

### External JSON Schema development cohort ([#2680](https://github.com/naveenreddyalka/daari/issues/2680))

<!-- tracking:#2680 -->
**Status:** Done (2026-12-18). [Replay and source audit](research/evidence.md#json-schema-development-cohort)
for 755 local model pairs across fit, calibration and validation. The 161
reserved cases were not run. Neither fitted selector improved on fixed 8B.
One external suite is not a multi-project test. Covered by
`tests/unit/test_schema_cohort.py`.

### Gateway-flow fence for the 10-30/31 overnight wave ([#2054](https://github.com/naveenreddyalka/daari/issues/2054))

<!-- tracking:#2054 -->
**Status:** Done (2026-12-18). Hermetic fence for virtual-model ordered failover,
PATCH `routing.signal_overrides` steering a chat, spend report `bucket=hour`
(`YYYY-MM-DDTHH`), and PATCH `observability.team_metrics` flipping Prometheus
`team=` labels. Does not duplicate #2041. Covered by
`tests/integration/test_wave_1030_1031_gateway.py`.

### Grafana panels for virtual-model failover ([#2059](https://github.com/naveenreddyalka/daari/issues/2059))

<!-- tracking:#2059 -->
**Status:** Done (2026-12-18). Overview + Helm Grafana panel for unlabeled
`daari_virtual_model_failover_total` rate next to selection/SLO demotion; unit
pin in `tests/unit/test_grafana_dashboard.py`; one-line metrics-prometheus note.

### Observability: Prometheus counter for offline-mode refused egress ([#2072](https://github.com/naveenreddyalka/daari/issues/2072))

<!-- tracking:#2072 -->
**Status:** Done (2026-12-19). `daari_offline_egress_refused_total{surface}`
increments with the `security.offline_egress_refused` gateway event; Grafana
panel + alert-pack sibling to at-rest decrypt. Covered by
`tests/unit/test_offline_mode.py`.

### Gateway-flow fence for the 10-31/11-01 overnight wave ([#2073](https://github.com/naveenreddyalka/daari/issues/2073))

<!-- tracking:#2073 -->
**Status:** Done (2026-12-19). Hermetic fence for analytics reconcile
`list_amount` drift, offline-mode webhook refuse with local chat, lfm3-omni
audio→L4 / text→L3 routing, and gpt-oss-safeguard decision deny. Does not
duplicate #2041/#2054. Covered by
`tests/integration/test_wave_1031_1101_gateway.py`.

### Doctor tip: offline_mode with live frontier L6 credentials ([#2079](https://github.com/naveenreddyalka/daari/issues/2079))

<!-- tracking:#2079 -->
**Status:** Done (2026-12-19). `daari doctor` emits optional
`offline_mode_frontier_creds` when `security.offline_mode` is on, a frontier
credential still resolves, and routing still allows L6. Quiet when offline_mode
is off, no creds, or L6 is unreachable (`frontier.enabled=false` or a local
`max_tier_for_chat`). Covered by
`tests/unit/test_doctor_offline_frontier_creds.py`.

### Gateway-flow fence for the 11-01/11-02 overnight wave ([#2089](https://github.com/naveenreddyalka/daari/issues/2089))

<!-- tracking:#2089 -->
**Status:** Done (2026-12-19). Hermetic fence for key-bound
`signal_overrides` steering, PATCH `routing.virtual_models` live reload with
403 for non-editors, performance-mode virtual-model selection after an induced
L3 failure, and Opus 4.8 `speed: "fast"` warn/deny at `/v1/messages`. Does not
duplicate #2041/#2054/#2073. Covered by
`tests/integration/test_wave_gateway_coverage.py`.

### Gateway-flow fence for the 11-02 afternoon wave ([#2097](https://github.com/naveenreddyalka/daari/issues/2097))

<!-- tracking:#2097 -->
**Status:** Done (2026-12-19). Hermetic fence for tokens-per-day admission
(estimated-token debit, TPD 429, soft-band warning then hard deny,
Prometheus/stats `kind="tpd"` gauges and `rate_limit_tpd` reject) and the
OpenRouter rebuilt performance-router compare pin. Covered by
`tests/integration/test_wave_1102_afternoon_gateway.py`.

### Gateway-flow fence for the 11-02/11-03 overnight wave ([#2106](https://github.com/naveenreddyalka/daari/issues/2106))

<!-- tracking:#2106 -->
**Status:** Done (2026-12-19). Hermetic fence for `X-Daari-Priority`
admission with `allow_request_priority_boost`, signed `/v1/batches`
completion webhooks (current and previous secret, no duplicate on re-poll),
and the LiteLLM compare floor / `1.109.0-dev.2` pin. Covered by
`tests/integration/test_wave_1102_1103_overnight_gateway.py`.

### Gateway-flow fence for the 11-03 afternoon governance and speech wave ([#2114](https://github.com/naveenreddyalka/daari/issues/2114))

<!-- tracking:#2114 -->
**Status:** Done (2026-12-19). Hermetic fence for per-key
`allowed_service_tiers` excluding `ultrafast` (403
`service_tier_not_allowed` on chat and a sibling Responses/Messages
surface), opt-in degrade (`daari_meta.warning=service_tier_not_allowed_degraded`),
and `daari setup models --lfm3-audio` dry-run/apply staying speech-only
without chat L4 capabilities. `_gate_client_tiers` now keeps a prior
allowlist degrade warning so the gateway response can surface it. Covered
by `tests/integration/test_wave_1103_afternoon_gateway.py`.

### Gateway-flow fence for the 11-03 overnight and 11-04 morning wave ([#2126](https://github.com/naveenreddyalka/daari/issues/2126))

<!-- tracking:#2126 -->
**Status:** Done (2026-12-19). Hermetic fence for PATCH
`security.offline_mode` refusing subsequent off-box egress, org-default
`/v1/batches` completion webhook URL when `callback_url` is omitted,
`X-Daari-Tags` matching a `signal_overrides` tag rule, OTel export of
key/cost on a completed request (spy on `export_trace`, no process-global
TracerProvider), and performance virtual-model selection with
`virtual_model_latency_slo_ms` preferring a within-SLO candidate. Covered
by `tests/integration/test_wave_1103_1104_gateway.py`.

### Gateway-flow fence for the 11-04 overnight and 11-05 morning wave ([#2137](https://github.com/naveenreddyalka/daari/issues/2137))

<!-- tracking:#2137 -->
**Status:** Done (2026-12-19). Hermetic fence for Anthropic message-threads
create/continue on `/v1/messages` (local create soft-ignore, orphan continue
fail-closed), `tpd` / `user_tpd` on `GET /v1/daari/keys`, and
`daari_virtual_model_selection_total{mode=}` on `/metrics`. Covered by
`tests/integration/test_wave_1104_1105_gateway.py`.

### Gateway-flow fence for the 11-05/11-06 overnight wave ([#2148](https://github.com/naveenreddyalka/daari/issues/2148))

<!-- tracking:#2148 -->
**Status:** Done (2026-12-20). Hermetic fence for omitted `temperature`
staying off the Ollama wire (explicit value forwarded; L0 keys differ),
scoped `rate_limit_rpd` / `rate_limit_tpd` reject kinds versus rpm/tpm,
facade `/api/show` context and output-token limits, and the `batches`
webhook secret family through rotation CLI + doctor. OllamaExecutor now
forwards explicit `request.temperature` in `options`. Covered by
`tests/integration/test_wave_1105_1106_overnight_gateway.py`.

### Gateway-flow fence for the 11-06 afternoon wave ([#2156](https://github.com/naveenreddyalka/daari/issues/2156))

<!-- tracking:#2156 -->
**Status:** Done (2026-12-20). Hermetic fence for Responses input rebuild
keeping prior assistant refusal parts on the mocked local hop, and
`allowed_service_tiers` deny/degrade incrementing
`service_tier_not_allowed` / `service_tier_not_allowed_degraded` on
`/metrics` and `/v1/daari/stats`. Covered by
`tests/integration/test_wave_1106_afternoon_gateway.py`.

### Gateway-flow fence for the 11-06/11-07 overnight wave ([#2165](https://github.com/naveenreddyalka/daari/issues/2165))

<!-- tracking:#2165 -->
**Status:** Done (2026-12-20). Hermetic fence for Codex PAT (`at-`) L6
egress to the Codex backend host while local tiers still win first,
`X-Daari-Priority` admission incrementing
`daari_admission_priority_total` on `/metrics`, and
`allowed_service_tiers` on keys/teams inventory JSON. The 1.108.0
compare-litellm GA floor is already pinned by
`tests/unit/test_compare_litellm_1104.py`. Covered by
`tests/integration/test_wave_1106_1107_overnight_gateway.py`.

### Gateway-flow fence for the 11-07 afternoon wave ([#2173](https://github.com/naveenreddyalka/daari/issues/2173))

<!-- tracking:#2173 -->
**Status:** Done (2026-12-20). Hermetic fence for performance-mode
virtual-model latency-SLO demotion incrementing
`daari_virtual_model_slo_demotion_total{outcome="demoted"}` on
`/metrics` and `/v1/daari/stats`, and opt-in `daari.request.tags` on
the root GenAI span when `observability.otel_include_request_tags` is
on (flag-off keeps the prior span shape). Covered by
`tests/integration/test_wave_1107_afternoon_gateway.py`.

### Gateway-flow fence for the 11-07/11-08 overnight wave ([#2184](https://github.com/naveenreddyalka/daari/issues/2184))

<!-- tracking:#2184 -->
**Status:** Done (2026-12-20). Hermetic fence for PATCH
`routing.virtual_model_latency_slo_ms` honoring config ownership,
Anthropic L6 message-thread create/continue incrementing
`daari_anthropic_message_thread_total` on `/metrics` and
`anthropic_message_thread` on `/v1/daari/stats`, opt-in
`user_agent.original` on the root GenAI span, the configured SLO map
on stats and `GET /v1/daari/config` (the console inventory source),
and `auth.throttled` audit rows omitting `client_ip` only when
`security.audit.omit_client_ip` is on. Does not duplicate #2165/#2173.
Covered by `tests/integration/test_wave_1107_1108_overnight_gateway.py`.

### Gateway-flow fence for the 11-08 morning MCP, cost, and guardrail wave ([#2190](https://github.com/naveenreddyalka/daari/issues/2190))

<!-- tracking:#2190 -->
**Status:** Done (2026-12-20). Hermetic fence for MCP egress `tools/call`
returning a >4000-char `content[]` text item unmangled, SSE-framed JSON-RPC
accepted with `Accept: application/json, text/event-stream`, L6 billed
responses carrying `x-daari-cost-input-usd` / `x-daari-cost-output-usd`, and
guardrail events including blocked `content` only when
`guardrails.log_blocked_content` is on. Does not duplicate #2184. Covered by
`tests/integration/test_wave_1108_morning_gateway.py`.

### Gateway-flow fence for the 11-08/11-09 overnight governance and catalog wave ([#2200](https://github.com/naveenreddyalka/daari/issues/2200))

<!-- tracking:#2200 -->
**Status:** Done (2026-12-20). Hermetic fence for per-key CIDR allowlist
deny/allow, SSO `revoke-subject` offboarding, AutoTrust family listing on
`/api/tags` plus mocked `/v1/decisions` routing, and MiMo V2.6 L4 recipe
parse/route. Covered by
`tests/integration/test_wave_1108_1109_overnight_gateway.py`.

### Gateway-flow fence for the 11-09 afternoon governance and catalog wave ([#2208](https://github.com/naveenreddyalka/daari/issues/2208))

<!-- tracking:#2208 -->
**Status:** Done (2026-12-20). Hermetic fence for opt-in
`routing.baggage_to_tags`, scrapable `service_tier_not_allowed` deny/degrade
counters plus Grafana panel exprs, and Fable/Mythos 5.2 presence on
`/v1/models`. Covered by
`tests/integration/test_wave_1109_afternoon_gateway.py`.

### Gateway-flow fence for the 11-09/11-10 overnight governance and routing wave ([#2218](https://github.com/naveenreddyalka/daari/issues/2218))

<!-- tracking:#2218 -->
**Status:** Done (2026-12-20). Hermetic fence for admin PATCH of
`allowed_ips` deny/allow, AU/IN/JP residency 1.10× ledger cost,
`signal_overrides` `reasoning_effort` on the captured L6 body, and
last-known-good virtual-key auth across a simulated Postgres blip.
Covered by `tests/integration/test_wave_1109_1110_overnight_gateway.py`.

### Gateway-flow fence for the 11-10 evening residency, caching, and failover wave ([#2224](https://github.com/naveenreddyalka/daari/issues/2224))

<!-- tracking:#2224 -->
**Status:** Done (2026-12-20). Hermetic fence for SG/CA residency 1.10×
cost, Anthropic `frontier.auto_caching` top-level `cache_control`, opt-in
`failover_on_http_5xx` retry of a mocked 501, and Fable 5.2 advisor
fail-fast. Messages conversion now keeps advisor `model` /
`anthropic_type` through deferral flatten so the L6 gate can 400.
Covered by `tests/integration/test_wave_1110_evening_gateway.py`.

### Gateway-flow fence for the 11-10/11-11 overnight cost-aware selection and SLO panel wave ([#2236](https://github.com/naveenreddyalka/daari/issues/2236))

<!-- tracking:#2236 -->
**Status:** Done (2026-12-21). Hermetic fence for `routing.virtual_model_selection: cost`
preferring a $0 local candidate over a priced frontier entry, SLO demotion of
that local hop onto the next candidate with `daari_virtual_model_slo_demotion_total`,
and Grafana overview/Helm pins for the SLO-demotion panel.
Covered by `tests/integration/test_wave_1110_1111_overnight_gateway.py`.

### Gateway-flow fence for the 11-11 afternoon coding-router, Gemini 4, and stream-honesty wave ([#2242](https://github.com/naveenreddyalka/daari/issues/2242))

<!-- tracking:#2242 -->
**Status:** Done (2026-12-21). Hermetic fence for coding-router compose parse
and cost-mode local preference, Gemini 4 Carbon/Argon catalog rates from
Settings defaults, abort stream honesty (`stream_incomplete`, not `stop`),
and per-model daily quota virtual-model failover / last-candidate deny.
Covered by `tests/integration/test_wave_1111_afternoon_gateway.py`.

### Gateway-flow fence for the 11-11/11-12 overnight MCP egress, cost split, and guardrail wave ([#2253](https://github.com/naveenreddyalka/daari/issues/2253))

<!-- tracking:#2253 -->
**Status:** Done (2026-12-21). Hermetic fence for faithful MCP egress
`tools/call` results (no 4000-char repr), streamable-HTTP Accept + SSE-framed
JSON-RPC, `x-daari-cost-input-usd` / `x-daari-cost-output-usd` headers,
opt-in `guardrails.log_blocked_content` forensics (default-off), and a
prebuilt OpenAI credential-pattern block on a stub secret.
Covered by `tests/integration/test_wave_1111_1112_overnight_gateway.py`.

### Gateway-flow fence for the 11-12 evening LiteLLM 1.108.7 and CMA provider wave ([#2259](https://github.com/naveenreddyalka/daari/issues/2259))

<!-- tracking:#2259 -->
**Status:** Done (2026-12-21). Hermetic fence for Responses
`previous_response_id` rejection of failed store rows, `max_tool_calls`
honesty via `dropped_params`, and Anthropic facade acceptance of
`metadata.user_id=cma-server`.
Covered by `tests/integration/test_wave_1112_evening_gateway.py`.

### Gateway-flow fence for the 11-12/11-13 overnight forensics, effort, cost-counter, and thinking-binding wave ([#2269](https://github.com/naveenreddyalka/daari/issues/2269))

<!-- tracking:#2269 -->
**Status:** Done (2026-12-21). Hermetic fence for PATCH
`guardrails.log_blocked_content` forensics, Claude 5.5
`reasoning_effort=none` thinking disable, Prometheus
`daari_cost_input_usd_total` / `daari_cost_output_usd_total` counters, and
default `drop_block` thinking binding with opt-out.
Covered by `tests/integration/test_wave_1112_1113_overnight_gateway.py`.

### Gateway-flow fence for the 11-13 evening Extractions, refused-leg billing, and cost-panel wave ([#2275](https://github.com/naveenreddyalka/daari/issues/2275))

<!-- tracking:#2275 -->
**Status:** Done (2026-12-22). Hermetic fence for POST `/v1/extractions`
typed answers, refused/safeguard L6 failover cost summing, Grafana panel
id 62 input/output cost counters, and compare-doc LiteLLM **1.108.8**
notes. Covered by `tests/integration/test_wave_1113_evening_gateway.py`.

### Gateway-flow fence for the 11-13/11-14 overnight tool-billing, reservation, key-metrics, and 5.2-catalog wave ([#2285](https://github.com/naveenreddyalka/daari/issues/2285))

<!-- tracking:#2285 -->
**Status:** Done (2026-12-22). Hermetic fence for Responses `web_search`
`tool_usage` + fee, `budgets.reserve_in_flight` deny/release,
`observability.key_metrics` overflow labels, and Claude Fable 5.2
$8/$40 catalog rates with $16/$80 fast mode.
Covered by `tests/integration/test_wave_1113_1114_overnight_gateway.py`.

### Gateway-flow fence for the 11-14 afternoon deadline, tool-fee metrics, and reservation-observability wave ([#2291](https://github.com/naveenreddyalka/daari/issues/2291))

<!-- tracking:#2291 -->
**Status:** Done (2026-12-22). Hermetic fence for OCR/image
`X-Daari-Deadline-Ms: 0` 504s, server-tool fee Prometheus/stats counters
on billed settle (flat on $0 local paths), Grafana budget-reservation
denial panel, and doctor tip when `budgets.reserve_in_flight` is on
without USD windows.
Covered by `tests/integration/test_wave_1114_afternoon_gateway.py`.

### Gateway-flow fence for the 11-14/11-15 overnight thinking-strip, toolset-gate, baggage-PATCH, and encrypted-reasoning wave ([#2300](https://github.com/naveenreddyalka/daari/issues/2300))

<!-- tracking:#2300 -->
**Status:** Done (2026-12-22). Hermetic fence for Fable/Mythos 5.2
thinking strip on model-switch failover, `computer_20251124` fail-fast
with Bedrock exception, PATCH hot-apply of `routing.baggage_to_tags`, and
`/v1/messages` OpenAI encrypted-reasoning round-trip (stream packs
`redacted_thinking` on the Anthropic SSE rewrite).
Covered by `tests/integration/test_wave_1114_1115_overnight_gateway.py`.

### Gateway-flow fence for the 11-15 evening truncation and stream_fallback tool-call-safety wave ([#2307](https://github.com/naveenreddyalka/daari/issues/2307))

<!-- tracking:#2307 -->
**Status:** Done (2026-12-22). Hermetic fence for midstream continue
refusal after delivered tool_calls (chat + Responses stream), Grafana
`stream_fallback_continue` panel, doctor tip when
`routing.stream_fallback_continue` is on, Prom/stats Responses truncation
auto/rejected counters, and the shipped `truncation: auto` compact /
`truncation: disabled` 400 regression.
Covered by `tests/integration/test_wave_1115_evening_gateway.py`.

### Gateway-flow fence for the 11-15/11-16 overnight team BYOK and Ripple recipe wave ([#2317](https://github.com/naveenreddyalka/daari/issues/2317))

<!-- tracking:#2317 -->
**Status:** Done (2026-12-22). Hermetic fence for key-over-team frontier
BYOK on L6, unresolvable `secret://` bindings failing closed with 502
(never the global key), admin team inventory redaction, the doctor tip on
an unresolvable ref, and the Ripple Preview L5 recipe doc/config smoke.
Covered by `tests/integration/test_wave_1115_1116_overnight_gateway.py`.

### Gateway-flow fence for the 11-16 afternoon auto_caching, residency uplift, and LTS-floor wave ([#2325](https://github.com/naveenreddyalka/daari/issues/2325))

<!-- tracking:#2325 -->
**Status:** Done (2026-12-23). Hermetic fence for Anthropic
`frontier.auto_caching` top-level `cache_control` inject, client-supplied
`cache_control` preserved, non-Anthropic L6 bodies omitting the field,
`regional_processing_factor` 1.10 on ca/sg/kr/gb/ae premium OpenAI models
(1.0 unpinned; KR/GB/AE gateway cost), and compare-litellm naming
`1.108.10`. Covered by
`tests/integration/test_wave_1116_afternoon_gateway.py`.

### Gateway-flow fence for the 11-16/11-17 overnight 5xx-failover, advisor-gate, and stop_reason wave ([#2334](https://github.com/naveenreddyalka/daari/issues/2334))

<!-- tracking:#2334 -->
**Status:** Done (2026-12-23). Hermetic fence for opt-in
`upstream.retry.failover_on_http_5xx` retrying 501/522 (dial off leaves
them unretried), Fable 5.2 advisor reject/pass with the shipped error
copy, and Anthropic `max_tokens` / `pause_turn` / `refusal` round-tripping
as chat `finish_reason` and `/v1/messages` `stop_reason`. Covered by
`tests/integration/test_wave_1116_1117_overnight_gateway.py`.

### Gateway-flow fence for the 11-17/11-18 overnight guardrails, L0 tool_calls, and coding-router wave ([#2350](https://github.com/naveenreddyalka/daari/issues/2350))

<!-- tracking:#2350 -->
**Status:** Done (2026-12-23). Hermetic fence for opt-in
`guardrails.scan_tool_results` redacting/blocking secret-bearing assistant
`tool_calls` arguments, `guardrails.scan_system` flipping a system-secret
block, non-stream `tool_calls` replies missing L0 on the identical
follow-up while plain text still hits, and the `coding_router_compose`
doctor tip. Covered by
`tests/integration/test_wave_1117_1118_overnight_gateway.py`.

### Gateway-flow fence for the 11-18 afternoon Gemini Carbon/Argon and credential-hygiene wave ([#2363](https://github.com/naveenreddyalka/daari/issues/2363))

<!-- tracking:#2363 -->
**Status:** Done (2026-12-23). Hermetic fence for Gemini 4 Carbon/Argon
catalog rates and `/v1/models` capabilities (not a generic `gemini-4`
fallback) and chat bodies carrying Azure `client_id` / `tenant_id`
credential fields being stripped while a metadata-only equivalent still
proceeds. Covered by
`tests/integration/test_wave_1118_afternoon_gateway.py`.

### Gateway-flow fence for the 11-18/11-19 overnight rpd/tpd failover and abort-stream wave ([#2371](https://github.com/naveenreddyalka/daari/issues/2371))

<!-- tracking:#2371 -->
**Status:** Done (2026-12-24). Hermetic fence for exhausted per-model
`rpd`/`tpd` skipping a virtual-model candidate and walking to the next
hop, plus frontier streams that abort or omit `finish_reason` surfacing
`stream_incomplete`. Covered by
`tests/integration/test_wave_1118_1119_overnight_gateway.py`.

### Gateway: speech-model discovery on /v1/models ([#2370](https://github.com/naveenreddyalka/daari/issues/2370))

<!-- tracking:#2370 -->
**Status:** Done (2026-12-24). `GET /v1/models` accepts a repeatable
`modality` filter (`modality=tts`). Speech cards carry the `speech`
marker plus voices and `accepted_parameters` from the local catalog;
allowlist scoping still applies. Covered by
`tests/unit/test_speech_model_discovery.py`.

### Docs: compare/setup floors — LiteLLM 1.115.0 GA / 1.108.34 LTS, Ollama 0.40.25, vLLM 0.35.0, llama.cpp v1.2.0 ([#2727](https://github.com/naveenreddyalka/daari/issues/2727))

<!-- tracking:#2727 -->
**Status:** Done (2026-12-23). Promoted compare/setup floors to LiteLLM
**1.115.0** GA and LTS **1.108.34** (1.111.x / 1.108.21 kept as history),
Ollama **0.40.25**, vLLM **0.35.0** (0.36.0rc1 hold), and llama.cpp
**v1.2.0**. Covered by `tests/unit/test_compare_litellm_11500.py`.

### Gateway-flow fence for the 11-19 pm GPT-6.2 follow-through and frontier image-billing wave ([#2378](https://github.com/naveenreddyalka/daari/issues/2378))

<!-- tracking:#2378 -->
**Status:** Done (2026-12-24). Hermetic fence for GPT-6.2
`tools_transport` / sampler strip, Ultrafast allow/deny on 6.2 pins
(including Astra EU), Responses `store:false` leading-developer
placement, background `completion_window` 0.70× on a billed spend row,
and frontier image usage landing in spend plus `/v1/daari/stats` image
counts. Covered by
`tests/integration/test_wave_1119_afternoon_gateway.py`.

### Gateway-flow fence for the 11-19/11-20 overnight ASR-billing, allowed_tools, failed-chain, and max_tool_calls wave ([#2388](https://github.com/naveenreddyalka/daari/issues/2388))

<!-- tracking:#2388 -->
**Status:** Done (2026-12-24). Hermetic fence for frontier ASR usage
billing vs local $0, nested/flat `allowed_tools` on `/v1/messages` and
local chat, `previous_response_id` rejection of failed/cancelled turns,
and Responses `max_tool_calls` declared on `X-Daari-Dropped-Params`.
Covered by `tests/integration/test_wave_1119_1120_overnight_gateway.py`.

### Gateway: speech discovery languages on /v1/models ([#2735](https://github.com/naveenreddyalka/daari/issues/2735))

<!-- tracking:#2735 -->
**Status:** Done (2026-12-24). Speech cards on `GET /v1/models` carry a
catalog-sourced `languages` list (lowercase BCP-47) when known; unknown
local backends omit the field. Anthropic `capabilities.speech` mirrors
the same list. Non-speech cards stay unchanged. Covered by
`tests/unit/test_speech_model_discovery.py`.

### Gateway-flow fence for the 11-20/11-21 overnight MCP-cancel, abandoned-stream ledger, and session-pin wave ([#2406](https://github.com/naveenreddyalka/daari/issues/2406))

<!-- tracking:#2406 -->
**Status:** Done (2026-12-25). Hermetic fence for MCP
`notifications/cancelled` on abort (ingress + egress), client-abandoned
frontier stream spend settlement, and session pins scoped by conversation
prefix. Covered by
`tests/integration/test_wave_1120_1121_overnight_gateway.py`.

### Pricing: Claude Opus/Sonnet 5.6 catalog, collision-safe matching, schema_enforcement_failed honesty ([#2739](https://github.com/naveenreddyalka/daari/issues/2739))

<!-- tracking:#2739 -->
**Status:** Done (2026-12-25). Shipped `claude-opus-5-6` ($4/$20, cache-read
$0.20, 1h write $8) and `claude-sonnet-5-6` ($2/$10, cache-read $0.10, 1h
write $4) with longest-key matching so they no longer bill as the 5.0
family. Sonnet 5.6 thinking stays on (default effort `medium`); Opus 5.6
advertises default 30-day retention without a ZDR hard-block.
`schema_enforcement_failed` round-trips and is not cached as a complete
turn. Covered by `tests/unit/test_claude_5_6_pricing.py`,
`tests/unit/test_stop_reason_honesty.py`, and
`tests/unit/test_cache_finish_reason_gate.py`.

### Gateway-flow fence for the 11-21 Extractions ship and linked-billing follow-through wave ([#2413](https://github.com/naveenreddyalka/daari/issues/2413))

<!-- tracking:#2413 -->
**Status:** Done (2026-12-25). Hermetic fence for customer-paid
`code_execution` 400 with zero frontier calls, batch `bill_to=user_profile`
item errors with platform-paid siblings proceeding, TTS `input_references`
refuse on an incapable backend, and Extractions team-BYOK credential
binding. Covered by `tests/integration/test_wave_1121_afternoon_gateway.py`.

### Gateway-flow fence for the 11-21/11-22 overnight refused-leg billing, cost panels, and GPT-6.2 param_compat wave ([#2422](https://github.com/naveenreddyalka/daari/issues/2422))

<!-- tracking:#2422 -->
**Status:** Done (2026-12-25). Hermetic fence for refused/safeguard L6
failover spend booking, Grafana **Input / output cost USD** panel title and
counter exprs, and GPT-6.2 sampler strip, `effort: none`→`low`, and tools
Responses-transport warning. Covered by
`tests/integration/test_wave_1121_1122_overnight_gateway.py`.

### Gateway-flow fence for the 11-22 afternoon MCP secret re-resolve, Neon catalog, omit-headers, and image-priority wave ([#2430](https://github.com/naveenreddyalka/daari/issues/2430))

<!-- tracking:#2430 -->
**Status:** Done (2026-12-25). Hermetic fence for MCP egress `secret://`
re-resolve near use (OAuth remint + env-file rotation), Gemini 4 Neon catalog
rates and `/v1/models` capabilities, `include_daari_headers: false` stripping
on JSON and SSE, Priority × image-input 2× billing, and image-door
`provider.zdr` / `data_collection` forwarding. Covered by
`tests/integration/test_wave_1122_afternoon_gateway.py`.

### Docs: compare/setup floors — LiteLLM 1.115.1 GA / 1.108.35 LTS, Ollama 0.40.26, vLLM 0.36.0 ([#2745](https://github.com/naveenreddyalka/daari/issues/2745))

<!-- tracking:#2745 -->
**Status:** Done (2026-12-25). Promoted compare/setup floors to LiteLLM
**1.115.1** GA and LTS **1.108.35** (1.115.0 / 1.108.34 kept as history),
Ollama **0.40.26** GA, and vLLM **0.36.0** GA (0.35.0 prior floor). llama.cpp
stays **v1.2.0**. Covered by `tests/unit/test_compare_floors_2745.py` and
`tests/unit/test_compare_litellm_11500.py`.

### Preserve Claude 5.6 interleaved thinking-block order on L6 replay ([#2749](https://github.com/naveenreddyalka/daari/issues/2749))

<!-- tracking:#2749 -->
**Status:** Done (2026-12-26). Messages ingress records thinking/text order
when a later thinking block follows text; L6 replay emits that order with
byte-identical signatures; non-stream and streamed `/v1/messages` echo
signed thinking. Local tiers still strip thinking. Covered by
`tests/unit/test_anthropic_gateway.py` and
`tests/integration/test_gateway_flow.py`.

### Gateway-flow fence for the 11-22/11-23 overnight OCR pages-billing and OpenRouter reasoning-object wave ([#2435](https://github.com/naveenreddyalka/daari/issues/2435))

<!-- tracking:#2435 -->
**Status:** Done (2026-12-26). Hermetic fence for frontier OCR pages ×
catalog page-rate ledger spend and OpenRouter `reasoning` object effort,
exclude, and `dropped_params` honesty on `/v1/chat/completions`. Covered by
`tests/integration/test_wave_1122_1123_overnight_gateway.py`.

### Gateway-flow fence for the 11-23/11-24 overnight Fable param_compat, ZDR retention, and Opus/EFS follow-through wave ([#2443](https://github.com/naveenreddyalka/daari/issues/2443))

<!-- tracking:#2443 -->
**Status:** Done (2026-12-26). Hermetic fence for Fable/Mythos L6 sampler
strip, disabled-thinking remap, and forced `tool_choice` degrade;
`provider.zdr` + retention-required 400 unless `models.retention_authorized`;
authorized mocked hop; Opus 4.5 `/v1/models` deprecation; zdr_retention
reject counters; and the EFS doctor tip. Covered by
`tests/integration/test_wave_1123_1124_overnight_gateway.py`.

### Gateway-flow fence for the 11-23/11-24 evening deadline-modality and tool-fee-metrics wave ([#2449](https://github.com/naveenreddyalka/daari/issues/2449))

<!-- tracking:#2449 -->
**Status:** Done (2026-12-26). Hermetic fence for spent
`X-Daari-Deadline-Ms` 504s on `/v1/ocr` and `/v1/images/generations` with
no upstream call, live-budget hops that still succeed, billed `web_search`
tool-fee Prometheus/stats counters, and `$0` `web_fetch` emitting nothing.
`GET /v1/daari/stats` now includes `server_tool_cost_usd`. Covered by
`tests/integration/test_wave_1123_1124_evening_gateway.py`.

### Gateway-flow fence for the 11-24 night budget-reservation ops and healthcare follow-through wave ([#2457](https://github.com/naveenreddyalka/daari/issues/2457))

<!-- tracking:#2457 -->
**Status:** Done (2026-12-26). Hermetic fence for oversized
`budgets.reserve_in_flight` admission 402s with no upstream hop,
`budget_reservation_denied` / `rejects.budget_reservation` counters, the
Grafana reservation-denied panel pin, the doctor tip when the flag is on
without USD windows, healthcare catalog cards on `/v1/models`, and GPT-6.2
`configuration_update` Responses forwarding. Covered by
`tests/integration/test_wave_1124_night_gateway.py`.

### GPT-6.3 Astra catalog rates, capability doors, and healthcare configs ([#2755](https://github.com/naveenreddyalka/daari/issues/2755))

<!-- tracking:#2755 -->
**Status:** Done (2026-12-26). `_DEFAULT_MODEL_PRICES` pins `gpt-6.3-astra`
Standard $8/$40 (cached $0.40, 30m/12h writes $10/$20, ≥272K $16/$60) and
healthcare configs `gpt-6.3-astra-healthcare`, `gpt-6.1-terra-healthcare`,
and `gpt-6-luna-healthcare`. Cards advertise persistent reasoning plus
image/audio/video doors; Ultrafast is refused; `input_audio` hops off
text-only local tiers. Covered by `tests/unit/test_gpt_6_3_pricing.py`.

### Anthropic Resumable Messages beta — token, server_timeout, and stop_details honesty ([#2759](https://github.com/naveenreddyalka/daari/issues/2759))

<!-- tracking:#2759 -->
**Status:** Done (2026-12-26). `/v1/messages` keeps `resumption` and
`server_timeout_minutes` and forwards them on the Anthropic L6 hop with the
inbound `anthropic-beta` header. `server_timeout` round-trips instead of
collapsing to `end_turn`; L6 `stop_details` / `incomplete_content` echo to
the client; paused turns are not written to L0/L1. Covered by
`tests/unit/test_anthropic_resumption.py` and
`tests/integration/test_gateway_flow.py`.

### Gateway-flow fence for the 11-24/11-25 overnight effective_to pricing, reasoning order, local thinking, and stream-fallback panel wave ([#2466](https://github.com/naveenreddyalka/daari/issues/2466))

<!-- tracking:#2466 -->
**Status:** Done (2026-12-26). Hermetic fence for expired catalog
`effective_to` billing at the baseline rate, Responses interleaved reasoning
output order across a mocked L6 hop, local-tier thinking on chat / Responses /
Messages, and the Grafana `stream_fallback_continue` panel. Covered by
`tests/integration/test_wave_1124_1125_overnight_gateway.py`.

### Gateway-flow fence for the 11-26 to 11-28 tenancy, MCP Events, Ultrafast, and OpenRouter annotation wave ([#2544](https://github.com/naveenreddyalka/daari/issues/2544))

<!-- tracking:#2544 -->
**Status:** Done (2026-12-27). Hermetic fence for exclusive / byok-only
BYOK misses that must not return shared-pool 200, trusted-custom-host
refusal on a private frontier URL, MCP Events `events/list` + `events/poll`
smoke, GPT-6.2 Ultrafast allowlist 3× pricing, Seed-TTS catalog discovery,
and batch ChatAnnotation round-trip. Covered by
`tests/integration/test_wave_1126_1128_gateway.py`.

### Gateway-flow fence for the 11-28 to 11-29 BYOK triad, Safety Retention siblings, tool_search_call, and cancelled-Responses billing wave ([#2556](https://github.com/naveenreddyalka/daari/issues/2556))

<!-- tracking:#2556 -->
**Status:** Done (2026-12-27). Hermetic fence for BYOK `is_required`
model-scoped shared-capacity skip, ZDR Safety Retention google/other deny,
`tool_search_call` emission on `/v1/responses`, and cancelled native
Responses streams billing provider-reported usage. Covered by
`tests/integration/test_wave_1128_1129_gateway.py`.

### Gateway-flow fence for the 11-29 to 12-01 pre-auth spend, batch-image, LTS 1.108.21, and Carbon cliff wave ([#2567](https://github.com/naveenreddyalka/daari/issues/2567))

<!-- tracking:#2567 -->
**Status:** Done (2026-12-27). Hermetic fence for pre-authentication refusals
leaving usage/spend row counts unchanged, image-generation batches
round-tripping `BatchImageGenerationResponse` fields through `/results`, the
LiteLLM LTS **1.108.21** compare floor, and Gemini 4 Carbon/Argon list rates
on the frozen 2026-12-01 cliff plus a live L6 Carbon cost pin. Covered by
`tests/integration/test_wave_1129_1201_gateway.py`.

### Tests: keep the egress and offline guards off live DNS in the mocked suite ([#2729](https://github.com/naveenreddyalka/daari/issues/2729))

<!-- tracking:#2729 -->
**Status:** Done (2026-12-27). An autouse `hermetic_egress_dns` fixture in
`tests/conftest.py` swaps the default resolvers in `daari/security/egress_url.py`
and `daari/security/offline_mode.py`: real hostnames get a fixed public address
instead of live `getaddrinfo`, reserved TLDs and single-label names stay
unresolvable, and tests that patch `socket.getaddrinfo` still drive the
blocked-address checks. The default suite now passes on resolvers that map
provider hosts into 198.18.0.0/15. Covered by
`tests/unit/test_hermetic_egress_dns.py`.

### Anthropic Messages async tools: tool_result status, wait tool, async_tools discovery ([#2767](https://github.com/naveenreddyalka/daari/issues/2767))

<!-- tracking:#2767 -->
**Status:** Done (2026-12-27). `POST /v1/messages` keeps any `tool_result`
block carrying `status` (`running` / `complete`) on
`Message.anthropic_tool_result` and replays it verbatim on L6 Anthropic egress
(stream and non-stream share `to_anthropic_payload`). A turn with any
`status: running` result sets `cache_control_no_store`, so it is neither read
from nor written to L0/L1. `wait_<date>` server tools stay out of the local
function-tool list and ride `RequestMeta.anthropic_async_wait_tools` onto the
L6 payload unmodified; without an Anthropic L6 frontier the request fails 400
rather than dropping the tool. Anthropic model cards add
`capabilities.async_tools` (supported on catalog Claude 5.x only). Covered by
`tests/unit/test_anthropic_async_tools.py` and
`tests/integration/test_gateway_flow.py`.

### MCP tool-result images reach vision-capable tiers ([#2768](https://github.com/naveenreddyalka/daari/issues/2768))

<!-- tracking:#2768 -->
**Status:** Done (2026-12-28). `McpEgressProvider.call_tool(..., vision=True)`
keeps `type: "image"` result items (MCP `data`/`mimeType` or Anthropic
`source` base64/url shapes) on `InternalResponse.tool_images`; server-side
MCP rounds (`/v1/responses`, `/v1/messages`) set `vision` from the
capability catalog for the model that issued the tool call and attach the
images to the `tool` message. Non-vision tiers keep the `[image:<mime>]`
placeholder and log `mcp_egress_images_dropped` (`count`, `mime_types`,
`reason: non_vision_tier`). An image whose payload exceeds
`integrations.mcp_egress.max_result_chars` is dropped whole (never truncated
mid-base64) with `reason: oversized`. Images are taken from the
guardrail-checked result, so a blocked result carries none. Covered by
`tests/unit/test_mcp_egress_images.py` and
`tests/integration/test_gateway_flow.py`.

### Verified ZDR sieve ([#2769](https://github.com/naveenreddyalka/daari/issues/2769))

<!-- tracking:#2769 -->
**Status:** Done (2026-12-28). `provider.verified_zdr: true` (request body, or
`frontier.providers[].provider_floor.verified_zdr`) implies `zdr` and limits
L6 legs to slots declaring `verified_zdr: true` (plus `zdr: true`). When no such
slot remains the request fails 400 with the `ZdrUnavailable` pattern; local
tiers always satisfy it. `verified_zdr: true` with an explicit `zdr: false` is
a 400. The flag is a daari-side sieve and is not forwarded to OpenRouter (which
receives `zdr: true`). `POST /introspect` now reports `data_policy` (`zdr`,
`verified_zdr`, `local_only`, Safety Retention dials) — the policy every L6
leg enforces for the key, derived from slot floors and frontier dials, since
keys and teams carry no per-key ZDR config yet. Traces record `zdr_enforced`
(request ZDR or a `zdr_enforced` frontier step), and
`GET /v1/daari/traces?zdr_enforced=true|false` filters on it. Covered by
`tests/unit/test_verified_zdr.py` and `tests/integration/test_gateway_flow.py`.

### Ollama 0.40.23 GA decision models ([#2770](https://github.com/naveenreddyalka/daari/issues/2770))

<!-- tracking:#2770 -->
**Status:** Done (2026-12-28). `nemotron-3.5-decision`, `clef-2` (`clef-2:35b`),
and `d3.1-nano` (`d3.1-nano:2b`) join the built-in local decisions catalog, so
`POST /v1/decisions` and `POST /v1/extractions` route them to local Ollama
systemone. `normalize_decisions_model("clef-2")` now returns `clef-2` instead of
collapsing onto `clef` via the `clef-` prefix rule. `clef-2` and `d3.1-nano`
forward image inputs; `nemotron-3.5-decision` is text-only and refuses image
inputs with a 400 rather than ignoring them. Image-capable local decision ids
(`clef-2`, `d3.1-nano`, `d1-omni`, AutoTrust 35b / 27b-vl) carry the `vision`
capability on `GET /v1/models`. Covered by `tests/unit/test_decisions.py`.

### Batch-rate billing for frontier batch items ([#2771](https://github.com/naveenreddyalka/daari/issues/2771))

<!-- tracking:#2771 -->
**Status:** Done (2026-12-28). Frontier chat items drained by `/v1/batches`
on OpenAI, Anthropic, or OpenRouter bill at the provider's 0.5× batch rate
(`_BATCH_FACTORS` in `daari/pricing.py`). The batch factor replaces
`service_tier`, speed, and background-window multipliers and leaves local
tiers at $0. Spend rows carry a `batch_factor` column, the usage ledger
records the discount so budget headers and webhooks use it, and Prometheus
adds `daari_batch_discount_applied_total` / `daari_batch_discount_usd_total`.
Covered by `tests/unit/test_pricing_batch_factor.py` and
`tests/integration/test_gateway_flow.py`.

### Honor provider.tee and :tee slugs ([#2773](https://github.com/naveenreddyalka/daari/issues/2773))

<!-- tracking:#2773 -->
**Status:** Done (2026-12-28). `provider.tee: true` and `:tee` model slugs are
no longer dropped. OpenRouter legs forward the constraint (keeping the `:tee`
suffix), declared `frontier.providers[].tee` slots accept it, and escalation
with no capable slot raises `TeeUnavailable` (HTTP 400). `provider_floor.tee`
is tighten-only. Local serves record `tee_on_box` in the trace and
`daari_meta.tee_enforced: on_box`. Covered by
`tests/unit/test_provider_prefs_tee.py` and
`tests/integration/test_gateway_flow.py`.

### Keyed decisions questions with multi_choice and extract_* ([#2779](https://github.com/naveenreddyalka/daari/issues/2779))

<!-- tracking:#2779 -->
**Status:** Done (2026-12-28). `POST /v1/decisions` accepts a keyed `questions`
object alongside the list form and returns answers keyed by the same names.
`multi_choice` and the `extract_*` family run with judgments in one local or
L6 call that bills one ledger row, output guardrails screen their values, and
unknown question types return 400. Covered by
`tests/unit/test_decisions_questions_map.py` and `tests/integration/test_gateway_flow.py`.

### Claude 5.6 param_compat and thinking.display ([#2788](https://github.com/naveenreddyalka/daari/issues/2788))

<!-- tracking:#2788 -->
**Status:** Done (2026-12-29). `claude-opus-5-6` and `claude-sonnet-5-6` map
`disabled`, `between_tools`, and `budget_tokens` thinking to adaptive thinking
and forced `tool_choice` to `auto`, reporting each rewrite in `dropped_params`.
Adaptive thinking keeps `thinking.display` on every Anthropic model, client
display betas pass through, and `GET /v1/models` reports that Opus 5.6 cannot
disable thinking. Covered by `tests/unit/test_frontier_param_compat.py`,
`tests/unit/test_claude_5_6_pricing.py`, and `tests/integration/test_gateway_flow.py`.

### Anthropic structured outputs as output_config.format ([#2791](https://github.com/naveenreddyalka/daari/issues/2791))

<!-- tracking:#2791 -->
**Status:** Done (2026-12-29). Anthropic L6 requests carry JSON schemas in
`output_config.format` and no longer use the deprecated top-level
`output_format`. Covered by `tests/unit/test_anthropic_output_config.py`,
`tests/unit/test_frontier_tool_parity.py`, and `tests/integration/test_gateway_flow.py`.

### Mid-conversation system messages on Anthropic L6 ([#2789](https://github.com/naveenreddyalka/daari/issues/2789))

<!-- tracking:#2789 -->
**Status:** Done (2026-12-29). Supported Claude models keep validly placed
in-array system turns in `messages`, along with `clear_at`, `cache_control`, and
`tool_addition`/`tool_removal` blocks. Other models, invalid placements, and
local Ollama tiers still hoist them. Covered by `tests/unit/test_anthropic_hoist.py`
and `tests/integration/test_gateway_flow.py`.

### Anthropic inference_geo residency and US pricing ([#2792](https://github.com/naveenreddyalka/daari/issues/2792))

<!-- tracking:#2792 -->
**Status:** Done (2026-12-29). `/v1/messages` honors `inference_geo`, fails
closed when no L6 slot can serve `us`, returns `usage.inference_geo`, and bills
US-only Claude 4.6+ turns and batch items at 1.1×. `anthropic.inference_geo`
sets the default. Covered by `tests/unit/test_anthropic_inference_geo.py` and
`tests/integration/test_gateway_flow.py`.

### Transcription and rerank model discovery ([#2780](https://github.com/naveenreddyalka/daari/issues/2780))

<!-- tracking:#2780 -->
**Status:** Done (2026-12-29). `GET /v1/audio/transcriptions/models` and
`GET /v1/rerank/models` list known or declared local and frontier models with
modality metadata and the same auth and allowlist filtering as `GET /v1/models`,
which mirrors `transcriptions` and `rerank` in `capabilities`. Covered by
`tests/unit/test_asr_rerank_model_discovery.py` and `tests/integration/test_gateway_flow.py`.

### MCP egress PII scrub ([#2783](https://github.com/naveenreddyalka/daari/issues/2783))

<!-- tracking:#2783 -->
**Status:** Done (2026-12-29). Opt-in `integrations.mcp_egress.scrub_pii`, overridable per server, scrubs PII from outbound `tools/call` arguments with placeholders shared with the chat scrub, and records a stats counter and trace step. Covered by `tests/unit/test_mcp_egress_pii_scrub.py` and `tests/integration/test_gateway_flow.py`.

### Port-aware egress allowlist and MCP OAuth https floor ([#2781](https://github.com/naveenreddyalka/daari/issues/2781))

<!-- tracking:#2781 -->
**Status:** Done (2026-12-29). `trusted_custom_hosts` accepts `host:port` entries and host-only entries cover 80/443; other ports are refused unless allowlisted or in lab mode. MCP OAuth authorization and token URLs require https outside loopback. Covered by `tests/unit/test_egress_url_ports.py` and `tests/integration/test_gateway_flow.py`.

### Anthropic model_context_window_exceeded passthrough ([#2802](https://github.com/naveenreddyalka/daari/issues/2802))

<!-- tracking:#2802 -->
**Status:** Done (2026-12-29). `model_context_window_exceeded` round-trips on `/v1/messages` and `/v1/chat/completions`, streamed and non-streamed, and the truncated turn is never written to L0/L1. Covered by `tests/unit/test_stop_reason_honesty.py`, `tests/unit/test_cache_finish_reason_gate.py`, and `tests/integration/test_gateway_flow.py`.

### Messages context_management, compaction, and fallbacks passthrough ([#2803](https://github.com/naveenreddyalka/daari/issues/2803))

<!-- tracking:#2803 -->
**Status:** Done (2026-12-29). `/v1/messages` forwards `context_management`, `compaction`, and `fallbacks` verbatim on Anthropic L6, returns `compaction` blocks and context-management results, and reports the fields in `dropped_params` on local tiers. Turns with `compaction` blocks are never cached. Covered by `tests/unit/test_anthropic_messages.py` and `tests/integration/test_gateway_flow.py`.

### Skip decision guardrails on empty text ([#2804](https://github.com/naveenreddyalka/daari/issues/2804))

<!-- tracking:#2804 -->
**Status:** Done (2026-12-29). `kind: decision` rules skip empty or whitespace-only input and output without calling the decision backend, and count `guardrail_decision_skipped_no_text` in soft warnings. Covered by `tests/unit/test_guardrails_decision.py` and `tests/integration/test_gateway_flow.py`.

### Request redaction reaches every model-bound field ([#2807](https://github.com/naveenreddyalka/daari/issues/2807))

<!-- tracking:#2807 -->
**Status:** Done (2026-12-29). Input guardrail `redact` rewrites request messages, `kind: pii` works on input, streams send the redacted request, and `frontier.scrub_pii` covers tool-call arguments. Every rewrite also covers Anthropic replay text and status-bearing `tool_result` blocks. Covered by `tests/unit/test_guardrails.py`, `tests/unit/test_budget_client_ux.py`, and `tests/integration/test_gateway_flow.py`.

### Caller-scoped budget status endpoint ([#2790](https://github.com/naveenreddyalka/daari/issues/2790))

<!-- tracking:#2790 -->
**Status:** Done (2026-12-29). `GET /v1/budget` returns the calling key's key, team, and app-group budget windows with spend, remaining headroom, reset time, and state. It stays open after a budget is exceeded and consumes no quota. Covered by `tests/unit/test_budget_status_endpoint.py` and `tests/integration/test_gateway_flow.py`.

### Admin-gate main-port GET /metrics and dedicated scrape token ([#2805](https://github.com/naveenreddyalka/daari/issues/2805))

<!-- tracking:#2805 -->
**Status:** Done (2026-12-30). When a master key is set, main-port `GET /metrics` returns 403 for virtual keys; the master key and optional `observability.metrics_token` still scrape. The token cannot call other endpoints. Sidecar `metrics_port` stays auth-free. Refused tenant scrapes audit `auth.metrics_forbidden` and increment `daari_rejects_total{kind="metrics_forbidden"}`. Doctor tips `metrics_scrape` when key/team metrics and virtual keys are on without a scrape token. Covered by `tests/unit/test_metrics_auth.py` and `tests/integration/test_gateway_flow.py`.

### Surface Ollama in-stream error chunks ([#2815](https://github.com/naveenreddyalka/daari/issues/2815))

<!-- tracking:#2815 -->
**Status:** Done (2026-12-30). `OllamaExecutor.stream()` raises `OllamaStreamError` (an `OllamaRequestError`) when an HTTP 200 stream carries a non-empty `error` field. Both stream consumers then record a host breaker failure, fail over with the real cause in `stream_attempt_failed`, return the stream-error frame on the last tier, and keep the Ollama error text on the mid-stream continue and `stream_incomplete` paths. Covered by `tests/unit/test_ollama_stream_error_chunk.py` and `tests/integration/test_gateway_flow.py`.

### Output guardrails on every stream exit ([#2821](https://github.com/naveenreddyalka/daari/issues/2821))

<!-- tracking:#2821 -->
**Status:** Done (2026-12-30). Streamed cache hits (L0, org L0, L1, singleflight), `web_search_options`, `multi_agent.enabled`, deterministic tiers, `local_pool.frontier_fallback`, and partial text from failed streams now pass through the caller's output guardrails before any text is sent. Stored cache entries stay unchanged, and `stream_fallback_continue` is inactive while output rules apply. The OpenAI stream pool-fallback path also no longer crashes on invalid `usage_chunk` and `metrics.record` arguments. Covered by `tests/unit/test_stream_policy_parity.py` and `tests/integration/test_gateway_flow.py`.

### supported_endpoints on /v1/models cards ([#2818](https://github.com/naveenreddyalka/daari/issues/2818))

<!-- tracking:#2818 -->
**Status:** Done (2026-12-30). Model cards now list the daari routes each model serves, derived from the capability catalog and the decision, extraction, embedding, speech, transcription, and rerank model tables. The field is omitted when no route is known.

### Pass through OpenAI refusal content ([#2816](https://github.com/naveenreddyalka/daari/issues/2816))

<!-- tracking:#2816 -->
**Status:** Done (2026-12-30). `message.refusal` and `delta.refusal` from frontier and local OpenAI-compatible backends are carried on `InternalResponse.refusal` and emitted to chat clients with the upstream `finish_reason`, on both the relay and buffered stream paths. Refusal turns are not escalated or cached, output guardrails scan the refusal text, and `/v1/messages` returns it as text with `stop_reason: "refusal"`. Covered by `tests/unit/test_refusal_passthrough.py` and `tests/integration/test_gateway_flow.py`.

### Native Ollama frequency and presence penalties ([#2817](https://github.com/naveenreddyalka/daari/issues/2817))

<!-- tracking:#2817 -->
**Status:** Done (2026-12-30). `SamplingParams.ollama_options()` sends `frequency_penalty` and `presence_penalty` to Ollama under their own names and no longer synthesizes `repeat_penalty`. `presence_penalty` is not reported as dropped on Ollama turns and now splits the cache key. MLX and OpenAI-compat local tiers keep their earlier behavior. Covered by `tests/unit/test_sampling_params.py`, `tests/unit/test_sampling_end_to_end.py`, and `tests/unit/test_dropped_params.py`.

### LiteLLM 1.116.0 / 1.108.36 comparison floors ([#2819](https://github.com/naveenreddyalka/daari/issues/2819))

<!-- tracking:#2819 -->
**Status:** Done (2026-12-30). Promoted LiteLLM 1.116.0 GA and 1.108.36 LTS in the compare docs, kept 1.115.1 / 1.108.35 as history, named 1.117.0-rc.1 as a hold, and moved the vLLM reference in docs/setup/ollama.md to ≥ 0.36.0.

### Shadow routing rules ([#2782](https://github.com/naveenreddyalka/daari/issues/2782))

<!-- tracking:#2782 -->
**Status:** Done (2026-12-31). `routing.shadow_rules` copies a session-bucketed sample of a source model's traffic to a local tier or exact local model. Copies never change the client response or bill the caller's key; L6 targets honor `shadow_daily_usd`. Per-rule divergence lands in `daari stats` and traces mark copied requests. Covered by `tests/unit/test_shadow_rules.py` and `tests/integration/test_gateway_flow.py`.

### Enforce output rules on echoed Anthropic content blocks ([#2830](https://github.com/naveenreddyalka/daari/issues/2830))

<!-- tracking:#2830 -->
**Status:** Done (2026-12-31). Output guardrails rewrite L6 `/v1/messages` `anthropic_content` text, compaction summaries, and `incomplete_content` before delivery, on non-stream and stream in both `buffered` and `incremental` modes. A rewrite of signed thinking drops the block; a block returns the denial with no echoed provider text. Unchanged turns keep provider blocks byte-identical for replay. Covered by `tests/unit/test_anthropic_block_guardrails.py` and `tests/integration/test_gateway_flow.py`.

### Apply output rules to tool-call arguments, tool_use input, and reasoning ([#2837](https://github.com/naveenreddyalka/daari/issues/2837))

<!-- tracking:#2837 -->
**Status:** Done (2027-01-01). Output guardrails scan tool-call arguments, Anthropic `tool_use.input`, Responses `function_call` arguments, and `reasoning_content` on non-stream chat, Messages, Responses, and `/api/chat`. Streamed tool-call and thinking payloads are scanned before the client sees them in both `buffered` and `incremental` modes. Redact keeps JSON valid; block returns the denial without the original arguments. Covered by `tests/unit/test_guardrails_tool_reasoning.py` and `tests/integration/test_gateway_flow.py`.

### Preserve tool `strict` through Anthropic conversion and L6 ([#2838](https://github.com/naveenreddyalka/daari/issues/2838))

<!-- tracking:#2838 -->
**Status:** Done (2027-01-01). Messages ingress copies Anthropic tool-level `strict` onto `tools[].function.strict`, and Anthropic L6 egress copies that flag back onto the Messages tool. `strict: false` is preserved and omitted `strict` stays omitted. `cache_control`, advisor `model`, and computer-tool type preservation stay intact. Covered by `tests/unit/test_tool_strict.py` and `tests/integration/test_gateway_flow.py`.

### Bill Anthropic compaction `usage.iterations` ([#2831](https://github.com/naveenreddyalka/daari/issues/2831))

<!-- tracking:#2831 -->
**Status:** Done (2027-01-01). When `usage.iterations` summed tokens exceed top-level usage, daari bills the difference at catalog rates into the ledger, budget windows, `x-daari-cost-*` / response-cost headers, and Prometheus. On-demand compaction with zero top-level usage bills iteration tokens plus per-iteration cache-read/cache-write. Client-visible `usage.iterations` is unchanged. Covered by `tests/unit/test_compaction_usage_billing.py` and `tests/integration/test_gateway_flow.py`.

### llama.cpp local-engine floor → v1.3.0 GA ([#2832](https://github.com/naveenreddyalka/daari/issues/2832))

<!-- tracking:#2832 -->
**Status:** Done (2027-01-01). Compare, setup, and the llama.cpp operator guide pin **v1.3.0** as the OpenAI-compat local-engine floor and keep the v1.0.0 first-stable history link. The guide's Why section covers the persistent disk prompt cache (0600 files) and service-backed `llama serve`. Covered by `tests/unit/test_compare_floors_2832.py`.

### Queue usage-ledger writes off the serving hot path ([#2833](https://github.com/naveenreddyalka/daari/issues/2833))

<!-- tracking:#2833 -->
**Status:** Done (2027-01-01). `UsageLedger.record()` and the Postgres ledger enqueue upserts on a bounded in-memory queue drained by a background writer; the serving path no longer opens SQLite/Postgres or commits. Budget and request-quota reads flush first (`LEDGER_FLUSH_BOUND_RECORDS = 0`), a full queue falls back to a synchronous write, shutdown flushes, and `notify_recorded` still fires once per request. Covered by `tests/unit/test_ledger_write_queue.py` and `tests/integration/test_gateway_flow.py`.

### Provider message ids + Anthropic cache diagnostics passthrough ([#2834](https://github.com/naveenreddyalka/daari/issues/2834))

<!-- tracking:#2834 -->
**Status:** Done (2027-01-02). Anthropic L6 `/v1/messages` returns the provider `id` on stream and non-stream; other serves keep minted ids, and an L0 replay uses `msg_` plus the first 12 hex chars of the cache key. The `diagnostics` object is forwarded on Anthropic L6 and echoed on the response (including `null`); cache hits, local tiers, and non-Anthropic frontier report it in `dropped_params`. Covered by `tests/unit/test_anthropic_diagnostics.py` and `tests/integration/test_gateway_flow.py`.

### Local-engine prompt-cache tokens on usage ([#2839](https://github.com/naveenreddyalka/daari/issues/2839))

<!-- tracking:#2839 -->
**Status:** Done (2027-01-02). Ollama `prompt_eval_cached_count` and OpenAI-compat `usage.prompt_tokens_details.cached_tokens` set `daari_meta.cached_tokens` and streamed usage. Non-stream `/v1/chat/completions` always includes `prompt_tokens_details.cached_tokens` (`0` when unknown; L0/L1 equal `prompt_tokens`). Non-stream `/v1/messages` adds `cache_read_input_tokens` when known and non-zero. Covered by `tests/unit/test_local_prompt_cache_tokens.py` and `tests/integration/test_streaming_usage.py`.

## How to update

1. Mark tasks `[x]` when merged to `main`; add commit hash in **Notes** when helpful.
2. Refresh **Last updated** and pytest count after test changes.
3. Do not mark done without implementation — check `daari/cli/`, `tests/`, and `git log`.
4. Keep Phase B+ as preview; detail stays in [ROADMAP](prd/ROADMAP.md) and [phase-a.md](plans/phase-a.md). Forward work: [ROADMAP-v2](prd/ROADMAP-v2.md).
5. Append a new `###` section **above** `### Docs: spend export --tier filter ([#825](https://github.com/naveenreddyalka/daari/issues/825))

<!-- tracking:#825 -->
**Status:** Done (2026-09-20). Chargeback guide documents `daari spend export
--tier` with `asr` / `embed` examples. Covered by
`tests/unit/test_chargeback_docs.py`.

5. Append a new `###` section **above** `### Cache invalidate --help documents --token ([#826](https://github.com/naveenreddyalka/daari/issues/826))

<!-- tracking:#826 -->
**Status:** Done (2026-09-20). CLI help contract asserts `daari cache invalidate
--help` mentions `--token` for SSO daemon auth. Covered by
`tests/unit/test_cache_invalidate_cli_help.py`.

### Docs: cache invalidate --token ([#828](https://github.com/naveenreddyalka/daari/issues/828))

<!-- tracking:#828 -->
**Status:** Done (2026-09-20). `cli.md` and org-cache guide document
`cache invalidate --token` for SSO/master Bearer. Covered by
`tests/unit/test_cache_invalidate_docs.py`.
### Unit tests for ASR frontier_fallback findings ([#834](https://github.com/naveenreddyalka/daari/issues/834))

<!-- tracking:#834 -->
**Status:** Done (2026-09-20). Direct unit coverage for
`asr_frontier_fallback_findings`. Covered by
`tests/unit/test_config_validate.py`.

## How to update` (unique `<!-- tracking:#N -->` comment). If two PRs conflict here, keep **both** sections.
