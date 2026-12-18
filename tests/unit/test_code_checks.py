import json

import pytest
from pydantic import ValidationError

from daari.eval.code_checks import Binding, Check, Evidence, Plan, classify
from daari.eval import code_fixture
from daari.eval.ledger import Ledger, reconcile


BINDING = Binding(base="a" * 64, suite="b" * 64, environment="c" * 64, candidate="d" * 64)
PLAN = Plan(binding=BINDING, targets=("target",), preserve=("old", "stable"))
PASS = ("pass", "pass")
FAIL = ("fail", "fail")


def observations(*, binding=BINDING, base=FAIL, target=PASS, stable=PASS):
    return Evidence(
        binding=binding,
        checks=(
            Check(name="old", base=FAIL, candidate=FAIL),
            Check(name="stable", base=PASS, candidate=stable),
            Check(name="target", base=base, candidate=target),
        ),
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "pass"),
        ({"target": FAIL}, "target_unfixed"),
        ({"stable": FAIL}, "regression"),
        ({"stable": FAIL, "target": FAIL}, "regression"),
        ({"base": PASS}, "unavailable"),
        ({"base": ("pass", "fail")}, "flaky"),
        ({"target": ("pass", "fail")}, "flaky"),
        ({"stable": ("pass", "timeout")}, "timeout"),
        ({"target": ("vacuous", "vacuous")}, "unavailable"),
        ({"target": ("unavailable", "pass")}, "unavailable"),
    ],
)
def test_distinguishes_preexisting_failures_from_new_evidence(changes, expected):
    assert classify(PLAN, observations(**changes), authorized=True, isolated=True) == expected


@pytest.mark.parametrize("field", ["candidate", "suite", "environment", "base"])
def test_pass_does_not_transfer(field):
    changed = BINDING.model_copy(update={field: "f" * 64})
    evidence = observations(binding=changed)
    assert classify(PLAN, evidence, authorized=True, isolated=True) == "unavailable"


def test_no_permission_or_no_isolation_never_uses_a_pass():
    assert classify(PLAN, observations()) == "denied"
    assert classify(PLAN, observations(), authorized=True) == "unavailable"
    assert classify(PLAN, None, authorized=True, isolated=True) == "unavailable"


def test_exact_check_set_and_no_untrusted_fields():
    evidence = observations()
    for checks in (evidence.checks[1:], evidence.checks + evidence.checks[:1]):
        partial = Evidence(binding=BINDING, checks=checks)
        assert classify(PLAN, partial, authorized=True, isolated=True) == "unavailable"
    with pytest.raises(ValidationError):
        Plan(binding=BINDING, targets=(), preserve=("stable",))
    with pytest.raises(ValidationError):
        Plan(binding=BINDING, targets=("target",), preserve=("target",))
    with pytest.raises(ValidationError):
        Check(name="old", base=FAIL, candidate=PASS, stdout="private")


def test_offline_replay_never_treats_public_checks_as_final_grades(capsys, monkeypatch):
    code_fixture.main()
    report = json.loads(capsys.readouterr().out)
    ledger = Ledger.model_validate(report["ledger"])
    assert report["summary"] == reconcile(ledger, code_fixture.TASKS)
    assert report["summary"]["successes"] == 1
    assert report["summary"]["assigned"] == report["summary"]["checks"] == 3
    assert report["summary"]["usd_per_success"] is None
    assert report["summary"]["discarded"] == 1
    assert [e.terminal for e in ledger.episodes] == ["submitted", "submitted", "reject"]
    assert [e.grade.result for e in ledger.episodes] == ["pass", "fail", "unknown"]
    for episode in ledger.episodes:
        record = report["decisions"][str(episode.id)]
        assert record["verdict"] == ("target_unfixed" if episode.terminal == "reject" else "pass")
        Binding.model_validate(record["binding"])

    monkeypatch.setattr(code_fixture, "FINAL_GRADES", {})
    code_fixture.main()
    ungraded = json.loads(capsys.readouterr().out)
    assert ungraded["summary"]["successes"] == 0
    assert list(ungraded["decisions"].values()) == list(report["decisions"].values())
