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

## Where daari stands (verified in-tree, 2026-12-11)

**Loop velocity.** Three merges since the 12-10 pm scan: `creator_user_id`
filter on `GET /v1/daari/keys` (515), LiteLLM LTS 1.108.20 compare floor
(516), and Ollama 0.40.19 GA setup floor (517) — the **513–517 band is
now fully drained**. Eligible `auto-dev` backlog is **76** (≥20 cap) —
this run files **zero** new issues so the drain can continue.

**Outward (delta since 2026-12-10 pm).** LiteLLM cut **1.113.2** GA
(Fireworks router spend logs served-model/cost fix), LTS **1.108.30**
(`gpt-transcribe` without `response_format`, Discovery Engine rank +
Lyria pass-through spend, streamed TPM rate-limit accounting,
`meteorjson` replacing `orjson` in `[proxy]`), and **1.114.0-rc.2**
(hold until GA); watch 533 retargeted to LTS **1.108.30** / stable
**1.113.2** / hold **1.114.0-rc.2**. All other gateways flat: Portkey
**2.35.0**; Kong AI Gateway **2.3.3**; Ollama **0.40.21** GA +
**0.40.22** pre-release hold; vLLM **0.35.0**; llama.cpp daily builds
only. Anthropic Messages async tools stays watch 541.

**Inward theme: drain + compare freshness.** FinOps/BYOK/retention bands
still open under the cap; next compare bumps retarget to LTS
**1.108.30** / stable **1.113.2** (533), plus Ollama 0.40.21 GA docs
(539) and vLLM **0.35.0** (540) behind backlog. Portkey 2.35 MCP
auth-URL / Decisions Gemini and OR TEE / STT-rerank discovery /
batch-image `id` stay Watch. Pre-auth spend silence and Carbon cliff
pins remain open from the 12-01 filing band. BYOK triad now
`is_exclusive` **Shipped** with `is_byok_only` / `is_required` still
open; healthcare night fence and the 499 overnight fence still open.

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 541 | Messages async tools: honor `tool_result.status:"running"` (ingress + bridge round-trip), `wait` tool, `capabilities.async_tools` on models discovery | 4 | 2 | Anthropic Messages API 12-09 | Local tiers must not mistake a running tool for an empty completed result | Watch (cap) |
| 540 | Docs/compare: vLLM floor → 0.35.0 GA (Py3.14 images, `/health_generate`, decisions/scoring routes, Responses tool search) | 2 | 1 | vLLM releases | Local runtime honesty for setup/compare docs | Watch (cap) |
| 533 | Compare LTS floor → 1.108.30; stable → 1.113.2; hold 1.114.0-rc.2 | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Watch (cap) |
| 539 | Docs/setup: Ollama floor → 0.40.21 GA; hold 0.40.22-rc0 | 2 | 1 | Ollama releases | Local runtime honesty for doctor/compare | Watch (cap) |
| 534 | Preserve `BatchImageGenerationResponse.id` on batch create + `/results` | 3 | 1 | OpenRouter Batches 12-01 | Overnight image jobs without hosted batch plane | Watch (cap) |
| 535 | Honor `provider.tee` on marketplace / OpenRouter legs | 3 | 2 | OpenRouter ProviderPreferences | Local TEE preference without cloud OR console | Watch (cap) |
| 536 | STT + rerank model-discovery doors (`/audio/transcriptions/models`, `/rerank/models`) | 3 | 2 | OpenRouter 12-01 discovery | Local catalog honesty for ASR/rerank clients | Watch (cap) |
| 537 | Portkey 2.35: Decisions Gemini + MCP auth-URL https/`TRUSTED_CUSTOM_HOSTS` honesty | 3 | 2 | Portkey 2.35.0 | Local MCP SSRF floor + Decisions door parity | Watch (cap) |
| 538 | OR SCIM-group guardrail assignments + capacity policies | 2 | 3 | OpenRouter Guardrails 12-03 | Demand-triggered cloud IdP / capacity plane | Watch (cap) |
| 528 | Skip usage/spend rows for pre-authentication refusals | 4 | 2 | LiteLLM 1.111.1 / 1.108.21 | On-box ledger matches invoice without \$0 auth noise | Filed [#2563](https://github.com/naveenreddyalka/daari/issues/2563) |
| 529 | Preserve `BatchImageGeneration*` on batch create + `/results` | 3 | 2 | OpenRouter Batches 11-30 | Overnight image jobs without hosted batch plane | Filed [#2564](https://github.com/naveenreddyalka/daari/issues/2564) |
| 530 | Compare LTS floor → 1.108.21; note 1.111.1 spend silence | 2 | 1 | LiteLLM release notes | Honest LTS/GA pins for skip-LiteLLM buyers | Filed [#2565](https://github.com/naveenreddyalka/daari/issues/2565) |
| 531 | Hermetic pin Carbon/Argon list rates on/after 2026-12-01 | 3 | 1 | Google AI Studio pricing | Promo cliff agent-verifiable in CI | Filed [#2566](https://github.com/naveenreddyalka/daari/issues/2566) |
| 532 | Fence 11-29→12-01 pre-auth spend / batch-image / LTS / Carbon wave | 2 | 2 | — (hermetic gate) | Catch fallthrough before next drain | Filed [#2567](https://github.com/naveenreddyalka/daari/issues/2567) |
| 523–527 | BYOK `is_required`; Safety Retention google/other; `tool_search_call`; cancelled Responses bill; 11-28→11-29 fence | 2–4 | 1–2 | OR / LiteLLM | Triad + retention + wire-shape | Open [#2552](https://github.com/naveenreddyalka/daari/issues/2552)–[#2556](https://github.com/naveenreddyalka/daari/issues/2556) |
| 518–522 | Safety Retention openai; `is_byok_only`; ChatAnnotation batches; Seed-TTS 3.0; 11-26→11-28 fence | 2–4 | 1–2 | OR / — | Retention + FinOps + hermetic | Open [#2540](https://github.com/naveenreddyalka/daari/issues/2540)–[#2544](https://github.com/naveenreddyalka/daari/issues/2544) |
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

Watch rows (do not file yet — backlog ≥20): **533–541** above; LiteLLM
**1.113.1 GA** remainder (ITPM/OTPM, LDAP sync, Huawei MaaS, Lens
key/team tracing + SDK callback, Presidio tool-call PII mask,
per-key/user/team semantic-cache params) until cap allows compare +
parity picks; **1.114.0-rc.1** hold until GA; control plane / priority
queues / gpt-live WebRTC / Redis-shared cooldowns / Meta Muse / Live Avatar /
FOCUS 1.5 dashboards / Rust forwarding-policy; full OpenRouter alignment
plugin; SCIM org-role mappings; OR capacity / SCIM-group guardrails; TEE
catalog rates until `provider.tee` ships; `SpeechOutputModality.languages`
until speech-model discovery; Ollama **0.40.22-rc1** until GA; vLLM
`/v1/realtime` and `connex`/`sparse_disk` weight-transfer planes until
gateway-shaped; OpenAI org Admin API + Health alerts + image-edit
moderation / subagent token-usage SDK surface + Java SDK 5.0 — console/SDK
plane until gateway-shaped; Anthropic Terraform / Managed Agents on Bedrock / Inference
hooks file checks / policy attestations + eligibility lists (12-07) /
Centralized Management GA + Compliance Connectors API + MIP labels +
Security posture GA + Managed Agents pause + workload authorization
grants + IP-allowlist Admin API + custom-tool permission policies +
Managed Agents async tools + telemetry-destination key limits
(12-08/12-09) — org-resource/console/compliance plane; Astra/Sol
for Law + Rosalind (row 8); Kong
Cedar / Token Vault / semantic-router / A2A / SCIM / Web IQ —
demand-triggered.

Verified this run: Anthropic Messages async tools (watch 541) is a real
in-tree gap — `anthropic_message_to_internal` (gateway/anthropic.py)
converts `tool_result` to role=tool dropping `status`, and the
chat→Messages bridge (router/anthropic_messages.py) rebuilds
`tool_result` without it; nothing declares a `wait` tool and models
discovery has no `async_tools` capability. Verified fine — don't
re-audit: the rest of the 12-09 Anthropic expansion is console plane;
earlier 12-08/12-09 items (Admin API keys, Compliance API reads, MIP
labels, Managed Agents ops) stay console/compliance plane — the
workload-grant OAuth shape is Anthropic-hosted agent identity, not a
gateway door; daari's own `secret://oauth` mint already carries
`extra_token_params`.
Prior: LiteLLM 1.113.0 GA scan —
Scalar/ReDoc swap, Helm KEDA, Terraform MCP OAuth, and UI layout-frame
moves are control-plane; gateway-shaped remainder folds into watch 533
parity notes + Lens/Presidio/semantic-cache watches above; LTS 1.108.28
is Bedrock/Gemini/spend honesty only (compare floor bump). Prior: vLLM
0.35.0 security PRs server-side; `/health_generate` + decisions/scoring
fold into watch 540; 499 compare shipped 11-27; speech
`output_delivery` url mode + batches `/results` JSONL (505/506 Shipped);
`context_management` on /v1/responses rides compact-to-fit (row 500
Shipped); chat-latest pricing note current for the 11-24 Instant
snapshot; OR batch `/cancel` + `move_existing_assignments` +
`langchain`/`celeris` slugs are schema noise.
Prior: Sonnet 4.5 retirement (11-30) N/A —
model never in daari's catalog; Opus 4.8 fast-mode removal fence seeded;
`reasoning.exclude` on /v1/responses; deadline on all L6 modality doors;
`zdr_retention_required` metrics; healthcare catalog rates + PHI/BAA doctor
tip; EFS `retention_authorized` setup honesty; OR image provider
prefs; priority + cached image token billing; omit-`X-Daari-*` dial; Gemini
Neon catalog; TTS
duration billing; Cache-Control no-cache/no-store; data-policy floor; batch
`bill_to=user_profile` refuse; Anthropic linked billing + `code_execution`
refuse; Extractions BYOK; chat/Messages `previous_response_id` refuse; speech
`input_references`; flex capability-gate; Ollama facade tool calls; Grafana
tool-fee panel; tenant-BYOK breaker isolation; batch `/cancel`;
stream_incomplete / `response.incomplete`; GPT-Live-1.1 catalog;
USD-exhausted discovery doors; Messages catalog Anthropic-cred fence;
deferred tool schema; Sol promo end-date (gpt-5.6 → baseline 2026-11-30);
Ultrafast/Astra/Sol catalog; MCP SEP-3415 Events; store:false + chat-leg
system→developer cache; introspect self-scope; background
`completion_window`; no-dup stream fence; web-ui pagination;
zero_retention; alerts; hot-reload; end-user inventory + guardrail
profiles; nested multi-agent usage; global `server.header_policy`
(per-key overlay still open); oauth mint scope/audience/resource
(`extra_token_params` still open).

---

## Path to enterprise-grade — next 5 milestones

1. **Drain FinOps + BYOK bands** — pre-auth spend silence (528); cancelled
   Responses billing (526); Carbon/Argon cliff pin (531); BYOK triad
   remainder (`is_required` / `is_byok_only`; `is_exclusive` Shipped
   12-08); linked billing (incl. batch `user_profile` refuse) already
   Shipped.
2. **Compare freshness (when cap allows)** — LTS 1.108.30 (533) after
   1.108.21 (530); promote stable floor to 1.113.2; hold 1.114.0-rc.2;
   Ollama 0.40.21 GA docs (539); vLLM 0.35.0 GA docs (540).
3. **Retention honesty** — Safety Retention openai (518) + google/other
   (524); data-policy floor (Shipped); zero_retention (Shipped); EFS /
   image ZDR; `provider.tee` (535) when TEE catalog matters.
4. **Frontier / batch wire-shape** — Messages async tools (541, highest
   impact of the watch band); batch image schemas (529) + `id` (534);
   STT/rerank discovery (536); Portkey Decisions Gemini / MCP auth-URL
   (537); `tool_search_call`; ChatAnnotation / Seed-TTS (speech
   `output_delivery` + batches `/results` Shipped).
5. **Hermetic fences + demand row 8** — fence 532 + prior-wave fences
   (505 evening fence Shipped 12-08); OR SCIM/capacity (538) and DCR /
   A2A / Realtime / FIPS / BAA only on buyer pull.

---

## Changelog

- **2026-12-11 (513–517 band fully drained; LiteLLM 1.113.2 / LTS
  1.108.30 / 1.114.0-rc.2 hold; backlog cap)** — Inward: `creator_user_id`
  key filter (515), LiteLLM LTS 1.108.20 compare floor (516), and Ollama
  0.40.19 GA setup floor (517) all Shipped — **513–517 band fully
  drained**. Outward: LiteLLM cut stable **1.113.2** (Fireworks router
  spend logs served-model/cost fix), LTS **1.108.30** (`gpt-transcribe`
  without `response_format`, Discovery Engine rank + Lyria pass-through
  spend, streamed TPM rate-limit accounting, `meteorjson` in `[proxy]`),
  and **1.114.0-rc.2** (hold); watch 533 retargeted. Other gateways flat.
  Eligible backlog 76 → filed **zero**.

- **2026-12-10 pm (508 band fully drained; app groups Shipped; Anthropic
  Messages async tools → watch 541; backlog cap)** — Second same-day
  run; delta-only (05:01→17:04 UTC). Inward: provisional-providers dial
  (511) merged — yesterday's red + DIRTY PR recovered, 508 band fully
  drained — and app groups (514) Shipped. Outward: all gateways flat;
  one new signal — Anthropic's 12-09 release note expanded with **async
  tools on the Messages API** (`tool_result.status:"running"`, `wait`
  tool, `capabilities.async_tools` on Models API); verified in-tree that
  daari drops `status` on ingress and bridge round-trip → new watch 541
  (impact 4). Remaining 12-09 additions are console plane. Eligible
  backlog 79 → filed **zero**.

- **2026-12-10 (LiteLLM 1.113.1 / LTS 1.108.29 / 1.114.0-rc.1 hold;
  backlog cap)** — Outward: LiteLLM cut stable **1.113.1** (Messages
  retry/fallback billing fix, Bedrock cred-expiry, OTel v2 `ddtrace-run`,
  RBAC delegated-agent 403, precompiled bytecode), LTS **1.108.29**
  (`/customer/list` + `/end_user/list` pagination — daari already
  Shipped), **1.114.0-rc.1** (hold until GA), and **1.112.4** patch;
  watch 533 retargeted to 1.108.29 / 1.113.1. All other gateways flat.
  Inward: no new feature merges since 12-09 pm (provisional PR still red
  + DIRTY on `pr_watch`). Eligible backlog 80 → filed **zero**.

- **2026-12-09 pm (508 band drained to provisional; TRUSTED_CUSTOM_HOSTS
  Shipped; Anthropic compliance-plane watches; backlog cap)** — Second
  same-day run; delta-only (00:39→17:04 UTC). Outward: all gateways flat;
  one new signal — Anthropic 12-08/12-09 release notes (Centralized
  Management GA, Compliance Connectors API beta, MIP labels, Security
  posture GA, Managed Agents pause, workload authorization grants beta)
  → console/compliance watch, nothing gateway-shaped. Inward: per-key/
  team `required_headers` (509), OAuth `extra_token_params` (510),
  Codex `compaction_trigger` (512), and `TRUSTED_CUSTOM_HOSTS` (513) all
  Shipped since the morning scan; 508 band open only on the provisional
  dial whose in-flight PR is red + DIRTY (pr_watch stall path). Eligible
  backlog 80 → filed **zero**.

- **2026-12-09 (LiteLLM 1.113.0 GA / LTS 1.108.28; BYOK is_exclusive
  Shipped; backlog cap)** — Outward: LiteLLM stable **1.113.0** GA + LTS
  **1.108.28** (both 12-08 evening after prior scan); 1.114-dev ignore;
  Portkey/Kong/OR/vLLM flat; Ollama hold advances to **0.40.22-rc1**.
  Watch 533 retargeted to 1.108.28 / 1.113.0; 1.113 GA remainder
  (ITPM/OTPM, LDAP, Lens tracing, Presidio tool-call PII,
  per-tenant semantic-cache) stays Watch. Inward: BYOK
  `frontier_is_exclusive` Shipped — 508 band open on headers / OAuth /
  provisional / `compaction_trigger` only. Eligible backlog 85 → filed
  **zero**.

- **2026-12-08 pm (vLLM 0.35.0 GA Release; 505 band fully drained; stale
  499 row corrected; backlog cap)** — Second same-day run; delta-only.
  Outward: vLLM **0.35.0** GitHub Release published (`/health_generate`,
  decisions/scoring Rust routes, Responses client tool search,
  `diarized_json` ASR streaming, Py3.14 images, 24 security PRs) → new
  watch 540; all other gateways flat; OpenAI 12-06 Java SDK 5.0 is SDK
  packaging only. Inward: 505 evening fence Shipped — band fully drained;
  499 compare confirmed shipped 11-27 (stale open marker removed, fence
  only). Eligible backlog 86 → filed **zero**.

- **2026-12-08 (LiteLLM 1.112.3 / LTS 1.108.27; 505 speech/batches
  Shipped; backlog cap)** — Outward: LiteLLM stable 1.112.3 + LTS
  1.108.27; 1.113-rc.2 + 0.40.22-rc0 hold; Portkey/Kong/OR flat; vLLM
  0.34.0 GA (0.35.0 tag, no Release). New watches: OpenAI image-edit
  moderation / subagent token-usage SDK surface; Anthropic policy
  attestations + eligibility lists. Inward: speech `output_delivery` +
  batches `/results` Shipped — 505 band open only on the evening fence.
  Eligible backlog 87 → filed **zero**; watch 533 retargeted to
  1.108.27 / 1.112.3.

- **2026-12-07 → 12-06 (weekend-flat band)** — Outward: no new gateway
  releases either day (1.114.0-dev.2 ignore; 1.113-rc.2 + 0.40.22-rc0
  hold); OR quiet past 12-03. New console/org-plane watches: OpenAI
  Health alerts + org Admin API; Anthropic Terraform beta + Managed
  Agents on Bedrock + Inference-hooks file checks. Sonnet 4.5 retirement
  N/A (never in catalog). Inward Shipped: reasoning.exclude, deadline
  modality doors, EFS honesty, ZDR refusal metrics, healthcare catalog +
  PHI/BAA tip, `configuration_update` + `additional_tools`, chat-latest
  pricing note, `context_management` via compact-to-fit. Eligible
  backlog 89–92 → filed **zero** each run.

- **2026-12-05 → 12-02 (cap-zero band)** — Outward across the band:
  LiteLLM 1.112.0 GA → 1.112.2 / LTS 1.108.22 → 1.108.26 / 1.113-rc hold;
  Ollama 0.40.21 GA (0.40.22-rc0 hold); Portkey 2.35.0 (Decisions Gemini,
  MCP auth-URL checks); OpenRouter 12-01 batch-image `id` + `provider.tee`
  + STT/rerank discovery + SCIM org-role mappings, 12-03 SCIM-group
  guardrails + capacity policies (watches 534–538). Inward Shipped: image
  provider prefs, priority/cached image billing, omit-`X-Daari-*`, Gemini
  Neon, TTS duration, Cache-Control, data-policy floor, batch
  `bill_to=user_profile` refuse, linked billing, Extractions BYOK,
  `previous_response_id` refuse, `input_references`, flex gate, facade
  tools, tool-fee Grafana, tenant-BYOK breaker. Eligible backlog 98–106 →
  filed **zero** each run.

- **2026-12-01 → 11-27** — Condensed filing bands (all rows live in the
  gap table above): pre-auth spend / batch image / LTS 1.108.21 compare /
  Carbon cliff pin / fence (528–532); BYOK is_required + Safety Retention
  google/other + tool_search_call + cancelled Responses billing + fence
  (523–527); Safety Retention openai + is_byok_only + ChatAnnotation +
  Seed-TTS + fence (518–522); TRUSTED_CUSTOM_HOSTS + app groups +
  creator_user_id + LTS 1.108.20 compare + Ollama 0.40.19 docs (513–517).

- **2026-11-26 → 11-14** — Condensed: BYOK exclusivity + headers + OAuth
  (508–512); promo-window + speech/batches (503–507); tenant-BYOK +
  context_management + compare 1.111.0 (499–502); healthcare + Responses
  (494–498); deadline/tool-fee / Opus/EFS/ZDR / Neon / OR data-policy +
  TTS (474–493).

- **2026-11-13 → 10-28** — Condensed: Extractions / refused-leg /
  llama.cpp; CMA + 1.108.x; coding-router / Gemini 4 / Kong through
  Apache 2.0 and this PRD's creation.
