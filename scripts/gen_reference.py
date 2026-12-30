"""Generate API and config reference pages for the docs site (issue #114).

Run: python scripts/gen_reference.py [output_dir]

Writes config.md (every settings key with type/default/description, from the
pydantic model — always in sync with the code) and api.md (every HTTP route,
from the FastAPI OpenAPI schema).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from daari.config.settings import Settings


MAX_DEFAULT_CHARS = 140


def _plain(value: Any) -> Any:
    """Recursively replace nested pydantic models with plain dicts."""
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return type(value)(_plain(item) for item in value)
    return value


def format_default_value(value: Any) -> str:
    """Render a default as a readable, table-safe markdown cell."""
    text = repr(_plain(value))
    if len(text) > MAX_DEFAULT_CHARS:
        text = f"{text[:MAX_DEFAULT_CHARS].rstrip()}…"
    return f"`{text.replace('|', chr(92) + '|')}`"


def _default_repr(field: Any) -> str:
    if field.default_factory is not None:
        try:
            value = field.default_factory()
        except TypeError:
            return "—"
        if isinstance(value, BaseModel):
            return "*(section)*"
        return format_default_value(value)
    default = field.default
    if type(default).__name__ == "PydanticUndefinedType":
        return "*(required)*"
    if isinstance(default, BaseModel):
        return "*(section)*"
    return format_default_value(default)


def _type_repr(annotation: Any) -> str:
    text = getattr(annotation, "__name__", None) or str(annotation)
    return text.replace("typing.", "").replace("NoneType", "None")


def iter_config_rows(model: type[BaseModel], prefix: str = "") -> list[tuple[str, str, str, str]]:
    """Flatten nested settings models into (key, type, default, description) rows."""
    rows: list[tuple[str, str, str, str]] = []
    for name, field in model.model_fields.items():
        path = f"{prefix}.{name}" if prefix else name
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            rows.extend(iter_config_rows(annotation, path))
            continue
        rows.append(
            (path, _type_repr(annotation), _default_repr(field), field.description or "")
        )
    return rows


def render_config_reference() -> str:
    lines = [
        "# Configuration reference",
        "",
        "Generated from the pydantic settings model — do not edit by hand.",
        "",
        "Keys live in `~/.daari/config.yaml` (nested YAML), can be overridden per-project",
        "in `.daari.yaml`, and every key is also settable via environment variable:",
        "`DAARI_<SECTION>__<KEY>` (double underscore per nesting level).",
        "",
        "| Key | Type | Default | Description |",
        "|-----|------|---------|-------------|",
    ]
    for key, type_text, default, description in iter_config_rows(Settings):
        lines.append(f"| `{key}` | {type_text} | {default} | {description} |")
    lines.extend(
        [
            "",
            "Per-key and per-team `rpd` (requests per UTC day, `0` = unlimited) is not a "
            "`rate_limit.*` setting. Set it on the key or team (`daari keys create/update "
            "--rpd`, `daari keys team-create/update --rpd`). See "
            "[auth and keys](../guides/configuration/auth-and-keys.md).",
            "",
            "Per-key modality-family RPM/TPM (`chat` / `embeddings` / `images` / `audio` / "
            "`moderations` / `rerank` / `ocr` / `mcp` / `systemone` / `other`) is also not a "
            "`rate_limit.*` setting — "
            "store it on the virtual key as metadata `rate_families` (see auth-and-keys). "
            "Unset families keep global key rpm/tpm only (#1099).",
            "",
        ]
    )
    return "\n".join(lines)


def render_api_reference() -> str:
    from daari.server.app import create_app

    app = create_app(Settings())
    schema = app.openapi()
    lines = [
        "# HTTP API reference",
        "",
        "Generated from the FastAPI OpenAPI schema — do not edit by hand.",
        "",
        f"OpenAPI version: {schema.get('openapi', '?')} · daari gateway on `127.0.0.1:11435` by default.",
        "",
        "| Method | Path | Summary |",
        "|--------|------|---------|",
    ]
    for path, methods in sorted(schema.get("paths", {}).items()):
        for method, operation in sorted(methods.items()):
            summary = operation.get("summary") or operation.get("operationId", "")
            lines.append(f"| `{method.upper()}` | `{path}` | {summary} |")
    lines.extend(
        [
            "",
            "## Admin keys / teams inventory",
            "",
            "`GET /v1/daari/keys` and `GET /v1/daari/teams` (admin / master key) return "
            "redacted rows plus pagination metadata: query `limit` (default **100**, "
            "max **500**), `offset` (default **0**), and optional `team_id`. Response "
            "includes `total`, `has_more`, `limit`, and `offset`. Rows include "
            "`allowed_ips` (list of CIDR/address strings, or `null` when unrestricted). "
            "A caller pinned to a team who requests a different `team_id` receives "
            "**403**. Omitting `team_id` keeps the full inventory for an unscoped admin. "
            "Successful reads emit `admin.keys.list` / `admin.teams.list` audit events "
            "(`limit` / `offset` / `total` / `returned` / `team_id` — never secrets). "
            "`PATCH /v1/daari/keys/{key_id}` and `PATCH /v1/daari/teams/{team_id}` accept "
            '`{"allowed_ips": [...]}` (invalid CIDR → **400**; empty list or `null` '
            "clears to unrestricted) and audit `admin.keys.patch_ips` / "
            "`admin.teams.patch_ips`. `GET /v1/daari/audit` accepts the same optional "
            "`team_id` and returns only rows whose detail includes that id (`total` / "
            "`has_more` match the filtered set). `GET /v1/daari/events` records "
            "`admin.events.list` (actor, role, limit, team scope, returned count; event "
            "bodies are not copied).",
            "",
            "## Report rollups",
            "",
            "`GET /v1/daari/report` bounds its `clients` and `users` rollups the same "
            "way: query `clients_limit` / `users_limit` (default **100**, max **500**) "
            "and `clients_offset` / `users_offset` (default **0**). Rows sort by "
            "requests descending. The body carries `clients_total`, `clients_limit`, "
            "`clients_offset`, `clients_has_more` and the matching `users_*` fields so "
            "UIs can page; `teams` and `totals` are still computed from every row, not "
            "just the returned page. With `team_id`, totals count only that team's "
            "clients.",

"## Admin end-user inventory and overrides",
            "",
            "`GET /v1/daari/users` (admin / master key) pages every named end-user the "
            "usage ledger has seen across keys (OpenAI `user` / Anthropic "
            "`metadata.user_id`; unattributed `unknown` rows are skipped) with the same "
            "`limit` / `offset` / `total` / `has_more` conventions as keys and teams, "
            "plus optional `blocked=true|false` and `user_id` filters. Each row carries "
            "`requests`, `frontier_requests`, `local_requests`, `cache_hits`, "
            "`client_ids` (keys the user appeared on), `first_seen` / `last_seen` (UTC "
            "day), `spend.today_usd` / `spend.lifetime_usd` (priced like budget "
            "pre-checks), and the override fields `blocked`, `reason`, `user_usd_cap`, "
            "`override_updated_at`. Users with an override but no ledger rows "
            "(pre-emptive blocks) still appear with zero usage. Reads audit "
            "`admin.users.list`.",
            "",
            "`PATCH /v1/daari/users/{user_id}` accepts "
            '`{"blocked": true|false, "reason": "..."}` and/or `{"user_usd_cap": N}` '
            "(daily frontier USD across every key; `0` clears the override so the key's "
            "`user_daily_usd_cap` applies again). Missing both fields or a negative cap "
            "→ **400**. The response is the updated inventory row; writes audit "
            "`admin.users.block` / `admin.users.unblock` / `admin.users.cap` "
            "(`user_id`, `reason` / `user_usd_cap`).",
            "",
            "Enforcement runs on every inference facade that binds a user (chat "
            "completions, Responses, Messages, decisions, batch items, images, OCR, "
            "moderations, rerank, extractions) before any upstream call: a blocked user "
            'receives **403** `{"error": {"type": "end_user_blocked", "code": '
            '"end_user_blocked", "user_id": ..., "reason": ...}}` on every key; a user '
            "over their cap receives the existing **402** `budget_exceeded` shape with "
            '`scope: "user"`. Overrides live in the virtual-key store '
            "(`end_user_overrides`, SQLite and Postgres; `daari migrate` reports the "
            "table). CLI: `daari users list|block|unblock|cap`.",
            "",
            "## Request / event log",
            "",
            "`GET /v1/daari/events` (analyst / master, or a virtual key on the same "
            "read floor as other `/v1/daari` reads) lists newest-first gateway events "
            "when `observability.request_log.backend=postgres`. Query `limit` (default "
            "**100**, max **1000**), `offset`, or exclusive `cursor` (event id), plus "
            "optional `team_id`, `key_id`, and `kind` (event name). JSONL-only installs "
            "return **501**. `daari events list` reads the same store (`--team`, `--kind`, "
            "`--limit`, `--cursor`).",
            "",
            "## Caller budget status",
            "",
            "`GET /v1/budget` returns the calling key's enforced budget windows as "
            "`{\"windows\": [...]}`. Each row has `window`, `quota` (`usd` or `requests`), "
            "`scope` (`key`, `team`, or `app_group`), `spend`, `limit`, `remaining`, "
            "`reset_at` (ISO 8601 UTC; `null` for lifetime windows), and `state` "
            "(`ok`, `soft` past `frontier.soft_budget_ratio`, or `exceeded`). "
            "The route stays available after a budget is exceeded, consumes no request "
            "quota, and writes no usage row. Callers without windows get an empty list. "
            "A degraded ledger adds `degraded: true` and `degrade_mode`.",
            "",
            "## Key lockouts",
            "",
            "`GET /v1/daari/lockouts` (analyst / admin / master) lists currently locked "
            "key prefixes as `{prefix, expires_in_seconds}` and records "
            "`admin.lockouts.list` (returned count and prefixes; no secrets). "
            "`POST /v1/daari/keys/unlock` remains admin-only. `daari keys lockouts` "
            "prints the same inventory.",
            "",
            "## Config editor ownership",
            "",
            "`GET` / `PATCH /v1/daari/config` (when `observability.config_editor` is on) "
            "expose per-field `ownership` (`source` / `editable` / `diverged`) for the "
            "safe subset, including `routing.decision_classifier.*`, "
            "`routing.compact_to_fit.*`, `routing.signal_overrides` (full list "
            "replacement), `routing.virtual_models` (full map replacement), "
            "`routing.virtual_model_latency_slo_ms` (full map replacement; keys must "
            "exist in `virtual_models`; ignored by selection in ordered mode), "
            "`routing.baggage_to_tags`, "
            "`systemone.base_url`, "
            "`observability.structured_json_logs`, "
            "`observability.team_metrics`, "
            "`observability.otel_include_request_tags`, "
            "`guardrails.log_blocked_content`, "
            "`security.offline_mode`, `security.offline_allow_hosts`, and MCP knobs "
            "(`integrations.mcp_oauth.local_as` / `protected_resource`, "
            "`integrations.mcp_aggregate_egress.enabled`, "
            "`integrations.mcp_registry.enabled`, "
            "`integrations.mcp_policy.require_key_access_defined`, "
            "`integrations.mcp_servers` as `{id, rpm, tpm}` ceiling rows). Secrets such as "
            "`integrations.mcp_oauth.signing_secret`, `security.at_rest_key`, and MCP "
            "server tokens stay non-editable and are omitted from the payload.",
            "",
            "**Auth:** With SSO off and a master key set, `PATCH` (and other admin "
            "surfaces) require the master key — virtual keys get **403**. `GET` keeps "
            "viewer-style read access for virtual keys (safe subset only). With SSO on, "
            "role gates apply (`analyst` for GET, `admin_min_role` for PATCH). With no "
            "master key (sandbox hatch), writes stay open; `daari doctor` warns that the "
            "config editor is ungoverned.",
            "",
            "## Config reload",
            "",
            "`POST /v1/daari/reload-config` (admin / master key; same gate as "
            "`PATCH /v1/daari/config` and `reload-caches`) re-reads `~/.daari/config.yaml` "
            "(plus profile and `DAARI_*` env layers) without a restart. The safe live-tune "
            "subset above is applied in place and listed in `changed_keys`; any other key "
            "that differs on disk (listen bind, TLS, backends, stores, …) is left untouched "
            "and listed in `requires_restart`. Response: `{ok, trigger, path, changed_keys, "
            "requires_restart}`. Invalid YAML, a failed `secret://` ref, or a value the "
            "schema rejects returns **400** and keeps the previous settings. A successful "
            "reload clears runtime-only overrides from earlier ephemeral `PATCH` calls "
            "(the file wins) and records a `config.reload` audit row. On Unix, `SIGHUP` to "
            "the `daari serve` process triggers the same path (`server.sighup_reload`, "
            "default on; no-op on Windows). In-flight requests are never dropped.",
            "",
            "## Traces compact_to_fit",
            "",
            "`GET /v1/daari/traces` and `GET /v1/daari/traces/{trace_id}` include a "
            "`compact_to_fit` step with `tokens_before` / `tokens_after` when a "
            "compact-to-fit trim actually ran (no step when the message count is "
            "unchanged). Clients that skip `X-Daari-Meta` still see those FinOps "
            "fields on the trace.",
            "",
            "## Responses stream resume",
            "",
            "`GET /v1/responses/{response_id}` accepts query parameters:",
            "",
            "- `stream` — when `true`, replay stored terminal output as Responses SSE "
            "with contiguous `sequence_number` (from 0) on every non-keepalive event",
            "- `starting_after` — skip events with sequence ≤ this value "
            "(past-the-end resume is an empty stream)",
            "",
            "When `starting_after` is omitted, a non-negative integer `Last-Event-ID` "
            "header is treated the same way (invalid/negative values are ignored → "
            "resume from 0); an explicit query param wins over the header.",
            "",
            "Non-terminal (in-flight / `queued`) responses return **409** when "
            "`stream=true`. Plain GET (no `stream`) remains JSON.",
            "",
            "## Supported endpoints on model cards",
            "",
            "Cards from `GET /v1/models` and `GET /v1/models/{model_id}` (OpenAI and "
            "Anthropic shapes) carry `supported_endpoints`, the daari routes that serve "
            "that model. Chat models list `/v1/chat/completions`, `/v1/messages`, and "
            "`/v1/responses`. Embedding, transcription, speech, rerank, decision, and "
            "extraction models list only their own routes; local decision models serve "
            "both `/v1/decisions` and `/v1/extractions`. `gpt-6-luna` lists the chat "
            "routes plus `/v1/decisions`, and the virtual `daari` model adds "
            "`/v1/embeddings`. The field is omitted when no route is known, for example "
            "on unknown ids, Live catalog entries, and retired models.",
            "",
            "## Decisions",
            "",
            "`POST /v1/decisions` accepts the OpenAI Decisions GA shape: optional top-level "
            "`input_json` (or `input_json` content parts inside `input`), per-question "
            "`instructions` as a string or content-part array (including images), and up to "
            "**400** questions per request. Local catalog models fold structured evidence "
            "into systemone `state`/`images`; `gpt-6-luna` forwards the GA payload to the "
            "frontier. Frontier billing is input-only with shared-input cache discounts "
            "($0.10/1M input, $0.01/1M cached). Honors `Idempotency-Key`.",
            "",
            "`questions` may also be an object keyed by question name (OpenRouter "
            "Decisions v1 shape, where `state` can stand in for `input`); answers then "
            "come back keyed by those same names. Supported types are `predicate`, `noul`, "
            "`choice`, `score`, `multi_choice`, `box`, and the `extract_*` / "
            "`multi_extract_*` family (`extract_string` is accepted as `extract_text`). "
            "Mixed judgment and extraction runs as one upstream call and bills one ledger "
            "row. Unknown types return **400**. Map requests to an OpenRouter L6 slot use "
            "the keyed v1 body; other L6 slots receive the equivalent list.",
            "",
            "## Extractions",
            "",
            "`POST /v1/extractions` is the OpenRouter Extractions twin (`fields` instead of "
            "`questions`). Allowed top-level keys: `model`, `state`, `fields` (required, ≥1), "
            "optional `assets` / `reference_date` / `provider` / `user` / `session_id` / "
            "`trace`. Unknown top-level keys and unknown field types return **400**. Local "
            "catalog models run on-box via systemone `/v1/extractions` (`daari_meta.tier=local`, "
            "`cost_usd=0`); known frontier extraction slugs (for example `cloudflare/clairic`) "
            "forward to L6 (OpenRouter `/api/alpha/extractions` when the slot is OpenRouter) "
            "and ledger spend from upstream `usage`.",
            "",
            "## Systemone",
            "",
            "`POST /v1/systemone` proxies Ollama decision models. The body accepts optional "
            "`images` (list of base64 strings, Ollama 0.35.1+ Clef multimodal) forwarded "
            "verbatim when present; omit the field for text-only scoring. Honors "
            "`Idempotency-Key` with the same replay / 409 conflict / in-flight wait "
            "semantics as `POST /v1/decisions`.",
            "",
        ]
    )
    return "\n".join(lines)


def main(output_dir: str | None = None) -> None:
    out = Path(output_dir or "docs/developer/reference")
    out.mkdir(parents=True, exist_ok=True)
    config_path = out / "config.md"
    api_path = out / "http-api.md"
    config_path.write_text(render_config_reference(), encoding="utf-8")
    api_path.write_text(render_api_reference(), encoding="utf-8")
    print(f"Wrote {config_path} and {api_path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
