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

## Where daari stands (verified in-tree, 2026-12-26 pm)

**Loop velocity.** Eligible `auto-dev` backlog **8** before this
run (8–19 band: at most **one** real-delta filing — used on
Resumable Messages pause honesty, row 552, the next milestone 4
pick after GPT-6.3 Astra). GPT-6.3 Astra catalog + capability
doors **Shipped** (542). Interleaved thinking replay **Shipped**
(555). Fences drained the 11-22 → 11-25 waves. Keep the
CI-pinned Sol promo cue (`test_sol_promo_end_date`: gpt-5.6 →
baseline **2026-11-30**). Open regressions remain (incl. the
live-DNS hermeticity one). After the filing the eligible count
is **9**.

**Outward.** Second flat window on 12-26 — no new GA:
LiteLLM **1.115.1** stable / **1.108.35** LTS /
1.116.0-rc.1 hold; Ollama **0.40.26** (native agent runtime
still absent — watch the next release); vLLM **0.36.0**;
llama.cpp **b13722** (b-tags only, GA stays **v1.2.0**); Kong
2.4.2; Portkey 2.37.0; OptiLLM 0.4.2; semantic-router 1.5.0;
Anthropic 12-22; OpenAI 12-21 (gpt-6.2-cyber); OR changelog
12-03 / blog 12-21; MCP blog 12-17; GPTCache/RouteLLM dormant.
OR python-sdk **1.3.356** / TS **1.5.290**
`allowed_passthrough_parameters[]` on endpoints +
ZDR-endpoints discovery still the only SDK delta (547 watch).
Setup note: `docs/setup/ollama.md` still says vLLM ≥ 0.35.0
while compare floors already pin 0.36.0 — docs drift, not this
band's filing.

**Inward.** GPT-6.3 Astra **Shipped** (542): catalog rates
(`gpt-6.3-astra` $8/$40, cached $0.40, ≥272K $16/$60), audio
capability, discovery `reasoning.persistent` + video input
modality, healthcare configs `gpt-6.3-astra-healthcare` /
`gpt-6.1-terra-healthcare` / `gpt-6-luna-healthcare`. Claude 5.6
interleaved thinking **Shipped** (555). Resumable Messages
verified absent (552, filed): `AnthropicRequest` drops
`resumption` + `server_timeout_minutes`; L6 payload never
forwards them; `server_timeout` maps to `stop` then `end_turn`;
paused timeout stays cacheable; zero `stop_details` /
`incomplete_content` on Messages egress. Prior: floors (554),
5.6 catalog + `schema_enforcement_failed` (551), speech
`languages` (553) — all **Shipped**; per-key/team `allowed_ips`
(#2144) = 1.115 parity; zero `:tee`/`verified_zdr` (535/547);
`mcp_egress.py` text-only (550); shadow evals config-only
(549); Messages async `tool_result.status:"running"` still
dropped (541).

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 555 | Claude 5.6 interleaved thinking signatures: keep written order of `thinking` vs `text` on Messages ingress + L6 replay (today replay is always thinking-prefix); return signed thinking blocks on L6 `/v1/messages` stream + non-stream so Claude Code can echo them. LiteLLM 1.115.1 patched this 400 class 12-25 | 5 | 3 | LiteLLM 1.115.1 / Anthropic preserved thinking | Claude Code talks to the local daemon; reordered or dropped signatures 400 the next L6 hop, and local tiers must still never see the signed chain | **Shipped** (12-26) |
| 554 | Compare/setup floors refresh: LiteLLM stable → **1.115.1** + LTS → **1.108.35**; Ollama floor → **0.40.26 GA** (no agent-runtime claim); vLLM → **0.36.0 GA**; extend the hermetic pin suite | 3 | 1 | LiteLLM / Ollama / vLLM release notes | Honest, CI-pinned floor advice for skip-LiteLLM buyers and the local engines daari fronts | **Shipped** (12-25) |
| 553 | Speech discovery `languages`: per-model language lists on speech cards in `GET /v1/models` (catalog-sourced, omitted when unknown; mirror in `capabilities.speech`) — OR discovery has had `SpeechOutputModality.languages` since 11-30 | 3 | 1 | OpenRouter models discovery 11-30 | Multilingual TTS clients pick a model from the **local** catalog, no hosted OR discovery round-trip | **Shipped** (12-24) |
| 552 | Resumable Messages beta (API 12-22): pass `resumption-2026-10-08` + `resumption` body + token round-trip; preserve `server_timeout` (today unknown → `stop`/`end_turn`); pass `stop_details` union + incomplete blocks; do not cache a paused turn as complete | 4 | 3 | Anthropic Platform 12-22 / TS SDK 1.25.0 | Long Claude turns through the local daemon keep pause honesty; local tiers must not swallow the new stop or drop the token | Filed [#2759](https://github.com/naveenreddyalka/daari/issues/2759) |
| 551 | Claude Opus/Sonnet 5.6 wave (API 12-21): catalog IDs + rates (`claude-opus-5-6` $4/$20, `claude-sonnet-5-6` $2/$10; cache-read $0.20 / $0.10) + collision-safe matching off `*-5`; Opus 30-day retention / ZDR eligibility honesty; Sonnet thinking always-on + default `medium`; pass through `schema_enforcement_failed` (today unknown → `stop`/`end_turn`) | 4 | 2 | Anthropic Platform 12-21 / Structured Outputs v2 | On-box FinOps + stop-reason honesty for the new default Claude pair without a hosted catalog round-trip; local tiers must not swallow the enforcement stop | **Shipped** (12-25) |
| 550 | Images from MCP tools: Anthropic's MCP connector beta (`mcp-client-2026-11-21`) returns tool-produced images in `mcp_tool_result`; daari's bridge (`providers/mcp_egress.py`) joins text items only and placeholders non-text | 3 | 2 | Anthropic Messages API 12-18 | Local MCP egress can pass image blocks to vision-capable local tiers without a hosted connector | Watch (cap) |
| 549 | Shadow routing rules: per-source-model traffic copies pinned to a BYOK key or exact endpoint, session-bucketed `sample_percent`, CRUD + targets listing; daari's #318 shadow evals are config-knob replay-compare only | 3 | 3 | OpenRouter SDK 1.3.326 12-19 | Shadow a frontier model onto a **local tier** under real load before cutting over — no cloud workspace or shadow key needed | Watch (cap) |
| 548 | **Lt live-fetch SSRF**: `_run_live_fetch` GETs prompt-supplied URLs (`fetch <url>` in any chat message) with `follow_redirects=True` and zero egress guards — cloud-metadata / private-network read primitive for any key holder; zero test coverage | 5 | 1 | LiteLLM 1.114.1 wave / Portkey 2.37.0 hardened this exact class this week | Guard already on-box: `daari/security/egress_url.py` (#1214) + `TRUSTED_CUSTOM_HOSTS` — one call site to wire, no hosted policy service | **Shipped** (12-18) |
| 547 | Verified ZDR honesty (now a public OR tier, blog 12-21, with canary retention/model-swap probes + a provider security-transparency table): `enforce_verified_zdr` sieve, current-key `data_policy`, `GET /generation` stored `metadata`, exporter `zdr_enforced` filter | 4 | 2 | OpenRouter Verified ZDR launch 12-21 / SDK 1.3.319–322 | On-box ZDR/trace honesty without a hosted OR round-trip; daari has ZDR + Safety Retention + traces, no verified sieve or key data_policy | Watch (cap) |
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (Nemotron 3.5 Decision 8B, clef-2, d3.1-nano) instead of hosted-only | 4 | 2 | Ollama 0.40.23 GA 12-17 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | Watch (cap) |
| 545 | Kong 2.4.x parity cluster: policy-filtered `ai-models-list` (OpenAI + Anthropic shapes), guardrail chunking + stream withhold/release, `batch_factor` + regional pricing + `output_file_id` repeat-read metering, `ai-budget-status`, MCP PII sanitizer; 2.4.1 adds Gemini tool-schema union conversion + `web_search` usage-count fix | 3 | 2 | Kong AI Gateway 2.4.1 12-18 | daari already policy-filters MCP `tools/list` + buffers guarded streams; models-list filtering and batch/regional billing factors are the real deltas | Watch (cap) |
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0; `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Docs **Shipped** (12-23); engine doors Watch |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` + `multi_choice` questions/answers (SDK 1.3.321) on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 / SDK 1.3.321 | Local System One can judge+extract without a hosted OR round-trip | Watch (cap) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40, cache writes $10/$20; >272K whole-request $16/$60, cached $0.80; fast 2×, no Ultrafast; batch half-rate) + capability doors (Responses audio input — `input_audio` item shapes, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.327 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | **Shipped** (12-26) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | **Shipped** (12-23); 0.36.0 **Shipped** (554, 12-25) |
| 533 | Compare floors → stable **1.115.0 GA** (12-22: Gateway Chat, MCP artifacts, per-key Allowed IPs — daari parity #2144 — identity-aware proxy JWT) + LTS **1.108.34** (exact-email SSO linking, `/v1/messages` guardrail fix); hold 1.116.0-rc.1; note MCP/OAuth SSRF wave + `scheduled_pricing` + `stream_ttft_timeout` parity. **LTS floor stale again 12-23: 1.108.35** fixes .34's Claude Code guardrail 400 + pass-through spend-log drop — bundle with next refresh | 3 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | **Shipped** (12-23); 1.115.1 / 1.108.35 **Shipped** (554, 12-25) |
| 539 | Docs/setup: Ollama floor → **0.40.25 GA** (0.40.23–24: decision models, MolmoWeb2 browser agents, OpenAI-compat tool-calling fixes; 0.40.25: mlx draft-block verification, Mistral 5 NemoChonk import) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | **Shipped** (12-23); 0.40.26 **Shipped** (554, 12-25) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | **Shipped** (12-16, with 529) |
| 535 | TEE routing door: honor `provider.tee` AND the new `:tee` model-slug suffix (encrypted inference, OR blog 12-21) on marketplace / OpenRouter legs | 4 | 2 | OpenRouter `:tee` launch 12-21 | Local tiers are the original "provider can't read your prompts" story; pass the `:tee` door through honestly when a leg does go to OR | Watch (cap) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) + `decisions` input modality on discovery (SDK 1.3.320) | 3 | 2 | OpenRouter 12-01 discovery / SDK 1.3.320 | Local catalog honesty for ASR/rerank clients | Watch (cap) |
| 537 | Portkey 2.36/2.37 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor + 2.37 MCP-OAuth sign-in hardening + Prometheus bearer token; Decisions Gemini | 3 | 2 | Portkey 2.37.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | Watch (cap) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528 | Skip usage/spend rows for pre-authentication refusals | 4 | 2 | LiteLLM 1.111.1 / 1.108.21 | On-box ledger matches invoice without \$0 auth noise | **Shipped** (12-16) |
| 529 | Preserve `BatchImageGeneration*` on batch create + `/results` | 3 | 2 | OpenRouter Batches 11-30 | Overnight image jobs without hosted batch plane | **Shipped** (12-16) |
| 530 | Compare LTS floor → 1.108.21; note 1.111.1 spend silence | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | **Shipped** (12-16; superseded by 533) |
| 531 | Hermetic pin Carbon/Argon list rates on/after 2026-12-01 | 3 | 1 | Google AI Studio pricing | Promo cliff agent-verifiable in CI | **Shipped** (12-17) |
| 532 | Fence 11-29→12-01 pre-auth spend / batch-image / LTS / Carbon wave | 2 | 2 | — (hermetic gate) | Catch fallthrough before next drain | Filed [#2567](https://github.com/naveenreddyalka/daari/issues/2567) |
| 523–527 | BYOK `is_required`; Safety Retention google/other; `tool_search_call`; cancelled Responses bill; 11-28→11-29 fence | 2–4 | 1–2 | OR / LiteLLM | Triad + retention + wire-shape | Retention google/other + `tool_search_call` + cancelled-Responses **Shipped** (12-14→12-15); `is_required` **Shipped** (12-13); fence open [#2556](https://github.com/naveenreddyalka/daari/issues/2556) |
| 518–522 | Safety Retention openai; `is_byok_only`; ChatAnnotation batches; Seed-TTS 3.0; 11-26→11-28 fence | 2–4 | 1–2 | OR / — | Retention + FinOps + hermetic | openai dial + `is_byok_only` + ChatAnnotation + Seed-TTS **Shipped** (12-12→12-13); fence open [#2544](https://github.com/naveenreddyalka/daari/issues/2544) |
| 513–517 | TRUSTED_CUSTOM_HOSTS; app groups; `creator_user_id`; LTS 1.108.20; Ollama 0.40.19 GA | 2–4 | 1–2 | Portkey / LiteLLM / OR / Ollama | SSRF + CM + compare floors | All **Shipped** (drained 12-11) |
| 508–512 | BYOK `is_exclusive`; per-key headers; OAuth `extra_token_params`; provisional dial; `compaction_trigger` | 3–4 | 1–2 | OR / LiteLLM / Portkey | Tenancy + IdP + Codex wire | All **Shipped** (provisional landed 12-10) |
| 505–507 | Speech `output_delivery`; batches `/results`; evening fence | 2–3 | 2 | OpenRouter TTS/Batches | Local FileStore + hermetic pins | All **Shipped** |
| 499–502 | Tenant-BYOK breaker; `context_management`; compare 1.111.0; overnight fence | 2–4 | 1–2 | LiteLLM / OpenRouter | Credential blast radius + wire-shape | Breaker + `context_management` + compare **Shipped** (compare landed 11-27); fence open [#2466](https://github.com/naveenreddyalka/daari/issues/2466) |
| 494–498 | Healthcare; PHI/BAA; `configuration_update`; chat-latest; night fence | 2–4 | 1–2 | OpenAI | Clinical pins + Responses honesty | All **Shipped** except night fence [#2457](https://github.com/naveenreddyalka/daari/issues/2457) |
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

Watch rows (backlog 8 — one filing, row 552): **534–541,
543–547, 549–550** above (552 **Filed** 12-26 pm; 542
**Shipped** 12-26; 555 **Shipped** 12-26; 548 **Shipped** 12-18;
553 **Shipped** 12-24; 551 **Shipped** 12-25; 554 floors
**Shipped** 12-25; 533 + the 539/540/544 doc floors **Shipped**
12-23); Kong **2.2.4** LTS-line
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

Verified this run (12-26 pm): `gpt-6.3-astra` catalog + audio
door + `reasoning.persistent` + healthcare configs landed → 542
**Shipped**. Zero `resumption` / `stop_details` /
`incomplete_content`; `AnthropicRequest` drops the beta body;
`server_timeout` → `stop`/`end_turn` and stays cacheable → 552
filed. Landscape otherwise flat (LiteLLM 1.115.1 /
1.116.0-rc.1 hold, Ollama 0.40.26, vLLM 0.36.0, llama.cpp
b13722, Anthropic 12-22, OpenAI 12-21, Kong 2.4.2, Portkey
2.37.0, OR SDK 1.3.356). Prior (12-26 am): 555 **Shipped**, 542
filed then shipped same day. Prior (12-25): floors → 554 + 5.6
catalog → 551 **Shipped**. Shipped bands compact-to-fit + MCP
grant + BYOK triad + speech batches + retention/ZDR/EFS +
healthcare + Seed-TTS + `tool_search_call` + cancelled-Responses
+ pre-auth spend (528).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — live-fetch SSRF (548) **Shipped**
   (12-18); pre-auth spend 528, Carbon pin 531, cancelled Responses
   526, BYOK triad, Claude 5.6 catalog + stop-reason honesty (551,
   12-25), GPT-6.3 catalog + healthcare (542, 12-26) all
   **Shipped**. Next when cap allows: Kong-parity
   batch/regional billing (545).
2. **Compare freshness** — floors **Shipped** (554, 12-25):
   LiteLLM **1.115.1** / **1.108.35**, Ollama **0.40.26 GA**,
   vLLM **0.36.0 GA**; llama.cpp stays v1.2.0. Still watch: 544
   systemone engine doors; Kong 2.4.1/2.4.2 (545) + 2.2.4
   LTS-line MCP/stream fixes; Ollama native agent runtime (539,
   slipped from the 0.40.26 GA — watch the next release);
   1.116.0-rc.1 hold.
3. **Retention honesty** — Safety Retention openai (518) +
   google/other (524) **Shipped**; data-policy floor (Shipped);
   zero_retention (Shipped); EFS / image ZDR; Verified ZDR sieve +
   current-key `data_policy` (547 — public OR tier, 12-21); TEE door
   `provider.tee` + `:tee` slug (535); Opus 5.6 30-day / ZDR floor
   (551, **Shipped** 12-25).
4. **Frontier / batch wire-shape + local decisions** — speech
   discovery `languages` (553, **Shipped** 12-24); Claude 5.6 wave
   (551, **Shipped** 12-25); interleaved thinking signatures
   (555, **Shipped** 12-26); GPT-6.3 catalog + audio /
   `video_read` / persistent-reasoning doors (542, **Shipped**
   12-26); Resumable Messages (552, **Filed** 12-26 pm);
   Messages async tools (541); MCP tool-result images (550);
   OR Decisions v1 unify (543); local decisions catalog (546);
   shadow routing onto local tiers (549); batch image schemas
   (529/534) **Shipped**; STT/rerank discovery (536); Portkey
   MCP auth-URL (537); gpt-6.2-cyber demand.
5. **Hermetic fences + demand row 8** — fence 532 + prior-wave fences
   (505 evening fence Shipped 12-08); OR SCIM/capacity (538) and
   DCR / A2A / Realtime / FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-26 pm (GPT-6.3 Astra Shipped; Resumable Messages
  filed)** — Inward: 542 **Shipped** (catalog rates, audio
  door, persistent-reasoning discovery, 6.3/terra/luna
  healthcare). `resumption` / `stop_details` still absent;
  `server_timeout` collapses to `end_turn` and stays cacheable
  → row **552** promoted from watch and filed. Outward: second
  flat 12-26 window; llama.cpp b13722 (b-tags only). Eligible
  **8** (8–19 band) → **one** filing.

- **2026-12-26 (interleaved thinking Shipped; GPT-6.3 Astra
  catalog filed)** — Inward: 555 **Shipped** (order-preserving
  replay + signed-thinking echo on L6); fences drained the
  11-22 → 11-24 waves. `gpt-6.3-astra` verified absent from
  catalog + capabilities (unpriced flagship spend) → row
  **542** promoted from watch and filed, the pick milestone 1
  queued. Outward: first flat window since the Christmas wave;
  only delta **OR python-sdk 1.3.356**
  `allowed_passthrough_parameters[]` on endpoints +
  ZDR-endpoints discovery (547 watch). Eligible **9** (8–19
  band) → **one** filing.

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
