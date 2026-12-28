# OpenAI Batch API

daari exposes OpenAI-compatible `POST/GET /v1/batches` (and cancel) so overnight
eval/drain jobs can run on idle local tiers. Pair with `/v1/files` for the stock
SDK flow (`files.create` → `batches.create(input_file_id=…)` → download
`output_file_id`).

Supported submit `endpoint` values: `/v1/chat/completions` (default) and
`/v1/images/generations`. Other OpenRouter `BatchSubmitBody` enum values are
rejected only when an item body cannot be executed.

## Image generation batches

Set `endpoint` to `/v1/images/generations`. Each request `body` needs a `prompt`
and may include `n`, `size`, `quality`, `response_format`, `user`, and `model`.
A top-level batch `model` fills items that omit one. Create keeps those fields;
drain calls the same L6 `/v1/images/generations` door as the live Images API.

Completed jobs return OpenRouter `BatchImageGenerationResponse`-compatible
objects on `GET /v1/batches/{id}` and `GET /v1/batches/{id}/results`: `created`,
`expires_at`, and `data` entries that keep gateway fields (`url`, `b64_json`,
`revised_prompt`) plus `media_type` when present. Unknown future `BatchResult`
union variants are forwarded; a non-object sibling is skipped so the rest of
the results array still returns.

## Linked billing

Anthropic linked billing (`billing_policy.bill_to=user_profile`) applies to
`/v1/messages` and chat completions only. Message Batches / OpenAI-compatible
batch drain items stay **platform-paid**: an item (or creating-request snapshot)
with `bill_to=user_profile` fails closed as `invalid_request_error` (sibling
items still run). Use `bill_to=self` or omit `billing_policy` on batch work.

## Batch discount

Chat items served by an OpenAI, Anthropic, or OpenRouter frontier provider
are metered at 0.5× list. See
[batch discount](../configuration/budgets-frontier.md#batch-discount).

## Chat annotations (citations)


OpenRouter's batch schemas (`ChatAnnotation`, `ChatFileAnnotation`,
`ChatUrlCitationAnnotation`, `ChatWebSearchCitationAnnotation`) attach citation
metadata to assistant messages. daari preserves those objects on batch create
and through `/v1/batches/{id}/results` JSONL:

| `type` | Meaning |
|--------|---------|
| `file` | Parsed file annotation (`file.hash` / `content`) |
| `url_citation` | URL span citation (`url_citation.url` / indices) |
| `web_search_citation` | Browse / web-search cite (`web_search_citation.*`) |
| *(other)* | Kept opaquely for forward compatibility |

Local / non-frontier batch legs that never produced citations still emit
`annotations: []` (not `null`) on the assistant message so clients can treat
the field as always present.

## Durability

Jobs, items, and results persist to SQLite at `batches.path` (default
`~/.daari/batches/jobs.sqlite3`) when `batches.backend: sqlite` (default). A
gateway restart reloads unfinished `validating` / `in_progress` jobs and
continues draining pending items; an item that was mid-flight at crash is
retried once. Jobs past `expires_at` with pending work become `expired`
(remaining items skipped) on read or resume.

## Multi-replica (Postgres)

For a multi-replica fleet, point batches and files at the same Postgres the
ledger already uses:

```yaml
observability:
  backend: postgres
  postgres_url: postgresql://daari:daari@postgres:5432/daari
batches:
  backend: postgres
  claim_ttl_seconds: 90   # reclaim a crashed drainer's job after this
files:
  backend: postgres
responses:
  backend: postgres
```

Jobs, file content, and stored Responses (`store: true`, `previous_response_id`,
`background`) are then shared across replicas. Only one replica drains
a given batch at a time (claim + heartbeat); a crashed worker's claim expires
after `claim_ttl_seconds` and another replica resumes. Keep batches/files/
responses on postgres when using those APIs across pods. Single-node
SQLite remains the zero-dependency default.

### Background Responses cancel across replicas

Postgres-backed `responses.backend` makes `GET /v1/responses/{id}` and status
polling fleet-true, but in-flight **execution** still runs on the pod that
accepted `background: true`. With `cache.backend: redis` (same Redis as L0 /
session pins), `POST /v1/responses/{id}/cancel` and `DELETE` set a shared
cancel flag so the owning pod cooperatively stops the worker — stored status
becomes `cancelled` and no further tokens are billed after the cancel is
observed. Without Redis, cancel only stops a job on the pod that holds it
(single-node default).

Helm chart defaults stay at one replica until `postgres.enabled: true`. With that
flag the Deployment sets `DAARI_BATCHES__BACKEND` / `DAARI_FILES__BACKEND` /
`DAARI_RESPONSES__BACKEND` / `DAARI_OBSERVABILITY__BACKEND` to `postgres` for you.
NOTES and `daari doctor` warn if effective replicas (or HPA min) are greater than 1
while those backends are still SQLite — see
[Capacity and Helm](../operations/capacity-helm.md).

## Idle yield

With `batches.yield_to_interactive: true` (default), the worker checks interactive
HTTP in-flight count before each item and waits when any interactive request is
active (`batch.waiting_for_idle`). Set `yield_to_interactive: false` to restore
immediate drain. Poll interval: `batches.idle_poll_seconds` (default `0.25`).

## Config

```yaml
batches:
  enabled: true
  path: ~/.daari/batches/jobs.sqlite3
  yield_to_interactive: true
  idle_poll_seconds: 0.25
alerts:
  batches_completion_webhook_url: ""       # org default; empty disables
  batches_completion_webhook_secret: ""    # HMAC (X-Daari-Signature); doctor tips if URL set without this
files:
  enabled: true
  path: ~/.daari/files
  max_bytes: 104857600
  retention_days: 0          # 0 = forever; set >0 to prune expired uploads
responses:
  backend: sqlite            # or postgres with observability.postgres_url
  retention_days: 0          # 0 = forever; prune via daari prune / daily sweep
```

### Completion webhooks

When a batch reaches a terminal status (`completed` / `failed` / `expired` /
`cancelled`), daari POSTs a signed payload (`id`, `status`, `request_counts`)
to `alerts.batches_completion_webhook_url` unless empty. A per-request
`callback_url` on `POST /v1/batches` overrides the org default for that job.
Signing reuses the Responses/budget webhook headers (`X-Daari-Signature`,
`X-Daari-Timestamp`). Rotate with `daari alerts rotate-secret batches`. In
`security.offline_mode`, the default URL must be local or listed in
`security.offline_allow_hosts`.

Stored Responses (`store: true`) keep `created_at` at first write. When
`responses.retention_days` is greater than zero, `daari prune` and the daily
retention sweep delete older rows on both SQLite and Postgres backends.
Set `observability.retention.batches_days` (>0) so the same sweep deletes
batch jobs older than the window (sqlite and postgres backends).
