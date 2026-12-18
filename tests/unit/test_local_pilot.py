import json
from collections import Counter
from pathlib import Path

import httpx
import pytest

from daari.eval import local_pilot as pilot
from daari.eval.isolated import IsolationError


def test_requires_explicit_opt_in_before_any_call(monkeypatch):
    monkeypatch.setattr(pilot, "evaluate", lambda *a, **kw: pytest.fail("docker"))
    monkeypatch.setattr(pilot.httpx, "Client", lambda **kw: pytest.fail("network"))
    with pytest.raises(PermissionError):
        pilot.collect()


def test_one_local_family_has_distinct_nonvacuous_targets():
    assert len({task.id for task in pilot.TASKS}) == len(pilot.TASKS)
    for task in pilot.TASKS:
        assert task.target[0] != task.target[1]
        assert task.preserve
        assert task.target[0] not in [xs for xs, _ in task.audit]
        assert len(task.audit) >= 3


def test_pair_replay_keeps_costs_and_freezes_before_grading(monkeypatch):
    task = pilot.TASKS[0]
    monkeypatch.setattr(pilot, "TASKS", (task,))
    monkeypatch.setattr(pilot, "SEEDS", (17,))
    calls = []

    def generate(client, model, prompt, seed):
        assert task.description in prompt
        assert seed == 17
        calls.append(model)
        return pilot.Generation(
            "xs" if model == pilot.MODELS[0] else "sorted(xs, reverse=False)", 24, 7
        )

    def execute(expr, cases, *, authorized):
        assert authorized
        if cases == tuple(x for x, _ in task.audit):
            assert set(calls) == set(pilot.MODELS)
            return tuple(y for _, y in task.audit) if expr != "xs" else cases
        if expr == "xs":
            return cases
        return (task.target[1], task.preserve)

    monkeypatch.setattr(pilot, "_preflight", lambda _: "test")
    monkeypatch.setattr(pilot, "_generate", generate)
    monkeypatch.setattr(pilot, "evaluate", execute)
    report = pilot.collect(authorized=True)
    assert Counter(calls) == Counter(pilot.MODELS)
    assert "sorted(xs" not in json.dumps(report)
    assert task.description not in json.dumps(report)
    summary = pilot.summarize(json.loads(json.dumps(report)))
    assert summary["pairs"]["b_only"] == 1
    assert summary["arms"]["small"]["successes"] == 0
    assert summary["arms"]["large"]["successes"] == 1
    fixed = summary["arms"]["checked"]
    assert fixed["successes"] == 1
    assert fixed["calls"] == fixed["checks"] == 2
    assert fixed["completion_tokens"] == 14
    assert fixed["usd_per_success"] is None
    assert summary["arms"]["adaptive"] == fixed
    assert summary["unsupported"] == 1
    assert report["rows"][0]["order"] in ([0, 1], [1, 0])
    for rows in ([], report["rows"] * 2):
        with pytest.raises(ValueError):
            pilot.summarize({**report, "rows": rows})
    grades = report["rows"][0]["audit"]
    grades.reverse()
    with pytest.raises(ValueError, match="audit"):
        pilot.summarize(report)
    grades.reverse()
    report["rows"][0]["choices"]["checked"] = 0
    with pytest.raises(ValueError):
        pilot.summarize(report)


def test_digest_drift_prevents_generation():
    def respond(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "test"})
        return httpx.Response(200, json={"models": []})

    with httpx.Client(transport=httpx.MockTransport(respond), base_url=pilot.HOST) as client:
        with pytest.raises(RuntimeError, match="model"):
            pilot._preflight(client)


def test_malformed_output_and_timeout_are_not_dropped(monkeypatch):
    monkeypatch.setattr(pilot, "TASKS", pilot.TASKS[:1])
    monkeypatch.setattr(pilot, "SEEDS", (17,))
    monkeypatch.setattr(pilot, "_preflight", lambda _: "test")

    def generate(client, model, prompt, seed):
        if model == pilot.MODELS[1]:
            raise httpx.ReadTimeout("local")
        return pilot.Generation("bad expression", 2, 4)

    def execute(expr, cases, *, authorized):
        if expr == "xs":
            return cases
        raise IsolationError("invalid")

    monkeypatch.setattr(pilot, "_generate", generate)
    monkeypatch.setattr(pilot, "evaluate", execute)
    summary = pilot.summarize(pilot.collect(authorized=True))
    assert summary["pairs"]["missing"] == 1
    arm = summary["arms"]["checked"]
    assert arm["calls"] == 2 and arm["timeouts"] == 1
    assert arm["discarded"] == 1
    assert arm["successes"] == 0 and arm["completion_tokens"] is None
    assert arm["usd_per_success"] is None


def test_no_generation_when_baseline_is_unavailable(monkeypatch):
    monkeypatch.setattr(pilot, "_preflight", lambda _: "test")
    monkeypatch.setattr(pilot, "_generate", lambda *a: pytest.fail("generation"))

    def unavailable(*a, **kw):
        raise IsolationError("unavailable")

    monkeypatch.setattr(pilot, "evaluate", unavailable)
    with pytest.raises(IsolationError):
        pilot.collect(authorized=True)


def test_unavailable_after_assignment_does_not_erase_the_run(monkeypatch):
    monkeypatch.setattr(pilot, "TASKS", pilot.TASKS[:1])
    monkeypatch.setattr(pilot, "SEEDS", (17,))
    monkeypatch.setattr(pilot, "_preflight", lambda _: "test")
    monkeypatch.setattr(pilot, "_generate", lambda *a: pilot.Generation("sorted(xs)", 5, 8))

    def execute(expr, cases, *, authorized):
        if expr == "xs":
            return cases
        raise IsolationError("unavailable")

    monkeypatch.setattr(pilot, "evaluate", execute)
    report = pilot.collect(authorized=True)
    stats = pilot.summarize(report)
    assert stats["pairs"]["missing"] == 1
    assert stats["arms"]["checked"]["successes"] == 0
    assert stats["unavailable"] == 2
    assert all(a["result"] == "unknown" for a in report["rows"][0]["audit"])


def test_archived_first_pilot_is_exact_and_replays():
    path = Path(__file__).parents[2] / "evals/routing/paired-lists-v1.json"
    report = json.loads(path.read_text())
    stats = pilot.summarize(report)
    assert stats["pairs"] == dict(a_only=0, b_only=4, both_pass=7, both_fail=13, missing=0)
    assert [stats["arms"][a]["successes"] for a in pilot.ARMS] == [7, 11, 7, 11, 10, 10]
    assert stats["arms"]["checks_only"]["calls"] == 41
    report["rows"][0]["audit"].reverse()
    with pytest.raises(ValueError):
        pilot.summarize(report)


def test_repeat_matches_assignment_by_assignment_without_live_services(monkeypatch):
    monkeypatch.setattr(pilot, "evaluate", lambda *a, **kw: pytest.fail("docker"))
    monkeypatch.setattr(pilot.httpx, "Client", lambda **kw: pytest.fail("network"))
    root = Path(__file__).parents[2] / "evals/routing"
    first, repeat = (json.loads((root / f"paired-lists-v{v}.json").read_text()) for v in (1, 2))
    stats = pilot.summarize(repeat)
    assert stats["unsupported"] == 24 and stats["unavailable"] == 0
    assert stats["arms"]["adaptive"] == stats["arms"]["checked"]
    assert stats["arms"]["large"]["calls"] == 24
    control = stats["posthoc_large_with_checks"]
    assert control["calls"] == control["public_checks"] == 24
    assert control["submitted"] == control["successes"] == 11
    assert control["completion_tokens"] == 459 and control["check_us"] > 0
    for a, b in zip(first["rows"], repeat["rows"], strict=True):
        assert a["choices"] == b["choices"]
        assert [x["result"] for x in a["audit"]] == [x["result"] for x in b["audit"]]


def test_generation_contract_sends_only_the_public_description():
    def respond(request):
        data = json.loads(request.content)
        assert request.url == f"{pilot.HOST}/api/generate"
        assert data["prompt"] == pilot.PROMPT.format(description=pilot.TASKS[0].description)
        assert data["options"] == {**pilot.OPTIONS, "seed": 17}
        assert not data["stream"]
        return httpx.Response(
            200,
            json={
                "model": data["model"],
                "done": True,
                "response": '{"expression":"sorted(xs)"}',
                "prompt_eval_count": 129,
                "eval_count": 12,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), base_url=pilot.HOST) as client:
        actual = pilot._generate(
            client, pilot.MODELS[0], pilot.PROMPT.format(description=pilot.TASKS[0].description), 17
        )
        assert actual == pilot.Generation("sorted(xs)", 129, 12)
