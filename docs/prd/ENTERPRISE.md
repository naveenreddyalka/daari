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

## Where daari stands (verified in-tree, 2026-12-17)

**Loop velocity.** Eligible `auto-dev` backlog is **64** (≥20 cap) —
**zero** filings this run. Keep the CI-pinned Sol promo cue
(`test_sol_promo_end_date`: gpt-5.6 → baseline **2026-11-30**). The
12-16 21:58 UTC Actions sibling died in 52s on a cursor-agent API
socket hang up before scanning — this run covers the full 24h window.

**Outward (delta since the 12-16 pm scan).** **LiteLLM v1.114.0
STABLE** (12-16 19:32, 661 PRs — the 1.114.0-rc hold resolves):
`stream_ttft_timeout` TTFT-bounded fallback (daari: TTFT preference +
stall escalation shipped); spend reconciliation against OpenAI /
Bedrock / Azure / Vertex provider bills; `/v1/messages` served for
chat-mode deployments; **exact response cache per caller** (also
backported to 1.113.6 / 1.112.8 / LTS **1.108.32** — daari tenant
`cache_scope` shipped); `scheduled_pricing` dated cost-map switches
(daari `effective_to` pricing shipped); `use_spend_logs_ledger` and
`latest`-alias governance action items → watch **533** retargets.
**1.115.0-rc.1** hold: Gateway Chat, MCP-published artifacts, per-key
Allowed IPs (daari `ip_access.py` shipped), identity-aware proxy JWT,
control-plane Admin UI. **Kong AI Gateway 2.4.0** (12-17): new
`ai-models-list` plugin (OpenAI + Anthropic shapes, policy-filtered
per caller), guardrail `chunking` + stream withhold/release,
conversation affinity, `intelligent` balancer + `margin` strategy,
OpenAI Decisions API support, `batch_factor` + regional pricing
factors + `output_file_id` repeat-read metering, `ai-mcp-sanitizer`
PII plugin, MCP `tools/list` policy filtering (daari parity verified
below), `ai-budget-status` plugin, legacy `ai-proxy` deprecation →
new watch **545**. **Ollama 0.40.23 GA** (promoted from rc2): local
decision models — Nemotron 3.5 Decision 8B, clef-2 (multimodal,
Apple silicon), d3.1-nano 2.2B with `--ask`/`--choice` → watch 539
retargets + new watch **546** (the GA condition for revisiting
daari's local decisions catalog is met). **Anthropic 12-16 appended
again**: OTel export GA (beta header dropped), Activity Feed URL
redaction, self-serve sign-in apps, Rust SDK beta, cost-by-tag
analytics — console/telemetry plane. **OpenAI 12-15 append**: webhook
Admin API (list event types, create endpoint, test) — console plane.
OR python-sdk **1.3.312→1.3.317** — spec regens (details in watch).
Flat: Portkey **2.36.0**; OR API changelog 12-03 + blog 12-15; MCP
blog 11-24 + spec repo docs-only; vLLM **0.35.0**; semantic-router
**1.4.0**; OptiLLM 0.4.1; GPTCache/RouteLLM dormant.

**Inward.** Compare LTS floor 1.108.21 (**530**) **Shipped** (12-16
23:58) and Carbon/Argon cliff pin (**531**) **Shipped** (12-17) —
both already stale-dated by LiteLLM's same-night LTS 1.108.32 + 533.
Overnight also landed the evidence-based routing research program
(`daari/eval/` pilots + paired-list evals), web-ui `/v1/audio/voices`,
and `daari skills list`. A human-filed regression reports **nine
default-suite failures on macOS main** and the local watchdog filed a
`master_key_refuse` fatal-config report — both labeled
`auto-dev,regression` and already in the backlog for the dev loop.
523–527 open only on the 11-28→11-29 fence. Watch **543** (OR
Decisions v1) and **541** (Messages async tools) stay the top
wire-shape gaps; 542 GPT-6.3 doors, 544 llama.cpp v1.2.0 floor, and
the new 545/546 queue behind the cap.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 546 | Local decisions catalog: route `POST /v1/decisions` to Ollama-GA decision models (Nemotron 3.5 Decision 8B, clef-2, d3.1-nano) instead of hosted-only | 4 | 2 | Ollama 0.40.23 GA 12-17 / Kong 2.4.0 Decisions | Calibrated judgments fully on-device; Kong/OR need a hosted or catalog round-trip | Watch (cap) |
| 545 | Kong 2.4.0 parity cluster: policy-filtered `ai-models-list` (OpenAI + Anthropic shapes), guardrail chunking + stream withhold/release, `batch_factor` + regional pricing + `output_file_id` repeat-read metering, `ai-budget-status`, MCP PII sanitizer | 3 | 2 | Kong AI Gateway 2.4.0 12-17 | daari already policy-filters MCP `tools/list` + buffers guarded streams; models-list filtering and batch/regional billing factors are the real deltas | Watch (cap) |
| 544 | llama.cpp floor → v1.2.0 GA: compare/setup docs off v1.0.0; `llama-server` Anthropic named tools + prompt-cache normalization; `/v1/responses` `incomplete` limit stops + `function_call_arguments.done`; `/v1/systemone` Nemotron 3.5 Decision 8B as a systemone base_url | 3 | 1 | llama.cpp v1.2.0 12-16 | Local engine floor honesty; decisions facade gets a second native engine, no hosted round-trip | Watch (cap) |
| 543 | OR Decisions v1: keyed `questions` map + mixed `extract_*` on `POST /v1/decisions` (keep `/v1/extractions` as the alpha twin) | 4 | 3 | OpenRouter Decisions API v1 12-15 | Local System One can judge+extract without a hosted OR round-trip | Watch (cap) |
| 542 | GPT-6.3 Astra: catalog rates ($8/$40, cached $0.40; >272K $16/$80; fast 2×, no Ultrafast; batch-only discount) + capability doors (Responses audio input, `video_read`, persistent reasoning, `reasoning.persistent` on `/v1/models`) + healthcare configs (6.3-astra / 6.1-terra / 6-luna) + wrong-door honesty | 4 | 2 | OpenAI 12-11 / OR SDK 1.3.304 | Spend caps and routing honesty for the new frontier default; local tiers must not swallow audio/video doors | Watch (cap) |
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | Watch (cap) |
| 533 | Compare LTS floor → 1.108.32; stable → **1.114.0 GA**; hold 1.115.0-rc.1; note per-caller exact cache + `scheduled_pricing` + `stream_ttft_timeout` parity | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Watch (cap) |
| 539 | Docs/setup: Ollama floor → 0.40.23 GA (local decision models, MLX conversation paging) | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | Watch (cap) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | **Shipped** (12-16, with 529) |
| 535 | Honor `provider.tee` on marketplace / OpenRouter legs | 3 | 2 | OpenRouter ProviderPreferences | Local TEE preference without cloud OR console | Watch (cap) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) | 3 | 2 | OpenRouter 12-01 discovery | Local catalog honesty for ASR/rerank clients | Watch (cap) |
| 537 | Portkey 2.36 egress parity: blocked non-HTTP ports + exact `host:port` allowlist entries + MCP OAuth-URL https floor; Decisions Gemini | 3 | 2 | Portkey 2.36.0 | daari already blocks IP-literal egress; allowlist is hostname-only today | Watch (cap) |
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

Watch rows (do not file yet — backlog ≥20): **533–546** above; LiteLLM
**1.114.0 GA** remainder (spend reconciliation vs provider bills,
`/v1/messages` for chat-mode deployments, per-caller exact cache,
`scheduled_pricing`, `stream_ttft_timeout`, `latest`-alias governance;
plus the 1.113.x set: ITPM/OTPM, LDAP sync, Lens key/team tracing,
Presidio tool-call PII mask, per-key/user/team semantic-cache params,
`silent_model`, spend-queue default / `use_spend_logs_ledger`) until
cap allows compare + parity picks; **1.115.0-rc.1** hold until GA
(Gateway Chat, MCP-published artifacts, per-key Allowed IPs,
identity-aware proxy JWT, control-plane Admin UI at `/ui/`);
control plane / priority queues /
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
restabilizes; OR SDK **1.3.317** (1.3.310 `reasoning.persistent` on
models → 542; `inworld`/`subquadratic`/`ornn` enums; Decisions
`evidence[].native_sources`; 1.3.311 `GET /credits`
`grant_credits`/`grant_usage`; 1.3.313 `coding_agent_index` benchmark
field; 1.3.315 SCIM `role` shapes; 1.3.316 batch
`prompt_cache_breakpoint` — console/spec plane); OpenAI
text-watermarking Admin API (12-11) + self-serve fine-tuning API
shutdown (12-15 — compare/docs note when cap allows; local mlx-lm
learning loop unaffected) + Agents API outcome evaluator (12-14 —
Agents plane) + webhook Admin API endpoints (12-15 append) —
org/console plane; Portkey 2.36
Gemini-on-Messages thought signatures (daari's Messages ingress is
model-agnostic — revisit if local Gemini tiers emit signatures) +
Realtime forward-headers (row 8); vLLM `/v1/realtime` and
`connex`/`sparse_disk` weight-transfer planes until gateway-shaped;
`0.36.0rc0` hold; Kong 2.4.0 non-545 planes (Cedar gateway-wide
policy sets, delegated actor chains, Kong Identity principal cache,
Fireworks/Together/Meta providers, KFC conversion default, SigV4 MCP
upstream auth — Konnect/identity plane); OpenAI org Admin API +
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
+ Sign in with Claude beta w/ self-serve apps + OTel export GA (beta
header dropped) + Activity Feed URL redaction + Rust SDK beta +
cost-by-tag analytics (12-16 appends — OAuth identity / telemetry
plane) — org-resource/console/compliance/telemetry plane; Astra/Sol for Law +
Rosalind (row 8); Kong Cedar / Token Vault / semantic-router / A2A /
SCIM / Web IQ — demand-triggered.

Verified this run (12-17): Kong 2.4.0 changelog read in full — daari
already policy-filters MCP `tools/list` per key
(`daari/gateway/mcp.py` `_tools_list_payload` takes
`governance.policy` + per-server tool subsets), buffers guarded
streams, and ships session affinity, `/v1/decisions`, Anthropic
`/v1/models`, budget headers, and pre-frontier PII scrub — 545's real
deltas are policy-filtered model lists and batch/regional billing
factors. LiteLLM 1.114.0 notes read in full — daari parity already
in-tree for per-key IP allowlists (`daari/auth/ip_access.py`),
per-caller cache (tenant `cache_scope`), dated pricing
(`effective_to`), and TTFT-bounded routing (TTFT preference + stall
escalation); reconciliation-vs-provider-bills has no daari
counterpart (console plane until cap allows). Ollama 0.40.23 GA body
read — decision models run via `ollama run --ask/--choice`; daari's
decisions proxy still targets one configured systemone base_url (546).
Anthropic 12-16 block re-read in full (append rule) — grew five more
bullets after the 12-16 pm scan. OR OpenAPI changelog still 12-03;
MCP blog 11-24 + spec repo docs-only; Portkey 2.36.0.
Prior (12-16): llama.cpp v1.2.0 — daari pins the v1.0.0 floor; the
`/v1/systemone` facade takes any OpenAI-compat root so `llama-server`
fits with zero code (544). OpenAI fine-tuning shutdown touches
nothing in-tree (local mlx-lm LoRA, no `fine_tuning` routes). OR
Decisions v1: daari `decisions.py` still takes a `questions` **list**
+ `input` (543); zero `gpt-6.3` / `reasoning.persistent` /
`video_read` in `daari/` (542); Messages async tools (541) still drop
`tool_result.status` on ingress/bridge.
Prior condensed Shipped:
compact-to-fit + MCP grant fail-closed; BYOK triad; speech
`output_delivery` + batches `/results`; `context_management`;
data-policy / ZDR / EFS; healthcare + PHI/BAA; 513–517; Seed-TTS 3.0;
Safety Retention google/other; `tool_search_call`; cancelled-Responses
billing; pre-auth spend silence (528).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + retention** — pre-auth spend silence (528)
   **Shipped** (12-16); Carbon/Argon cliff pin (531) **Shipped**
   (12-17); cancelled Responses billing (526) **Shipped** (12-15);
   BYOK triad **complete**; GPT-6.3 catalog + healthcare honesty
   (542) and Kong-parity batch/regional billing factors (545) when
   cap allows.
2. **Compare freshness (when cap allows)** — 530 **Shipped** (12-16),
   already stale: LTS → 1.108.32, stable → **1.114.0 GA**, hold
   1.115.0-rc.1 (533); Ollama 0.40.23 GA docs (539); vLLM 0.35.0 GA
   docs (540); llama.cpp v1.2.0 floor + systemone engine (544); Kong
   floor → 2.4.0 (545).
3. **Retention honesty** — Safety Retention openai (518) +
   google/other (524) **Shipped**; data-policy floor (Shipped);
   zero_retention (Shipped); EFS / image ZDR; `provider.tee` (535) when
   TEE catalog matters.
4. **Frontier / batch wire-shape + local decisions** — Messages async
   tools (541); OR Decisions v1 unify (543); **local decisions
   catalog on Ollama-GA decision models (546, new)**; batch image
   schemas (529) + `id` (534) **Shipped** (12-16); STT/rerank
   discovery (536); Portkey Decisions Gemini / MCP auth-URL (537);
   GPT-6.3 Responses audio / `video_read` / persistent-reasoning
   doors + `reasoning.persistent` catalog (542).
5. **Hermetic fences + demand row 8** — fence 532 + 523–527 night fence
   + 518–522 night fence + prior-wave fences (505 evening fence
   Shipped 12-08); OR SCIM/capacity (538) and DCR / A2A / Realtime /
   FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-17 (LiteLLM 1.114.0 GA; Kong 2.4.0; Ollama 0.40.23 GA;
  cap-zero)** — Outward: **LiteLLM v1.114.0 stable** (661 PRs —
  `stream_ttft_timeout`, spend reconciliation vs provider bills,
  per-caller exact cache, `scheduled_pricing`) + LTS **1.108.32** +
  1.115.0-rc.1 hold → 533 retargeted; **Kong 2.4.0** (policy-filtered
  `ai-models-list`, guardrail stream withhold + chunking, Decisions
  API, `batch_factor` + regional billing, MCP sanitizer + `tools/list`
  filtering) → new watch **545**; **Ollama 0.40.23 GA** local decision
  models → 539 retargeted + new watch **546**; Anthropic 12-16
  appends (OTel GA, Rust SDK, cost-by-tag); OpenAI webhook Admin API;
  OR SDK →1.3.317. Inward: compare LTS floor (530) + Carbon cliff pin
  (531) **Shipped** overnight; research program + web-ui voices +
  skills CLI landed; macOS nine-failure + watchdog regressions in the
  backlog. 12-16 21:58 Actions sibling died pre-scan (socket hang up)
  → full 24h window. Eligible backlog 64 → filed **zero**.

- **2026-12-16 am + pm (cap-zero band)** — **llama.cpp v1.2.0 GA**
  (Anthropic named tools, `/v1/responses` `incomplete` stops, service
  mode, `/v1/systemone` Nemotron) → watch **544**; OpenRouter
  **Decisions API v1** → watch **543**; OpenAI fine-tuning API
  shutdown (local mlx-lm loop unaffected) + Agents outcome evaluator;
  Anthropic Sign in with Claude; OR SDK 1.3.310–311; Ollama 0.40.23-rc
  hold. Inward: pre-auth spend silence (528) + batch image
  preservation (529 + 534) **Shipped**. Eligible 67–68 → filed
  **zero** both runs.

- **2026-12-15 pm → 12-11 (cap-zero band)** — LiteLLM 1.113.2→1.113.5
  / LTS 1.108.30→31 / 1.114.0-rc hold (533 retargeted each run);
  OpenAI **GPT-6.3 Astra** (12-11) → watch 542 + healthcare append +
  text-watermarking; Portkey **2.36.0** → watch 537; Ollama
  **0.40.22 GA** → watch 539; Anthropic Plugins GA + project-tags +
  batch spans → console watches; OR `auto-pareto-router` flap + `3d`
  `api_type`. Inward: 513–517 drained; BYOK triad complete; Safety
  Retention openai/google/other + `tool_search_call` +
  cancelled-Responses + `is_byok_only` + ChatAnnotation + Seed-TTS
  Shipped; **v1.5.0 released** (12-12); one `test_speech` flake
  filing; three parked PRDs unparked. Eligible 69–76 → filed **zero**
  each run.

- **2026-12-10 pm → 12-02 (cap-zero band)** — 508 band drained;
  Messages async tools → watch 541; LiteLLM 1.112.x→1.113.1; vLLM
  **0.35.0** → watch 540; OpenRouter 12-01 TEE/STT/rerank + 12-03
  SCIM/capacity (watches 534–538); speech/batches/retention/FinOps
  wave Shipped. Eligible 79–106 → filed **zero** each run.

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
