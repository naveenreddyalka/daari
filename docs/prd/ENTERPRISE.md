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

## Where daari stands (verified in-tree, 2026-12-28)

**Loop velocity.** Four of the 12-27 five filings **Shipped
overnight**: async tools (541 → #2775), MCP tool images (550 →
#2776), Verified ZDR sieve (547 → #2777), Ollama-GA decision
models incl. the live clef-2 misroute (546 → #2778). Eligible
`auto-dev` backlog **5** before this run (#2773 TEE, #2771
batch billing, regressions #2519/#2652/#2654) — **<8 window →
3–5 filings**. Filed **five**: OR Decisions v1 keyed map +
`multi_choice`/`extract_*` unify (543 → #2779), ASR/rerank
model-discovery doors (536 → #2780), port-aware egress
allowlist + MCP OAuth https floor (537 → #2781), shadow routing
onto local tiers (549 → #2782), MCP egress PII scrub — Kong
2.4.0 sanitizer parity (new row **556** → #2783). Eligible
after filing **10**.
Keep the CI-pinned Sol promo cue (`test_sol_promo_end_date`:
gpt-5.6 → baseline **2026-11-30**).

**Outward.** Fifth consecutive flat window — no new GA at any
gateway/provider bar: LiteLLM **1.115.1** stable / **1.108.35**
LTS / 1.116.0-rc.1 hold; Ollama **0.40.26** (native agent
runtime still absent — watch the next release); vLLM
**0.36.0**; llama.cpp **b13759** (b-tags only, GA stays
**v1.2.0**); Kong 2.4.2; Portkey 2.37.0; OptiLLM 0.4.2;
Anthropic 12-22 (re-read in full, no appends); OpenAI 12-21
(gpt-6.2-cyber); OR changelog 12-03 / blog 12-21; MCP blog
12-17; GPTCache/RouteLLM dormant; OR python-sdk **1.3.356**.
Only mover: **semantic-router 1.5.1 + 1.6.0 (12-28)** — hybrid
dense-score normalization + BM25 re-encode fixes, library
plane; daari's L1 uses true cosine with a zero-norm guard
(`cache/semantic.py`), never file. Setup note: `docs/setup/
ollama.md` still says vLLM ≥ 0.35.0 while compare floors pin
0.36.0 — docs drift, fold into the next floor refresh.

**Inward (verified for the five filings).** `DecisionsRequest.
questions` is a list and `_openai_questions_to_systemone`
(decisions.py ~L593) maps only predicate/choice/score, unknown
types silently become boolean; zero `multi_choice`/`extract_*`
in daari/ (543). Zero `transcriptions/models` / `rerank/models`
discovery doors while both execution endpoints exist
(openai.py ~L1816/~L1920) (536). `is_trusted_custom_host`
matches hostname only and returns before any port/scheme
floor — allowlisted hosts pass on any port, no non-default-port
refusal, plain `http` allowed on MCP OAuth URLs (egress_url.py)
(537). Shadow story is still the #318 config knobs
(`shadow_compare_tier`/`shadow_sample_rate`, settings.py
~L1522) — no per-source-model rules, no session bucketing
(549). `scrub_pii` runs on L6 chat/embeddings/rerank but MCP
egress forwards tool arguments unscrubbed — zero scrub/pii in
`providers/mcp_egress.py` (556).

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 555 | Claude 5.6 interleaved thinking signatures: keep written order of `thinking` vs `text` on Messages ingress + L6 replay (today replay is always thinking-prefix); return signed thinking blocks on L6 `/v1/messages` stream + non-stream so Claude Code can echo them. LiteLLM 1.115.1 patched this 400 class 12-25 | 5 | 3 | LiteLLM 1.115.1 / Anthropic preserved thinking | Claude Code talks to the local daemon; reordered or dropped signatures 400 the next L6 hop, and local tiers must still never see the signed chain | **Shipped** (12-26) |
| 554 | Compare/setup floors refresh: LiteLLM stable → **1.115.1** + LTS → **1.108.35**; Ollama floor → **0.40.26 GA** (no agent-runtime claim); vLLM → **0.36.0 GA**; extend the hermetic pin suite | 3 | 1 | LiteLLM / Ollama / vLLM release notes | Honest, CI-pinned floor advice for skip-LiteLLM buyers and the local engines daari fronts | **Shipped** (12-25) |
| 553 | Speech discovery `languages`: per-model language lists on speech cards in `GET /v1/models` (catalog-sourced, omitted when unknown; mirror in `capabilities.speech`) — OR discovery has had `SpeechOutputModality.languages` since 11-30 | 3 | 1 | OpenRouter models discovery 11-30 | Multilingual TTS clients pick a model from the **local** catalog, no hosted OR discovery round-trip | **Shipped** (12-24) |
| 552 | Resumable Messages beta (API 12-22): pass `resumption-2026-10-08` + `resumption` body + token round-trip; preserve `server_timeout` (today unknown → `stop`/`end_turn`); pass `stop_details` union + incomplete blocks; do not cache a paused turn as complete | 4 | 3 | Anthropic Platform 12-22 / TS SDK 1.25.0 | Long Claude turns through the local daemon keep pause honesty; local tiers must not swallow the new stop or drop the token | **Shipped** (12-26) |
| 551 | Claude Opus/Sonnet 5.6 wave (API 12-21): catalog IDs + rates (`claude-opus-5-6` $4/$20, `claude-sonnet-5-6` $2/$10; cache-read $0.20 / $0.10) + collision-safe matching off `*-5`; Opus 30-day retention / ZDR eligibility honesty; Sonnet thinking always-on + default `medium`; pass through `schema_enforcement_failed` (today unknown → `stop`/`end_turn`) | 4 | 2 | Anthropic Platform 12-21 / Structured Outputs v2 | On-box FinOps + stop-reason honesty for the new default Claude pair without a hosted catalog round-trip; local tiers must not swallow the enforcement stop | **Shipped** (12-25) |
| 556 | MCP egress PII scrub: `scrub_pii` (Trust PRD T5c) covers L6 chat/embeddings/rerank, but outbound `tools/call` arguments to external MCP servers leave the box verbatim — Kong 2.4.0 ships an MCP PII sanitizer | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | The scrub runs on-box before anything leaves the machine, with placeholder coherence across the request — no hosted DLP in the path | Filed [#2783](https://github.com/naveenreddyalka/daari/issues/2783) |
| 550 | Images from MCP tools: Anthropic's MCP connector beta (`mcp-client-2026-11-21`) returns tool-produced images in `mcp_tool_result`; daari's bridge (`providers/mcp_egress.py`) joins text items only and placeholders non-text | 3 | 2 | Anthropic Messages API 12-18 | Local MCP egress can pass image blocks to vision-capable local tiers without a hosted connector | **Shipped** (12-28) |
| 549 | Shadow routing rules: per-source-model traffic copies pinned to a BYOK key or exact endpoint, session-bucketed `sample_percent`, CRUD + targets listing; daari's #318 shadow evals are config-knob replay-compare only | 3 | 3 | OpenRouter SDK 1.3.326 12-19 | Shadow a frontier model onto a **local tier** under real load before cutting over — no cloud workspace or shadow key needed | Filed [#2782](https://github.com/naveenreddyalka/daari/issues/2782) |
| 548 | **Lt live-fetch SSRF**: `_run_live_fetch` GETs prompt-supplied URLs (`fetch <url>` in any chat message) with `follow_redirects=True` and zero egress guards — cloud-metadata / private-network read primitive for any key holder; zero test coverage | 5 | 1 | LiteLLM 1.114.1 wave / Portkey 2.37.0 hardened this exact class this week | Guard already on-box: `daari/security/egress_url.py` (#1214) + `TRUSTED_CUSTOM_HOSTS` — one call site to wire, no hosted policy service | **Shipped** (12-18) |
| 547 | Verified ZDR honesty (now a public OR tier, blog 12-21, with canary retention/model-swap probes + a provider security-transparency table): `verified_zdr` sieve, current-key `data_policy`, exporter `zdr_enforced` filter | 4 | 2 | OpenRouter Verified ZDR launch 12-21 / SDK 1.3.319–322 | On-box ZDR/trace honesty without a hosted OR round-trip; daari has ZDR + Safety Retention + traces, no verified sieve or key data_policy | **Shipped** (12-28) |
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (`nemotron-3.5-decision`, `clef-2`, `d3.1-nano`); today `clef-2` **misroutes to `clef`** via the prefix rule, the other two 400 | 4 | 2 | Ollama 0.40.23 GA 12-14 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | **Shipped** (12-28) |
| 545 | Batch-rate billing honesty (narrowed from the Kong 2.4.x cluster — models-list filtering verified already in tree): batch-executed frontier items bill 1.0× today, provider invoices are 0.5×; add a Kong-`batch_factor`-style discount wired into ledger/budgets/Prometheus. Remaining Kong watch: `output_file_id` repeat-read metering, `ai-budget-status`, MCP PII sanitizer | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | On-box ledger matches the provider invoice; budgets stop burning 2× on overnight batch jobs — no Konnect round-trip | Filed [#2771](https://github.com/naveenreddyalka/daari/issues/2771) |
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0; `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Docs **Shipped** (12-23); engine doors Watch |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` + `multi_choice` questions/answers (SDK 1.3.321) on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 / SDK 1.3.321 | Local System One can judge+extract without a hosted OR round-trip | Filed [#2779](https://github.com/naveenreddyalka/daari/issues/2779) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40, cache writes $10/$20; >272K whole-request $16/$60, cached $0.80; fast 2×, no Ultrafast; batch half-rate) + capability doors (Responses audio input — `input_audio` item shapes, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.327 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | **Shipped** (12-26) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip, never cached as complete), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | **Shipped** (12-27) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | **Shipped** (12-23); 0.36.0 **Shipped** (554, 12-25) |
| 533 | Compare floors → stable **1.115.0 GA** (12-22: Gateway Chat, MCP artifacts, per-key Allowed IPs — daari parity #2144 — identity-aware proxy JWT) + LTS **1.108.34** (exact-email SSO linking, `/v1/messages` guardrail fix); hold 1.116.0-rc.1; note MCP/OAuth SSRF wave + `scheduled_pricing` + `stream_ttft_timeout` parity. **LTS floor stale again 12-23: 1.108.35** fixes .34's Claude Code guardrail 400 + pass-through spend-log drop — bundle with next refresh | 3 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | **Shipped** (12-23); 1.115.1 / 1.108.35 **Shipped** (554, 12-25) |
| 539 | Docs/setup: Ollama floor → **0.40.25 GA** (0.40.23–24: decision models, MolmoWeb2 browser agents, OpenAI-compat tool-calling fixes; 0.40.25: mlx draft-block verification, Mistral 5 NemoChonk import) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | **Shipped** (12-23); 0.40.26 **Shipped** (554, 12-25) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | **Shipped** (12-16, with 529) |
| 535 | TEE routing door: honor `provider.tee` AND the new `:tee` model-slug suffix (encrypted inference, OR blog 12-21) on marketplace / OpenRouter legs; **defect**: `ProviderPreferences` has no `tee` field, so the constraint is silently dropped (no refusal, no `dropped_params`) | 4 | 2 | OpenRouter `:tee` launch 12-21 | Local tiers are the original "provider can't read your prompts" story; pass `tee` through on OR legs, refuse on non-TEE direct slots like `ZdrUnavailable` | Filed [#2773](https://github.com/naveenreddyalka/daari/issues/2773) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) + `decisions` input modality on discovery (SDK 1.3.320) | 3 | 2 | OpenRouter 12-01 discovery / SDK 1.3.320 | Local catalog honesty for ASR/rerank clients | Filed [#2780](https://github.com/naveenreddyalka/daari/issues/2780) |
| 537 | Portkey 2.36/2.37 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor + 2.37 MCP-OAuth sign-in hardening + Prometheus bearer token; Decisions Gemini | 3 | 2 | Portkey 2.37.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | Filed [#2781](https://github.com/naveenreddyalka/daari/issues/2781) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528 | Skip usage/spend rows for pre-authentication refusals | 4 | 2 | LiteLLM 1.111.1 / 1.108.21 | On-box ledger matches invoice without \$0 auth noise | **Shipped** (12-16) |
| 529 | Preserve `BatchImageGeneration*` on batch create + `/results` | 3 | 2 | OpenRouter Batches 11-30 | Overnight image jobs without hosted batch plane | **Shipped** (12-16) |
| 530 | Compare LTS floor → 1.108.21; note 1.111.1 spend silence | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | **Shipped** (12-16; superseded by 533) |
| 531 | Hermetic pin Carbon/Argon list rates on/after 2026-12-01 | 3 | 1 | Google AI Studio pricing | Promo cliff agent-verifiable in CI | **Shipped** (12-17) |
| 532 | Fence 11-29→12-01 pre-auth spend / batch-image / LTS / Carbon wave | 2 | 2 | — (hermetic gate) | Catch fallthrough before next drain | **Shipped** (fence #2567 drained 12-27) |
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

Watch rows (backlog 5 — five filings: 536/537/543/549/556):
remaining watch **538** above (541 **Shipped** 12-27;
546/547/550 **Shipped** 12-28; 552/542/555 **Shipped** 12-26;
548 **Shipped** 12-18; 553 **Shipped** 12-24; 551/554
**Shipped** 12-25; 533 + the 539/540/544 doc floors **Shipped**
12-23); Kong remainder after 556: `output_file_id` repeat-read
metering + `ai-budget-status` (daari has `x-daari-budget-*`
headers, no query endpoint); Kong **2.2.4** LTS-line
MCP/A2A + stream-terminator fixes + **2.4.2** rate-limit counter
compat (545); **Ollama native agent runtime** (`ollama agent`,
rc1 PR 20443) — NOT in the 0.40.26 GA notes, watch the next
release (539); LiteLLM **1.114.x** remainder (spend
reconciliation vs provider bills, `/v1/messages` for chat-mode
deployments, per-caller exact cache, `scheduled_pricing`,
`stream_ttft_timeout`, `latest`-alias governance; plus the
1.113.x set) until cap allows parity picks; **1.115.x GA**
feature parity beyond #2144 IP allowlists — demand-triggered;
**1.116.0-rc.1** hold until GA; OR SDK **1.3.353–356**
batch/image `web_fetch_requests` + `pricing.overrides[].
min_unit_index` on discovery + presets web-search
`allow_uncapped_native` + `allowed_passthrough_parameters[]` on
endpoints/ZDR-endpoints discovery (→ 547; chat-path
`web_fetch_requests` mapping
already in `provider_prefs.py`); vLLM `/v1/realtime` + 0.36.0
Rust-frontend Anthropic `/render` routes — demand plane;
**OptiLLM 0.4.2** Messages API + unsafe-plugins posture (peer
plane, never file without a daari defect); semantic-router
**1.5.0/1.4.1** (library plane; daari zero-norm guard verified,
never file); OpenAI gpt-6.2-cyber (12-21) + GET `/models`
pagination spec churn — org/console / demand plane; Portkey
2.36/2.37 (row 8 / 537); Kong 2.4.0 non-545 Konnect/identity
planes; Anthropic console/compliance watches through Claude
Academy (12-21) + Tag Bundle + Resumable Messages → **552**;
thinking-titles beta + Google Cloud Opus `speed:"fast"` stay
watch after 551; Astra/Sol for Law + Rosalind (row 8); Kong
Cedar / Token Vault / A2A / SCIM / Web IQ — demand-triggered.

Verified this run (12-28): 541/550/547/546 all landed
(#2775–#2778) → **Shipped**. For the five filings: decisions
`questions` list-only, unknown types default to boolean, zero
`multi_choice`/`extract_*` (543); zero ASR/rerank discovery
doors (536); hostname-only allowlist with early return — any
port/scheme passes on allowlisted hosts, no non-default-port
refusal, no OAuth https floor (537); shadow = #318 config knobs
only (549); zero scrub/pii in `providers/mcp_egress.py` while
guardrail argument checks (#317) exist there (556). Landscape
flat (LiteLLM 1.115.1 / 1.116.0-rc.1 hold, Ollama 0.40.26, vLLM
0.36.0, llama.cpp b13759 b-tags, Anthropic 12-22, OpenAI 12-21,
Kong 2.4.2, Portkey 2.37.0, OR SDK 1.3.356; semantic-router
1.5.1/1.6.0 library-plane only).
Shipped bands compact-to-fit + MCP grant + BYOK triad + speech
batches + retention/ZDR/EFS + healthcare + Seed-TTS +
`tool_search_call` + cancelled-Responses + pre-auth spend (528).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — live-fetch SSRF (548) **Shipped**
   (12-18); pre-auth spend 528, Carbon pin 531, cancelled Responses
   526, BYOK triad, Claude 5.6 catalog + stop-reason honesty (551,
   12-25), GPT-6.3 catalog + healthcare (542, 12-26) all
   **Shipped**. Batch-rate billing honesty **Filed** (545 →
   #2771, 12-27).
2. **Compare freshness** — floors **Shipped** (554, 12-25):
   LiteLLM **1.115.1** / **1.108.35**, Ollama **0.40.26 GA**,
   vLLM **0.36.0 GA**; llama.cpp stays v1.2.0. Still watch: 544
   systemone engine doors; Kong 2.4.1/2.4.2 (545) + 2.2.4
   LTS-line MCP/stream fixes; Ollama native agent runtime (539,
   slipped from the 0.40.26 GA — watch the next release);
   1.116.0-rc.1 hold.
3. **Retention + egress honesty** — Safety Retention openai
   (518) + google/other (524), data-policy floor, zero_retention,
   Opus 5.6 30-day / ZDR floor (551) all **Shipped**; Verified
   ZDR sieve **Shipped** (547, 12-28); TEE door **Filed** (535 →
   #2773, silent-drop defect); port-aware egress allowlist + MCP
   OAuth https floor **Filed** (537 → #2781); MCP egress PII
   scrub **Filed** (556 → #2783).
4. **Frontier / batch wire-shape + local decisions** — speech
   `languages` (553), Claude 5.6 wave (551), interleaved thinking
   (555), GPT-6.3 doors (542), Resumable Messages (552), batch
   image schemas (529/534), Messages async tools (541, 12-27),
   MCP tool-result images (550, 12-28), Ollama-GA decision models
   (546, 12-28) all **Shipped**; OR Decisions v1 unify **Filed**
   (543 → #2779); STT/rerank discovery **Filed** (536 → #2780);
   shadow routing onto local tiers **Filed** (549 → #2782);
   batch-rate billing open (545 → #2771); gpt-6.2-cyber demand.
5. **Hermetic fences + demand row 8** — all prior-wave fences
   **drained** (12-26 → 12-27: #2457/#2466/#2544/#2556/#2567);
   live-DNS hermeticity fixed (#2766). OR SCIM/capacity (538),
   Kong `output_file_id` metering + `ai-budget-status`, and
   DCR / A2A / Realtime / FIPS / BAA only on buyer pull.

---

## Changelog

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

- **2026-12-26 am + pm (interleaved thinking + GPT-6.3 Astra
  Shipped; Resumable Messages filed)** — Inward: 555 **Shipped**
  am (order-preserving replay + signed-thinking echo on L6);
  `gpt-6.3-astra` verified unpriced → row **542** filed am,
  **Shipped** same day; `resumption` / `stop_details` absent,
  `server_timeout` collapses to `end_turn` and stays cacheable →
  row **552** filed pm. Outward: first flat windows since the
  Christmas wave; only delta OR python-sdk 1.3.356
  `allowed_passthrough_parameters[]` (547 watch). Eligible 9 → 8
  (8–19 band) → **one** filing each run.

- **2026-12-25 am + pm (Claude 5.6 catalog + floors Shipped;
  floors refresh then thinking-signature defect filed)** —
  Inward: 5.6 catalog + `schema_enforcement_failed` landed (551
  **Shipped**); Christmas floor wave (**LiteLLM 1.115.1 +
  1.114.3**, **vLLM 0.36.0 GA**, **Ollama 0.40.26 GA** — agent
  runtime slipped from rc1, LTS 1.108.35) → row **554** filed
  am, **Shipped** same day; Messages ingress+replay flattened
  interleaved 5.6 thinking and L6 egress dropped signed blocks
  → row **555** filed pm. OR SDK 1.3.354/355 shapes; OptiLLM
  0.4.2. Eligible 13 → 12 → **one** filing each run.

- **2026-12-24 am + pm (LTS 1.108.35; Kong 2.4.2; speech
  `languages` filed then Shipped; Claude 5.6 gap filed)** —
  LiteLLM **LTS 1.108.35** repairs two 1.108.34 regressions
  (floor stale). **Kong 2.4.2** rate-limit counter compat.
  **Ollama 0.40.26-rc1** hold. OR SDK 1.3.352 noise / 1.3.353
  batch/image `web_fetch_requests`; vLLM 0.36.0rc2 hold. Inward:
  speech discovery shipped am → row **553** filed, **Shipped**
  same day; 5.6 pricing collision + stop collapse → row **551**
  filed pm. Eligible 17 → 16 → **one** filing each run.

- **2026-12-23 pm (compare floors Shipped; cap ≥20 → zero
  filings)** — Compare/setup pins landed: LiteLLM **1.115.0 GA** /
  **1.108.34 LTS**, Ollama **0.40.25**, vLLM **0.35.0**, llama.cpp
  **v1.2.0**. Hold 1.116.0-rc.1. Eligible **20** → filed **zero**.

- **2026-12-23 (LiteLLM 1.115.0 STABLE + 1.108.34 LTS)** —
  **v1.115.0 GA** ends the rc hold; **LTS 1.108.34**. Compare/
  setup floors filed then shipped same day. Eligible 19 → **one**
  filing.

- **2026-12-21 + 12-22 (Claude Opus/Sonnet 5.6; OR data-trust
  quad-drop; Resumable Messages)** — Anthropic **Opus/Sonnet 5.6
  GA** → watch **551**; **Resumable Messages** beta → watch
  **552**; OR Verified ZDR → 547 + **`:tee`** → 535. Eligible
  32→23 → **zero** all four runs.

- **2026-12-20 → 10-28** — Condensed: OR shadow routing (549) /
  MCP tool images (550) / LiteLLM 1.114.x / Portkey 2.37.0 /
  Kong 2.4.0–2.4.1 / Ollama 0.40.23–25 GA / live-fetch SSRF 548
  filed + **Shipped**; 534–544 watch births; 474–532 filing
  bands. Eligible 106→38 → zero gap filings.
