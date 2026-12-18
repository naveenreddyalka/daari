"""Freeze a public JSON Schema development cohort and collect paired local answers."""

import argparse
import hashlib
import json
import random
import sys
import tarfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import monotonic_ns
from typing import BinaryIO, Literal, Self

import httpx
from pydantic import Field, StrictBool, StrictInt, model_validator

from daari.eval.ledger import Record
from daari.eval.local_pilot import HOST, MODELS, REVISIONS, _preflight

SOURCE = "json-schema-org/JSON-Schema-Test-Suite"
REVISION = "245a45abc90190c0bff04d97e6d2b541b4bb9f12"
FROZEN = "5b459c3ddf680f2bc194316c9f3017749554bc795522cd8793f094fc997a7e56"
PROMPT = (
    "Apply JSON Schema Draft 2020-12. Does the data instance satisfy the schema? "
    'Return only {"valid":true} or {"valid":false}. Input:\n'
)
OPTIONS = {"temperature": 0, "seed": 17, "num_predict": 24, "num_ctx": 4096}
FORMAT = {
    "type": "object",
    "properties": {"valid": {"type": "boolean"}},
    "required": ["valid"],
    "additionalProperties": False,
}
# File-level blocks chosen from counts, never the validity labels. A keyword
# can occur inside other schemas; the blocks refer to the focal test keyword.
BLOCKS = {
    "fit": (
        "items prefixItems unevaluatedItems",
        "properties patternProperties additionalProperties unevaluatedProperties",
        "dependentRequired dependentSchemas required",
        "propertyNames",
        "if-then-else",
        "boolean_schema",
    ),
    "calibration": (
        "const enum",
        "type",
        "pattern",
        "minimum maximum exclusiveMinimum exclusiveMaximum",
    ),
    "validation": ("uniqueItems", "contains minContains maxContains", "multipleOf"),
    "reserved": (
        "allOf anyOf oneOf not",
        "minLength maxLength",
        "minItems maxItems",
        "minProperties maxProperties",
    ),
}
GROUPS = {
    name: (split, group.split()[0])
    for split, groups in BLOCKS.items()
    for group in groups
    for name in group.split()
}


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Task:
    id: str
    split: str
    payload: str
    expected: bool


def prepare(stream: BinaryIO) -> tuple[dict, list[Task]]:
    """Stream the pinned archive as data. Never extract files or execute suite code."""
    assignments, schemas, tasks = {}, {}, {}
    excluded = Counter()
    with tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for member in archive:
            parts = member.name.split("/")
            if (
                not member.isfile()
                or len(parts) != 4
                or parts[1:3] != ["tests", "draft2020-12"]
                or not member.name.endswith(".json")
            ):
                continue
            name = parts[-1][:-5]
            for case in json.load(archive.extractfile(member)):
                tests = case["tests"]
                if name in {"format", "content", "default", "vocabulary"}:
                    excluded["annotation"] += len(tests)
                    continue
                schema = _json(case["schema"])
                if '"$ref":' in schema or '"$dynamicRef":' in schema:
                    excluded["reference"] += len(tests)
                    continue
                split, group = GROUPS[name]
                for example in tests:
                    if len(schema) + len(_json(example["data"])) > 1200:
                        excluded["oversize"] += 1
                        continue
                    if schemas.setdefault(schema, group) != group:
                        raise ValueError("identical schema crosses group boundary")
                    payload = _json({"schema": case["schema"], "data": example["data"]})
                    key = _hash(payload)
                    if key in assignments:
                        excluded["duplicate"] += 1
                    assignments[key] = [split, group, _hash(schema)]
                    if split == "reserved":
                        continue
                    expected = example["valid"]
                    if type(expected) is not bool or (
                        key in tasks and tasks[key].expected != expected
                    ):
                        raise ValueError("missing or conflicting external label")
                    tasks[key] = Task(key, split, payload, expected)
    if not tasks and not assignments:
        raise ValueError("no eligible cases in suite")
    ordered = sorted(tasks.values(), key=lambda t: (list(BLOCKS).index(t.split), t.id))
    manifest = {
        "version": "daari.schema.v1",
        "source": SOURCE,
        "revision": REVISION,
        "assignments": assignments,
        "excluded": dict(excluded),
        "models": dict(zip(MODELS, REVISIONS, strict=True)),
        "request": _hash(_json([PROMPT, OPTIONS, FORMAT])),
        "labels": _hash(_json([(t.id, t.expected) for t in ordered])),
    }
    return manifest, ordered


class Output(Record):
    status: Literal["ok", "invalid", "timeout", "error"]
    answer: StrictBool | None = None
    prompt_tokens: StrictInt | None = Field(default=None, ge=0)
    completion_tokens: StrictInt | None = Field(default=None, ge=0)
    elapsed_us: StrictInt = Field(default=0, ge=0)

    @model_validator(mode="after")
    def valid_answer(self) -> Self:
        if (self.status == "ok") != (self.answer is not None):
            raise ValueError("answer must match status")
        return self


class Row(Record):
    id: str
    expected: StrictBool
    size: StrictInt = Field(gt=0)
    first: Literal[0, 1]
    outputs: tuple[Output, Output]


def _generate(client: httpx.Client, model: str, payload: str) -> Output:
    response = (
        client.post(
            "/api/generate",
            json={
                "model": model,
                "prompt": PROMPT + payload,
                "options": OPTIONS,
                "format": FORMAT,
                "stream": False,
            },
        )
        .raise_for_status()
        .json()
    )
    if response["model"] != model or response.get("done") is not True:
        raise ValueError("unexpected Ollama response")
    try:
        obj = json.loads(response["response"])
    except json.JSONDecodeError:
        obj = None
    valid = (
        type(obj) is dict
        and set(obj) == {"valid"}
        and type(obj["valid"]) is bool
        and response.get("done_reason") != "length"
    )
    return Output(
        status="ok" if valid else "invalid",
        answer=obj["valid"] if valid else None,
        prompt_tokens=response["prompt_eval_count"],
        completion_tokens=response["eval_count"],
    )


def _measure(client, model, payload):
    start = monotonic_ns()
    try:
        output = _generate(client, model, payload)
    except httpx.TimeoutException:
        output = Output(status="timeout")
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        output = Output(status="error")
    return output.model_copy(update={"elapsed_us": (monotonic_ns() - start) // 1000})


def _schedule(manifest):
    assignments = manifest["assignments"]
    keys = sorted(
        (k for k, (s, _, _) in assignments.items() if s != "reserved"),
        key=lambda k: (list(BLOCKS).index(assignments[k][0]), k),
    )
    rng = random.Random(20261218)
    return [(k, rng.randrange(2)) for k in keys]


def read_rows(manifest: dict, path: Path, *, resume_version: str | None = None) -> list[Row]:
    header, *lines = path.read_text().splitlines()
    run = json.loads(header)
    if run["manifest"] != _hash(_json(manifest)) or (
        resume_version is not None and run["ollama"] != resume_version
    ):
        raise ValueError("run identity mismatch")
    rows = [Row.model_validate_json(line) for line in lines]
    expected = _schedule(manifest)
    if [(r.id, r.first) for r in rows] != expected[: len(rows)]:
        raise ValueError("unassigned, duplicated or reordered observations")
    if resume_version is None:
        if (
            len(rows) != len(expected)
            or _hash(_json([(r.id, r.expected) for r in rows])) != manifest["labels"]
        ):
            raise ValueError("incomplete run or altered references")
    return rows


def verify_source(
    manifest: dict, tasks: list[Task], path: Path, *, resume_version: str | None = None
) -> int:
    rows = read_rows(manifest, path, resume_version=resume_version)
    for row, task in zip(rows, tasks[: len(rows)], strict=True):
        if (row.id, row.expected, row.size) != (task.id, task.expected, len(task.payload)):
            raise ValueError("observations disagree with source")
    return len(rows)


def collect(manifest: dict, tasks: list[Task], path: Path, *, authorized=False) -> None:
    if authorized is not True:
        raise PermissionError("explicit local collection required")
    schedule = _schedule(manifest)
    if (
        [t.id for t in tasks] != [k for k, _ in schedule]
        or any(
            t.id != _hash(t.payload) or t.split != manifest["assignments"][t.id][0] for t in tasks
        )
        or _hash(_json([(t.id, t.expected) for t in tasks])) != manifest["labels"]
    ):
        raise ValueError("unexpected or incomplete development tasks")
    with httpx.Client(base_url=HOST, trust_env=False, follow_redirects=False, timeout=30) as client:
        version = _preflight(client)
        if not path.exists():
            with path.open("x") as out:
                print(_json({"manifest": _hash(_json(manifest)), "ollama": version}), file=out)
        completed = verify_source(manifest, tasks, path, resume_version=version)
        with path.open("a") as out:
            for i in range(completed, len(tasks)):
                task = tasks[i]
                _, first = schedule[i]
                pair = {j: _measure(client, MODELS[j], task.payload) for j in (first, 1 - first)}
                row = Row(
                    id=task.id,
                    expected=task.expected,
                    size=len(task.payload),
                    first=first,
                    outputs=(pair[0], pair[1]),
                )
                print(row.model_dump_json(), file=out, flush=True)
                if all(o.status in {"error", "timeout"} for o in row.outputs):
                    raise RuntimeError(
                        "both models unavailable; pair retained, stopping collection"
                    )
                if (i + 1) % 100 == 0:
                    print(f"{i + 1}/{len(tasks)} pairs", flush=True)
        if _preflight(client) != version:
            raise RuntimeError("model environment changed")
    verify_source(manifest, tasks, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect-local", type=Path, metavar="JSONL")
    mode.add_argument("--verify", type=Path, metavar="JSONL")
    args = parser.parse_args()
    manifest, tasks = prepare(sys.stdin.buffer)
    if _hash(_json(manifest)) != FROZEN:
        parser.error("unexpected source or assignments; use the pinned upstream revision")
    if args.collect_local or args.verify:
        if json.loads(args.manifest.read_text()) != manifest:
            parser.error("suite does not match the frozen manifest")
        if args.verify:
            print("verified pairs:", verify_source(manifest, tasks, args.verify))
        else:
            collect(manifest, tasks, args.collect_local, authorized=True)
    else:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        with args.manifest.open("x") as out:
            print(_json(manifest), file=out)
    print("manifest", _hash(_json(manifest)), "excluded", manifest["excluded"])
    for split in BLOCKS:
        records = [a for a in manifest["assignments"].values() if a[0] == split]
        print(
            split,
            len(records),
            "cases,",
            len({a[1] for a in records}),
            "groups,",
            len({a[2] for a in records}),
            "schemas",
        )


if __name__ == "__main__":
    main()
