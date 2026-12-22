import pytest
from shop_agent_stack.product_budget import within_budget, choose_basket
from shop_agent_stack.product_evidence import Verdict


def sku(i, price, stock=2):
    return Verdict("match", i, price, (), stock)


def test_exact_100_and_over_by_cent():
    pair = [(sku(1, 3500), 1), (sku(2, 6500), 1)]
    assert within_budget(pair, 10000)
    assert not within_budget(pair, 9999)


def test_duplicate_sku_stock():
    v = sku(1, 345, 3)
    assert within_budget([(v, 1), (v, 2)], 1035)
    assert not within_budget([(v, 2), (v, 2)], None)
    assert not within_budget([(v, 1), (sku(1, 346, 3), 1)], None)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "1"])
def test_bad_quantity(bad):
    assert not within_budget([(sku(1, 99), bad)], None)


def test_partial_match():
    assert not within_budget([], None)
    for s in ["unknown", "conflict"]:
        assert not within_budget([(sku(1, 1), 1), (Verdict(s), 1)], 1000)
    assert not choose_basket([(sku(1, 1),), ()], [1, 1], None)


def test_sku_price_differs():
    groups = [(sku(1, 4000), sku(2, 3500)), (sku(3, 6500),)]
    assert choose_basket(groups, [1, 1], 10000) == [
        (groups[0][1], 1),
        (groups[1][0], 1),
    ]
    assert not choose_basket(groups, [1, 1], 9999)
    assert not choose_basket(groups, [2, 1], 13000)
