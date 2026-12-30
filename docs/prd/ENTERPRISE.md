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

## Where daari stands (verified in-tree, 2026-12-30 pm)

**Loop velocity.** No merges since the morning scan. Eligible
`auto-dev` backlog **9** (8–19 band) → filed **one** P1 defect (572).
Two more verified defects (573, 574) wait for the next run. Keep the CI-pinned Sol promo cue (`test_sol_promo_end_date`:
gpt-5.6 → baseline **2026-11-30**).

**Outward.** Flat since the morning scan. LiteLLM **1.116.0 GA** +
**LTS 1.108.36**, 1.117.0-rc.1 on hold; Ollama 0.40.26 (agent runtime
still absent); vLLM 0.36.0; llama.cpp b-tags (GA v1.2.0); Kong 2.4.2;
Portkey 2.37.1; OptiLLM 0.4.2; semantic-router 1.6.0; Anthropic 12-22;
OpenAI 12-21; OR changelog 12-03 / blog 12-21 / python-sdk 1.3.358;
MCP spec 2026-07-28; A2A 1.0.1; GPTCache/RouteLLM dormant.

**Inward (reproduced on `7bccefff`).** Output guardrails run on every
non-stream answer, but streams enforce them only on the main
generation path. `route()` caches the raw answer, so repeating a
redacted prompt with `stream: true` returns the secret from L0 on
`/v1/chat/completions` and `/v1/messages`; the same leak crosses
guardrail profiles and covers web-search, multi-agent, deterministic,
pool-fallback, and failed-stream exits (572). Separately, `/v1/messages`
echoes the provider's `anthropic_content` blocks whenever a thinking or
compaction block is present, so the guardrail hit is counted while the
client receives the original text (573). Compaction usage in
`usage.iterations` is echoed to the client and never billed (574).
Verified fine — never file: decisions/systemone guardrail screening
exists (#1476/#1589); key rotation has a 24h grace overlap (#377);
batches/traces have sqlite|postgres backends; plain-text L6 answers
and the main stream generation path enforce output rules.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 572 | **Output guardrails skipped on stream early exits**: `route()` caches raw answers, and streamed L0/L1/org/singleflight hits, `web_search_options`, `multi_agent`, deterministic tiers, pool fallback, and failed or continued streams emit text unscanned — a repeated prompt or another tenant's cached answer leaks | 5 | 2 | [LiteLLM guardrails](https://docs.litellm.ai/docs/proxy/guardrails/quick_start) / [Kong AI Sanitizer](https://developer.konghq.com/plugins/ai-sanitizer/) | Most answers come from the on-box cache and tools; one enforcement step at every stream exit applies each caller's profile to a shared cache | Filed [#2821](https://github.com/naveenreddyalka/daari/issues/2821) |
| 573 | **Output guardrails bypassed by echoed Anthropic blocks**: `check_output` rewrites only `content`, while `/v1/messages` (non-stream + stream, both modes) emits `anthropic_content` verbatim when a thinking or compaction block exists — the hit is counted and the secret is delivered. Compaction summaries and `incomplete_content` are never scanned; signed compaction blocks cannot be rewritten | 5 | 2 | [LiteLLM 1.116.0 #54239](https://github.com/BerriAI/litellm/pull/54239) | Claude 5.6 thinking is always on; the on-box guardrail audit trail must match what the client received | Next to file (cap) |
| 574 | Compaction spend unbilled: Anthropic excludes compaction tokens from top-level `usage` (zero on on-demand compaction) and reports them only in `usage.iterations`, which daari echoes but does not bill. Replayed `compaction` blocks are also flattened to plain text on ingress | 4 | 2 | [Anthropic compaction usage](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold#understanding-usage) | Budgets and the ledger must count the summarization pass the invoice charges for | Next to file (cap) |
| 567 | **Ollama in-stream errors swallowed**: a 200-stream `{"error": ...}` chunk is skipped by both consumers — the host breaker records success, non-last tiers fall back as `empty_response`, the last tier serves an empty clean `stop`, and partial-output failures lose the real cause to `missing_finish_reason` | 4 | 1 | [LiteLLM 1.116.0 #58670](https://github.com/BerriAI/litellm/pull/58670) | The local tiers are the core path: per-host breakers and failover (#974) must see the real cause, and an empty fabricated `stop` must never be served or cached | Filed [#2815](https://github.com/naveenreddyalka/daari/issues/2815) |
| 568 | OpenAI `refusal` content dropped: `message.refusal` / `delta.refusal` read nowhere (`openai_executor` ~L141/L219, `frontier` ~L962), facade never emits the field — a structured-outputs refusal surfaces as an empty completion with a clean stop | 4 | 2 | [LiteLLM 1.116.0 #58564](https://github.com/BerriAI/litellm/pull/58564) | Same honesty class as 563: a proxy dropping a refusal loses one response, daari caching the empty turn replays the lie; vLLM/llama-server local backends emit refusals too | Filed [#2816](https://github.com/naveenreddyalka/daari/issues/2816) |
| 569 | Ollama penalties remapped/dropped: `frequency_penalty` lossy-converted to a synthesized `repeat_penalty`, `presence_penalty` dropped with a false "no local equivalent" note — Ollama's `options` accepts both natively | 3 | 1 | [LiteLLM 1.116.0 #59234](https://github.com/BerriAI/litellm/pull/59234) | param_compat honesty: silently different sampling on L3–L5 vs L6 poisons cascade comparisons and cache-vs-fresh diagnostics | Filed [#2817](https://github.com/naveenreddyalka/daari/issues/2817) |
| 570 | Endpoint discovery: model cards carry rich capabilities but no `supported_endpoints`, so a client can't tell a decision model 400s on chat until the wrong door answers | 3 | 2 | [LiteLLM 1.116.0 #59859](https://github.com/BerriAI/litellm/pull/59859) | daari **is** the serving surface — the local catalog knows authoritatively which endpoints each model answers, no hosted discovery round-trip | Filed [#2818](https://github.com/naveenreddyalka/daari/issues/2818) |
| 571 | Compare/setup floors: LiteLLM stable → **1.116.0 GA** + LTS → **1.108.36** (1.117.0-rc.1 = hold only), plus `setup/ollama.md` vLLM ≥ 0.35.0 drift (floors pin 0.36.0) | 3 | 1 | LiteLLM releases 12-29/12-30 | CI-pinned floor honesty for skip-LiteLLM buyers; hermetic pin suite guards the claims | Filed [#2819](https://github.com/naveenreddyalka/daari/issues/2819) |
| 566 | **Request redaction never reaches the model**: input guardrail `redact` is discarded, input `kind: pii` is a no-op, plain streams keep a pre-policy copy, and replay fields plus `tool_calls` arguments bypass the PII scrub and tool-result redaction | 5 | 2 | [LiteLLM PII masking](https://docs.litellm.ai/docs/proxy/guardrails/pii_masking_v2) / [Kong AI Sanitizer](https://developer.konghq.com/plugins/ai-sanitizer/) | Redaction runs on the caller's machine before any byte leaves; one rewrite of every text-bearing field keeps local tiers, cache keys, and L6 consistent | **Shipped** (12-30) |
| 565 | **`/metrics` tenant gate**: the route has no role gate — any tenant virtual key scrapes every tenant's per-key/team budget, rate-limit, and key-expiry series; and the only external scrape credential is the master admin key itself. Gate to master key or a new dedicated `observability.metrics_token` | 4 | 2 | Portkey 2.37.0 `PROMETHEUS_BEARER_TOKEN` + metrics-off default | One route gate on-box, rendered from the same stores that enforce budgets — no control-plane RBAC service, and the admin key stays out of Prometheus config | **Shipped** (12-30) |
| 564 | Guardrail no-text honesty: `kind=decision` rules judge empty strings — image-only messages and no-argument MCP tool calls burn a local systemone call on `""`, and `on_error: block` blocks content that had nothing to scan; skip + mark skipped instead | 3 | 1 | Portkey 2.37.1 skipped-checks fix | The wasted judgment is a local inference queuing behind real L3–L5 traffic; skipping is cheaper and more honest on-box than any hosted guardrail chain | **Shipped** (12-29) |
| 563 | **`model_context_window_exceeded` collapse**: the stop maps to `"stop"` (preserve set misses it), `_INCOMPLETE_FINISH_REASONS` misses it, so the truncated turn is cached into L0/L1 and replayed as a clean stop | 4 | 1 | Anthropic Messages stop_reason enum / LiteLLM passes it through | Stop honesty is load-bearing for the local cache tiers: a hosted proxy lying wastes one request, daari caching the lie replays the truncated answer forever | **Shipped** (12-29) |
| 562 | Remaining dropped Messages features: `context_management`, on-demand `compaction`, `fallbacks` (+ cache `diagnostics`, which needs daari to stop re-minting message ids — still Watch); no refusal, no `dropped_params` today | 3 | 2 | Anthropic Messages API | Forward verbatim on L6, report in `dropped_params` when a local tier serves — only a local-first router has that second case to be honest about | **Shipped** (12-29) |
| 557 | **Anthropic structured outputs on L6**: send `output_config.format` instead of the deprecated top-level `output_format` | 5 | 1 | Anthropic [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) | One schema dialect on-box: local Ollama `format` enforcement and a valid L6 shape from Messages or Chat Completions clients | **Shipped** (12-29) |
| 558 | Claude 5.6 param_compat: always-on thinking, forced `tool_choice`, keep `thinking.display` (`summarized`/`updates`/`titles`) | 5 | 2 | Anthropic [Opus 5.6 migration](https://platform.claude.com/docs/en/models/opus-5-6/migration-guide) | Per-model rules translated on-box, reported in `dropped_params` | **Shipped** (12-29) |
| 559 | Mid-conversation system messages kept in place on L6 instead of hoisted to top-level `system` | 5 | 2 | Anthropic [mid-conversation system messages](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages) | Same history shaped per engine: hoisted for Ollama templates, append-only for Claude | **Shipped** (12-29) |
| 560 | `inference_geo` residency passthrough + `usage.inference_geo` + US 1.1x uplift billing | 5 | 2 | Anthropic [data residency](https://platform.claude.com/docs/en/manage-claude/data-residency) | Fail-closed residency on the only leg that leaves the box, ledger matches the invoice | **Shipped** (12-29) |
| 561 | Caller budget status: `GET /v1/budget` returns the calling key's windows; today only single-window headers and an admin inventory exist, and exceeded callers get 402 | 3 | 2 | [Kong AI Gateway 2.4.0](https://developer.konghq.com/ai-gateway/changelog/) `ai-budget-status` | Pre-flight headroom from the on-box ledger without a Konnect control plane | **Shipped** (12-30) |
| 551–555 | Claude 5.6 catalog + interleaved thinking signatures; Resumable Messages; speech `languages`; LiteLLM 1.115.1 / Ollama 0.40.26 / vLLM 0.36.0 floors | 3–5 | 1–3 | Anthropic / LiteLLM / OR | Stop honesty + FinOps + compare floors | **Shipped** (12-24→12-26) |
| 556 | MCP egress PII scrub: extend `scrub_pii` (Trust PRD T5c) to outbound `tools/call` arguments | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | The scrub runs on-box before anything leaves the machine — no hosted DLP in the path | **Shipped** (12-29) |
| 550 | Images from MCP tools: Anthropic's MCP connector beta (`mcp-client-2026-11-21`) returns tool-produced images in `mcp_tool_result`; daari's bridge (`providers/mcp_egress.py`) joins text items only and placeholders non-text | 3 | 2 | Anthropic Messages API 12-18 | Local MCP egress can pass image blocks to vision-capable local tiers without a hosted connector | **Shipped** (12-28) |
| 549 | Shadow routing rules: per-source-model traffic copies pinned to a BYOK key or exact endpoint, session-bucketed `sample_percent`, CRUD + targets listing; daari's #318 shadow evals are config-knob replay-compare only | 3 | 3 | OpenRouter SDK 1.3.326 12-19 | Shadow a frontier model onto a **local tier** under real load before cutting over — no cloud workspace or shadow key needed | Filed [#2782](https://github.com/naveenreddyalka/daari/issues/2782) |
| 548 | **Lt live-fetch SSRF**: `_run_live_fetch` GETs prompt-supplied URLs (`fetch <url>` in any chat message) with `follow_redirects=True` and zero egress guards — cloud-metadata / private-network read primitive for any key holder; zero test coverage | 5 | 1 | LiteLLM 1.114.1 wave / Portkey 2.37.0 hardened this exact class this week | Guard already on-box: `daari/security/egress_url.py` (#1214) + `TRUSTED_CUSTOM_HOSTS` — one call site to wire, no hosted policy service | **Shipped** (12-18) |
| 547 | Verified ZDR honesty (now a public OR tier, blog 12-21, with canary retention/model-swap probes + a provider security-transparency table): `verified_zdr` sieve, current-key `data_policy`, exporter `zdr_enforced` filter | 4 | 2 | OpenRouter Verified ZDR launch 12-21 / SDK 1.3.319–322 | On-box ZDR/trace honesty without a hosted OR round-trip; daari has ZDR + Safety Retention + traces, no verified sieve or key data_policy | **Shipped** (12-28) |
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (`nemotron-3.5-decision`, `clef-2`, `d3.1-nano`); today `clef-2` **misroutes to `clef`** via the prefix rule, the other two 400 | 4 | 2 | Ollama 0.40.23 GA 12-14 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | **Shipped** (12-28) |
| 545 | Batch-rate billing honesty (narrowed from the Kong 2.4.x cluster — models-list filtering verified already in tree): batch-executed frontier items bill 1.0× today, provider invoices are 0.5×; add a Kong-`batch_factor`-style discount wired into ledger/budgets/Prometheus. Kong `output_file_id` repeat-read metering stays on watch | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | On-box ledger matches the provider invoice; budgets stop burning 2× on overnight batch jobs — no Konnect round-trip | **Shipped** (12-28) |
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0; `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Docs **Shipped** (12-23); engine doors Watch |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` + `multi_choice` questions/answers (SDK 1.3.321) on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 / SDK 1.3.321 | Local System One can judge+extract without a hosted OR round-trip | **Shipped** (12-28) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40, cache writes $10/$20; >272K whole-request $16/$60, cached $0.80; fast 2×, no Ultrafast; batch half-rate) + capability doors (Responses audio input — `input_audio` item shapes, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.327 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | **Shipped** (12-26) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip, never cached as complete), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | **Shipped** (12-27) |
| 535 | TEE routing door: honor `provider.tee` AND the new `:tee` model-slug suffix (encrypted inference, OR blog 12-21) on marketplace / OpenRouter legs; **defect**: `ProviderPreferences` has no `tee` field, so the constraint is silently dropped (no refusal, no `dropped_params`) | 4 | 2 | OpenRouter `:tee` launch 12-21 | Local tiers are the original "provider can't read your prompts" story; pass `tee` through on OR legs, refuse on non-TEE direct slots like `ZdrUnavailable` | **Shipped** (12-28) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) + `decisions` input modality on discovery (SDK 1.3.320) | 3 | 2 | OpenRouter 12-01 discovery / SDK 1.3.320 | Local catalog honesty for ASR/rerank clients | **Shipped** (12-29) |
| 537 | Portkey 2.36/2.37 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor + 2.37 MCP-OAuth sign-in hardening; Prometheus bearer token promoted to row 565; Decisions Gemini (watch) | 3 | 2 | Portkey 2.37.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | **Shipped** (12-29) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528–534, 539–540 | Pre-auth spend silence; batch image schemas; Carbon/Argon pin; LiteLLM 1.115.0 + LTS 1.108.21–34, Ollama 0.40.25, vLLM 0.35.0 floors; 11-29→12-01 fence | 2–4 | 1–2 | LiteLLM / OR / Ollama / vLLM | Ledger honesty + compare freshness | **Shipped** (12-16→12-23); fence #2567 drained 12-27 |
| 523–527 | BYOK `is_required`; Safety Retention google/other; `tool_search_call`; cancelled Responses bill; 11-28→11-29 fence | 2–4 | 1–2 | OR / LiteLLM | Triad + retention + wire-shape | Retention google/other + `tool_search_call` + cancelled-Responses **Shipped** (12-14→12-15); `is_required` **Shipped** (12-13); fence drained 12-27 |
| 518–522 | Safety Retention openai; `is_byok_only`; ChatAnnotation batches; Seed-TTS 3.0; 11-26→11-28 fence | 2–4 | 1–2 | OR / — | Retention + FinOps + hermetic | openai dial + `is_byok_only` + ChatAnnotation + Seed-TTS **Shipped** (12-12→12-13); fence drained 12-26 |
| 513–517 | TRUSTED_CUSTOM_HOSTS; app groups; `creator_user_id`; LTS 1.108.20; Ollama 0.40.19 GA | 2–4 | 1–2 | Portkey / LiteLLM / OR / Ollama | SSRF + CM + compare floors | All **Shipped** (drained 12-11) |
| 508–512 | BYOK `is_exclusive`; per-key headers; OAuth `extra_token_params`; provisional dial; `compaction_trigger` | 3–4 | 1–2 | OR / LiteLLM / Portkey | Tenancy + IdP + Codex wire | All **Shipped** (provisional landed 12-10) |
| 505–507 | Speech `output_delivery`; batches `/results`; evening fence | 2–3 | 2 | OpenRouter TTS/Batches | Local FileStore + hermetic pins | All **Shipped** |
| 499–502 | Tenant-BYOK breaker; `context_management`; compare 1.111.0; overnight fence | 2–4 | 1–2 | LiteLLM / OpenRouter | Credential blast radius + wire-shape | Breaker + `context_management` + compare **Shipped** (compare landed 11-27); fence drained 12-27 |
| 494–498 | Healthcare; PHI/BAA; `configuration_update`; chat-latest; night fence | 2–4 | 1–2 | OpenAI | Clinical pins + Responses honesty | All **Shipped** (night fence drained 12-26) |
| 474–493 | Data-policy; TTS duration; deadlines; Opus/EFS; Neon; fences | 2–4 | 1–2 | OR / LiteLLM / Anthropic | Policy + FinOps | Open bands; data-policy, TTS duration, `reasoning.exclude`, deadline modality doors, EFS honesty, ZDR metrics **Shipped** |
| — | OR image provider prefs; priority/cached image billing; omit `X-Daari-*`; Gemini Neon; Cache-Control; batch `bill_to=user_profile` refuse; Anthropic linked billing + `code_execution` refuse; Extractions BYOK; chat/Messages `previous_response_id` refuse; speech `input_references`; flex gate; facade tools; tool-fee Grafana; `reasoning.exclude`; deadline modality doors; EFS honesty; ZDR refusal metrics; healthcare catalog + PHI/BAA tip | 3–4 | 1–2 | Anthropic / LiteLLM / OR / OpenAI | Local FinOps + wrong-door honesty | **Shipped** (12-01→12-06) |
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

Watch rows (backlog 9 — one filing: 572): next to file **573**,
**574**; open watch row **538**; cache `diagnostics` honesty (needs stable message ids —
remainder of 562); LiteLLM **1.116.0** remainder (salt-key boot
rotation, spend-queue accounting default, exhausted-keys-after-
spend-reset class) + **1.114.x** remainder (spend reconciliation
vs provider bills, `scheduled_pricing`, `stream_ttft_timeout`,
`latest`-alias governance); **1.117.0-rc.1** hold until GA; Kong
**2.2.4** LTS-line MCP/A2A + **2.4.2** rate-limit counter compat;
**Ollama native agent runtime** (`ollama agent`, rc1 PR 20443) —
still not GA; OR SDK **1.3.358** `private_providers`
`extra_upstream_headers` (BYO-infra control plane) +
`pricing.overrides[].min_unit_index`, `allow_uncapped_native`,
`allowed_passthrough_parameters[]`; vLLM `/v1/realtime` +
`/render`; OptiLLM / semantic-router library plane (never file
without a daari defect); OpenAI gpt-6.2-cyber + gpt-live-1.2
catalog (live is demand row 8); Google Cloud Opus `speed:"fast"`;
Astra/Sol for Law + Rosalind; Kong Cedar / Token Vault / A2A /
SCIM / Web IQ — demand-triggered.
Shipped bands: compact-to-fit + MCP grant + BYOK triad + speech
batches + retention/ZDR/EFS + healthcare + Seed-TTS +
`tool_search_call` + cancelled-Responses + TEE + batch billing.

---

## Path to enterprise-grade — next 5 milestones

1. **Local-tier serving honesty** — the Claude L6 wave (557–560),
   stop honesty (563), and Messages passthrough (562) all
   **Shipped**. **Filed**: Ollama in-stream error surfacing
   (567 → #2815, P1), OpenAI `refusal` passthrough (568 → #2816),
   native Ollama penalties (569 → #2817). Cache `diagnostics`
   stays on watch.
2. **Multi-tenant trust** — **Filed**: output guardrails on every
   stream exit (572 → #2821, P1). Next: enforce them on echoed
   Anthropic blocks (573). **Shipped**: request redaction (566),
   `/metrics` gate (565), guardrail no-text skip (564), egress
   allowlist (537), MCP PII scrub (556), `inference_geo` (560).
   Watch: LiteLLM-style salt-key boot rotation for the key store.
3. **FinOps that matches the invoice** — batch-rate billing (545)
   and caller budget status (561 → `GET /v1/budget`) **Shipped**.
   Next: bill compaction `usage.iterations` (574). Watch: spend
   reconciliation vs provider bills (LiteLLM 1.114.x).
4. **Local decisions + discovery** — decision models (546), keyed
   decisions map (543), ASR/rerank doors (536) **Shipped**.
   **Filed**: `supported_endpoints` on model cards (570 → #2818).
   Open: shadow routing onto local tiers (549 → #2782). Watch 544
   engine doors and Ollama's agent runtime.
5. **Compare floors + demand row 8** — **Filed**: LiteLLM 1.116.0
   GA + 1.108.36 LTS floors + vLLM setup drift (571 → #2819).
   Regressions #2519/#2652/#2654 still open. OR SCIM/capacity (538)
   and DCR / A2A / Realtime / FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-30 pm (flat window; one P1 output-guardrail defect)** —
  Inward: no merges since the morning scan. Eligible **9** (8–19
  band) → filed **one**: streamed cache hits, direct L6, deterministic,
  fallback, and failed-stream exits skip output guardrails (new 572 →
  #2821, P1). Queued for the next run: echoed Anthropic blocks bypass
  output guardrails (573) and compaction usage goes unbilled (574).
  Outward: flat.

- **2026-12-30 (LiteLLM 1.116.0 GA; overnight drain to 4 → five
  filings, one P1)** — Inward: seven autodev PRs merged overnight
  (#2800, #2809–#2814) — rows 537/561/562/563/564/565/566 all
  **Shipped**; eligible fell to **4** (deepest <8 window). Filed
  **five**, all verified in-tree and all LiteLLM 1.116.0-GA parity:
  Ollama in-stream error chunks swallowed — breaker records success,
  empty clean `stop` served on the last tier (new 567 → #2815, P1);
  OpenAI `refusal` content dropped on every parse path (new 568 →
  #2816); Ollama penalties lossy-remapped/dropped with a false
  dropped_params note (new 569 → #2817); no `supported_endpoints`
  on model cards (new 570 → #2818); compare floors → 1.116.0 GA +
  1.108.36 LTS + vLLM setup drift (new 571 → #2819). Outward:
  LiteLLM **1.116.0 GA** ends the rc hold (+ LTS **1.108.36**,
  new hold 1.117.0-rc.1); OR SDK 1.3.358 `extra_upstream_headers`
  on private providers (watch); all other bars flat. Verified fine:
  decisions/systemone guardrails (#1476/#1589), rotation grace
  (#377).

- **2026-12-29 pm (flat window; one P1 redaction defect)** —
  Inward: no merges since the morning scan. Eligible **9** (8–19
  band) → filed **one**: input guardrail `redact` discarded, input
  `kind: pii` ignored, plain streams keep a pre-policy copy, and
  replay fields / `tool_calls` arguments bypass redaction (new 566 →
  #2807, P1). Outward: eighth flat window.

- **2026-12-29 (overnight drain → six Shipped; four filings, one
  P1)** — Inward: the 12-28 pm Claude L6 wave **Shipped** overnight
  (557 → #2797, 558 → #2795, 559 → #2796, 560 → #2798), plus
  ASR/rerank discovery (536 → #2799) and the MCP egress PII scrub
  (556 → #2801); 537's fix PR is open. Eligible **6** (<8 window) →
  filed **four**: `model_context_window_exceeded` collapse — stop
  preserved nowhere and the truncated turn cached (new 563 → #2802,
  P1); Messages `context_management`/`compaction`/`fallbacks`
  passthrough (562 → #2803); guardrail no-text skip — decision
  rules judge `""` and `on_error: block` blocks image-only content
  (new 564 → #2804, Portkey 2.37.1 parity); `/metrics` tenant gate
  + dedicated scrape token — any tenant key reads cross-tenant
  series (new 565 → #2805, Portkey 2.37.0 parity). Outward: seventh
  flat window; only mover Portkey **2.37.1** (12-18 backfill). Kong
  `output_file_id` repeat-read metering verified N/A (drain-time
  billing) and pruned from watch.

- **2026-12-28 pm (three more Shipped; four L6 defects filed)** —
  Inward: batch-rate billing (545 → #2785), TEE door (535 → #2786),
  keyed decisions map (543 → #2787) **Shipped**. Eligible **7**
  (<8 window) → filed **five**: deprecated `output_format` on L6
  (557 → #2791), Claude 5.6 param_compat + `thinking.display`
  (558 → #2788), mid-conversation system hoist (559 → #2789),
  `inference_geo` silent drop (560 → #2792), caller budget status
  (561 → #2790). New watch row 562. Outward: sixth flat window; OR
  python-sdk 1.3.357 is a docstring edit.

- **2026-12-28 (overnight drain → five more watch promotions)** —
  Inward: four of the 12-27 five **Shipped overnight** — async
  tools (541 → #2775), MCP tool images (550 → #2776), Verified
  ZDR sieve (547 → #2777), Ollama-GA decision models (546 →
  #2778). Eligible **5** (<8 window) → filed **five**: OR
  Decisions v1 keyed map + `multi_choice`/`extract_*` (543 →
  #2779), ASR/rerank discovery doors (536 → #2780), port-aware
  egress allowlist + OAuth https floor (537 → #2781), shadow
  routing onto local tiers (549 → #2782), MCP egress PII scrub
  (new 556 → #2783, Kong 2.4.0 sanitizer parity). Outward: fifth
  flat window; only mover semantic-router 1.5.1/1.6.0 (12-28,
  library plane — daari L1 cosine verified, never file).

- **2026-12-27 am + pm (backlog drained to 3 → five watch
  promotions; TEE defect)** — Inward: 552 Resumable Messages
  **Shipped** (#2761); live-DNS hermeticity fixed (#2766 closed
  #2729); fences #2762–#2765 drained the last prior waves.
  Eligible **3** — first <8 window → filed **five**: async tools
  (541 → #2767), MCP tool images (550 → #2768), Verified ZDR
  sieve (547 → #2769), Ollama-GA decision models + live `clef-2`
  → `clef` misroute (546 → #2770), batch-rate billing 2×
  overstatement (545 narrowed → #2771). **PM:** one filing — TEE
  door 535 → #2773 on a verified silent-drop defect
  (`parse_provider({"tee": true})` → `None`, OR forward strips
  `tee`). Outward both runs: flat everywhere.

- **2026-12-26 → 10-28** — Condensed: Claude Opus/Sonnet 5.6 GA
  (551) + interleaved thinking signatures (555); GPT-6.3 Astra (542);
  Resumable Messages (552); Christmas floor wave (554); speech
  `languages` (553); Kong 2.4.2; OR Verified ZDR (547) + `:tee` (535);
  OR shadow routing (549); live-fetch SSRF (548); 474–544 filing
  bands. Eligible 106→8 → zero or one filing per run.
