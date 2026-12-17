"""Synthetic R4 replay: no candidate source, test runner or external data."""

import json
from hashlib import sha256
from uuid import uuid4

from daari.eval.code_checks import Binding, Check, Evidence, Plan, Verdict, classify
from daari.eval.ledger import Attempt, Episode, Grade, Ledger, reconcile

TASKS = ("repair-01", "repair-02", "repair-03")
PASS = ("pass", "pass")
FAIL = ("fail", "fail")


def _binding(task: str) -> Binding:
    # Synthetic revision labels stand in for artifact digests in this replay.
    return Binding(
        base=sha256(b"fixture-base-v1").hexdigest(),
        suite=sha256(b"fixture-target-and-preservation-v1").hexdigest(),
        environment=sha256(b"synthetic-v1").hexdigest(),
        candidate=sha256(task.encode()).hexdigest(),
    )


FINAL_GRADES = {_binding("repair-01"): "pass", _binding("repair-02"): "fail"}


def _replay(task: str) -> tuple[Binding, Verdict]:
    plan = Plan(binding=_binding(task), targets=("target",), preserve=("stable", "existing"))
    recorded = Evidence(
        binding=_binding(task),
        checks=(
            Check(name="target", base=FAIL, candidate=FAIL if task == "repair-03" else PASS),
            Check(name="stable", base=PASS, candidate=PASS),
            Check(name="existing", base=FAIL, candidate=FAIL),
        ),
    )
    # Both flags describe the simulated record, never permission to invoke a runner.
    return plan.binding, classify(plan, recorded, authorized=True, isolated=True)


def main() -> None:
    decisions = {task: _replay(task) for task in TASKS}
    episodes = []
    records = {}
    for task, (binding, verdict) in decisions.items():
        if verdict not in {"pass", "target_unfixed", "regression"}:
            raise ValueError(f"expected a decisive synthetic observation, got {verdict}")
        selected = verdict == "pass"
        episode_id = uuid4()
        records[str(episode_id)] = {"binding": binding.model_dump(), "verdict": verdict}
        episodes.append(
            Episode(
                id=episode_id,
                task=task,
                terminal="submitted" if selected else "reject",
                attempts=(
                    Attempt(
                        seq=1,
                        parent=None,
                        action="generate",
                        result="candidate",
                        provenance="unknown",
                        micro_usd=None,
                    ),
                    Attempt(
                        seq=2,
                        parent=1,
                        action="check",
                        result="accept" if selected else "reject",
                        provenance="unknown",
                        micro_usd=None,
                    ),
                ),
                grade=Grade(
                    candidate=1 if selected else None,
                    grader="synthetic-final-v1",
                    visibility="evaluation_only",
                    result=FINAL_GRADES.get(binding, "unknown") if selected else "unknown",
                ),
            )
        )
    ledger = Ledger(
        schema_version="daari.offline.v1",
        policy="synthetic-code-checks-v1",
        split="development",
        episodes=tuple(episodes),
    )
    report = {
        "decisions": records,
        "ledger": ledger.model_dump(mode="json"),
        "summary": reconcile(ledger, TASKS),
    }
    print(json.dumps(report))


if __name__ == "__main__":
    main()
