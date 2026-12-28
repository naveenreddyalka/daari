# Chargeback export

**Outcome:** Hand finance a per-request CSV of what each key and team spent, and what local routing avoided.

The day-aggregated usage ledger (`daari report`) is the summary. Chargeback needs one row per completed request. That log is **off by default** so an upgrade does not add write volume. Turn it on when a platform team needs an auditable $0-local vs frontier split.

## Steps

```yaml
usage:
  spend:
    enabled: true
    path: ~/.daari/usage/spend.sqlite3   # ignored when observability.backend is postgres
observability:
  backend: sqlite   # or postgres + postgres_url, same switch as the usage ledger
  retention:
    spend_days: 90  # 0 keeps rows forever
```

```bash
daari spend export --since 2026-01-01T00:00:00Z --format csv
daari spend export --since 30d --format jsonl --team platform
daari spend export --since 7d --format csv --key key_abc123
daari spend export --since 7d --format csv --user alice
daari spend export --since 7d --format csv --tier asr
daari spend export --since 7d --format csv --tier tts
daari spend export --since 7d --format jsonl --tier embed --team platform
daari spend export --since 7d --format csv --model '%:cloud'
daari spend export --since 7d --format jsonl --model '%:cloud' --usage-speed fast
daari spend report --since 30d --team platform --by-user
daari spend report --since 7d --group-by model,service_tier --bucket day --format json
```

HTTP (analyst-gated, same filters; team-scoped when claims pin a team):

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE/v1/daari/spend/export?since=7d&model=%25:cloud&usage_speed=fast"
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE/v1/daari/spend/export?since=7d&format=csv&tier=asr"
```

The packaged web console (**Usage & savings → Spend export**) downloads the same
endpoint with since / format (csv|jsonl) / optional model, usage_speed, team, and
until filters using the session API key — no separate CLI or curl step.

`--since` accepts an ISO-8601 timestamp or a relative window (`7d`, `12h`). Optional `until` (HTTP) is the exclusive upper bound with the same formats. `--key`, `--team`, `--user`, and `--tier` are exact filters (`--tier` matches the ledger column: `asr`, `translation`, `tts`, `embed`, `L3`–`L6`, …). `--model` is a SQL `LIKE` pattern (e.g. `%:cloud` for Ollama cloud egress). `--usage-speed` is exact `fast` or `standard` (Anthropic fast mode). CSV and JSONL both stream one row at a time. The HTTP export returns JSON `{rows, total, limit, offset, has_more}` by default, or CSV when `format=csv`.

Each row has: timestamp, request id, key id, team id, client id, **user id** (OpenAI `user` / end-user when present), model, tier, input / output / cached tokens, `cost_usd` (what this request cost; $0 on local tiers), `cost_avoided_usd` (the frontier price those tokens would have paid), a cache-hit flag, and — on frontier rows — `credential_source`, `frontier_slot_id`, and `bill_to` (Anthropic linked billing), plus `batch_factor` (`0.5` when a provider batch discount priced the row, otherwise `0`).

### Which invoice did this land on? (team BYOK)

With per-team / per-key frontier bindings, L6 spend splits across provider
invoices: the operator's global key, a team-bound key, or a key-bound key.
Every billed row records which credential signed the request and which
`frontier.providers` slot won:

| column | values | meaning |
| --- | --- | --- |
| `credential_source` | `global` \| `team` \| `key` | credential that signed L6 (key binding wins over team, same precedence as the binding itself); empty on non-frontier rows and rows written before the column existed |
| `frontier_slot_id` | slot id (`openai`, `anthropic-eu`, …) | the `frontier.providers` entry that served; single-provider configs use the provider name |
| `bill_to` | `platform` \| `user_profile` | who pays the Anthropic leg under linked billing (`billing_policy.bill_to`) on Messages/chat only; customer-paid (`user_profile`) is excluded from org USD budgets and analytics reconcile expected-spend; empty on pre-column rows. `/v1/batches` items cannot use `user_profile` (platform-paid only; see [batches](../features/batches.md)). |

The same values surface on `daari_meta.credential_source` /
`daari_meta.frontier_slot_id` of frontier-served Chat, Responses, and Messages
replies. A `frontier_pool` pin alone (no bound key) still signs with the slot's
shared key and records `global`.

Reconcile a tenant's invoice against the ledger with either dimension:

```bash
daari spend report --since 30d --group-by credential_source,frontier_slot_id --format csv
daari spend report --since 30d --team platform --group-by credential_source
daari spend export --since 30d --format csv --team platform   # rows carry both columns
```

`daari report` (and `GET /v1/daari/report`) adds a **frontier spend by
credential** rollup (`frontier_credential_spend`: credential × slot → requests,
`cost_usd`) so the split is visible without a separate export.

`daari spend report --team T --by-user` answers "which member of team T spent what" for the window: one line per `user_id` with request count, `cost_usd`, and `cost_avoided_usd`. Rollup sums match the team total from `spend export --team T`.

`daari spend report --since 7d --by-tool` rolls the same window by MCP tool /
provider id (the `provider` column written by MCP metering, e.g. `mcp:weather`).
Chat rows without a provider fall back to `model`. Pass exactly one of
`--by-user` or `--by-tool`.

For Anthropic-parity dimension reports, use `--group-by` with one or more of
`model,team,key,user,tier,usage_speed,service_tier,credential_source,frontier_slot_id,bill_to,batch_factor` and optional
`--bucket day|month|hour` (UTC keys; minute grain is out of scope)
(UTC). Example matching Admin API usage-by-dimension:

```bash
daari spend report --since 7d --group-by model,service_tier --bucket day --format csv
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE/v1/daari/spend/report?since=7d&group_by=model,service_tier&bucket=day"
```

Same-box console (`daari web-ui serve`) exposes the same `group_by` / `bucket`
controls under **Grouped spend report** and renders the returned `rows`.

Each group row includes `requests`, `input_tokens`, `output_tokens`, `cost_usd`, and
`cost_avoided_usd`. The ledger persists `service_tier` per request so served-tier
chargeback survives export.

`cost_avoided_usd` uses `pricing.models` for the model the client asked for. Models missing from that table use `usage.frontier_price_per_1k_tokens`. Frontier (`L6`) rows keep the real cost and record $0 avoided. A successful transcription exports as `tier` `asr` (local) or `L6` (frontier fallback). A successful translation exports as `tier` `translation` (local) or `L6` (frontier fallback). Speech synthesis exports as `tier` `tts`. Embedding calls export as `tier` `embed` with the caller's key and team. An unknown embedding model returns 400 and writes no row. Allowlist 403 and unconfigured transcription/translation/speech 501 write no row. Requests rejected before a virtual key or master credential authenticates (missing key, malformed `Authorization`, unknown `sk-`, expired key) write no usage-ledger or spend-log row and do not stamp key `last_used_at`. Audit events and 401 bodies stay the same. Authenticated budget refusals still emit `budget.exceeded` audit rows and reject metrics.

## Anthropic analytics reconcile

When Anthropic is the L6 provider, prove the local ledger against the bill with
`daari spend reconcile --provider anthropic`. It calls Anthropic's Usage and
Cost Analytics API (`GET /v1/organizations/analytics/cost` and `/usage`, beta
header `analytics-usage-cost-2026-08-24`) grouped by model + day, compares
provider discounted `amount` (cents → USD) to Anthropic-served ledger rows,
and prints daari cost, provider amount, and drift %. Windows are at most 31
days. Auth uses `anthropic.analytics_api_key` (`secret://` ok) or falls back
to the frontier key (same credential path as enforcement-sync).

```bash
daari spend reconcile --provider anthropic --since 7d --threshold-pct 5
daari spend reconcile --provider anthropic \
  --since 2026-09-01T00:00:00Z --until 2026-09-15T00:00:00Z
```

Exits nonzero when any model/day drift exceeds `--threshold-pct`, or when the
admin key is missing / the window exceeds 31 days.

### Team / key BYOK credentials

Every frontier (`L6`) ledger row records `credential_source`: `global` when the
operator's frontier key signed the request, `team` or `key` when a team- or
key-bound BYOK credential did (key wins over team, matching the binding
precedence). Non-frontier rows and rows written before the column existed are
empty and count as `global`. Tenant-signed requests bill a different Anthropic
organization, so by default reconcile compares only `global` rows against the
operator's analytics totals and prints the spend it left out:

```text
Excluded 12 ledger row(s) / $3.4100 (48210 tok) not signed with the global credential: key $0.9100, team $2.5000. ...
```

`--credential team` / `--credential key` reconciles that scope instead — supply
that tenant's admin key via `anthropic.analytics_api_key`. `--credential all`
keeps every Anthropic-served row (tenant keys in the same organization).

OpenAI Responses prompt-cache **writes** are TTL-dependent totals (not surcharges):
`prompt_cache_options.ttl` of `30m` bills at **1.25×** input and `12h` at **2.5×**
input for GPT-5.6+ models (`cache_write_30m_per_1m` / `cache_write_12h_per_1m`).
When options are present without a ttl, daari uses the 30m default. Per-breakpoint
`prompt_cache_breakpoint.ttl` values take the longest TTL on the request.

`daari prune` applies `observability.retention.spend_days` the same way it prunes traces and the day ledger. Postgres replicas share the table when `observability.backend` is `postgres`.

## Verify

With the log enabled, complete a local request and export with a fixed `--since` that covers it. The row's `cost_usd` is 0 and `cost_avoided_usd` is greater than 0. With `usage.spend.enabled: false`, no spend database is created.

## Next

→ [Savings report](savings-report.md) · [Budgets and frontier](../configuration/budgets-frontier.md)
