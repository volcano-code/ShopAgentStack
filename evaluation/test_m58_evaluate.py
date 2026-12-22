import pytest


def test_rejects_incomplete_selection_and_fabricated_pass():
    from experiments.m58.evaluate import audit, score

    assert "sources" in score(
        dict(
            ids=[],
            route="model",
            calls=[],
            replay=True,
            complete=True,
            known=True,
            usage=1,
            tokens=1,
            readonly=True,
            answer=True,
        ),
        "model",
        [20],
    )
    with pytest.raises(ValueError):
        audit([], [[("test", "model", [20])]])


def test_bad_checkpoint_or_false_confirmation_is_not_a_pass():
    from experiments.m58.restart import validate

    with pytest.raises(ValueError):
        validate(
            dict(interrupted=True, route="resume", model_calls=1, reads=2, answers=1)
        )


def test_refund_replay_only_for_explicit_new_demo():
    from tools.shop_e2e.m54_refund import disposable

    assert disposable("m58-demo", {"local_planner": True, "local_shopping": True})
    assert not disposable("m58-demo", {"local_planner": True})


def test_unreviewed_cards_cannot_be_certified(tmp_path):
    from experiments.m58.report import review_sheet
    import json

    path = tmp_path / "reviews.json"
    row = dict(id="test", answer=None, evidence=True, parameters=True)
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError):
        review_sheet(["test"], path)
    path.write_text(json.dumps([dict(row, answer=False)]))
    assert review_sheet(["test"], path)["answer"] == 0
