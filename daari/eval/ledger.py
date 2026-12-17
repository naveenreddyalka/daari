"""Accounting for serial, equally weighted, offline development episodes."""

from collections import Counter
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, UUID4, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Attempt(Record):
    seq: StrictInt = Field(gt=0)
    parent: StrictInt | None
    action: Literal["generate", "check"]
    result: Literal["candidate", "reject", "accept", "timeout", "error"]
    micro_usd: StrictInt | None = Field(ge=0)
    provenance: Literal["estimated", "billed", "unknown"]

    @model_validator(mode="after")
    def validate_attempt(self) -> Self:
        if (self.micro_usd is None) != (self.provenance == "unknown"):
            raise ValueError("only unknown charges must have null cost")
        if self.result not in {"timeout", "error"}:
            if (self.action == "generate") != (self.result == "candidate"):
                raise ValueError("result does not match action")
        return self


class Grade(Record):
    candidate: StrictInt | None
    grader: str = Field(min_length=1)
    visibility: Literal["evaluation_only"]
    result: Literal["pass", "fail", "unknown"]


class Episode(Record):
    id: UUID4
    task: str = Field(min_length=1)
    terminal: Literal["submitted", "timeout", "error", "reject"]
    attempts: tuple[Attempt, ...] = Field(min_length=1)
    grade: Grade

    @model_validator(mode="after")
    def reconcile_path(self) -> Self:
        candidate = None
        for seq, attempt in enumerate(self.attempts, 1):
            parent = None if seq == 1 else seq - 1
            if attempt.seq != seq or attempt.parent != parent:
                raise ValueError("missing, duplicated or disconnected attempt")
            if (attempt.action == "check") != (candidate is not None):
                raise ValueError("check must follow an ungraded candidate")
            if attempt.result in {"timeout", "accept"} and seq != len(self.attempts):
                raise ValueError("attempt after a terminal result")
            if attempt.result == "candidate":
                candidate = seq
            elif attempt.result != "accept":
                candidate = None

        if self.terminal == "submitted":
            if candidate is None or self.grade.candidate != candidate:
                raise ValueError("grade must reference the selected candidate")
        elif (
            self.attempts[-1].result != self.terminal
            or self.grade.candidate is not None
            or self.grade.result != "unknown"
        ):
            raise ValueError("an unfinished episode cannot have a candidate grade")
        return self


class Ledger(Record):
    schema_version: Literal["daari.offline.v1"]
    policy: str = Field(min_length=1)
    split: Literal["development"]
    episodes: tuple[Episode, ...] = Field(min_length=1)


def reconcile(ledger: Ledger, assigned: tuple[str, ...]) -> dict[str, int | str | None]:
    """Use the original assignment, not the surviving rows, as the denominator."""
    tasks = Counter(e.task for e in ledger.episodes)
    if len(set(assigned)) != len(assigned) or tasks != Counter(assigned):
        raise ValueError("expected one episode per assigned task")
    if len({e.id for e in ledger.episodes}) != len(assigned):
        raise ValueError("duplicate episode ID")

    attempts = [a for e in ledger.episodes for a in e.attempts]
    missing = sum(a.micro_usd is None for a in attempts)
    successes = sum(e.grade.result == "pass" for e in ledger.episodes)
    generated = sum(a.result == "candidate" for a in attempts)
    submitted = sum(e.terminal == "submitted" for e in ledger.episodes)
    total = Decimal(sum(a.micro_usd for a in attempts if a.micro_usd is not None)) / 1_000_000
    return {
        "assigned": len(assigned),
        "successes": successes,
        "discarded": generated - submitted,
        "checks": sum(a.action == "check" for a in attempts),
        "errors": sum(a.result == "error" for a in attempts),
        "timeouts": sum(e.terminal == "timeout" for e in ledger.episodes),
        "missing_prices": missing,
        "total_usd": None if missing else format(total, "f"),
        "usd_per_success": None if missing or not successes else format(total / successes, "f"),
    }
