"""Pure, offline R1–R3 decisions. No executors, graders or gateway state.

Use versioned family and model IDs. Supply current permissions, remaining budgets
and the full attempt history on each decision. Costs and seconds are in the
caller's fixed units; weights include normalization by the original caps.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Literal

MIN_SUPPORT = 200
# Ignore floating-point subtraction noise at the stopping and tie boundaries.
GAIN_DIGITS = 12
Check = Literal["pass", "fail", "structure", "missing", "timeout", "error", "refusal"]
Features = tuple[bool, bool, bool | None, bool]


def exact_match(answer: str, expected: str) -> Check:
    """Trusted public literal-answer contract, not a hidden evaluation label."""
    return "pass" if answer.strip() == expected.strip() else "fail"


def features(
    answer: str, *, format_ok: bool | None = None, logprob: float | None = None
) -> Features:
    text = answer.strip().casefold()
    refusal = text.startswith(("i cannot", "i can't", "as an ai"))
    return len(text) > 10, refusal, format_ok, logprob is None


@dataclass(frozen=True)
class Example:
    task: str
    group: str
    split: Literal["development", "calibration"]
    family: str
    model: str
    signals: Features
    passed: bool


@dataclass(frozen=True)
class Prediction:
    probability: float | None
    support: int
    reason: str


def calibrate(
    examples: Iterable[Example], family: str, model: str, signals: Features | None
) -> Prediction:
    """Fit a frequency classifier; calibrate its score deciles on disjoint groups."""
    groups: dict[str, str] = {}
    tasks: set[str] = set()
    fit: dict[Features, list[bool]] = defaultdict(list)
    held: list[Example] = []
    for row in examples:
        if row.split not in ("development", "calibration") or not row.group:
            raise ValueError("expected grouped development and calibration examples")
        if groups.setdefault(row.group, row.split) != row.split:
            raise ValueError("group crossed split boundary")
        if (row.family, row.model) != (family, model):
            continue
        if not row.task or row.task in tasks or type(row.passed) is not bool:
            raise ValueError("expected one independent grade per task")
        tasks.add(row.task)
        if row.split == "development":
            fit[row.signals].append(row.passed)
        else:
            held.append(row)

    if signals is None:
        return Prediction(None, len(held), "missing_features")
    if len(held) < MIN_SUPPORT or signals not in fit:
        return Prediction(None, len(held), "unsupported")
    bins = {x: min(9, 10 * sum(y) // len(y)) for x, y in fit.items()}
    labels = [row.passed for row in held if bins.get(row.signals) == bins[signals]]
    if not labels:
        return Prediction(None, len(held), "unseen_bin")
    return Prediction(sum(labels) / len(labels), len(held), "calibrated")


@dataclass(frozen=True)
class Candidate:
    """One current public verdict per answer. Only a full contract pass is decisive."""

    id: str
    check: Check
    prediction: Prediction | None = None

    @property
    def probability(self) -> float | None:
        if self.check == "pass":
            return 1.0
        p = self.prediction
        if self.check == "structure" and p and p.support >= MIN_SUPPORT:
            return p.probability
        return None


@dataclass(frozen=True)
class Action:
    """Estimates cover the continuation including checks and any recovery."""

    id: str
    upper_cost: float | None
    kind: Literal["generate", "check"] = "generate"
    cost: float | None = None
    seconds: float = 0
    success: float | None = None
    allowed: bool = True
    local: bool = True
    capable: bool = True
    available: bool = True
    requires_check: bool = False


@dataclass(frozen=True)
class Limits:
    cost: float
    seconds: float
    tried: tuple[Action, ...] = ()
    pinned: str | None = None
    streaming: bool = False
    cost_weight: float = 1
    time_weight: float = 0

    def eligible(self, a: Action) -> bool:
        if self.streaming or not (a.allowed and a.local and a.capable and a.available):
            return False
        if a.kind == "generate" and self.pinned is not None and a.id != self.pinned:
            return False
        used = Counter(t.kind for t in self.tried)
        if a.requires_check and used["check"] >= 2:
            return False
        return (
            a.upper_cost is not None
            and isfinite(a.upper_cost)
            and 0 <= a.upper_cost <= self.cost
            and (a.cost is None or 0 <= a.cost <= a.upper_cost)
            and self.seconds > 0
            and 0 <= a.seconds <= self.seconds
            and not any(t.id == a.id for t in self.tried)
            and used[a.kind] < {"generate": 3, "check": 2}.get(a.kind, 0)
        )

    def penalty(self, a: Action) -> float:
        cost = a.upper_cost if a.cost is None else a.cost
        assert cost is not None  # only eligible actions
        return self.cost_weight * cost + self.time_weight * a.seconds


@dataclass(frozen=True)
class Pair:
    """Same development task and harness, one independent label per revision."""

    task: str
    split: Literal["development"]
    family: str
    a: str
    b: str
    a_pass: bool | None
    b_pass: bool | None


@dataclass(frozen=True)
class Selection:
    action: str | None
    reason: str
    support: int
    missing: int
    a_only: float | None
    b_only: float | None
    both_pass: float | None
    both_fail: float | None

    @property
    def advantage(self) -> float | None:
        if self.a_only is None or self.b_only is None:
            return None
        return self.b_only - self.a_only

    @property
    def poor_support(self) -> bool:
        return self.both_fail is not None and self.both_fail > 0.5


def select_first(
    family: str, a: Action, b: Action, *, limits: Limits, pairs: Iterable[Pair] = ()
) -> Selection:
    """Pre-call family baseline. A is the existing first choice; IDs pin revisions."""
    if a.id == b.id or a.kind != "generate" or b.kind != "generate":
        raise ValueError("expected two distinct models")
    seen: set[str] = set()
    counts: Counter[tuple[bool, bool]] = Counter()
    for row in pairs:
        if row.split != "development":
            raise ValueError("expected development pairs only")
        if row.family != family or {row.a, row.b} != {a.id, b.id}:
            continue
        if not row.task or row.task in seen:
            raise ValueError("expected one pair per task")
        seen.add(row.task)
        x, y = row.a_pass, row.b_pass
        if x is None or y is None:
            continue
        if type(x) is not bool or type(y) is not bool:
            raise ValueError("expected binary grades or missing")
        counts[(x, y) if row.a == a.id else (y, x)] += 1

    eligible = [m.id for m in (a, b) if limits.eligible(m)]
    first = eligible[0] if eligible else None
    n = counts.total()
    missing = len(seen) - n
    if n < MIN_SUPPORT:
        return Selection(first, "unsupported", n, missing, None, None, None, None)
    a_only = counts[True, False] / n
    b_only = counts[False, True] / n
    reason = "eligibility"
    if len(eligible) == 2:
        net = b_only - a_only - (limits.penalty(b) - limits.penalty(a))
        if round(abs(net), GAIN_DIGITS) <= 0.01:
            reason = "near_tie"
        else:
            first, reason = (b.id if net > 0 else a.id), "net_advantage"
    return Selection(
        first, reason, n, missing, a_only, b_only, counts[True, True] / n, counts[False, False] / n
    )


@dataclass(frozen=True)
class Decision:
    action: str | None
    answer: str | None
    reason: str
    net_gain: float | None = None


def decide(
    candidates: Sequence[Candidate],
    actions: Sequence[Action],
    *,
    limits: Limits,
    threshold: float = 0.7,
) -> Decision:
    """Choose one step or stop. Actions are ordered by the fallback ladder."""
    if limits.streaming:
        return Decision(None, None, "streaming")
    if not 0 <= threshold <= 1:
        raise ValueError("threshold must be a probability")
    failed = {c.id for c in candidates if c.check == "fail"}
    best, value = None, 0.0
    for candidate in candidates:
        if candidate.check == "refusal":
            return Decision(None, candidate.id, "refusal")
        if candidate.id in failed:
            continue
        q = candidate.probability
        if q is not None and threshold <= q <= 1 and (best is None or q > value):
            best, value = candidate.id, q

    eligible = [a for a in actions if limits.eligible(a)]
    ranked = [
        (round(a.success - value - limits.penalty(a), GAIN_DIGITS), a)
        for a in eligible
        if a.success is not None and 0 <= a.success <= 1
    ]
    if ranked:
        gain, action = min(
            ranked,
            key=lambda item: (-item[0], item[1].upper_cost, item[1].seconds, item[1].id),
        )
        if gain > 0:
            return Decision(action.id, None, "net_gain", gain)
    elif best is None and eligible:
        return Decision(eligible[0].id, None, "fixed_ladder")
    return Decision(None, best, "qualified" if best is not None else "insufficient_evidence")
