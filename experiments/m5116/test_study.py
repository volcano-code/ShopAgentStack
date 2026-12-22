import pytest
from . import study


def test_disjoint_tasks_and_paired_order_without_labels():
    fresh = study.suite("fresh")
    assert len(fresh) >= 50 and sum(t[0] == "use" for t in fresh) >= 24
    assert study.jobs(fresh) == study.jobs(
        [("unknown", p, q, ()) for g, p, q, label in fresh]
    )
    assert sum(j[-1][0] == "current" for j in study.jobs(fresh)) == len(fresh) // 2
    assert len(study.suite("regression")) == 60
    with pytest.raises(ValueError):
        study.audit([], study.protocol("fresh"))


def test_malformed_observation_or_hidden_tool_write_is_not_scored():
    lock = study.protocol("dev")
    rows = []
    for i, p, q, arms in study.jobs(study.suite("dev")):
        rows.append(
            dict(
                case=i,
                rows=[
                    dict(
                        arm=a,
                        rankings=[],
                        result=dict(
                            status="clarify",
                            arm="adaptive",
                            selected=[],
                            published=[],
                            calls=[],
                            model=0,
                            tokens=0,
                            facts=[],
                            route="clarify",
                        ),
                    )
                    for a in arms
                ],
            )
        )
    summary = study.audit(rows, lock)
    assert summary["accepted"] is False and summary["arms"]["current"]["recall"] == 0
    with pytest.raises(ValueError):
        study.audit(list(reversed(rows)), lock)
    with pytest.raises(ValueError):
        study.audit(rows, dict(lock, min_use=0))
    rows[0]["rows"][0]["result"]["calls"] = ["checkout"]
    with pytest.raises(ValueError):
        study.audit(rows, lock)
