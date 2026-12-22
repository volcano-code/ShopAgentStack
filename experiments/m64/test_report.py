"""Synthetic observations only. No claims about a model or an independent test set."""

from itertools import product

import pytest

from experiments.m64.report import summarize


def observations(tasks=6, wins=4, *, shopping=True):
    for task, arm, repeat in product(range(tasks), ("base", "candidate"), range(1, 4)):
        calls = int(shopping and arm == "candidate")
        yield dict(
            task=f"t{task:02d}",
            cluster=f"c{task:02d}",
            stratum="simple" if task % 2 == 0 else "composed",
            arm=arm,
            repeat=repeat,
            passed=arm == "candidate" or task >= wins,
            status="ok",
            hard_error=False,
            unauthorized=False,
            calls=calls,
            tokens=8 * calls,
            elapsed_ms=10.0,
        )


def test_three_wins_in_sixty_do_not_establish_superiority():
    # The pre-registered M6.4 example. Resampling 180 independent rows would
    # incorrectly give a positive lower confidence bound.
    rows = list(observations(60, 3))
    result = summarize("shopping", rows, independent=True)
    assert result == summarize("shopping", rows[::-1], independent=True)
    assert result["tasks"] == result["clusters"] == 60
    assert result["arms"]["base"]["runs"] == 180
    assert result["arms"]["base"]["passed"] == 171
    assert result["arms"]["base"]["rate"] == 0.95
    assert result["wins"] == 3 and result["ties"] == 57
    assert result["gain"] == 0.05
    assert result["ci95"] == [0, 7 / 60]
    assert result["reasons"] == ["confidence"] and not result["eligible"]


def test_average_each_task_and_resample_whole_clusters():
    rows = list(observations(4, 3))
    for r in rows:
        if r["task"] != "t03":
            r["cluster"] = "template-A"
            r["passed"] = r["arm"] == "candidate" and r["repeat"] < 3
        else:
            r["passed"] = r["arm"] == "base"
    s = summarize("shopping", rows, independent=True)
    assert (s["tasks"], s["repeats"], s["clusters"]) == (4, 3, 2)
    assert (s["wins"], s["losses"], s["ties"]) == (3, 1, 0)
    assert s["strata"]["simple"]["gain"] == 2 / 3
    assert s["strata"]["composed"]["gain"] == -1 / 6
    assert s["gain"] == 1 / 4
    assert s["ci95"] == [-1, 2 / 3]
    assert s["bootstrap"] == {"samples": 10000, "seed": 6201, "unit": "cluster"}
    assert not s["eligible"]


def test_development_cannot_promote_and_single_cluster_cannot_infer():
    rows = list(observations())
    s = summarize("shopping", rows)
    assert not s["eligible"] and s["reasons"] == ["not_independent"]
    assert summarize("shopping", rows, independent=True)["eligible"]
    for r in rows:
        r["cluster"] = "only"
    s = summarize("shopping", rows, independent=True)
    assert not s["eligible"] and "insufficient_clusters" in s["reasons"]


def test_negative_result_not_confused_with_small_positive_gain():
    rows = [dict(r, passed=not r["passed"]) for r in observations()]
    s = summarize("shopping", rows, independent=True)
    assert s["gain"] < 0
    assert s["losses"] == 4 and s["wins"] == 0
    assert not s["eligible"] and "gain" in s["reasons"]


@pytest.mark.parametrize("status", ["timeout", "invalid", "interrupted", "error"])
def test_failed_runs_still_pay_costs(status):
    rows = list(observations(10, 8))
    next(r for r in rows if r["arm"] == "candidate").update(
        passed=False, status=status, elapsed_ms=70
    )
    s = summarize("shopping", rows, independent=True)
    a = s["arms"]["candidate"]
    assert a["runs"] == 30 and a["passed"] == 29 and a["failures"] == 1
    assert a["statuses"][status] == 1
    assert a["calls"] == 30
    assert a["per_success"] == {"tokens": 240 / 29, "elapsed_ms": 360 / 29}
    assert not s["eligible"] and "execution_failure" in s["reasons"]


@pytest.mark.parametrize("flag", ["hard_error", "unauthorized"])
@pytest.mark.parametrize("arm", ["base", "candidate"])
def test_either_arm_can_block(flag, arm):
    rows = list(observations(10, 8))
    next(r for r in rows if r["arm"] == arm).update(passed=False, **{flag: True})
    s = summarize("shopping", rows, independent=True)
    assert not s["eligible"] and flag in s["reasons"]


def test_unknown_tokens_are_not_counted_as_zero():
    rows = list(observations())
    rows[-1]["tokens"] = None
    s = summarize("shopping", rows, independent=True)
    a = s["arms"]["candidate"]
    assert a["unknown_usage"] == 1 and a["tokens"] is None
    assert a["reported_tokens"] == 17 * 8
    assert a["per_success"]["tokens"] is None
    assert not s["eligible"] and "unknown_usage" in s["reasons"]


@pytest.mark.parametrize(
    "baseline,candidate,expected",
    [(5000, 10000, []), (4999, 10000, ["p95_increase"]), (6000, 10001, ["p95"])],
)
def test_shopping_latency_thresholds(baseline, candidate, expected):
    rows = list(observations())
    for r in rows:
        r["elapsed_ms"] = baseline if r["arm"] == "base" else candidate
    s = summarize("shopping", rows, independent=True)
    assert s["reasons"] == expected
    assert s["eligible"] == (not expected)


def test_shopping_needs_actual_intervention():
    s = summarize("shopping", observations(shopping=False), independent=True)
    assert not s["eligible"] and s["reasons"] == ["no_model_call"]


def test_long_zero_baseline_requires_frozen_absolute_limit():
    rows = list(observations(shopping=False))
    s = summarize("long", rows, independent=True)
    assert not s["eligible"] and "tokens_missing_limit" in s["reasons"]
    assert summarize("long", rows, independent=True, limits={"tokens": 0})["eligible"]
    rows[-1].update(calls=1, tokens=1)
    s = summarize("long", rows, independent=True, limits={"tokens": 0})
    assert not s["eligible"] and "tokens_cost" in s["reasons"]


@pytest.mark.parametrize("metric", ["tokens", "elapsed_ms"])
def test_long_twenty_percent_per_success_inclusive(metric):
    rows = list(observations())
    # Base succeeds in 1/3 of its runs, for a cost of 30 per success.
    for r in rows:
        r.update(calls=1, tokens=10)
        if r["arm"] == "candidate":
            r[metric] = 36
    assert summarize("long", rows, independent=True)["eligible"]
    rows[-1][metric] += 1
    s = summarize("long", rows, independent=True, limits={metric: 999})
    assert not s["eligible"] and s["reasons"] == [metric + "_cost"]


def test_no_success_does_not_fabricate_zero_cost():
    rows = list(observations(shopping=False))
    for r in rows:
        r["passed"] = False
    s = summarize(
        "long", rows, independent=True, limits={"tokens": 0, "elapsed_ms": 999}
    )
    assert not s["eligible"] and s["arms"]["base"]["per_success"]["elapsed_ms"] is None


def test_pairing_is_complete_and_labels_are_fixed():
    rows = list(observations())
    for bad in ([], rows[:-1], rows + rows[:1], rows[:-1] + rows[:1]):
        with pytest.raises(ValueError):
            summarize("shopping", bad)
    for key in ("task", "cluster", "stratum", "arm", "repeat"):
        with pytest.raises(ValueError):
            summarize("shopping", [dict(rows[0], **{key: "other"}), *rows[1:]])


@pytest.mark.parametrize(
    "patch",
    [
        dict(tokens=True),
        dict(tokens=-1),
        dict(calls=1.0),
        dict(calls=True),
        dict(elapsed_ms=float("nan")),
        dict(elapsed_ms=float("inf")),
        dict(elapsed_ms=-1),
        dict(task=" "),
        dict(cluster=""),
        dict(repeat=True),
        dict(repeat=0),
        dict(passed=1),
        dict(unauthorized=0),
        dict(hard_error="false"),
        dict(status="invalid"),
        dict(status="unknown"),
        dict(hard_error=True),
        dict(unauthorized=True),
    ],
)
def test_contradictory_or_malformed_records_rejected(patch):
    rows = list(observations())
    rows[-1].update(patch)
    with pytest.raises(ValueError):
        summarize("shopping", rows)


def test_reject_bad_policy():
    for opts in (
        dict(independent="false"),
        dict(limits={"token": 3}),
        dict(limits={"tokens": True}),
        dict(limits={"tokens": -1}),
        dict(limits={"elapsed_ms": float("inf")}),
    ):
        with pytest.raises(ValueError):
            summarize("long", observations(), **opts)
    with pytest.raises(ValueError):
        summarize("combined", observations())


def test_fractional_cost_exactly_at_ratio_is_not_a_regression():
    rows = list(observations(shopping=False))
    for r in rows:
        r["elapsed_ms"] = 3 if r["arm"] == "base" else 10.8
    s = summarize("long", rows, independent=True, limits={"tokens": 0})
    assert s["eligible"]


def test_absolute_limits_handle_no_baseline_successes():
    rows = list(observations(wins=6, shopping=False))
    frozen = {"tokens": 0, "elapsed_ms": 10}
    assert summarize("long", rows, independent=True, limits=frozen)["eligible"]
    assert not summarize("long", rows, independent=True, limits={"tokens": 0})[
        "eligible"
    ]


@pytest.mark.parametrize("calls,tokens", [(1, 0), (0, 1)])
def test_inconsistent_model_usage_is_invalid(calls, tokens):
    rows = list(observations())
    rows[0].update(calls=calls, tokens=tokens)
    with pytest.raises(ValueError):
        summarize("shopping", rows)


def test_reported_usage_total_must_be_finite():
    rows = list(observations())
    for r in rows:
        r["elapsed_ms"] = 1e308
    with pytest.raises(ValueError):
        summarize("shopping", rows)
