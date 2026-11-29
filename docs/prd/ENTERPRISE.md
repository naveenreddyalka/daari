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

## Where daari stands (verified in-tree, 2026-11-29)

**Loop velocity.** Same-day main absorbed Sol promo end-date honesty, deferred
tool schema (`defer_loading` + tool_search), introspect self-scope, GPT-6.2
chat-leg system→developer cache, background `completion_window` discounts,
and the no-duplicate stream fence. Prior day: Ultrafast/Astra/Sol, MCP
SEP-3415 Events, store:false prompt-cache, web-ui pagination, zero_retention,
alerts. Open bands through 2544 still in flight; 11-27/11-28 PRD PRs remain
DIRTY against main.

**Outward (delta since 11-28).** LiteLLM **1.113.0-dev.2** (2026-11-28):
cancelled native Responses streams bill provider usage; cancelled background
Responses cleanup; MCP catalog / UI / FIPS rust-auth work — **hold GA**;
stable floor **1.111.0**, LTS compare track **1.108.20**. Portkey still
**2.34.2**. OpenRouter **11-29** wire: `OutputItemToolSearchCall` /
`tool_search_call` on Responses + batches and as an
`AlignmentResponsesRejected` union variant (pairs with deferred tools just
shipped). BYOK triad still incomplete locally (`is_required` watched).
Ollama **0.40.19** GA; **0.40.20-rc0** hold. Kong AI GW 2.3.x / vLLM flat
for agent-workable deltas.

**Inward theme: finish BYOK triad + retention siblings + Responses honesty.**
OpenAI Safety Retention and `is_byok_only` already filed. Next failure modes:
model-scoped shared-capacity block (`is_required`), google/other Safety
Retention dials, `tool_search_call` output-item wire-shape after deferred
tools, and cancelled Responses spend that still under-bills vs LiteLLM LTS.
Sol promo → baseline **2026-11-30** (cliff + docs honesty **Shipped**).

---

## Scored gap table

| # | Gap | Impact | Effort | Who does it best today | Why daari wins local-first | Action |
|---|-----|:--:|:--:|------------------------|----------------------------|--------|
| 523 | BYOK `is_required` — shared-capacity block for models this credential covers | 4 | 2 | OpenRouter BYOK triad | Completes local triad; model-scoped fail-closed | Filed [#2552](https://github.com/naveenreddyalka/daari/issues/2552) |
| 524 | `allow_safety_retention_google` + `_other` dials (ZDR named-provider siblings) | 3 | 2 | OpenRouter ZDR guardrails | Same floor for google/* and open-weight legs | Filed [#2553](https://github.com/naveenreddyalka/daari/issues/2553) |
| 525 | Emit/preserve `tool_search_call` Responses output items (OR 11-29) | 3 | 2 | OpenRouter Responses | Deferred tools shipped; wire-shape incomplete | Filed [#2554](https://github.com/naveenreddyalka/daari/issues/2554) |
| 526 | Bill client-cancelled native Responses streams with provider usage | 4 | 2 | LiteLLM 1.108.20 / 1.113-dev.2 | On-box ledger matches invoice mid-abort | Filed [#2555](https://github.com/naveenreddyalka/daari/issues/2555) |
| 527 | Fence 11-28→11-29 BYOK triad / retention siblings / tool_search / cancel-bill wave | 2 | 2 | — (hermetic gate) | Catch fallthrough before next drain | Filed [#2556](https://github.com/naveenreddyalka/daari/issues/2556) |
| 518–522 | Safety Retention openai; `is_byok_only`; ChatAnnotation batches; Seed-TTS 3.0; 11-26→11-28 fence | 2–4 | 1–2 | OR / — | Retention + FinOps + hermetic | Open [#2540](https://github.com/naveenreddyalka/daari/issues/2540)–[#2544](https://github.com/naveenreddyalka/daari/issues/2544) |
| 513–517 | TRUSTED_CUSTOM_HOSTS; app groups; `creator_user_id`; LTS 1.108.20; Ollama 0.40.19 GA | 2–4 | 1–2 | Portkey / LiteLLM / OR / Ollama | SSRF + CM + compare floors | Open [#2529](https://github.com/naveenreddyalka/daari/issues/2529)–[#2533](https://github.com/naveenreddyalka/daari/issues/2533) |
| 508–512 | BYOK `is_exclusive`; per-key headers; OAuth `extra_token_params`; provisional; `compaction_trigger` | 3–4 | 1–2 | OR / LiteLLM / Portkey | Tenancy + IdP + Codex wire | Open [#2510](https://github.com/naveenreddyalka/daari/issues/2510)–[#2514](https://github.com/naveenreddyalka/daari/issues/2514) |
| 505–507 | Speech `output_delivery`; batches `/results`; evening fence | 2–3 | 2 | OpenRouter TTS/Batches | Local FileStore + hermetic pins | Open [#2470](https://github.com/naveenreddyalka/daari/issues/2470)–[#2472](https://github.com/naveenreddyalka/daari/issues/2472) |
| 499–502 | Tenant-BYOK breaker; `context_management`; compare 1.111.0; overnight fence | 2–4 | 1–2 | LiteLLM / OpenRouter | Credential blast radius + wire-shape | Open [#2463](https://github.com/naveenreddyalka/daari/issues/2463)–[#2466](https://github.com/naveenreddyalka/daari/issues/2466) |
| 494–498 | Healthcare; PHI/BAA; `configuration_update`; chat-latest; night fence | 2–4 | 1–2 | OpenAI | Clinical pins + Responses honesty | Open [#2453](https://github.com/naveenreddyalka/daari/issues/2453)–[#2457](https://github.com/naveenreddyalka/daari/issues/2457) |
| 474–493 | Data-policy; TTS duration; deadlines; Opus/EFS; Neon; fences | 2–4 | 1–2 | OR / LiteLLM / Anthropic | Policy + FinOps | Open bands; many Shipped |
| 62–67 | Inventory; guardrail profiles; web-ui pagination; nested usage | 4–5 | 2–3 | OR / LiteLLM / Portkey | Ledger meters; console | **Shipped** |
| 6 | Hot-reload `config.yaml` | 3 | 2 | LiteLLM config ownership | **Shipped** | Shipped |
| 8 | Full DCR; A2A; Realtime/WS; OpenAI Live; stdio MCP; M365; FIPS; HIPAA BAA | 2–4 | 3–5 | Portkey / Kong / LiteLLM | Demand-triggered | Watch |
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

Watch rows (do not file yet): **1.112 / 1.113-dev.2** remainder (control
plane, gpt-live-1 WebRTC, priority queues, Lens agent spans, FIPS 140-3,
Redis-shared cooldowns, Meta Muse / Live Avatar, **FOCUS 1.5**
`ServiceProviderName`, Rust forwarding-policy — hold GA); full OpenRouter
alignment plugin (enforce/audit) beyond `tool_search_call` wire-shape;
Ollama **0.40.20** until GA; Astra/Sol for Law + Rosalind (row 8); Kong
Cedar / Token Vault / semantic-router / A2A / SCIM / Web IQ —
demand-triggered.

Verified fine this run — don't re-audit: deferred tool schema ship; Sol
promo end-date docs; Ultrafast/Astra/Sol catalog; MCP SEP-3415 Events;
store:false + chat-leg system→developer cache; introspect self-scope;
background `completion_window`; no-dup stream fence; web-ui pagination;
zero_retention; alerts; Sol/Carbon `effective_to` cliffs; hot-reload;
end-user inventory + guardrail profiles; nested multi-agent usage;
global `server.header_policy` (per-key overlay still open); oauth mint
scope/audience/resource (`extra_token_params` still open).

---

## Path to enterprise-grade — next 5 milestones

1. **BYOK triad complete** — `is_required` (523); `is_byok_only` (519);
   `is_exclusive` (508); tenant-BYOK breaker (499); Extractions BYOK;
   linked-billing refuses.
2. **Retention honesty** — Safety Retention openai (518) + google/other
   (524); data-policy floor (474); zero_retention (Shipped); EFS / image ZDR.
3. **Tenancy attribution floors** — per-key/team required headers (509);
   app groups (514); `creator_user_id` (515); TRUSTED_CUSTOM_HOSTS (513).
4. **Frontier wire-shape** — `tool_search_call` output items (525);
   cancelled Responses billing (526); `compaction_trigger` (512);
   `context_management` (500); speech/batches / ChatAnnotation / Seed-TTS.
5. **Compare freshness + fences** — LTS 1.108.20; hold 1.113-dev.2; Ollama
   0.40.19 GA docs; fence 527 + prior waves; then demand-triggered row 8.

---

## Changelog

- **2026-11-29 (LiteLLM 1.113-dev.2; OR tool_search_call; BYOK triad finish)** —
  Outward: LiteLLM 1.113.0-dev.2 (cancelled Responses usage — hold GA);
  OpenRouter 11-29 `OutputItemToolSearchCall` / alignment rejected variant;
  Portkey/Ollama/Kong otherwise flat vs 11-28. Inward: deferred tools + Sol
  promo end-date + introspect/cache/completion_window/stream fence Shipped.
  Filed: BYOK is_required (523); Safety Retention google/other (524);
  tool_search_call output items (525); cancelled Responses billing (526);
  11-28→11-29 fence (527).

- **2026-11-28 (OpenRouter Safety Retention + BYOK triad + Seed-TTS /
  annotations)** — Filed: allow_safety_retention_openai (518); is_byok_only
  (519); batch ChatAnnotation (520); Seed-TTS 3.0 (521); 11-26→11-28 fence
  (522).

- **2026-11-27 (LTS 1.108.20; Ollama 0.40.19; frontier SSRF)** — Filed:
  TRUSTED_CUSTOM_HOSTS (513); app groups (514); creator_user_id (515);
  LTS 1.108.20 compare (516); Ollama 0.40.19 GA docs (517).

- **2026-11-26 (LiteLLM 1.113-dev.1; Portkey 2.34.1; BYOK exclusivity)** —
  Filed: is_exclusive (508); per-key headers (509); OAuth
  extra_token_params (510); provisional-providers (511); compaction_trigger
  (512).

- **2026-11-25 evening → 11-14** — Condensed: promo-window + speech/batches
  (503–507); tenant-BYOK breaker + context_management + compare 1.111.0
  (499–502); healthcare + Responses (494–498); deadline/tool-fee /
  Opus/EFS/ZDR / Neon / OR data-policy + TTS (474–493); linked billing +
  Flex + facade + Fable/6.2/Live (444–473).

- **2026-11-13 → 10-28** — Condensed: Extractions / refused-leg /
  llama.cpp; CMA + 1.108.x; coding-router / Gemini 4 / Kong through
  Apache 2.0 and this PRD's creation.
