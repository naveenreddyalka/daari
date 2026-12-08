# Virtual keys

**Outcome:** Issue scoped keys with budgets, RPM, and TPM limits.

## Steps

```bash
daari keys team-create eng --daily-budget 5 --rpm 120 --tpm 80000 --rpd 5000 --tpd 2000000
daari keys create ci --daily-budget 2 --rpm 60 --tpm 40000 --rpd 2000 --tpd 500000 --team eng --window 7d=10
daari keys create shared-agent --user-daily-cap 2 --user-rpd 200 --user-tpd 50000
daari keys list
daari keys list --status active
daari keys list --idle-days 90
daari report --by-team
daari usage --by-user
```

`--rpd` is requests per UTC day on the key or team. `0`, or omitting the flag, means unlimited. `--user-rpd` is the same day window for each attributed end user on a shared key (`0` = unlimited); it does not replace key/team `rpd`. `--tpd` / `--user-tpd` are the token-budget twins (estimated request tokens at admission; independent of RPD). Attribution uses the OpenAI top-level `user` field, or Anthropic `metadata.user_id` on `/v1/messages` when `user` is absent (top-level `user` wins if both are present). `--user-daily-cap` applies the same identity for frontier USD/day. Admin `GET /v1/daari/keys` and the web-ui inventory expose `user_rpd`, `tpd`, `user_tpd`, and `user_daily_usd_cap`.
`daari keys list --status` filters `active` / `expired` / `revoked`. `--idle-days N`
returns keys whose `last_used_at` is older than N days (or never used). Successful
auth updates `last_used_at` (throttled to once per 60s per key).

### Per-user governance on shared keys

One shared key, many human users: when one of them is abusive or offboarded you
do not have to revoke the whole key (#1547).

```bash
daari users list                         # every user_id the ledger has seen, across keys
daari users block mallory --reason offboarded   # 403 end_user_blocked on every key
daari users cap alice --daily-usd 1.5    # cross-key USD/day; overrides the key's --user-daily-cap
daari users cap alice --daily-usd 0      # back to the key cap
daari users unblock mallory
```

The same registry is `GET /v1/daari/users` and `PATCH /v1/daari/users/{user_id}`
(admin / master key; see the [HTTP API](../../reference/http-api.md)). Block and
cap changes write `users.*` / `admin.users.*` audit rows.

Enable in config:

```yaml
server:
  virtual_keys:
    enabled: true
```

Use the plaintext secret once as `Authorization: Bearer …`.

## Model allowlists

Restrict a key or a team to specific models. Patterns are exact names or globs
(`claude-*`). Named groups are defined once in settings and referenced by
keys and teams. A key allowlist **intersects** the team allowlist: the key can
only narrow what the team already allows. Leave the field unset for today's
unrestricted behavior.

```yaml
model_groups:
  anthropic:
    - claude-*
  local:
    - llama3.2:3b
```

```bash
daari keys team-create eng --model-group anthropic --allowed-model 'llama*'
daari keys create ci --team eng --allowed-model llama3.2:3b
daari keys update <key_id> --allowed-model 'claude-*'
daari keys team-update <team_id> --model-group local
```

A request whose model is outside the allowlist is HTTP 403
`model_not_allowed` (the body names the model, never the key) and writes an
`auth.model_denied` audit row. Router fallback will not send that key to a
frontier model outside the allowlist.

`GET /v1/models` (OpenAI and Anthropic facades) returns only cards that match
the key ∪ team allowlist when either side is set — same patterns as inference.
Master key and unrestricted virtual keys still see the full catalog.
`GET /v1/models/{id}` returns **404** for ids outside the allowlist. Lifecycle
query filters compose with the allowlist (retired models stay omitted by
default).

## Service-tier allowlists

Restrict which OpenAI/Responses `service_tier` values (and Anthropic Messages
`speed` values) a key or team may request. Persist
`metadata.allowed_service_tiers` (list of lowercase names such as `default`,
`flex`, `priority`, `ultrafast`, `fast`, `standard`). Absent means all tiers
are allowed. Key and team lists **intersect** (most restrictive), same as
model allowlists.

A disallowed request is HTTP 403 `service_tier_not_allowed` and logs
`service_tier_not_allowed` via the gateway event log. Set
`metadata.degrade_disallowed_service_tier: true` on the key or team to clear
the tier/speed instead (opt-in degrade) and continue with
`daari_meta.warning=service_tier_not_allowed_degraded`, mirroring the
`ultrafast_unsupported_model` convention.

## Admission priority

The global in-flight gate admits waiters by priority class, then FIFO:
`high` before `normal` before `low`. Mark interactive IDE keys `high` and
overnight batch / eval keys `low` so one GPU favors live turns. Key priority
wins over team priority; the default is `normal`. Batch drain acquires at
`low`.

```bash
daari keys team-create batch --priority low
daari keys create ide --priority high --team eng
daari keys list   # prio column
```

Per-request override: send `X-Daari-Priority: high|normal|low` on chat /
Anthropic Messages / Responses (and other rate-limited routes). The header may
**lower** admission relative to the key/team ceiling without config; raising
above that ceiling needs
`server.virtual_keys.allow_request_priority_boost: true` (default false) or a
key already minted at that class. Invalid values are ignored with soft
`x-daari-warning: invalid_x_daari_priority`. See
[headers](../../reference/headers.md) and
[auth-and-keys](../configuration/auth-and-keys.md).

## Concurrency caps

`--max-in-flight N` on `keys create` / `keys team-create` sets a per-key or
team in-flight gate (0 = unlimited). `keys list` shows a `mif` column;
`keys export --json` round-trips the cap in metadata. Admin
`GET /v1/daari/keys|teams` and the web-ui inventory expose the same field.

```bash
daari keys team-create fleet --max-in-flight 4
daari keys create agent --max-in-flight 2 --team fleet
daari keys list   # mif column
```

## Agent access (multi_agent)

By default any authenticated key that can call `/v1/responses` may set
`multi_agent.enabled`. Opt into fail-closed grants (LiteLLM-style
`agent_access_default_deny`):

```yaml
server:
  virtual_keys:
    agent_access_default_deny: true
```

When the flag is on, a virtual key (or its team) without an agent grant gets
**HTTP 403** on `multi_agent.enabled`. Declare a grant in key or team
metadata:

- `agents_access: true`
- `allowed_agents: ["multi_agent"]` (presence of the field counts, even `[]`)
- `agents: { allow: [...] }` / `{ deny: [...] }`

Master key and flag-off installs are unchanged. Denied calls bump
`agent_access_denied` / `daari_agent_access_denied_total` and write an
`agent_access_denied` request-log event. `daari doctor` tips when the flag is
on and zero keys/teams have grants.

## Cache scope

The org-shared cache is the default: identical prompts (L0) and similar prompts
(L1) are reused across every key. That is the hit-rate win. A team handling
confidential material can opt into a boundary instead.

`cache_scope` is `global` (default), `team`, or `key`, on both a virtual key
and a team. The stricter setting wins (`key` over `team` over `global`), so a
team set to `team` isolates every member key even when the key itself stays
`global`. `team` folds `team_id` into the L0 exact key, the Redis L0 key, and
the L1 context key. `key` folds `key_id` the same way. `global` leaves those
hashes unchanged, so entries written before the flag stay reachable.

Two keys on the same team with `cache_scope: team` share entries. A key on
another team does not, including an L1 hit on a merely similar prompt.
Requests with no auth (master key off, no virtual keys) stay `global`.
`X-Daari-No-Cache` still skips the cache entirely.

```bash
daari keys team-create legal --cache-scope team
daari keys create counsel --team legal
daari keys create solo --cache-scope key
daari keys list
```

`daari keys list` prints the effective scope. `POST /introspect` includes
`cache_scope` for the token (never the secret).

## Frontier credential binding (team / key BYOK)

Teams and keys can bind their own frontier credential so tenant spend lands on
the tenant's provider invoice instead of the operator's. Bind with the admin
API (master key); the value may be a plain key or a `secret://` ref, and
`frontier_pool` pins the named `frontier.providers[].id` slot:

```bash
curl -X PATCH http://127.0.0.1:8000/v1/daari/teams/<team_id> \
  -H "Authorization: Bearer $DAARI_MASTER_KEY" \
  -d '{"frontier_api_key": "secret://env-file/keys.env#ENG", "frontier_pool": "openai-byok"}'
curl -X PATCH http://127.0.0.1:8000/v1/daari/keys/<key_id> \
  -H "Authorization: Bearer $DAARI_MASTER_KEY" -d '{"frontier_api_key": "sk-..."}'
```

Key binding wins over team; `null` clears a side. Admin reads and audit rows
redact the credential. Optional `frontier_is_exclusive` (default `false`) is
OpenRouter-shaped exclusive BYOK: when set, a miss fails closed with 404
`frontier_binding_error` naming the exclusivity miss — no other provider and
no shared-pool fallthrough. Non-exclusive bindings keep today's multi-slot
fallthrough. The binding applies on **every** door where money leaves the box
— chat / Responses / Messages L6 escalation and the modality and passthrough
doors (`/v1/images/*`, `/v1/audio/transcriptions` frontier fallback, `/v1/ocr`,
`/v1/moderations`, `/v1/rerank`, `/v1/decisions`, `/v1/extractions`). A bound
credential replaces slot key rotation; a pool pin filters to that slot. Daari
fails closed rather than falling back to the global key: an unknown pool name
or an unresolvable `secret://` ref returns 502 `frontier_binding_error` on all
of those doors. Unbound keys and teams keep the global frontier key. `daari
doctor` (`team_frontier_bindings`) tips on bindings that no longer resolve.

## Key expiry (doctor / Prometheus / webhook)

Enforcement-time expiry is a 401 `key_expired`. For 90-day rotation, also
enable the proactive plane next to budget alerts:

```yaml
alerts:
  key_expiry_webhook_url: https://hooks.example/daari-key-expiry
  key_expiry_webhook_secret: secret://env-file/~/.daari/secrets.env#KEY_EXPIRY_WEBHOOK
  key_expiry_warn_days: 14
```

`daari doctor` warns inside the warn window; scrape exposes
`daari_virtual_keys{status=...}`; the webhook POSTs `event: key_expiry` once
per key entering `expiring_soon` (signed with `X-Daari-Signature` when the
secret is set). Full recipe: [budgets and frontier](../configuration/budgets-frontier.md#key-expiry-alerts).

## Backup export / import

`daari keys export --json` / `daari keys import` round-trip key hashes (never
plaintext) plus teams. The document also carries lifecycle and admission
fields so host migration keeps idle hygiene and gate behavior: keys keep
`last_used_at`, `priority`, and `cache_scope`; teams carry `cache_scope` and
`priority` too (team-scoped L0/L1 isolation and admission class). Older export
files without those keys import with today's defaults (`last_used_at` null,
`priority=normal`, `cache_scope=global`). Prefer export/import over copying the
SQLite file when moving hosts — see [upgrade](../operations/upgrade.md).

## Verify

Call `/v1/chat/completions` with the key; exceed budget and confirm rejection.

## Next

→ [Auth and keys](../configuration/auth-and-keys.md)
