"""Classify repeated R4 observations. No code execution or process access."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from daari.eval.ledger import Record

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, Field(min_length=1)]
Outcome = Literal["pass", "fail", "vacuous", "unavailable", "timeout"]
Verdict = Literal[
    "pass", "target_unfixed", "regression", "flaky", "timeout", "unavailable", "denied"
]


class Binding(Record):
    base: Digest
    candidate: Digest
    suite: Digest
    environment: Digest


class Plan(Record):
    binding: Binding
    targets: tuple[Name, ...] = Field(min_length=1)
    preserve: tuple[Name, ...]

    @model_validator(mode="after")
    def distinct_checks(self) -> Self:
        names = self.targets + self.preserve
        if len(set(names)) != len(names):
            raise ValueError("each check must have one role")
        return self


class Check(Record):
    name: Name
    base: tuple[Outcome, Outcome]
    candidate: tuple[Outcome, Outcome]


class Evidence(Record):
    binding: Binding
    checks: tuple[Check, ...]


def classify(
    plan: Plan, evidence: Evidence | None, *, authorized: bool = False, isolated: bool = False
) -> Verdict:
    """Only interpret a complete match to the trusted plan; never infer a final grade."""
    if authorized is not True:
        return "denied"
    if isolated is not True or evidence is None or evidence.binding != plan.binding:
        return "unavailable"

    checks = {c.name: c for c in evidence.checks}
    expected = set(plan.targets + plan.preserve)
    if len(checks) != len(evidence.checks) or checks.keys() != expected:
        return "unavailable"

    repeats = [pair for c in evidence.checks for pair in (c.base, c.candidate)]
    if any("timeout" in pair for pair in repeats):
        return "timeout"
    if any(outcome in {"unavailable", "vacuous"} for pair in repeats for outcome in pair):
        return "unavailable"
    if any(first != second for first, second in repeats):
        return "flaky"

    # A repair needs a failing target on the clean base. An unrelated failure
    # already present on that base is not a new regression.
    if any(checks[name].base[0] != "fail" for name in plan.targets):
        return "unavailable"
    if any(checks[n].base[0] == "pass" and checks[n].candidate[0] == "fail" for n in plan.preserve):
        return "regression"
    if any(checks[name].candidate[0] == "fail" for name in plan.targets):
        return "target_unfixed"
    return "pass"
