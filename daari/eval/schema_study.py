"""Refit the frozen schema pilot from redacted observations. No inference or network."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from daari.eval.decision import MIN_SUPPORT, Action, Limits, Pair, select_first
from daari.eval.schema_cohort import FROZEN, REVISIONS, Output, Row, _hash, _json, read_rows


def correct(output: Output, expected: bool) -> bool | None:
    if output.status in {"timeout", "error"}:
        return None
    return output.status == "ok" and output.answer == expected


def bucket(size: int) -> int:
    return int(size > 64) + int(size > 160)


def _parts(manifest: dict, rows: list[Row]) -> dict[str, list[Row]]:
    if _hash(_json(manifest)) != FROZEN:
        raise ValueError("changed split manifest")
    parts = {"fit": [], "calibration": [], "validation": []}
    assigned = {k: s for k, (s, _, _) in manifest["assignments"].items() if s in parts}
    if Counter(r.id for r in rows) != Counter(assigned.keys()):
        raise ValueError("incomplete, repeated or reserved observations")
    for row in rows:
        parts[assigned[row.id]].append(row)
    return parts


def _pair(row: Row) -> tuple[bool | None, bool | None]:
    a, b = row.outputs
    return correct(a, row.expected), correct(b, row.expected)


def train(manifest: dict, rows: list[Row]) -> dict:
    parts = _parts(manifest, rows)
    fit = parts["fit"]
    pairs = [Pair(r.id, "development", "schema", *REVISIONS, *_pair(r)) for r in fit]
    a, b = (Action(model, upper_cost=0) for model in REVISIONS)
    choice = select_first("schema", a, b, limits=Limits(0, 60), pairs=pairs)
    if choice.support < MIN_SUPPORT:
        raise ValueError("insufficient complete fit pairs")

    # Exploratory pre-call control only. Bins are fixed before inspecting outcomes.
    rules = []
    for index in range(3):
        deltas = [
            y - x
            for r in fit
            if bucket(r.size) == index
            for x, y in [_pair(r)]
            if x is not None and y is not None
        ]
        rules.append({"support": len(deltas), "select": int(bool(deltas) and mean(deltas) > 0.01)})

    calibration = []
    for i in range(2):
        observed = [
            (r.outputs[i].answer, correct(r.outputs[i], r.expected))
            for r in parts["calibration"]
            if r.outputs[i].status == "ok"
        ]
        if len(observed) < MIN_SUPPORT:
            raise ValueError("insufficient graded calibration cases")
        rates = {}
        for answer in (False, True):
            labels = [passed for value, passed in observed if value == answer]
            rates[str(answer)] = {"support": len(labels), "p": mean(labels) if labels else None}
        calibration.append(rates)

    return {
        "manifest": FROZEN,
        "models": list(REVISIONS),
        "family_choice": REVISIONS.index(choice.action),
        "support": choice.support,
        "advantage": choice.advantage,
        "size_rules": rules,
        "calibration": calibration,
        "prevalence": [mean(v for r in fit if (v := _pair(r)[i]) is not None) for i in range(2)],
    }


def _score(rows, indices):
    selected = [(r.outputs[i], r.expected) for r, i in zip(rows, indices, strict=True)]
    tokens = [o.completion_tokens for o, _ in selected]
    return {
        "assigned": len(rows),
        "correct": sum(correct(o, expected) is True for o, expected in selected),
        "larger_calls": sum(indices),
        "completion_tokens": sum(tokens) if None not in tokens else None,
        "replay_us": sum(o.elapsed_us for o, _ in selected),
    }


def _calibration(rows, model, i):
    losses, constant = [], []
    for r in rows:
        out = r.outputs[i]
        if out.status != "ok":
            continue
        p = model["calibration"][i][str(out.answer)]["p"]
        if p is None:
            continue
        y = correct(out, r.expected)
        losses.append((p - y) ** 2)
        constant.append((model["prevalence"][i] - y) ** 2)
    return {
        "scored": len(losses),
        "brier": mean(losses) if losses else None,
        "fit_constant_brier": mean(constant) if constant else None,
    }


def _counts(rows):
    outcomes = Counter(_pair(r) for r in rows)
    return {
        "assigned": len(rows),
        "a_only": outcomes[True, False],
        "b_only": outcomes[False, True],
        "both_pass": outcomes[True, True],
        "both_fail": outcomes[False, False],
        "missing": sum(n for pair, n in outcomes.items() if None in pair),
    }


def analyze(manifest: dict, rows: list[Row]) -> dict:
    parts = _parts(manifest, rows)
    model = train(manifest, rows)
    validation = parts["validation"]
    by_group = {}
    for r in validation:
        group = manifest["assignments"][r.id][1]
        by_group.setdefault(group, []).append(r)
    arms = {
        "small": [0] * len(validation),
        "large": [1] * len(validation),
        "family": [model["family_choice"]] * len(validation),
        "size": [model["size_rules"][bucket(r.size)]["select"] for r in validation],
    }
    return {
        "model": model,
        "outcomes": {s: _counts(part) for s, part in parts.items()},
        "validation_groups": {g: _counts(group) for g, group in by_group.items()},
        "validation": {name: _score(validation, choices) for name, choices in arms.items()},
        "posthoc_constants": {
            "always_valid": sum(r.expected for r in validation),
            "always_invalid": sum(not r.expected for r in validation),
        },
        "calibration_on_validation": [_calibration(validation, model, i) for i in range(2)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    print(json.dumps(analyze(manifest, read_rows(manifest, args.observations)), indent=2))


if __name__ == "__main__":
    main()
