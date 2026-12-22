"""M6.2R paired synthetic checks through the host, with no model or live services."""

import pytest

from shop_agent_stack import tools
from shop_agent_stack.catalog import with_snapshot
from test_m61_evidence import product, sku
from test_m61_runtime import shop as runtime_shop  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
def catalog(runtime_shop, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_BASKET", "true")
    runtime_shop.rows = {
        10043: product(
            sku(9041, 2, 36.01, 颜色="黑色", 高="9厘米"),
            sku(9042, 1, 31.50, 颜色="白色", 材质="钢", 高="10厘米"),
            sku(9043, 0, 29.99, 颜色="红色", 材质="钢"),
            sku(10043, 180, 35, 规格="高10厘米，奶油白", 材质="钢"),
            sub_title="高10厘米，奶油白",
            detail_desc="材质：钢",
        ),
        10025: with_snapshot(
            dict(
                id=10025,
                name="拾光 绒面首饰盘",
                evidence_id="G10025",
                price=45,
                currency="CNY",
                skus=[sku(9025, 1, 45, 颜色="浅灰色")],
            )
        ),
    }
    return runtime_shop


@pytest.mark.parametrize(
    "positive,negative,selected,quantity,price,reason",
    [
        ("只要白色的金属笔筒", "只要红色的金属笔筒", 9042, 1, "31.50", "conflict_stock"),
        ("两件黑色的金属笔筒", "三件黑色的金属笔筒", 9041, 2, "36.01", "conflict_stock"),
        (
            "只要黑色的金属笔筒，高9厘米",
            "只要黑色的金属笔筒，高10厘米",
            9041,
            1,
            "36.01",
            "conflict_height",
        ),
        (
            "只要白色的金属笔筒，材质必须是钢",
            "只要黑色的金属笔筒，材质必须是钢",
            9042,
            1,
            "31.50",
            "unknown_material",
        ),
        (
            "金属笔筒每件不超过31.50元",
            "金属笔筒每件不超过31.49元",
            9042,
            1,
            "31.50",
            "over_budget_price",
        ),
        (
            "两件黑色的金属笔筒每件不超过36.01元",
            "两件黑色的金属笔筒每件不超过36元",
            9041,
            2,
            "36.01",
            "over_budget_price",
        ),
        (
            "两件黑色的金属笔筒合计72.02元",
            "两件黑色的金属笔筒合计72.01元",
            9041,
            2,
            "36.01",
            "over_budget_total",
        ),
    ],
    ids=[
        "sold-out-color",
        "quantity",
        "same-sku-height",
        "unknown-material",
        "cheaper-variant",
        "quantity-unit-cap",
        "quantity-total-cap",
    ],
)
async def test_one_change_per_pair(catalog, positive, negative, selected, quantity, price, reason):
    good = await catalog.run(positive)
    assert good["constraint_check"]["reason_code"] == "match_basket"
    assert good["product_sources"] == dict(
        products=[catalog.rows[10043]],
        selection=[dict(evidence_id="G10043", sku_id=selected, quantity=quantity)],
    )
    assert f"规格 #{selected} 标价 {price} 元 × {quantity} 件" in good["assistant"]["text"]
    assert "get_product" in catalog.calls
    assert catalog.task["recent_products"] == [dict(id=10043, name="笔立 金属笔筒")]

    catalog.task = {}  # The control changes only one input, with no prior session state.
    bad = await catalog.run(negative)
    assert bad["constraint_check"]["reason_code"] == reason
    assert bad["constraint_check"]["references"] == ["G10043"]
    assert "product_sources" not in bad and not catalog.task["recent_products"]
    assert "get_product" in catalog.calls
    if reason.startswith("over_budget"):
        receipt = bad["budget_check"]
        assert f"规格 #{selected} 标价 {price} 元 × {quantity} 件" in bad["assistant"]["text"]
        assert receipt["items"][0]["price"] == price
        if reason == "over_budget_total":
            assert receipt == dict(
                cap="72.01",
                total="72.02",
                excess="0.01",
                items=[dict(evidence_id="G10043", name="笔立 金属笔筒", price=price, quantity=2)],
            )
        else:
            assert receipt["items"][0]["excess"] == "0.01"
    else:
        assert "budget_check" not in bad


async def test_dual_slot_exact_vs_one_cent_short(catalog):
    query = "两件黑色的金属笔筒和绒面首饰盘合计"
    good = await catalog.run(query + "117.02元")
    assert good["product_sources"]["selection"] == [
        dict(evidence_id="G10043", sku_id=9041, quantity=2),
        dict(evidence_id="G10025", sku_id=9025, quantity=1),
    ]
    assert "合计 117.02 元" in good["assistant"]["text"]
    catalog.task = {}
    bad = await catalog.run(query + "117.01元")
    assert "product_sources" not in bad and not catalog.task["recent_products"]
    assert bad["constraint_check"]["reason_code"] == "over_budget_total"
    assert bad["budget_check"] == dict(
        cap="117.01",
        total="117.02",
        excess="0.01",
        items=[
            dict(evidence_id="G10043", name="笔立 金属笔筒", price="36.01", quantity=2),
            dict(evidence_id="G10025", name="拾光 绒面首饰盘", price="45.00", quantity=1),
        ],
    )


@pytest.mark.parametrize("change", ["renamed", "withdrawn"])
async def test_current_catalog_must_still_identify_the_product(catalog, change):
    query = "只要黑色的金属笔筒"
    assert "product_sources" in await catalog.run(query)
    if change == "renamed":
        catalog.rows[10043] = with_snapshot(dict(catalog.rows[10043], name="笔立 笔袋"))
    else:
        del catalog.rows[10043]
    changed = await catalog.run(query)
    assert changed["constraint_check"]["reason_code"] == "unknown_availability"
    assert "product_sources" not in changed and not catalog.task["recent_products"]


@pytest.mark.parametrize("change", ["price", "stock", "color", "rename", "unpublish"])
async def test_search_to_detail_change_publishes_nothing(catalog, monkeypatch, change):
    read = tools.call

    async def changed(session, name, args):
        result = await read(session, name, args)
        if name != "get_product":
            return result
        if change == "unpublish":
            raise ValueError("no longer listed")
        row = result["product"]
        original, *other = row["skus"]
        if change == "rename":
            row = dict(row, name="笔立 笔袋")
        else:
            update = dict(
                price=dict(price=36.02),
                stock=dict(available_stock=1),
                color=dict(sp_data=sku(颜色="白色")["sp_data"]),
            )[change]
            row = dict(row, skus=[dict(original, **update), *other])
        return dict(product=with_snapshot(row))

    monkeypatch.setattr(tools, "call", changed)
    with pytest.raises(ValueError):
        await catalog.run("两件黑色的金属笔筒合计72.02元")
    assert "get_product" in catalog.calls
    assert not ({"product_sources", "budget_check", "assistant"} & catalog.events.keys())
    assert catalog.task == {}
