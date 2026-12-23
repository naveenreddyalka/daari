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

## Where daari stands (verified in-tree, 2026-12-23)

**Loop velocity.** Eligible `auto-dev` backlog **19** (8–19 band:
at most one real-delta filing) — filed **one**:
[#2727](https://github.com/naveenreddyalka/daari/issues/2727)
compare/setup floors (533, bundling the 539/540/544 doc floors).
Fences #2723–#2726 drained the 11-16 → 11-18 waves; zero feature
merges in window. Keep the CI-pinned Sol promo cue
(`test_sol_promo_end_date`: gpt-5.6 → baseline **2026-11-30**).
Open regressions remain.

**Outward.** **LiteLLM v1.115.0 STABLE** (12-22, ends the rc hold):
Gateway Chat, gateway-hosted MCP-published artifacts, per-key
Allowed IPs, identity-aware proxy JWT, Antigravity passthrough;
rc2's MCP OAuth `user_url_allowed_hosts` + no-redirect hardening
and provider budget-reset fix ride along. **LTS 1.108.34** (12-23):
SSO/JWT exact-email linking (`LITELLM_EMAIL_FALLBACK_LINKS_ANY_USER`
escape), `/v1/messages` guardrails keep Claude Code billing header
+ system blocks, RDS-Proxy spend-pinning fix. Hold 1.116.0-rc.1.
**OR python-sdk 1.3.345–351**: discovery/console churn, no daari
wire shapes (see watch band). **semantic-router 1.4.1 + 1.5.0**:
library-plane fixes (zero-vector NaN scoring, euclidean/manhattan
distance-as-score inversion, Chain/Merge thresholds, TF-IDF
Unicode). llama.cpp **b13665** (GA v1.2.0). OR blog: Batch API
scaling stats — marketing plane. Flat: Portkey 2.37.0; Kong 2.4.1;
Ollama 0.40.25 GA; vLLM 0.36.0rc1 hold (GA 0.35.0); OpenAI 12-21;
Anthropic 12-22 (no appends); OR API changelog 12-03; MCP 12-17;
OptiLLM/GPTCache/RouteLLM unchanged.

**Inward.** `cosine_similarity` (`daari/cache/semantic.py`) guards
zero norms → returns 0.0 — the semantic-router 1.4.1 NaN class
does not apply, never file. Per-key/team `allowed_ips` shipped
(#2144) — 1.115's per-key Allowed IPs already have daari parity.
Compare pins confirmed stale (stable 1.111.0/1.111.1, LTS
1.108.21, Ollama 0.40.19, vLLM 0.33/0.34, llama.cpp v1.0.0) →
filed #2727. Prior: unknown Anthropic stops still collapse to
`stop`/`end_turn` (551/552); zero 5.6/cyber rate rows; zero
`:tee`/`verified_zdr` (535/547); `mcp_egress.py` text-only (550);
shadow evals config-only (549).

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 552 | Resumable Messages beta (API 12-22): pass `resumption-2026-10-08` + `resumption` body + token round-trip; preserve `server_timeout` (today unknown → `stop`/`end_turn`); pass `stop_details` union + incomplete blocks; do not cache a paused turn as complete | 4 | 3 | Anthropic Platform 12-22 / TS SDK 1.25.0 | Long Claude turns through the local daemon keep pause honesty; local tiers must not swallow the new stop or drop the token | Watch (cap) |
| 551 | Claude Opus/Sonnet 5.6 wave (API 12-21): catalog IDs + rates (`claude-opus-5-6` $4/$20, `claude-sonnet-5-6` $2/$10) + lifecycle `migrate_to` off 5-5; Opus 30-day retention / ZDR eligibility honesty; Sonnet thinking always-on + default `medium`; pass through `schema_enforcement_failed` (today unknown → `stop`/`end_turn`); thinking-titles beta + Google Cloud `speed:"fast"` for Opus | 4 | 2 | Anthropic Platform 12-21 / Structured Outputs v2 | On-box FinOps + stop-reason honesty for the new default Claude pair without a hosted catalog round-trip; local tiers must not swallow the enforcement stop | Watch (cap) |
| 550 | Images from MCP tools: Anthropic's MCP connector beta (`mcp-client-2026-11-21`) returns tool-produced images in `mcp_tool_result`; daari's bridge (`providers/mcp_egress.py`) joins text items only and placeholders non-text | 3 | 2 | Anthropic Messages API 12-18 | Local MCP egress can pass image blocks to vision-capable local tiers without a hosted connector | Watch (cap) |
| 549 | Shadow routing rules: per-source-model traffic copies pinned to a BYOK key or exact endpoint, session-bucketed `sample_percent`, CRUD + targets listing; daari's #318 shadow evals are config-knob replay-compare only | 3 | 3 | OpenRouter SDK 1.3.326 12-19 | Shadow a frontier model onto a **local tier** under real load before cutting over — no cloud workspace or shadow key needed | Watch (cap) |
| 548 | **Lt live-fetch SSRF**: `_run_live_fetch` GETs prompt-supplied URLs (`fetch <url>` in any chat message) with `follow_redirects=True` and zero egress guards — cloud-metadata / private-network read primitive for any key holder; zero test coverage | 5 | 1 | LiteLLM 1.114.1 wave / Portkey 2.37.0 hardened this exact class this week | Guard already on-box: `daari/security/egress_url.py` (#1214) + `TRUSTED_CUSTOM_HOSTS` — one call site to wire, no hosted policy service | **Shipped** (12-18) |
| 547 | Verified ZDR honesty (now a public OR tier, blog 12-21, with canary retention/model-swap probes + a provider security-transparency table): `enforce_verified_zdr` sieve, current-key `data_policy`, `GET /generation` stored `metadata`, exporter `zdr_enforced` filter | 4 | 2 | OpenRouter Verified ZDR launch 12-21 / SDK 1.3.319–322 | On-box ZDR/trace honesty without a hosted OR round-trip; daari has ZDR + Safety Retention + traces, no verified sieve or key data_policy | Watch (cap) |
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (Nemotron 3.5 Decision 8B, clef-2, d3.1-nano) instead of hosted-only | 4 | 2 | Ollama 0.40.23 GA 12-17 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | Watch (cap) |
| 545 | Kong 2.4.x parity cluster: policy-filtered `ai-models-list` (OpenAI + Anthropic shapes), guardrail chunking + stream withhold/release, `batch_factor` + regional pricing + `output_file_id` repeat-read metering, `ai-budget-status`, MCP PII sanitizer; 2.4.1 adds Gemini tool-schema union conversion + `web_search` usage-count fix | 3 | 2 | Kong AI Gateway 2.4.1 12-18 | daari already policy-filters MCP `tools/list` + buffers guarded streams; models-list filtering and batch/regional billing factors are the real deltas | Watch (cap) |
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0 (**filed with 533, #2727**); `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Docs Filed (#2727); engine doors Watch |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` + `multi_choice` questions/answers (SDK 1.3.321) on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 / SDK 1.3.321 | Local System One can judge+extract without a hosted OR round-trip | Watch (cap) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40; >272K $16/$80; fast 2×, no Ultrafast; batch-only discount) + capability doors (Responses audio input — `input_audio` item shapes in SDK 1.3.327, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.327 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | Watch (cap) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | Filed with 533 (#2727) |
| 533 | Compare floors → stable **1.115.0 GA** (12-22: Gateway Chat, MCP artifacts, per-key Allowed IPs — daari parity #2144 — identity-aware proxy JWT) + LTS **1.108.34** (exact-email SSO linking, `/v1/messages` guardrail fix); hold 1.116.0-rc.1; note MCP/OAuth SSRF wave + `scheduled_pricing` + `stream_ttft_timeout` parity | 3 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Filed [#2727](https://github.com/naveenreddyalka/daari/issues/2727) (bundles 539/540/544 doc floors) |
| 539 | Docs/setup: Ollama floor → **0.40.25 GA** (0.40.23–24: decision models, MolmoWeb2 browser agents, OpenAI-compat tool-calling fixes; 0.40.25: mlx draft-block verification, Mistral 5 NemoChonk import) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | Filed with 533 (#2727) |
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

Watch rows (backlog 19 — one real-delta filing max): **534–547,
549–552** above (548 **Shipped** 12-18; 533 + the 539/540/544 doc
floors **Filed #2727** 12-23); LiteLLM **1.114.x** remainder
(spend reconciliation vs provider bills,
`/v1/messages` for chat-mode deployments, per-caller exact cache,
`scheduled_pricing`, `stream_ttft_timeout`, `latest`-alias governance;
plus the 1.113.x set: ITPM/OTPM, LDAP sync, Lens key/team tracing,
Presidio tool-call PII mask, per-key/user/team semantic-cache params,
`silent_model`, spend-queue default / `use_spend_logs_ledger`) until
cap allows parity picks; **1.115.0 GA** feature parity beyond #2144
IP allowlists (Gateway Chat, MCP-published artifacts, identity-aware
proxy JWT, control-plane Admin UI at `/ui/`) — demand-triggered;
**1.116.0-rc.1** hold until GA;
control plane / priority queues /
gpt-live-1.2 WebRTC live-video + voices (12-18) / Redis-shared
cooldowns / Meta Muse / Live Avatar /
FOCUS 1.5 dashboards / Rust forwarding-policy; full OpenRouter alignment
plugin; SCIM org-role mappings; OR capacity / SCIM-group guardrails; TEE
catalog rates + `:tee` slug door (535) until a TEE leg ships;
`SpeechOutputModality.languages`
until speech-model discovery; OR `3d` generation `api_type` (python-sdk
1.3.285+) until 3D endpoints/models render on the changelog; OR
Decisions API v1 (watch **543**) now on the 12-15 blog/docs guide
while the OpenAPI changelog still shows 12-03 alpha routes; daari
`POST /v1/decisions` stays OpenAI-shaped (list + `input`) and
extractions stay on `POST /v1/extractions`; OR `auto-pareto-router`
preset plugin (added 1.3.286, breaking-removed 1.3.287) until it
restabilizes; OR SDK **1.3.319** (1.3.310 `reasoning.persistent` on
models → 542; `inworld`/`subquadratic`/`ornn` enums; Decisions
`evidence[].native_sources`; 1.3.311 `GET /credits`
`grant_credits`/`grant_usage`; 1.3.313 `coding_agent_index` benchmark
field; 1.3.315 SCIM `role` shapes; 1.3.316 batch
`prompt_cache_breakpoint`; **1.3.318** generation `metadata` +
current-key `data_policy`; **1.3.319** `enforce_verified_zdr` +
**1.3.322** `zdr_enforced` exporter filter → watch **547**;
**1.3.320** `decisions` modality → 536; **1.3.321** `multi_choice` →
543; **1.3.325** batch `image_edit_details`; **1.3.326** shadow
routing → watch **549**; **1.3.327** Responses `input_audio` → 542;
**1.3.328** presets `prompt_cache_options.mode`; **1.3.329**
batch/image `cache_write_tokens_details` (passthrough verified);
**1.3.330** batch `warnings[]` + analytics 429; **1.3.331**
credits-purchases API w/ agent `skill.md` — console plane;
**1.3.332** TTS/image/video job error-shape noise; **1.3.333/334**
batch `response.body` reshape + `compaction.signature` content union
(passthrough verified) + presets request change; **1.3.335–337**
`alchemy` provider enum + presets ImageGeneration tool union;
**1.3.339** endpoints `perf_last_30m_by_workload.realtime`;
**1.3.340** product-feedback console plane; **1.3.342** discovery
`input_modalities[].union(image).supported_inputs` reshape → 536 —
until cap allows; **1.3.343** SCIM `viewer` + **1.3.344**
capacity `workspace_id` → 538 demand; **1.3.345** TTS
`response_format` change + **1.3.349/350** discovery
`max_characters`/`max_pixels`/`max_edge` → 536; **1.3.346**
capacity `limits[].models` breaking → 538; **1.3.347** models.list
`zdr` param change → 547; **1.3.348** regen noise; **1.3.351**
observability `filter_rules.field` — console plane);
semantic-router **1.5.0/1.4.1** (zero-vector NaN, distance-metric
score inversion, Chain/Merge thresholds — library plane; daari
zero-norm guard verified, never file); Ollama floor **0.40.25 GA**
(539); OpenAI gpt-6.2-cyber (12-21, approved-org Responses) +
silent GET `/models` pagination + text-watermarking
Admin API + fine-tuning shutdown + Agents outcome evaluator +
webhook Admin API — org/console / demand plane; Portkey 2.36
Gemini thought signatures + Realtime forward-headers (row 8); vLLM
`/v1/realtime` + `0.36.0rc1` hold; Kong 2.4.0 non-545 Konnect/
identity planes; Anthropic console/compliance watches through
Claude Academy (12-21) + Tag Bundle + Claude 5.6 catalog → **551**
+ Resumable Messages → **552**; Astra/Sol
for Law + Rosalind (row 8); Kong Cedar / Token Vault /
semantic-router / A2A / SCIM / Web IQ — demand-triggered.

Verified this run (12-23): `cosine_similarity` zero-norm guard
(`daari/cache/semantic.py` ~L121) — semantic-router 1.4.1 NaN
class N/A; per-key/team `allowed_ips` (#2144) = 1.115 Allowed-IPs
parity; compare pins stale → #2727. Prior (12-22): zero
`resumption` / `stop_details` / `server_timeout` in `daari/`;
unknown Anthropic stops collapse to `stop`/`end_turn` (552); zero
`supported_inputs` / `input_modalities` / `perf_last_30m` — OR SDK
1.3.338–342 discovery churn never touches a daari wire shape.
Prior (12-21): zero `claude-opus-5-6` / `claude-sonnet-5-6` /
`gpt-6.2-cyber` pricing/catalog rows; `schema_enforcement_failed`
collapses in stop maps (551); OR Verified ZDR + `:tee` + canary +
security table (535/547); SDK 1.3.332–337 batch-body passthrough
verified + `alchemy`/presets noise.
Prior (12-18 pm): live-fetch SSRF → **548 Shipped**; Portkey 2.37
parity in-tree. Prior condensed: Kong 2.4 / LiteLLM 1.114 /
Ollama decisions (546) / OR 1.3.318–325 (547) / llama.cpp v1.2.0
(544) / Decisions v1 (543) / GPT-6.3 (542) / Messages async (541);
Shipped bands compact-to-fit + MCP grant + BYOK triad + speech
batches + retention/ZDR/EFS + healthcare + Seed-TTS +
`tool_search_call` + cancelled-Responses + pre-auth spend (528).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — live-fetch SSRF (548) **Shipped**
   (12-18); pre-auth spend 528, Carbon pin 531, cancelled Responses
   526, BYOK triad all **Shipped**. Next when cap allows: Claude 5.6
   catalog + stop-reason honesty (551), GPT-6.3 catalog + healthcare
   (542), Kong-parity batch/regional billing (545).
2. **Compare freshness** — **Filed #2727** (12-23): stable →
   **1.115.0 GA**, LTS → **1.108.34** (533); Ollama 0.40.25 GA docs
   (539); vLLM 0.35.0 GA docs (540); llama.cpp v1.2.0 floor (544
   docs part). Still watch: 544 systemone engine doors; Kong floor
   → 2.4.1 (545).
3. **Retention honesty** — Safety Retention openai (518) +
   google/other (524) **Shipped**; data-policy floor (Shipped);
   zero_retention (Shipped); EFS / image ZDR; Verified ZDR sieve +
   current-key `data_policy` (547 — public OR tier, 12-21); TEE door
   `provider.tee` + `:tee` slug (535); Opus 5.6 30-day / ZDR floor
   (551).
4. **Frontier / batch wire-shape + local decisions** — Resumable
   Messages (552, new); Claude 5.6 wave (551); Messages async
   tools (541); MCP tool-result images (550); OR Decisions v1
   unify (543); local decisions catalog (546); shadow routing
   onto local tiers (549); batch image schemas (529/534)
   **Shipped**; STT/rerank discovery (536); Portkey MCP auth-URL
   (537); GPT-6.3 Responses audio / `video_read` /
   persistent-reasoning (542); gpt-6.2-cyber demand.
5. **Hermetic fences + demand row 8** — fence 532 + prior-wave fences
   (505 evening fence Shipped 12-08); OR SCIM/capacity (538) and
   DCR / A2A / Realtime / FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-23 (LiteLLM 1.115.0 STABLE + 1.108.34 LTS; filed
  #2727)** — **v1.115.0 GA** ends the rc hold (Gateway Chat, MCP
  artifacts, per-key Allowed IPs — daari parity #2144 —
  identity-aware proxy JWT); **LTS 1.108.34** (exact-email SSO
  linking, `/v1/messages` guardrail fix); hold 1.116.0-rc.1.
  Filed **#2727**: compare/setup floors (533 + 539/540/544 docs).
  OR SDK **1.3.345–351** discovery/console churn (no wire shapes);
  **semantic-router 1.5.0/1.4.1** library fixes — daari zero-norm
  guard verified. OR blog Batch-API stats post — marketing.
  Inward: fences #2723–#2726 (11-16 → 11-18 waves). Eligible 19
  (8–19 band) → **one** filing.

- **2026-12-22 am + pm (Resumable Messages; OR SDK 1.3.338–344)** —
  Anthropic **Resumable Messages** beta → watch **552**
  (`server_timeout` stop, `stop_details` union, token round-trip);
  console cost-report nulls + Claude Tag Bundle. OR SDK
  **1.3.343/344** SCIM `viewer` + capacity `workspace_id` → 538;
  **1.3.338–342** discovery churn (`perf_last_30m`,
  `supported_inputs` reshape → 536) — all verified no-wire.
  llama.cpp b13611/b13636. Inward: fences #2712 + #2715–#2722
  waves. Eligible 29→25→23 → **zero** both runs.

- **2026-12-21 am + pm (OR data-trust quad-drop; Claude Opus/Sonnet
  5.6; gpt-6.2-cyber)** — OR blog 12-21: **Verified ZDR tier** →
  547 (impact 3→4); **`:tee` TEE routing** → 535 (impact 3→4);
  canary probes + provider security table folded into 547.
  Anthropic 12-21: **Opus/Sonnet 5.6 GA** → watch **551**
  (catalog/rates, retention floor, thinking always-on,
  `schema_enforcement_failed`, thinking-titles, GC fast mode);
  Claude Academy Admin API → console watch. OpenAI gpt-6.2-cyber →
  demand/watch. OR SDK **1.3.332–337**: batch `response.body` +
  `compaction.signature` (passthrough verified), `alchemy` enum +
  presets noise. Inward: fences #2703–#2711. Eligible 32→29 →
  **zero** both runs.

- **2026-12-19 + 12-20 (OR shadow routing; MCP tool images; LiteLLM
  1.114.2; Kong 2.4.1; Ollama 0.40.25 GA; OR SDK 1.3.326–331)** —
  OR SDK **1.3.326 shadow-routing API** → watch **549**; **1.3.327**
  Responses `input_audio` → 542; Anthropic **images from MCP tools
  beta** → watch **550**; LiteLLM **1.114.2** → 533; **Kong 2.4.1**
  → 545; vLLM **0.36.0rc1** hold (540); Ollama **0.40.25 GA** → 539;
  OR SDK 1.3.328–331 (cache-write passthrough verified;
  credits-purchases console plane). Inward: 548 + offline-mode
  observability + fences 10-29 → 11-08. Eligible 47→38 → **zero**.

- **2026-12-17 + 12-18 (LiteLLM MCP-SSRF wave; Portkey 2.37.0; 548
  filed + Shipped same day)** — LiteLLM 1.114.0/1.114.1 + LTS
  1.108.32/33 harden MCP OAuth egress (533); Portkey 2.37.0 (537);
  Kong 2.4.0 (545); Ollama 0.40.23/24 GA (539 + 546); OR SDK
  1.3.318–325 → watch **547**; OpenAI gpt-live-1.2. Live-fetch SSRF
  **Shipped** same day. Eligible 67→55 → zero filings.

- **2026-12-16 → 12-02 (cap-zero band)** — llama.cpp v1.2.0 GA (544);
  OR Decisions v1 (543); GPT-6.3 Astra (542); Portkey 2.36.0 (537);
  Messages async tools (541); vLLM 0.35.0 (540); OR TEE/STT/rerank +
  SCIM/capacity (534–538); Anthropic console watches. Inward: 508 +
  513–517 bands, BYOK triad, Safety Retention, `tool_search_call`,
  cancelled-Responses, ChatAnnotation, Seed-TTS, pre-auth spend
  (528), batch images (529/534) **Shipped**; **v1.5.0 released**
  (12-12). Eligible 67–106 → filed **zero** each run.

- **2026-12-01 → 10-28** — Condensed: filing bands 474–532 (rows
  live above); Extractions / refused-leg / llama.cpp; CMA + 1.108.x;
  coding-router / Gemini 4 / Kong through this PRD's creation.
