# Routing tiers

**Outcome:** Understand the ordered pipeline that turns a request into a response (and a tier label).

## Pipeline

```mermaid
flowchart TD
  req[Client request] --> auth[Auth]
  auth --> adapt[Gateway adapter]
  adapt --> bound[Boundaries optional]
  bound --> guard[Guardrails optional]
  guard --> L0[L0 exact cache]
  L0 --> L1[L1 semantic cache]
  L1 --> CCS[CCS command context]
  CCS --> L2[L2 rules / L2-dev]
  L2 --> Lt[Lt tools + PolicyEngine]
  Lt --> L3[L3 small local]
  L3 --> L4[L4 medium local]
  L4 --> L5[L5 large local]
  L5 --> pool[Org pool optional]
  pool --> L6[L6 frontier]
```

| Tier | Role | Marginal cost |
|------|------|---------------|
| **L0** | Exact cache (identical prompt) | $0 |
| **L1** | Semantic cache (similar meaning) | $0 |
| **CCS** | Reuse command/tool output across turns | $0 |
| **L2** | Deterministic rules / transforms | $0 |
| **Lt** | Shell/IDE tools (policy gated) | $0 compute |
| **L3–L5** | Local models (Ollama or MLX) | Electricity |
| **L6** | Frontier APIs (OpenAI, Anthropic, …) | Paid |

**$0 tiers** = L0, L1, L2, Lt (no frontier invoice).

Concurrent identical L0 cold misses coalesce in-process (singleflight): one
upstream fill, waiters share the body, cache writes once. Stream and
non-stream share the same in-flight map (#499 / #506). An upstream error
clears the in-flight slot so the next attempt can retry.

Ask-path L1 cold misses with the same normalized embed key likewise share
one nearest lookup and one upstream fill (#517). Agent turns do not use
this Ask-path coalescing; they keep exact-L0 singleflight.

## Escalation

Local models escalate on low confidence, latency budget miss, or capability gaps (tools/vision/audio/json). Image blocks on user **or tool-result** messages require `vision` (#397); `input_audio` parts require `audio` (#2037). When no local tier declares the modality, a frontier model that does may take the hop; otherwise the gateway refuses (422). Hops log `modality_escalation`. LFM3 matrix: text `lfm3` / vision `lfm3-vl` / speech `lfm3-audio` / omni `lfm3-omni` (see [ollama.md](../guides/backends/ollama.md)). Caps:

- Config: `routing.max_tier_for_chat`, `routing.no_frontier` (via project profile)
- Headers: `X-Daari-Tier-Cap`, `X-Daari-No-Frontier`, `X-Daari-Tier-Override`
- Body: OpenRouter `cost_tier` / `plugins: [{id: "auto-router", cost_tier}]`
  (`low`→L3, `medium`→L4, `high`→L5, `xhigh`/`max`→L6). Header wins.

Agent flows skip ordinary L1 and Lt/L2. Exact L0 can serve identical history
and tools. The non-streaming router can also check a semantic agent prefix
with an exact hash of trailing tool results. A changed result invalidates
that match. This reuses an answer, not a plan.

On the ordinary local ladder, confidence is a length/refusal check, not a
probability of correctness. See [the current gate and proposed alternatives](../../research/paper.md).

## Request-fact signals + overrides

Every routed chat turn attaches a bounded `daari_meta.signals` dict (also
written to the request log as a `signals` event). Facts are cheap derivations
of data the router already has — no model calls:

| Key | Values |
|-----|--------|
| `has_images` | bool — any message carries `images` |
| `has_tools` | bool — request tools or tool-call history |
| `tool_count` | int — len of inbound `tools` |
| `approx_context_tokens` | `lt_1k` / `1k_4k` / `4k_16k` / `gte_16k` |
| `client_agent` | `cursor` / `claude-code` / `codex` / `other` / `none` |
| `category` | prompt profile category |
| `complexity` | `trivial` / `standard` / `complex` |
| `phase` | tool-history phase when phase routing is on, else null |
| `tags` | sorted unique strings from `X-Daari-Tags` (comma-separated) union `metadata.tags` (list or comma string); when `routing.baggage_to_tags` is on, also W3C `baggage` keys as `baggage:<key>` (#2078 / #2153); case-sensitive |

Opt-in `routing.signal_overrides` (empty by default) matches on those facts
with equality / bucket match (first match wins) and applies an existing lever:
`category`, `max_tier` (like `X-Daari-Tier-Cap`), `tier_pin` (like
`X-Daari-Tier-Override`), or `reasoning_effort` (`minimal` / `low` /
`medium` / `high`). The effort lever applies **only when the client omitted**
`reasoning_effort`; an explicit client value always wins. It is applied before
tier selection so `reasoning_effort_escalation` and `param_compat` see the
overridden value (#2162). Each rule must have a non-empty `match` using only
known signal keys, match values of `str | bool | int | None`
(`approx_context_tokens` must be one of the four bucket strings), and at least
one lever set — otherwise load / `daari config validate` fails naming the rule
`id`. For `tags` / `tag`, the match value is a string or list of strings and
the rule fires when the request tag set **intersects** the configured list
(empty tags on the request never match). Virtual keys and teams may bind the
same rule shape via `signal_overrides` on the key/team record (CLI
`--signal-override` JSON; validated at write time). Precedence is **key → team
→ global**; first match wins across the merged list. Unauthenticated /
admin-less traffic still sees only the global list. Matches are traced
(`signal_override` step with `scope`), logged, counted on `/v1/daari/stats`
(`signal_override`), and exported as
`daari_signal_override_total{rule="...",scope="key|team|global"}`. Global
rules are editable via GET/PATCH `/v1/daari/config` ownership (full list
replacement) or set in `config.yaml`.

```yaml
routing:
  signal_overrides:
    - id: images-to-doc
      match: { has_images: true }
      category: doc_qa
      max_tier: L4
    - id: cursor-cap
      match: { client_agent: cursor }
      max_tier: L4
    - id: eval-cap
      match: { tags: [eval, canary] }
      max_tier: L3
    - id: trivial-cheap
      match: { complexity: trivial }
      reasoning_effort: minimal
```

## Shadow evals for tier decisions

"Would a bigger model have answered differently?" is measurable without
changing what users see. With `routing.shadow_sample_rate > 0`, that fraction
of responses served by a local tier (L3–L5, not cache hits, not tool flows) is
replayed in a background task at a comparison tier and the two answers are
compared with the same embedder/cosine path the L1 shadow check uses. The
served response is never delayed or altered; the replay is executor-only, so it
writes nothing to the caches, adds no usage-ledger row, and is not a
learned-routing outcome.

- `routing.shadow_compare_tier` — empty (default) means the highest configured
  local tier, so measuring routing quality costs $0. `L6` replays against the
  frontier and is honoured only while `routing.shadow_daily_usd > 0`; the
  in-memory daily estimate stops replays at the cap.
- A replay against the same model as the one that served (e.g. a single-model
  install) is skipped — there is nothing to compare.

Results land per category in the feedback store next to the cache false-hit
rate: `daari learn stats` prints a "Tier divergence" table (samples, agree%,
diverge%, comparison tier), `daari report` / `GET /v1/daari/report` carry
`tier_divergence`, `GET /v1/daari/learn/stats` carries `tier_shadow`, and
Prometheus exports `daari_tier_shadow_samples_total{agreed="true|false"}`.
Default off; tests set the rate explicitly so the suite stays deterministic.

## Shadow routing rules

`routing.shadow_rules` copies a session-bucketed sample of a source model's
traffic onto a local tier or an exact local model so you can evaluate a
cutover before changing what clients see. Each rule has:

- `source` — fnmatch pattern against the requested or served model id
- `target` — `L3`–`L5`, `L6`, or an exact local model id
- `sample_percent` — 0–100; a given session id is always or never copied

Example:

```yaml
routing:
  shadow_rules:
    - id: cutover-gpt
      source: "gpt-*"
      target: L5
      sample_percent: 10
  shadow_daily_usd: 0
```

Shadow copies never change the client response and never write a usage-ledger
row for the caller's key. An `L6` target is honoured only while
`routing.shadow_daily_usd > 0`, and the same in-memory daily cap as tier
shadow stops further copies. Per-rule agree/disagree counters appear in
`daari stats` (`shadow_rules`); traces add a `shadow_rule` step on copied
requests. Empty list (default) leaves only `shadow_sample_rate` in effect.

## Session affinity

`routing.session_affinity` (default off) keeps an agent loop on the model that
planned the task. A continuation — tool results after an assistant tool-call,
or the same user-turn prefix — replays that tier. A new human turn re-routes.
Pins are scoped by conversation prefix under the session/user key, so a
subagent that shares the parent's `X-Daari-Session` (or lands on the `user:`
fallback) cannot replay or clobber the parent's tier; a prefix mismatch on a
tool-result turn logs `session_pin_prefix_mismatch` and fresh-routes.

Session identity is `X-Daari-Session` or the OpenAI `user` field when present,
otherwise a hash of the user/system prefix. Pins expire after
`routing.session_affinity_ttl_seconds` (default 30 minutes). When
`cache.backend: redis`, session pins, profile pins (category/complexity for
tool continuations), and the session cost-avoided rollup are stored in Redis
with that TTL so a multi-replica fleet shares them; Redis errors fail open
to in-process memory and log `session_affinity.degraded`. Confidence
failure, context-length failover, an open circuit, a down model,
`X-Daari-Tier-Cap`, and a pin whose tier has only `:cloud` hosts while the
request is fenced (`no_frontier`, a tier cap, or `region_pin`) beat the pin.

## Mid-stream fallback continuation

`routing.stream_fallback_continue` (default off) changes what happens when a
streaming local (or L6) hop dies **after** at least one content token reached
the client. Off keeps today's in-band `stream_incomplete` signal on the last
hop. On, daari flushes the partial, trips the dead slot's breaker, rewrites the
transcript with the assistant partial plus a short continue instruction, and
keeps the same SSE response id while streaming the next tier/slot (local first,
frontier last). Midstream continue is **text-only**: if any `tool_calls` delta
was already delivered, daari fails closed with `stream_incomplete` and does not
start a continuation hop (LiteLLM #51683 / #2303). `no_frontier` /
`X-Daari-No-Frontier` still block L6; an exhausted chain ends with
`stream_incomplete`. Continuations increment
`daari_stream_fallback_continue_total` and log `stream_fallback_continue`.
That override logs `session_pin_override` with reason `cloud_fenced` and the
next reply re-pins the tier that actually served. Hits log `session_pin`; overrides log
`session_pin_override`.

## Harness-aware profiling

`routing.harness_aware_profile` (default on) keeps Claude Code / Cursor /
Codex catalogs from flipping `complexity`. System messages and recognized
harness blocks are ignored for category and complexity:

- `<system-reminder>…</system-reminder>` (Claude Code)
- `<environment_context>…</environment_context>`
- `<recommended_plugins>…</recommended_plugins>`
- `<user_instructions>…</user_instructions>`
- `<environments_instructions>…</environments_instructions>`
- `# agents.md instructions for …</instructions>` (Codex repository envelope)

`prompt_tokens_est` still counts the full request so context-window
escalation (#385) sees real size. A no-op when those markers are absent. Off
restores the old sum-every-message heuristic. Trace/event: `harness_profile`
with `stripped_chars`.

Agent User-Agents (`cursor` / `claude-code` / `codex`) also get the
[classify user turn](#classify-user-turn) UA shortcut so tool-result
continuations reuse the stripped profile without re-scoring harness noise.

## Classify user turn

`routing.classify_user_turn` (default off) skips re-running
`build_prompt_profile` on tool-result continuations (assistant tool-call +
`role=tool` / `tool_result` suffix, no new user text). The prior user-turn
category/complexity are reused; `prompt_tokens_est` still reflects the full
message list. Phase routing and stall escalation still inspect tool history.
A new user message re-profiles. Trace/event: `classify_user_turn` with
`reused: true` and `source: config`.

When the global flag is off, `routing.classify_user_turn_agents` (default on)
still enables the same reuse for agent User-Agents matching `cursor`,
`claude-code`, `claude code`, or `codex` (also via sniffed `client_id`).
Event `source` is then `ua`. Set `classify_user_turn_agents: false` to disable
the shortcut. Explicit `classify_user_turn: true` applies to every client.

## Stall escalation

`routing.stall_escalation.enabled` (default off) looks only at the request's
tool history. Three identical calls (same name and normalized arguments) in
the last six tool calls, or three consecutive error tool results, bump the
chosen tier by one. `X-Daari-Tier-Cap` and `routing.max_tier_for_chat` still
win. The event is `stall_escalation` with the pattern and repeat count.

## Phase routing

`routing.phase_routing.enabled` (default off) classifies the last
`routing.phase_routing.window` (default 6) tool-call names as `explore`
(read/search/list/fetch/grep), `implement` (edit/write/apply/replace/patch),
or `verify` (test/run/build/lint). Unknown or empty history leaves the
heuristic pick alone. Each phase maps to a relative delta or absolute tier
(`explore: -1`, `implement: 0`, `verify: 0` by default; floor L3).

Composition: heuristic → phase → tier cap → latency budget → TTFT preference
(when `routing.ttft_aware`) → capability filter → stall → context-window
escalation → cap again. Stall beats a phase downgrade. Session affinity pins
the *phase-adjusted* served tier on continuations (no re-classify); a
context-window bump is not pinned. Non-agent requests (no tools, no tool
history) are unchanged. Trace step and event: `phase_route` (phase, signals,
delta, from, to).

## Decision-model complexity classifier

`routing.decision_classifier.enabled` (default off) calls Ollama
`/v1/systemone` (model `routing.decision_classifier.model`, default
`nimble`) with a difficulty choice before the heuristic local tier pick.
`choice`/`score` answers map onto L3–L5; on timeout or Ollama failure the
request continues with today's heuristics and logs
`decision_classifier_degraded`. Ask turns only unless
`routing.decision_classifier.agent_turns` is true. Trace step
`decision_classifier` and `daari_meta.decision` record model, answer,
complexity, and chosen tier. Prometheus exposes
`daari_decision_classifier_total{outcome}`
(`success` / `heuristic_fallback` / `error` / `skipped`) and
`daari_decision_classifier_latency_ms` (see
[metrics-prometheus.md](../guides/observability/metrics-prometheus.md)).

## Compact-to-fit before L6

`routing.compact_to_fit.enabled` (default off) trims oldest unprotected
chat turns before frontier escalate. System messages, tool-call payloads,
and multimodal turns that carry `images` / `audio` are never dropped;
`estimate_tokens` adds a per-image floor (85) and a per-audio heuristic
(floor 50, plus base64 length / 100) so vision/audio turns are not treated
as empty when `content` is blank. If the remainder still exceeds the cap,
history stays oversized (fail closed). When a trim actually changes the
message count, `daari_meta.compact_to_fit` records `messages_before` /
`messages_after` plus `tokens_before` / `tokens_after`, `/v1/daari/stats`
increments `compact_to_fit_applied`, and `compact_to_fit_tokens_dropped`
adds `tokens_before - tokens_after`. Unchanged or fail-closed history
omits the meta object and does not increment the counters.

## TTFT-aware local preference

Dry-run the initial local pick without calling Ollama or frontier:
`POST /v1/daari/route/preview` (body `messages` or `prompt`) or
`daari route preview "sample prompt"`. The response is
`{tier, reasons, policy, chain}` where `reasons` has `heuristic`, `phase`,
`latency_budget`, and `ttft_preference` (a later field is set only when that
step changed the pick). `policy` is the resolved timeout/retry for the
chosen local tier; `chain` lists every local tier and frontier slot with
its effective `timeout_s`, `retry_attempts`, and `retry_backoff_s`.

`routing.ttft_aware` (default off) uses recent stream `daari_ttft_ms` samples
to prefer a **faster** local tier (never escalate) when that tier has at least
`routing.ttft_min_samples` (default 20) and a lower
`routing.ttft_percentile` (default 0.95) than the heuristic pick. Trace/event:
`ttft_preference`. Non-stream traffic does not record TTFT, so the bias stays
quiet until streams have warmed the histograms.

## Context-window escalation

`routing.context_window_escalation` (default on) compares
`prompt_tokens_est` to `routing.context_windows` (defaults L3=8192, L4=32768,
L5=131072) times `context_window_escalation_buffer` (0.95). A proven overflow
picks the cheapest higher local tier with a known window that fits. Unknown
windows are left alone. `X-Daari-Tier-Cap` still wins. Trace/event:
`context_window_escalation`. Post-error `context_length_failover` stays as
the safety net. The same table is advertised as `context_length` on local
tier cards from `GET /v1/models` (#400); unknown windows are omitted.
Frontier/L6 cards are never overwritten from this table. Capability
`long_context` is no longer inferred from a 24k-char threshold (#401) —
this escalation path is the single length hop.

## Named virtual models

`routing.virtual_models` (default `{}`) maps a stable client-facing name to an
ordered list of candidate model ids. When `request.model` matches a name, the
router tries each candidate and stops on the first success:

```yaml
routing:
  virtual_models:
    chat-default:
      - L3                 # local tier (or models.l3 / models.l4 / models.l5 id)
      - L5
      - openai/gpt-4o-mini # L6 / provider-style frontier id
  # ordered (default) = config list order; performance = EWMA latency/error (#2052);
  # cost = blended $/1M from pricing table, 3:1 input:output (#2164)
  virtual_model_selection: ordered
  # Opt-in: within-SLO EWMA candidates rank before over-SLO in performance/cost (#2086)
  virtual_model_latency_slo_ms:
    chat-default: 800
```

`routing.virtual_model_selection` defaults to `ordered` (shipped behavior). Set
`performance` to prefer the healthiest candidate by an in-process EWMA of
realized latency and error rate (config position is the tiebreak). Set `cost`
to order by blended $/1M from the in-tree pricing table (3 parts input + 1
part output); local tiers and unpriced ids sort as 0 and keep config order
among themselves, so local-first falls out of the arithmetic. Optional
`routing.virtual_model_latency_slo_ms` maps a virtual-model name to a latency
SLO in ms; in `performance` or `cost` mode, candidates whose EWMA latency is
within the SLO (or that have no samples yet) rank before over-SLO ones, then
the mode's usual sort applies inside each bucket. `ordered` mode ignores the
map. Breaker-open candidates are skipped using the existing circuit state.
Failover on typed `BackendUnavailable` is unchanged and still increments
`daari_virtual_model_failover_total`. Selection decisions emit
`daari_virtual_model_selection_total{mode=...}` and a `virtual_model_selection`
gateway event; `GET /v1/daari/stats` exposes `virtual_model_performance` (per
candidate EWMA, with `slo_demoted: true` when SLO bucketing demoted a
candidate). Stats are process-local in v1 (no fleet/Redis share yet).

Before any L6 candidate the router still honors `no_frontier`, allowlists,
budgets, and PII scrub. `daari_meta.virtual_model` and
`daari_meta.virtual_candidate` record the name and the id that served. An empty
map leaves today's routing unchanged. Doctor warns on empty lists or
unknown-looking ids. Editable live via GET/PATCH `/v1/daari/config` ownership
(full map replacement; empty names/lists 400; unknown-looking candidates stay
soft warnings) (#2051).

## Per-entry retry and timeout

`upstream.retry` and `upstream.local_timeout_seconds` /
`upstream.frontier_timeout_seconds` remain the defaults. A single global
budget is wrong for a chain that mixes slow local models with hosted APIs,
so each hop can override:

```yaml
models:
  l3: llama3.2:3b
  l4: llama3.1:8b
  timeout_s:
    L3: 45
    L5: 180          # L4 keeps upstream.local_timeout_seconds

frontier:
  enabled: true
  providers:
    - id: openai
      timeout_s: 30
      retry_attempts: 2
      retry_backoff_s: 0.5
    - id: anthropic
      timeout_s: 60
      retry_attempts: 0   # one attempt, then fail over
```

Retries live inside the hop. Exhausting a provider's attempts advances the
failover chain; that hop's timeout does not shrink the next slot's budget.
Unset fields inherit today's globals, so existing configs are unchanged.

## Knobs

See [Config overview](../guides/configuration/overview.md) and [Config reference](../reference/config.md).

## Next

→ [Caching and trust](caching-and-trust.md) · [Headers](../reference/headers.md)
