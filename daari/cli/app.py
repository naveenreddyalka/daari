from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import typer
import uvicorn
import httpx
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from daari.cli.setup_actions import (
    apply_all_setups,
    apply_chatgpt_desktop_setup,
    apply_codex_setup,
    apply_gemini_cli_setup,
    apply_opencode_setup,
    apply_claude_code_setup,
    apply_claude_desktop_setup,
    apply_cursor_setup,
    apply_intellij_setup,
    apply_vscode_setup,
)
from daari.config.settings import Settings, get_settings
from daari.enterprise.client import OrgLearningClient
from daari.enterprise.service import create_org_cache_app
from daari.server.app import create_app
from daari.setup.context import clear_context_caches
from daari.setup.daemon import ensure_local_daemon
from daari.setup.doctor import doctor_exit_code, run_doctor
from daari.setup.models import setup_models_interactive
from daari.setup.onboard import OnboardReport, run_onboard
from daari.setup.openai_compat import setup_frontier_key_hint, setup_openai_compat
from daari.setup.tunnel import (
    parse_cloudflared_tunnel_url,
    wait_for_tunnel_health,
)
from daari.setup.service import (
    ServiceCommandError,
    ServiceNotInstalledError,
    UnsupportedPlatformError,
    install_service,
    restart_service,
    service_status,
    uninstall_service,
)
from daari.setup.wizard import run_setup_wizard

app = typer.Typer(
    name="daari",
    help="Local-first execution router — cache before cloud.",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        from daari import __version__

        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show package version and exit.",
    ),
) -> None:
    """Local-first execution router — cache before cloud."""


setup_app = typer.Typer(help="Configure client integrations.")
models_app = typer.Typer(help="Manage configured Ollama models.")
context_app = typer.Typer(help="Manage daari caches and context.")
org_cache_app = typer.Typer(help="Run org shared-cache service.")
org_learning_app = typer.Typer(help="Inspect enterprise org-learning aggregates.")
web_ui_app = typer.Typer(help="Serve local daari stats dashboard.")
project_app = typer.Typer(help="Manage per-project .daari.yaml profiles.")
keys_app = typer.Typer(help="Virtual API keys — per-key budgets, RPM, tier caps.")
users_app = typer.Typer(help="End-users seen on shared keys — inventory, block, USD cap.")
spend_app = typer.Typer(help="Per-request spend rows for finance chargeback.")
audit_app = typer.Typer(help="Read and export the local admin audit log.")
events_app = typer.Typer(help="List gateway request/event log rows.")
backup_app = typer.Typer(help="Full-state backup and restore of durable stores.")
config_app = typer.Typer(help="Validate daari.yaml before restart.")
alerts_app = typer.Typer(help="Operator webhook secrets and alert settings.")
enterprise_app = typer.Typer(help="Enterprise fleet bootstrap and policy sync.")
anthropic_app = typer.Typer(help="Anthropic user-profile enforcement sync.")
service_app = typer.Typer(help="User-level stay-up service (systemd / launchd).")
route_app = typer.Typer(help="Inspect routing without sending a generation.")
app_groups_app = typer.Typer(help="App groups — shared budgets and usage across keys/teams.")
skills_app = typer.Typer(help="List local skills that will be prepended to the system prompt.")
app.add_typer(setup_app, name="setup")
app.add_typer(models_app, name="models")
app.add_typer(service_app, name="service")
app.add_typer(context_app, name="context")
app.add_typer(org_cache_app, name="org-cache")
app.add_typer(org_learning_app, name="org-learning")
app.add_typer(web_ui_app, name="web-ui")
app.add_typer(project_app, name="project")
app.add_typer(keys_app, name="keys")
app.add_typer(users_app, name="users")
app.add_typer(audit_app, name="audit")
app.add_typer(events_app, name="events")
app.add_typer(backup_app, name="backup")
app.add_typer(config_app, name="config")
app.add_typer(spend_app, name="spend")
app.add_typer(alerts_app, name="alerts")
app.add_typer(route_app, name="route")
app.add_typer(app_groups_app, name="app-groups")
app.add_typer(skills_app, name="skills")


def _skills_list() -> None:
    """Print discovered ~/.daari/skills entries using the loader's discovery rules."""
    from daari.skills.catalog import iter_local_skills

    skills = list(iter_local_skills())
    if not skills:
        typer.echo(
            "No skills found in ~/.daari/skills (flat *.md files or */SKILL.md packages)."
        )
        return
    for skill in skills:
        kind = "flat" if skill.source == "flat" else "package"
        path = skill.path
        display = str(path) if path is not None else skill.id
        typer.echo(f"{skill.name}\t{kind}\t{display}")


@skills_app.command("list")
def skills_list() -> None:
    """List discovered skill titles, kind (flat|package), and source path."""
    _skills_list()


@skills_app.command("ls")
def skills_ls() -> None:
    """Alias of `daari skills list`."""
    _skills_list()


def parse_rate_family_flag(raw: str) -> tuple[str, dict[str, int]]:
    """Parse ``name:rpm`` or ``name:rpm:tpm`` for ``--rate-family`` (#1099)."""
    text = str(raw or "").strip()
    parts = text.split(":")
    if len(parts) not in (2, 3) or not parts[0].strip():
        raise ValueError(f"invalid --rate-family {raw!r}; expected name:rpm or name:rpm:tpm")
    name = parts[0].strip().lower()
    from daari.auth.rate_families import RATE_FAMILIES

    if name not in RATE_FAMILIES:
        raise ValueError(
            f"unknown rate family {name!r}; choose from {', '.join(sorted(RATE_FAMILIES))}"
        )
    try:
        rpm = max(0, int(parts[1]))
        tpm = max(0, int(parts[2])) if len(parts) == 3 else 0
    except ValueError as exc:
        raise ValueError(f"invalid --rate-family {raw!r}; rpm/tpm must be integers") from exc
    entry: dict[str, int] = {}
    if rpm:
        entry["rpm"] = rpm
    if tpm:
        entry["tpm"] = tpm
    if not entry:
        raise ValueError(f"--rate-family {raw!r} needs a positive rpm and/or tpm")
    return name, entry


def _validated_guardrail_profile(raw: str | None, settings: Settings) -> str | None:
    """Fail loudly when --guardrail-profile names an undeclared profile (#1548)."""
    if raw is None:
        return None
    from daari.gateway.guardrails import validate_profile_name

    try:
        return validate_profile_name(raw, settings)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc


@keys_app.command("create")
def keys_create(
    name: str = typer.Argument(..., help="Human label for the key"),
    daily_budget: float = typer.Option(0.0, "--daily-budget", help="Daily USD cap (0=unlimited)"),
    monthly_budget: float = typer.Option(
        0.0, "--monthly-budget", help="Monthly USD cap (0=unlimited)"
    ),
    rpm: int = typer.Option(0, "--rpm", help="Requests per minute (0=unlimited)"),
    tpm: int = typer.Option(0, "--tpm", help="Tokens per minute (0=unlimited)"),
    rpd: int = typer.Option(0, "--rpd", help="Requests per UTC day (0=unlimited)"),
    tpd: int = typer.Option(0, "--tpd", help="Tokens per UTC day (0=unlimited)"),
    tier_cap: str | None = typer.Option(None, "--tier-cap", help="L3|L4|L5"),
    client_id: str | None = typer.Option(None, "--client-id", help="Ledger attribution id"),
    team: str | None = typer.Option(None, "--team", help="Team that inherits and tightens caps"),
    window: list[str] = typer.Option(
        [],
        "--window",
        help="Extra duration=max_usd window (e.g. 7d=5). Repeatable.",
    ),
    window_requests: list[str] = typer.Option(
        [],
        "--window-requests",
        help="Request-count cap duration=max_requests (e.g. 1d=5000). Repeatable.",
    ),
    mcp_allow: list[str] = typer.Option(
        [],
        "--mcp-allow",
        help="MCP tool the key may call (glob, e.g. mcp_*). Repeatable; empty = all.",
    ),
    mcp_deny: list[str] = typer.Option(
        [],
        "--mcp-deny",
        help="MCP tool the key may never call (glob). Repeatable; deny wins.",
    ),
    mcp_server_allow: list[str] = typer.Option(
        [],
        "--mcp-server-allow",
        help="MCP egress server id the key may reach (glob). Repeatable; empty = all.",
    ),
    mcp_server_deny: list[str] = typer.Option(
        [],
        "--mcp-server-deny",
        help="MCP egress server id the key may never reach. Repeatable; deny wins.",
    ),
    mcp_client_allow: list[str] = typer.Option(
        [],
        "--mcp-client-allow",
        help="MCP client identity the key may accept (glob). Repeatable; empty = all.",
    ),
    mcp_client_deny: list[str] = typer.Option(
        [],
        "--mcp-client-deny",
        help="MCP client identity the key may never accept. Repeatable; deny wins.",
    ),
    mcp_server_tools: list[str] = typer.Option(
        [],
        "--mcp-server-tools",
        help=(
            "Per-server tool allowlist: <server_id>=<tool>,<tool> (globs ok). "
            "Repeatable; '<server_id>=' grants no tools (fail closed)."
        ),
    ),
    expires: str | None = typer.Option(
        None,
        "--expires",
        help="Expiry: 30d, 12h, 45m, ISO-8601, or never (default).",
    ),
    user_daily_cap: float = typer.Option(
        0.0,
        "--user-daily-cap",
        help="Per end-user daily L6 USD cap on this shared key (0=unlimited)",
    ),
    user_rpd: int = typer.Option(
        0,
        "--user-rpd",
        help="Per end-user requests per UTC day on this shared key (0=unlimited)",
    ),
    user_tpd: int = typer.Option(
        0,
        "--user-tpd",
        help="Per end-user tokens per UTC day on this shared key (0=unlimited)",
    ),
    region_pin: str | None = typer.Option(
        None,
        "--region-pin",
        help="Restrict L6 to providers declaring this region (e.g. us, eu).",
    ),
    allowed_model: list[str] = typer.Option(
        [],
        "--allowed-model",
        help="Model name or glob this key may call (e.g. claude-*). Repeatable.",
    ),
    model_group: list[str] = typer.Option(
        [],
        "--model-group",
        help="Named model group from settings.model_groups. Repeatable.",
    ),
    cache_scope: str = typer.Option(
        "global",
        "--cache-scope",
        help="Cache isolation: global (org-shared), team, or key.",
    ),
    priority: str = typer.Option(
        "normal",
        "--priority",
        help="Admission priority at the in-flight gate: high, normal, or low.",
    ),
    max_in_flight: int = typer.Option(
        0,
        "--max-in-flight",
        help="Per-key in-flight concurrency cap (0=unlimited).",
    ),
    allowed_ip: list[str] = typer.Option(
        [],
        "--allowed-ip",
        help="Client IPv4/IPv6 address or CIDR this key may use. Repeatable (#2144).",
    ),
    rate_family: list[str] = typer.Option(
        [],
        "--rate-family",
        help="Modality family ceiling as name:rpm or name:rpm:tpm (e.g. images:10). Repeatable.",
    ),
    guardrail_profile: str | None = typer.Option(
        None,
        "--guardrail-profile",
        help="Named guardrails.profiles entry for this key (overrides the team's) (#1548).",
    ),
    creator_user_id: str | None = typer.Option(
        None,
        "--creator-user-id",
        help="Creator subject/user ID recorded on the key for audit (#2531). Defaults to $USER.",
    ),
) -> None:
    """Create a virtual API key (issue #111). Plaintext shown once."""
    from daari.auth.budgets import coalesce_windows, parse_window_flag, parse_window_requests_flag
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.auth.virtual_keys import coerce_priority, expiry_from, normalize_cache_scope

    settings = get_settings()
    profile_name = _validated_guardrail_profile(guardrail_profile, settings)
    store = virtual_key_store_from_settings(settings)
    try:
        extra = coalesce_windows(
            [parse_window_flag(item) for item in window]
            + [parse_window_requests_flag(item) for item in window_requests]
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    metadata: dict | None = None
    server_tools_meta: dict[str, list[str]] = {}
    for item in mcp_server_tools:
        server_id, sep, tools = item.partition("=")
        server_id = server_id.strip()
        if not sep or not server_id:
            typer.echo(
                f"--mcp-server-tools expects <server_id>=<tool>,<tool>; got {item!r}", err=True
            )
            raise typer.Exit(code=1)
        server_tools_meta[server_id] = [t.strip() for t in tools.split(",") if t.strip()]
    if (
        mcp_allow
        or mcp_deny
        or mcp_server_allow
        or mcp_server_deny
        or mcp_client_allow
        or mcp_client_deny
        or server_tools_meta
    ):
        mcp_meta: dict = {}
        if mcp_allow or mcp_deny:
            mcp_meta["allow"] = list(mcp_allow)
            mcp_meta["deny"] = list(mcp_deny)
        if mcp_server_allow or mcp_server_deny:
            mcp_meta["servers"] = {
                "allow": list(mcp_server_allow),
                "deny": list(mcp_server_deny),
            }
        if mcp_client_allow or mcp_client_deny:
            mcp_meta["clients"] = {
                "allow": list(mcp_client_allow),
                "deny": list(mcp_client_deny),
            }
        if server_tools_meta:
            mcp_meta["server_tools"] = server_tools_meta
        metadata = {"mcp": mcp_meta}
    if rate_family:
        families: dict[str, dict[str, int]] = {}
        try:
            for item in rate_family:
                fam_name, entry = parse_rate_family_flag(item)
                families[fam_name] = entry
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        metadata = dict(metadata or {})
        metadata["rate_families"] = families
    if profile_name:
        metadata = dict(metadata or {})
        metadata["guardrail_profile"] = profile_name
    try:
        expires_at = expiry_from(expires)
        scope = normalize_cache_scope(cache_scope)
        prio = coerce_priority(priority)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    try:
        created = store.create(
            name,
            daily_budget_usd=daily_budget,
            monthly_budget_usd=monthly_budget,
            rpm=rpm,
            tpm=tpm,
            rpd=rpd,
            tpd=tpd,
            tier_cap=tier_cap,
            client_id=client_id,
            team=team,
            budget_windows=list(extra) or None,
            metadata=metadata,
            expires_at=expires_at,
            user_daily_usd_cap=user_daily_cap,
            user_rpd=user_rpd,
            user_tpd=user_tpd,
            region_pin=region_pin,
            allowed_models=allowed_model or None,
            model_groups=model_group or None,
            cache_scope=scope,
            priority=prio,
            max_in_flight=max_in_flight,
            allowed_ips=allowed_ip or None,
            creator_user_id=(creator_user_id or "").strip() or os.environ.get("USER") or "cli",
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"key_id: {created.key.key_id}")
    typer.echo(f"name:   {created.key.name}")
    typer.echo(f"prefix: {created.key.prefix}…")
    typer.echo(f"expires: {created.key.expires_at or 'never'}")
    if created.key.region_pin:
        typer.echo(f"region:  {created.key.region_pin}")
    if created.key.allowed_models:
        typer.echo(f"models:  {', '.join(created.key.allowed_models)}")
    if created.key.model_groups:
        typer.echo(f"groups:  {', '.join(created.key.model_groups)}")
    if created.key.allowed_ips:
        typer.echo(f"allowed_ips: {', '.join(created.key.allowed_ips)}")
    typer.echo(f"cache_scope: {created.key.cache_scope}")
    typer.echo(f"priority: {created.key.priority}")
    typer.echo(f"max_in_flight: {created.key.max_in_flight}")
    if profile_name:
        typer.echo(f"guardrail_profile: {profile_name}")
    typer.echo("")
    typer.echo("Store this token now — it will not be shown again:")
    typer.echo(created.plaintext)

    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="keys.create",
        detail={
            "key_id": created.key.key_id,
            "name": created.key.name,
            "prefix": created.key.prefix,
            "region_pin": created.key.region_pin,
            "allowed_models": list(created.key.allowed_models)
            if created.key.allowed_models is not None
            else None,
            "model_groups": list(created.key.model_groups)
            if created.key.model_groups is not None
            else None,
        },
    )


@keys_app.command("update")
def keys_update(
    key_id: str = typer.Argument(..., help="key_id from `daari keys list`"),
    allowed_model: list[str] = typer.Option(
        [],
        "--allowed-model",
        help="Replace the key allowlist with these names or globs. Repeatable.",
    ),
    model_group: list[str] = typer.Option(
        [],
        "--model-group",
        help="Replace named model groups on the key. Repeatable.",
    ),
    rpd: int | None = typer.Option(
        None, "--rpd", help="Requests per UTC day (0=unlimited). Omit to leave unchanged."
    ),
    user_rpd: int | None = typer.Option(
        None,
        "--user-rpd",
        help="Per end-user requests/UTC day (0=unlimited). Omit to leave unchanged.",
    ),
    tpd: int | None = typer.Option(
        None, "--tpd", help="Tokens per UTC day (0=unlimited). Omit to leave unchanged."
    ),
    user_tpd: int | None = typer.Option(
        None,
        "--user-tpd",
        help="Per end-user tokens/UTC day (0=unlimited). Omit to leave unchanged.",
    ),
    signal_override: list[str] = typer.Option(
        [],
        "--signal-override",
        help=(
            "Replace key signal_overrides with these JSON rule objects "
            "(same shape as routing.signal_overrides). Repeatable (#2050)."
        ),
    ),
    allowed_ip: list[str] = typer.Option(
        [],
        "--allowed-ip",
        help="Replace the key client IP/CIDR allowlist. Repeatable (#2144).",
    ),
    guardrail_profile: str | None = typer.Option(
        None,
        "--guardrail-profile",
        help="Bind a guardrails.profiles name to this key; empty string clears (#1548).",
    ),
) -> None:
    """Update a virtual key's model allowlist (#708) or daily request/token caps."""
    import json
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.auth.virtual_keys import _UNSET
    from daari.router.signals import coerce_signal_overrides, encode_signal_overrides

    if (
        rpd is None
        and user_rpd is None
        and tpd is None
        and user_tpd is None
        and not allowed_model
        and not model_group
        and not signal_override
        and not allowed_ip
        and guardrail_profile is None
    ):
        typer.echo(
            "pass --rpd, --user-rpd, --tpd, --user-tpd, --allowed-model,"
            " --model-group, --signal-override, --allowed-ip, and/or --guardrail-profile",
            err=True,
        )
        raise typer.Exit(code=1)
    settings = get_settings()
    profile_name = _validated_guardrail_profile(guardrail_profile, settings)
    store = virtual_key_store_from_settings(settings)
    if guardrail_profile is not None and not store.update_guardrail_profile(key_id, profile_name):
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    if rpd is not None and not store.update_rpd(key_id, rpd):
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    if user_rpd is not None and not store.update_user_rpd(key_id, user_rpd):
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    if tpd is not None and not store.update_tpd(key_id, tpd):
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    if user_tpd is not None and not store.update_user_tpd(key_id, user_tpd):
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    if allowed_model or model_group:
        updated = store.update_model_access(
            key_id,
            allowed_models=allowed_model if allowed_model else _UNSET,
            model_groups=model_group if model_group else _UNSET,
        )
        if not updated:
            typer.echo(f"No active key {key_id}", err=True)
            raise typer.Exit(code=1)
    if signal_override:
        try:
            rules = []
            for raw in signal_override:
                rules.append(json.loads(raw))
            coerce_signal_overrides(rules)
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            typer.echo(f"invalid --signal-override: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        if not store.update_signal_overrides(key_id, rules):
            typer.echo(f"No active key {key_id}", err=True)
            raise typer.Exit(code=1)
    if allowed_ip:
        try:
            updated_ips = store.update_ip_access(key_id, allowed_ips=allowed_ip)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        if not updated_ips:
            typer.echo(f"No active key {key_id}", err=True)
            raise typer.Exit(code=1)
    key = next((item for item in store.list() if item.key_id == key_id), None)
    typer.echo(f"key_id: {key_id}")
    if key is not None and rpd is not None:
        typer.echo(f"rpd:    {key.rpd}")
    if key is not None and user_rpd is not None:
        typer.echo(f"user_rpd: {key.user_rpd}")
    if key is not None and tpd is not None:
        typer.echo(f"tpd:    {key.tpd}")
    if key is not None and user_tpd is not None:
        typer.echo(f"user_tpd: {key.user_tpd}")
    if key is not None and key.allowed_models is not None:
        typer.echo(f"models: {', '.join(key.allowed_models)}")
    if key is not None and key.model_groups is not None:
        typer.echo(f"groups: {', '.join(key.model_groups)}")
    if key is not None and key.signal_overrides:
        typer.echo(f"signal_overrides: {len(key.signal_overrides)}")
    if key is not None and key.allowed_ips is not None:
        typer.echo(f"allowed_ips: {', '.join(key.allowed_ips)}")
    if key is not None and guardrail_profile is not None:
        typer.echo(f"guardrail_profile: {(key.metadata or {}).get('guardrail_profile') or '-'}")
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="keys.update",
        detail={
            "key_id": key_id,
            "allowed_models": list(key.allowed_models) if key and key.allowed_models else None,
            "model_groups": list(key.model_groups) if key and key.model_groups else None,
            "signal_overrides": encode_signal_overrides(key.signal_overrides)
            if key and key.signal_overrides
            else None,
            "allowed_ips": list(key.allowed_ips) if key and key.allowed_ips else None,
        },
    )


@keys_app.command("list")
def keys_list(
    status: str | None = typer.Option(
        None,
        "--status",
        help="Filter: active | expired | revoked",
    ),
    idle_days: int | None = typer.Option(
        None,
        "--idle-days",
        help="Keys unused for N days (or never used)",
    ),
) -> None:
    """List virtual keys (prefixes only — never plaintext)."""
    from daari.auth.budgets import budget_status
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.auth.virtual_keys import effective_cache_scope, filter_virtual_keys
    from daari.observability.usage import UsageLedger

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        keys = filter_virtual_keys(store.list(), status=status, idle_days=idle_days)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    if not keys:
        typer.echo("No virtual keys.")
        return
    ledger = UsageLedger(settings.usage.path, enabled=settings.usage.enabled)
    typer.echo(
        f"{'key_id':<18} {'name':<16} {'prefix':<12} {'rpm':>5} {'tpm':>7} {'rpd':>5} "
        f"{'mif':>4} {'tier':<4} {'scope':<6} {'prio':<6} {'expires':<25} "
        f"{'last_used':<25} {'grace_until':<25} status"
    )
    for key in keys:
        team = store.get_team(key.team_id) if key.team_id else None
        scope = effective_cache_scope(
            key.cache_scope, team.cache_scope if team is not None else None
        )
        typer.echo(
            f"{key.key_id:<18} {key.name:<16} {key.prefix + '…':<12} {key.rpm:>5} "
            f"{key.tpm:>7} {key.rpd:>5} {int(key.max_in_flight or 0):>4} "
            f"{(key.tier_cap or '-'):<4} {scope:<6} "
            f"{key.priority:<6} {(key.expires_at or 'never'):<25} "
            f"{(key.last_used_at or 'never'):<25} "
            f"{(key.previous_expires_at or '-'):<25} {key.status()}"
        )
        client_id = key.client_id or key.key_id
        team_ids = store.team_client_ids(team.team_id) if team is not None else []
        if not ledger.enabled:
            continue
        try:
            statuses = budget_status(
                key,
                team,
                ledger,
                client_id=client_id,
                team_client_ids=team_ids,
            )
        except Exception:
            continue
        if not statuses:
            continue
        parts: list[str] = []
        for status in statuses:
            label = status.window.duration
            if status.quota == "requests":
                soft = ""
                soft_ratio = float(
                    getattr(getattr(settings, "frontier", None), "soft_budget_ratio", 0.8) or 0.0
                )
                if status.in_soft_band(soft_ratio):
                    soft = " soft"
                parts.append(f"req {int(status.spend)}/{int(status.limit)}{soft} ({label})")
            else:
                parts.append(f"${status.spend:.2f}/${status.limit:.2f} ({label})")
        typer.echo(f"  budget: {', '.join(parts)}")


@keys_app.command("show")
def keys_show(key_id: str = typer.Argument(..., help="key_id from `daari keys list`")) -> None:
    """Show one virtual key, including active temporary budget boosts (#936)."""
    from daari.auth.budgets import active_budget_boosts, budget_status
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.observability.usage import UsageLedger

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    key = store.get_key(key_id) if hasattr(store, "get_key") else None
    if key is None:
        key = next((item for item in store.list() if item.key_id == key_id), None)
    if key is None:
        typer.echo(f"No key {key_id}", err=True)
        raise typer.Exit(code=1)
    team = store.get_team(key.team_id) if key.team_id else None
    typer.echo(f"key_id:  {key.key_id}")
    typer.echo(f"name:    {key.name}")
    typer.echo(f"prefix:  {key.prefix}…")
    typer.echo(f"status:  {key.status()}")
    typer.echo(f"last_used: {key.last_used_at or 'never'}")
    typer.echo(f"team:    {key.team_name or key.team_id or '-'}")
    typer.echo(f"max_in_flight: {int(getattr(key, 'max_in_flight', 0) or 0)}")
    mcp_meta = (key.metadata or {}).get("mcp") if isinstance(key.metadata, dict) else None
    if isinstance(mcp_meta, dict):
        allow = mcp_meta.get("allow") or []
        deny = mcp_meta.get("deny") or []
        if allow or deny:
            typer.echo(f"mcp tools: allow={allow or '-'} deny={deny or '-'}")
        servers = mcp_meta.get("servers") if isinstance(mcp_meta.get("servers"), dict) else {}
        s_allow = (servers or {}).get("allow") or []
        s_deny = (servers or {}).get("deny") or []
        if s_allow or s_deny:
            typer.echo(f"mcp servers: allow={s_allow or '-'} deny={s_deny or '-'}")
        clients = mcp_meta.get("clients") if isinstance(mcp_meta.get("clients"), dict) else {}
        c_allow = (clients or {}).get("allow") or []
        c_deny = (clients or {}).get("deny") or []
        if c_allow or c_deny:
            typer.echo(f"mcp clients: allow={c_allow or '-'} deny={c_deny or '-'}")
        server_tools = mcp_meta.get("server_tools")
        if isinstance(server_tools, dict) and server_tools:
            rendered = " ".join(
                f"{sid}={','.join(tools) if tools else '(none)'}"
                for sid, tools in server_tools.items()
                if isinstance(tools, list)
            )
            typer.echo(f"mcp server tools: {rendered}")
    windows = key.budget_windows or ()
    if windows:
        parts = []
        for window in windows:
            bit = f"{window.duration}=${window.max_usd:.2f}"
            if window.max_requests:
                bit += f"/req={window.max_requests}"
            parts.append(bit)
        typer.echo(f"windows: {', '.join(parts)}")
    boosts = active_budget_boosts(key.metadata)
    if boosts:
        typer.echo("boosts:")
        for boost in boosts:
            usd = float(boost.get("usd") or 0)
            reqs = int(boost.get("requests") or 0)
            typer.echo(
                f"  - id={boost.get('id')} usd=+{usd:.2f} requests=+{reqs} until={boost.get('until')}"
            )
    else:
        typer.echo("boosts:  (none)")
    ledger = UsageLedger(settings.usage.path, enabled=settings.usage.enabled)
    if ledger.enabled:
        client_id = key.client_id or key.key_id
        team_ids = store.team_client_ids(team.team_id) if team is not None else []
        try:
            statuses = budget_status(
                key, team, ledger, client_id=client_id, team_client_ids=team_ids
            )
        except Exception:
            statuses = []
        for status in statuses:
            if status.quota == "requests":
                typer.echo(
                    f"  spend:  req {int(status.spend)}/{int(status.limit)} ({status.window.duration})"
                )
            else:
                typer.echo(
                    f"  spend:  ${status.spend:.2f}/${status.limit:.2f} ({status.window.duration})"
                )


@keys_app.command("budget-boost")
def keys_budget_boost(
    key_id: str = typer.Argument(..., help="key_id from `daari keys list`"),
    usd: float = typer.Option(0.0, "--usd", help="Temporary USD increase on active windows"),
    requests: int = typer.Option(0, "--requests", help="Temporary request-quota increase"),
    until: str = typer.Option(
        ..., "--until", help="ISO-8601 expiry (UTC); evaluated at check time"
    ),
) -> None:
    """Grant an audited, auto-expiring temporary budget increase (#936)."""
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        boost = store.grant_budget_boost(key_id, usd=usd, requests=requests, until=until)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if boost is None:
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"key_id: {key_id}")
    typer.echo(f"boost:  id={boost['id']} usd=+{boost['usd']:.2f} until={boost['until']}")
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="budget.boost.grant",
        detail={"scope": "key", "key_id": key_id, **boost},
    )


@keys_app.command("team-budget-boost")
def keys_team_budget_boost(
    team: str = typer.Argument(..., help="Team name or team_id"),
    usd: float = typer.Option(0.0, "--usd", help="Temporary USD increase on team windows"),
    requests: int = typer.Option(0, "--requests", help="Temporary request-quota increase"),
    until: str = typer.Option(..., "--until", help="ISO-8601 expiry (UTC)"),
) -> None:
    """Grant a temporary team-scoped budget increase (#936)."""
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    row = store.get_team(team) or store.get_team(name=team)
    if row is None:
        typer.echo(f"No team {team}", err=True)
        raise typer.Exit(code=1)
    try:
        boost = store.grant_team_budget_boost(row.team_id, usd=usd, requests=requests, until=until)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if boost is None:
        typer.echo(f"No team {team}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"team:  {row.name} ({row.team_id})")
    typer.echo(f"boost: id={boost['id']} usd=+{boost['usd']:.2f} until={boost['until']}")
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="budget.boost.grant",
        detail={"scope": "team", "team_id": row.team_id, "team": row.name, **boost},
    )


def _daemon_unlock_prefix(settings: Settings, prefix: str) -> tuple[bool, str]:
    """Ask a running daemon to drop its in-process lock for ``prefix``."""
    if not _daemon_is_running(settings):
        return False, "daemon not running"
    url = f"http://{settings.server.host}:{settings.server.port}/v1/daari/keys/unlock"
    auth = (settings.server.primary_master_key() or "").strip()
    headers: dict[str, str] = {}
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    try:
        response = httpx.post(url, json={"prefix": prefix}, headers=headers, timeout=5.0)
        response.raise_for_status()
        payload = response.json()
        shown = payload.get("prefix", prefix) if isinstance(payload, dict) else prefix
        return True, f"daemon cleared prefix {shown}"
    except Exception as exc:
        return False, str(exc)


@keys_app.command("lockouts")
def keys_lockouts() -> None:
    """List currently locked key prefixes and seconds until expiry."""
    from daari.auth.key_lockout import build_key_lockout

    lock = build_key_lockout(get_settings())
    rows = lock.locked_inventory()
    if not rows:
        typer.echo("No locked prefixes.")
        return
    for row in rows:
        typer.echo(f"{row['prefix']}\t{row['expires_in_seconds']}")


@keys_app.command("unlock-prefix")
def keys_unlock_prefix(
    prefix: str = typer.Argument(..., help="Key prefix (first 10 characters) to unlock."),
) -> None:
    """Clear an active key-prefix lockout (in-process state and Redis)."""
    import os

    from daari.auth.key_lockout import build_key_lockout
    from daari.auth.key_lockout_alerts import clear_key_locked_alert

    settings = get_settings()
    lock = build_key_lockout(settings)
    shown = lock.subject(prefix)
    cleared = lock.unlock(prefix)
    clear_key_locked_alert(shown, redis=getattr(lock, "redis", None))
    daemon_ok, daemon_msg = _daemon_unlock_prefix(settings, shown)
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="auth.key_unlocked",
        detail={"prefix": shown, "scope": "key"},
    )
    typer.echo(f"Unlocked prefix {shown} (cleared={cleared})")
    if daemon_ok:
        typer.echo(daemon_msg)


@keys_app.command("revoke")
def keys_revoke(key_id: str = typer.Argument(..., help="key_id from `daari keys list`")) -> None:
    """Revoke a virtual key immediately."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    if store.revoke(key_id):
        typer.echo(f"Revoked {key_id}")
        import os

        _audit_log_from_settings().record(
            actor=os.environ.get("USER") or "cli",
            role="admin",
            action="keys.revoke",
            detail={"key_id": key_id},
        )
    else:
        typer.echo(f"No active key {key_id}")
        raise typer.Exit(code=1)


@keys_app.command("revoke-subject")
def keys_revoke_subject(
    subject: str = typer.Argument(..., help="IdP subject (bare or sso:<subject>)."),
) -> None:
    """Revoke every live virtual key for an IdP subject (offboarding kill switch)."""
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.enterprise.sso_keys import revoke_subject_keys

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    result = revoke_subject_keys(
        store,
        subject=subject,
        audit=_audit_log_from_settings(),
        actor=os.environ.get("USER") or "cli",
        role="admin",
    )
    typer.echo(f"Revoked {result['revoked']} key(s) for subject {subject}")


@keys_app.command("rotate")
def keys_rotate(
    key_id: str = typer.Argument(..., help="key_id from `daari keys list`"),
    grace: str = typer.Option(
        "24h",
        "--grace",
        help="Overlap window for the old secret (24h default; 0 = immediate cutover).",
    ),
) -> None:
    """Mint a new secret for the same key identity with a grace overlap (#377)."""
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        created = store.rotate(key_id, grace=grace)
    except KeyError:
        typer.echo(f"No active key {key_id}", err=True)
        raise typer.Exit(code=1) from None
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"key_id:      {created.key.key_id}")
    typer.echo(f"name:        {created.key.name}")
    typer.echo(f"prefix:      {created.key.prefix}…")
    typer.echo(f"grace_until: {created.key.previous_expires_at}")
    typer.echo("")
    typer.echo("Store this token now — it will not be shown again:")
    typer.echo(created.plaintext)
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="keys.rotate",
        detail={
            "key_id": created.key.key_id,
            "grace": grace,
            "grace_until": created.key.previous_expires_at,
        },
    )


@alerts_app.command("rotate-secret")
def alerts_rotate_secret(
    family: str = typer.Argument(
        ...,
        help="Webhook family: budget, key-expiry, responses, or batches.",
    ),
    secret: str = typer.Option(
        ...,
        "--secret",
        help="New signing secret (becomes current; old current → previous).",
    ),
    config: Path | None = typer.Option(
        None,
        "--config",
        help="Config path (default ~/.daari/config.yaml).",
    ),
) -> None:
    """Rotate a webhook HMAC secret with dual-secret grace (#1680, #1913, #2077)."""
    import os

    from daari.observability.webhook_secrets import rotate_webhook_secret_in_config

    normalized = family.strip().lower().replace("_", "-")
    if normalized not in {"budget", "key-expiry", "responses", "batches"}:
        typer.echo(
            "family must be 'budget', 'key-expiry', 'responses', or 'batches'",
            err=True,
        )
        raise typer.Exit(code=1)
    new_secret = (secret or "").strip()
    if not new_secret:
        typer.echo("--secret must be non-empty", err=True)
        raise typer.Exit(code=1)
    path = config or Path.home() / ".daari" / "config.yaml"
    try:
        result = rotate_webhook_secret_in_config(
            path, family=normalized, new_secret=new_secret
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        typer.echo(f"could not write {path}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"family:      {normalized}")
    typer.echo(f"config:      {path}")
    typer.echo(f"rotated_at:  {result['rotated_at']}")
    typer.echo(
        "Current secret updated; previous retained for receiver grace. "
        "Clear *_webhook_secret_previous after receivers accept the new secret."
    )
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="alerts.rotate_secret",
        detail={
            "family": normalized,
            "rotated_at": result["rotated_at"],
            "had_previous": result["had_previous"],
            "config": str(path),
        },
    )


@keys_app.command("team-create")
def keys_team_create(
    name: str = typer.Argument(..., help="Team name"),
    daily_budget: float = typer.Option(0.0, "--daily-budget"),
    monthly_budget: float = typer.Option(0.0, "--monthly-budget"),
    window: list[str] = typer.Option([], "--window", help="duration=max_usd (repeatable)"),
    window_requests: list[str] = typer.Option(
        [],
        "--window-requests",
        help="Request-count cap duration=max_requests (e.g. 1d=5000). Repeatable.",
    ),
    region_pin: str | None = typer.Option(
        None,
        "--region-pin",
        help="Restrict L6 for every key on this team (e.g. us, eu).",
    ),
    rpm: int = typer.Option(0, "--rpm", help="Team aggregate requests/min (0=unlimited)"),
    tpm: int = typer.Option(0, "--tpm", help="Team aggregate tokens/min (0=unlimited)"),
    rpd: int = typer.Option(0, "--rpd", help="Team aggregate requests/UTC day (0=unlimited)"),
    tpd: int = typer.Option(0, "--tpd", help="Team aggregate tokens/UTC day (0=unlimited)"),
    allowed_model: list[str] = typer.Option(
        [],
        "--allowed-model",
        help="Model name or glob every key on this team may call. Repeatable.",
    ),
    model_group: list[str] = typer.Option(
        [],
        "--model-group",
        help="Named model group from settings.model_groups. Repeatable.",
    ),
    cache_scope: str = typer.Option(
        "global",
        "--cache-scope",
        help="Cache isolation for every key on this team: global, team, or key.",
    ),
    priority: str = typer.Option(
        "normal",
        "--priority",
        help="Default admission priority for keys on this team: high, normal, or low.",
    ),
    max_in_flight: int = typer.Option(
        0,
        "--max-in-flight",
        help="Team aggregate in-flight concurrency cap (0=unlimited).",
    ),
    signal_override: list[str] = typer.Option(
        [],
        "--signal-override",
        help=(
            "Team signal_overrides JSON rule (same shape as routing.signal_overrides). "
            "Repeatable (#2050)."
        ),
    ),
    allowed_ip: list[str] = typer.Option(
        [],
        "--allowed-ip",
        help="Client IPv4/IPv6 address or CIDR every key on this team may use. Repeatable (#2144).",
    ),
    guardrail_profile: str | None = typer.Option(
        None,
        "--guardrail-profile",
        help="Named guardrails.profiles entry for every key on this team (#1548).",
    ),
) -> None:
    """Create a team whose caps apply to every key that joins it."""
    import json
    import os

    from daari.auth.budgets import coalesce_windows, parse_window_flag, parse_window_requests_flag
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.auth.virtual_keys import coerce_priority, normalize_cache_scope
    from daari.router.signals import coerce_signal_overrides, encode_signal_overrides

    settings = get_settings()
    profile_name = _validated_guardrail_profile(guardrail_profile, settings)
    store = virtual_key_store_from_settings(settings)
    try:
        extra = coalesce_windows(
            [parse_window_flag(item) for item in window]
            + [parse_window_requests_flag(item) for item in window_requests]
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    try:
        scope = normalize_cache_scope(cache_scope)
        prio = coerce_priority(priority)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    team_rules = None
    if signal_override:
        try:
            team_rules = [json.loads(raw) for raw in signal_override]
            coerce_signal_overrides(team_rules)
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            typer.echo(f"invalid --signal-override: {exc}", err=True)
            raise typer.Exit(code=1) from exc
    prior = store.get_team(name=name)
    try:
        team = store.create_team(
            name,
            budget_windows=list(extra) or None,
            daily_budget_usd=daily_budget,
            monthly_budget_usd=monthly_budget,
            region_pin=region_pin,
            rpm=rpm,
            tpm=tpm,
            rpd=rpd,
            tpd=tpd,
            allowed_models=allowed_model or None,
            model_groups=model_group or None,
            cache_scope=scope,
            priority=prio,
            max_in_flight=max_in_flight,
            signal_overrides=team_rules,
            allowed_ips=allowed_ip or None,
            metadata={"guardrail_profile": profile_name} if profile_name else None,
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"team_id: {team.team_id}")
    typer.echo(f"name:    {team.name}")
    if profile_name:
        typer.echo(f"guardrail_profile: {profile_name}")
    if team.region_pin:
        typer.echo(f"region:  {team.region_pin}")
    if team.allowed_models:
        typer.echo(f"models:  {', '.join(team.allowed_models)}")
    if team.model_groups:
        typer.echo(f"groups:  {', '.join(team.model_groups)}")
    if team.allowed_ips:
        typer.echo(f"allowed_ips: {', '.join(team.allowed_ips)}")
    if team.rpm or team.tpm:
        typer.echo(f"rpm:     {team.rpm}")
        typer.echo(f"tpm:     {team.tpm}")
    if team.rpd:
        typer.echo(f"rpd:     {team.rpd}")
    if team.tpd:
        typer.echo(f"tpd:     {team.tpd}")
    typer.echo(f"cache_scope: {team.cache_scope}")
    typer.echo(f"priority: {team.priority}")
    typer.echo(f"max_in_flight: {team.max_in_flight}")
    for item in team.budget_windows:
        bits = []
        if item.max_usd > 0:
            bits.append(f"${item.max_usd}")
        if item.max_requests > 0:
            bits.append(f"{item.max_requests} req")
        typer.echo(f"window:  {item.duration} {' '.join(bits)}")
    if prior is None:
        _audit_log_from_settings().record(
            actor=os.environ.get("USER") or "cli",
            role="admin",
            action="teams.create",
            detail={
                "team_id": team.team_id,
                "name": team.name,
                "windows": [
                    {"duration": w.duration, "max_usd": w.max_usd} for w in team.budget_windows
                ],
                "region_pin": team.region_pin,
                "rpm": team.rpm,
                "tpm": team.tpm,
                "rpd": team.rpd,
                "tpd": team.tpd,
                "signal_overrides": encode_signal_overrides(team.signal_overrides)
                if team.signal_overrides
                else None,
            },
        )


@keys_app.command("team-update")
def keys_team_update(
    team_id: str = typer.Argument(..., help="team_id from `daari keys team-create`"),
    daily_budget: float = typer.Option(0.0, "--daily-budget"),
    monthly_budget: float = typer.Option(0.0, "--monthly-budget"),
    window: list[str] = typer.Option([], "--window", help="duration=max_usd (repeatable)"),
    window_requests: list[str] = typer.Option(
        [],
        "--window-requests",
        help="Request-count cap duration=max_requests (e.g. 1d=5000). Repeatable.",
    ),
    region_pin: str | None = typer.Option(
        None,
        "--region-pin",
        help="Set or clear L6 region pin (empty string clears).",
    ),
    rpm: int | None = typer.Option(None, "--rpm", help="Team aggregate requests/min (0=unlimited)"),
    tpm: int | None = typer.Option(None, "--tpm", help="Team aggregate tokens/min (0=unlimited)"),
    rpd: int | None = typer.Option(
        None, "--rpd", help="Team aggregate requests/UTC day (0=unlimited)"
    ),
    tpd: int | None = typer.Option(
        None, "--tpd", help="Team aggregate tokens/UTC day (0=unlimited)"
    ),
    allowed_model: list[str] = typer.Option(
        [],
        "--allowed-model",
        help="Replace the team allowlist. Repeatable. Omit to leave unchanged.",
    ),
    model_group: list[str] = typer.Option(
        [],
        "--model-group",
        help="Replace named model groups. Repeatable. Omit to leave unchanged.",
    ),
    signal_override: list[str] = typer.Option(
        [],
        "--signal-override",
        help=(
            "Replace team signal_overrides with these JSON rules. Repeatable (#2050)."
        ),
    ),
    allowed_ip: list[str] = typer.Option(
        [],
        "--allowed-ip",
        help="Replace the team client IP/CIDR allowlist. Repeatable (#2144).",
    ),
    guardrail_profile: str | None = typer.Option(
        None,
        "--guardrail-profile",
        help="Bind a guardrails.profiles name to this team; empty string clears (#1548).",
    ),
) -> None:
    """Update a team's budget windows (#464) and optional rpm/tpm/rpd/tpd."""
    import json
    import os

    from daari.auth.budgets import coalesce_windows, parse_window_flag, parse_window_requests_flag
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.auth.virtual_keys import _UNSET
    from daari.router.signals import coerce_signal_overrides, encode_signal_overrides

    settings = get_settings()
    profile_name = _validated_guardrail_profile(guardrail_profile, settings)
    store = virtual_key_store_from_settings(settings)
    try:
        extra = coalesce_windows(
            [parse_window_flag(item) for item in window]
            + [parse_window_requests_flag(item) for item in window_requests]
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    team_rules: list | object = _UNSET
    if signal_override:
        try:
            team_rules = [json.loads(raw) for raw in signal_override]
            coerce_signal_overrides(team_rules)
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            typer.echo(f"invalid --signal-override: {exc}", err=True)
            raise typer.Exit(code=1) from exc
    try:
        team = store.update_team(
            team_id,
            budget_windows=list(extra) or None,
            daily_budget_usd=daily_budget,
            monthly_budget_usd=monthly_budget,
            region_pin=region_pin,
            rpm=rpm,
            tpm=tpm,
            rpd=rpd,
            tpd=tpd,
            allowed_models=allowed_model if allowed_model else _UNSET,
            model_groups=model_group if model_group else _UNSET,
            signal_overrides=team_rules,
        )
    except KeyError:
        typer.echo(f"No team {team_id}", err=True)
        raise typer.Exit(code=1) from None
    except (ValueError, TypeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if allowed_ip:
        try:
            if not store.update_team_ip_access(team_id, allowed_ips=allowed_ip):
                typer.echo(f"No team {team_id}", err=True)
                raise typer.Exit(code=1)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        team = store.get_team(team_id) or team
    if guardrail_profile is not None:
        if not store.update_team_guardrail_profile(team_id, profile_name):
            typer.echo(f"No team {team_id}", err=True)
            raise typer.Exit(code=1)
        team = store.get_team(team_id) or team
        typer.echo(f"guardrail_profile: {profile_name or '-'}")
    typer.echo(f"team_id: {team.team_id}")
    typer.echo(f"name:    {team.name}")
    if team.rpm or team.tpm:
        typer.echo(f"rpm:     {team.rpm}")
        typer.echo(f"tpm:     {team.tpm}")
    if team.rpd:
        typer.echo(f"rpd:     {team.rpd}")
    if team.tpd:
        typer.echo(f"tpd:     {team.tpd}")
    if team.allowed_ips:
        typer.echo(f"allowed_ips: {', '.join(team.allowed_ips)}")
    if team.signal_overrides:
        typer.echo(f"signal_overrides: {len(team.signal_overrides)}")
    for item in team.budget_windows:
        bits = []
        if item.max_usd > 0:
            bits.append(f"${item.max_usd}")
        if item.max_requests > 0:
            bits.append(f"{item.max_requests} req")
        typer.echo(f"window:  {item.duration} {' '.join(bits)}")
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="teams.update",
        detail={
            "team_id": team.team_id,
            "name": team.name,
            "windows": [w.as_dict() for w in team.budget_windows],
            "rpm": team.rpm,
            "tpm": team.tpm,
            "rpd": team.rpd,
            "signal_overrides": encode_signal_overrides(team.signal_overrides)
            if team.signal_overrides
            else None,
        },
    )


@keys_app.command("team-members")
def keys_team_members(
    subject: str = typer.Argument(..., help="Membership subject (client_id or SSO sub)"),
    team: list[str] = typer.Option(
        [],
        "--team",
        help="Team id or name to entitle. Repeatable. Omitting clears memberships.",
    ),
    list_only: bool = typer.Option(False, "--list", help="List current memberships only."),
) -> None:
    """Set or list team entitlements for a subject (#1107)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    store = virtual_key_store_from_settings(get_settings())
    if list_only or not team:
        rows = store.list_team_memberships(subject)
        if not rows:
            typer.echo("(none)")
            return
        for team_id in rows:
            typer.echo(team_id)
        return
    resolved: list[str] = []
    for raw in team:
        row = store.get_team(raw) or store.get_team(name=raw)
        if row is None:
            typer.echo(f"unknown team: {raw}", err=True)
            raise typer.Exit(1)
        resolved.append(row.team_id)
    store.set_team_memberships(subject, resolved)
    typer.echo(f"subject={subject} teams={','.join(resolved)}")


@keys_app.command("export")
def keys_export(
    as_json: bool = typer.Option(True, "--json", help="Emit the versioned JSON document."),
    out: Path | None = typer.Option(None, "--out", help="Write to FILE (default stdout)."),
) -> None:
    """Export teams and keys (hashes only — never plaintext) for backup/DR (#548)."""
    import json
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    if not as_json:
        typer.echo("keys export requires --json", err=True)
        raise typer.Exit(code=1)
    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    doc = store.export_document()
    payload = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if out is not None:
        out.write_text(payload, encoding="utf-8")
        typer.echo(f"wrote {out}")
    else:
        typer.echo(payload, nl=False)
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="keys.export",
        detail={
            "schema": doc.get("schema"),
            "teams": len(doc.get("teams") or []),
            "keys": len(doc.get("keys") or []),
            "out": str(out) if out is not None else None,
        },
    )


@keys_app.command("import")
def keys_import(
    file: Path = typer.Argument(..., help="Export JSON from `daari keys export`"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print create/update/skip summary without writing."
    ),
) -> None:
    """Import a keys/teams export document (idempotent upsert by id) (#548)."""
    import json
    import os

    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    if not file.is_file():
        typer.echo(f"No such file: {file}", err=True)
        raise typer.Exit(code=1)
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        typer.echo(f"Invalid JSON: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        summary = store.import_document(document, dry_run=dry_run)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    teams = summary["teams"]
    keys = summary["keys"]
    mode = "dry-run " if dry_run else ""
    typer.echo(
        f"{mode}teams: created={teams['created']} updated={teams['updated']}"
        f" skipped={teams['skipped']}"
    )
    typer.echo(
        f"{mode}keys:  created={keys['created']} updated={keys['updated']}"
        f" skipped={keys['skipped']}"
    )
    if not dry_run:
        _audit_log_from_settings().record(
            actor=os.environ.get("USER") or "cli",
            role="admin",
            action="keys.import",
            detail={
                "file": str(file),
                "teams": teams,
                "keys": keys,
            },
        )


app.add_typer(enterprise_app, name="enterprise")
app.add_typer(anthropic_app, name="anthropic")


@anthropic_app.command("enforcement-sync")
def anthropic_enforcement_sync(
    base_url: str = typer.Option(
        "",
        "--base-url",
        help="Anthropic API root (default https://api.anthropic.com).",
    ),
) -> None:
    """Poll Anthropic for restricted/banned user profiles (#1866)."""
    from daari.enterprise.enforcement_sync import (
        DEFAULT_BASE_URL,
        store_from_settings,
        sync_enforcement,
    )

    settings = get_settings()
    api_key = settings.resolve_frontier_api_key() or ""
    if not api_key:
        typer.echo("No frontier API key configured.", err=True)
        raise typer.Exit(code=1)
    anthropic = settings.anthropic
    root = (base_url or "").strip() or DEFAULT_BASE_URL
    # Prefer Anthropic provider base_url when frontier is Anthropic-shaped.
    if not (base_url or "").strip():
        for entry in getattr(settings.frontier, "providers", None) or []:
            provider = str(getattr(entry, "provider", "") or "").lower()
            url = str(getattr(entry, "base_url", "") or "").strip()
            if provider in {"anthropic", "claude"} or "anthropic.com" in url.lower():
                if url:
                    root = url
                break
        else:
            if (settings.frontier.provider or "").lower() in {"anthropic", "claude"}:
                root = settings.frontier.base_url or DEFAULT_BASE_URL
    try:
        result = sync_enforcement(
            api_key=api_key,
            user_profiles=dict(anthropic.user_profiles or {}),
            store=store_from_settings(settings),
            base_url=root,
            webhook_url=anthropic.enforcement_webhook_url or "",
            webhook_secret=anthropic.enforcement_webhook_secret or "",
            webhook_secret_previous=anthropic.enforcement_webhook_secret_previous or "",
        )
    except Exception as exc:
        typer.echo(f"enforcement sync failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"enforced={result.enforced_count} "
        f"started={len(result.started)} ended={len(result.ended)}"
    )


@anthropic_app.command("enforcement-list")
def anthropic_enforcement_list(
    json_out: bool = typer.Option(False, "--json", help="Print JSON array."),
) -> None:
    """List locally synced restricted/banned Anthropic user profiles (#1866)."""
    from daari.enterprise.enforcement_sync import store_from_settings

    rows = store_from_settings(get_settings()).load()
    if json_out:
        typer.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo("No enforced Anthropic user profiles in local sync state.")
        return
    for row in rows:
        users = ",".join(row.get("end_users") or []) or "-"
        typer.echo(
            f"{row.get('profile_id')}\t{row.get('enforcement_status')}\t"
            f"end_users={users}"
        )


@events_app.command("list")
def events_list(
    team: str | None = typer.Option(None, "--team", help="Filter by payload team_id."),
    key: str | None = typer.Option(None, "--key", help="Filter by payload key_id."),
    kind: str | None = typer.Option(None, "--kind", help="Filter by event name."),
    since: str | None = typer.Option(
        None, "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    until: str | None = typer.Option(
        None, "--until", help="ISO-8601 timestamp or relative window (exclusive)."
    ),
    limit: int = typer.Option(50, "--limit", help="Max rows (newest first, cap 1000)."),
    cursor: str | None = typer.Option(
        None, "--cursor", help="Exclusive event id; return older rows only."
    ),
) -> None:
    """List gateway events from the same store as GET /v1/daari/events."""
    from daari.enterprise.audit import parse_since
    from daari.gateway.admin_read import MAX_EVENTS_LIMIT, _clamp_page, _page_meta
    from daari.gateway.postgres_request_log import request_log_store_from_settings

    store = request_log_store_from_settings(get_settings())
    if store is None:
        typer.echo(
            "request-log listing requires observability.request_log.backend=postgres",
            err=True,
        )
        raise typer.Exit(code=1)
    cursor_id = None
    if cursor is not None and str(cursor).strip():
        try:
            cursor_id = int(str(cursor).strip())
        except ValueError as exc:
            typer.echo("cursor must be an integer event id", err=True)
            raise typer.Exit(code=1) from exc
        if cursor_id < 1:
            typer.echo("cursor must be an integer event id", err=True)
            raise typer.Exit(code=1)
    since_cut: str | None = None
    until_cut: str | None = None
    if since is not None and str(since).strip():
        try:
            since_cut = parse_since(str(since).strip())
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    if until is not None and str(until).strip():
        try:
            until_cut = parse_since(str(until).strip())
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    lim, off = _clamp_page(limit=limit, offset=0, maximum=MAX_EVENTS_LIMIT)
    events, total = store.query_events(
        limit=lim,
        offset=off,
        before_id=cursor_id,
        team_id=(team or "").strip() or None,
        key_id=(key or "").strip() or None,
        kind=(kind or "").strip() or None,
        since=since_cut,
        until=until_cut,
    )
    page = _page_meta(total, limit=lim, offset=off, returned=len(events))
    if not events:
        typer.echo("No events.")
        typer.echo("next_cursor: -")
        return
    for row in events:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        typer.echo(
            f"{row.get('id')}\t{row.get('ts')}\t{row.get('event')}\t{payload.get('team_id') or ''}"
        )
    next_cursor = str(events[-1]["id"]) if page.get("has_more") else "-"
    typer.echo(f"next_cursor: {next_cursor}")


def _audit_log_from_settings():
    from daari.enterprise.postgres_audit import audit_log_from_settings

    return audit_log_from_settings(get_settings())


def _users_ledger(settings):
    """Same ledger backend the gateway meters into (SQLite or Postgres)."""
    if getattr(settings.observability, "backend", "sqlite") == "postgres":
        from daari.observability.postgres_usage import PostgresUsageLedger

        return PostgresUsageLedger(
            settings.observability.postgres_url, enabled=settings.usage.enabled
        )
    from daari.observability.usage import UsageLedger

    return UsageLedger(settings.usage.path, enabled=settings.usage.enabled)


def _echo_end_user(row: dict) -> None:
    typer.echo(f"user_id: {row['user_id']}")
    typer.echo(f"blocked: {'yes' if row.get('blocked') else 'no'}")
    if row.get("reason"):
        typer.echo(f"reason:  {row['reason']}")
    cap = float(row.get("user_usd_cap") or 0)
    typer.echo(f"user_usd_cap: {cap:.2f}" if cap > 0 else "user_usd_cap: - (key cap applies)")
    spend = row.get("spend") or {}
    typer.echo(
        f"spend:   today ${float(spend.get('today_usd') or 0):.4f}"
        f" lifetime ${float(spend.get('lifetime_usd') or 0):.4f}"
    )


@users_app.command("list")
def users_list(
    blocked: bool = typer.Option(False, "--blocked", help="Only blocked end-users."),
    limit: int = typer.Option(100, "--limit", help="Rows per page (max 500)."),
    offset: int = typer.Option(0, "--offset", help="Rows to skip."),
) -> None:
    """Inventory end-users seen in the usage ledger plus block / cap overrides (#1547)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.gateway.admin_read import end_users_inventory

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    page = end_users_inventory(
        store,
        ledger=_users_ledger(settings),
        pricing=getattr(settings, "pricing", None),
        fallback_per_1k=float(settings.usage.frontier_price_per_1k_tokens or 0.002),
        limit=limit,
        offset=offset,
        blocked=True if blocked else None,
    )
    rows = page.get("users") or []
    if not rows:
        typer.echo("No end-users.")
        return
    typer.echo(
        f"{'user_id':<28} {'requests':>9} {'today $':>9} {'lifetime $':>11} "
        f"{'cap $':>8} {'blocked':<8} {'first_seen':<11} {'last_seen':<11} keys"
    )
    for row in rows:
        spend = row.get("spend") or {}
        cap = float(row.get("user_usd_cap") or 0)
        typer.echo(
            f"{row['user_id']:<28} {int(row.get('requests') or 0):>9} "
            f"{float(spend.get('today_usd') or 0):>9.2f} "
            f"{float(spend.get('lifetime_usd') or 0):>11.2f} "
            f"{(f'{cap:.2f}' if cap > 0 else '-'):>8} "
            f"{('yes' if row.get('blocked') else 'no'):<8} "
            f"{(row.get('first_seen') or '-'):<11} {(row.get('last_seen') or '-'):<11} "
            f"{','.join(row.get('client_ids') or []) or '-'}"
        )
    typer.echo(
        f"total: {page.get('total')}  has_more: {'yes' if page.get('has_more') else 'no'}"
    )


def _set_end_user_block(user_id: str, blocked: bool, *, reason: str | None) -> None:
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.gateway.admin_read import end_user_row

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        override = store.set_end_user_blocked(user_id, blocked, reason=reason)
    except (ValueError, RuntimeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    _echo_end_user(end_user_row(override.user_id, override=override))
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="users.block" if blocked else "users.unblock",
        detail={"user_id": override.user_id, "reason": override.reason},
    )


@users_app.command("block")
def users_block(
    user_id: str = typer.Argument(..., help="End-user id (OpenAI `user` / metadata.user_id)."),
    reason: str | None = typer.Option(None, "--reason", help="Why; shown in 403 and audit."),
) -> None:
    """Block an end-user on every key: inference requests naming them return 403."""
    _set_end_user_block(user_id, True, reason=reason)


@users_app.command("unblock")
def users_unblock(
    user_id: str = typer.Argument(..., help="End-user id to restore."),
) -> None:
    """Lift an end-user block."""
    _set_end_user_block(user_id, False, reason=None)


@users_app.command("cap")
def users_cap(
    user_id: str = typer.Argument(..., help="End-user id."),
    daily_usd: float = typer.Option(
        ...,
        "--daily-usd",
        help="Daily frontier USD cap across every key (0 = inherit the key's user cap).",
    ),
) -> None:
    """Set a per-end-user daily USD cap that overrides key-level user_daily_usd_cap."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
    from daari.gateway.admin_read import end_user_row

    settings = get_settings()
    store = virtual_key_store_from_settings(settings)
    try:
        override = store.set_end_user_cap(user_id, daily_usd)
    except (ValueError, RuntimeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    _echo_end_user(end_user_row(override.user_id, override=override))
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="users.cap",
        detail={"user_id": override.user_id, "user_usd_cap": override.user_usd_cap},
    )


@audit_app.command("list")
def audit_list(
    limit: int = typer.Option(50, "--limit", help="Max rows (newest first)."),
    actor: str | None = typer.Option(None, "--actor", help="Exact actor match."),
    action: str | None = typer.Option(None, "--action", help="Action prefix match (e.g. budget.)."),
    since: str | None = typer.Option(
        None, "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print JSON array."),
) -> None:
    """Print recent audit rows (issue #345)."""
    from daari.enterprise.audit import parse_since

    log = _audit_log_from_settings()
    if not log.enabled:
        typer.echo("Audit log is disabled or could not be opened.", err=True)
        raise typer.Exit(code=1)
    cutoff = None
    if since:
        try:
            cutoff = parse_since(since)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    rows = log.list(limit=limit, actor=actor, action=action, since=cutoff)
    if not rows:
        typer.echo("No audit rows.")
        return
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    for row in rows:
        detail = json.dumps(row["detail"], separators=(",", ":"))
        typer.echo(
            f"{row['seq']}\t{row['ts']}\t{row['actor']}\t{row['role']}\t{row['action']}\t{detail}"
        )


@audit_app.command("export")
def audit_export(
    format: str = typer.Option("jsonl", "--format", help="Export format (jsonl)."),
    since: str | None = typer.Option(
        None, "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    actor: str | None = typer.Option(None, "--actor", help="Exact actor match."),
    action: str | None = typer.Option(None, "--action", help="Action prefix match (e.g. budget.)."),
    out: Path | None = typer.Option(None, "--out", help="Write to FILE (default stdout)."),
) -> None:
    """Stream audit rows as JSONL for SIEM ingestion (issue #345)."""
    from daari.enterprise.audit import parse_since

    if format.strip().lower() != "jsonl":
        typer.echo("Only --format jsonl is supported.", err=True)
        raise typer.Exit(code=1)
    log = _audit_log_from_settings()
    if not log.enabled:
        typer.echo("Audit log is disabled or could not be opened.", err=True)
        raise typer.Exit(code=1)
    cutoff = None
    if since:
        try:
            cutoff = parse_since(since)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    handle = out.open("w", encoding="utf-8") if out is not None else None
    try:
        count = 0
        for row in log.iter_rows(actor=actor, action=action, since=cutoff, batch_size=500):
            line = json.dumps(row, separators=(",", ":"), sort_keys=True)
            if handle is not None:
                handle.write(line + "\n")
            else:
                typer.echo(line)
            count += 1
        if count == 0 and handle is None:
            # Empty store: stay quiet on stdout so SIEM pipelines get zero lines.
            pass
        if out is not None:
            typer.echo(f"Wrote {count} rows to {out}", err=True)
    finally:
        if handle is not None:
            handle.close()


@audit_app.command("verify")
def audit_verify(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable result for CI/SIEM."),
) -> None:
    """Verify the SHA-256 audit hash chain (issue #378)."""
    log = _audit_log_from_settings()
    if not log.enabled:
        typer.echo("Audit log is disabled or could not be opened.", err=True)
        raise typer.Exit(code=1)
    result = log.verify()
    payload = result.as_dict()
    if as_json:
        typer.echo(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    elif result.ok:
        typer.echo(f"OK: {result.total} rows ({result.legacy} legacy, {result.chained} chained)")
    else:
        typer.echo(
            f"TAMPER at seq={result.broken_seq}: {result.reason} "
            f"(total={result.total}, legacy={result.legacy}, chained={result.chained})",
            err=True,
        )
    if not result.ok:
        raise typer.Exit(code=1)


@enterprise_app.command("bootstrap")
def enterprise_bootstrap(
    org_config: str = typer.Option(
        ...,
        "--org-config",
        help="URL of signed org config JSON (policies, cache URL, pool URL).",
    ),
    token: str = typer.Option("", "--token", help="Bearer token for the config URL."),
    secret: str = typer.Option(
        "",
        "--secret",
        help="HMAC secret to verify X-Daari-Signature (or from config later).",
    ),
    device_id: str = typer.Option("", "--device-id", help="Optional device registration id."),
    config_path: Path | None = typer.Option(
        None, "--config", help="Write path (default ~/.daari/config.yaml)."
    ),
    insecure: bool = typer.Option(
        False, "--insecure", help="Skip signature verification (dev only)."
    ),
) -> None:
    """Fetch signed org config and install a local enterprise profile (issue #118)."""
    from daari.enterprise.bootstrap import apply_org_config, fetch_org_config, verify_signature

    data, raw, signature = fetch_org_config(org_config, token=token)
    signing_secret = secret or str(
        (data.get("org") or data.get("enterprise") or {}).get("config_signing_secret") or ""
    )
    if not insecure:
        if not verify_signature(raw, signature, signing_secret):
            typer.echo(
                "Org config signature missing or invalid. Pass --secret or --insecure.",
                err=True,
            )
            raise typer.Exit(code=1)
    from daari.enterprise.bootstrap import PolicySchemaError

    try:
        path = apply_org_config(data, config_path=config_path, device_id=device_id or None)
    except PolicySchemaError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Wrote enterprise profile to {path}")
    typer.echo("Restart `daari serve` to pick up shared cache / org pool settings.")


@enterprise_app.command("policy-sync")
def enterprise_policy_sync(
    org_config: str = typer.Option(
        "",
        "--org-config",
        help="Override URL (default: enterprise.policy_sync_url from local config).",
    ),
    insecure: bool = typer.Option(False, "--insecure"),
) -> None:
    """Refresh signed org policy into the local config (issue #118)."""
    from daari.enterprise.bootstrap import apply_org_config, fetch_org_config, verify_signature

    from daari.enterprise.policy_sync import policy_url_is_secure

    settings = get_settings()
    url = org_config or settings.enterprise.policy_sync_url or ""
    if not url:
        typer.echo("No policy_sync_url configured.", err=True)
        raise typer.Exit(code=1)
    if not insecure and not policy_url_is_secure(url):
        typer.echo(
            "Policy sync requires an https:// URL (or loopback). Use --insecure to override.",
            err=True,
        )
        raise typer.Exit(code=1)
    data, raw, signature = fetch_org_config(url, token=settings.enterprise.org_token or "")
    secret = settings.enterprise.config_signing_secret
    if not insecure and not verify_signature(raw, signature, secret):
        typer.echo("Policy sync signature invalid.", err=True)
        raise typer.Exit(code=1)
    from daari.enterprise.bootstrap import PolicySchemaError

    try:
        path = apply_org_config(data, device_id=settings.enterprise.device_id)
    except PolicySchemaError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Synced org policy into {path}")
    from daari.enterprise.policy_sync import record_policy_apply

    status = record_policy_apply(data, url=url)
    typer.echo(f"policy_hash={status.policy_hash} applied_at={status.applied_at}")


@enterprise_app.command("policy-status")
def enterprise_policy_status() -> None:
    """Show last successful policy-sync hash / age / source host (#1138)."""
    from datetime import datetime, timezone

    from daari.enterprise.policy_sync import load_policy_status

    settings = get_settings()
    status = load_policy_status(settings=settings)
    if not status.applied:
        if status.configured:
            typer.echo(
                "policy-sync configured but never successfully applied "
                f"(url={settings.enterprise.policy_sync_url!r}).",
                err=True,
            )
            raise typer.Exit(code=1)
        typer.echo("No policy-sync apply recorded (and none configured).")
        raise typer.Exit(code=0)
    age = ""
    try:
        applied = datetime.fromisoformat(status.applied_at or "")
        if applied.tzinfo is None:
            applied = applied.replace(tzinfo=timezone.utc)
        seconds = max(0, int((datetime.now(timezone.utc) - applied).total_seconds()))
        if seconds < 60:
            age = f"{seconds}s"
        elif seconds < 3600:
            age = f"{seconds // 60}m"
        else:
            age = f"{seconds // 3600}h"
    except ValueError:
        age = "?"
    typer.echo(f"policy_hash={status.policy_hash}")
    typer.echo(f"applied_at={status.applied_at} age={age}")
    typer.echo(f"source_url={status.source_url or '-'}")


@project_app.command("init")
def project_init(
    path: Path = typer.Argument(Path("."), help="Repo root to create .daari.yaml in."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing .daari.yaml."),
) -> None:
    """Write a commented .daari.yaml template at the repo root (issue #91)."""
    from daari.config.project import PROJECT_FILE, TEMPLATE

    target = path.expanduser().resolve() / PROJECT_FILE
    if target.exists() and not force:
        typer.echo(f"{target} already exists — use --force to overwrite.")
        raise typer.Exit(code=1)
    target.write_text(TEMPLATE, encoding="utf-8")
    typer.echo(f"Wrote {target}")
    typer.echo("Clients opt in with the X-Daari-Project header pointing anywhere inside the repo.")


@project_app.command("show")
def project_show(
    path: Path = typer.Argument(Path("."), help="Path inside the repo to resolve."),
) -> None:
    """Show the effective profile daari would apply for a path."""
    from daari.config.project import load_project_profile

    profile = load_project_profile(path)
    if profile is None:
        typer.echo("No .daari.yaml found for this path.")
        raise typer.Exit(code=1)
    typer.echo(f"source: {profile.source}")
    typer.echo(f"tier_cap: {profile.tier_cap or '-'}")
    typer.echo(f"no_frontier: {profile.no_frontier}")
    typer.echo(f"latency_budget_ms: {profile.latency_budget_ms or '-'}")
    typer.echo(f"client_id: {profile.client_id or '-'}")


def _daemon_is_running(settings: Settings) -> bool:
    url = f"http://{settings.server.host}:{settings.server.port}/health"
    try:
        response = httpx.get(url, timeout=1.0)
    except Exception:
        return False
    return response.status_code == 200


def _daemon_reload_caches(settings: Settings) -> tuple[bool, str]:
    url = f"http://{settings.server.host}:{settings.server.port}/v1/daari/reload-caches"
    try:
        response = httpx.post(url, timeout=2.0)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("status") == "ok":
            return True, "in-memory cache handles refreshed"
        return False, "daemon returned unexpected response payload"
    except Exception as exc:
        return False, str(exc)


def _normalize_openai_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.endswith("/v1"):
        return normalized
    return f"{normalized}/v1"


def _start_cloudflared_tunnel(
    *,
    target_url: str = "http://127.0.0.1:11435",
    timeout_seconds: float = 45.0,
) -> tuple[subprocess.Popen[str], str]:
    process: subprocess.Popen[str] = subprocess.Popen(
        ["cloudflared", "tunnel", "--url", target_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    if process.stdout is None:
        raise RuntimeError("cloudflared did not expose a readable output stream.")

    deadline = time.monotonic() + timeout_seconds
    captured_lines: list[str] = []
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if line:
            captured_lines.append(line.rstrip())
            tunnel_url = parse_cloudflared_tunnel_url(line)
            if tunnel_url:
                return process, tunnel_url
        elif process.poll() is not None:
            break

    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)

    preview = "\n".join(captured_lines[-5:])
    raise RuntimeError(
        "Could not discover cloudflared tunnel URL. "
        + (f"Last output:\n{preview}" if preview else "No cloudflared output captured.")
    )


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Bind host"),
    port: int | None = typer.Option(None, help="Bind port"),
    no_frontier: bool = typer.Option(False, "--no-frontier", help="Disable L6 escalation."),
    org: str | None = typer.Option(None, "--org", help="Enable enterprise org mode with org ID."),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Fail startup when nested config keys are unknown (also DAARI_STRICT_CONFIG=1).",
    ),
    tls_cert: str | None = typer.Option(
        None,
        "--tls-cert",
        help="PEM cert path (overrides server.tls.cert_file).",
    ),
    tls_key: str | None = typer.Option(
        None,
        "--tls-key",
        help="PEM key path or secret:// ref (overrides server.tls.key_file).",
    ),
    tls_client_ca: str | None = typer.Option(
        None,
        "--tls-client-ca",
        help="Client CA path for mTLS (overrides server.tls.client_ca).",
    ),
    graceful_timeout: float | None = typer.Option(
        None,
        "--graceful-timeout",
        help=(
            "Seconds to finish in-flight requests after SIGTERM "
            "(overrides server.graceful_timeout_seconds; default 30)."
        ),
    ),
) -> None:
    """Start the daari HTTP daemon."""

    def _load_settings() -> Settings:
        # Re-run on reload-config / SIGHUP so CLI flags survive a re-read (#1234).
        loaded = (Settings.load(strict=True) if strict else Settings.load()).model_copy(deep=True)
        if no_frontier:
            loaded.frontier.enabled = False
        resolved_org = org or os.environ.get("DAARI_ORG_ID")
        if resolved_org:
            loaded.enterprise.enabled = True
            loaded.enterprise.org_id = resolved_org
        if tls_cert is not None:
            loaded.server.tls.cert_file = tls_cert
        if tls_key is not None:
            loaded.server.tls.key_file = tls_key
        if tls_client_ca is not None:
            loaded.server.tls.client_ca = tls_client_ca
        if graceful_timeout is not None:
            loaded.server.graceful_timeout_seconds = float(graceful_timeout)
        return loaded

    settings = _load_settings()
    from daari.server.master_key_gate import master_key_gate_error

    gate_err = master_key_gate_error(settings)
    if gate_err is not None:
        typer.echo(f"  ✗ master_key: {gate_err}", err=True)
        raise typer.Exit(code=1)
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    from daari.security.secret_refs import SecretRefError
    from daari.server.tls import build_uvicorn_ssl_kwargs

    try:
        ssl_kwargs = build_uvicorn_ssl_kwargs(settings.server.tls)
    except (SecretRefError, ValueError, OSError) as exc:
        typer.echo(f"  ✗ tls: {exc}", err=True)
        raise typer.Exit(code=1) from None
    scheme = "https" if ssl_kwargs else "http"
    typer.echo(f"daari serving on {scheme}://{bind_host}:{bind_port}/v1")
    metrics_port = int(getattr(settings.observability, "metrics_port", 0) or 0)
    if settings.observability.prometheus and metrics_port > 0:
        typer.echo(
            f"prometheus scrape on http://127.0.0.1:{metrics_port}/metrics "
            "(no API key; keep off public ingress)"
        )

    try:
        app_instance = create_app(settings)
    except SecretRefError as exc:
        typer.echo(f"  ✗ secret_refs: {exc}", err=True)
        typer.echo("Fix the ref (see: daari doctor) and retry.", err=True)
        raise typer.Exit(code=1) from None
    app_state = getattr(app_instance, "state", None)
    if app_state is not None:
        app_state.settings_loader = _load_settings
    grace = float(getattr(settings.server, "graceful_timeout_seconds", 30.0) or 0.0)
    from daari.server.shutdown import begin_shutdown

    _server_cls = uvicorn.Server

    class _ShutdownServer(_server_cls):
        def handle_exit(self, sig: int, frame) -> None:  # type: ignore[no-untyped-def]
            begin_shutdown(app_instance)
            super().handle_exit(sig, frame)

    uvicorn.Server = _ShutdownServer  # type: ignore[misc]
    try:
        uvicorn.run(
            app_instance,
            host=bind_host,
            port=bind_port,
            log_level="info",
            timeout_graceful_shutdown=grace if grace > 0 else None,
            **ssl_kwargs,
        )
    finally:
        uvicorn.Server = _server_cls  # type: ignore[misc]


@org_cache_app.command("serve")
def serve_org_cache(
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(11436, help="Bind port"),
    org: str | None = typer.Option(None, "--org", help="Org ID for shared cache namespace."),
    require_token: bool = typer.Option(False, "--require-token", help="Require bearer token auth."),
) -> None:
    """Start the lightweight org shared-cache HTTP service."""
    settings = Settings.load().model_copy(deep=True)
    resolved_org = org or settings.enterprise.resolved_org_id or os.environ.get("DAARI_ORG_ID")
    if not resolved_org:
        typer.echo("org-cache requires an org id (--org or DAARI_ORG_ID).", err=True)
        raise typer.Exit(code=1)
    settings.enterprise.enabled = True
    settings.enterprise.org_id = resolved_org
    if require_token:
        settings.enterprise.shared_cache_require_token = True
    app_instance = create_org_cache_app(settings.enterprise)
    typer.echo(f"daari org-cache serving on http://{host}:{port}/v1/org-cache")
    uvicorn.run(
        app_instance,
        host=host,
        port=port,
        log_level="info",
    )


def _build_org_learning_client(settings: Settings) -> OrgLearningClient:
    url = settings.enterprise.learning_url or settings.enterprise.shared_cache_url
    if not url:
        raise typer.BadParameter(
            "org learning URL is not configured (set org.learning_url or enterprise.learning_url)."
        )
    token = (
        settings.enterprise.learning_token
        or settings.enterprise.org_token
        or settings.enterprise.shared_cache_token
    )
    return OrgLearningClient(
        base_url=url,
        token=token,
        timeout_seconds=settings.enterprise.learning_timeout_seconds,
        enabled=True,
    )


@org_learning_app.command("stats")
def org_learning_stats() -> None:
    """Show aggregated org learning stats."""
    settings = Settings.load()
    client = _build_org_learning_client(settings)
    metrics = client.get_stats_sync()
    if metrics is None:
        typer.echo("Could not fetch org learning stats.", err=True)
        raise typer.Exit(code=1)
    typer.echo(json.dumps(metrics, indent=2))


@org_learning_app.command("sync")
def org_learning_sync(
    host: str | None = typer.Option(None, help="Daemon host"),
    port: int | None = typer.Option(None, help="Daemon port"),
) -> None:
    """Force the running daemon to refresh org-learning routing profile."""
    settings = get_settings()
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    url = f"http://{bind_host}:{bind_port}/v1/org-learning/sync"
    try:
        response = httpx.post(url, timeout=5.0, headers={"Accept": "application/json"})
        response.raise_for_status()
        typer.echo(json.dumps(response.json(), indent=2))
    except Exception as exc:
        typer.echo(f"Could not trigger org-learning sync at {url}: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@org_learning_app.command("export")
def org_learning_export(
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Optional output path for exported anonymized summary JSON.",
    ),
) -> None:
    """Export anonymized org learning summary."""
    settings = Settings.load()
    client = _build_org_learning_client(settings)
    payload = client.export_sync()
    if payload is None:
        typer.echo("Could not export org learning summary.", err=True)
        raise typer.Exit(code=1)
    serialized = json.dumps(payload, indent=2)
    if output is None:
        typer.echo(serialized)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(serialized + "\n", encoding="utf-8")
    typer.echo(f"Exported org learning summary to {output}")


@app.command()
def stats(
    host: str | None = typer.Option(None, help="Daemon host"),
    port: int | None = typer.Option(None, help="Daemon port"),
) -> None:
    """Show tier counters from the running daemon.

    Prints the full ``GET /v1/daari/stats`` JSON, including ``soft_warnings`` /
    ``rejects`` cliff maps, ``backend_summary`` pool counts,
    ``virtual_keys`` lifecycle counts, and ``compact_to_fit_applied`` /
    ``compact_to_fit_tokens_dropped`` when compact-to-fit actually trims.
    """
    settings = get_settings()
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    url = f"http://{bind_host}:{bind_port}/v1/daari/stats"
    try:
        import httpx

        response = httpx.get(url, timeout=5.0)
        response.raise_for_status()
        typer.echo(json.dumps(response.json(), indent=2))
    except Exception as exc:
        typer.echo(f"Could not reach daari at {url}: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _emit_or_write(text: str, out: str | None) -> None:
    if out is None:
        typer.echo(text)
        return
    Path(out).expanduser().write_text(text, encoding="utf-8")
    typer.echo(f"Wrote {out}")


@app.command()
def feedback(
    trace_id: str = typer.Argument(..., help="Trace id from daari_meta.trace_id"),
    accept: bool = typer.Option(False, "--accept", help="Mark the response as good"),
    reject: bool = typer.Option(False, "--reject", help="Mark the response as bad"),
    host: str | None = typer.Option(None, help="Daemon host"),
    port: int | None = typer.Option(None, help="Daemon port"),
) -> None:
    """Attach accept/reject feedback to a response (Phase D personal learning)."""
    if accept == reject:
        typer.echo("Pass exactly one of --accept or --reject.", err=True)
        raise typer.Exit(code=2)
    signal = "accept" if accept else "reject"
    settings = get_settings()
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    url = f"http://{bind_host}:{bind_port}/v1/daari/feedback"
    try:
        import httpx

        response = httpx.post(url, json={"trace_id": trace_id, "signal": signal}, timeout=5.0)
    except Exception as exc:
        typer.echo(f"Could not reach daari at {url}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if response.status_code == 404:
        typer.echo(f"No outcome recorded for trace {trace_id}.", err=True)
        raise typer.Exit(code=1)
    response.raise_for_status()
    typer.echo(f"Recorded {signal} for trace {trace_id}.")


@app.command()
def trace(
    trace_id: str | None = typer.Argument(None, help="Trace id; omit to list recent traces"),
    limit: int = typer.Option(10, help="How many recent traces to list"),
    host: str | None = typer.Option(None, help="Daemon host"),
    port: int | None = typer.Option(None, help="Daemon port"),
    output_format: str = typer.Option("text", "--format", help="Output format: text | markdown"),
    out: str | None = typer.Option(None, "--out", help="Write output to a file (client-shareable)"),
) -> None:
    """Show what daari did for a request (client-facing decision trace)."""
    settings = get_settings()
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    base = f"http://{bind_host}:{bind_port}/v1/daari/traces"
    url = f"{base}/{trace_id}" if trace_id else f"{base}?limit={limit}"
    try:
        import httpx

        response = httpx.get(url, timeout=5.0)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        typer.echo(f"Could not reach daari at {url}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if trace_id is None:
        typer.echo(f"{'trace_id':<18} {'tier':<6} {'category':<12} ts")
        for item in payload.get("traces", []):
            typer.echo(
                f"{item['trace_id']:<18} {str(item.get('tier')):<6}"
                f" {str(item.get('category')):<12} {item.get('ts', '')}"
            )
        return

    if output_format == "markdown" or out is not None:
        from daari.observability.render import trace_markdown

        _emit_or_write(trace_markdown(payload), out)
        return

    typer.echo(
        f"trace {payload['trace_id']}  tier={payload.get('tier')}  category={payload.get('category')}"
    )
    for step in payload.get("steps", []):
        detail = step.get("detail") or {}
        detail_text = "  ".join(f"{key}={value}" for key, value in detail.items())
        typer.echo(f"  +{step['elapsed_ms']:>5}ms  {step['step']:<14} {detail_text}")


@spend_app.command("reconcile")
def spend_reconcile(
    provider: str = typer.Option(
        ...,
        "--provider",
        help="Provider to reconcile against (currently: anthropic).",
    ),
    since: str = typer.Option(
        ..., "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    until: str | None = typer.Option(
        None,
        "--until",
        help="Exclusive end bound (ISO-8601 or relative). Defaults to now.",
    ),
    threshold_pct: float = typer.Option(
        5.0,
        "--threshold-pct",
        help="Exit nonzero when any model/day drift %% exceeds this value.",
    ),
    base_url: str = typer.Option(
        "",
        "--base-url",
        help="Anthropic API root (default https://api.anthropic.com).",
    ),
    credential: str = typer.Option(
        "global",
        "--credential",
        help=(
            "Ledger credential scope to compare: global (default; operator key), "
            "team or key (BYOK rows, supply that credential's analytics key), "
            "or all (every Anthropic-served row)."
        ),
    ),
) -> None:
    """Compare local spend ledger to Anthropic Usage/Cost Analytics (#2033)."""
    from datetime import datetime, timezone

    from daari.enterprise.analytics_reconcile import (
        AnalyticsReconcileError,
        format_excluded_summary,
        format_reconcile_table,
        reconcile,
        resolve_anthropic_admin_key,
    )
    from daari.enterprise.audit import parse_since
    from daari.enterprise.enforcement_sync import DEFAULT_BASE_URL
    from daari.observability.spend import spend_ledger_from_settings

    if (provider or "").strip().lower() != "anthropic":
        typer.echo(
            f"Unsupported --provider {provider!r}; only 'anthropic' is implemented.",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        cutoff = parse_since(since)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if until is not None and str(until).strip():
        try:
            until_cut = parse_since(str(until).strip())
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    else:
        until_cut = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    settings = get_settings()
    api_key = resolve_anthropic_admin_key(settings)
    if not api_key:
        typer.echo(
            "Anthropic admin/analytics API key missing — set "
            "anthropic.analytics_api_key (secret:// ok) or a frontier key.",
            err=True,
        )
        raise typer.Exit(code=1)
    ledger = spend_ledger_from_settings(settings)
    if not ledger.enabled:
        typer.echo("Spend log is disabled (settings: usage.spend.enabled).", err=True)
        raise typer.Exit(code=1)
    root = (base_url or "").strip() or DEFAULT_BASE_URL
    try:
        result = reconcile(
            api_key=api_key,
            ledger=ledger,
            since=cutoff,
            until=until_cut,
            threshold_pct=float(threshold_pct),
            base_url=root,
            credential=credential,
        )
    except AnalyticsReconcileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        typer.echo(f"reconcile failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(format_reconcile_table(result.rows))
    excluded_line = format_excluded_summary(result.excluded, credential=result.credential)
    if excluded_line:
        typer.echo(excluded_line)
    if result.exceeded:
        typer.echo(
            f"{len(result.exceeded)} row(s) exceed --threshold-pct "
            f"{result.threshold_pct:g}.",
            err=True,
        )
        raise typer.Exit(code=1)


@spend_app.command("export")
def spend_export(
    since: str = typer.Option(
        ..., "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    output_format: str = typer.Option("csv", "--format", help="csv or jsonl."),
    key: str | None = typer.Option(None, "--key", help="Exact virtual-key id."),
    team: str | None = typer.Option(None, "--team", help="Exact team id."),
    user: str | None = typer.Option(None, "--user", help="Exact end-user / user_id."),
    tier: str | None = typer.Option(
        None,
        "--tier",
        help="Exact spend tier (asr, translation, embed, L3-L6, ...).",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        help="Model SQL LIKE pattern (e.g. %:cloud for Ollama cloud egress).",
    ),
    usage_speed: str | None = typer.Option(
        None,
        "--usage-speed",
        help="Exact usage speed: fast or standard (Anthropic fast mode).",
    ),
) -> None:
    """Stream per-request spend rows for chargeback (#709)."""
    import csv
    import io

    from daari.enterprise.audit import parse_since
    from daari.observability.spend import (
        EXPORT_FIELDS,
        annotate_model_group,
        export_dict,
        spend_ledger_from_settings,
    )

    fmt = (output_format or "csv").strip().lower()
    if fmt not in {"csv", "jsonl"}:
        typer.echo("Only --format csv or jsonl is supported.", err=True)
        raise typer.Exit(code=1)
    try:
        cutoff = parse_since(since)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    settings = get_settings()
    ledger = spend_ledger_from_settings(settings)
    if not ledger.enabled:
        typer.echo("Spend log is disabled (settings: usage.spend.enabled).", err=True)
        raise typer.Exit(code=1)
    tier_filter = (tier or "").strip() or None
    user_filter = (user or "").strip() or None
    model_filter = (model or "").strip() or None
    speed_raw = (usage_speed or "").strip().lower() or None
    if speed_raw is not None and speed_raw not in {"fast", "standard"}:
        typer.echo("--usage-speed must be fast or standard.", err=True)
        raise typer.Exit(code=1)
    catalog = getattr(settings, "model_groups", None) or {}
    rows = (
        annotate_model_group(row, catalog)
        for row in ledger.iter_rows(
            since=cutoff,
            key_id=key,
            team_id=team,
            user_id=user_filter,
            tier=tier_filter,
            model=model_filter,
            usage_speed=speed_raw,
        )
    )
    if fmt == "jsonl":
        for row in rows:
            typer.echo(json.dumps(export_dict(row), separators=(",", ":"), sort_keys=True))
        return
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_FIELDS, lineterminator="\n")
    writer.writeheader()
    typer.echo(buffer.getvalue().rstrip("\n"))
    for row in rows:
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(export_dict(row))
        typer.echo(buffer.getvalue().rstrip("\n"))


@spend_app.command("report")
def spend_report(
    since: str = typer.Option(
        ..., "--since", help="ISO-8601 timestamp or relative window (7d, 12h)."
    ),
    until: str | None = typer.Option(
        None, "--until", help="Exclusive end bound (ISO-8601 or relative)."
    ),
    team: str | None = typer.Option(None, "--team", help="Exact team id."),
    key: str | None = typer.Option(None, "--key", help="Exact virtual-key id."),
    by_user: bool = typer.Option(False, "--by-user", help="Roll spend up per end-user / user_id."),
    by_tool: bool = typer.Option(
        False,
        "--by-tool",
        help="Roll spend up per MCP tool / provider id (falls back to model).",
    ),
    group_by: str | None = typer.Option(
        None,
        "--group-by",
        help=(
            "Comma-separated dims: model,team,key,user,tier,usage_speed,service_tier,"
            "completion_window,credential_source,frontier_slot_id,bill_to (#1931, #2314, #2377, #2403)."
        ),
    ),
    bucket: str | None = typer.Option(
        None,
        "--bucket",
        help="UTC time bucket: day, month, or hour (with --group-by). Minute is out of scope.",
    ),
    format: str = typer.Option(
        "table", "--format", help="table (default), csv, or json (with --group-by)."
    ),
) -> None:
    """Member, tool, or multi-dimension spend rollup for chargeback (#1132, #1217, #1931)."""
    import csv
    import io
    import json

    from daari.enterprise.audit import parse_since
    from daari.observability.spend import parse_group_by, spend_ledger_from_settings

    grouped = bool((group_by or "").strip())
    if grouped and (by_user or by_tool):
        typer.echo("Pass --group-by alone, or exactly one of --by-user / --by-tool.", err=True)
        raise typer.Exit(code=1)
    if not grouped and by_user == by_tool:
        typer.echo(
            "Pass --group-by <dims>, or exactly one of --by-user or --by-tool.",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        cutoff = parse_since(since)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    until_cut: str | None = None
    if until is not None and str(until).strip():
        try:
            until_cut = parse_since(str(until).strip())
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    settings = get_settings()
    ledger = spend_ledger_from_settings(settings)
    if not ledger.enabled:
        typer.echo("Spend log is disabled (settings: usage.spend.enabled).", err=True)
        raise typer.Exit(code=1)
    if grouped:
        try:
            dims = parse_group_by(group_by)
            entries = ledger.grouped_report(
                since=cutoff,
                until=until_cut,
                group_by=dims,
                bucket=bucket,
                team_id=team,
                key_id=key,
            )
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        if not entries:
            typer.echo("No spend rows matched.")
            return
        fmt = (format or "table").strip().lower()
        if fmt == "json":
            typer.echo(json.dumps(entries, separators=(",", ":"), sort_keys=True))
            return
        if fmt == "csv":
            fields = (
                (["bucket"] if bucket else [])
                + list(dims)
                + ["requests", "input_tokens", "output_tokens", "cost_usd", "cost_avoided_usd"]
            )
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for entry in entries:
                writer.writerow({k: entry.get(k, "") for k in fields})
            typer.echo(buffer.getvalue().rstrip("\n"))
            return
        if fmt != "table":
            typer.echo("format must be table, csv, or json.", err=True)
            raise typer.Exit(code=1)
        headers = (["bucket"] if bucket else []) + list(dims) + ["requests", "tokens", "cost $"]
        typer.echo(" ".join(f"{h:>12}" for h in headers))
        for entry in entries:
            tokens = int(entry.get("input_tokens") or 0) + int(entry.get("output_tokens") or 0)
            cells = []
            if bucket:
                cells.append(str(entry.get("bucket") or ""))
            for dim in dims:
                cells.append(str(entry.get(dim) or "(none)"))
            cells.append(str(entry["requests"]))
            cells.append(str(tokens))
            cells.append(f"{float(entry['cost_usd']):.4f}")
            typer.echo(" ".join(f"{c:>12}" for c in cells))
        return
    if by_tool:
        entries = ledger.by_tool(since=cutoff, team_id=team, key_id=key)
        if not entries:
            typer.echo("No spend rows matched.")
            return
        typer.echo(f"{'tool':<24} {'requests':>9} {'cost $':>10} {'avoided $':>10}")
        for entry in entries:
            typer.echo(
                f"{entry['tool'] or '(none)':<24} "
                f"{entry['requests']:>9} {entry['cost_usd']:>10.4f} "
                f"{entry['cost_avoided_usd']:>10.4f}"
            )
        return
    entries = ledger.by_user(since=cutoff, team_id=team, key_id=key)
    if not entries:
        typer.echo("No spend rows matched.")
        return
    typer.echo(f"{'user':<16} {'team':<14} {'requests':>9} {'cost $':>10} {'avoided $':>10}")
    for entry in entries:
        typer.echo(
            f"{entry['user_id'] or '(none)':<16} {entry['team_id']:<14} "
            f"{entry['requests']:>9} {entry['cost_usd']:>10.4f} "
            f"{entry['cost_avoided_usd']:>10.4f}"
        )


@app.command()
def prune(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print per-store counts that would be deleted; change nothing."
    ),
) -> None:
    """Apply observability.retention windows.

    Covers traces, ledger, spend, audit, shadow checks, tasks, batches, L0/L1
    cache (when cache_prune is set), and the request log.
    """
    from daari.observability.retention import run_sweep

    settings = get_settings()
    results = run_sweep(settings, dry_run=dry_run)
    if not results:
        typer.echo("Prune failed — see gateway log (retention.sweep_failed).")
        raise typer.Exit(code=1)
    typer.echo(("dry-run " if dry_run else "") + "prune")
    for row in results:
        status = "skipped (keep forever)" if row.skipped else f"{row.deleted} row(s)"
        extra = f"  cutoff={row.cutoff}" if row.cutoff else ""
        typer.echo(f"  {row.store:<8} {status}{extra}")


@app.command()
def erase(
    key: str | None = typer.Option(None, "--key", help="Virtual key id to erase."),
    team: str | None = typer.Option(None, "--team", help="Team id to erase."),
    user: str | None = typer.Option(None, "--user", help="End-user / user_id to erase."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print per-store match counts without deleting."
    ),
    yes: bool = typer.Option(
        False, "--yes", help="Confirm destructive apply (required without --dry-run)."
    ),
) -> None:
    """Erase subject-scoped data across spend, ledger, logs, files, and caches.

    Audit log rows are never rewritten; apply appends a compliance.erase event.
    See docs/developer/guides/operations/erasure.md.
    """
    from daari.compliance.erasure import ErasureSubject, erase_subject

    chosen = [("key", key), ("team", team), ("user", user)]
    active = [(kind, value) for kind, value in chosen if value]
    if len(active) != 1:
        typer.echo("Provide exactly one of --key, --team, or --user.", err=True)
        raise typer.Exit(code=1)
    if not dry_run and not yes:
        typer.echo("Refusing to erase without --yes (or pass --dry-run).", err=True)
        raise typer.Exit(code=1)
    kind, value = active[0]
    settings = get_settings()
    try:
        subject = ErasureSubject(kind=kind, value=value)  # type: ignore[arg-type]
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    result = erase_subject(settings, subject, dry_run=dry_run, actor="cli")
    typer.echo(("dry-run " if dry_run else "") + f"erase {kind}={subject.value}")
    for row in result.stores:
        if dry_run and row.matched < 0:
            typer.echo(f"  {row.store}: unknown")
            continue
        count = row.matched if dry_run else row.deleted
        typer.echo(f"  {row.store:<12} {count} row(s)")


@backup_app.command("create")
def backup_create(
    archive: Path = typer.Argument(..., help="Destination .tar.gz archive path."),
    encrypt: str | None = typer.Option(
        None,
        "--encrypt",
        help="Encrypt archive with openssl or age (default: plaintext).",
    ),
    passphrase_env: str = typer.Option(
        "DAARI_BACKUP_PASS",
        "--passphrase-env",
        help="Env var holding the openssl passphrase when --encrypt openssl.",
    ),
    age_recipient: str | None = typer.Option(
        None,
        "--age-recipient",
        help="age recipient (age1…) when --encrypt age; else DAARI_BACKUP_AGE_RECIPIENT.",
    ),
    require_pg_dump: bool = typer.Option(
        False,
        "--require-pg-dump",
        help=(
            "Fail if any Postgres-backed store could not be embedded "
            "(pg_dump missing or dump error). Default: leave those stores external."
        ),
    ),
    consistent: bool = typer.Option(
        False,
        "--consistent",
        help=(
            "App-consistent snapshot: refuse a live /health, checkpoint SQLite WAL, "
            "and dump all Postgres tables in one pg_dump (#1678). Fast path remains "
            "the default without this flag."
        ),
    ),
    allow_running_server: bool = typer.Option(
        False,
        "--i-know-server-is-running",
        help="With --consistent, proceed even if GET /health succeeds (best-effort).",
    ),
) -> None:
    """Snapshot durable sqlite/JSONL/dir stores into one versioned archive."""
    from daari.ops.backup import BackupError, create_backup, encrypt_backup_archive

    settings = get_settings()
    method = (encrypt or "").strip().lower() or None
    if method is not None and method not in {"openssl", "age"}:
        typer.echo("--encrypt must be openssl or age", err=True)
        raise typer.Exit(code=1)
    try:
        manifest = create_backup(
            settings,
            archive,
            require_pg_dump=require_pg_dump,
            consistent=consistent,
            allow_running_server=allow_running_server,
        )
        written: Path = archive
        if method is not None:
            written = encrypt_backup_archive(
                archive,
                method,  # type: ignore[arg-type]
                passphrase_env=passphrase_env,
                age_recipient=age_recipient,
            )
    except BackupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {written}")
    typer.echo(
        f"daari={manifest.daari_version} schema={manifest.archive_schema_version} "
        f"stores={len(manifest.stores)}"
    )
    for row in manifest.stores:
        if row.get("backend") == "embedded":
            typer.echo(
                f"  {row['name']:<14} embedded  {row.get('archive_path')} "
                f"({row.get('size_bytes')} bytes)"
            )
        elif row.get("backend") == "postgres" or row.get("external"):
            typer.echo(f"  {row['name']:<14} external  {row.get('pg_dump')}")
        else:
            status = "included" if row.get("present") else "missing"
            typer.echo(f"  {row['name']:<14} {status}")


@backup_app.command("restore")
def backup_restore(
    archive: Path = typer.Argument(
        ..., help="Source .tar.gz / .tar.gz.enc / .tar.gz.age archive path."
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite existing same-version store files at restore targets.",
    ),
    i_know_server_is_stopped: bool = typer.Option(
        False,
        "--i-know-server-is-stopped",
        help=(
            "Allow restore when GET /health succeeds. Prefer stopping daari first "
            "to avoid SQLite WAL corruption."
        ),
    ),
    passphrase_env: str = typer.Option(
        "DAARI_BACKUP_PASS",
        "--passphrase-env",
        help="Env var holding the openssl passphrase for .tar.gz.enc archives.",
    ),
    age_identity: str | None = typer.Option(
        None,
        "--age-identity",
        help="age identity file for .tar.gz.age; else DAARI_BACKUP_AGE_IDENTITY.",
    ),
    restore_pg: bool = typer.Option(
        False,
        "--restore-pg",
        help=(
            "Load embedded stores/pg/*.sql dumps via psql into observability.postgres_url "
            "when psql is on PATH."
        ),
    ),
) -> None:
    """Restore durable stores from an archive onto the configured data paths."""
    from daari.ops.backup import BackupError, restore_backup

    settings = get_settings()
    try:
        manifest = restore_backup(
            settings,
            archive,
            force=force,
            allow_running_server=i_know_server_is_stopped,
            passphrase_env=passphrase_env,
            age_identity=age_identity,
            restore_pg=restore_pg,
        )
    except BackupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"restored {archive}")
    typer.echo(f"daari={manifest.daari_version} schema={manifest.archive_schema_version}")
    from daari.ops.backup import archive_is_consistent
    from daari.setup.doctor import _postgres_store_backends

    if _postgres_store_backends(settings) and not archive_is_consistent(manifest):
        typer.echo(
            "warning: restoring a non-consistent archive onto a Postgres-backed "
            "fleet; spend and keys may not match. Prefer an archive created with "
            "--consistent.",
            err=True,
        )
    for row in manifest.stores:
        if row.get("backend") != "embedded" or not row.get("present"):
            continue
        rel = row.get("archive_path")
        if restore_pg:
            typer.echo(f"  {row['name']:<14} pg-restored  {rel}")
        else:
            typer.echo(
                f"  {row['name']:<14} embedded   extract {rel} then "
                f"psql --dbname=$DSN -f … (or re-run with --restore-pg)"
            )


@app.command("usage")
@app.command()
def report(
    days: int = typer.Option(7, help="Number of days to include"),
    host: str | None = typer.Option(None, help="Daemon host"),
    port: int | None = typer.Option(None, help="Daemon port"),
    output_format: str = typer.Option(
        "text", "--format", help="Output format: text | markdown | json"
    ),
    out: str | None = typer.Option(None, "--out", help="Write output to a file (client-shareable)"),
    by_client: bool = typer.Option(False, "--by-client", help="Break usage down per client id"),
    by_team: bool = typer.Option(False, "--by-team", help="Roll usage up by virtual-key team"),
    by_user: bool = typer.Option(
        False, "--by-user", help="Break usage down per OpenAI user on each client id"
    ),
) -> None:
    """Show persisted usage and estimated frontier savings."""
    settings = get_settings()
    bind_host = host or settings.server.host
    bind_port = port or settings.server.port
    url = f"http://{bind_host}:{bind_port}/v1/daari/report?days={days}"
    try:
        import httpx

        response = httpx.get(url, timeout=5.0)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        typer.echo(f"Could not reach daari at {url}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    fmt = (output_format or "text").strip().lower()
    if fmt == "json":
        import json

        # Same shape as GET /v1/daari/report (totals, frontier, request_quotas, …).
        _emit_or_write(json.dumps(payload, indent=2, sort_keys=False), out)
        return

    if fmt == "markdown" or out is not None:
        from daari.observability.render import report_markdown

        _emit_or_write(report_markdown(payload, days=days), out)
        return

    if not payload.get("enabled", False):
        typer.echo("Usage ledger is disabled (settings: usage.enabled).")
        return
    totals = payload.get("totals", {})
    typer.echo(f"daari usage report (last {days} days)")
    typer.echo("")
    typer.echo(f"{'day':<12} {'requests':>9} {'cache hits':>11} {'prompt ch':>10} {'compl ch':>9}")
    for entry in payload.get("days", []):
        typer.echo(
            f"{entry['day']:<12} {entry['requests']:>9} {entry['cache_hits']:>11}"
            f" {entry['prompt_chars']:>10} {entry['completion_chars']:>9}"
        )
    typer.echo("")
    typer.echo(f"total requests:    {totals.get('requests', 0)}")
    typer.echo(f"cache hits:        {totals.get('cache_hits', 0)}")
    typer.echo(f"local requests:    {totals.get('local_requests', 0)}")
    typer.echo(f"frontier requests: {totals.get('frontier_requests', 0)}")
    typer.echo(f"estimated saved:   ${totals.get('estimated_saved_usd', 0.0):.4f}")

    frontier = payload.get("frontier") or {}
    if frontier.get("daily_budget_usd") or frontier.get("monthly_budget_usd"):
        typer.echo("")
        typer.echo(
            f"frontier budget:   state={frontier.get('budget_state', 'ok')}"
            f" today=${frontier.get('today_spend_usd', 0.0):.4f}"
            f"/{frontier.get('daily_budget_usd', 0.0) or '∞'}"
            f" month=${frontier.get('month_spend_usd', 0.0):.4f}"
            f"/{frontier.get('monthly_budget_usd', 0.0) or '∞'}"
        )

    deprecations = payload.get("deprecations") or []
    if deprecations:
        typer.echo("")
        typer.echo("deprecations (models with a lifecycle date and ledger traffic):")
        for row in deprecations:
            successor = row.get("successor_model") or "-"
            source = row.get("deprecation_source") or "-"
            typer.echo(
                f"  {row.get('model')}  retires {row.get('retires_at') or '-'}"
                f"  deprecated {row.get('deprecated_at') or '-'}"
                f"  successor: {successor}  source: {source}"
                f"  requests: {int(row.get('requests') or 0)}"
            )
            for key_row in row.get("by_key") or []:
                typer.echo(
                    f"    key {key_row.get('key_id')}: {int(key_row.get('requests') or 0)}"
                )
            for team_row in row.get("by_team") or []:
                typer.echo(
                    f"    team {team_row.get('team_id')}: {int(team_row.get('requests') or 0)}"
                )

    performance = payload.get("performance_alerts") or []
    if performance:
        typer.echo("")
        typer.echo("performance alerts (spikes vs the prior 7 days):")
        for row in performance:
            typer.echo(
                f"  {row.get('kind')}  resource={row.get('resource')}"
                f"  recent={row.get('recent')}  baseline={row.get('baseline')}"
            )

    credential_spend = payload.get("frontier_credential_spend") or []
    if credential_spend:
        typer.echo("")
        typer.echo("frontier spend by credential (global | team | key × slot):")
        typer.echo(f"  {'credential':<12} {'slot':<18} {'requests':>9} {'cost $':>10}")
        for row in credential_spend:
            typer.echo(
                f"  {row.get('credential_source') or '(unknown)':<12} "
                f"{row.get('frontier_slot_id') or '(none)':<18} "
                f"{int(row.get('requests', 0)):>9} {float(row.get('cost_usd', 0.0)):>10.4f}"
            )

    quotas = payload.get("request_quotas") or []
    if quotas:
        typer.echo("")
        typer.echo(
            f"{'key':<18} {'scope':<6} {'window':<6} {'used':>6} {'cap':>6} {'left':>6} soft"
        )
        for row in quotas:
            soft = "yes" if row.get("soft") else "-"
            typer.echo(
                f"{row.get('key_id', ''):<18} {row.get('scope', ''):<6} "
                f"{row.get('window', ''):<6} {int(row.get('used', 0)):>6} "
                f"{int(row.get('cap', 0)):>6} {int(row.get('remaining', 0)):>6} {soft}"
            )

    if by_client:
        clients = payload.get("clients") or []
        typer.echo("")
        if not clients:
            typer.echo("No per-client usage recorded yet.")
        else:
            typer.echo(
                f"{'client':<14} {'requests':>9} {'cache hits':>11} {'frontier':>9} {'saved $':>9}"
            )
            for entry in clients:
                typer.echo(
                    f"{entry['client_id']:<14} {entry['requests']:>9} "
                    f"{entry['cache_hits']:>11} {entry['frontier_requests']:>9} "
                    f"{entry['estimated_saved_usd']:>9.4f}"
                )

    if by_team:
        teams = payload.get("teams") or []
        typer.echo("")
        if not teams:
            typer.echo("No per-team usage recorded yet.")
        else:
            typer.echo(
                f"{'team':<14} {'requests':>9} {'cache hits':>11} {'frontier':>9}"
                f" {'rpm':>5} {'tpm':>7} {'saved $':>9}"
            )
            for entry in teams:
                typer.echo(
                    f"{entry['team']:<14} {entry['requests']:>9} "
                    f"{entry['cache_hits']:>11} {entry['frontier_requests']:>9} "
                    f"{entry.get('rpm', 0):>5} {entry.get('tpm', 0):>7} "
                    f"{entry['estimated_saved_usd']:>9.4f}"
                )

    if by_user:
        users = payload.get("users") or []
        typer.echo("")
        if not users:
            typer.echo("No per-user usage recorded yet.")
        else:
            typer.echo(
                f"{'client':<14} {'user':<14} {'requests':>9} {'cache hits':>11}"
                f" {'frontier':>9} {'saved $':>9}"
            )
            for entry in users:
                typer.echo(
                    f"{entry['client_id']:<14} {entry['user_id']:<14} {entry['requests']:>9} "
                    f"{entry['cache_hits']:>11} {entry['frontier_requests']:>9} "
                    f"{entry['estimated_saved_usd']:>9.4f}"
                )

    trust = payload.get("cache_trust") or {}
    false_hits = trust.get("false_hit_rates") or {}
    if false_hits:
        typer.echo("")
        typer.echo("cache trust (shadow-sampled L1 false-hit rate):")
        for category in sorted(false_hits):
            row = false_hits[category]
            typer.echo(
                f"  {category:<14} {row['false_hit_rate'] * 100:>5.1f}%"
                f" ({row['disagreements']}/{row['samples']} sampled hits)"
            )

    divergence = payload.get("tier_divergence") or {}
    if divergence:
        typer.echo("")
        typer.echo("tier divergence (shadow-replayed local answers vs comparison tier):")
        for category in sorted(divergence):
            row = divergence[category]
            compare = ",".join(sorted(row.get("compare_tiers") or {}))
            typer.echo(
                f"  {category:<14} {row['divergence_rate'] * 100:>5.1f}% diverged"
                f" ({row['agreements']}/{row['samples']} agreed vs {compare})"
            )


@web_ui_app.command("serve")
def serve_web_ui(
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(11437, help="Bind port"),
    api_base_url: str = typer.Option(
        "http://127.0.0.1:11435",
        "--api-base-url",
        help="Base URL for daari daemon (without /v1).",
    ),
) -> None:
    """Serve static local dashboard for daari stats."""
    ui_root = Path(__file__).resolve().parents[2] / "packages" / "web-ui"
    if not (ui_root / "index.html").is_file():
        typer.echo(f"web-ui bundle missing at {ui_root}", err=True)
        raise typer.Exit(code=1)

    ui_server = FastAPI(title="daari-web-ui", version="0.1.0")
    normalized_api_base = api_base_url.rstrip("/")

    @ui_server.get("/web-ui-config.js")
    async def web_ui_config() -> PlainTextResponse:
        payload = f"window.__DAARI_WEB_UI_CONFIG__ = {{ apiBaseUrl: {json.dumps(normalized_api_base)} }};\n"
        return PlainTextResponse(payload, media_type="application/javascript")

    ui_server.mount("/", StaticFiles(directory=str(ui_root), html=True), name="web-ui")

    typer.echo(f"daari web-ui serving on http://{host}:{port} (api: {normalized_api_base})")
    uvicorn.run(
        ui_server,
        host=host,
        port=port,
        log_level="info",
    )


@app.command()
def profile(
    show: bool = typer.Option(
        False, "--show", help="Print the stored profile without re-benchmarking"
    ),
    models: str | None = typer.Option(
        None, help="Comma-separated models to benchmark (default: configured L3/L4/L5)"
    ),
) -> None:
    """Benchmark local models on this hardware (tokens/sec, latency, load)."""
    import asyncio as _asyncio

    from daari.router.model_profile import ModelProfileStore, benchmark_models

    store = ModelProfileStore()
    if show:
        data = store.load()
        if not data:
            typer.echo("No profile stored yet. Run `daari profile` to benchmark.")
            return
        typer.echo(f"{'model':<24} {'latency ms':>10} {'load ms':>9} {'tok/s':>7}")
        for model in sorted(data):
            entry = data[model]
            tps = entry.get("tokens_per_second")
            typer.echo(
                f"{model:<24} {entry.get('latency_ms', 0):>10.0f} "
                f"{entry.get('load_ms', 0):>9.0f} {tps if tps is not None else '-':>7}"
            )
        return

    settings = get_settings()
    if models:
        target_models = [m.strip() for m in models.split(",") if m.strip()]
    else:
        target_models = list(
            dict.fromkeys([settings.models.l3, settings.models.l4, settings.models.l5])
        )
    typer.echo(f"Benchmarking {len(target_models)} model(s) — one short generation each...")
    results = _asyncio.run(benchmark_models(settings.ollama.base_url.rstrip("/"), target_models))
    if not results:
        typer.echo("No models could be benchmarked. Is Ollama running?", err=True)
        raise typer.Exit(code=1)
    merged = {**store.load(), **results}
    store.save(merged)
    for model, entry in results.items():
        tps = entry.get("tokens_per_second")
        typer.echo(
            f"{model}: {entry['latency_ms']:.0f} ms wall, "
            f"load {entry['load_ms']:.0f} ms, {tps if tps is not None else '-'} tok/s"
        )
    typer.echo(f"Saved to {store.path}")


@config_app.command("validate")
def config_validate(
    path: Path | None = typer.Argument(None, help="Config file (default ~/.daari/config.yaml)."),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Also honored by daari serve. Validate always reports unknown keys.",
    ),
) -> None:
    """Report unknown keys, type errors, and out-of-range values. Exit 1 on findings."""
    from daari.config.settings import Settings, assemble_config
    from daari.config.validate import config_findings

    del strict  # validate always reports; flag exists so the help matches serve
    if path is not None and not path.is_file():
        typer.echo(f"config file not found: {path}", err=True)
        raise typer.Exit(code=1)
    user, merged = assemble_config(path)
    findings = config_findings(user, merged, Settings)
    if not findings:
        typer.echo("config ok")
        return
    for finding in findings:
        typer.echo(finding, err=True)
    raise typer.Exit(code=1)


@app.command()
def doctor(
    tunnel: bool = typer.Option(
        False,
        "--tunnel",
        help="Also verify a public tunnel health endpoint.",
    ),
    tunnel_url: str | None = typer.Option(
        None,
        "--tunnel-url",
        help="Tunnel URL to check (defaults to DAARI_TUNNEL_URL when --tunnel is set).",
    ),
    suggest_models: bool = typer.Option(
        False,
        "--suggest-models",
        help="Print a VRAM/RAM-aware L3/L4/L5 stack recommendation (issue #113).",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Treat optional checks (e.g. pending store migrate) as required (#942).",
    ),
) -> None:
    """Verify Python, config, Ollama, model, fleet artifact backends, and optional daemon."""
    if suggest_models:
        from daari.router.capabilities import detect_system_ram_gb, suggest_models_for_vram

        ram = detect_system_ram_gb()
        suggestion = suggest_models_for_vram(ram or 16.0)
        typer.echo(f"Detected RAM: {ram if ram is not None else 'unknown'} GiB")
        typer.echo(f"Suggested L3: {suggestion['l3']}")
        typer.echo(f"Suggested L4: {suggestion['l4']}")
        typer.echo(f"Suggested L5: {suggestion['l5']}")
        typer.echo(suggestion["note"])
        return
    settings = get_settings()
    resolved_tunnel_url = tunnel_url
    if tunnel and not resolved_tunnel_url:
        resolved_tunnel_url = os.environ.get("DAARI_TUNNEL_URL")
        if not resolved_tunnel_url:
            typer.echo(
                "Tunnel check requested but no tunnel URL provided. "
                "Pass --tunnel-url or set DAARI_TUNNEL_URL.",
                err=True,
            )
            raise typer.Exit(code=1)
    results = run_doctor(settings, tunnel_url=resolved_tunnel_url, strict=strict)
    for result in results:
        mark = "✓" if result.ok else "✗"
        suffix = " (optional)" if result.optional else ""
        typer.echo(f"  {mark} {result.name}{suffix}: {result.detail}")
    from daari.pricing import pricing_warnings

    for warning in pricing_warnings(settings):
        typer.echo(f"  ! pricing: {warning}")
    code = doctor_exit_code(results)
    if code != 0:
        raise typer.Exit(code=code)


@app.command()
def migrate(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Inspect stores and print pending additive migrations without applying.",
    ),
    downgrade: bool = typer.Option(
        False,
        "--downgrade",
        help=(
            "Reverse the latest additive Postgres column batch (dry-run with "
            "--dry-run); no-ops when nothing to reverse (#1895)."
        ),
    ),
) -> None:
    """Open durable stores (or dry-run inspect) and report schema migrate status (#942)."""
    from daari.setup.migrate import inspect_stores, run_migrate

    settings = get_settings()
    lines = run_migrate(settings, dry_run=dry_run, downgrade=downgrade)
    for line in lines:
        typer.echo(line)
    if dry_run and not downgrade:
        notes = inspect_stores(settings)
        if any(not n.additive_safe for n in notes):
            raise typer.Exit(code=1)


def _echo_onboard_report(report: OnboardReport) -> None:
    for step in report.steps:
        mark = "✓" if step.ok else "✗"
        typer.echo(f"  {mark} {step.name}: {step.detail}")
    if report.pulled:
        typer.echo("Pulled: " + ", ".join(report.pulled))
    if report.next_steps:
        typer.echo("Next steps:")
        for item in report.next_steps:
            typer.echo(f"  {item}")


@app.command()
def onboard(
    yes: bool = typer.Option(False, "--yes", help="Non-interactive (default path; no prompts)."),
    run_doctor: bool = typer.Option(
        True, "--run-doctor/--no-run-doctor", help="Run doctor at end."
    ),
    pull: bool = typer.Option(True, "--pull/--no-pull", help="Pull missing default models."),
    pull_l4: bool = typer.Option(False, "--pull-l4", help="Also pull optional L4 model."),
    pull_l5: bool = typer.Option(False, "--pull-l5", help="Also pull optional L5 model."),
    minimal: bool = typer.Option(False, "--minimal", help="Pull L3 only (skip embed)."),
    warm: bool = typer.Option(
        False,
        "--warm/--no-warm",
        help="After pull, load configured tier + embed models into Ollama (daari models warm).",
    ),
    serve: bool = typer.Option(
        False,
        "--serve/--no-serve",
        help="Start daari serve in the background after a successful onboard.",
    ),
) -> None:
    """First-run for pip/brew: probe Ollama, pull default models, run doctor."""
    _ = yes
    report = run_onboard(
        get_settings(),
        pull=pull,
        run_doctor=run_doctor,
        pull_l4=pull_l4,
        pull_l5=pull_l5,
        minimal=minimal,
        warm=warm,
        start_serve=serve,
    )
    _echo_onboard_report(report)
    if not report.ready:
        raise typer.Exit(code=1)


@app.command("install")
def install(
    run_doctor: bool = typer.Option(
        True, "--run-doctor/--no-run-doctor", help="Run doctor at end."
    ),
    pull_l4: bool = typer.Option(False, "--pull-l4", help="Also pull optional L4 model."),
    pull_l5: bool = typer.Option(False, "--pull-l5", help="Also pull optional L5 model."),
    minimal: bool = typer.Option(False, "--minimal", help="Pull L3 only (skip embed)."),
) -> None:
    """Source-tree wrapper for install.sh; pip/brew falls back to onboard."""
    repo_root = Path(__file__).resolve().parents[2]
    script = repo_root / "scripts" / "install.sh"
    if not script.is_file():
        report = run_onboard(
            get_settings(),
            pull=True,
            run_doctor=run_doctor,
            pull_l4=pull_l4,
            pull_l5=pull_l5,
            minimal=minimal,
        )
        _echo_onboard_report(report)
        if not report.ready:
            raise typer.Exit(code=1)
        return

    env = dict(
        **{
            "RUN_DOCTOR": "1" if run_doctor else "0",
            "PULL_L4": "1" if pull_l4 else "0",
            "PULL_L5": "1" if pull_l5 else "0",
            "MINIMAL": "1" if minimal else "0",
        }
    )
    merged_env = {**os.environ, **env}
    result = subprocess.run(
        ["/bin/bash", str(script)],
        cwd=str(repo_root),
        env=merged_env,
        check=False,
    )
    if result.returncode != 0:
        raise typer.Exit(code=result.returncode)


@service_app.command("install")
def service_install(
    now: bool = typer.Option(False, "--now", help="Enable and start the service after writing it."),
) -> None:
    """Write a user systemd unit or launchd plist, optionally enabling it with --now."""
    try:
        spec = install_service(get_settings(), now=now)
    except UnsupportedPlatformError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    except ServiceCommandError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Wrote {spec.kind} unit: {spec.path}")
    if spec.commands:
        for command in spec.commands:
            typer.echo(f"Ran: {' '.join(command)}")
    elif spec.kind == "systemd":
        typer.echo("Enable with: systemctl --user enable --now daari.service")
    else:
        typer.echo(f"Load with: launchctl load {spec.path}")
    typer.echo(f"Logs: {spec.log_path}")


@service_app.command("status")
def service_status_cmd() -> None:
    """Report whether the user service file exists."""
    try:
        state = service_status()
    except UnsupportedPlatformError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(state)


@service_app.command("restart")
def service_restart_cmd() -> None:
    """Restart the user service so config.yaml edits take effect."""
    try:
        commands = restart_service()
    except (UnsupportedPlatformError, ServiceNotInstalledError, ServiceCommandError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    for command in commands:
        typer.echo(f"Ran: {' '.join(command)}")
    typer.echo("daari service restarted.")


@service_app.command("uninstall")
def service_uninstall(
    now: bool = typer.Option(False, "--now", help="Stop and disable the service before removing."),
) -> None:
    """Remove the user unit/plist this command created."""
    try:
        removed = uninstall_service(now=now)
    except UnsupportedPlatformError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    except ServiceCommandError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if removed:
        typer.echo("Removed daari user service file.")
    else:
        typer.echo("No daari user service file found.")


@app.command("configure")
def configure_command(
    client: str = typer.Argument(
        ...,
        help=(
            "Client to configure (cursor, claude-code, vscode, claude-desktop, "
            "chatgpt-desktop, codex, gemini-cli, intellij, opencode)."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help="Override gateway base URL (default: http://host:port/v1 from config).",
    ),
) -> None:
    """One-command client onboarding — write settings and print a verify curl (#445)."""
    from daari.cli.configure import configure_client

    configure_client(client, dry_run=dry_run, force=force, base_url=base_url)


@setup_app.callback(invoke_without_command=True)
def setup_main(
    ctx: typer.Context,
    undo: str | None = typer.Option(
        None,
        "--undo",
        metavar="TOOL",
        help="Restore the latest backup for a setup tool.",
    ),
) -> None:
    """Interactive setup wizard, or undo a previous setup."""
    if undo:
        from daari.clients.registry import default_registry

        registry = default_registry()
        recipe = registry.get(undo)
        if recipe is None:
            typer.echo(f"Unknown setup tool: {undo}", err=True)
            raise typer.Exit(code=1)
        try:
            result = recipe.undo()
        except FileNotFoundError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        if getattr(result, "backup_dir", None) is None:
            typer.echo("No backup existed — removed daari-managed settings instead.")
        else:
            typer.echo(f"Restored backup from {result.backup_dir}")
        for path in result.files_restored:
            typer.echo(f"  - {path}")
        raise typer.Exit()

    if ctx.invoked_subcommand is None:
        run_setup_wizard()


@setup_app.command("cursor")
def setup_cursor(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help="Override OpenAI-compatible base URL (defaults to local daari /v1).",
    ),
    tunnel: bool = typer.Option(
        False,
        "--tunnel",
        help="Use an HTTPS cloudflared tunnel for Cursor E2E (required for Cursor cloud BYOK).",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="Non-interactive: pull the L4 model automatically when missing.",
    ),
    daemonize: bool = typer.Option(
        False,
        "--daemonize",
        help="Start daari serve if needed and leave the tunnel running in the background.",
    ),
) -> None:
    """Configure Cursor to use the daari OpenAI-compat gateway."""
    if tunnel and base_url:
        typer.echo("Use either --tunnel or --base-url, not both.", err=True)
        raise typer.Exit(code=1)

    resolved_base_url = _normalize_openai_base_url(base_url) if base_url else None
    tunnel_process: subprocess.Popen[str] | None = None

    if daemonize and not ensure_local_daemon(get_settings()):
        typer.echo(
            "Could not start daari serve. Run `daari serve` in another terminal and retry.",
            err=True,
        )
        raise typer.Exit(code=1)

    if tunnel:
        tunnel_from_env = os.environ.get("DAARI_TUNNEL_URL")
        if tunnel_from_env:
            resolved_base_url = _normalize_openai_base_url(tunnel_from_env)
            typer.echo(f"Using DAARI_TUNNEL_URL: {resolved_base_url}")
        else:
            if shutil.which("cloudflared") is None:
                typer.echo(
                    "cloudflared is required for --tunnel. Install it with: brew install cloudflared",
                    err=True,
                )
                raise typer.Exit(code=1)
            typer.echo("Starting cloudflared tunnel for http://127.0.0.1:11435 ...")
            try:
                tunnel_process, tunnel_url = _start_cloudflared_tunnel()
            except RuntimeError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(code=1) from exc
            if not wait_for_tunnel_health(tunnel_url):
                typer.echo(
                    f"Tunnel URL discovered but health probe failed: {tunnel_url}/health", err=True
                )
                if tunnel_process.poll() is None:
                    tunnel_process.terminate()
                raise typer.Exit(code=1)
            resolved_base_url = _normalize_openai_base_url(tunnel_url)
            typer.echo(f"Tunnel ready: {resolved_base_url}")

    apply_cursor_setup(
        dry_run=dry_run,
        force=force,
        base_url=resolved_base_url,
        yes=yes,
        secure=tunnel,
    )

    if tunnel_process is None:
        return
    if dry_run:
        tunnel_process.terminate()
        return

    typer.echo("\nCursor now points to the HTTPS tunnel URL.")
    typer.echo("Inference remains local in your daari daemon; Cursor's HTTP hop is public.")
    if daemonize:
        typer.echo(
            f"Tunnel left running in the background (pid {tunnel_process.pid}). "
            "Stop it with: kill that pid."
        )
        return
    typer.echo("Keep this command running while using Cursor. Press Ctrl+C to stop the tunnel.")

    try:
        exit_code = tunnel_process.wait()
        if exit_code != 0:
            typer.echo(f"cloudflared exited with code {exit_code}", err=True)
            raise typer.Exit(code=exit_code)
    except KeyboardInterrupt:
        typer.echo("\nStopping cloudflared tunnel...")
    finally:
        if tunnel_process.poll() is None:
            tunnel_process.terminate()
            try:
                tunnel_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                tunnel_process.kill()
                tunnel_process.wait(timeout=2)


@setup_app.command("intellij")
def setup_intellij(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
) -> None:
    """Configure IntelliJ helpers for daari OpenAI-compatible setup."""
    apply_intellij_setup(dry_run=dry_run, force=force)


@setup_app.command("vscode")
def setup_vscode(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
) -> None:
    """Configure VS Code settings for daari OpenAI-compatible setup."""
    apply_vscode_setup(dry_run=dry_run, force=force)


@setup_app.command("codex")
def setup_codex(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show Codex CLI steps without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Accepted for parity; Codex config files are not written.",
    ),
) -> None:
    """Print Codex CLI steps (OpenAI /v1 or Ollama host; no config writes)."""
    apply_codex_setup(dry_run=dry_run, force=force)


@setup_app.command("gemini-cli")
def setup_gemini_cli(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the Gemini CLI notice without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Accepted for parity; Gemini CLI config files are not written.",
    ),
) -> None:
    """Explain that the native Gemini API is not a daari surface (no config writes)."""
    apply_gemini_cli_setup(dry_run=dry_run, force=force)


@setup_app.command("opencode")
def setup_opencode(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show OpenCode steps without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Accepted for parity; OpenCode config files are not written.",
    ),
) -> None:
    """Print OpenCode steps (OpenAI /v1 provider snippet; no config writes)."""
    apply_opencode_setup(dry_run=dry_run, force=force)


@setup_app.command("chatgpt-desktop")
def setup_chatgpt_desktop(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the Ollama host steps without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Accepted for parity; ChatGPT Desktop preferences are not written.",
    ),
) -> None:
    """Print ChatGPT Desktop Ollama-host steps (no app preference writes)."""
    apply_chatgpt_desktop_setup(dry_run=dry_run, force=force)


@setup_app.command("claude-code")
def setup_claude_code(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
) -> None:
    """One-click: merge ANTHROPIC_BASE_URL env into ~/.claude/settings.json."""
    apply_claude_code_setup(dry_run=dry_run, force=force)


@setup_app.command("claude-desktop")
def setup_claude_desktop(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
) -> None:
    """One-click: write a Claude Desktop third-party gateway config pointing at daari."""
    apply_claude_desktop_setup(dry_run=dry_run, force=force)


@setup_app.command("all")
def setup_all(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show planned changes without writing files.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-apply even when already configured.",
    ),
) -> None:
    """Detect installed clients and apply all relevant setup recipes."""
    apply_all_setups(dry_run=dry_run, force=force)


@setup_app.command("models")
def setup_models(
    tier: str = typer.Option("l3", "--tier", help="Model tier to configure (l3|l4)."),
    model: str | None = typer.Option(None, "--model", help="Model name (non-interactive)."),
    list_models: bool = typer.Option(False, "--list", help="Show current tier map."),
    flint: bool = typer.Option(
        False,
        "--flint",
        help="Apply optional Flint L4 coding recipe (models.l4=flint; Ollama ≥ 0.40.9).",
    ),
    mimo: bool = typer.Option(
        False,
        "--mimo",
        help=(
            "Apply optional MiMo V2.6 L4 code/agent recipe "
            "(models.l4=mimo-v2.6; Ollama ≥ 0.40.15)."
        ),
    ),
    ripple: bool = typer.Option(
        False,
        "--ripple",
        help=(
            "Apply optional Ripple Preview L5 agentic-coding recipe "
            "(models.l5=ripple-preview; Ollama ≥ 0.40.16; ~40 GB+ quantized)."
        ),
    ),
    nemotron_bolt: bool = typer.Option(
        False,
        "--nemotron-bolt",
        help=(
            "Apply optional Nemotron 3.5 Bolt E4B L3 VLM recipe "
            "(models.l3=nemotron-3.5-bolt:e4b; Ollama ≥ 0.40.10)."
        ),
    ),
    lfm3: bool = typer.Option(
        False,
        "--lfm3",
        help=(
            "Apply optional LFM3 L3 local-agent recipe "
            "(models.l3=lfm3; Ollama ≥ 0.40.12; "
            "Linux/Windows/macOS ≥ 0.40.13, Apple from 0.40.12)."
        ),
    ),
    lfm3_vl: bool = typer.Option(
        False,
        "--lfm3-vl",
        help=(
            "Apply optional LFM3-VL L4 vision recipe "
            "(models.l4=lfm3-vl; Ollama ≥ 0.40.12; "
            "Linux/Windows/macOS ≥ 0.40.13, Apple from 0.40.12)."
        ),
    ),
    lfm3_audio: bool = typer.Option(
        False,
        "--lfm3-audio",
        help=(
            "Apply optional LFM3-Audio speech-only recipe "
            "(tts/asr → ollama.base_url/v1 + model=lfm3-audio; "
            "Ollama ≥ 0.40.12; does not set models.l4)."
        ),
    ),
    lfm3_omni: bool = typer.Option(
        False,
        "--lfm3-omni",
        help=(
            "Apply optional LFM3-Omni speech recipe "
            "(tts/asr → ollama.base_url/v1 + model=lfm3-omni; "
            "Ollama ≥ 0.40.13; optional L4 chat path in recipe note)."
        ),
    ),
    safeguard: bool = typer.Option(
        False,
        "--safeguard",
        help=(
            "Apply optional gpt-oss-safeguard decision-guardrail recipe "
            "(kind=decision rule targeting gpt-oss-safeguard:20b; "
            "20b ≈ 16 GB VRAM, 120b = H100-class)."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the recipe plan without writing config or pulling weights.",
    ),
) -> None:
    """Pick an Ollama model for a daari tier."""
    setup_models_interactive(
        get_settings(),
        tier=tier,
        model=model,
        list_only=list_models,
        flint=flint,
        mimo=mimo,
        ripple=ripple,
        nemotron_bolt=nemotron_bolt,
        lfm3=lfm3,
        lfm3_vl=lfm3_vl,
        lfm3_audio=lfm3_audio,
        lfm3_omni=lfm3_omni,
        safeguard=safeguard,
        dry_run=dry_run,
    )


@models_app.command("warm")
def models_warm() -> None:
    """Load configured L3–L5 and embed models into Ollama (preload for TTFT)."""
    from daari.setup.models import warm_configured_models

    settings = get_settings()
    results = warm_configured_models(settings)
    if not results:
        typer.echo("No configured models to warm.", err=True)
        raise typer.Exit(code=1)
    failed = 0
    for result in results:
        mark = "ok" if result.ok else "FAIL"
        typer.echo(f"{mark}: {result.model} — {result.detail}")
        if not result.ok:
            failed += 1
    if failed:
        raise typer.Exit(code=1)


@setup_app.command("openai-compat")
def setup_openai_compat_command(
    write_env_example: bool = typer.Option(
        True,
        "--write-env-example/--no-write-env-example",
        help="Write ~/.daari/.env.example with OPENAI_* defaults.",
    ),
) -> None:
    """Print env vars for generic OpenAI-compatible SDKs."""
    setup_openai_compat(get_settings(), write_env_example=write_env_example)


@setup_app.command("frontier-key")
def setup_frontier_key(
    shell: str = typer.Option("zsh", "--shell", help="Shell profile to target: zsh|bash|fish"),
    write_profile_snippet: bool = typer.Option(
        False,
        "--write-profile-snippet",
        help="Append commented export hint to your shell profile.",
    ),
    write_env_example: bool = typer.Option(
        True,
        "--write-env-example/--no-write-env-example",
        help="Write ~/.daari/.env.example with frontier key placeholder.",
    ),
) -> None:
    """Optional helper for frontier API key hints (no secret storage)."""
    if shell not in {"zsh", "bash", "fish"}:
        typer.echo("Invalid shell. Expected one of: zsh, bash, fish.", err=True)
        raise typer.Exit(code=1)
    setup_frontier_key_hint(
        get_settings(),
        shell=shell,
        write_profile_snippet=write_profile_snippet,
        write_env_example=write_env_example,
    )


@context_app.command("clear")
def context_clear(
    l0: bool = typer.Option(True, "--l0/--no-l0", help="Clear L0 exact cache."),
    l1: bool = typer.Option(True, "--l1/--no-l1", help="Clear L1 semantic cache."),
    ccs: bool = typer.Option(True, "--ccs/--no-ccs", help="Clear command context store (CCS)."),
) -> None:
    """Clear local caches: L0, L1, and CCS."""
    if not any((l0, l1, ccs)):
        typer.echo("Nothing selected; choose at least one cache to clear.", err=True)
        raise typer.Exit(code=1)
    settings = get_settings()
    daemon_running = _daemon_is_running(settings)
    cleared = clear_context_caches(settings, clear_l0=l0, clear_l1=l1, clear_ccs=ccs)
    for row in cleared:
        if row.error:
            action = f"skipped ({row.error})"
        else:
            action = "cleared" if row.existed else "already empty"
        typer.echo(f"{row.name}: {action} ({row.path})")
    if daemon_running:
        reloaded, detail = _daemon_reload_caches(settings)
        if reloaded:
            typer.echo("Daemon cache handles refreshed via /v1/daari/reload-caches.")
        else:
            typer.echo(f"Cache reload endpoint failed: {detail}")
            typer.echo(
                "Note: daari serve is running. Restart it now to ensure in-memory cache handles are refreshed."
            )


cache_app = typer.Typer(help="Manage response caches.")
app.add_typer(cache_app, name="cache")


@cache_app.command("prune")
def cache_prune() -> None:
    """Remove expired L0/L1 entries (disk TTL, or Redis unbounded age reclaim)."""
    from pathlib import Path

    from daari.cache.exact import ExactCache
    from daari.cache.semantic import OllamaEmbedder, SemanticCache
    from daari.router.router import _build_l0_cache

    settings = get_settings()
    if getattr(settings.cache, "backend", "disk") == "redis":
        l0 = _build_l0_cache(settings, Path(settings.l0_cache_path))
        l0_removed = int(l0.prune())
        if settings.cache.l0.ttl_seconds > 0:
            note = " (Redis relies on TTL; prune does not scan when ttl_seconds > 0)"
            typer.echo(f"L0: removed {l0_removed} expired entries{note}")
        else:
            typer.echo(
                f"L0: removed {l0_removed} expired entries (unbounded Redis keys older than 7d)"
            )
        typer.echo("L1: removed 0 expired entries (Redis L1 uses its own TTL path)")
        return
    l0 = ExactCache(
        str(settings.l0_cache_path),
        enabled=settings.cache.l0.enabled,
        ttl_seconds=settings.cache.l0.ttl_seconds,
    )
    l1 = SemanticCache(
        str(settings.l1_cache_path),
        OllamaEmbedder(settings.ollama.base_url, settings.cache.l1.embedding_model),
        enabled=settings.cache.l1.enabled,
        ttl_seconds=settings.cache.l1.ttl_seconds,
    )
    l0_removed = l0.prune()
    l1_removed = l1.prune()
    l0_note = "" if settings.cache.l0.ttl_seconds > 0 else " (ttl disabled — nothing expires)"
    l1_note = "" if settings.cache.l1.ttl_seconds > 0 else " (ttl disabled — nothing expires)"
    typer.echo(f"L0: removed {l0_removed} expired entries{l0_note}")
    typer.echo(f"L1: removed {l1_removed} expired entries{l1_note}")


def _sso_admin_gate_active(settings: Settings) -> bool:
    """True when ``_require_admin_role`` will demand a Bearer token."""
    sso = settings.enterprise.sso
    if not sso.enabled:
        return False
    oidc_ready = bool(
        (sso.jwks_url or "").strip()
        or any(str(u or "").strip() for u in (sso.jwks_urls or []))
        or (sso.discovery_url or "").strip()
    )
    return bool((sso.secret or "").strip() or oidc_ready)


def _daemon_invalidate_caches(
    settings: Settings,
    *,
    model: str | None,
    entry_hash: str | None,
    team_id: str | None = None,
    key_id: str | None = None,
    speed: str | None = None,
    token: str | None = None,
) -> tuple[bool, str]:
    url = f"http://{settings.server.host}:{settings.server.port}/v1/daari/cache/invalidate"
    body: dict[str, str] = {}
    if model:
        body["model"] = model
    if entry_hash:
        body["hash"] = entry_hash
    if team_id:
        body["team_id"] = team_id
    if key_id:
        body["key_id"] = key_id
    if speed:
        body["speed"] = speed
    auth = (token or "").strip() or (settings.server.primary_master_key() or "").strip()
    headers: dict[str, str] = {}
    if _sso_admin_gate_active(settings):
        if not auth:
            return False, (
                "SSO token required — pass --token or configure server.api_key "
                "(master key) for daemon cache invalidate"
            )
        headers["Authorization"] = f"Bearer {auth}"
    elif auth:
        headers["Authorization"] = f"Bearer {auth}"
    try:
        response = httpx.post(url, json=body, headers=headers, timeout=5.0)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            return False, "daemon returned unexpected response payload"
        removed = int(payload.get("removed") or 0)
        return True, (
            f"Invalidated {removed} entries "
            f"(L0 {payload.get('l0_removed', 0)}, L1 {payload.get('l1_removed', 0)})."
        )
    except Exception as exc:
        return False, str(exc)


@cache_app.command("invalidate")
def cache_invalidate(
    model: str | None = typer.Option(
        None, "--model", help="Served model (L0) or context_key prefix (L1)."
    ),
    entry_hash: str | None = typer.Option(None, "--hash", help="L0 cache key or L1 answer_hash."),
    team: str | None = typer.Option(
        None,
        "--team",
        help="Drop L0 rows scoped to team:<id> and L1 context_keys with that segment.",
    ),
    key: str | None = typer.Option(
        None, "--key", help="Drop L0 rows scoped to key:<id> and L1 context_keys with that segment."
    ),
    speed: str | None = typer.Option(
        None,
        "--speed",
        help="Drop L0/L1 rows for Anthropic speed mode: fast or standard.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help="Bearer token (SSO or master key) when calling a running daemon under SSO.",
    ),
) -> None:
    """Drop L0/L1 entries by model, hash, team, key, or speed. Empty selection clears both caches."""
    from daari.cache.exact import ExactCache
    from daari.cache.semantic import OllamaEmbedder, SemanticCache

    speed_s = (speed or "").strip().lower() or None
    if speed_s is not None and speed_s not in {"fast", "standard"}:
        typer.echo("--speed must be fast or standard.", err=True)
        raise typer.Exit(code=1)

    settings = get_settings()
    if _daemon_is_running(settings):
        ok, detail = _daemon_invalidate_caches(
            settings,
            model=model,
            entry_hash=entry_hash,
            team_id=team,
            key_id=key,
            speed=speed_s,
            token=token,
        )
        if not ok:
            typer.echo(f"Daemon invalidate failed: {detail}", err=True)
            raise typer.Exit(code=1)
        typer.echo(detail)
        return
    l0 = ExactCache(
        str(settings.l0_cache_path),
        enabled=settings.cache.l0.enabled,
        ttl_seconds=settings.cache.l0.ttl_seconds,
    )
    l1 = SemanticCache(
        str(settings.l1_cache_path),
        OllamaEmbedder(settings.ollama.base_url, settings.cache.l1.embedding_model),
        enabled=settings.cache.l1.enabled,
        ttl_seconds=settings.cache.l1.ttl_seconds,
    )
    l0_removed = l0.invalidate(
        model=model, entry_hash=entry_hash, team_id=team, key_id=key, speed=speed_s
    )
    l1_removed = l1.invalidate(
        model=model, entry_hash=entry_hash, team_id=team, key_id=key, speed=speed_s
    )
    from daari.observability.metrics import cache_invalidate_scope
    import os

    scope = cache_invalidate_scope(
        model=model,
        entry_hash=entry_hash,
        team_id=team,
        key_id=key,
        speed=speed_s,
    )
    _audit_log_from_settings().record(
        actor=os.environ.get("USER") or "cli",
        role="admin",
        action="cache.invalidate",
        detail={
            "scope": scope,
            "l0_removed": l0_removed,
            "l1_removed": l1_removed,
            "model": model or "",
            "hash": entry_hash or "",
            "team_id": team or "",
            "key_id": key or "",
            "speed": speed_s or "",
            "offline": True,
        },
    )
    typer.echo(f"L0: removed {l0_removed}")
    typer.echo(f"L1: removed {l1_removed}")


learn_app = typer.Typer(help="Personal learning loop: outcome stats and recommendations.")
app.add_typer(learn_app, name="learn")


def _feedback_store():
    from daari.learning.feedback import FeedbackStore

    settings = get_settings()
    return FeedbackStore(
        settings.feedback_store_path,
        enabled=settings.learning.enabled,
        max_rows=settings.learning.max_rows,
    )


@learn_app.command("stats")
def learn_stats(days: int = typer.Option(7, help="Evidence window in days")) -> None:
    """Per-category × tier outcome evidence (escalations, accepts/rejects)."""
    store = _feedback_store()
    stats = store.stats(days=days)
    if not stats:
        typer.echo("No outcomes recorded yet. Route some requests, then rerun.")
    else:
        header = (
            f"{'category':<14} {'tier':<5} {'outcomes':>8} {'escal%':>7} "
            f"{'accepts':>7} {'rejects':>7} {'conf':>6} {'lat ms':>8}"
        )
        typer.echo(header)
        for category in sorted(stats):
            for tier in sorted(stats[category]):
                row = stats[category][tier]
                conf = f"{row['avg_confidence']:.2f}" if row["avg_confidence"] is not None else "-"
                lat = f"{row['avg_latency_ms']:.0f}" if row["avg_latency_ms"] is not None else "-"
                typer.echo(
                    f"{category:<14} {tier:<5} {row['outcomes']:>8} "
                    f"{row['escalation_rate'] * 100:>6.1f}% {row['accepts']:>7} "
                    f"{row['rejects']:>7} {conf:>6} {lat:>8}"
                )
    shadow = store.shadow_stats(days=days)
    if shadow:
        typer.echo("")
        typer.echo("Cache trust (shadow-sampled L1 hits):")
        typer.echo(f"{'category':<14} {'samples':>8} {'disagree':>9} {'false-hit%':>11}")
        for category in sorted(shadow):
            row = shadow[category]
            typer.echo(
                f"{category:<14} {row['samples']:>8} {row['disagreements']:>9} "
                f"{row['false_hit_rate'] * 100:>10.1f}%"
            )
    tier_shadow = store.tier_shadow_stats(days=days)
    if tier_shadow:
        typer.echo("")
        typer.echo("Tier divergence (shadow-sampled local tiers vs comparison tier):")
        typer.echo(f"{'category':<14} {'compare':<8} {'samples':>8} {'agree%':>7} {'diverge%':>9}")
        for category in sorted(tier_shadow):
            row = tier_shadow[category]
            compare = ",".join(sorted(row["compare_tiers"]))
            typer.echo(
                f"{category:<14} {compare:<8} {row['samples']:>8} "
                f"{row['agree_rate'] * 100:>6.1f}% {row['divergence_rate'] * 100:>8.1f}%"
            )


@learn_app.command("export-stats")
def learn_export_stats(
    days: int = typer.Option(30, help="Evidence window in days"),
    out: Path | None = typer.Option(None, "--out", help="Write payload JSON to this file."),
    upload: bool = typer.Option(
        False,
        "--upload",
        help="POST to learning.collective_url (requires learning.collective_enabled).",
    ),
) -> None:
    """D3: build the anonymized collective-stats payload for review.

    Prints the exact JSON that would leave the device — category/tier
    aggregates, latency averages, false-hit rates, model IDs. Never prompt
    text. Upload is opt-in twice over: the --upload flag AND config.
    """
    import json as _json

    from daari.learning.collective import build_collective_stats, upload_collective_stats

    settings = get_settings()
    payload = build_collective_stats(settings, _feedback_store(), days=days)
    rendered = _json.dumps(payload, indent=2)
    typer.echo(rendered)
    if out is not None:
        out.expanduser().resolve().write_text(rendered + "\n", encoding="utf-8")
        typer.echo(f"\nWrote {out}")
    if upload:
        try:
            status = upload_collective_stats(payload, settings)
        except RuntimeError as exc:
            typer.echo(f"\nUpload refused: {exc}")
            raise typer.Exit(code=1) from exc
        typer.echo(f"\nUploaded to {settings.learning.collective_url} (HTTP {status})")


@learn_app.command("propose-defaults")
def learn_propose_defaults(
    stats_file: Path | None = typer.Option(
        None,
        "--from",
        help="JSON from `daari learn export-stats --out` (optional).",
    ),
    out_dir: Path | None = typer.Option(
        None, "--out-dir", help="Proposal directory (default ~/.daari/proposals)."
    ),
) -> None:
    """D4 tracer: propose routing defaults YAML from local aggregates (review only)."""
    import json as _json

    from daari.learning.propose_defaults import propose_routing_defaults

    if stats_file is not None:
        stats = _json.loads(stats_file.expanduser().read_text(encoding="utf-8"))
    else:
        from daari.learning.collective import build_collective_stats

        settings = get_settings()
        stats = build_collective_stats(settings, _feedback_store(), days=30)
    path = propose_routing_defaults(stats, out_dir=out_dir)
    typer.echo(f"Wrote proposal: {path}")
    typer.echo("Review before promoting into package defaults (D4 — human gated).")


def _example_store():
    from daari.learning.examples import ExampleStore

    settings = get_settings()
    return ExampleStore(
        settings.example_store_path,
        max_rows=settings.learning.examples_max_rows,
    )


@learn_app.command("examples")
def learn_examples(
    limit: int = typer.Option(20, help="How many recent examples to list"),
    clear: bool = typer.Option(False, "--clear", help="Delete all captured examples"),
) -> None:
    """List (or wipe) captured training examples (D2a, opt-in)."""
    store = _example_store()
    if clear:
        removed = store.clear()
        typer.echo(f"Removed {removed} captured examples.")
        return
    rows = store.examples(limit=limit)
    settings = get_settings()
    if not rows:
        hint = (
            ""
            if settings.learning.capture_examples
            else " (capture is off — set learning.capture_examples: true)"
        )
        typer.echo(f"No training examples captured{hint}.")
        return
    total = store.count()
    accepted = store.count(only_accepted=True)
    typer.echo(f"{total} examples captured, {accepted} accepted\n")
    typer.echo(f"{'trace_id':<18} {'tier':<5} {'category':<13} {'accepted':<9} completion")
    for row in rows:
        preview = (
            (row["completion"][:47] + "...") if len(row["completion"]) > 50 else row["completion"]
        )
        preview = preview.replace("\n", " ")
        accepted_mark = "yes" if row["accepted"] else "-"
        typer.echo(
            f"{(row['trace_id'] or '-'):<18} {row['tier']:<5} "
            f"{(row['category'] or '-'):<13} {accepted_mark:<9} {preview}"
        )


@learn_app.command("export-dataset")
def learn_export_dataset(
    out: str = typer.Option(..., "--out", help="Directory for train.jsonl/valid.jsonl"),
    only_accepted: bool = typer.Option(
        False, "--only-accepted", help="Export only explicitly accepted examples"
    ),
    split: float = typer.Option(0.9, help="Train fraction (rest goes to valid)"),
    min_examples: int = typer.Option(8, help="Refuse to export below this many examples"),
) -> None:
    """Export captured examples as an mlx-lm chat dataset (D2b)."""
    from daari.learning.dataset import DatasetError, export_dataset

    try:
        counts = export_dataset(
            _example_store(),
            out,
            only_accepted=only_accepted,
            split=split,
            min_examples=min_examples,
        )
    except DatasetError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Wrote {counts['train']} train / {counts['valid']} valid examples to {out}")


@learn_app.command("train-router")
def learn_train_router(
    min_samples: int = typer.Option(
        None, help="Minimum labeled examples required (default: learning.router_min_samples)"
    ),
    out: str | None = typer.Option(None, "--out", help="Model output path"),
) -> None:
    """Train the personal routing classifier from captured examples."""
    import asyncio as _asyncio

    from daari.cache.semantic import OllamaEmbedder
    from daari.learning.router_model import RouterTrainingError, train_router

    settings = get_settings()
    store = _example_store()
    embedder = OllamaEmbedder(
        base_url=settings.ollama.base_url.rstrip("/"),
        model=settings.cache.l1.embedding_model,
        cache_size=settings.cache.l1.embed_cache_size,
    )
    floor = min_samples if min_samples is not None else settings.learning.router_min_samples
    out_path = out or settings.learning.router_model_path
    try:
        result = _asyncio.run(train_router(store, embedder, out_path=out_path, min_samples=floor))
    except RouterTrainingError as exc:
        typer.echo(f"Cannot train: {exc}", err=True)
        typer.echo("Enable learning.capture_examples and route more requests first.", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Trained on {result['samples']} examples:")
    for category, count in sorted(result["categories"].items()):
        typer.echo(f"  {category:<14} {count}")
    typer.echo(f"Saved to {result['path']}")
    typer.echo("Enable with routing.learned_router: true in settings.")


@learn_app.command("finetune")
def learn_finetune(
    model: str | None = typer.Option(None, help="MLX model to fine-tune"),
    iters: int = typer.Option(100, help="Training iterations"),
    only_accepted: bool = typer.Option(
        False, "--only-accepted", help="Train only on explicitly accepted examples"
    ),
    min_examples: int = typer.Option(8, help="Refuse to train below this many examples"),
    runs_root: str | None = typer.Option(
        None, "--runs-root", help="Run directory root (default ~/.daari/training/runs)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the training command without running it"
    ),
) -> None:
    """LoRA fine-tune the local model on captured examples via mlx-lm (D2c)."""
    from daari.learning.dataset import DatasetError
    from daari.learning.finetune import (
        DEFAULT_MODEL,
        DEFAULT_RUNS_ROOT,
        FinetuneError,
        plan_finetune,
        run_finetune,
    )

    try:
        plan = plan_finetune(
            _example_store(),
            runs_root=runs_root or DEFAULT_RUNS_ROOT,
            model=model or DEFAULT_MODEL,
            iters=iters,
            only_accepted=only_accepted,
            min_examples=min_examples,
        )
    except DatasetError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Run dir: {plan.run_dir}")
    typer.echo(f"Dataset: {plan.counts['train']} train / {plan.counts['valid']} valid examples")
    typer.echo(f"Command: {' '.join(plan.command)}")
    if dry_run:
        typer.echo("Dry run — nothing executed. Re-run without --dry-run to train.")
        return
    try:
        run_finetune(plan)
    except FinetuneError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Adapters written to {plan.run_dir / 'adapters'}")


@learn_app.command("deploy")
def learn_deploy(
    run_dir: Path = typer.Argument(..., help="A completed `learn finetune` run directory"),
    backend: str = typer.Option(
        "mlx", help="mlx (serve adapter directly) or ollama (fuse + GGUF + create)"
    ),
    name: str = typer.Option("daari-tuned", "--name", help="Ollama model name for the fused model"),
    tier: str = typer.Option("L3", help="daari tier the config snippet targets"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the deploy steps without running them"
    ),
) -> None:
    """Serve a fine-tuned adapter locally (Phase D deploy).

    mlx: prints the mlx_lm.server command that loads the adapter plus the
    config snippet to route a tier at it. ollama: fuses the adapter, exports
    GGUF, and creates a named Ollama model.
    """
    from daari.learning.deploy import DeployError, plan_deploy, run_deploy

    try:
        plan = plan_deploy(run_dir, backend=backend, model_name=name, tier=tier)
    except DeployError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Backend: {plan.backend}  Base model: {plan.base_model}")
    for command in plan.commands:
        typer.echo(f"Step: {' '.join(command)}")
    typer.echo("Config snippet for ~/.daari/config.yaml:")
    typer.echo(plan.config_snippet)
    if dry_run or plan.backend == "mlx":
        if plan.backend == "mlx":
            typer.echo("MLX servers are long-running — start the step above yourself.")
        else:
            typer.echo("Dry run — nothing executed. Re-run without --dry-run to deploy.")
        return
    try:
        run_deploy(plan)
    except DeployError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Created Ollama model {plan.model_name!r} — point a tier at it in config.yaml.")


@learn_app.command("recommend")
def learn_recommend(
    days: int = typer.Option(7, help="Evidence window in days"),
    min_samples: int = typer.Option(20, help="Minimum outcomes per category to recommend"),
) -> None:
    """Emit a routing.category_policies block derived from outcome evidence."""
    from daari.learning.recommend import recommend_policies, recommendation_yaml

    stats = _feedback_store().stats(days=days)
    recommendations = recommend_policies(stats, min_samples=min_samples)
    typer.echo(recommendation_yaml(recommendations), nl=False)


def _route_preview_router():
    """Local router for dry-run preview (no HTTP, no Ollama)."""
    from daari.router.router import AppContext

    return AppContext.from_settings(get_settings()).router


@route_app.command("preview")
def route_preview(
    prompt: str = typer.Argument(..., help="Sample user prompt to classify"),
    model: str = typer.Option("daari", "--model", help="Requested model / alias"),
    latency_budget_ms: int | None = typer.Option(
        None, "--latency-budget-ms", help="X-Daari-Latency-Budget equivalent"
    ),
) -> None:
    """Print the would-be initial local tier without calling a model."""
    from daari.gateway.internal import InternalRequest, Message, RequestMeta

    request = InternalRequest(
        messages=[Message(role="user", content=prompt)],
        model=model,
        meta=RequestMeta(latency_budget_ms=latency_budget_ms),
    )
    typer.echo(json.dumps(_route_preview_router().preview_initial_tier(request), indent=2))


@app_groups_app.command("create")
def app_groups_create(
    app_group_id: str = typer.Argument(..., help="Unique app group id (e.g. checkout-bot)"),
    name: str | None = typer.Option(None, "--name", help="Display name (defaults to id)"),
    max_budget: float = typer.Option(0.0, "--max-budget", help="Shared USD budget per window"),
    max_requests: int = typer.Option(0, "--max-requests", help="Shared request cap per window"),
    window: str = typer.Option("day", "--window", help="Budget window (day, week, month, lifetime, 7d, ...)"),
    key: list[str] | None = typer.Option(None, "--key", help="Member virtual key id (repeatable)"),
    team: list[str] | None = typer.Option(None, "--team", help="Member team id (repeatable)"),
) -> None:
    """Create a named app group with a shared budget (#2530)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    settings.server.virtual_keys.enabled = True
    store = virtual_key_store_from_settings(settings)
    try:
        group = store.create_app_group(
            app_group_id,
            name=name,
            max_budget=max_budget,
            max_requests=max_requests,
            budget_window=window,
            key_ids=key or [],
            team_ids=team or [],
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(group.as_dict(), indent=2))


@app_groups_app.command("list")
def app_groups_list() -> None:
    """List configured app groups (#2530)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    settings.server.virtual_keys.enabled = True
    store = virtual_key_store_from_settings(settings)
    groups = store.list_app_groups()
    if not groups:
        typer.echo("No app groups configured.")
        return
    typer.echo(json.dumps([g.as_dict() for g in groups], indent=2))


@app_groups_app.command("show")
def app_groups_show(app_group_id: str = typer.Argument(..., help="App group id")) -> None:
    """Show a single app group (#2530)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    settings.server.virtual_keys.enabled = True
    store = virtual_key_store_from_settings(settings)
    group = store.get_app_group(app_group_id)
    if group is None:
        typer.echo(f"error: app_group {app_group_id!r} not found", err=True)
        raise typer.Exit(code=1)
    typer.echo(json.dumps(group.as_dict(), indent=2))


@app_groups_app.command("update")
def app_groups_update(
    app_group_id: str = typer.Argument(..., help="App group id"),
    name: str | None = typer.Option(None, "--name", help="New display name"),
    max_budget: float | None = typer.Option(None, "--max-budget", help="New USD budget cap"),
    max_requests: int | None = typer.Option(None, "--max-requests", help="New request cap"),
    window: str | None = typer.Option(None, "--window", help="New budget window"),
    add_key: list[str] | None = typer.Option(None, "--add-key", help="Add key id (repeatable)"),
    remove_key: list[str] | None = typer.Option(None, "--remove-key", help="Remove key id (repeatable)"),
    add_team: list[str] | None = typer.Option(None, "--add-team", help="Add team id (repeatable)"),
    remove_team: list[str] | None = typer.Option(None, "--remove-team", help="Remove team id (repeatable)"),
) -> None:
    """Update an app group's budget, window, or membership (#2530)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    settings.server.virtual_keys.enabled = True
    store = virtual_key_store_from_settings(settings)
    try:
        updated = store.update_app_group(
            app_group_id,
            name=name,
            max_budget=max_budget,
            max_requests=max_requests,
            budget_window=window,
            add_key_ids=add_key,
            remove_key_ids=remove_key,
            add_team_ids=add_team,
            remove_team_ids=remove_team,
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if updated is None:
        typer.echo(f"error: app_group {app_group_id!r} not found", err=True)
        raise typer.Exit(code=1)
    typer.echo(json.dumps(updated.as_dict(), indent=2))


@app_groups_app.command("delete")
def app_groups_delete(app_group_id: str = typer.Argument(..., help="App group id")) -> None:
    """Delete an app group (#2530)."""
    from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings

    settings = get_settings()
    settings.server.virtual_keys.enabled = True
    store = virtual_key_store_from_settings(settings)
    if not store.delete_app_group(app_group_id):
        typer.echo(f"error: app_group {app_group_id!r} not found", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Deleted app group {app_group_id}")


if __name__ == "__main__":
    app()
