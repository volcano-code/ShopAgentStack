import pytest
from .review import adjudicate


def test_review_requires_complete_rationale_and_distinct_role():
    rows = [dict(case=1, turn=1, failed=[]), dict(case=1, turn=2, failed=[])]
    from experiments.m58.evaluate import digest

    sheet = [
        dict(id=digest(r), answer=True, evidence=i == 0, path=True, reason="可核对")
        for i, r in enumerate(rows)
    ]
    result = adjudicate(rows, sheet)
    assert result["passed"] == 0 and result["turns_passed"] == 1
    assert result["disagreements"][0]["turn"] == 2
    for bad in [
        sheet[:1],
        sheet[:1] * 2,
        [sheet[0], dict(sheet[1], reason=" ")],
        [dict(sheet[0], answer=1), sheet[1]],
    ]:
        with pytest.raises(ValueError):
            adjudicate(rows, bad)


def test_human_ratings_are_separate_and_cannot_be_blank(tmp_path):
    import json
    from experiments.m58.report import review_sheet

    path = tmp_path / "human.json"
    vote = dict(id="card", answer=True, evidence=False, parameters=True)
    for bad in [
        [dict(vote, answer=None)],
        [dict(vote, id="other")],
        [],
        [dict(vote, reason="ai")],
    ]:
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            review_sheet(["card"], path)
    path.write_text(json.dumps([vote]))
    assert review_sheet(["card"], path) == dict(answer=1, evidence=0, parameters=1)
