import pytest


def test_new_release_refund_replay_requires_explicit_local_demo():
    from tools.shop_e2e.m54_refund import disposable

    assert disposable("m57-clean", {"local_planner": True})
    assert not disposable("m57-clean", {})
    assert not disposable("daily", {"local_planner": True})


def test_independent_review_requires_full_boolean_sheet():
    from tools.shop_quality.m57_review import review

    ids = ["a", "b"]
    rating = dict(id="a", answer=False, evidence=True, parameters=True)
    for invalid in (
        [],
        [rating, rating],
        [rating, dict(rating, id="b", answer=None)],
        [rating, dict(rating, id="c")],
    ):
        with pytest.raises(ValueError):
            review(ids, invalid)
    assert review(ids, [rating, dict(rating, id="b", answer=True)])["answer"] == 1
