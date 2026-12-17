"""Public development fixtures, not an independent test partition."""

from dataclasses import dataclass

Vector = tuple[int, ...]
Case = tuple[Vector, Vector]


@dataclass(frozen=True)
class Task:
    id: str
    description: str
    target: Case
    preserve: Vector
    audit: tuple[Case, ...]


# The unchanged implementation is the identity function. Each target fails on it
# and each preservation case already passes. References are hand-authored.
TASKS = (
    Task(
        "ascending",
        "Sort ascending numerically, preserving multiplicities.",
        ((10, 2), (2, 10)),
        (1, 4),
        (((4, 1, 4), (1, 4, 4)), ((-3, 2, -11), (-11, -3, 2)), ((), ())),
    ),
    Task(
        "unique",
        "Keep the first occurrence of each value in encounter order.",
        ((1, 2, 1), (1, 2)),
        (5, 3),
        (((3, 1, 3, 2, 1), (3, 1, 2)), ((-1, -1, 0), (-1, 0)), ((), ())),
    ),
    Task(
        "runs",
        "Collapse adjacent equal values only, keeping one per run.",
        ((1, 1, 2), (1, 2)),
        (2, 1),
        (((2, 2, 1, 2), (2, 1, 2)), ((0, 0, -1, -1, 0), (0, -1, 0)), ((), ())),
    ),
    Task(
        "singletons",
        "Keep values that occur exactly once, in original order.",
        ((1, 2, 1), (2,)),
        (3, 2),
        (((3, 3, 3), ()), ((0, -1, 0, 2, 3, 2), (-1, 3)), ((), ())),
    ),
    Task(
        "rotate",
        "Rotate one place left. Empty input stays empty.",
        ((1, 2, 3), (2, 3, 1)),
        (4,),
        (((3, 3, 1, 2), (3, 1, 2, 3)), ((-2, 0), (0, -2)), ((), ())),
    ),
    Task(
        "clamp",
        "Replace negative numbers by zero without dropping elements.",
        ((-1, 2), (0, 2)),
        (0, 3),
        (((-4, -3), (0, 0)), ((4, -2, 0, 4), (4, 0, 0, 4)), ((), ())),
    ),
    Task(
        "even",
        "Keep only even integers in original order.",
        ((1, 2, 4), (2, 4)),
        (4, 2),
        (((0, -2, 3, 0), (0, -2, 0)), ((-1, 1, 5), ()), ((), ())),
    ),
    Task(
        "magnitude",
        "Stable sort by ascending absolute value, retaining the original signs.",
        ((-4, 1), (1, -4)),
        (-1, 3),
        (((2, -2, 1, -1), (1, -1, 2, -2)), ((-3, 0, 1), (0, 1, -3)), ((), ())),
    ),
)
