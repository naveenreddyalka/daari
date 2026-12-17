"""Replay the R0 worked example without a model, gateway, or user data."""

import json
from itertools import pairwise
from uuid import uuid4

from daari.eval.ledger import Attempt, Episode, Grade, Ledger, reconcile

TASKS = ("sort-ascending", "sort-timeout")
ANSWER = "2,3,11"


def _decide(values: tuple[str, ...], *, timeout: bool = False) -> tuple[list[Attempt], str | None]:
    attempts = []

    def record(action, result, price):
        attempts.append(
            Attempt(
                seq=len(attempts) + 1,
                parent=len(attempts) or None,
                action=action,
                result=result,
                micro_usd=price,
                provenance="estimated",
            )
        )

    if timeout:
        record("generate", "timeout", 4_000)
        return attempts, None

    candidate = sorted(values)
    record("generate", "candidate", 2_000)
    # The public check tests ordering, not completeness or the reference answer.
    ordered = all(int(a) <= int(b) for a, b in pairwise(candidate))
    record("check", "accept" if ordered else "reject", 1_000)
    if not ordered:
        candidate = sorted(values, key=int)
        record("generate", "candidate", 7_000)
    return attempts, ",".join(candidate)


def run() -> Ledger:
    # Freeze both traces before the independent exact-match grading pass.
    decisions = (_decide(("3", "11", "2")), _decide(("8", "1"), timeout=True))
    episodes = []
    for task, (attempts, output) in zip(TASKS, decisions, strict=True):
        grade = Grade(
            grader="exact-match-v1",
            visibility="evaluation_only",
            candidate=None
            if output is None
            else next(a.seq for a in reversed(attempts) if a.result == "candidate"),
            result="unknown" if output is None else ("pass" if output == ANSWER else "fail"),
        )
        episodes.append(
            Episode(
                id=uuid4(),
                task=task,
                terminal="timeout" if output is None else "submitted",
                attempts=tuple(attempts),
                grade=grade,
            )
        )
    return Ledger(
        schema_version="daari.offline.v1",
        split="development",
        policy="synthetic-sort-v1",
        episodes=tuple(episodes),
    )


def main() -> None:
    ledger = run()
    print(
        json.dumps({"ledger": ledger.model_dump(mode="json"), "summary": reconcile(ledger, TASKS)})
    )


if __name__ == "__main__":
    main()
