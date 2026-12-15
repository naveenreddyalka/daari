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

## Where daari stands (verified in-tree, 2026-12-15)

**Loop velocity.** First scan of the day after the 12-14 BYOK
`is_required` / outward-flat PRD. Eligible `auto-dev` backlog is **69**
(≥20 cap) — this run files **zero** new issues so the drain can
continue. Keep the CI-pinned Sol promo cue (`test_sol_promo_end_date`:
gpt-5.6 → baseline **2026-11-30**).

**Outward (delta since the 12-14 scan).** LiteLLM stable **1.113.5**
(2026-12-15: `silent_model` on Messages/Responses; spend queues unless
`use_spend_logs_ledger: true`; Azure Redis AKS client-ID cache;
PgBouncer virtual-key 401; Rust DB pool fail-fast) + **1.112.7**
backport → retarget watch **533**; LTS still **1.108.31**; hold
**1.114.0-rc.3** (`v1.115.0-dev.*` ignored). Flat elsewhere: Portkey
**2.36.0**; Kong **2.3.3** (2.4 not GA); OpenRouter API changelog still
12-03 (SDK regen → **1.3.299** Decisions extract schemas —
console/alpha plane); Anthropic (12-11 Compliance API project deletion
still newest); OpenAI (no post–GPT-6.3 Astra API changelog); Ollama
**0.40.22** (`0.40.23-rc0` pre only); vLLM **0.35.0** (`0.36.0rc0`
hold); llama.cpp daily builds; MCP spec. GPT-6.3 Astra watch **542**
unchanged (still absent from catalog).

**Inward theme: 523–527 nearly drained.** Safety Retention
google/other, `tool_search_call`, and cancelled-Responses billing
**Shipped** (12-14→12-15) — band open only on the 11-28→11-29 fence.
BYOK triad remains complete. Compare bumps (533→1.113.5), Ollama/vLLM
docs (539/540), Portkey 2.36 ports/OAuth parity (537), pre-auth spend
silence, Carbon cliff pins, and prior fences remain open under the
cap.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40; >272K $16/$80; fast 2×, no Ultrafast; batch-only discount) + capability doors (Responses audio input, `video_read`, persistent reasoning) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | Watch (cap) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | Watch (cap) |
| 533 | Compare LTS floor → 1.108.31; stable → 1.113.5; hold 1.114.0-rc.3 | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Watch (cap) |
| 539 | Docs/setup: Ollama floor → 0.40.22 GA (MLX conversation paging, DeepSeek V4.1 Flash) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | Watch (cap) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | Watch (cap) |
| 535 | Honor `provider.tee` on marketplace / OpenRouter legs | 3 | 2 | OpenRouter ProviderPreferences | Local TEE preference without cloud OR console | Watch (cap) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) | 3 | 2 | OpenRouter 12-01 discovery | Local catalog honesty for ASR/rerank clients | Watch (cap) |
| 537 | Portkey 2.36 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor; Decisions Gemini | 3 | 2 | Portkey 2.36.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | Watch (cap) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528 | Skip usage/spend rows for pre-authentication refusals | 4 | 2 | LiteLLM 1.111.1 / 1.108.21 | On-box ledger matches invoice without \$0 auth noise | Filed [#2563](https://github.com/naveenreddyalka/daari/issues/2563) |
| 529 | Preserve `BatchImageGeneration*` on batch create + `/results` | 3 | 2 | OpenRouter Batches 11-30 | Overnight image jobs without hosted batch plane | Filed [#2564](https://github.com/naveenreddyalka/daari/issues/2564) |
| 530 | Compare LTS floor → 1.108.21; note 1.111.1 spend silence | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Filed [#2565](https://github.com/naveenreddyalka/daari/issues/2565) |
| 531 | Hermetic pin Carbon/Argon list rates on/after 2026-12-01 | 3 | 1 | Google AI Studio pricing | Promo cliff agent-verifiable in CI | Filed [#2566](https://github.com/naveenreddyalka/daari/issues/2566) |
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

Watch rows (do not file yet — backlog ≥20): **533–542** above; LiteLLM
**1.113.x GA** remainder (ITPM/OTPM, LDAP sync, Huawei MaaS, Lens
key/team tracing + SDK callback, Presidio tool-call PII mask,
per-key/user/team semantic-cache params; 1.113.5 `silent_model` on
Messages/Responses + spend-queue default / `use_spend_logs_ledger`;
1.113.4 single-pod spend-delivery + FIPS seal; Bedrock `web_search`
IAM tip) until cap allows compare + parity picks; **1.114.0-rc.3**
hold until GA; control plane / priority queues /
gpt-live WebRTC / Redis-shared cooldowns / Meta Muse / Live Avatar /
FOCUS 1.5 dashboards / Rust forwarding-policy; full OpenRouter alignment
plugin; SCIM org-role mappings; OR capacity / SCIM-group guardrails; TEE
catalog rates until `provider.tee` ships; `SpeechOutputModality.languages`
until speech-model discovery; OR `3d` generation `api_type` (python-sdk
1.3.285+) until 3D endpoints/models render on the changelog; OR
`decisions.create()` (python-sdk 1.3.288) until the decisions API
renders on the docs changelog — then file compare/parity against
daari's shipped `POST /v1/decisions`; OR `auto-pareto-router` preset
plugin (added 1.3.286, breaking-removed 1.3.287) until it restabilizes;
OR SDK 1.3.299 Decisions extract schemas (console/alpha); OpenAI
text-watermarking Admin API (12-11) — org/console plane; Portkey 2.36
Gemini-on-Messages thought signatures (daari's Messages ingress is
model-agnostic — revisit if local Gemini tiers emit signatures) +
Realtime forward-headers (row 8); vLLM `/v1/realtime` and
`connex`/`sparse_disk` weight-transfer planes until gateway-shaped;
`0.36.0rc0` hold; Ollama `0.40.23-rc0` hold; OpenAI org Admin API +
Health alerts + image-edit moderation / subagent token-usage SDK
surface + Java SDK 5.0 — console/SDK plane until gateway-shaped;
Anthropic Terraform / Managed Agents on Bedrock / Inference hooks file
checks / policy attestations + eligibility lists / Centralized
Management GA + Compliance Connectors API + MIP labels + Security
posture GA + Managed Agents pause + workload authorization grants +
IP-allowlist Admin API + custom-tool permission policies + Managed
Agents async tools + telemetry-destination key limits + project-tags
Admin API + per-item Message Batch spans w/ `traceparent` opt-out
(12-10) + Compliance API project deletion (12-11) —
org-resource/console/compliance/telemetry plane; Astra/Sol for Law +
Rosalind (row 8); Kong Cedar / Token Vault / semantic-router / A2A /
SCIM / Web IQ — demand-triggered.

Verified this run: LiteLLM GitHub tags `v1.113.5` / `v1.108.31` /
`v1.114.0-rc.3` (plus `v1.112.7` backport + `v1.115.0-dev.*` ignore);
523–527 open only on fence; BYOK triad complete; zero `gpt-6.3` in
catalog (stops at the 11-17 gpt-6.2-astra/sol wave) and zero
`video_read` / persistent-reasoning handling in `daari/` — watch 542
still covers catalog + doors. Prior (12-14 pm): OpenRouter python-sdk
`v1.3.288` sole diff = `decisions.create()` added; `v1.3.286`/`287`
`auto-pareto-router` plugin union added then breaking-removed; daari
ships `daari/gateway/decisions.py` today; healthcare catalog in
`settings.py` stops at `gpt-6.2-astra-healthcare` /
`gpt-6-astra-healthcare` — no 6.3-astra/6.1-terra/6-luna configs
(542). Prior (12-14): BYOK `is_required`
Shipped; outward flat at 1.113.4. Prior (12-13 pm): LiteLLM
`v1.112.6` + OR python-sdk `v1.3.285` `3d` `api_type`. Prior (12-13):
LiteLLM 1.113.4 / LTS 1.108.31; Seed-TTS Shipped. Prior (12-12 pm):
GPT-6.3 Astra watch opened; `is_byok_only` + ChatAnnotation Shipped.
Prior (12-12 am): Safety Retention openai dial in-tree; compare floors
cite older pins until watch 533 lands (stable bump target now
**1.113.5**, LTS **1.108.31**, hold **1.114.0-rc.3**). Prior
(12-11 pm): Portkey 2.36 SSRF IP-literal parity already in
`validate_egress_url` / `is_trusted_custom_host`; real 537 gap is
hostname-only allowlist + no https floor on MCP OAuth/JWKS. Anthropic
Messages async tools (541) still drop `tool_result.status` on
ingress/bridge; no `wait` / `async_tools` capability. Condensed prior
Shipped: compact-to-fit + MCP grant fail-closed; BYOK `is_exclusive` +
`is_byok_only` + `is_required` + headers + OAuth `extra_token_params`;
speech `output_delivery` + batches `/results`; `context_management`
via compact-to-fit; data-policy / zero_retention / EFS / ZDR metrics;
healthcare catalog + PHI/BAA tip; image provider prefs +
priority/cached billing; omit-`X-Daari-*`; flex gate; facade tools;
tenant-BYOK breaker; Sol promo end-date honesty (gpt-5.6 → baseline
2026-11-30, pinned by CI); 513–517 band; Seed-TTS 3.0; Safety
Retention google/other; `tool_search_call`; cancelled-Responses
billing.

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — pre-auth spend silence (528);
   Carbon/Argon cliff pin (531); cancelled Responses billing (526)
   **Shipped** (12-15); Safety Retention google/other (524)
   **Shipped** (12-14); BYOK triad **complete**; GPT-6.3 catalog +
   healthcare honesty (542) when cap allows.
2. **Compare freshness (when cap allows)** — LTS 1.108.31 (533) after
   1.108.21 (530); promote stable floor to **1.113.5**; hold
   1.114.0-rc.3; Ollama 0.40.22 GA docs (539); vLLM 0.35.0 GA docs
   (540).
3. **Retention honesty** — Safety Retention openai (518) +
   google/other (524) **Shipped**; data-policy floor (Shipped);
   zero_retention (Shipped); EFS / image ZDR; `provider.tee` (535) when
   TEE catalog matters.
4. **Frontier / batch wire-shape** — Messages async tools (541, highest
   impact of the watch band); batch image schemas (529) + `id` (534);
   STT/rerank discovery (536); Portkey Decisions Gemini / MCP auth-URL
   (537); `tool_search_call` **Shipped** (12-14); Seed-TTS **Shipped**
   (12-13); GPT-6.3 Responses audio / `video_read` /
   persistent-reasoning doors (542); OR `decisions.create()` parity
   when it renders on the changelog.
5. **Hermetic fences + demand row 8** — fence 532 + 523–527 night fence
   + 518–522 night fence + prior-wave fences (505 evening fence
   Shipped 12-08); OR SCIM/capacity (538) and DCR / A2A / Realtime /
   FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-15 (LiteLLM 1.113.5; 523–527 nearly drained; backlog
  cap)** — Outward: LiteLLM stable **1.113.5** (`silent_model` on
  Messages/Responses; spend-queue default / `use_spend_logs_ledger`;
  Azure Redis AKS client-ID; PgBouncer virtual-key 401; Rust DB pool
  fail-fast) + **1.112.7** backport → watch **533** retargeted; LTS
  **1.108.31** / hold **1.114.0-rc.3** unchanged. Flat: Portkey
  2.36.0, Kong 2.3.3, OR API 12-03 (SDK 1.3.299 Decisions extract
  schemas — console/alpha), Anthropic 12-11, OpenAI GPT-6.3 watch,
  Ollama 0.40.22 (`0.40.23-rc0` pre), vLLM 0.35.0 (`0.36.0rc0` hold).
  Inward: Safety Retention google/other + `tool_search_call` +
  cancelled-Responses **Shipped** — 523–527 open only on fence.
  Eligible backlog 69 → filed **zero**.

- **2026-12-14 pm (OR `decisions.create()` + `auto-pareto-router`
  flap; OpenAI healthcare configs append; Retention google/other +
  `tool_search_call` Shipped; flake filed)** — Unparked the 12-13 pm
  PRD (CONFLICTING + `test_speech` flake CI failure; flake recurrence
  filed as a regression issue). Outward: OpenRouter python-sdk
  **1.3.288** adds `decisions.create()` (daari already ships
  `POST /v1/decisions` → watch note); **1.3.286→287** added then
  breaking-removed an `auto-pareto-router` preset plugin (watch note);
  OpenAI 12-11 block grew healthcare configs (6.3-astra / 6.1-terra /
  6-luna → folded into watch 542) + text-watermarking Admin API
  (console plane). Flat elsewhere. Inward: Safety Retention
  google/other + `tool_search_call` **Shipped** — 523–527 open only on
  cancelled-Responses + fence. Eligible backlog 69 → gap filings
  **zero**, one regression filing.

- **2026-12-14 (BYOK `is_required` Shipped; outward flat; backlog
  cap)** — Outward: no new GA floors — LiteLLM still **1.113.4** /
  LTS **1.108.31** / hold **1.114.0-rc.3** (`v1.115.0-dev.*` ignored);
  Portkey 2.36.0, Kong 2.3.3, OR 12-03, Anthropic 12-11, OpenAI
  GPT-6.3 watch, Ollama 0.40.22, vLLM 0.35.0 unchanged. Inward: BYOK
  `frontier_is_required` **Shipped** — triad complete; 523–527 open on
  Retention google/other + `tool_search_call` + cancelled-Responses +
  fence. Eligible backlog 71 → filed **zero**.

- **2026-12-13 pm (delta scan; LiteLLM 1.112.6 backport; OR `3d`
  `api_type`; backlog cap)** — Second scan of the day (morning PRD
  landed 05:35 UTC). Outward: LiteLLM **1.112.6** backports single-pod
  spend-ledger delivery to the 1.112 line (folds into watch 533);
  **1.115.0-dev.2** dev cut ignored; OpenRouter python-sdk **1.3.285**
  adds a `3d` `api_type` on `GET /generations` (3D-modality leading
  indicator → OR watch note); semantic-router v1.4.0 SDK-only typing.
  Flat elsewhere. Inward: zero merges in window. Eligible backlog 72 →
  filed **zero**.

- **2026-12-13 (LiteLLM 1.113.4 / LTS 1.108.31; Seed-TTS Shipped;
  backlog cap)** — Outward: LiteLLM stable **1.113.4** (single-pod
  spend-ledger delivery; FIPS image always-on + sealed session/MCP
  tokens) + LTS **1.108.31** (Bedrock OpenAI `prompt_cache_breakpoint`
  under `drop_params`) → watch **533** retargeted; **1.114.0-rc.3**
  hold. Flat: Portkey 2.36.0, Kong 2.3.3, OR, Anthropic, OpenAI, Ollama
  0.40.22, vLLM 0.35.0. Inward: Seed-TTS 3.0 **Shipped** — 518–522 open
  only on fence. Eligible backlog 72 → filed **zero**.

- **2026-12-12 pm (GPT-6.3 Astra; morning PRD unparked; `is_byok_only` +
  ChatAnnotation Shipped; backlog cap)** — Unparked the morning PRD PR
  (its condensation dropped the CI-pinned Sol promo cue; restored +
  merged main; auto-merge landed it). Outward: OpenAI **GPT-6.3 Astra**
  (Responses direct audio input, `video_read` tool, persistent
  reasoning beta, no Ultrafast; $8/$40 Standard) → **new watch 542**.
  Flat elsewhere. Inward: BYOK `is_byok_only` + ChatAnnotation batches
  Shipped — 518–522 open only on Seed-TTS + fence. Eligible backlog 73
  → filed **zero**.

- **2026-12-12 (LiteLLM 1.113.3 / 1.114.0-rc.3; Safety Retention openai
  Shipped; v1.5.0; backlog cap)** — Outward: LiteLLM stable **1.113.3**
  (spend-delivery retry backlog; Bedrock Responses `web_search` keep;
  `meteorjson` via `proxy` extra) + **1.114.0-rc.3** (Messages stream
  input/cache spend; MCP `tools/list` speed) → watch 533 retargeted;
  Anthropic 12-11 Compliance API project deletion → console watch. Flat:
  Portkey 2.36.0, Kong 2.3.3, OR, Ollama 0.40.22, vLLM 0.35.0. Inward:
  Safety Retention openai (518) Shipped; daari v1.5.0 released. Eligible
  backlog 74 → filed **zero**.

- **2026-12-11 pm (Portkey 2.36.0; Ollama 0.40.22 GA; Anthropic 12-10
  batch spans; backlog cap)** — Portkey **2.36.0** → watch 537
  (hostname-only allowlist; no https floor on MCP auth URLs). Ollama
  **0.40.22 GA** → watch 539. Anthropic project-tags + Message Batch
  spans → console/telemetry. Eligible backlog 76 → filed **zero**.

- **2026-12-11 (513–517 drained; LiteLLM 1.113.2 / LTS 1.108.30 /
  1.114.0-rc.2 hold; backlog cap)** — `creator_user_id`, LTS 1.108.20
  compare, Ollama 0.40.19 docs Shipped — **513–517 drained**. LiteLLM
  **1.113.2** / LTS **1.108.30** / **1.114.0-rc.2** → watch 533.
  Eligible backlog 76 → filed **zero**.

- **2026-12-10 pm → 12-02 (cap-zero band)** — 508 band drained;
  Anthropic Messages async tools → watch 541; LiteLLM 1.112.x→1.113.1 /
  LTS 1.108.22–29 / 1.114.0-rc.1 hold; vLLM **0.35.0** → watch 540;
  Portkey 2.35→2.36 path; OpenRouter 12-01 TEE/STT/rerank + 12-03
  SCIM/capacity (watches 534–538); speech `output_delivery` + batches
  `/results` + retention/FinOps/wire-shape wave Shipped. Eligible
  79–106 → filed **zero** each run.

- **2026-12-01 → 11-14** — Condensed filing bands (rows live above):
  528–532 pre-auth/batch-image/LTS/Carbon; 523–527 BYOK
  `is_required` + Retention google/other + `tool_search_call`;
  518–522 Retention openai + `is_byok_only` + ChatAnnotation +
  Seed-TTS; 513–517 TRUSTED_CUSTOM_HOSTS + app groups +
  `creator_user_id`; 508–512 BYOK exclusivity + headers + OAuth;
  474–507 FinOps/healthcare/Responses/speech.

- **2026-11-13 → 10-28** — Condensed: Extractions / refused-leg /
  llama.cpp; CMA + 1.108.x; coding-router / Gemini 4 / Kong through
  Apache 2.0 and this PRD's creation.
