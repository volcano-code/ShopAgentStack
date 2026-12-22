import pytest
from .live import check


def test_refusal_does_not_publish_a_recommendation():
    row = dict(
        ids=[],
        calls=[],
        answer="请提供商品名称",
        receipts=[],
        complete=True,
        replay=True,
        readonly=True,
        model_calls=0,
    )
    check(row, ())
    for corrupt in [
        dict(ids=[10048]),
        dict(receipts=[{}]),
        dict(readonly=False),
        dict(calls=["search_products"]),
        dict(replay=False),
    ]:
        with pytest.raises(ValueError):
            check(dict(row, **corrupt), ())
