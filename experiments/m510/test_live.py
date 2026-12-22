import pytest
from .live import check


def test_budget_replay_must_match_reference_and_difference():
    card = dict(
        label="!M",
        question="无线鼠标预算60元",
        ids=[],
        calls=["search_products", "get_product"],
        answer="超出本轮预算，每件上限 60.00 元。轻点 无线鼠标 [G10051] 本次查询标价 89.00 元，超出 29.00 元。",
        receipts=[
            dict(
                cap="60.00",
                items=[
                    dict(
                        evidence_id="G10051",
                        name="轻点 无线鼠标",
                        price="89.00",
                        excess="29.00",
                    )
                ],
            )
        ],
        complete=True,
        replay=True,
        readonly=True,
    )
    check(card)
    for edit in (
        dict(ids=[10051]),
        dict(receipts=[]),
        dict(answer=card["answer"].replace("29.00", "30.00")),
        dict(replay=False),
    ):
        with pytest.raises(ValueError):
            check(dict(card, **edit))
