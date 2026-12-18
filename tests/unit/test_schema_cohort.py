import io
import json
import tarfile
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from daari.eval import schema_cohort as sc
from daari.eval import schema_study as study

ROOT = Path(__file__).resolve().parents[2] / "evals" / "schema"


def suite(*entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, schema, cases in entries:
            data = json.dumps(
                [
                    {
                        "schema": schema,
                        "tests": [
                            {"description": "DO NOT SEND", "data": item, "valid": valid}
                            for item, valid in cases
                        ],
                    }
                ]
            ).encode()
            member = tarfile.TarInfo(f"root/tests/draft2020-12/{name}.json")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    stream.seek(0)
    return stream


def sample():
    return sc.prepare(
        suite(
            ("items", {"items": False}, [([], True), ([1], False), ([], True)]),
            ("const", {"const": 1}, [(1, True)]),
            ("multipleOf", {"multipleOf": 2}, [(1, False)]),
            ("minLength", {"minLength": 1}, [("HOLDOUT", True)]),
            ("properties", {"$ref": "elsewhere"}, [(1, False)]),
            ("format", {"format": "email"}, [("ignore", True)]),
        )
    )


def test_prepare_keeps_group_siblings_and_excludes_reserved_content():
    manifest, tasks = sample()
    assert Counter(t.split for t in tasks) == {"fit": 2, "calibration": 1, "validation": 1}
    assert len(manifest["assignments"]) == 5
    assert len({t.id for t in tasks}) == 4
    assert manifest["excluded"] == {"duplicate": 1, "reference": 1, "annotation": 1}
    assert "HOLDOUT" not in repr((manifest, tasks))
    assert "DO NOT SEND" not in repr((manifest, tasks))
    assert all("valid" not in t.payload for t in tasks)
    assert sc.prepare(suite(("minLength", {}, [(0, None)])))[1] == []


def test_inconsistent_labels_and_cross_group_schemas_fail_closed():
    with pytest.raises(ValueError, match="conflicting"):
        sc.prepare(suite(("items", {}, [(1, True), (1, False)])))
    with pytest.raises(ValueError, match="schema"):
        sc.prepare(suite(("items", {}, [(1, True)]), ("const", {}, [(2, False)])))


def test_manifest_and_permission_checked_before_dispatch(tmp_path, monkeypatch):
    manifest, tasks = sample()
    monkeypatch.setattr(sc, "_preflight", lambda _: pytest.fail("called Ollama"))
    with pytest.raises(PermissionError):
        sc.collect(manifest, tasks, tmp_path / "run")
    with pytest.raises(ValueError):
        sc.collect(manifest, tasks[:-1], tmp_path / "run", authorized=True)


def test_paired_capture_and_resume_do_not_reissue_calls(tmp_path, monkeypatch):
    manifest, tasks = sample()
    output = tmp_path / "run"
    calls = []

    def generate(client, model, payload):
        calls.append((model, payload))
        if len(calls) == 1:
            raise httpx.ReadTimeout("no answer")
        return sc.Output(status="ok", answer=True, prompt_tokens=12, completion_tokens=2)

    monkeypatch.setattr(sc, "_preflight", lambda _: "0.34.4")
    monkeypatch.setattr(sc, "_generate", generate)
    for _ in range(2):
        sc.collect(manifest, tasks, output, authorized=True)
    assert len(calls) == 8
    assert len(set(calls)) == len(calls)
    assert not any("HOLDOUT" in payload for _, payload in calls)
    rows = sc.read_rows(manifest, output)
    assert len(rows) == 4
    assert sum(obs.status == "timeout" for r in rows for obs in r.outputs) == 1
    assert "DO NOT SEND" not in output.read_text()
    sc.verify_source(manifest, tasks, output)
    original = output.read_text()
    bad = original.splitlines()
    bad[-1] = json.dumps({**json.loads(bad[-1]), "size": 9999})
    output.write_text("\n".join(bad) + "\n")
    with pytest.raises(ValueError, match="source"):
        sc.verify_source(manifest, tasks, output)
    output.write_text(original)
    with output.open("a") as f:
        f.write(output.read_text().splitlines()[0] + "\n")
    with pytest.raises(ValueError):
        sc.read_rows(manifest, output)


def test_prompt_uses_only_schema_and_instance_and_handles_invalid_response():
    def respond(request):
        params = json.loads(request.content)
        assert request.url == f"{sc.HOST}/api/generate"
        assert params["prompt"] == sc.PROMPT + '{"data":1,"schema":false}'
        assert params["options"] == sc.OPTIONS
        return httpx.Response(
            200,
            json={
                "model": sc.MODELS[0],
                "done": True,
                "response": '{"valid":"false"}',
                "prompt_eval_count": 51,
                "eval_count": 7,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), base_url=sc.HOST) as client:
        result = sc._generate(client, sc.MODELS[0], '{"data":1,"schema":false}')
        assert result.status == "invalid" and result.answer is None


def test_frozen_archive_has_disjoint_assignments_and_no_test_observations():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    rows = sc.read_rows(manifest, ROOT / "paired.jsonl")
    assert sc._hash(sc._json(manifest)) == sc.FROZEN
    assert len(rows) == 755
    assert sum(o.status == "ok" for r in rows for o in r.outputs) == 1510
    groups, schemas = {}, {}
    for split, group, schema in manifest["assignments"].values():
        assert groups.setdefault(group, split) == split
        assert schemas.setdefault(schema, split) == split
    assert len(groups) == 17 and len(schemas) == 267
    assert all(manifest["assignments"][row.id][0] != "reserved" for row in rows)
    assert Counter(s for s, _, _ in manifest["assignments"].values()) == {
        "fit": 389,
        "calibration": 225,
        "validation": 141,
        "reserved": 161,
    }


def test_archived_validation_is_reproducible_without_services(monkeypatch):
    monkeypatch.setattr(sc.httpx, "Client", lambda **kw: pytest.fail("unexpected inference"))
    manifest = json.loads((ROOT / "manifest.json").read_text())
    path = ROOT / "paired.jsonl"
    assert sha256(path.read_bytes()).hexdigest() == (
        "8b66903ab0d9cce37b58ea19ddb6f9df530054f4e423fa75ca3cb5a438126c66"
    )
    report = study.analyze(manifest, sc.read_rows(manifest, path))
    assert report["outcomes"]["validation"] == {
        "assigned": 141,
        "a_only": 22,
        "b_only": 49,
        "both_pass": 34,
        "both_fail": 36,
        "missing": 0,
    }
    assert report["validation"]["small"]["correct"] == 56
    large = report["validation"]["large"]
    assert large["correct"] == 83
    assert large == report["validation"]["size"] == report["validation"]["family"]
    assert report["posthoc_constants"] == {"always_valid": 86, "always_invalid": 55}
    for scores in report["calibration_on_validation"]:
        assert scores["scored"] == 141
        assert scores["brier"] > scores["fit_constant_brier"]


def test_group_crossing_and_incomplete_fit_fail_closed():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    rows = sc.read_rows(manifest, ROOT / "paired.jsonl")
    failed = sc.Output(status="timeout")
    unavailable = [
        r.model_copy(update={"outputs": (failed, failed)})
        if manifest["assignments"][r.id][0] == "fit"
        else r
        for r in rows
    ]
    with pytest.raises(ValueError, match="insufficient"):
        study.train(manifest, unavailable)
    manifest["assignments"][rows[0].id][0] = "validation"
    with pytest.raises(ValueError, match="changed split"):
        study.train(manifest, rows)


def test_validation_can_never_influence_fit_or_calibration():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    rows = sc.read_rows(manifest, ROOT / "paired.jsonl")
    trained = study.train(manifest, rows)
    altered = [
        r.model_copy(update={"expected": not r.expected, "size": 17})
        if manifest["assignments"][r.id][0] == "validation"
        else r
        for r in rows
    ]
    assert study.train(manifest, altered) == trained
    assert trained["support"] == 389
    assert len(trained["size_rules"]) == 3
    assert len(trained["calibration"]) == 2
    assert study.bucket(64) == 0 and study.bucket(65) == study.bucket(160) == 1
    assert study.bucket(161) == 2
    with pytest.raises(ValueError):
        study.train(manifest, rows + rows[:1])
    reserved = next(k for k, (s, _, _) in manifest["assignments"].items() if s == "reserved")
    with pytest.raises(ValueError):
        study.train(manifest, rows + [rows[0].model_copy(update={"id": reserved})])


def test_resume_rejects_corrupt_prefix_before_call(tmp_path, monkeypatch):
    manifest, tasks = sample()
    path = tmp_path / "partial"
    monkeypatch.setattr(sc, "_preflight", lambda _: "test")
    monkeypatch.setattr(sc, "_generate", lambda *a: sc.Output(status="ok", answer=True))
    sc.collect(manifest, tasks, path, authorized=True)
    header, first, *_ = path.read_text().splitlines()
    wrong = json.loads(first)
    wrong["expected"] = not wrong["expected"]
    path.write_text(header + "\n" + json.dumps(wrong) + "\n")
    monkeypatch.setattr(sc, "_generate", lambda *a: pytest.fail("corrupt resume made a call"))
    with pytest.raises(ValueError):
        sc.collect(manifest, tasks, path, authorized=True)
    changed = deepcopy(manifest)
    changed["assignments"][tasks[0].id][0] = "reserved"
    with pytest.raises(ValueError):
        sc.read_rows(changed, path)


def test_missing_pair_and_invalid_are_not_equivalent():
    assert study.correct(sc.Output(status="timeout"), False) is None
    assert study.correct(sc.Output(status="invalid"), False) is False
    assert study.correct(sc.Output(status="ok", answer=False), False) is True
