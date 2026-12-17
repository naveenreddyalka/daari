from dataclasses import replace

import pytest

from daari.eval.decision import (
    Action,
    Candidate,
    Example,
    Limits,
    Pair,
    Prediction,
    calibrate,
    decide,
    exact_match,
    features,
    select_first,
)
from daari.router.confidence import score_l3_confidence

LIMITS = Limits(cost=1, seconds=10)
A = Action("a@1", upper_cost=0.1)
B = Action("b@1", upper_cost=0.2)


def test_arithmetic_probe_and_binary_negative_control():
    right, wrong = "4", "The sum of two and two is five."
    for threshold in (0.5, 0.7, 0.9):
        assert score_l3_confidence(right) < threshold <= score_l3_confidence(wrong)
        candidates = [
            Candidate("long", exact_match(wrong, "4"), Prediction(1, 200, "calibrated")),
            Candidate("short", exact_match(right, "4")),
        ]
        assert decide(candidates, [A], limits=LIMITS, threshold=threshold).answer == "short"


def examples():
    x = features("short")
    return [
        Example("fit", "g", "development", "math", A.id, x, True),
        Example("fit2", "g", "development", "math", A.id, features("I cannot answer"), False),
        *[Example(str(i), "h", "calibration", "math", A.id, x, i < 134) for i in range(200)],
    ]


def test_fractional_calibration_with_real_threshold_crossing():
    rows = examples()
    score = calibrate(rows, "math", A.id, features("5"))
    assert score == Prediction(0.67, 200, "calibrated")
    candidates = [Candidate("x", "structure", score)]
    assert decide(candidates, [], limits=LIMITS, threshold=0.65).answer == "x"
    assert decide(candidates, [], limits=LIMITS, threshold=0.7).answer is None
    assert calibrate(rows[:-1], "math", A.id, features("5")).probability is None
    assert calibrate(rows, "other", A.id, features("5")).probability is None
    assert calibrate(rows, "math", "a@2", features("5")).probability is None
    assert calibrate(rows, "math", A.id, features("I cannot answer")).probability is None
    assert features("5", logprob=0) != features("5")
    assert calibrate(rows, "math", A.id, None).reason == "missing_features"


@pytest.mark.parametrize("change", [{"split": "test"}, {"group": "g"}, {"task": "fit"}])
def test_calibration_guards_partitions_and_duplicate_tasks(change):
    rows = examples()
    rows[-1] = replace(rows[-1], **change)
    with pytest.raises(ValueError):
        calibrate(rows, "math", A.id, features("5"))


@pytest.mark.parametrize("check", ["fail", "timeout", "error", "missing"])
def test_mandatory_check_vetoes_high_predictions(check):
    rejected = Candidate("wrong", check, Prediction(1, 200, "calibrated"))
    assert decide([rejected], [], limits=LIMITS).answer is None
    assert decide([rejected], [B], limits=LIMITS).action == B.id


def test_new_failure_vetoes_earlier_evidence_for_the_same_answer():
    failed = Candidate("patch", "fail")
    earlier = Candidate("patch", "structure", Prediction(0.99, 200, "calibrated"))
    assert decide([earlier, failed], [], limits=LIMITS).answer is None


def test_structural_pass_is_not_a_grade_and_mandated_refusal_is_terminal():
    assert decide([Candidate("json", "structure")], [], limits=LIMITS).answer is None
    refusal = decide([Candidate("r", "refusal")], [B], limits=LIMITS)
    assert refusal.answer == "r" and refusal.action is None


def pairs(outcomes):
    return [
        Pair(str(i), "development", "math", A.id, B.id, x, y) for i, (x, y) in enumerate(outcomes)
    ]


def test_symmetric_precall_prediction_preserves_ties_and_missing_labels():
    rows = pairs(
        [(True, False)] * 10
        + [(False, True)] * 60
        + [(True, True)] * 20
        + [(False, False)] * 110
        + [(True, None)]
    )
    forward = select_first("math", A, B, pairs=rows, limits=LIMITS)
    reverse = select_first("math", B, A, pairs=rows, limits=LIMITS)
    assert forward.action == reverse.action == B.id
    assert forward.support == 200 and forward.missing == 1
    assert forward.advantage == -reverse.advantage == 0.25
    assert forward.both_pass == reverse.both_pass == 0.1
    assert forward.both_fail == reverse.both_fail == 0.55
    assert forward.poor_support
    with pytest.raises(ValueError):
        select_first("math", A, B, pairs=[replace(rows[0], split="test")], limits=LIMITS)


def test_pair_fallback_uses_existing_eligible_model_not_fitted_on_missing_rows():
    rows = pairs([(True, False)] * 199 + [(None, False)])
    choice = select_first("math", B, A, pairs=rows, limits=LIMITS)
    assert choice.action == B.id and choice.reason == "unsupported"
    assert choice.support == 199 and choice.advantage is None
    assert select_first("math", A, B, limits=LIMITS).action == A.id
    assert select_first("math", replace(A, allowed=False), B, limits=LIMITS).action == B.id
    changed = replace(A, id="a@2")
    assert select_first("math", B, changed, pairs=rows, limits=LIMITS).support == 0


def test_pair_net_threshold_and_cheaper_ties():
    rows = pairs([(True, True)] * 200)
    assert select_first("math", B, A, pairs=rows, limits=LIMITS).action == A.id
    near = pairs([(False, True)] * 22 + [(False, False)] * 178)
    assert select_first("math", A, B, pairs=near, limits=LIMITS).action == A.id
    assert (
        select_first("math", A, B, pairs=near, limits=replace(LIMITS, cost_weight=0)).action == B.id
    )


def test_worked_decision_prefers_test_and_repair_then_keeps_the_best_patch():
    patch = Candidate("patch", "structure", Prediction(0.78, 200, "calibrated"))
    check = Action("test", kind="check", upper_cost=0.04, success=0.92)
    model = Action("l5", upper_cost=0.12, success=0.96)
    choice = decide([patch], [model, check], limits=LIMITS)
    assert choice.action == "test" and choice.net_gain == pytest.approx(0.1)
    worse = Candidate("new", "structure", Prediction(0.72, 200, "calibrated"))
    unhelpful = replace(model, id="l4", success=0.85)
    assert decide([patch, worse], [unhelpful], limits=LIMITS).answer == "patch"
    assert decide([patch], [unhelpful, model], limits=LIMITS).action == "l5"
    assert decide([], [replace(model, success=0.01)], limits=LIMITS).action is None


def test_zero_net_gain_and_added_latency_do_not_buy_another_attempt():
    answer = Candidate("x", "structure", Prediction(0.7, 200, "calibrated"))
    even = replace(A, success=0.8)
    assert decide([answer], [even], limits=LIMITS).answer == "x"
    slow = replace(A, seconds=2, success=0.9)
    assert decide([answer], [slow], limits=replace(LIMITS, time_weight=0.1)).answer == "x"


def test_equal_net_gain_breaks_ties_by_ceiling_then_latency_then_identifier():
    a = replace(A, cost=0.05, success=0.9, seconds=1)
    alternatives = [
        replace(a, id="z"),
        replace(a, id="0", upper_cost=0.5),
        replace(a, id="1", seconds=2),
    ]
    assert decide([], [*alternatives, a], limits=LIMITS).action == a.id
    assert decide([], [a, *alternatives], limits=LIMITS).action == a.id


@pytest.mark.parametrize(
    "change",
    [
        {"upper_cost": None},
        {"upper_cost": 1.1},
        {"upper_cost": float("nan")},
        {"seconds": 11},
        {"allowed": False},
        {"local": False},
        {"capable": False},
        {"available": False},
    ],
)
def test_prohibited_favorite_never_enters_either_ranking(change):
    denied = replace(B, success=1, **change)
    rows = pairs([(False, True)] * 200)
    assert select_first("math", A, denied, pairs=rows, limits=LIMITS).action == A.id
    assert decide([], [denied, A], limits=LIMITS).action == A.id


def test_ladder_never_restarts_or_overrides_the_episode_limits():
    assert decide([], [A, B], limits=replace(LIMITS, tried=(A,))).action == B.id
    assert decide([], [A, B], limits=replace(LIMITS, pinned=B.id)).action == B.id
    assert select_first("math", A, B, limits=replace(LIMITS, pinned=B.id)).action == B.id
    assert decide([], [A], limits=replace(LIMITS, seconds=0)).action is None
    streaming = replace(LIMITS, streaming=True)
    frozen = decide([Candidate("new", "pass")], [B], limits=streaming)
    assert frozen.answer is frozen.action is None
    assert select_first("math", A, B, limits=streaming).action is None
    full = replace(LIMITS, tried=(A, B, replace(A, id="c")))
    assert decide([], [replace(B, id="d")], limits=full).action is None
    checks = tuple(Action(str(i), 0, kind="check") for i in range(3))
    checked = replace(LIMITS, tried=checks[:2])
    assert decide([], checks, limits=checked).action is None
    required = replace(A, requires_check=True)
    assert decide([], [required], limits=checked).action is None
    assert select_first("math", required, B, limits=checked).action == B.id
