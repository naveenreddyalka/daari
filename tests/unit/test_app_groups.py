"""Unit tests for app groups with shared budgets and usage (#2530)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from daari.auth.budgets import budget_error, budget_status, tightest_window
from daari.auth.virtual_keys import BudgetWindow, VirtualKeyStore
from daari.config.settings import Settings
from daari.observability.spend import SpendContext, SpendLedger, bind_spend_context
from daari.observability.usage import UsageLedger


def _make_store_and_ledger(tmp_path: Path) -> tuple[VirtualKeyStore, UsageLedger]:
    store = VirtualKeyStore(tmp_path / "keys.db", enabled=True)
    ledger = UsageLedger(tmp_path / "usage.db", enabled=True)
    return store, ledger


def test_app_group_crud_and_membership(tmp_path: Path) -> None:
    store, _ = _make_store_and_ledger(tmp_path)
    team = store.create_team("checkout-team")
    k1 = store.create("checkout-api", team=team.name)
    k2 = store.create("checkout-worker")
    k3 = store.create("unrelated-svc")

    group = store.create_app_group(
        "checkout-bot",
        name="Checkout Bot",
        max_budget=25.0,
        budget_window="day",
        key_ids=[k2.key.key_id],
        team_ids=[team.team_id],
    )
    assert group.app_group_id == "checkout-bot"
    assert group.name == "Checkout Bot"
    assert group.max_budget == 25.0
    assert group.budget_window == "day"
    assert group.key_ids == (k2.key.key_id,)
    assert group.team_ids == (team.team_id,)

    # Duplicate id rejected.
    with pytest.raises(ValueError, match="already exists"):
        store.create_app_group("checkout-bot", max_budget=10.0)

    # Get & list.
    fetched = store.get_app_group("checkout-bot")
    assert fetched is not None
    assert fetched.name == "Checkout Bot"
    assert [g.app_group_id for g in store.list_app_groups()] == ["checkout-bot"]

    # Membership lookup by key_id or team_id.
    assert [g.app_group_id for g in store.app_groups_for_member(key_id=k2.key.key_id)] == [
        "checkout-bot"
    ]
    assert [
        g.app_group_id
        for g in store.app_groups_for_member(key_id=k1.key.key_id, team_id=team.team_id)
    ] == ["checkout-bot"]
    assert store.app_groups_for_member(key_id=k3.key.key_id) == []

    # Client IDs resolve across direct keys and team keys.
    cids = set(store.app_group_client_ids("checkout-bot"))
    assert (k1.key.client_id or k1.key.key_id) in cids
    assert (k2.key.client_id or k2.key.key_id) in cids
    assert (k3.key.client_id or k3.key.key_id) not in cids

    # Update budget, window, and members.
    updated = store.update_app_group(
        "checkout-bot",
        max_budget=50.0,
        budget_window="month",
        add_key_ids=[k3.key.key_id],
        remove_key_ids=[k2.key.key_id],
    )
    assert updated is not None
    assert updated.max_budget == 50.0
    assert updated.budget_window == "month"
    assert k3.key.key_id in updated.key_ids
    assert k2.key.key_id not in updated.key_ids

    # Delete.
    assert store.delete_app_group("checkout-bot") is True
    assert store.delete_app_group("checkout-bot") is False
    assert store.get_app_group("checkout-bot") is None


def test_app_group_shared_budget_exhaustion_and_isolation(tmp_path: Path) -> None:
    store, ledger = _make_store_and_ledger(tmp_path)
    k1 = store.create("app-key-a", budget_windows=(BudgetWindow("day", 10.0),))
    k2 = store.create("app-key-b", budget_windows=(BudgetWindow("day", 10.0),))
    k3 = store.create("outsider-key", budget_windows=(BudgetWindow("day", 10.0),))

    # Shared cap ($1.00/day) is tighter than each key's $10/day cap.
    group = store.create_app_group(
        "support-copilot",
        max_budget=1.0,
        budget_window="day",
        key_ids=[k1.key.key_id, k2.key.key_id],
    )
    group_cids = {group.app_group_id: store.app_group_client_ids(group.app_group_id)}

    # Key A spends $0.60 on L6 (at $0.002/1k -> 300_000 tokens).
    k1_cid = k1.key.client_id or k1.key.key_id
    k2_cid = k2.key.client_id or k2.key.key_id
    k3_cid = k3.key.client_id or k3.key.key_id
    ledger.record(
        tier="L6",
        client_id=k1_cid,
        input_tokens=300_000,
        output_tokens=0,
    )
    # Tightest cap for Key B is the app group ($0.40 remaining vs key's $10.00).
    statuses_b = budget_status(
        k2.key,
        None,
        ledger,
        client_id=k2_cid,
        team_client_ids=[],
        app_groups=[group],
        app_group_client_ids=group_cids,
        fallback_per_1k=0.002,
    )
    tight = tightest_window(statuses_b)
    assert tight is not None
    assert tight.scope == "app_group"
    assert tight.app_group_id == "support-copilot"
    assert not tight.exceeded
    assert tight.remaining == pytest.approx(0.4, abs=1e-4)

    # Key B spends $0.50 -> shared spend is $1.10 >= $1.00.
    ledger.record(
        tier="L6",
        client_id=k2_cid,
        input_tokens=250_000,
        output_tokens=0,
    )
    for member, cid in ((k1.key, k1_cid), (k2.key, k2_cid)):
        statuses = budget_status(
            member,
            None,
            ledger,
            client_id=cid,
            team_client_ids=[],
            app_groups=[group],
            app_group_client_ids=group_cids,
            fallback_per_1k=0.002,
        )
        exceeded = next((s for s in statuses if s.exceeded), None)
        assert exceeded is not None
        assert exceeded.scope == "app_group"
        assert exceeded.app_group_id == "support-copilot"
        err = budget_error(
            client_id=cid,
            window=exceeded.window,
            spend=exceeded.spend,
            scope=exceeded.scope,
            app_group_id=exceeded.app_group_id,
        )
        assert err["scope"] == "app_group"
        assert err["app_group_id"] == "support-copilot"

    # Non-member key C is isolated and not exceeded.
    statuses_c = budget_status(
        k3.key,
        None,
        ledger,
        client_id=k3_cid,
        team_client_ids=[],
        app_groups=store.app_groups_for_member(key_id=k3.key.key_id),
        app_group_client_ids={},
        fallback_per_1k=0.002,
    )
    assert not any(s.exceeded for s in statuses_c)


def test_spend_ledger_records_and_groups_by_app_group(tmp_path: Path) -> None:
    spend = SpendLedger(tmp_path / "spend.db", enabled=True)
    token = bind_spend_context(
        SpendContext(
            key_id="k1",
            team_id="t1",
            app_group_id="checkout-bot",
            client_id="c1",
            request_id="req-1",
            requested_model="gpt-5",
        )
    )
    try:
        spend.record_from_usage(
            tier="L6",
            model="gpt-5",
            provider="openai",
            input_tokens=1000,
            output_tokens=500,
            reported_cost=0.12,
        )
    finally:
        from daari.observability.spend import _spend_ctx

        _spend_ctx.reset(token)

    rows = list(spend.iter_rows(since="2000-01-01T00:00:00+00:00"))
    assert len(rows) == 1
    assert rows[0]["app_group_id"] == "checkout-bot"

    grouped = spend.grouped_report(
        since="2000-01-01T00:00:00+00:00",
        group_by=["app_group"],
    )
    assert len(grouped) == 1
    assert grouped[0]["app_group"] == "checkout-bot"
    assert grouped[0]["cost_usd"] == pytest.approx(0.12, abs=1e-6)


def test_report_by_app_group_rolls_up_clients(tmp_path: Path) -> None:
    store, _ = _make_store_and_ledger(tmp_path)
    k1 = store.create("app-a")
    k2 = store.create("app-b")
    store.create_app_group(
        "checkout-bot",
        name="Checkout Bot",
        max_budget=20.0,
        key_ids=[k1.key.key_id, k2.key.key_id],
    )
    clients = [
        {
            "client_id": k1.key.client_id or k1.key.key_id,
            "requests": 3,
            "cache_hits": 1,
            "local_requests": 2,
            "frontier_requests": 1,
            "estimated_saved_usd": 0.05,
        },
        {
            "client_id": k2.key.client_id or k2.key.key_id,
            "requests": 5,
            "cache_hits": 2,
            "local_requests": 3,
            "frontier_requests": 2,
            "estimated_saved_usd": 0.10,
        },
    ]
    rolled = store.report_by_app_group(clients)
    assert len(rolled) == 1
    assert rolled[0]["app_group_id"] == "checkout-bot"
    assert rolled[0]["name"] == "Checkout Bot"
    assert rolled[0]["requests"] == 8
    assert rolled[0]["frontier_requests"] == 3
    assert rolled[0]["estimated_saved_usd"] == pytest.approx(0.15, abs=1e-4)


def test_doctor_flags_app_group_with_members_and_zero_budget(tmp_path: Path) -> None:
    from daari.setup.doctor import _check_app_groups

    db = tmp_path / "keys.db"
    store = VirtualKeyStore(db, enabled=True)
    k1 = store.create("svc-a")
    store.create_app_group(
        "unbounded-app",
        max_budget=0.0,
        max_requests=0,
        key_ids=[k1.key.key_id],
    )

    settings = Settings()
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(db)

    res = _check_app_groups(settings)
    assert res is not None
    assert res.ok is False
    assert "unbounded-app" in res.detail

    # Setting a positive budget clears the doctor warning.
    store.update_app_group("unbounded-app", max_budget=5.0)
    res_ok = _check_app_groups(settings)
    assert res_ok is None or res_ok.ok is True


def test_cli_app_groups_crud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from daari.cli.app import app

    db = tmp_path / "keys.db"
    settings = Settings()
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(db)
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)

    runner = CliRunner()
    r = runner.invoke(
        app,
        [
            "app-groups",
            "create",
            "checkout-bot",
            "--max-budget",
            "15",
            "--window",
            "day",
            "--key",
            "k-1",
            "--team",
            "t-1",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "checkout-bot" in r.output

    r_list = runner.invoke(app, ["app-groups", "list"])
    assert r_list.exit_code == 0, r_list.output
    assert "checkout-bot" in r_list.output

    r_update = runner.invoke(
        app,
        ["app-groups", "update", "checkout-bot", "--max-budget", "30", "--add-key", "k-2"],
    )
    assert r_update.exit_code == 0, r_update.output
    assert "30" in r_update.output

    r_del = runner.invoke(app, ["app-groups", "delete", "checkout-bot"])
    assert r_del.exit_code == 0, r_del.output
