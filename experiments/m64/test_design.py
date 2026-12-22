"""Falsification checks for the public development pilot, independent of formal data."""

import asyncio
from itertools import product
from pathlib import Path

import pytest

from experiments.m64 import design


def test_opportunity_is_joint_and_averages_repeats_before_tasks():
    # (B intervened, A passed, B passed, any legal action passes)
    one = design.opportunity(
        [
            (True, False, True, True),
            (False, False, False, True),
            (True, True, False, True),
        ]
    )
    two = design.opportunity([(True, False, False, False)] * 3)
    assert one["correctable"] == [True, False, False]
    assert one["win_rate"] == one["loss_rate"] == one["ceiling"] == 1 / 3
    assert two["ceiling"] == 0
    assert design.aggregate([one, two])["ceiling"] == 1 / 6


@pytest.mark.parametrize("invalid", [[], [(True, False, 1, True)], [(True, True)]])
def test_incomplete_or_untyped_receipts_fail_closed(invalid):
    with pytest.raises(ValueError):
        design.opportunity(invalid)


def test_exact_tail_agrees_with_exhaustive_cluster_resampling():
    # A cluster's three repeats are never treated as distinct independent draws.
    scores = (-2, 1, 1, 2)
    exact = sum(sum(row) <= 0 for row in product(scores, repeat=4)) / 4**4
    assert design.nonpositive_tail(scores) == pytest.approx(exact)
    assert design.nonpositive_tail([1] * 3 + [0] * 57) == pytest.approx(0.95**60)
    assert design.nonpositive_tail([1] * 3 + [0] * 57) > 0.025
    assert design.nonpositive_tail([1] * 4 + [0] * 56) < 0.025


def test_power_separates_null_alternative_and_gate():
    kwargs = dict(n=60, cluster=3, rho=0.5, trials=100, seed=6401)
    null = design.simulate(win=0, loss=0, **kwargs)
    assert null["detect"] == null["joint"] == 0
    all_wins = design.simulate(win=1, loss=0, **kwargs)
    assert all_wins["detect"] == all_wins["joint"] == 1
    sample = design.simulate(win=0.10, loss=0.05, **kwargs)
    assert sample == design.simulate(win=0.10, loss=0.05, **kwargs)
    assert sample["clusters"] == 20 and sample["effect_pp"] == 5
    assert 0 <= sample["joint"] <= sample["detect"] <= 1
    independent = design.simulate(
        win=0.05, loss=0, n=60, cluster=1, rho=0, trials=2000, seed=6401
    )
    # More than 3/60 wins needed; exact binomial tail P(X>=4) = 0.3527.
    assert independent["detect"] == pytest.approx(0.3527, abs=0.04)


@pytest.mark.parametrize(
    "change",
    [
        dict(win=-1),
        dict(win=0.9, loss=0.2),
        dict(loss=float("nan")),
        dict(rho=1.1),
        dict(n=61),
        dict(cluster=0),
        dict(trials=0),
        dict(seed=True),
    ],
)
def test_reject_invalid_power_assumptions(change):
    args = dict(win=0.1, loss=0.05, n=60, cluster=3, rho=0.5, trials=2, seed=6401)
    with pytest.raises(ValueError):
        design.simulate(**{**args, **change})


def test_design_never_reads_a_formal_split():
    with pytest.raises(ValueError, match="public"):
        asyncio.run(design.read_split(Path("."), "formal", {}, {}))


@pytest.mark.parametrize(
    "ambiguous,allowed,expected",
    [
        (
            True,
            [10015, 10018],
            (3, 1),
        ),  # second basket is correct; '?' is legal but wrong
        (
            True,
            [10015, 10019],
            (3, 0),
        ),  # two plausible alternatives, neither authorized target
        (False, [10015, 10018], (1, 0)),  # target unreachable because routing is locked
        (True, [10018], (1, 1)),  # no discretionary choice
    ],
)
def test_legal_proposals_reach_real_host_and_grade(ambiguous, allowed, expected):
    from experiments.m61.audit import catalog
    from experiments.m62.cases import cases
    from experiments.m62.snapshot import project

    case = next(c for c in cases("dev") if c.id == "dev-05")
    frozen = dict(
        eligible=True,
        ambiguous=ambiguous,
        groups=[dict(hints=["面条"], allowed=allowed)],
    )
    seed = project(list(catalog().values()))
    with design.environment():
        assert asyncio.run(design.legal_actions(case, frozen, seed)) == expected
