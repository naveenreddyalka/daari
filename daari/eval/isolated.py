"""Opt-in pilot runner for integer-list expressions, not a general Python sandbox."""

import ast
import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid
from contextlib import suppress
from typing import Literal

IMAGE = "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
_TIMEOUT = 6
_FUNCTIONS = "list tuple sorted reversed set abs min max sum len range".split()
_FLAGS = (
    "--rm -i --pull=never --platform=linux/arm64 --network=none "
    "--read-only --ipc=none --user=65534:65534 --cap-drop=ALL "
    "--security-opt=no-new-privileges --log-driver=none --pids-limit=16 "
    "--memory=64m --memory-swap=64m --cpus=0.5 --ulimit=cpu=2:3"
).split()

# Only this fixed program runs in the image. Check the effective limits before
# reading stdin. JSON null is the sole model-failure signal; crashes are not.
_WORKER = (
    f"functions = {_FUNCTIONS!r}\n"
    + """
import builtins, json, os, sys

assert sys.version_info[:3] == (3, 12, 16) and os.uname().machine == "aarch64"
assert os.getuid() == 65534 and os.statvfs("/").f_flag & os.ST_RDONLY
status = dict(line.split(":", 1) for line in open("/proc/self/status"))
assert int(status["CapEff"]) == 0 and int(status["NoNewPrivs"]) == 1 and int(status["Seccomp"]) == 2
for key, expected in (("cpu", "50000 100000"), ("memory", "67108864"),
                      ("memory.swap", "0"), ("pids", "16")):
    assert open("/sys/fs/cgroup/" + key + ".max").read().strip() == expected

expression, cases = json.load(sys.stdin)
allowed = {name: getattr(builtins, name) for name in functions + ["dict"]}
results = []
try:
    for xs in cases:
        row = eval(expression, {"__builtins__": allowed, "xs": xs})
        if type(row) is not list or len(row) > 64 or any(
            type(n) is not int or abs(n) > 10**9 for n in row
        ):
            raise ValueError
        results.append(row)
except (ArithmeticError, LookupError, NameError, TypeError, ValueError, SyntaxError):
    results = None
sys.stdout.write(json.dumps(results, separators=(",", ":")))
"""
)
_COMMAND = (IMAGE, "python", "-ISB", "-c", _WORKER)
ENV_DIGEST = hashlib.sha256(json.dumps([_FLAGS, _COMMAND, _TIMEOUT]).encode()).hexdigest()


class IsolationError(RuntimeError):
    def __init__(self, reason: Literal["denied", "unavailable", "timeout", "invalid"]):
        self.reason = reason
        super().__init__(reason)


_NODES = (
    ast.Expression,
    ast.Load,
    ast.Store,
    ast.Name,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.ListComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.Call,
    ast.Attribute,
    ast.keyword,
    ast.Subscript,
    ast.Slice,
    ast.IfExp,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.UAdd,
    ast.BinOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Mod,
    ast.FloorDiv,
)


def _validate(expression: str) -> None:
    if (
        type(expression) is not str
        or len(expression) > 512
        or not expression.isascii()
        or "#" in expression
    ):
        raise IsolationError("invalid")
    try:
        nodes = list(ast.walk(ast.parse(expression, mode="eval")))
    except (SyntaxError, ValueError, RecursionError):
        raise IsolationError("invalid") from None
    if len(nodes) > 128:
        raise IsolationError("invalid")
    reserved = {"xs", "dict", *_FUNCTIONS}
    names = reserved.copy()
    for node in nodes:
        if type(node) not in _NODES:
            raise IsolationError("invalid")
        match node:
            case ast.comprehension(target=ast.Name(id=name), is_async=0) if (
                name not in reserved and "_" not in name
            ):
                names.add(name)
            case ast.comprehension():
                raise IsolationError("invalid")
            case ast.Constant(value=v) if type(v) not in (int, bool) or abs(v) > 10**9:
                raise IsolationError("invalid")
            case ast.Attribute(value=ast.Name(id="dict"), attr="fromkeys"):
                pass
            case ast.Attribute(value=ast.Name(id="xs"), attr="index" | "count"):
                pass
            case ast.Attribute():
                raise IsolationError("invalid")
            case ast.Call(func=ast.Name(id=name)) if name in _FUNCTIONS:
                pass
            case ast.Call(func=ast.Attribute()):
                pass
            case ast.Call():
                raise IsolationError("invalid")
            case ast.keyword(arg=arg) if arg not in ("reverse", "key"):
                raise IsolationError("invalid")
    if any(isinstance(n, ast.Name) and n.id not in names for n in nodes):
        raise IsolationError("invalid")


def _run(payload: bytes) -> bytes:
    env = {"PATH": os.getenv("PATH", os.defpath)}
    probe = {
        k: os.environ[k]
        for k in ("HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")
        if k in os.environ
    }
    context = subprocess.run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        env=env | probe,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=3,
    )
    endpoint = context.stdout.strip().decode()
    if context.returncode or not re.fullmatch(r"unix:///[^\s\x00]+", endpoint):
        raise IsolationError("unavailable")
    # Pin the socket across run and cleanup. An empty client config also prevents
    # Docker from automatically injecting the user's proxy URLs and credentials.
    with tempfile.TemporaryDirectory() as config:
        cli = ["docker", "--host", endpoint, "--config", config]
        name = "daari-" + uuid.uuid4().hex
        try:
            result = subprocess.run(
                [*cli, "run", "--name", name, *_FLAGS, *_COMMAND],
                env=env,
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [*cli, "rm", "-f", name],
                    env=env,
                    timeout=3,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            raise
    if result.returncode == 152:  # SIGXCPU
        raise IsolationError("timeout")
    if result.returncode or len(result.stdout) > 16384:
        raise IsolationError("unavailable")
    return result.stdout


def _valid_rows(rows, kind: type) -> bool:
    return (
        type(rows) is kind
        and 1 <= len(rows) <= 16
        and all(
            type(row) is kind
            and len(row) <= 64
            and all(type(n) is int and abs(n) <= 10**9 for n in row)
            for row in rows
        )
    )


def evaluate(
    expression: str, cases: tuple[tuple[int, ...], ...], *, authorized: bool = False
) -> tuple[tuple[int, ...], ...]:
    """Evaluate one expression on up to 16 lists of at most 64 bounded integers."""
    if authorized is not True:
        raise IsolationError("denied")
    _validate(expression)
    if not _valid_rows(cases, tuple):
        raise IsolationError("unavailable")
    try:
        rows = json.loads(_run(json.dumps([expression, cases]).encode()))
    except subprocess.TimeoutExpired:
        raise IsolationError("timeout") from None
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise IsolationError("unavailable") from None
    if rows is None:
        raise IsolationError("invalid")
    if not _valid_rows(rows, list) or len(rows) != len(cases):
        raise IsolationError("unavailable")
    return tuple(map(tuple, rows))
