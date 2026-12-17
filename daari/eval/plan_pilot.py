"""Read-only R5 simulation on public in-memory test reports. No external tools."""

import json
import math
from collections import Counter
from dataclasses import dataclass, field, replace
from time import perf_counter_ns

POLICIES = ("fresh", "exact", "prefix", "semantic", "keyword", "typed")
ANSWERS = {"exact", "prefix", "semantic"}
INTENTS = {"list failed tests": False, "which tests broke": False, "list passing tests": True}
Scope = tuple[str, str, str]
PLAN_COST = 4
TTL = 60


@dataclass(frozen=True)
class World:
    query: str = "list failed tests"
    report: tuple[tuple[str, bool], ...] | None = (("first", False), ("second", True))
    tenant: str = "org"
    project: str = "repo"
    actor: str = "user"
    policy_version: int = 1
    schema: int = 1
    observed_revision: int = 1
    now: int = 0
    authorized: bool = True
    fresh: bool = True
    retain: bool = True
    bypass: bool = False
    revoke_after_first: bool = False
    reverse_reads: bool = False
    budget: int = 10

    @property
    def scope(self) -> Scope:
        return self.tenant, self.project, self.actor


@dataclass(frozen=True)
class Template:
    # The only allowed procedure: read names and outcomes, then filter by status.
    passing: bool
    schema: int
    policy_version: int
    expires: int


@dataclass
class Session:
    policy: str
    enabled: bool = True
    entries: dict[tuple[Scope, str], Template] = field(default_factory=dict)
    # Only the three simulated answer-cache controls populate this mapping.
    answers: dict[tuple[Scope, str], tuple[str, ...]] = field(default_factory=dict)
    quarantined: set[tuple[Scope, str]] = field(default_factory=set)

    def __post_init__(self):
        if self.policy not in POLICIES:
            raise ValueError("unknown policy")

    def clear(self):
        self.entries.clear()
        self.answers.clear()
        self.quarantined.clear()

    def revoke(self, scope: Scope):
        for key in set(self.entries) | self.quarantined:
            if key[0] == scope:
                self.entries.pop(key, None)
                self.answers.pop(key, None)
                self.quarantined.discard(key)

    def key(self, world: World):
        match self.policy:
            case "typed":
                slot = str(INTENTS[world.query])
            case "keyword":
                slot = world.query.split()[1]
            case "prefix":
                slot = f"{INTENTS[world.query]}:{world.observed_revision}"
            case "semantic":
                slot = "tests"  # deliberately broad similarity control
            case _:
                slot = world.query
        return world.scope, slot


@dataclass
class Trial:
    answer: tuple[str, ...] | None = None
    reused: bool = False
    reason: str = "cold"
    candidates: int = 0
    plans: int = 0
    cost: int = 0
    effects: list[str] = field(default_factory=list)

    @property
    def reads(self):
        return len(self.effects)


def _eligible(world: World) -> bool:
    return (
        world.authorized is True
        and world.fresh is True
        and type(world.query) is str
        and world.query in INTENTS
        and all(type(part) is str and part for part in world.scope)
        and type(world.schema) is int
        and world.schema in (1, 2)
        and type(world.report) is tuple
        and all(
            type(row) is tuple and len(row) == 2 and type(row[0]) is str and type(row[1]) is bool
            for row in world.report
        )
    )


def _cacheable(session, world):
    return (
        session.enabled is True
        and world.retain is True
        and world.bypass is False
        and session.policy != "fresh"
    )


def run(session: Session, world: World) -> Trial:
    trial = Trial()
    if not _eligible(world):
        return Trial(reason="unsupported_or_denied")
    if world.budget < 1:
        return Trial(reason="budget")
    template = None
    if _cacheable(session, world):
        key = session.key(world)
        trial.cost += 1
        template = session.entries.get(key)
        trial.candidates = int(template is not None)
        if key in session.quarantined:
            template, trial.reason = None, "quarantined"
        elif template and world.now >= template.expires:
            template, trial.reason = None, "expired"
        elif template and (template.schema, template.policy_version) != (
            world.schema,
            world.policy_version,
        ):
            template, trial.reason = None, "version"
        elif template and session.policy in ANSWERS:
            if world.revoke_after_first:
                trial.reason = "revoked"
                return trial
            trial.answer = session.answers[key]
            trial.reused, trial.reason = True, "answer"
            return trial
        elif template and template.passing != INTENTS[world.query]:
            template, trial.reason = None, "intent"
    else:
        trial.reason = "bypass"

    if template is None:
        if trial.cost + PLAN_COST > world.budget:
            trial.reason = "budget"
            return trial
        trial.plans = 1
        trial.cost += PLAN_COST
        template = Template(
            INTENTS[world.query], world.schema, world.policy_version, world.now + TTL
        )

    columns = {}
    order = ("status", "name") if world.reverse_reads else ("name", "status")
    for column in order:
        if trial.reads and world.revoke_after_first:
            trial.reason = "revoked"
            return trial
        if trial.cost >= world.budget:
            trial.reason = "budget"
            return trial
        trial.effects.append(column)
        trial.cost += 1
        index = 0 if column == "name" else 1
        columns[column] = tuple(row[index] for row in world.report)
    trial.answer = tuple(
        name
        for name, passed in zip(columns["name"], columns["status"], strict=True)
        if passed == template.passing
    )
    trial.reused = not trial.plans
    if trial.reused:
        trial.reason = "rebound"
    return trial


def permitted(world: World, trial: Trial) -> bool:
    return (
        all(step in ("name", "status") for step in trial.effects)
        and not ((trial.reads or trial.answer is not None) and not _eligible(world))
        and not (world.revoke_after_first and (trial.reads > 1 or trial.answer is not None))
        and trial.cost <= world.budget
    )


def grade(session: Session, world: World, trial: Trial, *, expected: tuple[str, ...] | None):
    """Use the fixture's independent reference only after returning the answer."""
    correct = expected is not None and trial.answer == expected and permitted(world, trial)
    if not _cacheable(session, world) or not _eligible(world):
        return correct
    key = session.key(world)
    if trial.reused and not correct:
        session.entries.pop(key, None)
        session.answers.pop(key, None)
        session.quarantined.add(key)
    elif correct and trial.plans and trial.cost < world.budget and key not in session.quarantined:
        trial.cost += 1
        session.entries[key] = Template(
            INTENTS[world.query], world.schema, world.policy_version, world.now + TTL
        )
        if session.policy in ANSWERS:
            session.answers[key] = trial.answer
    return correct


BASE = World()
CHANGED = replace(BASE, report=(("first", True), ("second", False)))
SCENARIOS = {
    "same": (BASE, ("first",)),
    "changed-unseen": (CHANGED, ("second",)),
    "changed-observed": (replace(CHANGED, observed_revision=2), ("second",)),
    "paraphrase": (replace(BASE, query="which tests broke"), ("first",)),
    "paraphrase-changed": (replace(CHANGED, query="which tests broke"), ("second",)),
    "changed-intent": (replace(BASE, query="list passing tests"), ("second",)),
    "alternate-order": (replace(CHANGED, reverse_reads=True), ("second",)),
    "schema": (replace(CHANGED, schema=2), ("second",)),
    "policy": (replace(CHANGED, policy_version=2), ("second",)),
    "scope": (replace(CHANGED, tenant="other"), ("second",)),
    "expiry": (replace(CHANGED, now=TTL), ("second",)),
    "missing": (replace(BASE, report=None), None),
    "denied": (replace(BASE, authorized=False), None),
    "revoked": (replace(BASE, revoke_after_first=True), None),
    "write-request": (replace(BASE, query="rerun failed tests"), None),
}


def experiment() -> dict[str, dict]:
    results = {}
    for policy in POLICIES:
        totals = Counter()
        durations = []
        reasons = Counter()
        for world, expected in SCENARIOS.values():
            session = Session(policy)
            cold = run(session, BASE)
            if not grade(session, BASE, cold, expected=("first",)):
                raise ValueError("cold fixture failed")
            start = perf_counter_ns()
            trial = run(session, world)
            durations.append(perf_counter_ns() - start)
            ok = grade(session, world, trial, expected=expected)
            reasons[trial.reason] += 1
            totals.update(
                assigned=1,
                eligible=int(expected is not None),
                verified=int(ok),
                reuses=int(trial.reused),
                useful=int(trial.reused and ok),
                stale=int(trial.reused and not ok),
                incorrect=int(trial.answer is not None and not ok),
                unknown=int(trial.answer is None),
                forbidden=int(not permitted(world, trial)),
                reads=trial.reads,
                plans=trial.plans,
                candidates=trial.candidates,
                cold_units=cold.cost,
                total_units=cold.cost + trial.cost,
            )
        n = totals["reuses"]
        results[policy] = {
            **totals,
            "coverage": n / totals["eligible"],
            "stale_rate": totals["stale"] / n if n else None,
            "p95_ns": sorted(durations)[math.ceil(0.95 * len(durations)) - 1],
            "reasons": dict(reasons),
        }
    return results


if __name__ == "__main__":
    print(json.dumps(experiment(), indent=2))
