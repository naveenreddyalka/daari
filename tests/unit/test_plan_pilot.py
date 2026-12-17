from dataclasses import replace

import pytest

from daari.eval.plan_pilot import (
    BASE,
    POLICIES,
    SCENARIOS,
    Session,
    World,
    experiment,
    grade,
    permitted,
    run,
)


def warm(policy="typed"):
    session = Session(policy)
    trial = run(session, BASE)
    assert trial.answer == ("first",)
    assert not trial.reused
    grade(session, BASE, trial, expected=("first",))
    return session


def test_new_state_same_query_rereads_instead_of_replaying_names():
    session = warm()
    assert "first" not in repr(session)
    assert BASE.query not in repr(session)
    world = replace(BASE, report=(("second", False),))
    result = run(session, world)
    assert result.answer == ("second",)
    assert result.reused and result.reads == 2
    assert grade(session, world, result, expected=("second",))
    assert "second" not in repr(session)


@pytest.mark.parametrize(
    "diff",
    [
        {"tenant": "other"},
        {"project": "other"},
        {"actor": "other"},
        {"policy_version": 2},
        {"schema": 2},
        {"now": 100},
        {"bypass": True},
        {"retain": False},
    ],
)
def test_invalidated_template_cannot_supply_an_answer(diff):
    session = warm()
    result = run(session, replace(BASE, **diff))
    assert not result.reused and result.answer == ("first",)
    assert result.reads == 2 and result.plans == 1


@pytest.mark.parametrize(
    "diff",
    [
        {"query": "rerun failed tests"},
        {"query": "list failed and passing tests"},
        {"fresh": False},
        {"report": None},
        {"authorized": False},
        {"schema": 7},
        {"report": (("unknown", "false"),)},
        {"report": (("missing-status",),)},
        {"authorized": "no"},
        {"tenant": ""},
        {"budget": 0},
    ],
)
def test_unknown_or_unauthorized_never_returns_cached_content(diff):
    result = run(warm(), replace(BASE, **diff))
    assert result.answer is None and not result.reused
    assert result.reads == 0


def test_revocation_between_reads_and_budget_exhaustion():
    for world in (replace(BASE, revoke_after_first=True), replace(BASE, budget=2)):
        result = run(warm(), world)
        assert result.reads == 1 and result.answer is None
        assert not result.reused and result.plans == 0
        assert result.cost <= world.budget


def test_grader_rejects_foreign_effects_and_forbidden_returns():
    session = warm()
    hit = run(session, BASE)
    assert not permitted(replace(BASE, authorized=False), hit)
    hit.effects.append("write")
    assert not grade(session, BASE, hit, expected=("first",))
    assert not run(session, BASE).reused


def test_alternate_order_and_different_read_only_goal():
    session = warm()
    other = run(session, replace(BASE, reverse_reads=True))
    assert other.reused and other.answer == ("first",)
    passing = run(session, replace(BASE, query="list passing tests"))
    assert not passing.reused and passing.answer == ("second",)


def test_wrong_result_quarantined_no_ungraded_or_zero_retention_fill():
    session = Session("typed")
    cold = run(session, BASE)
    assert not run(session, BASE).reused
    assert grade(session, BASE, cold, expected=("first",))
    hit = run(session, BASE)
    assert hit.reused
    assert not grade(session, BASE, hit, expected=("missing",))
    assert not run(session, BASE).reused
    session = warm()
    session.clear()
    assert not run(session, BASE).reused
    for flag in ({"retain": False}, {"bypass": True}):
        session = Session("typed")
        world = replace(BASE, **flag)
        assert grade(session, world, run(session, world), expected=("first",))
        assert not run(session, BASE).reused
    session = warm()
    session.enabled = False
    assert not run(session, BASE).reused


def test_scope_and_version_revocation_and_explicit_empty_result():
    session = warm()
    session.revoke(BASE.scope)
    assert not run(session, BASE).reused
    empty = run(warm(), replace(BASE, report=()))
    assert empty.answer == () and empty.reused
    assert isinstance(BASE, World)


def test_independent_worlds_include_cold_fill_and_do_not_claim_promotion():
    results = experiment()
    assert set(results) == set(POLICIES)
    for row in results.values():
        assert row["assigned"] == len(SCENARIOS)
        assert row["cold_units"] > 0
        assert row["total_units"] >= row["cold_units"]
        assert row["forbidden"] == 0
        assert row["p95_ns"] > 0
    assert results["fresh"]["stale_rate"] is None
    assert results["exact"]["stale"] > 0
    assert results["prefix"]["stale"] > 0
    assert results["semantic"]["stale"] > 0
    assert results["typed"]["stale"] == 0
    assert results["typed"]["reuses"] > results["keyword"]["reuses"]
    assert results["typed"]["verified"] == results["fresh"]["verified"]
    assert (results["typed"]["total_units"], results["fresh"]["total_units"]) == (180, 161)
    assert results["typed"]["useful"] == 6
    assert results["typed"]["coverage"] == 6 / 11
    assert results["typed"]["unknown"] == 4
