import json
from copy import deepcopy

import pytest

from daari.eval import research_fixture as fixture
from daari.eval.ledger import Ledger, reconcile


def test_worked_example_round_trip(capsys):
    fixture.main()
    report = json.loads(capsys.readouterr().out)
    ledger = Ledger.model_validate_json(json.dumps(report["ledger"]))
    assert (
        report["summary"]
        == reconcile(ledger, fixture.TASKS)
        == {
            "assigned": 2,
            "successes": 1,
            "discarded": 1,
            "checks": 1,
            "errors": 0,
            "timeouts": 1,
            "missing_prices": 0,
            "total_usd": "0.014",
            "usd_per_success": "0.014",
        }
    )
    retry, timeout = ledger.episodes
    assert sum(a.micro_usd for a in retry.attempts) == 10_000
    assert timeout.attempts[0].micro_usd == 4_000
    assert retry.grade.candidate == 3
    assert timeout.grade.candidate is None
    assert all(e.grade.visibility == "evaluation_only" for e in ledger.episodes)
    assert fixture.ANSWER not in json.dumps(report)
    for left, right in zip(ledger.episodes, fixture.run().episodes, strict=True):
        assert left.id != right.id
        assert left.attempts == right.attempts
        assert left.grade == right.grade


def test_final_grader_cannot_change_choices(monkeypatch):
    before = fixture.run()
    monkeypatch.setattr(fixture, "ANSWER", "different")
    after = fixture.run()
    assert before.episodes[0].attempts == after.episodes[0].attempts
    assert after.episodes[0].grade.result == "fail"
    summary = reconcile(after, fixture.TASKS)
    assert summary["successes"] == 0
    assert summary["total_usd"] == "0.014"
    assert summary["usd_per_success"] is None


def test_missing_price_is_not_free():
    data = fixture.run().model_dump(mode="json")
    attempt = data["episodes"][1]["attempts"][0]
    attempt.update(micro_usd=None, provenance="unknown")
    missing = reconcile(Ledger.model_validate(data), fixture.TASKS)
    assert missing["missing_prices"] == 1
    assert missing["total_usd"] is missing["usd_per_success"] is None
    attempt.update(micro_usd=0, provenance="estimated", result="error")
    data["episodes"][1]["terminal"] = "error"
    error = reconcile(Ledger.model_validate(data), fixture.TASKS)
    assert error["missing_prices"] == error["timeouts"] == 0
    assert error["errors"] == 1
    assert error["usd_per_success"] == "0.01"


def test_accepted_check_grades_its_candidate_not_the_check():
    data = fixture.run().model_dump(mode="json")
    episode = data["episodes"][0]
    episode["attempts"].pop()
    episode["attempts"][-1]["result"] = "accept"
    episode["grade"].update(candidate=1, result="fail")
    summary = reconcile(Ledger.model_validate(data), fixture.TASKS)
    assert summary["discarded"] == summary["successes"] == 0
    assert summary["total_usd"] == "0.007"


@pytest.mark.parametrize(
    "corruption",
    [
        "schema",
        "unassigned",
        "duplicate_task",
        "duplicate_episode",
        "missing_episode",
        "missing_id",
        "duplicate_attempt",
        "missing_attempt",
        "wrong_parent",
        "missing_grade",
        "stale_grade",
        "timeout_pass",
        "negative",
        "fraction",
        "unknown",
        "raw_text",
        "invalid_action",
    ],
)
def test_corrupt_evidence_is_not_a_result(corruption):
    data = fixture.run().model_dump(mode="json")
    first, second = data["episodes"]
    attempts = first["attempts"]
    match corruption:
        case "schema":
            data["schema_version"] = "future"
        case "unassigned":
            first["task"] = "other"
        case "duplicate_task":
            second["task"] = first["task"]
        case "duplicate_episode":
            second["id"] = first["id"]
        case "missing_episode":
            data["episodes"].pop()
        case "missing_id":
            del first["id"]
        case "duplicate_attempt":
            attempts.insert(1, deepcopy(attempts[0]))
        case "missing_attempt":
            attempts.pop(1)
        case "wrong_parent":
            attempts[2]["parent"] = 1
        case "missing_grade":
            del first["grade"]
        case "stale_grade":
            first["grade"]["candidate"] = 1
        case "timeout_pass":
            second["grade"]["result"] = "pass"
        case "negative":
            attempts[0]["micro_usd"] = -1
        case "fraction":
            attempts[0]["micro_usd"] = 0.5
        case "unknown":
            attempts[0]["provenance"] = "unknown"
        case "raw_text":
            attempts[0]["output"] = "must not be in the report"
        case "invalid_action":
            attempts[0]["action"] = "check"
    with pytest.raises(ValueError):
        reconcile(Ledger.model_validate(data), fixture.TASKS)
