"""Opt-in local paired development run and network-free analysis of redacted rows."""

import argparse
import hashlib
import json
import math
import random
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic_ns
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import Field, StrictBool, StrictInt

from daari.eval.code_checks import Binding, Check, Evidence, Plan, Verdict, classify
from daari.eval.decision import Action, Limits, decide, select_first
from daari.eval.isolated import ENV_DIGEST, IMAGE, IsolationError, evaluate
from daari.eval.ledger import Attempt, Episode, Grade, Ledger, Record, reconcile
from daari.eval.pilot_tasks import TASKS, Task
from daari.router.confidence import score_l3_confidence

HOST = "http://127.0.0.1:11434"
MODELS = ("llama3.2:3b", "llama3.1:8b")
REVISIONS = (
    "a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72",
    "46e0c10c039e019119339687c3c1757cc81b9da49709a3b3924863ba87ca666e",
)
SEEDS = (17, 29, 43)
OPTIONS = {"temperature": 0.3, "num_predict": 128, "num_ctx": 2048}
PROMPT = """Return only JSON with one string field "expression": a single Python expression
that transforms xs (a list of integers) into a list of integers. Handle empty lists.
Use xs, integers, list comprehensions, slices, arithmetic, comparisons, or these functions:
list, tuple, sorted, reversed, set, abs, min, max, sum, len, range, dict.fromkeys,
xs.count, xs.index. No imports, lambda, statements, markdown, or explanations.
Task: {description}"""
ARMS = ("small", "large", "binary", "checks_only", "checked", "adaptive")
# The first development run predates per-grade bindings. Only this exact
# canonical document is admissible under that schema.
FIRST_RUN = "c9b31684304913f4bc8cab09e589270a06ef4de9260e5cf5318120baf4feb27c"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _manifest() -> dict:
    return {
        "schema": "daari.paired.v2",
        "split": "development",
        "models": dict(zip(MODELS, REVISIONS, strict=True)),
        "image": IMAGE,
        "environment": ENV_DIGEST,
        "tasks": _digest([asdict(t) for t in TASKS]),
        "prompt": _digest(PROMPT),
        "seeds": list(SEEDS),
        "options": OPTIONS,
        "family": "integer-lists-v1",
    }


@dataclass(frozen=True)
class Generation:
    expression: str
    prompt_tokens: int
    completion_tokens: int


def _preflight(client: httpx.Client) -> str:
    tags = client.get("/api/tags").raise_for_status().json()["models"]
    installed = {m["name"]: m["digest"] for m in tags}
    if tuple(installed.get(m) for m in MODELS) != REVISIONS:
        raise RuntimeError("installed local models do not match the pilot revisions")
    return client.get("/api/version").raise_for_status().json()["version"]


def _generate(client: httpx.Client, model: str, prompt: str, seed: int) -> Generation:
    data = (
        client.post(
            "/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {**OPTIONS, "seed": seed},
            },
        )
        .raise_for_status()
        .json()
    )
    if not data.get("done") or data.get("model") != model:
        raise ValueError("incomplete or unexpected generation")
    try:
        obj = json.loads(data["response"])
    except json.JSONDecodeError:
        obj = None
    expr = obj.get("expression") if isinstance(obj, dict) else None
    # Malformed model output is an attempted answer, not a missing comparison.
    return Generation(
        expr.strip() if isinstance(expr, str) else "", data["prompt_eval_count"], data["eval_count"]
    )


def _us(start: int) -> int:
    return (monotonic_ns() - start) // 1000


class Observation(Record):
    status: Literal["candidate", "error", "timeout"]
    binary: StrictBool
    verdict: Verdict | Literal["invalid", "not_run"]
    generation_us: StrictInt = Field(ge=0)
    check_us: StrictInt = Field(ge=0)
    prompt_tokens: StrictInt | None = Field(ge=0)
    completion_tokens: StrictInt | None = Field(ge=0)
    binding: Binding | None


class Audit(Record):
    result: Literal["pass", "fail", "unknown"]
    elapsed_us: StrictInt = Field(ge=0)
    key: str | None = None


class Row(Record):
    task: str
    seed: StrictInt
    order: tuple[StrictInt, StrictInt]
    observations: tuple[Observation, Observation]
    choices: dict[str, StrictInt | None]
    audit: tuple[Audit, Audit]


def _public(task: Task, expr: str):
    cases = (task.target[0], task.preserve)
    expected = (task.target[1], task.preserve)
    runs = [evaluate(expr, cases, authorized=True) for _ in range(2)]
    return tuple(tuple("pass" if r[i] == expected[i] else "fail" for r in runs) for i in range(2))


def _observe(client, task, base, index, seed):
    start = monotonic_ns()
    try:
        gen = _generate(client, MODELS[index], PROMPT.format(description=task.description), seed)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        status = "timeout" if isinstance(exc, httpx.TimeoutException) else "error"
        return Observation(
            status=status,
            binary=False,
            verdict="not_run",
            generation_us=_us(start),
            check_us=0,
            prompt_tokens=None,
            completion_tokens=None,
            binding=None,
        ), None
    generation_us = _us(start)
    start = monotonic_ns()
    binding = Binding(
        base=_digest("xs"),
        candidate=_digest(gen.expression),
        suite=_digest((task.target, task.preserve)),
        environment=ENV_DIGEST,
    )
    plan = Plan(binding=binding, targets=("target",), preserve=("stable",))
    try:
        results = _public(task, gen.expression)
        checks = tuple(
            Check(name=n, base=base[i], candidate=results[i])
            for i, n in enumerate(("target", "stable"))
        )
        verdict = classify(
            plan, Evidence(binding=binding, checks=checks), authorized=True, isolated=True
        )
    except IsolationError as exc:
        if exc.reason == "denied":
            raise
        verdict = exc.reason
    return Observation(
        status="candidate",
        binary=score_l3_confidence(gen.expression) >= 0.7,
        verdict=verdict,
        generation_us=generation_us,
        check_us=_us(start),
        prompt_tokens=gen.prompt_tokens,
        completion_tokens=gen.completion_tokens,
        binding=binding,
    ), gen.expression


def _audit_key(task, seed, index, candidate):
    return _digest((task.id, seed, REVISIONS[index], candidate, task.audit, ENV_DIGEST))


def _audit(task: Task, expr: str | None, seed: int, index: int) -> Audit:
    key = _audit_key(task, seed, index, None if expr is None else _digest(expr))
    if expr is None:
        return Audit(result="unknown", elapsed_us=0, key=key)
    start = monotonic_ns()
    inputs, expected = zip(*task.audit, strict=True)
    try:
        actual = evaluate(expr, inputs, authorized=True)
        result = "pass" if actual == expected else "fail"
    except IsolationError as exc:
        if exc.reason == "denied":
            raise
        result = "fail" if exc.reason == "invalid" else "unknown"
    return Audit(result=result, elapsed_us=_us(start), key=key)


def _choices(observations) -> tuple[dict[str, int | None], str]:
    """Static replay, never passed audit labels. No fitted artifact in this pilot."""
    actions = tuple(Action(m, upper_cost=0, requires_check=True) for m in REVISIONS)
    limits = Limits(cost=0, seconds=180)
    first = select_first("integer-lists-v1", *actions, limits=limits)
    if first.reason != "unsupported" or first.action != actions[0].id:
        raise ValueError("this pilot requires the unsupported-pair fallback")
    choices = {}
    for arm in ARMS:
        selected = None
        for i in _path(arm, observations):
            obs = observations[i]
            if arm == "adaptive":
                # A public check is partial evidence. Unsupported models retain
                # the same acceptance gate and remaining ladder as the comparator.
                remaining = Limits(cost=0, seconds=180, tried=actions[:i])
                if decide([], actions, limits=remaining).action != actions[i].id:
                    break
            if obs.status != "candidate":
                continue
            if arm in ("small", "large") or (
                (arm == "binary" or obs.verdict == "pass") and (arm == "checks_only" or obs.binary)
            ):
                selected = i
                break
        choices[arm] = selected
    return choices, first.reason


def _path(arm, observations):
    if arm in ("large", "large_with_checks"):
        return (1,)
    if arm == "small" or observations[0].status == "timeout":
        return (0,)
    if arm != "binary" and observations[0].verdict == "timeout":
        return (0,)
    return (0, 1)


def collect(*, authorized=False) -> dict:
    if authorized is not True:
        raise PermissionError("local model and isolated check authorization required")
    frozen = []
    start = monotonic_ns()
    bases = {t.id: _public(t, "xs") for t in TASKS}
    if any(b != (("fail", "fail"), ("pass", "pass")) for b in bases.values()):
        raise RuntimeError("unstable or invalid baseline")
    setup_us = _us(start)
    with httpx.Client(base_url=HOST, trust_env=False, follow_redirects=False, timeout=60) as client:
        version = _preflight(client)
        for seed in SEEDS:
            rng = random.Random(seed)
            for task in TASKS:
                order = rng.sample([0, 1], 2)
                by_model = {i: _observe(client, task, bases[task.id], i, seed) for i in order}
                obs, expressions = zip(by_model[0], by_model[1], strict=True)
                choices, _ = _choices(obs)
                frozen.append((task, seed, order, obs, expressions, choices))
        if _preflight(client) != version:
            raise RuntimeError("Ollama changed during run")

    rows = []
    for task, seed, order, obs, expressions, choices in frozen:
        grades = tuple(_audit(task, expr, seed, i) for i, expr in enumerate(expressions))
        row = Row(
            task=task.id, seed=seed, order=order, observations=obs, choices=choices, audit=grades
        )
        rows.append(row.model_dump(mode="json"))
    return {"manifest": _manifest(), "ollama": version, "setup_us": setup_us, "rows": rows}


def _selected(row: Row, arm: str) -> int | None:
    # Added after collection: keep this descriptive control out of frozen choices.
    if arm == "large_with_checks":
        return 1 if row.observations[1].verdict == "pass" else None
    return row.choices[arm]


def _episode(row: Row, arm: str) -> Episode:
    selected = _selected(row, arm)
    attempts = []

    def add(action, result):
        attempts.append(
            Attempt(
                seq=len(attempts) + 1,
                parent=len(attempts) or None,
                action=action,
                result=result,
                micro_usd=None,
                provenance="unknown",
            )
        )

    for i in _path(arm, row.observations):
        obs = row.observations[i]
        add("generate", obs.status)
        if obs.status == "candidate" and arm not in ("small", "large"):
            result = "accept" if selected == i else "reject"
            if arm != "binary" and obs.verdict == "timeout":
                result = "timeout"
            add("check", result)
        if selected == i:
            break
    submitted = selected is not None
    grade = Grade(
        candidate=next(a.seq for a in reversed(attempts) if a.result == "candidate")
        if submitted
        else None,
        grader="lists-audit-v1",
        visibility="evaluation_only",
        result=row.audit[selected].result if submitted else "unknown",
    )
    return Episode(
        id=uuid4(),
        task=f"{row.task}:{row.seed}",
        attempts=tuple(attempts),
        terminal="submitted" if submitted else attempts[-1].result,
        grade=grade,
    )


def _arm(rows, arm, assigned):
    episodes = tuple(_episode(r, arm) for r in rows)
    ledger = Ledger(
        schema_version="daari.offline.v1", policy=arm, split="development", episodes=episodes
    )
    stats = reconcile(ledger, assigned)
    durations, tokens, prompt_tokens = [], [], []
    public_checks = check_us = 0
    for row in rows:
        elapsed = 0
        for i in _path(arm, row.observations):
            obs = row.observations[i]
            tokens.append(obs.completion_tokens)
            prompt_tokens.append(obs.prompt_tokens)
            elapsed += obs.generation_us
            if arm not in ("small", "large", "binary"):
                elapsed += obs.check_us
                check_us += obs.check_us
                public_checks += obs.status == "candidate"
            if _selected(row, arm) == i:
                break
        durations.append(elapsed)
    return {
        **stats,
        "calls": len(tokens),
        "public_checks": public_checks,
        "check_us": check_us,
        "submitted": sum(e.terminal == "submitted" for e in episodes),
        "prompt_tokens": None if None in prompt_tokens else sum(prompt_tokens),
        "completion_tokens": None if None in tokens else sum(tokens),
        "replayed_us": sum(durations),
        "p95_us": sorted(durations)[math.ceil(0.95 * len(rows)) - 1],
    }


def summarize(report: dict) -> dict:
    legacy = report["manifest"]["schema"] == "daari.paired.v1"
    manifest = _manifest()
    if legacy:
        if _digest(report) != FIRST_RUN:
            raise ValueError("unrecognized unbound audit archive")
        manifest["schema"] = "daari.paired.v1"
    if report["manifest"] != manifest:
        raise ValueError("pilot manifest mismatch")
    rows = [Row.model_validate(r) for r in report["rows"]]
    expected = []
    for seed in SEEDS:
        rng = random.Random(seed)
        for t in TASKS:
            expected.append((t.id, seed, tuple(rng.sample([0, 1], 2))))
    if [(r.task, r.seed, r.order) for r in rows] != expected:
        raise ValueError("incomplete, reordered or duplicate assignments")
    pairs = Counter()
    unsupported = unavailable = 0
    tasks = {t.id: t for t in TASKS}
    for row in rows:
        choices, reason = _choices(row.observations)
        unsupported += reason == "unsupported"
        if row.choices != choices:
            raise ValueError("invalid pair or frozen decision")
        t = tasks[row.task]
        for i, (obs, grade) in enumerate(zip(row.observations, row.audit, strict=True)):
            candidate = obs.binding.candidate if obs.binding else None
            if not legacy and grade.key != _audit_key(t, row.seed, i, candidate):
                raise ValueError("mismatched audit binding")
            unavailable += obs.verdict == "unavailable"
            if obs.status == "candidate":
                if (
                    obs.binding is None
                    or obs.binding.environment != ENV_DIGEST
                    or obs.binding.base != _digest("xs")
                    or obs.binding.suite != _digest((t.target, t.preserve))
                    or obs.verdict == "not_run"
                ):
                    raise ValueError("unbound observation")
            elif (
                obs.binding is not None
                or obs.binary
                or obs.verdict != "not_run"
                or grade.result != "unknown"
            ):
                raise ValueError("missing candidate cannot receive a grade")
        a, b = (g.result for g in row.audit)
        if "unknown" in (a, b):
            pairs["missing"] += 1
        elif a == b:
            pairs[f"both_{a}"] += 1
        else:
            pairs["a_only" if a == "pass" else "b_only"] += 1
    assigned = tuple(f"{task}:{seed}" for task, seed, _ in expected)
    return {
        "pairs": {k: pairs[k] for k in ("a_only", "b_only", "both_pass", "both_fail", "missing")},
        "unsupported": unsupported,
        "unavailable": unavailable,
        "setup_us": report["setup_us"],
        "audit_us": sum(g.elapsed_us for r in rows for g in r.audit),
        "arms": {arm: _arm(rows, arm, assigned) for arm in ARMS},
        "posthoc_large_with_checks": _arm(rows, "large_with_checks", assigned),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--run-local", type=Path, help="Authorize local Ollama and Docker; new JSON file"
    )
    mode.add_argument(
        "--replay", type=Path, help="Summarize an existing JSON file without execution"
    )
    args = parser.parse_args()
    if args.replay:
        report = json.loads(args.replay.read_text())
    else:
        if args.run_local.exists():
            parser.error("refusing to overwrite a run")
        report = collect(authorized=True)
    summary = summarize(report)
    if args.run_local:
        with args.run_local.open("x") as out:
            json.dump(report, out, sort_keys=True, indent=2)
            out.write("\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
