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

## Where daari stands (verified in-tree, 2026-12-16)

**Loop velocity.** Eligible `auto-dev` backlog is **67** (≥20 cap) —
**zero** filings both 12-16 runs. Keep the CI-pinned Sol promo cue
(`test_sol_promo_end_date`: gpt-5.6 → baseline **2026-11-30**).

**Outward (delta since the 12-15 pm scan).** **OpenRouter Decisions
API v1** (12-15 blog + docs guide): `POST /api/v1/decisions` unifies
judgments and extractions under a keyed `questions` map (`extract_*` /
`multi_extract_*`); OpenAPI changelog still newest **12-03** (alpha
routes). python-sdk **1.3.299 → 1.3.310**: `reasoning.persistent` on
model discovery (fold into watch **542**); `inworld` / `subquadratic`
provider enums; Decisions `evidence[].native_sources`. **Anthropic
12-15/16** API tracing now covers advisor-tool calls, Managed Agents
compactions, Google Cloud Claude, `/v1/chat/completions`, and MCP
server traffic; Managed Agents limited-sandbox key rejection;
Terraform provider object-shape break — org/console/telemetry plane.
Ollama **`0.40.23-rc1`** (MLX Nemotron 3.5 Decision 8B) — hold until
GA. llama.cpp daily **b13361**. Flat: LiteLLM **1.113.5** / LTS
**1.108.31** / hold **1.114.0-rc.3**; Portkey **2.36.0**; Kong
**2.3.3**; OpenAI API changelog still 12-11; vLLM **0.35.0**
(`0.36.0rc0` hold); MCP spec 2026-07-28; semantic-router **0.5.0**.

**Outward (pm delta, 07:13→17:04 UTC).** **llama.cpp v1.2.0 GA**
(12-16 10:52): Anthropic-API named tools + single-text-block prompt-cache
normalization on `llama-server`; `/v1/responses` reports limit stops as
`incomplete` + emits `function_call_arguments.done`; service mode
(`--service-sock`, `/service/*`), `/models/unload?wait=1`,
`--models-max`/`--models-memory-margin`; **Nemotron 3.5 Decision 8B via
`/v1/systemone`**; Reverb/Phonon/Fish Audio TTS; Cohere Transcribe 2.0
ASR → watch **544** (daari docs pin the v1.0.0 floor; the systemone
facade gains a second native local engine). **OpenAI** changelog grew:
**self-serve fine-tuning API shut down** (12-15 — jobs/history gone,
fine-tuned models still inferenceable; daari's learning loop is local
mlx-lm LoRA, unaffected) and Agents API outcome evaluator
(`set_outcome`, 12-14) — console/Agents plane. **Anthropic 12-16
appended**: Sign in with Claude (beta) — OAuth identity plane. OR
python-sdk **1.3.311**: `GET /credits` gains optional `grant_credits` /
`grant_usage` (credit pool grants) — console billing plane. Ollama
**`0.40.23-rc2`** (12-14, correct from rc1) — hold until GA.

**Inward.** Pre-auth spend silence (**528**) **Shipped** overnight
(missing/malformed/unknown/expired credentials write no `$0` usage or
spend row). BYOK triad remains complete. 523–527 open only on the
11-28→11-29 fence. Watch **543** (OR Decisions v1 unify) is the new
highest wire-shape gap after Messages async tools (**541**). Compare
bumps (533), Ollama/vLLM docs (539/540), Portkey 2.36 ports/OAuth
(537), Carbon cliff pins, and prior fences remain open under the cap.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0; `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Watch (cap) |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 | Local System One can judge+extract without a hosted OR round-trip | Watch (cap) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40; >272K $16/$80; fast 2×, no Ultrafast; batch-only discount) + capability doors (Responses audio input, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.304 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | Watch (cap) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | Watch (cap) |
| 533 | Compare LTS floor → 1.108.31; stable → 1.113.5; hold 1.114.0-rc.3 | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Watch (cap) |
| 539 | Docs/setup: Ollama floor → 0.40.22 GA (MLX conversation paging, DeepSeek V4.1 Flash) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | Watch (cap) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | **Shipped** (12-16, with 529) |
| 535 | Honor `provider.tee` on marketplace / OpenRouter legs | 3 | 2 | OpenRouter ProviderPreferences | Local TEE preference without cloud OR console | Watch (cap) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) | 3 | 2 | OpenRouter 12-01 discovery | Local catalog honesty for ASR/rerank clients | Watch (cap) |
| 537 | Portkey 2.36 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor; Decisions Gemini | 3 | 2 | Portkey 2.36.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | Watch (cap) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528 | Skip usage/spend rows for pre-authentication refusals | 4 | 2 | LiteLLM 1.111.1 / 1.108.21 | On-box ledger matches invoice without \$0 auth noise | **Shipped** (12-16) |
| 529 | Preserve `BatchImageGeneration*` on batch create + `/results` | 3 | 2 | OpenRouter Batches 11-30 | Overnight image jobs without hosted batch plane | **Shipped** (12-16) |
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

Watch rows (do not file yet — backlog ≥20): **533–544** above; LiteLLM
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
Decisions API v1 (watch **543**) now on the 12-15 blog/docs guide
while the OpenAPI changelog still shows 12-03 alpha routes; daari
`POST /v1/decisions` stays OpenAI-shaped (list + `input`) and
extractions stay on `POST /v1/extractions`; OR `auto-pareto-router`
preset plugin (added 1.3.286, breaking-removed 1.3.287) until it
restabilizes; OR SDK **1.3.311** (1.3.310 `reasoning.persistent` on
models → 542; `inworld`/`subquadratic` enums; Decisions
`evidence[].native_sources`; 1.3.311 `GET /credits`
`grant_credits`/`grant_usage` — console billing plane); OpenAI
text-watermarking Admin API (12-11) + self-serve fine-tuning API
shutdown (12-15 — compare/docs note when cap allows; local mlx-lm
learning loop unaffected) + Agents API outcome evaluator (12-14 —
Agents plane) — org/console plane; Portkey 2.36
Gemini-on-Messages thought signatures (daari's Messages ingress is
model-agnostic — revisit if local Gemini tiers emit signatures) +
Realtime forward-headers (row 8); vLLM `/v1/realtime` and
`connex`/`sparse_disk` weight-transfer planes until gateway-shaped;
`0.36.0rc0` hold; Ollama `0.40.23-rc2` hold (MLX Nemotron 3.5 Decision
8B — revisit local decisions catalog on GA); OpenAI org Admin API +
Health alerts + image-edit moderation / subagent token-usage SDK
surface + Java SDK 5.0 — console/SDK plane until gateway-shaped;
Anthropic Terraform / Managed Agents on Bedrock / Inference hooks file
checks / policy attestations + eligibility lists / Centralized
Management GA + Compliance Connectors API + MIP labels + Security
posture GA + Managed Agents pause + workload authorization grants +
IP-allowlist Admin API + custom-tool permission policies + Managed
Agents async tools + telemetry-destination key limits + project-tags
Admin API + per-item Message Batch spans w/ `traceparent` opt-out
(12-10) + Compliance API project deletion (12-11) + Plugins API GA
w/ `content_scan.reason` hyphen→underscore flip (12-14) + API tracing
for advisor/compaction/chat-completions/MCP + Managed Agents
limited-sandbox key rejection + Terraform object-shape break (12-15/16)
+ Sign in with Claude beta (12-16 append — OAuth identity plane)
— org-resource/console/compliance/telemetry plane; Astra/Sol for Law +
Rosalind (row 8); Kong Cedar / Token Vault / semantic-router / A2A /
SCIM / Web IQ — demand-triggered.

Verified this run (12-16 pm): llama.cpp v1.2.0 release notes read in
full — daari pins the **v1.0.0** floor in `compare.md`,
`compare-litellm.md`, and `llamacpp-local-tier.md`, and the
`/v1/systemone` facade (`settings.py`, decision-model proxy) points at
any OpenAI-compatible root, so `llama-server`'s native Nemotron 3.5
Decision 8B `/v1/systemone` fits with zero code (544).
`daari/learning/finetune.py` is local mlx-lm LoRA and the gateway has
no `fine_tuning` routes — OpenAI's self-serve fine-tuning shutdown
touches nothing in-tree. Anthropic 12-16 block re-read in full — grew
the Sign in with Claude bullets after the am scan. OR OpenAPI
changelog still 12-03; MCP blog 11-24 + spec repo docs-only; Kong
2.3.3; Portkey 2.36.0 (self-hosted backend 1.32.1); LiteLLM tags
unchanged. Zero merges and zero new issues in the pm window.
Prior (12-16 am): OR Decisions v1 blog/guide read in full — daari
`decisions.py` still takes a `questions` **list** + `input`,
`extractions.py` alpha `fields` (543); SDK through 1.3.310; 528
**Shipped** (`test_preauth_spend_skip.py` + TRACKING); zero `gpt-6.3`
/ `reasoning.persistent` / `video_read` in `daari/` (542); Messages
async tools (541) still drop `tool_result.status` on ingress/bridge.
Prior condensed Shipped:
compact-to-fit + MCP grant fail-closed; BYOK triad; speech
`output_delivery` + batches `/results`; `context_management`;
data-policy / ZDR / EFS; healthcare + PHI/BAA; 513–517; Seed-TTS 3.0;
Safety Retention google/other; `tool_search_call`; cancelled-Responses
billing; pre-auth spend silence (528).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — pre-auth spend silence (528)
   **Shipped** (12-16); Carbon/Argon cliff pin (531); cancelled
   Responses billing (526) **Shipped** (12-15); Safety Retention
   google/other (524) **Shipped** (12-14); BYOK triad **complete**;
   GPT-6.3 catalog + healthcare honesty (542) when cap allows.
2. **Compare freshness (when cap allows)** — LTS 1.108.31 (533) after
   1.108.21 (530); promote stable floor to **1.113.5**; hold
   1.114.0-rc.3; Ollama 0.40.22 GA docs (539); vLLM 0.35.0 GA docs
   (540); llama.cpp v1.2.0 floor + systemone engine (544, new).
3. **Retention honesty** — Safety Retention openai (518) +
   google/other (524) **Shipped**; data-policy floor (Shipped);
   zero_retention (Shipped); EFS / image ZDR; `provider.tee` (535) when
   TEE catalog matters.
4. **Frontier / batch wire-shape** — Messages async tools (541);
   OR Decisions v1 unify (543, new); batch image schemas (529) + `id`
   (534) **Shipped** (12-16); STT/rerank discovery (536); Portkey Decisions Gemini / MCP
   auth-URL (537); `tool_search_call` **Shipped** (12-14); Seed-TTS
   **Shipped** (12-13); GPT-6.3 Responses audio / `video_read` /
   persistent-reasoning doors + `reasoning.persistent` catalog (542).
5. **Hermetic fences + demand row 8** — fence 532 + 523–527 night fence
   + 518–522 night fence + prior-wave fences (505 evening fence
   Shipped 12-08); OR SCIM/capacity (538) and DCR / A2A / Realtime /
   FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-16 pm (llama.cpp v1.2.0 GA; OpenAI fine-tuning shutdown;
  cap-zero)** — Outward: **llama.cpp v1.2.0** (12-16) — Anthropic
  named tools + prompt-cache normalization, `/v1/responses`
  `incomplete` limit stops, service mode, `/v1/systemone` Nemotron 3.5
  Decision 8B → watch **544**; OpenAI **self-serve fine-tuning API
  shut down** (12-15) + Agents outcome evaluator (12-14) —
  console/Agents plane, local mlx-lm learning loop unaffected;
  Anthropic 12-16 append: Sign in with Claude beta; OR SDK **1.3.311**
  (`grant_credits`/`grant_usage` on `GET /credits`); Ollama
  `0.40.23-rc2` hold. Flat elsewhere. Inward: zero merges in the
  07:13→17:04 window; batch image preservation (529 + `id` 534)
  **Shipped** mid-run. Eligible backlog 67 → filed **zero**.

- **2026-12-16 (OR Decisions API v1; 528 pre-auth spend Shipped;
  backlog cap)** — Outward: OpenRouter **Decisions API v1** (12-15)
  unifies judgments + extractions → watch **543**; SDK **1.3.310**
  (`reasoning.persistent` → 542; inworld/subquadratic enums);
  Anthropic 12-15/16 tracing + sandbox + Terraform — console plane;
  Ollama `0.40.23-rc1` hold. Flat: LiteLLM 1.113.5 / LTS 1.108.31,
  Portkey 2.36.0, Kong 2.3.3, OpenAI 12-11, vLLM 0.35.0, OR OpenAPI
  changelog 12-03. Inward: pre-auth spend silence **Shipped**.
  Eligible backlog 68 → filed **zero**.

- **2026-12-15 pm → 12-14 (cap-zero band)** — LiteLLM **1.113.5** /
  LTS 1.108.31 (watch 533); Anthropic Plugins API GA watch; OR
  python-sdk `decisions.create()` + `auto-pareto-router` flap; OpenAI
  healthcare configs append (→ 542) + text-watermarking Admin API; one
  `test_speech` flake regression filing; 12-13 pm + 12-14 pm PRDs
  unparked. Inward: BYOK `is_required` **Shipped** (triad complete);
  Safety Retention google/other + `tool_search_call` +
  cancelled-Responses **Shipped** — 523–527 open only on the fence.
  Eligible 69–71 → gap filings **zero** each run.

- **2026-12-13 pm → 12-11 (cap-zero band)** — LiteLLM 1.113.2→1.113.4
  / LTS 1.108.30→31 / 1.114.0-rc hold (watch 533 retargeted each run);
  **1.112.6** spend-ledger backport; OR python-sdk 1.3.285 `3d`
  `api_type` watch note; OpenAI **GPT-6.3 Astra** (12-11) → new watch
  542; Portkey **2.36.0** → watch 537; Ollama **0.40.22 GA** → watch
  539; Anthropic project-tags + batch spans + Compliance project
  deletion → console/telemetry watches. Inward: 513–517 drained;
  Safety Retention openai + `is_byok_only` + ChatAnnotation + Seed-TTS
  Shipped; **v1.5.0 released** (12-12); 12-12 morning PRD unparked
  (dropped Sol cue restored). Eligible 72–76 → filed **zero** each run.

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
