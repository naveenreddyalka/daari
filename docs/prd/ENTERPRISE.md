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

## Where daari stands (verified in-tree, 2026-11-28)

**Loop velocity.** Since the 11-26 scan, main absorbed GPT-6.2 Ultrafast +
Astra/Sol catalog, store:false prompt-cache placement, MCP SEP-3415 Events
relay, `rate_limited_by` / typed overload envelopes, spend/latency alerts,
per-key/team `zero_retention`, finish/stop-reason Prom, web-ui key/team
pagination, and trust/SSRF allowlist + app-group / creator_user_id /
Ollama 0.40.19 GA backlog items. Open bands through 2544 still in flight.

**Outward (delta since 11-26).** LiteLLM still **1.113.0-dev.1** (hold GA;
stable floor **1.111.0**, LTS compare track **1.108.20**). Portkey
**2.34.2** (control-plane resync fix only). OpenRouter **11-25/11-27** wire:
`creator_user_id` on keys, speech enum extensions, Seed-TTS 3.0 day-one,
batch `ChatAnnotation` / citation schemas; BYOK triad docs clarify
`is_byok_only` beside `is_exclusive`. Ollama **0.40.19** GA (Inkling-2
short-history + MLX Engram); **0.40.20-rc0** hold. Kong AI GW / vLLM
otherwise flat vs prior notes.

**Inward theme: retention honesty + BYOK triad after tenancy floors.**
Customer-header / provisional / compaction / exclusive dials already filed.
Next failure mode is OpenAI-scoped Safety Retention under ZDR, provider-wide
shared-capacity block (`is_byok_only`), batch citation round-trips, and
Seed-TTS FinOps. Sol promo → baseline **2026-11-30** (docs honesty sibling
still open).

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 518 | `allow_safety_retention_openai` dial for ZDR marketplace / openai/* legs | 4 | 2 | OpenRouter ZDR guardrails | On-box OpenAI Safety Retention floor | Filed [#2540](https://github.com/naveenreddyalka/daari/issues/2540) |
| 519 | BYOK `is_byok_only` — provider-wide shared-capacity block | 4 | 2 | OpenRouter BYOK triad | Fail closed vs org-pool invoice | Filed [#2541](https://github.com/naveenreddyalka/daari/issues/2541) |
| 520 | Preserve `ChatAnnotation` citation variants on batch create/`/results` | 3 | 2 | OpenRouter 11-27 batches | Local FileStore audit trail | Filed [#2542](https://github.com/naveenreddyalka/daari/issues/2542) |
| 521 | Seed-TTS 3.0 catalog rates + speech capabilities | 3 | 1 | OpenRouter model card | Character-priced TTS in on-box ledger | Filed [#2543](https://github.com/naveenreddyalka/daari/issues/2543) |
| 522 | Fence 11-26→11-28 tenancy / MCP Events / Ultrafast / annotation wave | 2 | 2 | — (hermetic gate) | Catch fallthrough before next drain | Filed [#2544](https://github.com/naveenreddyalka/daari/issues/2544) |
| 513–517 | TRUSTED_CUSTOM_HOSTS; app groups; `creator_user_id` keys filter; LiteLLM LTS 1.108.20; Ollama 0.40.19 GA docs | 3–4 | 1–2 | Portkey / LiteLLM / OR / Ollama | SSRF + CM + compare floors | Open [#2529](https://github.com/naveenreddyalka/daari/issues/2529)–[#2533](https://github.com/naveenreddyalka/daari/issues/2533) |
| 508–512 | BYOK `is_exclusive`; per-key headers; OAuth `extra_token_params`; provisional providers; `compaction_trigger` | 3–4 | 1–2 | OR / LiteLLM / Portkey | Tenancy + IdP + Codex wire | Open [#2510](https://github.com/naveenreddyalka/daari/issues/2510)–[#2514](https://github.com/naveenreddyalka/daari/issues/2514) |
| 505–507 | Speech `output_delivery`; batches `/results`; evening fence | 2–3 | 2 | OpenRouter TTS/Batches | Local FileStore + hermetic pins | Open [#2470](https://github.com/naveenreddyalka/daari/issues/2470)–[#2472](https://github.com/naveenreddyalka/daari/issues/2472) |
| 499–502 | Tenant-BYOK breaker; `context_management`; compare 1.111.0; overnight fence | 2–4 | 1–2 | LiteLLM / OpenRouter | Credential blast radius + wire-shape | Open [#2463](https://github.com/naveenreddyalka/daari/issues/2463)–[#2466](https://github.com/naveenreddyalka/daari/issues/2466) |
| 494–498 | Healthcare catalog; PHI/BAA; `configuration_update`; chat-latest; night fence | 2–4 | 1–2 | OpenAI | Clinical pins + Responses honesty | Open [#2453](https://github.com/naveenreddyalka/daari/issues/2453)–[#2457](https://github.com/naveenreddyalka/daari/issues/2457) |
| 474–493 | Marketplace data-policy; TTS duration; deadlines; Opus/EFS; Neon; fences | 2–4 | 1–2 | OR / LiteLLM / Anthropic | Policy + FinOps | Open bands; many Shipped |
| 62–67 | End-user inventory; guardrail profiles; web-ui pagination; nested usage | 4–5 | 2–3 | OpenRouter / LiteLLM / Portkey | Ledger meters; finish the console | **Shipped** (incl. web-ui pagination) |
| 6 | Hot-reload `config.yaml` | 3 | 2 | LiteLLM config ownership | **Shipped** | Shipped |
| 8 | Full DCR; A2A; Realtime/WS; OpenAI Live; stdio MCP; M365; FIPS; HIPAA BAA | 2–4 | 3–5 | Portkey / Kong / LiteLLM | Demand-triggered | Watch |
| 19–28 | compact_to_fit ownership/doctor/telemetry; MCP grant fail-closed; compare 1.104 | 2–4 | 1–2 | LiteLLM | **Shipped** | Shipped |

Watch rows (do not file yet): **1.112.0-rc.1 / 1.113.0-dev.1** remainder
(control plane, gpt-live-1 WebRTC, priority queues, Lens agent spans,
FIPS 140-3, Redis-shared router cooldowns, Meta Muse / Live Avatar,
**FOCUS 1.5** `ServiceProviderName`, Rust forwarding-policy — hold GA);
OpenRouter `allow_safety_retention_google` / `_other` (fold after OpenAI
dial); BYOK `is_required` companion; Ollama **0.40.20** until GA; Sol
promo → baseline **2026-11-30** (cliff shipped; docs honesty sibling
still open); Astra/Sol for Law + Rosalind (row 8); Kong Cedar / Token
Vault / semantic-router / A2A / SCIM / Web IQ — demand-triggered.

Verified fine this run — don't re-audit: Ultrafast allowlist + Astra/Sol
catalog; MCP SEP-3415 Events relay; store:false prompt-cache placement;
`rate_limited_by` + overload envelopes; spend/latency alerts;
zero_retention dials; finish/stop-reason Prom; web-ui key/team
pagination; Sol/Carbon `effective_to` cliffs; hot-reload; end-user
inventory + guardrail profiles; nested multi-agent usage;
per-key-per-model rpm/tpm/rpd/tpd; global `server.header_policy`
(per-key overlay still open); oauth mint scope/audience/resource
(`extra_token_params` still open).

---

## Path to enterprise-grade — next 5 milestones

1. **Retention + BYOK triad** — `allow_safety_retention_openai` (518);
   `is_byok_only` (519); `is_exclusive` (508); tenant-BYOK breaker (499);
   Extractions BYOK; linked-billing refuses.
2. **Tenancy attribution floors** — per-key/team required headers (509);
   app groups (514); `creator_user_id` keys filter (515); TRUSTED_CUSTOM_HOSTS
   (513); zero_retention (Shipped).
3. **Marketplace / IdP honesty** — provisional-providers (511); OAuth
   `extra_token_params` (510); data-policy floor (474); EFS honesty;
   image ZDR; Safety Retention google/other after 518.
4. **Frontier wire-shape + speech/batches** — `compaction_trigger` (512);
   `context_management` (500); speech `output_delivery` (505); batches
   `/results` (506); ChatAnnotation round-trip (520); Seed-TTS 3.0 (521).
5. **Billing + compare freshness + fences** — TTS duration; healthcare
   catalog; LTS 1.108.20 + hold 1.113-dev; Ollama 0.40.19 GA docs; Sol
   docs honesty sibling; fence 522 + prior waves; then demand-triggered
   row 8.

---

## Changelog

- **2026-11-28 (OpenRouter Safety Retention + BYOK triad + Seed-TTS /
  annotations)** — Outward: LiteLLM still 1.113.0-dev.1 (hold); Portkey
  2.34.2 flat; OpenRouter 11-25/11-27 (`creator_user_id`, Seed-TTS 3.0,
  ChatAnnotation schemas, BYOK `is_byok_only` docs); Ollama 0.40.19 GA.
  Inward: Ultrafast/Astra/Sol, SEP-3415 Events, web-ui pagination,
  zero_retention, alerts Shipped; fold 11-27 filings as 513–517. Filed:
  allow_safety_retention_openai (518); is_byok_only (519); batch
  ChatAnnotation (520); Seed-TTS 3.0 (521); 11-26→11-28 fence (522).

- **2026-11-26 (LiteLLM 1.113-dev.1; Portkey 2.34.1; BYOK exclusivity)** —
  Filed: BYOK is_exclusive (508); per-key required headers (509);
  OAuth extra_token_params (510); provisional-providers dial (511);
  compaction_trigger chat bridge (512).

- **2026-11-25 evening → 11-14** — Condensed: promo-window honesty +
  speech/batches (503–507); tenant-BYOK breaker + context_management +
  compare 1.111.0 (499–502); healthcare + Responses (494–498);
  deadline/tool-fee / Opus/EFS/ZDR / Neon / OR data-policy + TTS
  (474–493); linked billing + Flex + facade + Fable/6.2/Live
  (444–473).

- **2026-11-13 → 10-28** — Condensed: Extractions / refused-leg /
  llama.cpp; CMA + 1.108.x; coding-router / Gemini 4 / Kong through
  Apache 2.0 and this PRD's creation.
