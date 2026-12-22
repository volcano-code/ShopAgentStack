import pytest


def test_refund_replay_is_scoped_to_opted_in_m56():
    from tools.shop_e2e.m54_refund import disposable

    assert disposable("m54-recovery", {})
    assert disposable("m56-demo", {"local_planner": True})
    assert not disposable("m56-demo", {})
    assert not disposable("demo", {"local_planner": True})


def test_gate_requires_order_and_refuses_malformed_scores():
    from .release import check_row

    with pytest.raises(ValueError):
        check_row(dict(arm="react", plans=[[["product", "order"]]]))
    with pytest.raises(ValueError):
        check_row(dict(arm="fixed", ms=-2, attempts=0, unknown=0, tokens=0, plans=[]))
