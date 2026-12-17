"""Offline tests: the Docker CLI is always a mock, never a fallback."""

import json
import re
import subprocess
from unittest.mock import Mock

import pytest

from daari.eval.isolated import ENV_DIGEST, IMAGE, IsolationError, evaluate

CASES = ((3, 1, 3), ())
SOCKET = "unix:///run/user/123/docker.sock"


def reply(data=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout=data)


@pytest.fixture(autouse=True)
def docker(monkeypatch):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    cli = Mock(side_effect=[reply(SOCKET.encode() + b"\n"), reply(b"[[1,3,3],[]]")])
    monkeypatch.setattr(subprocess, "run", cli)
    return cli


def failure(reason, expression="sorted(xs)", cases=CASES, **kwargs):
    with pytest.raises(IsolationError) as exc:
        evaluate(expression, cases, **kwargs)
    assert exc.value.reason == str(exc.value) == reason


def test_explicit_opt_in_only(docker):
    failure("denied")
    failure("denied", authorized=1)
    docker.assert_not_called()


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "xs; xs",
        "xs" * 300,
        "xs # not an expression",
        "[xs.count(1) for xs in xs]",
        "[1_000_000_001]",
        "xs+" * 50 + "xs",
        "__import__('os')",
        "open(xs)",
        "xs.__class__",
        "dict.fromkeys.__globals__",
        "(lambda: xs)()",
        "[x for xs[0] in xs]",
        "[x for x in xs if (y := x)]",
        "[2**99999]",
        "['x']",
        "sorted(xs, **xs)",
    ],
)
def test_outside_grammar_never_dispatched(docker, expression):
    failure("invalid", expression, authorized=True)
    docker.assert_not_called()


@pytest.mark.parametrize("cases", [((True,),), ((10**20,),), ((0,) * 65,), ((),) * 17])
def test_bad_fixture_is_not_model_failure(docker, cases):
    failure("unavailable", cases=cases, authorized=True)
    docker.assert_not_called()


@pytest.mark.parametrize(
    "expression",
    [
        "sorted(xs)",
        "list(dict.fromkeys(xs))",
        "sorted(set(xs), reverse=True)",
        "sorted(set(xs), key=xs.index)",
        "[x for x in xs if xs.count(x) > 1]",
        "list(reversed(xs))",
        "xs[::-1]",
        "[abs(x) for x in xs if x % 2 == 0]",
        "[xs[i] for i in range(len(xs))]",
        "[sum(xs), min(xs), max(xs)]",
    ],
)
def test_only_fixed_harness_receives_model_text_on_stdin(docker, monkeypatch, expression):
    monkeypatch.setenv("API_TOKEN", "private")
    monkeypatch.setenv("DOCKER_CONTEXT", "local")
    assert evaluate(expression, CASES, authorized=True) == ((1, 3, 3), ())
    inspect, run = docker.call_args_list
    assert inspect.args[0][:3] == ["docker", "context", "inspect"]
    argv = run.args[0]
    assert re.fullmatch(r"[0-9a-f]{64}", ENV_DIGEST)
    assert IMAGE == "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
    assert argv[argv.index("--host") + 1] == SOCKET
    assert "--config" in argv  # no proxy credentials inherited from Docker config
    assert argv[-4:-1] == ["python", "-ISB", "-c"]
    assert argv[-5] == IMAGE
    assert {
        "run",
        "--rm",
        "-i",
        "--read-only",
        "--network=none",
        "--pull=never",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--pids-limit=16",
        "--memory=64m",
        "--memory-swap=64m",
        "--cpus=0.5",
        "--platform=linux/arm64",
    } <= set(argv)
    assert not any(arg.startswith(("-v", "--mount", "--privileged", "--env")) for arg in argv)
    assert all(expression not in arg for arg in argv)
    assert json.loads(run.kwargs["input"]) == [expression, [[3, 1, 3], []]]
    assert not run.kwargs.get("shell")
    assert not {"API_TOKEN", "DOCKER_CONTEXT"} & run.kwargs["env"].keys()
    assert run.kwargs["stderr"] == subprocess.DEVNULL
    assert 0 < run.kwargs["timeout"] <= 10


@pytest.mark.parametrize(
    ("probe", "reason"),
    [
        (FileNotFoundError(), "unavailable"),
        (subprocess.TimeoutExpired("docker", 2), "timeout"),
        (reply(SOCKET.encode(), code=1), "unavailable"),
        (reply(b"tcp://localhost:2375"), "unavailable"),
        (reply(b"ssh://remote"), "unavailable"),
        (reply(b"unix://relative"), "unavailable"),
    ],
)
def test_unverified_endpoint_never_runs(docker, probe, reason):
    docker.side_effect = [probe]
    failure(reason, authorized=True)
    assert docker.call_count == 1


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (reply(b"null"), "invalid"),
        (reply(b"null", 125), "unavailable"),
        (reply(code=137), "unavailable"),
        (reply(code=152), "timeout"),
        (reply(b"[[true],[]]"), "unavailable"),
        (reply(b"[[1]]"), "unavailable"),
        (reply(b"unexpected private output"), "unavailable"),
        (reply(b"[[1],[]]" + b" " * 65536), "unavailable"),
        (PermissionError(), "unavailable"),
    ],
)
def test_only_explicit_model_failure_counts_as_invalid(docker, result, reason):
    docker.side_effect = [reply(SOCKET.encode()), result]
    failure(reason, authorized=True)


def test_timeout_only_removes_own_container_even_if_cleanup_fails(docker):
    docker.side_effect = [
        reply(SOCKET.encode()),
        subprocess.TimeoutExpired("docker", 6),
        OSError(),
    ]
    failure("timeout", authorized=True)
    _, run, cleanup = docker.call_args_list
    argv = run.args[0]
    name = argv[argv.index("--name") + 1]
    assert re.fullmatch("daari-[0-9a-f]{32}", name)
    assert cleanup.args[0] == argv[: argv.index("run")] + ["rm", "-f", name]
    assert 0 < cleanup.kwargs["timeout"] <= 5
