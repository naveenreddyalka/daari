# daari web-ui

Minimal static dashboard for local daari runtime metrics.

For the difference between a routing metric and a verified task outcome,
see the [technical report](../../docs/research/paper.md) and
[reproduction notes](../../docs/research/evidence.md).

## Start

```bash
daari web-ui serve
```

Default URL: `http://127.0.0.1:11437`  
Default API source: `http://127.0.0.1:11435/v1`

Use custom API base:

```bash
daari web-ui serve --api-base-url http://127.0.0.1:11535
```

When the daemon has `server.api_key` (or virtual keys / SSO JWT), paste the Bearer token into the **API key / Bearer** field in the toolbar. By default the key stays in memory only (re-enter after reload). Check **Remember for this session** to keep it in `sessionStorage` for the browser tab; it is never written to `localStorage`. The key is sent as `Authorization: Bearer` on all dashboard and config-editor requests.

**Config editor Save** requires the master key (or an SSO admin token). Virtual keys can Load (`GET`) the safe subset but get HTTP 403 on Save (`PATCH`) when a master key is set and SSO is off.

Cross-origin note: the web-ui origin (`http://127.0.0.1:11437`) is separate from the gateway (`:11435`). With a Bearer key set, browsers send credentialed cross-origin requests — configure the gateway allowlist:

```yaml
server:
  cors_origins:
    - http://127.0.0.1:11437
```

See [SECURITY.md](../../SECURITY.md#cors-and-security-headers) for native CORS vs reverse-proxy TLS/CORS.

## What it shows

- `GET /v1/daari/stats` summary (`total_requests`, `errors`, `compact_to_fit_tokens_dropped`, `mcp_grant_denied`, `soft_warnings`, `rejects`, `backend_summary`)
- Soft warnings and hard rejects by kind (pre-cliff / cliff counters)
- MCP tool outcomes (`stats.mcp_tool_calls`) and task status counts (`stats.mcp_tasks`)
- Local pool backends table (`id`, healthy, circuit, outstanding from `stats.backends`) plus `backend_summary` counts (total / healthy / unhealthy / open_circuit)
- TTS voices from `GET /v1/audio/voices` (`data[].id` and `owned_by`); HTTP 501 or an empty catalog shows a quiet empty state
- Tier breakdown table (`count`, `p50_ms`, `p95_ms` from latency histograms on `/v1/daari/stats`)
- Tier count bar chart for quick visual distribution
- Auto-refresh controls (on/off + refresh interval)
- Optional org-learning summary + metrics from `GET /v1/org-learning/profile` when reachable
- Export current stats snapshot as JSON
- Dark/light theme toggle (persisted locally)
- Recent traces: click a trace id for the step timeline; `compact_to_fit` steps surface `tokens_before` / `tokens_after` when present
- Virtual keys and teams inventories from `GET /v1/daari/keys` / `GET /v1/daari/teams` (admin / master key; redacted — no secrets)
- Spend breakdown tables from `report.teams`, `report.users`, and `report.model_group_spend`
- Virtual-key and team inventories follow `has_more` (`limit` 50, offset) up to 20 pages and show `total` when the admin API sends it
- Grouped spend report controls (`group_by`, `bucket`) calling `GET /v1/daari/spend/report`

## Files

- `index.html` layout shell
- `app.js` stats fetching and rendering logic
- `styles.css` lightweight styling
- `ARCHITECTURE.md` design notes

## Tests

DOM-level tests run with Node's test runner + jsdom:

```bash
cd packages/web-ui
npm install
npm test
```
