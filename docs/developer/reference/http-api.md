# HTTP API reference

Generated from the FastAPI OpenAPI schema — do not edit by hand.

OpenAPI version: 3.1.0 · daari gateway on `127.0.0.1:11435` by default.

| Method | Path | Summary |
|--------|------|---------|
| `POST` | `/api/chat` | Chat |
| `POST` | `/api/embed` | Embed |
| `POST` | `/api/embeddings` | Embeddings |
| `POST` | `/api/generate` | Generate |
| `GET` | `/api/ps` | Ps |
| `POST` | `/api/show` | Show |
| `GET` | `/api/tags` | Tags |
| `GET` | `/api/version` | Version |
| `GET` | `/health` | Health |
| `POST` | `/introspect` | Introspect |
| `POST` | `/mcp` | Mcp Jsonrpc |
| `POST` | `/mcp/proxy` | Mcp Proxy |
| `GET` | `/metrics` | Prometheus Metrics |
| `GET` | `/ready` | Ready |
| `POST` | `/v1/audio/speech` | Audio Speech |
| `POST` | `/v1/audio/transcriptions` | Audio Transcriptions |
| `GET` | `/v1/audio/transcriptions/models` | List Transcription Models |
| `POST` | `/v1/audio/translations` | Audio Translations |
| `GET` | `/v1/audio/voices` | Audio Voices |
| `GET` | `/v1/batches` | List Batches |
| `POST` | `/v1/batches` | Create Batch |
| `GET` | `/v1/batches/{batch_id}` | Retrieve Batch |
| `POST` | `/v1/batches/{batch_id}/cancel` | Cancel Batch |
| `GET` | `/v1/batches/{batch_id}/results` | Batch Results |
| `GET` | `/v1/budget` | Get Budget |
| `POST` | `/v1/chat/completions` | Chat Completions |
| `GET` | `/v1/daari/anthropic/enforcement` | Daari Anthropic Enforcement |
| `GET` | `/v1/daari/app-groups` | Daari App Groups List |
| `POST` | `/v1/daari/app-groups` | Daari App Groups Create |
| `DELETE` | `/v1/daari/app-groups/{app_group_id}` | Daari App Groups Delete |
| `GET` | `/v1/daari/app-groups/{app_group_id}` | Daari App Groups Get |
| `PATCH` | `/v1/daari/app-groups/{app_group_id}` | Daari App Groups Patch |
| `GET` | `/v1/daari/audit` | Daari Audit List |
| `POST` | `/v1/daari/breakers/reset` | Daari Breakers Reset |
| `GET` | `/v1/daari/cache/diversity` | Daari Cache Diversity |
| `POST` | `/v1/daari/cache/invalidate` | Daari Cache Invalidate |
| `GET` | `/v1/daari/config` | Daari Config Get |
| `PATCH` | `/v1/daari/config` | Daari Config Patch |
| `GET` | `/v1/daari/events` | Daari Events List |
| `POST` | `/v1/daari/feedback` | Daari Feedback |
| `GET` | `/v1/daari/keys` | Daari Keys List |
| `POST` | `/v1/daari/keys/revoke-subject` | Daari Keys Revoke Subject |
| `POST` | `/v1/daari/keys/unlock` | Daari Keys Unlock |
| `PATCH` | `/v1/daari/keys/{key_id}` | Daari Keys Patch |
| `GET` | `/v1/daari/learn/stats` | Daari Learn Stats |
| `GET` | `/v1/daari/lockouts` | Daari Lockouts List |
| `GET` | `/v1/daari/mcp/activity` | Daari Mcp Activity List |
| `POST` | `/v1/daari/mcp/activity/{request_id}/abort` | Daari Mcp Activity Abort |
| `POST` | `/v1/daari/reload-caches` | Daari Reload Caches |
| `POST` | `/v1/daari/reload-config` | Daari Reload Config |
| `GET` | `/v1/daari/report` | Daari Report |
| `GET` | `/v1/daari/route/preview` | Daari Route Preview Get |
| `POST` | `/v1/daari/route/preview` | Daari Route Preview Post |
| `GET` | `/v1/daari/spend/export` | Daari Spend Export |
| `GET` | `/v1/daari/spend/report` | Daari Spend Report |
| `POST` | `/v1/daari/sso/session` | Daari Sso Session |
| `GET` | `/v1/daari/stats` | Daari Stats |
| `POST` | `/v1/daari/systemone/breaker/reset` | Daari Systemone Breaker Reset |
| `GET` | `/v1/daari/teams` | Daari Teams List |
| `PATCH` | `/v1/daari/teams/{team_id}` | Daari Teams Patch |
| `GET` | `/v1/daari/traces` | Daari Traces |
| `GET` | `/v1/daari/traces/{trace_id}` | Daari Trace Detail |
| `GET` | `/v1/daari/users` | Daari Users List |
| `PATCH` | `/v1/daari/users/{user_id}` | Daari Users Patch |
| `POST` | `/v1/daari/webhooks/anthropic/org` | Daari Anthropic Org Webhook |
| `POST` | `/v1/decisions` | Decisions |
| `POST` | `/v1/embeddings` | Embeddings |
| `POST` | `/v1/extractions` | Extractions |
| `GET` | `/v1/files` | List Files |
| `POST` | `/v1/files` | Upload File |
| `DELETE` | `/v1/files/{file_id}` | Delete File |
| `GET` | `/v1/files/{file_id}` | Retrieve File |
| `GET` | `/v1/files/{file_id}/content` | Download File Content |
| `POST` | `/v1/images/edits` | Images Edits |
| `POST` | `/v1/images/generations` | Images Generations |
| `POST` | `/v1/images/variations` | Images Variations |
| `POST` | `/v1/mcp/query` | Mcp Query |
| `GET` | `/v1/mcp/registry.json` | Mcp Registry |
| `POST` | `/v1/messages` | Messages |
| `POST` | `/v1/messages/count_tokens` | Count Tokens |
| `GET` | `/v1/messages/health` | Health |
| `POST` | `/v1/messages/moderations` | Messages Moderations |
| `GET` | `/v1/models` | List Models |
| `GET` | `/v1/models/{model_id}` | Retrieve Model |
| `POST` | `/v1/moderations` | Moderations |
| `POST` | `/v1/ocr` | Ocr |
| `POST` | `/v1/org-learning/sync` | Org Learning Sync |
| `POST` | `/v1/rerank` | Rerank |
| `GET` | `/v1/rerank/models` | List Rerank Models |
| `POST` | `/v1/responses` | Responses |
| `POST` | `/v1/responses/compact` | Compact Response |
| `POST` | `/v1/responses/input_tokens` | Input Tokens |
| `DELETE` | `/v1/responses/{response_id}` | Delete Response |
| `GET` | `/v1/responses/{response_id}` | Get Response |
| `POST` | `/v1/responses/{response_id}/cancel` | Cancel Response |
| `POST` | `/v1/systemone` | Systemone |

## Admin keys / teams inventory

`GET /v1/daari/keys` and `GET /v1/daari/teams` (admin / master key) return redacted rows plus pagination metadata: query `limit` (default **100**, max **500**), `offset` (default **0**), and optional `team_id`. Response includes `total`, `has_more`, `limit`, and `offset`. Rows include `allowed_ips` (list of CIDR/address strings, or `null` when unrestricted). A caller pinned to a team who requests a different `team_id` receives **403**. Omitting `team_id` keeps the full inventory for an unscoped admin. Successful reads emit `admin.keys.list` / `admin.teams.list` audit events (`limit` / `offset` / `total` / `returned` / `team_id` — never secrets). `PATCH /v1/daari/keys/{key_id}` and `PATCH /v1/daari/teams/{team_id}` accept `{"allowed_ips": [...]}` (invalid CIDR → **400**; empty list or `null` clears to unrestricted) and audit `admin.keys.patch_ips` / `admin.teams.patch_ips`. `GET /v1/daari/audit` accepts the same optional `team_id` and returns only rows whose detail includes that id (`total` / `has_more` match the filtered set). `GET /v1/daari/events` records `admin.events.list` (actor, role, limit, team scope, returned count; event bodies are not copied).

## Report rollups

`GET /v1/daari/report` bounds its `clients` and `users` rollups the same way: query `clients_limit` / `users_limit` (default **100**, max **500**) and `clients_offset` / `users_offset` (default **0**). Rows sort by requests descending. The body carries `clients_total`, `clients_limit`, `clients_offset`, `clients_has_more` and the matching `users_*` fields so UIs can page; `teams` and `totals` are still computed from every row, not just the returned page. With `team_id`, totals count only that team's clients.
## Admin end-user inventory and overrides

`GET /v1/daari/users` (admin / master key) pages every named end-user the usage ledger has seen across keys (OpenAI `user` / Anthropic `metadata.user_id`; unattributed `unknown` rows are skipped) with the same `limit` / `offset` / `total` / `has_more` conventions as keys and teams, plus optional `blocked=true|false` and `user_id` filters. Each row carries `requests`, `frontier_requests`, `local_requests`, `cache_hits`, `client_ids` (keys the user appeared on), `first_seen` / `last_seen` (UTC day), `spend.today_usd` / `spend.lifetime_usd` (priced like budget pre-checks), and the override fields `blocked`, `reason`, `user_usd_cap`, `override_updated_at`. Users with an override but no ledger rows (pre-emptive blocks) still appear with zero usage. Reads audit `admin.users.list`.

`PATCH /v1/daari/users/{user_id}` accepts `{"blocked": true|false, "reason": "..."}` and/or `{"user_usd_cap": N}` (daily frontier USD across every key; `0` clears the override so the key's `user_daily_usd_cap` applies again). Missing both fields or a negative cap → **400**. The response is the updated inventory row; writes audit `admin.users.block` / `admin.users.unblock` / `admin.users.cap` (`user_id`, `reason` / `user_usd_cap`).

Enforcement runs on every inference facade that binds a user (chat completions, Responses, Messages, decisions, batch items, images, OCR, moderations, rerank, extractions) before any upstream call: a blocked user receives **403** `{"error": {"type": "end_user_blocked", "code": "end_user_blocked", "user_id": ..., "reason": ...}}` on every key; a user over their cap receives the existing **402** `budget_exceeded` shape with `scope: "user"`. Overrides live in the virtual-key store (`end_user_overrides`, SQLite and Postgres; `daari migrate` reports the table). CLI: `daari users list|block|unblock|cap`.

## Request / event log

`GET /v1/daari/events` (analyst / master, or a virtual key on the same read floor as other `/v1/daari` reads) lists newest-first gateway events when `observability.request_log.backend=postgres`. Query `limit` (default **100**, max **1000**), `offset`, or exclusive `cursor` (event id), plus optional `team_id`, `key_id`, and `kind` (event name). JSONL-only installs return **501**. `daari events list` reads the same store (`--team`, `--kind`, `--limit`, `--cursor`).

## Caller budget status

`GET /v1/budget` returns the calling key's enforced budget windows as `{"windows": [...]}`. Each row has `window`, `quota` (`usd` or `requests`), `scope` (`key`, `team`, or `app_group`), `spend`, `limit`, `remaining`, `reset_at` (ISO 8601 UTC; `null` for lifetime windows), and `state` (`ok`, `soft` past `frontier.soft_budget_ratio`, or `exceeded`). The route stays available after a budget is exceeded, consumes no request quota, and writes no usage row. Callers without windows get an empty list. A degraded ledger adds `degraded: true` and `degrade_mode`.

## Key lockouts

`GET /v1/daari/lockouts` (analyst / admin / master) lists currently locked key prefixes as `{prefix, expires_in_seconds}` and records `admin.lockouts.list` (returned count and prefixes; no secrets). `POST /v1/daari/keys/unlock` remains admin-only. `daari keys lockouts` prints the same inventory.

## Config editor ownership

`GET` / `PATCH /v1/daari/config` (when `observability.config_editor` is on) expose per-field `ownership` (`source` / `editable` / `diverged`) for the safe subset, including `routing.decision_classifier.*`, `routing.compact_to_fit.*`, `routing.signal_overrides` (full list replacement), `routing.virtual_models` (full map replacement), `routing.virtual_model_latency_slo_ms` (full map replacement; keys must exist in `virtual_models`; ignored by selection in ordered mode), `routing.baggage_to_tags`, `systemone.base_url`, `observability.structured_json_logs`, `observability.team_metrics`, `observability.otel_include_request_tags`, `guardrails.log_blocked_content`, `security.offline_mode`, `security.offline_allow_hosts`, and MCP knobs (`integrations.mcp_oauth.local_as` / `protected_resource`, `integrations.mcp_aggregate_egress.enabled`, `integrations.mcp_registry.enabled`, `integrations.mcp_policy.require_key_access_defined`, `integrations.mcp_servers` as `{id, rpm, tpm}` ceiling rows). Secrets such as `integrations.mcp_oauth.signing_secret`, `security.at_rest_key`, and MCP server tokens stay non-editable and are omitted from the payload.

**Auth:** With SSO off and a master key set, `PATCH` (and other admin surfaces) require the master key — virtual keys get **403**. `GET` keeps viewer-style read access for virtual keys (safe subset only). With SSO on, role gates apply (`analyst` for GET, `admin_min_role` for PATCH). With no master key (sandbox hatch), writes stay open; `daari doctor` warns that the config editor is ungoverned.

## Config reload

`POST /v1/daari/reload-config` (admin / master key; same gate as `PATCH /v1/daari/config` and `reload-caches`) re-reads `~/.daari/config.yaml` (plus profile and `DAARI_*` env layers) without a restart. The safe live-tune subset above is applied in place and listed in `changed_keys`; any other key that differs on disk (listen bind, TLS, backends, stores, …) is left untouched and listed in `requires_restart`. Response: `{ok, trigger, path, changed_keys, requires_restart}`. Invalid YAML, a failed `secret://` ref, or a value the schema rejects returns **400** and keeps the previous settings. A successful reload clears runtime-only overrides from earlier ephemeral `PATCH` calls (the file wins) and records a `config.reload` audit row. On Unix, `SIGHUP` to the `daari serve` process triggers the same path (`server.sighup_reload`, default on; no-op on Windows). In-flight requests are never dropped.

## Traces compact_to_fit

`GET /v1/daari/traces` and `GET /v1/daari/traces/{trace_id}` include a `compact_to_fit` step with `tokens_before` / `tokens_after` when a compact-to-fit trim actually ran (no step when the message count is unchanged). Clients that skip `X-Daari-Meta` still see those FinOps fields on the trace.

## Responses stream resume

`GET /v1/responses/{response_id}` accepts query parameters:

- `stream` — when `true`, replay stored terminal output as Responses SSE with contiguous `sequence_number` (from 0) on every non-keepalive event
- `starting_after` — skip events with sequence ≤ this value (past-the-end resume is an empty stream)

When `starting_after` is omitted, a non-negative integer `Last-Event-ID` header is treated the same way (invalid/negative values are ignored → resume from 0); an explicit query param wins over the header.

Non-terminal (in-flight / `queued`) responses return **409** when `stream=true`. Plain GET (no `stream`) remains JSON.

## Supported endpoints on model cards

Cards from `GET /v1/models` and `GET /v1/models/{model_id}` (OpenAI and Anthropic shapes) carry `supported_endpoints`, the daari routes that serve that model. Chat models list `/v1/chat/completions`, `/v1/messages`, and `/v1/responses`. Embedding, transcription, speech, rerank, decision, and extraction models list only their own routes; local decision models serve both `/v1/decisions` and `/v1/extractions`. `gpt-6-luna` lists the chat routes plus `/v1/decisions`, and the virtual `daari` model adds `/v1/embeddings`. The field is omitted when no route is known, for example on unknown ids, Live catalog entries, and retired models.

## Decisions

`POST /v1/decisions` accepts the OpenAI Decisions GA shape: optional top-level `input_json` (or `input_json` content parts inside `input`), per-question `instructions` as a string or content-part array (including images), and up to **400** questions per request. Local catalog models fold structured evidence into systemone `state`/`images`; `gpt-6-luna` forwards the GA payload to the frontier. Frontier billing is input-only with shared-input cache discounts ($0.10/1M input, $0.01/1M cached). Honors `Idempotency-Key`.

`questions` may also be an object keyed by question name (OpenRouter Decisions v1 shape, where `state` can stand in for `input`); answers then come back keyed by those same names. Supported types are `predicate`, `noul`, `choice`, `score`, `multi_choice`, `box`, and the `extract_*` / `multi_extract_*` family (`extract_string` is accepted as `extract_text`). Mixed judgment and extraction runs as one upstream call and bills one ledger row. Unknown types return **400**. Map requests to an OpenRouter L6 slot use the keyed v1 body; other L6 slots receive the equivalent list.

## Extractions

`POST /v1/extractions` is the OpenRouter Extractions twin (`fields` instead of `questions`). Allowed top-level keys: `model`, `state`, `fields` (required, ≥1), optional `assets` / `reference_date` / `provider` / `user` / `session_id` / `trace`. Unknown top-level keys and unknown field types return **400**. Local catalog models run on-box via systemone `/v1/extractions` (`daari_meta.tier=local`, `cost_usd=0`); known frontier extraction slugs (for example `cloudflare/clairic`) forward to L6 (OpenRouter `/api/alpha/extractions` when the slot is OpenRouter) and ledger spend from upstream `usage`.

## Systemone

`POST /v1/systemone` proxies Ollama decision models. The body accepts optional `images` (list of base64 strings, Ollama 0.35.1+ Clef multimodal) forwarded verbatim when present; omit the field for text-only scoring. Honors `Idempotency-Key` with the same replay / 409 conflict / in-flight wait semantics as `POST /v1/decisions`.
