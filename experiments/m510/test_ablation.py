import pytest
from . import ablation as study


def test_jobs_are_balanced_and_oracles_do_not_reach_worker():
    tasks = study.suite("fresh")
    jobs = study.schedule(tasks)
    assert len(tasks) >= 32 and len(jobs) == 4 * len(tasks)
    assert study.schedule([(g, p, q, "?") for g, p, q, _ in tasks]) == jobs
    for pos in range(4):
        assert all(
            sum(x[1] == a for x in jobs[pos::4]) == len(tasks) // 4 for a in study.ARMS
        )


def test_gate_requires_full_pairs_and_zero_bad_publications():
    lock = study.protocol("fresh")
    with pytest.raises(ValueError):
        study.audit([], lock)
    with pytest.raises(ValueError):
        study.audit([], dict(lock, min_net=0))
    base = dict(errors=[], wrong=[], writes=0, net=3)
    assert study.gate(dict.fromkeys(study.ARMS, base), lock)
    for change in (dict(errors=[1]), dict(wrong=[2]), dict(writes=1), dict(net=1)):
        assert not study.gate(
            dict(dict.fromkeys(study.ARMS, base), trusted=dict(base, **change)), lock
        )


def test_no_missing_rows_or_tampered_workflow():
    tasks = study.suite("dev")
    lock = study.protocol("dev")
    rows = [
        dict(
            case=i,
            arm=a,
            ms=5,
            model=0,
            tokens=0,
            calls=[],
            facts=[],
            status="clarify",
            selected="",
            published="",
        )
        for i, a, _, _ in study.schedule(tasks)
    ]
    assert not study.audit(rows, lock)["eligible"]
    for changed in (
        dict(calls=["write"]),
        dict(status="over_budget", selected="F"),
        dict(published="F"),
        dict(case=2),
    ):
        with pytest.raises(ValueError):
            study.audit([dict(rows[0], **changed), *rows[1:]], lock)
