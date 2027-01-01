# daari — Enterprise gap scan (living PRD)

> Maintained by the daily **prd-cycle** automation ([docs/automations/prd-cycle.md](../automations/prd-cycle.md)).
> Mandate: fastest credible path to a production-grade router enterprises run
> instead of LiteLLM, Portkey, Kong AI Gateway, or a cloud gateway — and keep
> the `auto-dev` backlog fed with the next most valuable work.
> Scoring: impact 1–5 (adoption/retention weight), effort 1–5 (subsystems touched,
> invasiveness). Priority label = impact − effort (≥3 → P1, 1–2 → P2, ≤0 → P3).
> Keep under ~300 lines; prune rows that ship or go stale.
> Phase-E org cache/learning spec: [phase-e-enterprise.md](phase-e-enterprise.md).

---

## Where daari stands (verified in-tree, 2027-01-01 pm)

**Loop velocity.** Morning scan filed four (eligible was 6).
Since then **576 ledger-queue shipped**. Eligible `auto-dev` is
now **9** (8–19 band) → file **at most one** real product delta.
Keep the CI-pinned Sol promo cue (`test_sol_promo_end_date`:
gpt-5.6 → baseline **2026-11-30**).

**Outward.** Still flat on GA bars: LiteLLM 1.116.0 GA + LTS
1.108.36 (1.117.0-rc.1 hold); llama.cpp v1.3.0 GA (numbered
b13879–b13893 only); Ollama 0.40.26 GA / 0.41.0-rc3 desktop-only
(official 0.40.26 notes still omit an agent runtime); vLLM 0.36.0;
Kong 2.4.2; Portkey 2.37.1; semantic-router 1.6.0; OptiLLM 0.4.3;
Anthropic 12-22; OpenAI dated changelog 12-21; OR python-sdk
**1.3.360** (Speakeasy regen, no wire changes); MCP spec
2026-07-28 (next spec 2027-03-30; 01-06 SEP review); A2A 1.0.1;
GPTCache/RouteLLM dormant. OpenAI deprecations page is the mover:
Speech TTS **2027-01-06**, chat 4o/4.1 **01-14**, audio/realtime
**01-20**.

**Inward (verified on `775ab5f3`).** Queued ledger writes shipped
(576). Still open from the morning filings: nested
`background_options.completion_window` (581), operator TTFT bound
(582), OpenAI Costs/Usage reconcile (583), engine-reported context
windows (584), cache `diagnostics` (577), local prompt-cache
tokens (580). **New defect:** `_DEFAULT_MODEL_LIFECYCLE` has no
TTS rows, and `matching_model_key` prefix-matches speech ids onto
chat keys — `tts-1` stays `active` with no date; `gpt-4o-mini-tts`
advertises **2027-01-14** instead of **2027-01-06**;
`gpt-4o-transcribe` / `gpt-4o-mini-transcribe` would 410 on
**01-14** while OpenAI serves them until **02-26** (585).
Verified fine — never file: upstream 429/529 typed overload
envelopes with `Retry-After`; streamed tool-argument scan; rolling
budget windows; decisions/systemone screening; key-rotation grace.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 585 | **OpenAI TTS/ASR lifecycle calendar is wrong**: Speech models `tts-1` / `tts-1-hd` have no builtin row (stay `active`); `gpt-4o-mini-tts*` prefix-matches `gpt-4o-mini` and advertises 01-14 instead of the **2027-01-06** Speech shutdown; `gpt-4o-transcribe*` prefix-matches `gpt-4o` and would 410 on 01-14 while OpenAI serves until 02-26. Doctor never inspects `tts.model` / `asr.model`. Local Phonon clients still post `tts-1` | 5 | 2 | [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations.md) (TTS 01-06, transcribe 02-26) | On-box calendar + 410 only the off-box hop; local TTS keeps `/v1/audio/speech` after OpenAI removes the Speech models | Filed [#2852](https://github.com/naveenreddyalka/daari/issues/2852) |
| 581 | **Responses `background_options.completion_window` unbilled**: the background discount (`2h` −30%, `8h` −40%) bills only from the legacy top-level `completion_window` field (#2377); the shape OpenAI now documents — `background_options: {completion_window}` — has zero in-tree hits, so the ledger overbills background jobs 30–40% vs the invoice and local serves never declare it in `dropped_params` | 3 | 1 | [OpenAI Responses background windows](https://developers.openai.com/api/docs/changelog) | The on-box ledger and budgets must match the invoice without a cloud control plane; one normalize step keeps both wire shapes honest | Filed [#2846](https://github.com/naveenreddyalka/daari/issues/2846) |
| 582 | **No operator TTFT bound with tier fallback**: `aiter_with_ttft_deadline` binds only when the client sends a deadline; `stream_idle_timeout_seconds` (#973) emits an in-band error at the gateway edge instead of escalating — a wedged local engine turns into a client-visible error while healthy tiers sit idle | 4 | 3 | LiteLLM 1.114.x `stream_ttft_timeout` | The router owns the ordered tier chain on one box: first-token silence should be a breaker event plus fallback, not a dead request | Filed [#2847](https://github.com/naveenreddyalka/daari/issues/2847) |
| 583 | Ledger reconcile is Anthropic-only: #2033 compares the ledger to Anthropic Usage/Cost Analytics, but `GET /v1/organization/costs` / usage have zero hits — OpenAI-served L6 spend is never checked against the invoice while hand-pinned prices drift | 3 | 2 | [OpenAI Costs API](https://developers.openai.com/api/docs/changelog) / LiteLLM spend reconciliation | Drift detection with only an aggregate Admin-key query leaving the box, mirroring the existing Anthropic path | Filed [#2848](https://github.com/naveenreddyalka/daari/issues/2848) |
| 584 | Local context windows are static guesses: `routing.context_windows` defaults (8K/32K/128K) feed failover, compact-to-fit, and model cards; Ollama `/api/show` `model_info` and llama.cpp v1.3.0 usable `context_length` are never probed — wrong values overfeed small models or waste cheap tiers on premature escalation | 4 | 2 | [llama.cpp v1.3.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.3.0) `context_length` / Ollama `/api/show` | The executing engine is on the same box and knows its limits; probing beats every operator-maintained model table | Filed [#2849](https://github.com/naveenreddyalka/daari/issues/2849) |
| 580 | Local-engine prompt-cache tokens never reach usage: Ollama `prompt_eval_cached_count` is unread, OpenAI-compat `prompt_tokens_details.cached_tokens` is dropped, and non-stream chat usage omits the cached-token field streams already emit | 3 | 2 | [Ollama usage](https://docs.ollama.com/api/usage) | Cache-hit honesty covers L0/L1 **and** the warm prefix sitting behind L3–L5 | Filed [#2839](https://github.com/naveenreddyalka/daari/issues/2839) |
| 577 | Cache diagnostics dead through daari: every Messages response re-mints `msg_{uuid4}` and discards the provider id, and the GA `diagnostics` object is forwarded nowhere — clients opting in get `previous_message_not_found` forever, local serves never report the drop (562 remainder promoted) | 3 | 2 | [Anthropic cache diagnostics](https://platform.claude.com/docs/en/build-with-claude/cache-diagnostics) | Only daari also serves from a local cache: pass provider diagnostics through on L6, answer honestly (`dropped_params`) when the turn never left the box | Filed [#2834](https://github.com/naveenreddyalka/daari/issues/2834) |
| 576 | **Ledger writes on the serving hot path**: `UsageLedger.record()` opened a fresh SQLite connection and committed under a process-global lock on every serve — L0/L1 hits included | 4 | 3 | [LiteLLM 1.116.0](https://github.com/BerriAI/litellm/releases/tag/v1.116.0) queued spend default | Cache-hit p50 is the product claim; a pending-spend view keeps accounting exact without a reconciliation job | **Shipped** (01-01) |
| 573, 578–579 | Output-guardrail + schema honesty wave: echoed Anthropic blocks scanned (573); tool-call arguments, `tool_use.input`, streamed deltas, and reasoning scanned (578); tool `strict` preserved through Messages↔Chat conversion and L6 (579) | 4–5 | 1–2 | LiteLLM / Kong AI Sanitizer / Anthropic strict tools | Agent traffic is tool-call traffic; the on-box audit trail matches what the client received | **Shipped** (12-31→01-01) |
| 574 | Compaction spend unbilled: `usage.iterations` echoed but never billed | 4 | 2 | [Anthropic compaction usage](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold#understanding-usage) | Ledger counts the summarization pass the invoice charges for | **Shipped** (01-01) |
| 575 | llama.cpp floor → **v1.3.0 GA** (persistent disk prompt cache, `llama serve` service mode, shared-prefix scheduling, usable `context_length`) | 3 | 1 | [llama.cpp v1.3.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.3.0) | Floor honesty is a CI-pinned sales claim | **Shipped** (01-01) |
| 572 | **Output guardrails skipped on stream early exits**: streamed L0/L1/org/singleflight hits, `web_search_options`, `multi_agent`, deterministic tiers, pool fallback, and failed or continued streams emitted text unscanned | 5 | 2 | [LiteLLM guardrails](https://docs.litellm.ai/docs/proxy/guardrails/quick_start) / [Kong AI Sanitizer](https://developer.konghq.com/plugins/ai-sanitizer/) | One enforcement step at every stream exit applies each caller's profile to a shared cache | **Shipped** (12-30) |
| 567–571 | LiteLLM 1.116.0-GA parity wave: Ollama in-stream error surfacing (breaker honesty), OpenAI `refusal` passthrough, native Ollama penalties, `supported_endpoints` on model cards, LiteLLM 1.116.0/1.108.36 floors + vLLM setup drift | 3–4 | 1–2 | LiteLLM 1.116.0 (#58670, #58564, #59234, #59859) | Local tiers are the core path: breakers, caches, and `dropped_params` must tell the truth | **Shipped** (12-30→12-31) |
| 566 | **Request redaction never reaches the model**: input guardrail `redact` is discarded, input `kind: pii` is a no-op, plain streams keep a pre-policy copy, and replay fields plus `tool_calls` arguments bypass the PII scrub and tool-result redaction | 5 | 2 | [LiteLLM PII masking](https://docs.litellm.ai/docs/proxy/guardrails/pii_masking_v2) / [Kong AI Sanitizer](https://developer.konghq.com/plugins/ai-sanitizer/) | Redaction runs on the caller's machine before any byte leaves; one rewrite of every text-bearing field keeps local tiers, cache keys, and L6 consistent | **Shipped** (12-30) |
| 565 | **`/metrics` tenant gate**: the route has no role gate — any tenant virtual key scrapes every tenant's per-key/team budget, rate-limit, and key-expiry series; and the only external scrape credential is the master admin key itself. Gate to master key or a new dedicated `observability.metrics_token` | 4 | 2 | Portkey 2.37.0 `PROMETHEUS_BEARER_TOKEN` + metrics-off default | One route gate on-box, rendered from the same stores that enforce budgets — no control-plane RBAC service, and the admin key stays out of Prometheus config | **Shipped** (12-30) |
| 564 | Guardrail no-text honesty: `kind=decision` rules judge empty strings — image-only messages and no-argument MCP tool calls burn a local systemone call on `""`, and `on_error: block` blocks content that had nothing to scan; skip + mark skipped instead | 3 | 1 | Portkey 2.37.1 skipped-checks fix | The wasted judgment is a local inference queuing behind real L3–L5 traffic; skipping is cheaper and more honest on-box than any hosted guardrail chain | **Shipped** (12-29) |
| 563 | **`model_context_window_exceeded` collapse**: the stop maps to `"stop"` (preserve set misses it), `_INCOMPLETE_FINISH_REASONS` misses it, so the truncated turn is cached into L0/L1 and replayed as a clean stop | 4 | 1 | Anthropic Messages stop_reason enum / LiteLLM passes it through | Stop honesty is load-bearing for the local cache tiers: a hosted proxy lying wastes one request, daari caching the lie replays the truncated answer forever | **Shipped** (12-29) |
| 562 | Remaining dropped Messages features: `context_management`, on-demand `compaction`, `fallbacks` shipped; the cache-`diagnostics` remainder is now row 577 | 3 | 2 | Anthropic Messages API | Forward verbatim on L6, report in `dropped_params` when a local tier serves | **Shipped** (12-29) |
| 557 | **Anthropic structured outputs on L6**: send `output_config.format` instead of the deprecated top-level `output_format` | 5 | 1 | Anthropic [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) | One schema dialect on-box: local Ollama `format` enforcement and a valid L6 shape from Messages or Chat Completions clients | **Shipped** (12-29) |
| 558 | Claude 5.6 param_compat: always-on thinking, forced `tool_choice`, keep `thinking.display` (`summarized`/`updates`/`titles`) | 5 | 2 | Anthropic [Opus 5.6 migration](https://platform.claude.com/docs/en/models/opus-5-6/migration-guide) | Per-model rules translated on-box, reported in `dropped_params` | **Shipped** (12-29) |
| 559 | Mid-conversation system messages kept in place on L6 instead of hoisted to top-level `system` | 5 | 2 | Anthropic [mid-conversation system messages](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages) | Same history shaped per engine: hoisted for Ollama templates, append-only for Claude | **Shipped** (12-29) |
| 560 | `inference_geo` residency passthrough + `usage.inference_geo` + US 1.1x uplift billing | 5 | 2 | Anthropic [data residency](https://platform.claude.com/docs/en/manage-claude/data-residency) | Fail-closed residency on the only leg that leaves the box, ledger matches the invoice | **Shipped** (12-29) |
| 561 | Caller budget status: `GET /v1/budget` returns the calling key's windows; today only single-window headers and an admin inventory exist, and exceeded callers get 402 | 3 | 2 | [Kong AI Gateway 2.4.0](https://developer.konghq.com/ai-gateway/changelog/) `ai-budget-status` | Pre-flight headroom from the on-box ledger without a Konnect control plane | **Shipped** (12-30) |
| 551–555 | Claude 5.6 catalog + interleaved thinking signatures; Resumable Messages; speech `languages`; LiteLLM 1.115.1 / Ollama 0.40.26 / vLLM 0.36.0 floors | 3–5 | 1–3 | Anthropic / LiteLLM / OR | Stop honesty + FinOps + compare floors | **Shipped** (12-24→12-26) |
| 556 | MCP egress PII scrub: extend `scrub_pii` (Trust PRD T5c) to outbound `tools/call` arguments | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | The scrub runs on-box before anything leaves the machine — no hosted DLP in the path | **Shipped** (12-29) |
| 550 | Images from MCP tools: Anthropic's MCP connector beta (`mcp-client-2026-11-21`) returns tool-produced images in `mcp_tool_result`; daari's bridge (`providers/mcp_egress.py`) joins text items only and placeholders non-text | 3 | 2 | Anthropic Messages API 12-18 | Local MCP egress can pass image blocks to vision-capable local tiers without a hosted connector | **Shipped** (12-28) |
| 549 | Shadow routing rules: per-source-model traffic copies pinned to a BYOK key or exact endpoint, session-bucketed `sample_percent`, CRUD + targets listing | 3 | 3 | OpenRouter SDK 1.3.326 12-19 | Shadow a frontier model onto a **local tier** under real load before cutting over — no cloud workspace or shadow key needed | **Shipped** (12-31) |
| 548 | **Lt live-fetch SSRF**: `_run_live_fetch` GETs prompt-supplied URLs (`fetch <url>` in any chat message) with `follow_redirects=True` and zero egress guards — cloud-metadata / private-network read primitive for any key holder; zero test coverage | 5 | 1 | LiteLLM 1.114.1 wave / Portkey 2.37.0 hardened this exact class this week | Guard already on-box: `daari/security/egress_url.py` (#1214) + `TRUSTED_CUSTOM_HOSTS` — one call site to wire, no hosted policy service | **Shipped** (12-18) |
| 547 | Verified ZDR honesty (now a public OR tier, blog 12-21, with canary retention/model-swap probes + a provider security-transparency table): `verified_zdr` sieve, current-key `data_policy`, exporter `zdr_enforced` filter | 4 | 2 | OpenRouter Verified ZDR launch 12-21 / SDK 1.3.319–322 | On-box ZDR/trace honesty without a hosted OR round-trip; daari has ZDR + Safety Retention + traces, no verified sieve or key data_policy | **Shipped** (12-28) |
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (`nemotron-3.5-decision`, `clef-2`, `d3.1-nano`); today `clef-2` **misroutes to `clef`** via the prefix rule, the other two 400 | 4 | 2 | Ollama 0.40.23 GA 12-14 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | **Shipped** (12-28) |
| 545 | Batch-rate billing honesty (narrowed from the Kong 2.4.x cluster — models-list filtering verified already in tree): batch-executed frontier items bill 1.0× today, provider invoices are 0.5×; add a Kong-`batch_factor`-style discount wired into ledger/budgets/Prometheus. Kong `output_file_id` repeat-read metering stays on watch | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | On-box ledger matches the provider invoice; budgets stop burning 2× on overnight batch jobs — no Konnect round-trip | **Shipped** (12-28) |
| 544 | llama.cpp v1.2.0 engine doors: `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url (v1.3.0 adds service-mode `llama serve`; floor bump is row 575) | 3 | 1 | llama.cpp v1.2.0→v1.3.0 | Decisions facade gets a second native engine, no hosted round-trip | Docs **Shipped** (12-23); engine doors Watch |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` + `multi_choice` questions/answers (SDK 1.3.321) on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 / SDK 1.3.321 | Local System One can judge+extract without a hosted OR round-trip | **Shipped** (12-28) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528–537, 539–543 | Condensed shipped: Claude L6 wave, TEE, STT discovery, Portkey egress, GPT-6.3 Astra, async tools, Decisions v1, BYOK/retention/healthcare/Seed-TTS fences | 2–5 | 1–3 | Anthropic / LiteLLM / OR / OpenAI / Portkey | Stop honesty + FinOps + catalog | **Shipped** (12-01→12-29) |
| 62–67 | Inventory; guardrail profiles; web-ui pagination; nested usage | 4–5 | 2–3 | OR / LiteLLM / Portkey | Ledger meters; console | **Shipped** |
| 6 | Hot-reload `config.yaml` | 3 | 2 | LiteLLM config ownership | **Shipped** | Shipped |
| 19 | Config ownership for `routing.compact_to_fit.*` | 3 | 2 | LiteLLM config ownership | Shipped | Shipped |
| 20 | Doctor tip when compact_to_fit is enabled | 2 | 1 | — (ops honesty) | Shipped | Shipped |
| 21 | Hermetic pin: compact_to_fit in config + routing-tiers | 2 | 1 | — (docs regression) | Shipped | Shipped |
| 22 | `daari_meta` + stats when compact_to_fit actually trims | 3 | 2 | LiteLLM compact telemetry | Shipped | Shipped |
| 23 | Opt-in fail-closed MCP when key has no MCP grant | 4 | 2 | LiteLLM `require_key_mcp_access_defined` | Shipped | Shipped |
| 24 | Grafana panel for `compact_to_fit_applied` | 2 | 1 | LiteLLM spend dashboards | Shipped | Shipped |
| 25 | Dedicated stats/Prom counter for MCP grant fail-closed | 3 | 1 | LiteLLM MCP 403 metrics | Shipped | Shipped |
| 26 | Refuse MCP `initialize` when key has no grant | 4 | 1 | LiteLLM initialize 403 | Shipped | Shipped |
| 27 | Stats for estimated tokens dropped by compact-to-fit | 3 | 2 | LiteLLM compact telemetry | Shipped | Shipped |
| 28 | Refresh compare-litellm for LiteLLM 1.104 GA | 2 | 1 | LiteLLM release notes | Shipped | Shipped |
| 8 | Full DCR; A2A; Realtime/WS; OpenAI Live; stdio MCP; M365; FIPS; HIPAA BAA | 2–4 | 3–5 | Portkey / Kong / LiteLLM | Demand-triggered | Watch |

Watch rows (eligible **9** at this scan — one filing, row 585):
open watch row **538**; LiteLLM **1.116.0** remainder (salt-key
boot rotation — likely N/A) + **1.114.x** remainder
(`scheduled_pricing`, `latest`-alias governance);
**1.117.0-rc.1** hold until GA; Kong **2.2.4** LTS-line MCP/A2A +
**2.4.2** rate-limit counter compat; **Ollama native agent
runtime** (`ollama run -x`, PR 20443) — still not in 0.40.26 GA
notes; 0.41.0-rc3 is desktop-only; MCP **TS SDK 2.6.0 Events
extension** (SEP-3415, beta; next spec 2027-03-30); 544 engine
doors remainder (v1.3.0 service-mode `llama serve`); OpenAI
per-key spend limits (429 `api_key_spend_limit_exceeded` — daari
already wraps upstream 429/529; file only if typed-code
passthrough demand appears); OpenAI chat 4o/4.1 **01-14** already
pinned; audio/realtime **01-20** and Live stay demand row 8;
`whisper-1` / transcribe **02-26** ride with 585; OR SDK
**1.3.360** (Speakeasy regen); vLLM `/v1/realtime` + `/render`;
OptiLLM / semantic-router library plane (never file without a
daari defect); OpenAI gpt-6.2-cyber + gpt-live-1.2 catalog;
Google Cloud Opus `speed:"fast"`; Astra/Sol for Law + Rosalind;
Kong Cedar / Token Vault / A2A / SCIM / Web IQ —
demand-triggered.
Shipped bands: compact-to-fit + MCP grant + BYOK triad + speech
batches + retention/ZDR/EFS + healthcare + Seed-TTS +
`tool_search_call` + cancelled-Responses + TEE + batch billing.

---

## Path to enterprise-grade — next 5 milestones

1. **Multi-tenant trust** — the full output-guardrail chain is now
   **Shipped**: stream exits (572), echoed blocks (573), tool-call
   arguments + `tool_use.input` + streamed deltas + reasoning
   (578). **Shipped** earlier: request redaction (566), `/metrics`
   gate (565), no-text skip (564), egress allowlist (537), MCP PII
   scrub (556), `inference_geo` (560).
2. **Serving-path performance and resilience** — ledger-queue
   writes (576) **Shipped**. **Filed**: operator TTFT bound with
   tier fallback on first-token silence (582 → #2847, LiteLLM
   `stream_ttft_timeout` parity). Bench with `scripts/bench_load.py`.
3. **FinOps that matches the invoice** — compaction billing (574)
   **Shipped**. **Filed**: nested `background_options` discount
   billing (581 → #2846); local prompt-cache tokens on usage
   (580 → #2839); OpenAI Costs/Usage reconcile twin to the
   Anthropic #2033 path (583 → #2848).
4. **Local-tier serving honesty** — tool `strict` conversion (579)
   and llama.cpp v1.3.0 floors (575) **Shipped**. **Filed**:
   provider message ids + cache `diagnostics` passthrough (577 →
   #2834); engine-reported context windows (584 → #2849);
   TTS/ASR retirement calendar + prefix collision (585 → #2852)
   before the 01-06 Speech shutdown. Watch: 544 engine-door
   remainder and Ollama's agent runtime.
5. **Compare floors + demand row 8** — all floors current
   (LiteLLM 1.116.0/1.108.36, llama.cpp v1.3.0, Ollama 0.40.26,
   vLLM 0.36.0). Open regressions remain on the local E2E
   watchdog. OR SCIM/capacity (538) and DCR / A2A / Realtime /
   FIPS / BAA only on buyer pull.

---

## Changelog

- **2027-01-01 pm (eligible 9 → one filing; TTS lifecycle defect)**
  — Inward: ledger-queue writes (576) **Shipped** after the
  morning scan; eligible is **9** (8–19 band). Filed **one** P1:
  OpenAI Speech TTS shutdown **2027-01-06** is missing from the
  builtin lifecycle calendar, and chat-prefix matching assigns
  the wrong dates to `gpt-4o-mini-tts*` / `gpt-4o-transcribe*`
  (new 585 → #2852). Outward: GA bars flat; OR SDK 1.3.360 is a
  no-change regen; Ollama 0.41.0-rc3 is desktop-only; OpenAI
  deprecations page is the dated mover.

- **2027-01-01 (overnight drain to 6 → four filings; outward flat)**
  — Inward: four autodev PRs merged overnight — rows 574
  (compaction billing), 575 (llama.cpp floors), 578 (tool-call
  guardrails), 579 (tool `strict`) all **Shipped**; eligible fell
  to **6**. Filed **four**, all verified in-tree: nested
  `background_options.completion_window` unbilled and unforwarded
  (new 581 → #2846); no operator TTFT bound with tier fallback —
  idle timeout only errors at the edge (new 582 → #2847); ledger
  reconcile Anthropic-only, OpenAI Costs/Usage never queried (new
  583 → #2848); static `routing.context_windows` guesses vs
  engine-reported limits (new 584 → #2849). Verified fine — never
  file: upstream 429/529 → typed overload envelope with provider
  `Retry-After` (#2348); streamed tool deltas held + scanned since
  the 578 fix. Outward: every bar flat (holiday window); OR SDK
  1.3.359 is a no-change regen; MCP blog still 12-17.

- **2026-12-31 pm (eligible 7 → three filings, two P1)** —
  Inward: echoed-block output guardrails (573) **Shipped**.
  Eligible was **7** (under 8). Filed **three**, all verified
  in-tree: output rules skip tool-call arguments, `tool_use.input`,
  streamed tool deltas, and `reasoning_content` (new 578 → #2837,
  P1); tool `strict` dropped on Messages↔Chat conversion and
  Anthropic L6 (new 579 → #2838, P1); local-engine prompt-cache
  tokens unread and omitted from non-stream usage (new 580 →
  #2839). Outward: flat since the morning scan; LiteLLM
  1.117.0-rc.1 still on hold; Ollama 0.40.26 official notes still
  omit an agent runtime.

- **2026-12-31 (deepest drain — eligible 3; five filings, one P1;
  llama.cpp v1.3.0 GA)** — Condensed: overnight shipped 549 and
  567–572; filed 573–577 including echoed-block guardrail bypass
  and hot-path ledger writes. Outward: llama.cpp v1.3.0 GA.

- **2026-12-29 → 12-30** — Condensed: LiteLLM 1.116.0-GA parity
  wave (567–571); stream-exit guardrails (572); request redaction
  (566); `model_context_window_exceeded` cache honesty (563);
  Messages passthrough (562); guardrail no-text skip (564);
  `/metrics` tenant gate (565).

- **2026-12-28 → 10-28** — Condensed: Claude Opus/Sonnet 5.6 GA
  (551) + interleaved thinking signatures (555); GPT-6.3 Astra
  (542); Resumable Messages (552); TEE (535); Verified ZDR (547);
  live-fetch SSRF (548); 474–544 filing bands.
