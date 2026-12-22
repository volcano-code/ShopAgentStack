"""Offline regressions for packaging, switched requests and retrieval vetoes."""

import pytest

from shop_agent_stack import local_shop, product_ranking, product_recall as recall
from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.product_constraints import parse_constraints
from shop_agent_stack.product_evidence import check_product
from test_m61_evidence import product, sku
from test_m61_runtime import shop  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("count", ["三", "3", "四", "4"])
async def test_pack_is_checked_without_multiplying_the_basket(shop, count):  # noqa: F811
    row = product(sku(42, 1, 25), sub_title="0.5 mm，黑色墨水，3 支装")
    shop.rows = {
        10042: with_snapshot(
            dict(row, id=10042, name="顺写 中性笔套装", evidence_id="G10042", price=25)
        )
    }
    events = await shop.run(f"要{count}支装的中性笔，合计30元")
    if count in ("三", "3"):
        assert events["product_sources"]["selection"] == [
            dict(evidence_id="G10042", sku_id=42, quantity=1)
        ]
    else:
        assert "product_sources" not in events
        assert events["constraint_check"]["reason_code"] == "conflict_pack_size"


def test_pack_must_belong_to_the_selected_sku():
    q = "开会记笔记想买带笔夹的细尖书写工具，希望是三支装"
    rules = parse_constraints(q)
    assert [(c.field, c.value, c.hard) for c in rules] == [("pack_size", "3支", True)]
    a = sku(41, 1, 25, 规格="4支装")
    b = sku(42, 1, 31, 规格="三支装")
    assert check_product(product(a, b), rules).sku_id == 42
    assert (
        check_product(product(a, b), parse_constraints(q + "，预算30元")).status
        == "conflict"
    )
    assert (
        check_product(product(a, sku(42), sub_title="3支装"), rules).status == "unknown"
    )
    assert check_product(product(sku(42, 规格="3只装")), rules).status == "conflict"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["给我", "换成", "改买"])
async def test_rejected_quantity_does_not_move_to_replacement(shop, change):  # noqa: F811
    name = "旅枕 U 形旅行枕"
    shop.rows = {
        1: with_snapshot(dict(shop.rows[1], name=name, price=79, skus=[sku(price=79)]))
    }
    events = await shop.run(f"不要两件立体遮光眼罩，{change}U形旅行枕，合计80元")
    assert events["product_sources"]["selection"][0]["quantity"] == 1
    assert "合计 79.00 元" in events["assistant"]["text"]
    events = await shop.run(f"不要两件立体遮光眼罩，{change}三件U形旅行枕，合计80元")
    assert "product_sources" not in events


@pytest.mark.parametrize("only", ["只用来", "仅用于", "只能用来", "只可以", "只供"])
def test_charge_only_interface_cannot_drive_hdmi(only):
    query = f"USB-C接口{only}充电，想买HDMI扩展坞"
    assert not recall.split(query, [], local_shop.CUES)[0]
    assert (
        len(
            recall.split(
                "USB-C支持视频输出，想买HDMI扩展坞和USB-C数据线", [], local_shop.CUES
            )[0]
        )
        == 2
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,body,positive,negative",
    [
        ("换季 衣物压缩袋", "衣物压缩", "衣物抽气存放", "我想买抽气筒给外套收纳"),
        ("轻容 折叠洗衣篮", "折叠收纳衣物", "装衣物的可折叠洗衣篮", "能折叠衣物的板子"),
        ("轻容 折叠洗衣篮", "折叠收纳衣物", "装衣物的可折叠洗衣篮", "能折叠衣物的工具"),
        ("晚安 立体遮光眼罩", "眼窝遮光", "保护眼窝挡光用", "保护眼睛挡光用的窗帘"),
    ],
)
async def test_calibration_preserves_the_requested_object(
    monkeypatch, name, body, positive, negative
):
    names = [name, "叠序 带盖收纳盒", "平域 桌面软垫", "滴澄 玻璃油壶", "素日 陶瓷饭碗"]
    docs = {n: n for n in names}
    docs[name] += body
    monkeypatch.setattr(product_ranking, "_documents", lambda _: docs)
    row = dict(
        version="0" * 64,
        dense=names,
        ranked=names,
        lexical=names,
        fused=names,
        cosine=[0.65, 0.6, 0.52, 0.4, 0.38],
        scores=[0.07, 0.03, 0.02, 0.01, 0.005],
    )

    async def lookup(_):
        return row

    for text, ok in ((positive, True), (negative, False)):
        decision = await recall.select(
            text, [], local_shop.CUES, None, lookup=lookup, selector="deterministic"
        )
        assert decision.targets == ((recall.TITLES.index(name),) if ok else ())


@pytest.mark.parametrize("purpose", ["饭菜", "鞋", "茶叶", "电脑"])
@pytest.mark.parametrize("unit", ["个", "件", "只"])
def test_packing_verb_is_not_the_pack_size(purpose, unit):
    from shop_agent_stack.product_constraints import strip_constraints

    text = f"想买一{unit}装{purpose}的盒子"
    assert not parse_constraints(text)
    assert strip_constraints(text) == text
    assert parse_constraints("要一个装的盒子")[0].value == "1个"


def test_containers_for_two_purposes():
    from shop_agent_stack.product_constraints import strip_constraints

    text = "分别给我一个装饭菜的和一个装鞋的"
    assert not parse_constraints(text)
    assert strip_constraints(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "只要四支中性笔，合计100元",
        "要一支中性笔",
        "只买3支中性笔",
        "要四支一装的中性笔，合计100元",
        "我要双份U形旅行枕，合计80元",
        "眼罩和U形旅行枕各要双份，合计120元",
        "两颗U形旅行枕",
        "要双倍的笔筒",
    ],
)
def test_ambiguous_units_must_not_turn_into_sku_counts(text):
    from shop_agent_stack.product_constraints import NeedClarification

    with pytest.raises(NeedClarification):
        parse_constraints(text)


@pytest.mark.parametrize(
    "text",
    [
        "USB-C接口只支持供电，想买HDMI扩展坞接显示器",
        "USB-C接口仅充电，想买扩展坞",
        "电脑不支持视频输出，想买扩展坞",
        "USB-C只供电，不支持输出图像，想买HDMI扩展坞",
    ],
)
def test_do_not_assume_display_compatibility(text):
    from shop_agent_stack import local_shop

    assert not recall.split(text, [], local_shop.CUES)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stock,price,visible", [(0, 45, False), (0, 35, True), (1, 45, True)]
)
async def test_catalogue_price_requires_live_backing_sku(shop, stock, price, visible):  # noqa: F811
    row = product(sku(7201, stock, 35), sku(7202, 1, price), sub_title="圆柱形")
    shop.rows = {10043: row}
    events = await shop.run("我要金属笔筒")
    assert ("product_sources" in events) == visible


def test_layout_word_is_not_a_purchase_count():
    assert not parse_constraints("一排书往两边倒，想挡住它们")
