import pytest
from shop_agent_stack import local_shop, product_recall as pr
from shop_agent_stack.product_choices import Basket, alternatives, signal
from experiments.m62.protocol import environment
from . import selector


def slate(*items, hints=("外套",)):
    return dict(
        eligible=True,
        ambiguous=True,
        groups=[dict(allowed=list(ids), hints=list(hints)) for ids in items],
    )


def test_one_of_a_whole_basket():
    f = slate([10041, 10042], [10041, 10043])
    assert alternatives([(1, 2), (1, 3)]) == ((1, 3), (2, 1), (2, 3))
    assert selector.select(f, "A") == (10041, 10043)
    assert selector.select(f, "B", "C") == (10042, 10043)
    assert selector.select(f, "C", "?") == ()
    for invalid in ["D", "a", "A,B", "", "AB", "?A", "A, B"]:
        with pytest.raises(ValueError):
            selector.select(f, "B", invalid)


def test_routing_and_abstention():
    f = slate([10041], [10043])
    assert not selector.requested(f, "B")
    assert selector.requested(f, "C")
    assert selector.select(f, "B") == (10041, 10043)
    f = slate([10001, 10002], hints=())
    assert not selector.requested(f, "B")
    assert selector.select(f, "B") == (10001,)
    assert not selector.requested(dict(f, eligible=False), "C")
    assert not selector.requested(slate([10001], [10001, 10002]), "B")
    with pytest.raises(ValueError):
        selector.select(f, "A", "A")


def test_public_terms_only():
    assert signal("邮箱秘密13712345678抽气外套") == ("抽气", "外套")
    assert not signal("姓名秘密")
    with pytest.raises(ValueError):
        Basket(((("私人数据",), (0,)),)).render()
    assert "B 晨白" in Basket((((), (0, 1)),), "BA").render()


@pytest.mark.asyncio
async def test_uncertain_single_legal_combination_needs_no_model():
    names = list(pr.TITLES[:5])

    async def lookup(q):
        return dict(
            version="a" * 64,
            ranked=names,
            dense=names,
            lexical=names,
            fused=names,
            scores=[0.4, 0.2, 0.1, 0.08, 0.01],
            cosine=[0.51, 0.50, 0.4, 0.3, 0.2],
        )

    async def ask(*args):
        pytest.fail("only one allowed item")

    with environment():
        d = await pr.select(
            "在家喝热可可",
            [],
            local_shop.CUES,
            ask,
            lookup=lookup,
            selector="restricted",
        )
        assert d.targets == (0,)


@pytest.mark.asyncio
async def test_no_data_or_model_fallback(monkeypatch):
    async def bad(*args):
        raise ValueError("no model")

    monkeypatch.setattr(local_shop, "complete", bad)
    result = await selector.generate(((("外套",), (10029,)),), "A", False, 90)
    assert result["status"] == "unavailable" and result["prompt"] is None
