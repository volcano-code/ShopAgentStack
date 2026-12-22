"""Negative controls must fail without keys, network or Agent dependencies."""

import pytest


def test_validate_pins_m3_and_new_task_counts():
    from tools.shop_quality import m53_pairs as p

    summary = p.validate()
    assert summary["m3"] == {"dev": [30, 34], "frozen": [10, 12]}
    assert summary["collaboration"] == {"dev": 24, "frozen": 6}
    assert summary["controls"] == 6 and not summary["live_enabled"]


@pytest.mark.parametrize(
    "mutation", ["missing", "duplicate", "unknown_as_zero", "removed_failure", "model_swap", "budget"]
)
def test_one_negative_control_can_never_pass_as_a_complete_experiment(mutation):
    from tools.shop_quality import m53_pairs as p

    with pytest.raises(ValueError, match=mutation):
        p.negative(mutation)


def test_unknown_usage_stops_subsequent_calls_even_with_money_left():
    from tools.shop_quality import m53_pairs as p

    with pytest.raises(ValueError, match="unknown"):
        p.admission(remaining=100000, reserve=1, unknown=1)
    with pytest.raises(ValueError, match="budget"):
        p.admission(remaining=99, reserve=100, unknown=0)
    assert p.admission(remaining=100, reserve=100, unknown=0) == 0


def test_key_and_run_ledger_binding_cannot_drop_a_first_failure():
    from tools.shop_quality import m53_pairs as p

    expected = {("D01", "single", 1), ("D01", "single", 2)}
    failed = dict(case_id="D01", arm="single", replicate=1, terminal="FAILED")
    retry = dict(failed, terminal="COMPLETED", replicate=2)
    p.check_keys([failed, retry], expected)
    with pytest.raises(ValueError):
        p.check_keys([retry], expected)
    with pytest.raises(ValueError):
        p.check_keys([retry, retry], expected)
    with pytest.raises(ValueError):
        p.check_keys([dict(failed, replicate=True), retry], expected)


def test_candidate_decision_fails_closed_on_missing_evidence_or_cost():
    from tools.shop_quality.m53_pairs import eligibility

    ok = dict(
        live=True,
        reviewed=True,
        common=True,
        net=2,
        critical=0,
        p95=125,
        single_p95=100,
        unknown=0,
        cost=10,
        approved=10,
    )
    assert eligibility(**ok) == "eligible_for_trial"
    for change in (dict(p95=125.01), dict(critical=1), dict(net=1), dict(cost=11)):
        assert eligibility(**(ok | change)) == "keep_fixed"
    for change in (
        dict(unknown=1),
        dict(live=False),
        dict(single_p95=None),
        dict(common=False),
        dict(cost=None),
        dict(reviewed=False),
        dict(approved=0),
        dict(p95=float("nan")),
    ):
        assert eligibility(**(ok | change)) == "not_evaluated"
