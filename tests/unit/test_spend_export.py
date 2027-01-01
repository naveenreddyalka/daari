"""Per-request spend rows and chargeback export (#709)."""

from __future__ import annotations

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from daari.auth.virtual_keys import VirtualKey
from daari.cli.app import app as cli_app
from daari.config.settings import Settings
from daari.gateway.internal import RequestMeta
from daari.observability.spend import (
    PostgresSpendLedger,
    SpendContext,
    SpendLedger,
    bind_spend_context,
    install_spend_hook,
    spend_ledger_from_settings,
)
from daari.observability.usage import UsageLedger
from daari.server.auth import AuthClaims, apply_auth_claims_to_meta

OLD = "2026-01-01T00:00:00+00:00"
NEW = "2026-06-01T12:00:00+00:00"
SINCE = "2026-03-01T00:00:00+00:00"


def _row(ledger: SpendLedger, **overrides) -> None:
    payload = {
        "ts": NEW,
        "request_id": "req-new",
        "key_id": "key-a",
        "team_id": "team-1",
        "client_id": "client-a",
        "model": "llama3.2:3b",
        "tier": "L3",
        "input_tokens": 1000,
        "output_tokens": 200,
        "cached_tokens": 0,
        "cost_usd": 0.0,
        "cost_avoided_usd": 0.004,
        "cache_hit": False,
    }
    payload.update(overrides)
    ledger.record(**payload)


def test_disabled_ledger_writes_nothing(tmp_path):
    path = tmp_path / "spend.sqlite3"
    ledger = SpendLedger(path, enabled=False)
    _row(ledger)
    assert ledger.enabled is False
    assert not path.exists()
    assert list(ledger.iter_rows(since=SINCE)) == []


def test_usage_ledger_schema_unchanged_when_spend_off(tmp_path):
    usage_path = tmp_path / "ledger.sqlite3"
    spend_path = tmp_path / "spend.sqlite3"
    usage = UsageLedger(usage_path)
    usage.record(tier="L3", prompt_chars=40, completion_chars=8, client_id="c")
    usage.flush()
    assert not spend_path.exists()
    assert getattr(usage, "on_recorded", None) is None
    with sqlite3.connect(usage_path) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "spend_requests" not in names


def test_export_filters_fixed_timestamps_key_and_team(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    _row(ledger, ts=OLD, request_id="req-old", key_id="key-a", team_id="team-1")
    _row(ledger, ts=NEW, request_id="req-new", key_id="key-a", team_id="team-1", cache_hit=True)
    _row(
        ledger,
        ts=NEW,
        request_id="req-other",
        key_id="key-b",
        team_id="team-2",
        cost_avoided_usd=1.5,
    )

    rows = list(ledger.iter_rows(since=SINCE))
    assert [row["request_id"] for row in rows] == ["req-new", "req-other"]
    assert rows[0]["cache_hit"] is True
    assert rows[0]["input_tokens"] == 1000
    assert rows[0]["cost_avoided_usd"] == pytest.approx(0.004)

    only_key = list(ledger.iter_rows(since=SINCE, key_id="key-b"))
    assert [row["request_id"] for row in only_key] == ["req-other"]
    only_team = list(ledger.iter_rows(since=SINCE, team_id="team-1"))
    assert [row["request_id"] for row in only_team] == ["req-new"]


def test_export_filters_by_tier(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    _row(ledger, request_id="req-asr", tier="asr", key_id="key-a", team_id="team-1")
    _row(ledger, request_id="req-embed", tier="embed", key_id="key-a", team_id="team-1")
    _row(ledger, request_id="req-l6", tier="L6", key_id="key-b", team_id="team-2")
    _row(
        ledger,
        request_id="req-translation",
        tier="translation",
        key_id="key-a",
        team_id="team-1",
    )

    asr_only = list(ledger.iter_rows(since=SINCE, tier="asr"))
    assert [row["request_id"] for row in asr_only] == ["req-asr"]
    combined = list(ledger.iter_rows(since=SINCE, tier="embed", key_id="key-a", team_id="team-1"))
    assert [row["request_id"] for row in combined] == ["req-embed"]


def test_spend_export_cli_tier_help_and_filter(tmp_path, monkeypatch):
    settings = Settings()
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)
    ledger = spend_ledger_from_settings(settings)
    # Relative so --since 7d does not age out on calendar rollover.
    from datetime import datetime, timedelta, timezone

    recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%S+00:00"
    )
    _row(ledger, ts=recent, request_id="req-asr", tier="asr")
    _row(ledger, ts=recent, request_id="req-l3", tier="L3")

    help_result = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--help"],
        env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"},
    )
    assert help_result.exit_code == 0
    help_text = help_result.stdout + help_result.stderr
    assert "--tier" in help_text

    result = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--since", "7d", "--format", "jsonl", "--tier", "asr"],
    )
    assert result.exit_code == 0, result.output
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["request_id"] == "req-asr"
    assert json.loads(lines[0])["tier"] == "asr"


def test_export_filters_by_model_like_and_usage_speed(tmp_path):
    """--model uses SQL LIKE; --usage-speed matches fast|standard (#1802)."""
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    _row(
        ledger,
        request_id="req-cloud",
        model="clef:cloud",
        usage_speed="fast",
        key_id="key-a",
        team_id="team-1",
    )
    _row(
        ledger,
        request_id="req-flash",
        model="clef-flash:cloud",
        usage_speed="standard",
        key_id="key-a",
        team_id="team-1",
    )
    _row(
        ledger,
        request_id="req-local",
        model="llama3.2:3b",
        usage_speed="",
        key_id="key-b",
        team_id="team-2",
    )

    cloud = list(ledger.iter_rows(since=SINCE, model="%:cloud"))
    assert [row["request_id"] for row in cloud] == ["req-cloud", "req-flash"]
    fast = list(ledger.iter_rows(since=SINCE, usage_speed="fast"))
    assert [row["request_id"] for row in fast] == ["req-cloud"]
    combined = list(
        ledger.iter_rows(
            since=SINCE,
            model="%:cloud",
            usage_speed="standard",
            key_id="key-a",
            team_id="team-1",
        )
    )
    assert [row["request_id"] for row in combined] == ["req-flash"]


def test_spend_export_cli_model_and_usage_speed_filters(tmp_path, monkeypatch):
    settings = Settings()
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)
    ledger = spend_ledger_from_settings(settings)
    from datetime import datetime, timedelta, timezone

    recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%S+00:00"
    )
    _row(
        ledger,
        ts=recent,
        request_id="req-fast-cloud",
        model="clef:cloud",
        usage_speed="fast",
    )
    _row(
        ledger,
        ts=recent,
        request_id="req-std-cloud",
        model="clef-flash:cloud",
        usage_speed="standard",
    )
    _row(ledger, ts=recent, request_id="req-local", model="llama3.2:3b")

    help_result = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--help"],
        env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"},
    )
    assert help_result.exit_code == 0
    help_text = help_result.stdout + help_result.stderr
    assert "--model" in help_text
    assert "--usage-speed" in help_text

    cloud = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--since", "7d", "--format", "jsonl", "--model", "%:cloud"],
    )
    assert cloud.exit_code == 0, cloud.output
    cloud_ids = {
        json.loads(line)["request_id"]
        for line in cloud.stdout.splitlines()
        if line.strip()
    }
    assert cloud_ids == {"req-fast-cloud", "req-std-cloud"}

    fast = CliRunner().invoke(
        cli_app,
        [
            "spend",
            "export",
            "--since",
            "7d",
            "--format",
            "jsonl",
            "--model",
            "%:cloud",
            "--usage-speed",
            "fast",
        ],
    )
    assert fast.exit_code == 0, fast.output
    lines = [line for line in fast.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["request_id"] == "req-fast-cloud"
    assert json.loads(lines[0])["usage_speed"] == "fast"

    bad = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--since", "7d", "--format", "jsonl", "--usage-speed", "turbo"],
    )
    assert bad.exit_code != 0


def test_prune_drops_rows_before_cutoff(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    _row(ledger, ts=OLD, request_id="req-old")
    _row(ledger, ts=NEW, request_id="req-new")
    assert ledger.prune_before(SINCE, dry_run=True) == 1
    assert [row["request_id"] for row in ledger.iter_rows(since="2000-01-01T00:00:00+00:00")] == [
        "req-old",
        "req-new",
    ]
    assert ledger.prune_before(SINCE) == 1
    assert [row["request_id"] for row in ledger.iter_rows(since="2000-01-01T00:00:00+00:00")] == [
        "req-new"
    ]


def test_local_serve_records_avoided_not_spend(tmp_path):
    usage = UsageLedger(tmp_path / "ledger.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    install_spend_hook(usage, spend)
    settings = Settings()
    bind_spend_context(
        SpendContext(
            key_id="key-a",
            team_id="team-1",
            client_id="client-a",
            request_id="req-priced",
            requested_model="gpt-4o-mini",
            pricing=settings.pricing,
            fallback_per_1k=0.002,
        )
    )
    usage.record(
        tier="L3",
        model="llama3.2:3b",
        client_id="client-a",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cached_tokens=0,
    )
    row = next(spend.iter_rows(since="2000-01-01T00:00:00+00:00"))
    assert row["request_id"] == "req-priced"
    assert row["key_id"] == "key-a"
    assert row["team_id"] == "team-1"
    assert row["model"] == "llama3.2:3b"
    assert row["cost_usd"] == pytest.approx(0.0)
    # gpt-4o-mini $0.15 / $0.60 per 1M.
    assert row["cost_avoided_usd"] == pytest.approx(0.75)


def test_frontier_row_keeps_cost_and_zero_avoided(tmp_path):
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    settings = Settings()
    bind_spend_context(
        SpendContext(
            request_id="req-l6",
            requested_model="gpt-4o-mini",
            pricing=settings.pricing,
            fallback_per_1k=0.002,
        )
    )
    spend.record_from_usage(
        None,
        tier="L6",
        model="gpt-4o-mini",
        client_id="c",
        input_tokens=1_000_000,
        output_tokens=0,
        cached_tokens=0,
        cache_hit=False,
    )
    # record_from_usage reads the contextvar when ctx is None... wait, I pass None
    # and the method uses current context. Let me check implementation.
    row = next(spend.iter_rows(since="2000-01-01T00:00:00+00:00"))
    assert row["cost_usd"] == pytest.approx(0.15)
    assert row["cost_avoided_usd"] == pytest.approx(0.0)


def test_claims_copy_key_and_team_onto_request_meta():
    meta = RequestMeta()
    apply_auth_claims_to_meta(
        meta,
        AuthClaims(
            kind="virtual",
            key_id="key-a",
            client_id="client-a",
            virtual_key=VirtualKey(
                key_id="key-a",
                name="bot",
                prefix="dk",
                team_id="team-9",
            ),
        ),
    )
    assert meta.key_id == "key-a"
    assert meta.team_id == "team-9"
    explicit = RequestMeta(key_id="header-key")
    apply_auth_claims_to_meta(
        explicit,
        AuthClaims(
            kind="virtual",
            key_id="key-a",
            virtual_key=VirtualKey(key_id="key-a", name="bot", prefix="dk", team_id="team-9"),
        ),
    )
    assert explicit.key_id == "header-key"


def test_cli_export_csv_and_jsonl_use_fixed_since(tmp_path, monkeypatch):
    path = tmp_path / "spend.sqlite3"
    ledger = SpendLedger(path, enabled=True)
    _row(ledger, ts=OLD, request_id="req-old")
    _row(ledger, ts=NEW, request_id="req-new", key_id="key-a", team_id="team-1")
    settings = Settings.model_validate(
        {"usage": {"spend": {"enabled": True, "path": str(path)}}}
    )
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)
    runner = CliRunner()

    csv_result = runner.invoke(
        cli_app,
        ["spend", "export", "--since", SINCE, "--format", "csv", "--key", "key-a"],
    )
    assert csv_result.exit_code == 0, csv_result.output
    assert "req-old" not in csv_result.stdout
    assert "req-new" in csv_result.stdout
    assert csv_result.stdout.splitlines()[0].startswith("timestamp,")

    jsonl = runner.invoke(
        cli_app,
        ["spend", "export", "--since", SINCE, "--format", "jsonl", "--team", "team-1"],
    )
    assert jsonl.exit_code == 0, jsonl.output
    rows = [json.loads(line) for line in jsonl.stdout.splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["request_id"] == "req-new"
    assert rows[0]["timestamp"] == NEW
    assert rows[0]["cache_hit"] is False


def test_cli_export_disabled_is_an_error(tmp_path, monkeypatch):
    settings = Settings.model_validate(
        {"usage": {"spend": {"enabled": False, "path": str(tmp_path / "spend.sqlite3")}}}
    )
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)
    result = CliRunner().invoke(
        cli_app,
        ["spend", "export", "--since", SINCE, "--format", "jsonl"],
    )
    assert result.exit_code != 0
    assert not (tmp_path / "spend.sqlite3").exists()


def test_postgres_backend_selected_when_configured():
    settings = Settings.model_validate(
        {
            "observability": {
                "backend": "postgres",
                "postgres_url": "postgresql://localhost/daari",
            },
            "usage": {"spend": {"enabled": True}},
        }
    )
    ledger = spend_ledger_from_settings(settings)
    assert isinstance(ledger, PostgresSpendLedger)


def test_sqlite_backend_when_spend_enabled(tmp_path):
    settings = Settings.model_validate(
        {
            "usage": {
                "path": str(tmp_path / "ledger.sqlite3"),
                "spend": {"enabled": True, "path": str(tmp_path / "spend.sqlite3")},
            }
        }
    )
    ledger = spend_ledger_from_settings(settings)
    assert isinstance(ledger, SpendLedger)
    assert ledger.enabled is True


@pytest.mark.asyncio
async def test_http_spend_export_filters_model_and_usage_speed(settings, tmp_path):
    """GET /v1/daari/spend/export mirrors CLI filters (#1821)."""
    from httpx import ASGITransport, AsyncClient

    from daari.enterprise.postgres_audit import audit_log_from_settings
    from daari.router.router import AppContext
    from daari.server.app import create_app

    spend_path = tmp_path / "spend.sqlite3"
    settings.server.api_key = "master-sekret"
    settings.enterprise.sso.enabled = False
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(spend_path)
    settings.usage.path = str(tmp_path / "usage.sqlite3")

    ledger = SpendLedger(spend_path, enabled=True)
    _row(
        ledger,
        request_id="req-fast-cloud",
        model="clef:cloud",
        usage_speed="fast",
        key_id="key-a",
        team_id="team-1",
        tier="L6",
    )
    _row(
        ledger,
        request_id="req-std-cloud",
        model="clef-flash:cloud",
        usage_speed="standard",
        key_id="key-a",
        team_id="team-1",
        tier="L6",
    )
    _row(
        ledger,
        request_id="req-local",
        model="llama3.2:3b",
        usage_speed="",
        key_id="key-b",
        team_id="team-2",
        tier="L3",
    )
    _row(
        ledger,
        ts=OLD,
        request_id="req-old",
        model="clef:cloud",
        usage_speed="fast",
    )

    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    headers = {"Authorization": "Bearer master-sekret"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        bad_speed = await client.get(
            "/v1/daari/spend/export",
            params={"since": SINCE, "usage_speed": "turbo"},
            headers=headers,
        )
        assert bad_speed.status_code == 400

        page = await client.get(
            "/v1/daari/spend/export",
            params={
                "since": SINCE,
                "model": "%:cloud",
                "usage_speed": "fast",
                "key": "key-a",
                "team": "team-1",
                "limit": 10,
                "offset": 0,
            },
            headers=headers,
        )
        assert page.status_code == 200, page.text
        body = page.json()
        assert body["total"] == 1
        assert body["limit"] == 10
        assert body["offset"] == 0
        assert body["has_more"] is False
        assert len(body["rows"]) == 1
        assert body["rows"][0]["request_id"] == "req-fast-cloud"
        assert body["rows"][0]["usage_speed"] == "fast"
        assert body["rows"][0]["model"] == "clef:cloud"

        csv_resp = await client.get(
            "/v1/daari/spend/export",
            params={"since": SINCE, "model": "%:cloud", "format": "csv", "limit": 50},
            headers=headers,
        )
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers.get("content-type", "")
        assert "req-fast-cloud" in csv_resp.text
        assert "req-std-cloud" in csv_resp.text
        assert "req-local" not in csv_resp.text
        assert csv_resp.text.splitlines()[0].startswith("timestamp,")

        until_cut = await client.get(
            "/v1/daari/spend/export",
            params={"since": "2000-01-01T00:00:00+00:00", "until": SINCE, "limit": 50},
            headers=headers,
        )
        assert until_cut.status_code == 200
        until_ids = {row["request_id"] for row in until_cut.json()["rows"]}
        assert until_ids == {"req-old"}

    audit = audit_log_from_settings(settings)
    actions = [row["action"] for row in audit.list(limit=20)]
    assert "admin.spend.export" in actions


@pytest.mark.asyncio
async def test_http_spend_export_disabled_is_404(settings, tmp_path):
    from httpx import ASGITransport, AsyncClient

    from daari.router.router import AppContext
    from daari.server.app import create_app

    settings.server.api_key = "master-sekret"
    settings.enterprise.sso.enabled = False
    settings.usage.spend.enabled = False
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/v1/daari/spend/export",
            params={"since": SINCE},
            headers={"Authorization": "Bearer master-sekret"},
        )
        assert resp.status_code == 404


def test_export_filters_by_until(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    _row(ledger, ts=OLD, request_id="req-old")
    _row(ledger, ts=NEW, request_id="req-new")
    rows = list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00", until=SINCE))
    assert [row["request_id"] for row in rows] == ["req-old"]
    assert ledger.count_rows(since="2000-01-01T00:00:00+00:00", until=SINCE) == 1
