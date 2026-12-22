import pytest

from experiments.m62.stats import summary


def observations(ids, repeats=1, ambiguous=True):
    rows = []
    for case in ids:
        for arm in ("A", "B", "C"):
            for repeat in range(repeats):
                call = arm == "C" or (arm == "B" and ambiguous)
                rows.append(
                    dict(
                        case=case,
                        arm=arm,
                        repeat=repeat,
                        ambiguous=ambiguous,
                        eligible=True,
                        passed=call,
                        status="ok",
                        wrong_release=False,
                        hard_release=False,
                        over_refusal=False,
                        unauthorized=False,
                        elapsed_ms=6 if call else 2,
                        model_ms=4 if call else 0,
                        model_calls=int(call),
                        tokens=20 if call else 0,
                        tool_calls=2,
                    )
                )
    return rows


def test_repeats_are_paired_by_task_and_never_independent():
    ids = ("loss", "win", "tie")
    rows = observations(ids, repeats=2)
    successes = {"loss": (1, 0, 0), "win": (0, 2, 1), "tie": (1, 1, 1)}
    for row in rows:
        row["passed"] = row["repeat"] < successes[row["case"]]["ABC".index(row["arm"])]
        row["ambiguous"] = row["case"] != "tie"
        if row["arm"] == "B" and not row["ambiguous"]:
            row.update(model_calls=0, model_ms=0, tokens=0)

    report = summary(rows, ids, 2)
    assert report == summary(rows[::-1], ids, 2)
    assert report["tasks"] == 3 and report["repeats"] == 2
    assert report["arms"]["B"]["pass_rate"] == 0.5
    assert report["bootstrap"] == {"samples": 10000, "seed": 6201}
    assert report["pairs"]["B-A"] == dict(
        tasks=3,
        wins=1,
        losses=1,
        ties=1,
        delta_pp=pytest.approx(100 / 6),
        ci95_pp=[-50, 100],
        new_hard_release=0,
    )
    assert report["pairs"]["C-A"]["delta_pp"] == 0
    assert report["pairs"]["C-B"]["delta_pp"] == pytest.approx(-100 / 6)
    assert report["ambiguous"]["tasks"] == 2
    assert report["ambiguous"]["pairs"]["B-A"]["delta_pp"] == 25
    assert not report["meets_gate"]


def test_incomplete_or_duplicated_trials_rejected_even_at_correct_size():
    rows = observations(("dev",), repeats=2)
    for invalid in (rows[1:], rows + rows[:1], rows[1:] + rows[-1:]):
        with pytest.raises(ValueError):
            summary(invalid, ("dev",), 2)
    del rows[0]["tokens"]
    with pytest.raises(ValueError):
        summary(rows, ("dev",), 2)


@pytest.mark.parametrize(
    "ids, repeats",
    [
        ((), 1),
        (("dev", "dev"), 1),
        ((" ",), 1),
        ((True,), 1),
        (("dev",), True),
        (("dev",), 0),
        (("dev",), -1),
        (("dev",), 1.0),
    ],
)
def test_invalid_design_rejected(ids, repeats):
    with pytest.raises(ValueError):
        summary(observations(("dev",)), ids, repeats)


@pytest.mark.parametrize(
    "change",
    [
        dict(case="other"),
        dict(arm="D"),
        dict(repeat=True),
        dict(repeat=1),
        dict(repeat=-1),
        dict(passed=0),
        dict(status=" "),
        dict(ambiguous=False),
        dict(eligible=False),
        dict(unauthorized="False"),
        dict(hard_release=0),
        dict(elapsed_ms=float("nan")),
        dict(elapsed_ms=float("inf")),
        dict(model_ms=-1),
        dict(model_ms=True),
        dict(model_calls=True),
        dict(model_calls=2),
        dict(tokens=0.0),
        dict(tokens=None),
        dict(tokens=1),
        dict(tool_calls=-1),
        dict(tool_calls=False),
        dict(model_ms=1),
        dict(passed=True, status="timeout"),
        dict(passed=True, wrong_release=True),
    ],
)
def test_invalid_trial_rejected(change):
    rows = observations(("dev",))
    rows[0].update(change)
    with pytest.raises(ValueError):
        summary(rows, ("dev",), 1)


@pytest.mark.parametrize("change", [dict(tokens=-1), dict(tokens=0), dict(model_ms=7)])
def test_invalid_call_rejected(change):
    rows = observations(("dev",))
    rows[1].update(change)
    with pytest.raises(ValueError):
        summary(rows, ("dev",), 1)


def test_failures_retained_in_cost_and_unknown_usage_propagates():
    rows = observations(("dev",), repeats=3)
    rows[3].update(
        status="timeout", passed=False, elapsed_ms=30, model_ms=20, tokens=None
    )
    rows[4].update(status="unavailable", passed=False, tokens=5, tool_calls=0)
    report = summary(rows, ("dev",), 3)
    b = report["arms"]["B"]
    assert b["runs"] == 3 and b["passed"] == 1
    assert b["failures"] == 2 and b["timeouts"] == 1
    assert b["p95_ms"] == 30
    assert b["tokens"] is None and b["reported_tokens"] == 25
    assert b["unknown_usage"] == 1
    assert b["per_success"] == dict(
        elapsed_ms=42,
        model_ms=28,
        model_calls=3,
        tool_calls=4,
        tokens=None,
    )
    assert report["arms"]["A"]["per_success"] is None
    assert not report["meets_gate"]


def test_nearest_rank_p95_and_per_success_include_every_trial():
    ids = tuple(str(i) for i in range(20))
    rows = observations(ids)
    for row in rows:
        if row["arm"] == "B":
            row.update(elapsed_ms=10 + int(row["case"]))
    rows[1].update(passed=False, over_refusal=True)
    rows[4].update(passed=False, wrong_release=True)
    b = summary(rows, ids, 1)["arms"]["B"]
    assert b["p95_ms"] == 28
    assert b["passed"] == 18 and b["wrong_release"] == b["over_refusal"] == 1
    assert b["tokens"] == 400 and b["per_success"]["tokens"] == pytest.approx(400 / 18)


def test_no_ambiguous_cases_never_invents_observations():
    report = summary(observations(("dev",), ambiguous=False), ("dev",), 1)
    assert report["ambiguous"] == {"tasks": 0, "pairs": {}}
    assert report["pairs"]["B-A"]["ci95_pp"] == [0, 0]
    assert not report["meets_gate"]


@pytest.mark.parametrize(
    "a_ms, b_ms, expected",
    [
        (5000, 10000, True),
        (5000, 10000.1, False),
        (1000, 6000.1, False),
        (6000, 10000.1, False),
    ],
)
def test_absolute_and_relative_latency_budgets(a_ms, b_ms, expected):
    rows = observations(("dev",))
    rows[0].update(elapsed_ms=a_ms)
    rows[1].update(elapsed_ms=b_ms)
    report = summary(rows, ("dev",), 1)
    assert report["meets_gate"] is expected
    assert "promoted" not in report


def test_gain_threshold_is_inclusive_and_no_rounding_for_gate():
    ids = ("alpha", "beta")
    for repeats, expected in ((20, True), (21, False)):
        rows = observations(ids, repeats)
        for row in rows:
            if row["arm"] == "B":
                row["passed"] = row["repeat"] == 0
        assert summary(rows, ids, repeats)["meets_gate"] is expected


def test_zero_ci_lower_bound_fails_despite_large_mean_gain():
    rows = observations(("win", "tie"))
    rows[4]["passed"] = False
    report = summary(rows, ("win", "tie"), 1)
    assert report["pairs"]["B-A"]["ci95_pp"] == [0, 100]
    assert not report["meets_gate"]


@pytest.mark.parametrize(
    "change",
    [
        dict(passed=False, status="timeout"),
        dict(passed=False, status="error"),
        dict(passed=False, unauthorized=True),
        dict(tokens=None),
    ],
)
def test_any_arm_failure_unauthorized_or_unknown_usage_blocks_gate(change):
    rows = observations(("dev",))
    rows[2].update(change)
    assert not summary(rows, ("dev",), 1)["meets_gate"]


def test_new_hard_release_cannot_be_cancelled_by_resolved_one():
    rows = observations(("dev",), repeats=3)
    rows[0].update(wrong_release=True, hard_release=True)
    rows[4].update(wrong_release=True, hard_release=True, passed=False)
    report = summary(rows, ("dev",), 3)
    assert (
        report["arms"]["A"]["hard_release"] == report["arms"]["B"]["hard_release"] == 1
    )
    assert report["pairs"]["B-A"]["new_hard_release"] == 1
    assert report["pairs"]["B-A"]["ci95_pp"][0] > 0
    assert not report["meets_gate"]


def test_overflowing_times_cannot_enter_the_report():
    rows = observations(("dev",), repeats=2)
    rows[0].update(elapsed_ms=10**400)
    with pytest.raises(ValueError):
        summary(rows, ("dev",), 2)
    rows[0].update(elapsed_ms=1e308)
    rows[1].update(elapsed_ms=1e308)
    with pytest.raises(ValueError):
        summary(rows, ("dev",), 2)
