# Doctor and health probes

**Outcome:** Confirm daemon and backends are healthy.

## Steps

```bash
curl -fsS http://127.0.0.1:11435/health   # {"status":"ok","version":"…"}
curl -fsS http://127.0.0.1:11435/ready
daari --version
daari doctor
daari doctor --suggest-models   # VRAM-aware stack advice
```

Orchestrators should use `/ready` (Ollama + cache handles), not only `/health`.
`/health` stays a liveness probe (`status=ok`) and now also reports the running
package `version` for upgrade/rollback discovery.

## Troubleshoot

| Probe | Failure meaning |
|-------|-----------------|
| `/health` | Process not listening |
| `/ready` | Dependency (Ollama/cache) not ready |
| doctor `redis` | Optional: when `cache.backend=redis`, PING `cache.redis_url` — timeout/unreachable means shared L0/rate-limit counters are dark |
| doctor `postgres_tls` | Optional (required under `daari doctor --strict`): non-localhost `observability.postgres_url` without `sslmode=require` (or `verify-ca` / `verify-full`) — keys/spend/request logs would transit cleartext; localhost/unix sockets stay quiet. Optional CA: `sslrootcert=/path/to/ca.pem` in the DSN |
| doctor `redis_tls` | Optional (required under `--strict`): when `cache.backend=redis`, non-localhost `cache.redis_url` using `redis://` instead of `rediss://` — L0/rate-limit counters would transit cleartext; localhost stays quiet. Optional CA: `?ssl_ca_certs=/path/to/ca.pem` on a `rediss://` URL |
| doctor `egress_https` | Optional (required under `--strict`): remote `http://` on `alerts.budget_webhook_url` / `alerts.key_expiry_webhook_url`, `OTEL_EXPORTER_OTLP_ENDPOINT` when `observability.otlp_logs` is on, or `integrations.mcp_servers[].url` — use `https://`; loopback `http://` stays ok |
| doctor `egress_tls_trust` | Optional: `upstream.distrust_emudhra_ca` is false while certifi/`SSL_CERT_FILE` still includes eMudhra/emSign roots, or the filtered egress bundle still contains them — set `upstream.distrust_emudhra_ca: true` (LiteLLM 1.106.3 / Kong / Portkey parity) or pin a custom CA bundle without those roots |
| doctor `ready` | Optional: when the daemon answers, `GET /ready` — warn on `degraded` / `not_ready` (same signal as kube probes) |
| doctor `schema_ok` | Optional: a configured local SQLite file exists and its `PRAGMA user_version` is behind `STORE_SCHEMA_VERSIONS`, **or** a configured Postgres store (`backend=postgres`) is missing required tables/columns from the migrate probe (same signal as `GET /ready` `schema_ok: false`, which returns HTTP 503 `not_ready`). Detail names the lagging store and points at `daari migrate`. Missing SQLite files (feature off, store not created yet) stay quiet. Postgres connect failures are not schema skew (`checks.postgres` / doctor postgres). `user_version` 0 matches expected version 1 (files written before the stamp). |
| doctor `metrics_auth` | Optional: when the daemon answers, prometheus is on, and `server.api_key` is set — unauthenticated `GET /metrics` returning 401 means scrapers need Bearer / Helm `serviceMonitor.bearerTokenSecret` (or `observability.metrics_port`). Prefer `observability.metrics_token` over the master key |
| doctor `metrics_scrape` | Optional: per-key or per-team Prometheus labels are on and virtual keys exist, but `observability.metrics_token` is unset — tenant keys cannot scrape main-port `/metrics`; set a dedicated scrape token |
| doctor mlx | Optional backend misconfigured |
| doctor `asr` | Optional: `asr.base_url` unreachable, or `asr.frontier_fallback` with frontier disabled / no API key. Empty ASR config is quiet unless Ollama `/api/tags` lists `lfm3-audio` — then an advisory tip suggests `asr.base_url: {ollama.base_url}/v1` (and preferably `asr.model: lfm3-audio`). Configured `asr.model: lfm3-audio` notes the local speech backend honestly (no Phonon CC BY-NC) |
| doctor `tts` | Optional: `tts.base_url` unreachable. Empty TTS config is quiet unless Ollama `GET /api/version` is ≥ 0.40.9 — then an advisory tip suggests `tts.base_url: {ollama.base_url}/v1` for Phonon (no auto-wire; POST `/v1/audio/speech` still returns 501 until set). Ollama ≥0.40.11 also notes the Phonon voice catalog and `GET /v1/audio/voices`. When `/api/tags` lists `lfm3-audio`, the tip also names that 18-language backend beside Phonon. When TTS is already pointed at Phonon, doctor tips Ollama ≥0.40.11 for voice catalog / language tags if the daemon is older, and warns that `phonon:40m-*` / `phonon:40m-multilingual` is CC BY-NC 4.0 while default `phonon` 31M stays Apache-2.0. Configured `tts.model: lfm3-audio` notes LFM Open License speech (not Phonon / no Gradium catalog tip) |
| doctor `images_generations` | Optional: when `frontier.enabled` and a key resolves, dry-checks OpenAPI for `POST /v1/images/generations`; frontier on without a key warns that the route returns 501. Frontier off skips quietly |
| doctor `ocr` | Optional: both `ocr.base_url` and `ocr.vision_model` unset — `POST /v1/ocr` falls through to frontier L6; tip points at [clients-and-gateways.md](../../concepts/clients-and-gateways.md) / config.md |
| doctor `decisions` | Optional: `systemone.enabled=false` and/or frontier on without an API key — `POST /v1/decisions` lacks a local (clef/nimble/tev1/drex-1.5/…) or gpt-6-luna path; tip points at clients-and-gateways / http-api |
| doctor `decisions_local_models` | Optional: systemone on but no built-in/`decisions.local_models` catalog id is present. Empty `systemone.base_url` reads Ollama `/api/tags` and suggests `ollama pull`. A set `systemone.base_url` reads `GET {base}/v1/models` and names that root instead. Ids ending in `:cloud` (L3/L4/L5, the embedding model, or the decisions catalog) are Ollama cloud routes on ollama.com and are not required in `/api/tags`; doctor does not suggest `ollama pull` for them |
| doctor `decisions_unused_host_models` | Optional: systemone on and the upstream lists `d1` / `d1:2b` / `d1-omni` that are missing from the effective local decisions catalog — tip names the ids and points at `decisions.local_models` / ollama.md. Quiet when catalog already includes them or the upstream is unreachable |
| doctor `ollama_lfm3_unused` | Optional: Ollama `/api/tags` lists `lfm3` but `models.l3` is not an LFM3 tag — tip points at `daari setup models --lfm3`. Quiet when L3 is already wired or Ollama is unreachable |
| doctor `ollama_safeguard_unused` | Optional: Ollama `/api/tags` lists a `gpt-oss-safeguard` tag but no `kind=decision` guardrail rule uses it — tip points at `daari setup models --safeguard`. Quiet when a decision rule already targets safeguard or Ollama is unreachable |
| doctor `systemone_breaker` | Optional: systemone upstream circuit is open — reads the live daemon's `GET /v1/daari/stats` `systemone_breaker` state when reachable (falls back to the CLI process snapshot). `/v1/systemone` and decisions hops fast-fail until cooldown or `POST /v1/daari/systemone/breaker/reset` (fleet-wide when `cache.backend=redis`; also available as **Reset breaker** in the packaged web console). Same signal as `GET /ready` `checks.systemone_breaker` (`open` → degraded by default; `systemone.breaker_fails_ready=true` flips readiness to `not_ready`) |
| Redis breaker keys (ops) | When `cache.backend=redis`, pool breakers share open/reject state under `daari:breaker:{frontier\|local\|mcp}:{id}` and `daari:breaker_rejects:{…}` (systemone keeps `daari:systemone:breaker:` / `daari:systemone:breaker_rejects:`). Redis errors fail open to process-local state. Local-pool `/ready` and stats `circuit` / `rejects` read the shared truth. |
| doctor `policy_status` | Optional: when `enterprise.policy_sync_url` is set, warns if policy-sync never applied; ok detail includes last hash — same signal as `daari enterprise policy-status` |
| doctor `cors_origins` | Optional: empty allowlist is an advisory tip for `daari web-ui` (`http://127.0.0.1:11437`); a non-empty list that omits that origin (or `DAARI_WEB_UI_ORIGIN`) warns — browsers will block credentialed dashboard calls |
| doctor `body_cap_below_provider` | Optional: Anthropic frontier/BYOK path configured and `server.max_body_bytes` below 32 MiB (and not 0) — names the current cap, Anthropic's 128 MB Messages/token-counting limit, and `DAARI_SERVER__MAX_BODY_BYTES` |
| doctor `request_deadline` | Optional: `upstream.request_deadline_seconds` unset or `<= 0` — per-tier timeouts only; set a positive budget (or send `X-Daari-Deadline-Ms`) so escalation stops with 504 |
| doctor `local_pool_frontier_fallback` | Optional: `routing.local_pool.frontier_fallback` true while `frontier.enabled` is false |
| doctor `ollama_q2_0` | Optional: Ollama `GET /api/version` is a semantic version below 0.40.6 — `q2_0` GGUF tensors need Ollama 0.40.6 or newer. Missing or unparseable `/api/version` stays quiet |

| doctor `otlp_logs` | Optional: `observability.otlp_logs` true without `OTEL_EXPORTER_OTLP_ENDPOINT` — log export is a silent no-op |
| doctor `fleet_artifacts` | Optional: fleet signals (`DAARI_FLEET_REPLICAS` > 1, `cache.backend=redis`, or `observability.backend=postgres`) with sqlite `batches` / `files` / `responses` / ledger / `enterprise.audit_backend` — split-brain, 404, or incomplete audit-export risk |
| doctor `fleet_cache` | Optional: `DAARI_FLEET_REPLICAS` > 1 without `cache.backend=redis` — L0 / session pins / singleflight stay per-pod |
| doctor `scoped_cache_fleet` | Optional: `DAARI_FLEET_REPLICAS` > 1 with `cache.backend` not `redis` and any virtual key/team `cache_scope` other than `global` — tenant L0/L1 stays per-pod |
| doctor `soft_budget_ratio` | Optional: `frontier.soft_budget_ratio=0` while request quotas, USD budget windows, or `rate_limit` RPM/TPM are set — soft 402/429 warnings disabled |
| doctor `budget_reserve_in_flight` | Optional: `budgets.reserve_in_flight` true with no key/team USD budget windows — reservation is a silent no-op |
| doctor `frontier_auto_caching` | Optional: `frontier.auto_caching` true with no Anthropic-shaped L6 slot (provider/id `anthropic`/`claude` or an `anthropic.com` `base_url`) — the top-level `cache_control` inject is a silent no-op; add an Anthropic slot or turn the flag off |
| doctor `model_lifecycle` | Required when a configured tier/frontier/pool model has `lifecycle=retired`; optional tip when `deprecated` (names `shutdown` date and `migrate_to` successor). Shipped rows include the OpenAI 2026-10-23 / 2027-01-14 waves and Claude Opus 4.5 (`claude-opus-4-5`, `claude-opus-4-5-20251101`: announced 2026-11-23, retires 2027-01-22, migrate to `claude-opus-5-5`). `models.lifecycle_as_of` pins the clock for staged cutovers |
| doctor `anthropic_speed_lifecycle` | Optional tip when configured models or recent spend still use a sunset Anthropic `speed=fast` combo (Opus 4.8 → Opus 5.5) |
| doctor `flex_service_tier` | Optional tip when `frontier.service_tier`, a provider slot, a virtual model, or a virtual key pins `service_tier: flex` on a model that is not flex-capable |
| doctor `key_expiry` | Optional: virtual keys expiring within `alerts.key_expiry_warn_days` (default 14) or expired-but-not-revoked — rotate before production 401s |
| doctor `key_lockout` | Optional tip when `auth.key_lockout` is disabled; when Redis is reachable, lists currently locked key prefixes |
| doctor `vk_empty_allowlist` | Optional tip: active virtual key `allowed_models` / `model_groups` match zero cards in the effective `/v1/models` catalog (typo or stale pattern) |
| doctor `budget_webhook_secret` | Optional: `alerts.budget_webhook_url` set without `alerts.budget_webhook_secret` — spoofable pages |
| doctor `key_expiry_webhook_secret` | Optional: `alerts.key_expiry_webhook_url` set without `alerts.key_expiry_webhook_secret` — spoofable pages |
| doctor `responses_completion_webhook_secret` | Optional: `alerts.responses_completion_webhook_url` set without `alerts.responses_completion_webhook_secret` — spoofable pages |
| doctor `batches_completion_webhook_secret` | Optional: `alerts.batches_completion_webhook_url` set without `alerts.batches_completion_webhook_secret` — spoofable pages |
| doctor `webhook_secret_previous` | Optional tip: `*_webhook_secret_previous` still set after ~7 days (or missing `*_rotated_at`) — clear previous after receivers accept the new secret (`daari alerts rotate-secret` for `budget` / `key-expiry` / `responses` / `batches`) |
| doctor `helm_image_tag` | Optional: checkout `deploy/helm/daari/values.yaml` `image.tag` behind the running package version |
| doctor `backup` | Optional: no recent archive under `~/.daari/backups` (tip includes `--consistent`), recent backups are all **plaintext** — tip suggests `daari backup create … --encrypt openssl` (or `age`) and `--consistent`, or a Postgres-backed config's newest archive lacks the `--consistent` marker; see [backup-restore.md](backup-restore.md) |
| doctor `header_policy` | Optional: `server.header_policy.enabled` is true but `required` / `deny` / `allow` are empty — enable at least one rule or set `enabled: false`; see [auth-and-keys.md](../configuration/auth-and-keys.md#header-policy-pre-auth) |
| doctor `mcp_require_key_access` | Optional: when `integrations.mcp_policy.require_key_access_defined` is true — tip that virtual keys without `metadata.mcp` allow/deny/servers fail initialize, get empty tools/list, and tools/call deny; master key unchanged |
| doctor `agent_access_default_deny` | Optional: when `server.virtual_keys.agent_access_default_deny` is true and zero keys/teams have an agent grant (`metadata.agents_access` / `allowed_agents`) — tip that `multi_agent.enabled` returns 403 for ungranted keys; master key unchanged |
| doctor `mcp_registry` | Optional: when `integrations.mcp_registry.enabled` is true — tip that `GET /v1/mcp/registry.json` is advertised (auth-agnostic) while `/mcp` still enforces API-key / allowlists |
| doctor `mcp_aggregate_egress` | Optional: when `integrations.mcp_aggregate_egress.enabled` is true — tip that egress `mcp_servers` merge into `/mcp` tools/list as `{server_id}__{tool}` with policy/SSRF still enforced |
| doctor `mcp_oauth_local_as` | Optional: when `integrations.mcp_oauth.local_as` is true — tip that `POST /oauth/token` mints Bearers while `/mcp` still requires auth |
| doctor `mcp_token_exchange` | Optional: when any `integrations.mcp_servers` entry uses `auth_type: oauth2_token_exchange` — tip that inbound Bearer is exchanged (RFC 8693) before egress; SSRF + fail-closed on missing subject / exchange errors |
| doctor `mcp_server_rate_limits` | Optional: when any `integrations.mcp_servers` entry sets `rpm` / `tpm` — tip that per-server egress ceilings apply independently of key-family `mcp` RPM/TPM |
| doctor `master_key_strength` | Optional: warns when `server.dangerously_permit_weak_or_unset_api_key` is true, or when master key is unset while virtual keys / `mcp_oauth.local_as` imply auth (#1320) |
| doctor `config_editor_ungoverned` | Optional: when `observability.config_editor` is on, SSO is off, and no master key is set — tip that `PATCH /v1/daari/config` (and other admin surfaces) are ungoverned (#1441) |
| doctor `decision_classifier` | Optional: when `routing.decision_classifier.enabled` is true — tip that a `/v1/systemone` difficulty hop runs before heuristic tier pick (fallback on timeout/failure). Empty `systemone.base_url` names Ollama; a set base names that root |
| doctor `compact_to_fit` | Optional: when `routing.compact_to_fit.enabled` is true — tip that oldest droppable turns are trimmed before L6/frontier; system and tool-call payloads are kept; over-cap history fail-closes oversized; successful trims expose `tokens_before` / `tokens_after` and `compact_to_fit_tokens_dropped` |
| doctor `stream_fallback_continue` | Optional: when `routing.stream_fallback_continue` is true — tip that midstream continuation is text-only and hops after delivered tool_calls fail closed with `stream_incomplete` |
| doctor `failover_on_http_5xx` | Optional: when `upstream.retry.failover_on_http_5xx` is true — tip that any HTTP 500–599 (incl. 501/522) becomes retryable and failover-eligible, wider than the default RETRYABLE_STATUS set |
| doctor `structured_json_logs` | Optional: when `observability.structured_json_logs` is true — tip that gateway events are single-line JSON on stdout (containers/SIEM); `~/.daari/cursor-requests.log` is still written |
| doctor `key_metrics` | Optional: when `observability.key_metrics` is true — tip that request/token/cost series gain a key_id label (cardinality tradeoff); cites `key_metrics_max_keys` and `-overflow`; latency stays key-less |
| doctor `team_metrics` | Optional: when `observability.team_metrics` is true and the virtual-key teams store has zero teams — tip that every series collapses to `team="-"` until you create a team and attach keys |
| doctor `offline_mode_frontier_creds` | Optional: `security.offline_mode` is on while a frontier L6 credential is still configured (OpenAI / OpenRouter / `DAARI_FRONTIER_API_KEY` / `frontier.providers` keys) and routing still allows L6 — tip suggests clearing or disabling frontier keys, setting routing no-frontier or a lower `max_tier_for_chat`, or adding needed hosts to `security.offline_allow_hosts` for intentional on-estate proxying. Quiet when offline_mode is off, no frontier creds resolve, or L6 is already unreachable by policy |
| doctor `audit_omit_client_ip` | Optional: when `security.audit.omit_client_ip` is true — tip that new audit rows store `[omitted]` instead of requester IPs while throttle/lockout in-memory counters still use the real IP |
| doctor `include_daari_headers` | Optional: when `server.include_daari_headers` is false — tip that clients will not see X-Daari-* cost/tier/budget/ratelimit headers while ledger and Prometheus stay unchanged (#2427) |
| doctor `decision_classifier_model` | Optional: when the classifier is enabled but `routing.decision_classifier.model` (default `nimble`) is missing. Empty `systemone.base_url` reads Ollama `/api/tags` and suggests `ollama pull`. A set base reads `GET {base}/v1/models` and does not suggest `ollama pull`. Quiet if that upstream is unreachable |

## Next

→ [Docker Compose](docker-compose.md)
