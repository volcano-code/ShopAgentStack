import pytest
from . import study


def test_full_and_disjoint():
    tasks = study.suite("fresh")
    assert len(tasks) >= 50 and len({q for _, _, q, _ in tasks}) == len(tasks)
    assert study.jobs(tasks) == study.jobs([(g, p, q, ()) for g, p, q, _ in tasks])
    with pytest.raises(ValueError):
        study.audit([], study.lock("fresh"))


def test_score_is_strict_about_empty_results_and_over_budget():
    row = dict(
        status="over_budget",
        selected=[12],
        published=[],
        calls=["search_products", "get_product"],
    )
    assert study.success(row, (-12,))
    for label in ((12,), (-13,), (), (12, 14)):
        assert not study.success(row, label)
    assert not study.success(dict(row, status="clarify", calls=[]), (-12,))


def test_recall_cannot_drop_a_missing_slot():
    assert study.recall([[5, 1, 3, 2, 4]], (5, 6)) == 0.5
    assert study.recall([], (-12,)) == 0


def test_audit_rejects_misalignment_and_wrong_snapshot():
    protocol = study.lock("dev")
    rows = []
    for i, p, q, arms in study.jobs(study.suite("dev")):
        obs = dict(
            case=i,
            rankings=[],
            rows=[
                dict(
                    arm=a,
                    selected=[],
                    published=[],
                    calls=[],
                    facts=[],
                    model=0,
                    tokens=0,
                    status="clarify",
                    route="clarify",
                )
                for a in arms
            ],
        )
        rows.append(obs)
    result = study.audit(rows, protocol)
    assert not result["accepted"] and result["recall_at_5"]["ranked"] == 0
    with pytest.raises(ValueError):
        study.audit([rows[1], *rows[1:]], protocol)
    with pytest.raises(ValueError):
        study.audit(rows, dict(protocol, min_pass=0))
    with pytest.raises(ValueError):
        study.audit([dict(rows[0], rankings=[dict(version="x")]), *rows[1:]], protocol)
    rows[0]["rows"][0].update(
        selected=[13],
        published=[13],
        status="detail",
        calls=study.old.READS,
        facts=[[10013, "1.0", "b" * 64]],
    )
    with pytest.raises(ValueError):
        study.audit(rows, protocol)
