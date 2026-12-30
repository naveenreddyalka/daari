# Budgets and frontier (L6)

**Outcome:** Cap spend and configure ordered L6 providers.

## Budgets

```yaml
frontier:
  enabled: true
  daily_budget_usd: 5
  monthly_budget_usd: 50
  soft_budget_ratio: 0.8

budgets:
  reserve_in_flight: false   # opt-in: pre-charge estimated cost at admission
  default_output_tokens: 4096
```

Soft warnings then hard stop. The same `frontier.soft_budget_ratio` (default
`0.8`) drives USD soft bands: when spend/limit crosses the soft line but not
the hard cap, responses still succeed and add `x-daari-budget-warning: soft`
plus `daari_meta.warning=budget_warning` (OpenAI chat, Anthropic Messages, and
Responses when `X-Daari-Meta` is set). Prometheus increments
`daari_soft_warnings_total{kind="budget"}` on those 2xx responses; hard `402`
bumps `daari_rejects_total{kind="budget"}` only. See
[Response headers](../../reference/headers.md#budget-headers) and
[metrics](../observability/metrics-prometheus.md).

### In-flight reservation (opt-in)

By default, virtual-key USD windows compare the cap against *settled* spend
only — a parallel burst near the ceiling can overshoot before any response
lands. Set `budgets.reserve_in_flight: true` to pre-charge an estimated cost at
admission (prompt tokens at the model input rate; `max_tokens` /
`max_completion_tokens` / `max_output_tokens`, or
`budgets.default_output_tokens` when unset, at the output rate; unpriced models
use `usage.frontier_price_per_1k_tokens`). Settled + reserved over the cap
returns the same `budget_exceeded` `402` shape. The hold releases when the
response completes, errors, or a stream aborts. Local tiers (L1–L5 header or
configured local model ids) reserve `$0` so zero-cost traffic is not
throttled. Denials increment `daari_budget_reservation_denied_total` and
`daari_rejects_total{kind="budget_reservation"}`. With the flag on but no
key/team USD windows, reservation is a no-op — `daari doctor` tips
`budget_reserve_in_flight`.

## Per-key budgets

A virtual key can carry its own caps, charged only against that key's own spend:

```bash
daari keys team-create eng --daily-budget 5
daari keys create ci-bot --daily-budget 2 --monthly-budget 20 --team eng --window 7d=10
daari keys create weekly-bot --window week=10
daari keys create contractor --window lifetime=50
```

Each window is checked independently. A key can carry several
`{duration, max_usd}` windows at once (`day`/`24h`/`daily`, `week`/`weekly`/`rpw`/`1w`
for ISO calendar weeks, `month`/`30d`/`monthly`, `7d`, `lifetime`/`total`, …);
team caps apply to every key on that team and the tighter of key vs team wins.
The org `frontier.*` caps above remain an outer ceiling. A key over budget gets
`402` naming the window that tripped and when it resets:

```json
{
  "error": {
    "type": "budget_exceeded",
    "message": "Virtual key daily frontier budget ($2.0000) exceeded — $2.4310 spent. Resets at 2026-08-28T00:00:00+00:00.",
    "client_id": "ci-bot",
    "window": "daily",
    "budget_usd": 2.0,
    "spend_usd": 2.431,

    "reset_at": "2026-08-28T00:00:00+00:00",
    "scope": "key"
  }
}
```

### Lifetime caps

`lifetime` (aliases: `total`, `all`) sums all-time frontier spend for the key
(or team) from the usage ledger — no calendar reset, no rollover. The `402`
payload names `window: "lifetime"` and omits a reset time. Same shape works for
`--window-requests lifetime=1000`. Per-end-user lifetime caps use key metadata
`user_lifetime_usd_cap` (charged via the user ledger, `scope: "user"`).

### Temporary budget boosts

When a team hits its monthly cap mid-incident, grant a bounded, auto-expiring
increase. Expiry is evaluated at enforcement time — no cron:

```bash
daari keys budget-boost <key_id> --usd 25 --until 2026-09-23T00:00:00Z
daari keys team-budget-boost eng --usd 100 --until 2026-09-23T12:00:00Z
daari keys show <key_id>   # lists active boosts
```

Grant and expiry emit audit actions `budget.boost.grant` /
`budget.boost.expire`. Active boosts add to the effective USD (and optional
request) limit on every matching window for that scope.

### Per-end-user caps on a shared key

When many humans share one virtual key (a team agent), pass the OpenAI `user`
field — or Anthropic `metadata.user_id` on `/v1/messages` — so spend is
attributed per person. Optional `--user-daily-cap` denies only the user who
crossed the frontier USD day cap (`scope: "user"`, 402); `--user-rpd` is the
matching request-count fence (429, `X-RateLimit-Scope: user`). Others on the
same key keep working. Requests without a named end user are attributed to
`unknown` and are never user-capped.

```bash
daari keys create shared-agent --user-daily-cap 2 --user-rpd 200
daari usage --by-user
# or: daari report --by-user
```

`GET /v1/daari/report` includes a `users` array (`client_id`, `user_id`, counts).

### Window rollover (opt-in)

By default unused headroom disappears at reset. Set `rollover: true` on a
window so leftover USD carries into the next period's **effective** limit:

```json
{ "duration": "month", "max_usd": 100, "rollover": true, "rollover_cap_multiple": 2.0 }
```

CLI: `daari keys create bot --window month=100:rollover`.

At each period boundary, unused headroom (`prev_effective − spent`, floor 0)
becomes carry. Effective limit is `min(base + carry, base × rollover_cap_multiple)`
(default cap **2×** the base) so idle keys cannot accumulate forever. Carry is
persisted on the usage ledger (`budget_window_state`) so SQLite and Postgres
replicas agree. Headers, `402` bodies, and budget alert webhooks all report the
**effective** limit and remaining.

Clients do not have to wait for the `402`. Every successful response to a
budgeted key carries `x-daari-budget-remaining` / `-limit` / `-window` /
`-reset` / `-scope` for the window it will hit first (least USD left across
key and team), and the `402` repeats them with remaining `0` plus
`Retry-After`. In the soft band, successful responses also carry
`x-daari-budget-warning: soft` (omitted on hard `402`). See
[Response headers](../../reference/headers.md#budget-headers).

### Operator alerts

A webhook fires when a request *pushes* a key, team, or `model_max_budget`
window across a threshold (default 80% and 100%) — USD **or** request-count
quotas. Empty URL disables. The POST is a background task: a down hook is
logged (`budget.alert_failed`) and never delays or fails the chat response.

```yaml
alerts:
  budget_webhook_url: https://hooks.example/daari-budget   # Slack / ntfy / PagerDuty
  budget_webhook_secret: secret://env-file/~/.daari/secrets.env#BUDGET_WEBHOOK  # optional
  budget_thresholds: [0.8, 1.0]
  member_budget_thresholds: []   # optional; e.g. [0.8, 1.0]
```

`member_budget_thresholds` is empty by default, so key and team alerts are
unchanged. When a team key sets `user_daily_usd_cap` and this list is
non-empty, a named `user` crossing one of those ratios of the daily cap
POSTs the same webhook with `scope: "member"`, `team_id`, `user_id`,
`window`, `spent`, and `limit`. That crossing fires once per member, window,
and threshold (Redis `SET NX EX` when configured; a Redis error still
delivers and logs `budget.alert_dedupe_degraded`). Signing uses the same
`X-Daari-Signature` secret.

Performance spikes (frontier USD, request count, p95 latency, 5xx rate)
compare the last 24 hours to the prior 7 days. The monitor is on by default;
`performance_enabled: false` is the kill switch. Drops are not alerts. A
kind fires once per UTC day, so a quiet recovery does not re-POST. An empty
webhook URL still lists open spikes on `daari report` / `GET /v1/daari/report`
(`performance_alerts`) and does not call the network. Signing reuses
`X-Daari-Signature`.

```yaml
alerts:
  performance_enabled: true
  performance_webhook_url: https://hooks.example/daari-spikes
  performance_webhook_secret: secret://env-file/~/.daari/secrets.env#PERF_WEBHOOK
  performance_spend_ratio: 2.0
  performance_traffic_ratio: 2.0
  performance_latency_ratio: 1.5
  performance_error_rate_ratio: 2.0
  performance_min_baseline_requests: 20
```

Payload (never includes key material):

```json
{
  "scope": "key",
  "id": "a1b2c3d4",
  "name": "ci-bot",
  "window": "daily",
  "limit_usd": 5.0,
  "spent_usd": 4.12,
  "remaining_usd": 0.88,
  "threshold": 0.8,
  "reset_epoch": 1756944000,
  "reset_at": "2026-08-28T00:00:00+00:00"
}
```

`reset_at` matches the ISO timestamp on the `402` body (same clock as
`reset_epoch`). Model-pattern crossings use `scope: "model"` with
`model_pattern` (and `id` equal to that pattern) so they do not collapse onto
the key id; dedupe is once per scope, pattern, window, and threshold until
reset.

Request-quota crossings use the same envelope with `quota: "requests"` and
`limit_requests` / `spent_requests` / `remaining_requests` instead of the
USD fields.

When `budget_webhook_secret` is set (plaintext or a `secret://` ref), every
POST carries `X-Daari-Timestamp` (unix seconds) and `X-Daari-Signature`
(HMAC-SHA256 hex of `timestamp + "." + body` over the exact request bytes).
Unset keeps the previous unsigned POST (no new headers). Reject timestamps
older than ~5 minutes to block replays.

Rotate without a hard cutover via `daari alerts rotate-secret budget --secret NEW`
(or `key-expiry` / `responses` / `batches`). That moves the current secret to
`budget_webhook_secret_previous` (and stamps
`budget_webhook_secret_rotated_at`). Signing always uses the new current;
during grace the header lists both digests comma-separated
(`current,previous`) so receivers can verify against either secret. Clear
`*_webhook_secret_previous` after all receivers accept the new secret —
`daari doctor` tips when a previous secret has been in place for ~7 days.

```python
import hashlib, hmac, time

TOLERANCE = 300  # seconds

def verify(body: bytes, signature: str, secret: str, timestamp: str,
           previous: str = "") -> bool:
    if abs(time.time() - int(timestamp)) > TOLERANCE:
        return False
    secrets = [s for s in (secret, previous) if s]
    digests = [p.strip().lower().removeprefix("v1=") for p in signature.split(",") if p.strip()]
    for sec in secrets:
        expected = hmac.new(
            sec.encode(), f"{timestamp}.".encode() + body, hashlib.sha256
        ).hexdigest()
        if any(hmac.compare_digest(expected, d) for d in digests):
            return True
    return False
```

Each `(scope, id, window, threshold, reset_epoch)` fires at most once until
that window resets. With `cache.backend: redis` (the same Redis as L0/L1 and
rate limits), the fleet claims that tuple with `SET NX EX` before delivery;
the TTL runs until the window reset so keys expire on their own. Without
Redis, dedupe stays in-memory on the process that handled the request — two
replicas can notify twice. A Redis error still delivers the alert and logs
`budget.alert_dedupe_degraded` (never drop a page because the claim store
is down). Each fire writes a `budget.alert` audit row and increments
`daari_budget_alerts_total{scope,threshold}`.

### Key expiry alerts

Budget pages catch spend cliffs; key-expiry alerts catch credential rotation
before a 90-day key goes dark. The same `alerts` block opts in a proactive
plane (doctor + Prometheus + webhook) that does **not** wait for a 401
`key_expired` at request time:

```yaml
alerts:
  key_expiry_webhook_url: https://hooks.example/daari-key-expiry   # empty disables
  key_expiry_webhook_secret: secret://env-file/~/.daari/secrets.env#KEY_EXPIRY_WEBHOOK  # optional
  key_expiry_warn_days: 14   # doctor / gauge / webhook window (env: DAARI_ALERTS__KEY_EXPIRY_WARN_DAYS)
```

- `daari doctor` warns on keys entering the warn window and counts
  expired-but-not-revoked (`key_expiry` check). When a webhook URL is set
  without a signing secret, doctor tips `key_expiry_webhook_secret`.
- Scrape-time gauge `daari_virtual_keys{status}` exposes `active`,
  `expired`, `expiring_soon`, and `revoked` (stock Grafana: **Virtual keys
  by status**). See [Prometheus metrics](../observability/metrics-prometheus.md).
- When `key_expiry_webhook_url` is set, each scrape that sees a key enter
  `expiring_soon` POSTs once (Redis `SET NX` dedupe when available; fail-open
  on Redis errors). Down hooks log `key_expiry.alert_failed` and never delay
  the scrape.

Payload (never includes key material or the secret prefix):

```json
{
  "event": "key_expiry",
  "status": "expiring_soon",
  "key_id": "a1b2c3d4",
  "name": "ci-bot",
  "expires_at": "2026-10-24T12:00:00+00:00",
  "warn_days": 14
}
```

`key_expiry_webhook_secret` reuses the budget signing headers:
`X-Daari-Timestamp` + `X-Daari-Signature` (HMAC-SHA256 of
`timestamp + "." + body`). Verify with the same helper as budget webhooks
above (including `key_expiry_webhook_secret_previous` during rotation).
Unset keeps an unsigned POST. Rotate with
`daari alerts rotate-secret key-expiry --secret NEW`.

Existing keys that only have `daily_budget_usd` / `monthly_budget_usd` are
migrated to `day` / `month` windows on first open; behavior is unchanged.

Only frontier (L6) usage counts **toward USD budgets**. Local tiers and cache
hits are free and never consume a USD budget. Spend is priced per model from
`pricing.models`, so a key's remaining allowance reflects the models it
actually used.

### Request-count quotas

USD caps cannot meter shared local GPU capacity: local tiers cost `$0.00`, so a
key can monopolize the fleet without touching a budget window. RPM only bounds
bursts. Request-count quotas close that gap.

```bash
daari keys create gpu-bot --window-requests 1d=5000 --window 1d=5
daari keys team-create eng --window-requests 1d=20000
```

YAML / SSO `budget_windows` entries accept the same shape:

```yaml
budget_windows:
  - duration: day
    max_usd: 5
    max_requests: 5000
```

Semantics match USD windows: multiple durations are checked independently,
team caps apply to every key on the team, and the tighter of key vs team wins
**per dimension** (USD and requests merge independently). Counting is
ledger-backed (`requests − cache_hits` on `client_usage`), so quotas hold
across replicas when `observability.backend=postgres`. **Local-tier requests
count; L0/L1 cache hits do not** — a cache hit costs nothing to serve.

Exceeding a request quota returns the same `402` `budget_exceeded` shape with
`quota: "requests"`, `budget_requests` / `spend_requests`, plus
`x-daari-quota-requests-remaining` / `-limit` (and `Retry-After`). Successful
responses for a quota-bound key carry the remaining/limit headers so clients
can back off before the hard stop. `daari keys list` prints live
`req used/cap` next to USD usage for each window (appends ` soft` when the
window is in the soft band). `daari report` / `GET /v1/daari/report` include
a `request_quotas` array with the same used/cap/remaining/soft fields.

Soft band (same `frontier.soft_budget_ratio`, default `0.8`): when used/cap
crosses the soft line but not the hard cap, responses still succeed and add
`x-daari-quota-requests-warning: soft` plus `daari_meta.warning =
"request_quota_warning"` on OpenAI chat, Anthropic Messages, and Responses
(when `X-Daari-Meta` is set). Operator webhooks from
`alerts.budget_webhook_url` also fire on request-quota threshold crossings
with `quota: "requests"` and `limit_requests` / `spent_requests` /
`remaining_requests` (USD payloads unchanged).

## Pricing

Spend is computed per model and per direction from `pricing.models`, in USD per
1M tokens:

```yaml
pricing:
  models:
    gpt-4o:
      input_per_1m: 2.50
      output_per_1m: 10.00
      cached_input_per_1m: 1.25
    my-self-hosted-model:
      input_per_1m: 0.0
      output_per_1m: 0.0
    # Bill an OpenRouter / Azure / local alias like a shipped catalog id
    # without copying the whole rate row (#2005). Explicit fields still override.
    openrouter/gpt-4o:
      alias_of: gpt-4o
    azure-gpt-4o-mini:
      pricing_provider: gpt-4o-mini
      output_per_1m: 0.80   # keep input from the catalog; override output
```

Names match on longest prefix, so a `gpt-4o` entry also prices
`gpt-4o-2024-08-06`. A vendor prefix resolves the same way:
`anthropic.claude-fable-5-1` and `models/gemini-3.8-flash` use the shipped
id. Optional `alias_of` / `pricing_provider` (synonyms; `alias_of` wins when
both are set) inherits rates from another shipped or configured key with the
same longest-key match — set in `config.yaml` (not live-editable via the
config editor ownership subset). Anything unmatched falls back to the flat
`usage.frontier_price_per_1k_tokens`, which ignores direction and will misprice a
model whose output rate differs sharply from its input rate. `daari doctor` warns
about models being billed at that fallback and about aliases pointing at
unknown keys, so add an entry when you adopt a new model or your budgets will
drift from your real invoice. Ollama ids that end with `:cloud`
(`clef:cloud`, `clef-flash:cloud`) are metered the same way even when a local
tier serves them: a `pricing.models` entry sets the ledger cost, and a missing
entry warns from `daari doctor` and `daari_meta.warning` instead of recording
$0. Other L3–L5 models stay $0.

### Shipped list prices (captured 2026-09-07)

The default table still includes the 2024 entries (`gpt-4o`, `gpt-4o-mini`,
`claude-3-5-sonnet`, `claude-3-5-haiku`, `claude-3-opus`) at their previous
rates. Current flagship and workhorse models, USD per 1M tokens:

| Model | Input | Cached input | 1h cache write | Output | Source |
|-------|------:|-------------:|---------------:|-------:|--------|
| `claude-fable-5-1` | 10.00 | 0.25 | 20.00 | 50.00 | [Fable 5.1](https://platform.claude.com/docs/en/models/fable-5-1/overview) |
| `claude-opus-5` | 5.00 | 0.50 | 10.00 | 25.00 | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| `claude-opus-5-5` | 4.00 | 0.20 | 8.00 | 20.00 | LiteLLM 1.104 / Anthropic Opus 5.5; cache read halved 2026-10-07; non-default temperature/top_p/top_k stripped |
| `claude-opus-5-6` | 4.00 | 0.20 | 8.00 | 20.00 | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) (2026-12-21); default 30-day retention, ZDR-eligible orgs not hard-blocked; thinking always on, forced `tool_choice` becomes `auto`; non-default temperature/top_p/top_k stripped |
| `claude-sonnet-5` | 2.00 | 0.20 | 4.00 | 10.00 | Anthropic pricing |
| `claude-sonnet-5-5` | 2.00 | 0.10 | 4.00 | 10.00 | [Sonnet 5.5](https://www.anthropic.com/claude-sonnet-5-5); cache read halved 2026-10-07; non-default temperature/top_p/top_k stripped |
| `claude-sonnet-5-6` | 2.00 | 0.10 | 4.00 | 10.00 | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) (2026-12-21); thinking always on, default effort `medium`, forced `tool_choice` becomes `auto`; non-default temperature/top_p/top_k stripped |
| `claude-haiku-4-5` | 1.00 | 0.10 | 2.00 | 5.00 | Anthropic pricing |
| `claude-haiku-5-5` | 0.10 | 0.01 | 0.20 | 0.50 | [Haiku 5.5](https://www.anthropic.com/claude-haiku-5-5) (2026-10-07); 5m write $0.125 (≥100K $0.625); 1h write $0.20 (≥100K $1.00); adaptive thinking maps `budget_tokens` → effort |
| `gpt-6-astra` | 10.00 | 1.00 | — | 50.00 | OpenAI; ≥272K input → $20 / $2 / $75 |
| `gpt-6.1-sol` | 2.00 | 0.10 | 2.50 | 10.00 | OpenAI (2026-09-29); 5× cheaper than Astra; no published above-272K surcharge |
| `gpt-6.3-astra` | 8.00 | 0.40 | 10.00 | 40.00 | OpenAI (2026-12-11); 30m/12h writes $10/$20; ≥272K → $16 / $0.80 / $60 (writes $20/$40); Fast 2×; no Ultrafast/Flex |
| `gpt-6.2-astra` | 8.00 | 0.40 | 10.00 | 40.00 | OpenAI (2026-11-17); 30m/12h writes $10/$20; ≥272K → $16 / $0.80 / $60 (writes $20/$40) |
| `gpt-6.2-sol` | 2.00 | 0.10 | 2.50 | 10.00 | OpenAI (2026-11-17); 30m/12h writes $2.50/$5; ≥272K → $4 / $0.20 / $15 (writes $5/$10) |
| `gpt-6.2-astra-healthcare` | 8.00 | 0.40 | 10.00 | 40.00 | Healthcare config (promo ≥2026-12-31); same Standard short/long as Astra; Fast 2×; no Flex/Batch; ≥272K → $16 / $0.80 / $60 |
| `gpt-6.2-sol-healthcare` | 2.00 | 0.10 | 2.50 | 10.00 | Healthcare config (promo ≥2026-12-31); same Standard short/long as Sol; Fast 2×; no Flex/Batch; ≥272K → $4 / $0.20 / $15 |
| `gpt-6-astra-healthcare` | 10.00 | 1.00 | — | 50.00 | Healthcare config (promo ≥2026-12-31); published cache-write column is `-` (do not invent); ≥272K → $20 / $2 / $75; Fast 2×; no Flex/Batch |
| `gpt-6.1-sol-healthcare` | 2.00 | 0.10 | — | 10.00 | Healthcare config (promo ≥2026-12-31); published cache-write column is `-`; ≥272K → $4 / $0.20 / $15; Fast 2×; no Flex/Batch |
| `gpt-6.3-astra-healthcare` | 8.00 | 0.40 | 10.00 | 40.00 | Healthcare config (2026-12-11); same Standard short/long as GPT-6.3 Astra; Fast 2×; no Flex/Batch/Ultrafast |
| `gpt-6.1-terra-healthcare` | 1.00 | 0.05 | 1.25 | 5.00 | Healthcare config (2026-12-11); same Standard short/long as Terra; Fast 2×; no Flex/Batch |
| `gpt-6-luna-healthcare` | 0.10 | 0.01 | 0.125 | 0.50 | Healthcare config (2026-12-11); same Standard rates as Luna chat; Fast 2×; no Flex/Batch |

Healthcare model ids do **not** authorize PHI. Access requires an applicable
[Business Associate Agreement (BAA)](https://help.openai.com/en/articles/7665088-getting-a-business-associate-agreement-for-the-openai-api)
and HIPAA-eligible account/tool setup
([OpenAI Help Center](https://help.openai.com/en/articles/20001656-healthcare-model-configurations-in-the-openai-api)).
The dedicated medical search index applies only when web search (`web_search`)
is enabled on Responses. `daari doctor` tips when a frontier pin or VK
allowlist selects a healthcare id.
| `gpt-6.1-terra` | 1.00 | 0.05 | 1.25 | 5.00 | OpenAI (2026-10-26); ≥272K input → $2 / $7.50; tools via Responses; `reasoning.effort=none` allowed |
| `chat-latest` | 5.00 | 0.50 | — | 30.00 | Rolling ChatGPT Instant alias (updated 2026-11-24); rates unchanged; underlying snapshot moves — prefer `gpt-6.2-astra` / `gpt-6.2-sol` for production pins |
| `gpt-6-luna` | 0.10 | 0.01 | — | 0.50 | Chat/Responses. `POST /v1/decisions` is input-only: $0.10 in, $0.01 cached, $0 out |
| `gpt-5.6` / `gpt-5.6-sol` | 4.00 | 0.40 | — | 20.00 | OpenAI promo until 2026-11-30 ([Sol](https://developers.openai.com/api/docs/models/gpt-5.6-sol)); baseline $5 / $0.50 / $30 on/after (`effective_to`) |
| `gpt-5.6-terra` | 2.00 | 0.20 | — | 12.00 | OpenAI API pricing (historical pin; prefer `gpt-6.1-terra`) |
| `gpt-5.6-luna` | 0.20 | 0.02 | — | 1.20 | OpenAI API pricing |
| `gemini-3.8-flash` | 0.75 | 0.075 | — | 3.75 | [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) intro rate through 2026-12-31 |
| `gemini-4-carbon` | 4.00 | 0.20 | — | 20.00 | [Gemini 4](https://aistudio.google.com/docs/pricing) list from 2026-12-01; intro $2 / $0.10 / $10 through 2026-11-30 (`effective_to`) |
| `gemini-4-argon` | 4.00 | 0.20 | — | 20.00 | Same list rates as Carbon; intro window closed 2026-12-01 |
| `gemini-4-hydrogen` | 1.50 | 0.075 | — | 7.50 | Flat across 1M context. Flex/Batch 0.5×; Priority 1.8× (not the shared 2×). Thinking level `xhigh` |
| `gemini-4-neon` | 3.00 | 0.15 | — | 15.00 | Flat across 1M context. Flex/Batch/Priority via shared multipliers. Thinking levels include `xhigh` (default `high`) |
| `grok-4.7` | 2.00 | 0.50 | — | 6.00 | xAI / LiteLLM 1.105 RC lab bar (2026-10-04); OpenRouter ~$1.6/$4.8 |

`gpt-5.6` is the Sol alias. Longer keys win, so `gpt-5.6-luna` is not priced
as Sol. Gemini 3.8 Flash's published standard rate becomes $1.50 / $7.50 on
2027-01-01; the shipped default is the intro rate in effect now. Override
`pricing.models` when that date passes or when a provider changes a quote.

### OpenAI Live duration rates

`gpt-live-1.1` and `gpt-live-1` ship **per-minute** duration rates in
`pricing.models`: **$0.05/min active** and **$0.02/min standby** (WebRTC idle
with speech-wake), via `usd_per_minute` / `usd_per_minute_standby` and
`billing_unit: per_minute`. `/v1/models` cards mark Live modality (audio
in/out) with `live_route: false` — a full `/v1/live` WebSocket/WebRTC proxy
remains an enterprise watch (PRD row 8), not a shipped route. Backend
model/tool token usage still bills separately from duration. Local TTS/ASR
paths stay $0.

### Seed-TTS 3.0 (OpenRouter)

`bytedance-seed/seed-tts-3-0` (alias `seed-tts-3-0`) ships **per-character**
rates from OpenRouter's 2026-11-25 listing: **$20 / 1M input characters**,
with `han_character_weight: 2` so each Han ideograph counts as two billable
characters on the speech ledger. `/v1/models` advertises streaming TTS,
`mp3` / `pcm` / `wav` response formats, and voice count for modality
filters. Point `tts.base_url` at an OpenRouter-compatible speech endpoint
to bill frontier Seed-TTS legs; local Phonon / `lfm3-audio` stays $0.

### Context-threshold pricing

Optional fields on a `pricing.models` entry switch the **entire** request to a
higher rate once prompt tokens reach a threshold (OpenAI's long-context
surcharge pattern):

```yaml
pricing:
  models:
    gpt-6-astra:
      input_per_1m: 10.0
      output_per_1m: 50.0
      cached_input_per_1m: 1.0
      input_threshold_tokens: 272000
      above_input_per_1m: 20.0   # 2×
      above_output_per_1m: 75.0  # 1.5×
```

Below the threshold, rates are unchanged. At or above it, input/output (and a
proportionally scaled cached-input rate) use the `above_*` values. Cost
headers, the usage ledger, and budget enforcement all go through the same
`cost_usd` path, so a 402 can fire before a 2× request is dispatched.

### Service-tier pricing

OpenAI / Anthropic / OpenRouter `service_tier` is forwarded on L6 hops and
multiplies `cost_usd`: `flex` is 0.5×, `priority` / `fast` are 2× (OpenAI
renamed Priority to Fast mode; both names bill the same), `ultrafast` is 6×
list for `gpt-6.1-sol` / `gpt-6-astra` / `gpt-6.2-astra` / `gpt-6.2-sol`
(GPT-6.2 Ultrafast is **3×** Standard through 2027-02-28 PT, then 6×; hermetic
clock via `models.speed_lifecycle_as_of`). Astra-class Ultrafast
(`gpt-6-astra`, `gpt-6.2-astra`) is US/global only — an `region_pin: eu` key
clears the tier with `daari_meta.warning=ultrafast_eu_unsupported`; unsupported
models get `ultrafast_unsupported_model`), `standard` / `default` / `auto` /
missing is 1×. Gemini 4 Hydrogen `priority` is 1.8× (Google's published factor); every
other model stays at 2×. Hydrogen Batch/Flex use the shared `flex` 0.5×
multiplier. Models in the GPT-6.2, GPT-Live, and gpt-image-2.6 families, and
any other id launched after 2026-11-17, are not flex-capable unless the
catalog sets `supports_flex: true`. `service_tier: flex` on those models
degrades to `standard` with `daari_meta.dropped_params` including
`service_tier` and `daari_meta.warning=flex_unsupported_use_background`.
The 0.5× flex factor applies only when the model is flex-capable and, when
the upstream response includes `service_tier`, that confirmed value is flex.
GPT-6.2 background work still uses Responses `background: true` plus
`completion_window` (below).
Unknown values log `service_tier_ignored` and bill as standard.
When OpenAI rejects a requested tier under org/project service-tier
restrictions (400 with `error.param=service_tier`), L6 retries once without
the tier, stamps `service_tier_degraded`, and bills from the response's
`service_tier` field.

### Background Responses completion_window

When `POST /v1/responses` sets `background: true` with `completion_window`
`2h` or `8h`, the ledger multiplies Standard rates by **0.70×** (−30%) or
**0.60×** (−40%) respectively (OpenAI 2026-11-17 public beta). The window is
written on the spend row and is groupable via `daari report --group-by
completion_window`. Unknown windows log `completion_window_ignored` and bill
1.0×. Non-background requests ignore `completion_window` for billing.

### Batch discount

Frontier (L6) chat items executed through `/v1/batches` on OpenAI, Anthropic,
or OpenRouter bill at **0.5×** the per-model catalog rate. Batch is an
exclusive pricing mode: `service_tier`, Anthropic fast speed, and background
`completion_window` multipliers are not stacked on it, while the regional
processing uplift still applies. A provider-reported `usage.cost` on a batch
item is scaled by the same factor. Other providers and local tiers (L0–L5)
are unchanged.

The discounted amount feeds budget headers, budget webhooks, and the
Prometheus cost counters. Spend rows record the multiplier in `batch_factor`
(`0` when no batch discount applied) and are groupable by that column.

Virtual keys and teams may also set `allowed_service_tiers` (intersected,
most restrictive) so expensive tiers cannot be requested without governance;
see [virtual keys](../features/virtual-keys.md#service-tier-allowlists).

OpenAI regional processing (data residency) adds a further **1.10×** uplift on
models released on or after 2026-03-05 when a key/team `region_pin` is `us`,
`eu`, `au`, `in`, `jp`, `ca`, `sg`, `kr`, `gb`, or `ae`; unset pin bills the
standard (or Fast/Ultrafast) rate with no residency premium (`daari doctor`
pricing notes). CA/SG/KR/GB (like AU/IN/JP) are storage-only honesty —
processing may leave the region; AE offers regional processing for a listed
chat/Responses/embeddings subset. FedRAMP routing is not invented here.

### Anthropic cache_control TTL write rates

Anthropic prompt-cache markers on system/tool blocks (`cache_control.ttl`
`5m` or `1h`) are preserved on the L6 Messages payload. Default auto-hint
remains `{type: ephemeral}` (5-minute). When the request asks for `ttl: 1h`,
`cost_usd(..., cache_write_tokens=…, cache_ttl="1h")` bills writes at
`cache_write_1h_per_1m` (2× base input on the shipped Claude table). Missing
TTL or `5m` keeps today's rate (write tokens at `input_per_1m`).

Set `frontier.auto_caching: true` to inject Anthropic's top-level
`cache_control: {type: ephemeral}` on Claude-bound L6 hops (Messages,
OpenAI→Anthropic chat completions, and Responses bridged to Claude) without
hand-marking every system block. A request that already sends top-level
`cache_control` keeps that value; block-level breakpoints and
`frontier.prompt_cache` last-system marking still apply. Non-Anthropic
executors never see the field. With the flag on but no Anthropic-shaped L6
slot, the inject is a no-op — `daari doctor` tips `frontier_auto_caching`.

### Responses multi_agent subagent pricing

Responses `multi_agent.enabled` runs on L6 and the metered totals already
include subagent tokens (#1500). When the provider omits `usage.cost`, daari
bills from `pricing.models` — and nested agent rows (`agent_usages` /
`usage_by_agent` / `usage.agents` / per-output-item `usage`) that declare a
subagent model (`model`, `model_id`, or `agent.model`) are priced at **that**
model's catalog rate via `resolve_price` (longest-prefix match, `alias_of`,
`effective_to` windows all apply). Rows without a model, and the parent's own
remainder (total minus nested tokens, plus every cached-read / cache-write
dimension), bill at the parent request model. Service-tier, residency, and
Anthropic `speed` multipliers apply to every row. `daari_meta.agent_usage`
keeps the rows with `model` when known and a per-row `cost_usd`; the request's
`cost_usd` / `cost_input_usd` / `cost_output_usd`, `X-Daari-Cost*` headers,
budgets, and the `daari spend` ledger all see the same cost-true total.
A provider-reported `usage.cost` still wins over catalog math. The day-level
`usage` table stays one row per request under the parent model (token totals
only); use `daari spend export` for per-request USD.

## Providers / fallback

Configure `frontier.providers` (ordered list) for OpenAI-compatible bases, Anthropic, OpenRouter, etc. Circuit breakers and key rotation ship with the L6 pool. Each entry may set `timeout_s`, `retry_attempts`, and `retry_backoff_s`; unset fields inherit `upstream.frontier_timeout_seconds` / `upstream.retry`. A provider's exhausted retries advance the chain, and one slot's timeout does not consume the next slot's budget. `POST /v1/daari/route/preview` and `daari route preview` show the resolved policy on `policy` / `chain`. A provider whose `provider` is `anthropic`/`claude`, or whose `base_url` contains `anthropic.com`, is sent native Messages API payloads (`POST …/messages`, `x-api-key`) rather than an OpenAI `/chat/completions` body.

Clients may send OpenRouter's `provider` object (`zdr`, `sort`, `order`, `max_price`, …). daari stores it on the request, passes it through when the L6 slot is OpenRouter, and **fails closed** (HTTP 400) if `zdr: true` and no configured slot declares `zdr: true`. Chosen provider, `usage.cost`, and cached tokens land in `daari_meta`.

| `provider` field | Constraint |
| --- | --- |
| `zdr` | Only L6 slots declaring `zdr: true`; HTTP 400 when none does. |
| `tee` | Encrypted inference in a Trusted Execution Environment. A model id ending in `:tee` means the same thing. Local tiers satisfy it on-box. L6 escalation keeps only OpenRouter slots (which receive `tee: true` and the `:tee` suffix) and slots declaring `tee: true`; with none, the request fails with HTTP 400. `provider_floor.tee: true` enforces it for every client. `daari_meta.tee_enforced` reports `on_box` or `frontier`. |

### OpenRouter slot (G3)

Use their catalog; do not clone it. The documented slot:

```yaml
frontier:
  enabled: true
  providers:
    - id: openrouter
      base_url: https://openrouter.ai/api/v1
      model: openrouter/auto   # or anthropic/claude-sonnet-4.5, etc.
      api_key_env: OPENROUTER_API_KEY
      zdr: false               # set true if the key is ZDR-only
      # timeout_s: 30          # optional; else upstream.frontier_timeout_seconds
      # retry_attempts: 2      # optional; else upstream.retry.attempts
      # retry_backoff_s: 0.5   # optional; else upstream.retry.base_delay_ms / 1000
```

`OPENROUTER_API_KEY` (or `DAARI_FRONTIER_API_KEY`) is BYOK — never committed. Outbound calls send `HTTP-Referer` and `X-Title: daari` for app attribution. L6 `daari_meta` records `cost_usd` (upstream) and `daari_cost_usd: 0`.

Local model suffixes: `daari:floor` is the smallest capable local tier (L3); `daari:nitro` prefers a warm / low-latency local backend. These do not call OpenRouter.

API keys via environment (never commit):

```bash
export DAARI_FRONTIER_API_KEY=sk-...
# or provider-specific envs documented in config reference
```

## PII / slim

```yaml
frontier:
  scrub_pii: true
  slim_prompts: true
```

`scrub_pii` replaces emails, SSNs, card numbers, phone numbers, and IP
addresses with typed placeholders such as `<email-1>` on the copy sent to the
frontier. Local tiers and system messages keep the original text. The scrub
covers message `content`, string values in `tool_calls[].function.arguments`
(JSON arguments stay valid JSON), text blocks kept for Anthropic replay, and
the text content of Anthropic `tool_result` blocks that carry `status`. Signed
`thinking` and `redacted_thinking` blocks are left unchanged.

## Verify

Force L6 only in a test env with a tiny budget; confirm soft warning then block in traces/`daari_meta`.

## Next

→ [Config reference](../../reference/config.md)
