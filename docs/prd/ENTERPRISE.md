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

## Where daari stands (verified in-tree, 2027-01-01)

**Loop velocity.** Four of the 12-31 filings **Shipped overnight**
(578 tool-call guardrails, 579 tool `strict`, 574 compaction
billing, 575 llama.cpp floors). Eligible `auto-dev` fell to **6**
(under 8) → filed **four** (581–584). Keep the CI-pinned Sol promo
cue (`test_sol_promo_end_date`: gpt-5.6 → baseline **2026-11-30**).

**Outward.** Flat across every bar (holiday window): LiteLLM
1.116.0 GA + LTS 1.108.36 (1.117.0-rc.1 hold); llama.cpp v1.3.0 GA;
Ollama 0.40.26 (still no agent runtime); vLLM 0.36.0; Kong 2.4.2;
Portkey 2.37.1; semantic-router 1.6.0; OptiLLM 0.4.3; Anthropic
12-22; OpenAI dated changelog 12-21; OR python-sdk 1.3.359
(Speakeasy regen, no wire changes); MCP spec 2026-07-28 (Events
extension beta, next spec 2027-03-30); A2A 1.0.1; GPTCache/RouteLLM
dormant. OpenAI's what's-new carousel surfaced two undated wire
facts verified in-tree this run: nested
`background_options.completion_window` (581) and per-key spend
limits returning 429 `api_key_spend_limit_exceeded`.

**Inward (verified on `89c4796d`).** Responses background discounts
bill only from the legacy top-level `completion_window`; the
documented nested `background_options` shape has zero in-tree hits
(581). No operator bound on local-tier time-to-first-token — the
TTFT deadline binds only with a client deadline and
`stream_idle_timeout_seconds` errors at the edge instead of
falling back a tier (582). Ledger reconcile exists for Anthropic
only (#2033); OpenAI Costs/Usage APIs are never queried (583).
`routing.context_windows` is a static guess table — Ollama
`/api/show` and llama.cpp v1.3.0 `context_length` are never probed
(584). Still open: hot-path ledger writes (576), cache
`diagnostics` passthrough (577), local prompt-cache tokens (580).
Verified fine — never file: upstream 429/529 already map to typed
overload envelopes with the provider's `Retry-After` (#2348);
streamed tool-argument deltas are held, merged, and scanned since
the 578 fix; exhausted keys resume when a rolling ledger window
slides; decisions/systemone guardrail screening; key-rotation 24h
grace.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 581 | **Responses `background_options.completion_window` unbilled**: the background discount (`2h` −30%, `8h` −40%) bills only from the legacy top-level `completion_window` field (#2377); the shape OpenAI now documents — `background_options: {completion_window}` — has zero in-tree hits, so the ledger overbills background jobs 30–40% vs the invoice and local serves never declare it in `dropped_params` | 3 | 1 | [OpenAI Responses background windows](https://developers.openai.com/api/docs/changelog) | The on-box ledger and budgets must match the invoice without a cloud control plane; one normalize step keeps both wire shapes honest | Filed [#2846](https://github.com/naveenreddyalka/daari/issues/2846) |
| 582 | **No operator TTFT bound with tier fallback**: `aiter_with_ttft_deadline` binds only when the client sends a deadline; `stream_idle_timeout_seconds` (#973) emits an in-band error at the gateway edge instead of escalating — a wedged local engine turns into a client-visible error while healthy tiers sit idle | 4 | 3 | LiteLLM 1.114.x `stream_ttft_timeout` | The router owns the ordered tier chain on one box: first-token silence should be a breaker event plus fallback, not a dead request | Filed [#2847](https://github.com/naveenreddyalka/daari/issues/2847) |
| 583 | Ledger reconcile is Anthropic-only: #2033 compares the ledger to Anthropic Usage/Cost Analytics, but `GET /v1/organization/costs` / usage have zero hits — OpenAI-served L6 spend is never checked against the invoice while hand-pinned prices drift | 3 | 2 | [OpenAI Costs API](https://developers.openai.com/api/docs/changelog) / LiteLLM spend reconciliation | Drift detection with only an aggregate Admin-key query leaving the box, mirroring the existing Anthropic path | Filed [#2848](https://github.com/naveenreddyalka/daari/issues/2848) |
| 584 | Local context windows are static guesses: `routing.context_windows` defaults (8K/32K/128K) feed failover, compact-to-fit, and model cards; Ollama `/api/show` `model_info` and llama.cpp v1.3.0 usable `context_length` are never probed — wrong values overfeed small models or waste cheap tiers on premature escalation | 4 | 2 | [llama.cpp v1.3.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.3.0) `context_length` / Ollama `/api/show` | The executing engine is on the same box and knows its limits; probing beats every operator-maintained model table | Filed [#2849](https://github.com/naveenreddyalka/daari/issues/2849) |
| 580 | Local-engine prompt-cache tokens never reach usage: Ollama `prompt_eval_cached_count` is unread, OpenAI-compat `prompt_tokens_details.cached_tokens` is dropped, and non-stream chat usage omits the cached-token field streams already emit | 3 | 2 | [Ollama usage](https://docs.ollama.com/api/usage) | Cache-hit honesty covers L0/L1 **and** the warm prefix sitting behind L3–L5 | Filed [#2839](https://github.com/naveenreddyalka/daari/issues/2839) |
| 573, 578–579 | Output-guardrail + schema honesty wave: echoed Anthropic blocks scanned (573); tool-call arguments, `tool_use.input`, streamed deltas, and reasoning scanned (578); tool `strict` preserved through Messages↔Chat conversion and L6 (579) | 4–5 | 1–2 | LiteLLM / Kong AI Sanitizer / Anthropic strict tools | Agent traffic is tool-call traffic; the on-box audit trail matches what the client received | **Shipped** (12-31→01-01) |
| 574 | Compaction spend unbilled: `usage.iterations` echoed but never billed | 4 | 2 | [Anthropic compaction usage](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold#understanding-usage) | Ledger counts the summarization pass the invoice charges for | **Shipped** (01-01) |
| 575 | llama.cpp floor → **v1.3.0 GA** (persistent disk prompt cache, `llama serve` service mode, shared-prefix scheduling, usable `context_length`) | 3 | 1 | [llama.cpp v1.3.0](https://github.com/ggml-org/llama.cpp/releases/tag/v1.3.0) | Floor honesty is a CI-pinned sales claim | **Shipped** (01-01) |
| 576 | **Ledger writes on the serving hot path**: `UsageLedger.record()` opens a fresh SQLite connection and commits under a process-global lock, called synchronously from async `route()` on every serve — L0/L1 cache hits included — blocking the event loop and serializing all requests on one lock | 4 | 3 | [LiteLLM 1.116.0](https://github.com/BerriAI/litellm/releases/tag/v1.116.0) queued spend default | Cache-hit p50 is the product claim; enforcement reads the same on-box store, so a pending-spend view keeps accounting exact without a reconciliation job | Filed [#2833](https://github.com/naveenreddyalka/daari/issues/2833) |
| 577 | Cache diagnostics dead through daari: every Messages response re-mints `msg_{uuid4}` and discards the provider id, and the GA `diagnostics` object is forwarded nowhere — clients opting in get `previous_message_not_found` forever, local serves never report the drop (562 remainder promoted) | 3 | 2 | [Anthropic cache diagnostics](https://platform.claude.com/docs/en/build-with-claude/cache-diagnostics) | Only daari also serves from a local cache: pass provider diagnostics through on L6, answer honestly (`dropped_params`) when the turn never left the box | Filed [#2834](https://github.com/naveenreddyalka/daari/issues/2834) |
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

Watch rows (eligible 6 at scan start — four filings this run, rows
581–584): open watch row **538**; LiteLLM **1.116.0** remainder
(salt-key boot rotation — likely N/A, keys are hashed and secrets
live in `secret://` refs) + **1.114.x** remainder
(`scheduled_pricing`, `latest`-alias governance — spend
reconciliation and `stream_ttft_timeout` promoted to 583/582);
**1.117.0-rc.1** hold until GA; Kong **2.2.4** LTS-line MCP/A2A +
**2.4.2** rate-limit counter compat; **Ollama native agent
runtime** (`ollama agent`, rc1 PR 20443) — still not GA; MCP **TS
SDK 2.6.0 Events extension** (SEP-3415, beta; next spec
2027-03-30; Roots/Sampling/Logging deprecated); 544 engine doors
remainder (v1.3.0 service-mode `llama serve` +
`check_router_options`; `context_length` promoted to 584); OpenAI
per-key spend limits (429 `api_key_spend_limit_exceeded` — daari
already wraps upstream 429/529 in typed overload envelopes with
the provider's `Retry-After`, #2348; file only if a typed-code
passthrough demand appears); OR SDK **1.3.359** (Speakeasy regen —
1.3.358 `private_providers` `extra_upstream_headers` et al. stay
control-plane watch); vLLM `/v1/realtime` + `/render`; OptiLLM /
semantic-router library plane (never file without a daari defect);
OpenAI gpt-6.2-cyber + gpt-live-1.2 catalog (live is demand row
8); Google Cloud Opus `speed:"fast"`; Astra/Sol for Law +
Rosalind; Kong Cedar / Token Vault / A2A / SCIM / Web IQ —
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
2. **Serving-path performance and resilience** — **Filed**: queue
   usage-ledger writes off the hot path (576 → #2833, LiteLLM
   1.116.0 queued-spend parity); operator TTFT bound with tier
   fallback on first-token silence (582 → #2847, LiteLLM
   `stream_ttft_timeout` parity). Bench with
   `scripts/bench_load.py`.
3. **FinOps that matches the invoice** — compaction billing (574)
   **Shipped**. **Filed**: nested `background_options` discount
   billing (581 → #2846); local prompt-cache tokens on usage
   (580 → #2839); OpenAI Costs/Usage reconcile twin to the
   Anthropic #2033 path (583 → #2848).
4. **Local-tier serving honesty** — tool `strict` conversion (579)
   and llama.cpp v1.3.0 floors (575) **Shipped**. **Filed**:
   provider message ids + cache `diagnostics` passthrough (577 →
   #2834); engine-reported context windows driving failover and
   compact-to-fit (584 → #2849). Watch: 544 engine-door remainder
   and Ollama's agent runtime.
5. **Compare floors + demand row 8** — all floors current
   (LiteLLM 1.116.0/1.108.36, llama.cpp v1.3.0, Ollama 0.40.26,
   vLLM 0.36.0). Open regressions remain on the local E2E
   watchdog. OR SCIM/capacity (538) and DCR / A2A / Realtime /
   FIPS / BAA only on buyer pull.

---

## Changelog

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
  llama.cpp v1.3.0 GA)** — Inward: seven autodev PRs merged
  overnight (#2823–#2829) — rows 549 and 567–572 all **Shipped**;
  eligible fell to **3** (regressions only). Filed **five**: output
  guardrails bypassed by echoed `anthropic_content` /
  `incomplete_content` blocks, hit counted while the secret is
  delivered (573 → #2830, P1); compaction `usage.iterations`
  echoed but never billed (574 → #2831); llama.cpp floor →
  v1.3.0 GA + persistent-prompt-cache guide note (new 575 →
  #2832); `UsageLedger.record()` synchronous SQLite commit under
  a global lock on every serve incl. L0 hits — LiteLLM 1.116.0
  queued-spend parity (new 576 → #2833); provider message ids
  discarded + GA cache `diagnostics` forwarded nowhere — 562
  remainder promoted (new 577 → #2834). Verified fine — never
  file: exhausted keys resume when rolling ledger windows slide
  (LiteLLM spend-reset class N/A). Outward: **llama.cpp v1.3.0
  GA** (12-31, disk prompt cache + `llama serve` service mode);
  OptiLLM 0.4.3 bug-fix only; MCP blog found at
  blog.modelcontextprotocol.io (TS SDK 2.6.0 beta Events
  extension; next spec 2027-03-30); OpenAI changelog readable
  again at developers.openai.com (flat since 12-21); all other
  bars flat.

- **2026-12-29 → 12-30** — Condensed: the LiteLLM 1.116.0-GA parity
  wave — 12-30 filed 567–571 (#2815–#2819: Ollama in-stream errors,
  `refusal` passthrough, native penalties, `supported_endpoints`,
  floors) after seven overnight merges shipped 537/561–566; pm runs
  filed the stream-exit guardrail defect (572 → #2821, P1) and the
  request-redaction defect (566 → #2807, P1); 12-29 filed
  `model_context_window_exceeded` cache honesty (563 → #2802, P1),
  Messages passthrough (562), guardrail no-text skip (564), and the
  `/metrics` tenant gate (565). Verified fine then: decisions/
  systemone guardrails (#1476/#1589), rotation grace (#377), Kong
  `output_file_id` metering N/A.

- **2026-12-28 → 10-28** — Condensed: 12-28 am+pm runs shipped
  545/535/543 and filed 536/537/543/549/556/557–561 (Claude L6
  wave + caller budget status); 12-27 am+pm drained the first <8
  window with watch promotions 541/545/546/547/550 and the TEE
  silent-drop defect (535); earlier: Claude Opus/Sonnet 5.6 GA
  (551) + interleaved thinking signatures (555); GPT-6.3 Astra
  (542); Resumable Messages (552); Christmas floor wave (554);
  speech `languages` (553); Kong 2.4.2; OR Verified ZDR (547) +
  `:tee` (535); OR shadow routing (549); live-fetch SSRF (548);
  474–544 filing bands. Eligible 106→8 → zero or one filing per
  run.
