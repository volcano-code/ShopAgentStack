"""Scoped product requirements, independent of retrieval and SKU evidence."""

import pytest

from shop_agent_stack.product_constraints import (
    Constraint,
    NeedClarification,
    parse_constraints,
    strip_constraints,
)


def test_color_strength_and_units():
    (c,) = parse_constraints("只要黑色的金属笔筒")
    assert (c.slot, c.field, c.value, c.hard) == (0, "color", "黑色", True)
    assert not parse_constraints("黑色优先，白色也行")[0].hard
    assert parse_constraints("容量至少0.5升")[0].value == 500
    assert parse_constraints("总预算100.01元")[0].value == 10001


@pytest.mark.parametrize(
    "query,field,op,value",
    [
        ("不要红色", "color", "exclude", "红色"),
        ("只要奶油白色", "color", "eq", "奶油白"),
        ("浅灰", "color", "eq", "浅灰色"),
        ("石墨灰", "color", "eq", "石墨灰"),
        ("材质必须是玻璃", "material", "eq", "玻璃"),
        ("不要塑料", "material", "exclude", "塑料"),
        ("只要棉质的", "material", "eq", "棉"),
        ("不锈钢材质", "material", "eq", "不锈钢"),
        ("容量至少 0.5 L", "capacity", "gte", 500),
        ("800毫升以内", "capacity", "lte", 800),
        ("500mL", "capacity", "eq", 500),
        ("长度1.2米", "length", "eq", 1200),
        ("宽不超过15厘米", "width", "lte", 150),
        ("高度100mm以上", "height", "gte", 100),
        ("预算34.99元", "price", "lte", 3499),
        ("每件不要超过100元", "price", "lte", 10000),
        ("单价至少35元", "price", "gte", 3500),
        ("两件", "quantity", "eq", 2),
        ("2个", "quantity", "eq", 2),
    ],
)
def test_evidence_quotes_preserve_the_request(query, field, op, value):
    assert parse_constraints(query) == (Constraint(0, field, op, value, True, query),)


def test_bounds_keep_both_ends():
    assert parse_constraints("容量0.3至0.5升") == (
        Constraint(0, "capacity", "gte", 300, True, "容量0.3至0.5升"),
        Constraint(0, "capacity", "lte", 500, True, "容量0.3至0.5升"),
    )


def test_soft_fallback_does_not_become_a_required_color():
    assert [(c.value, c.hard) for c in parse_constraints("黑色优先，白色也行")] == [
        ("黑色", False),
        ("白色", False),
    ]


def test_pair_assigns_attributes_and_expands_each_price():
    result = parse_constraints("奶油白的金属笔筒和浅灰色的绒面首饰盘，每件不超过45元")
    assert [(c.slot, c.field, c.value) for c in result] == [
        (0, "color", "奶油白"),
        (1, "color", "浅灰色"),
        (0, "price", 4500),
        (1, "price", 4500),
    ]


def test_basket_does_not_double_count_a_pair():
    assert parse_constraints("笔筒和首饰盘，两件合计80元") == (
        Constraint(-1, "total", "lte", 8000, True, "两件合计80元"),
    )
    assert [
        (c.slot, c.field, c.value)
        for c in parse_constraints("两件金属笔筒，总预算70元")
    ] == [
        (0, "quantity", 2),
        (-1, "total", 7000),
    ]


def test_selecting_only_second_drops_first_and_renumbers():
    previous = parse_constraints("黑色笔筒和红色首饰盘，合计100元")
    assert [(c.slot, c.value) for c in parse_constraints("只买第二款", previous)] == [
        (0, "红色"),
        (-1, 10000),
    ]


def test_updates_are_field_scoped_and_do_not_mutate_the_previous_turn():
    previous = parse_constraints("只要黑色的金属笔筒，预算35元")
    assert [c.value for c in parse_constraints("改成白色", previous)] == ["白色", 3500]
    assert [c.value for c in parse_constraints("本次颜色不限", previous)] == [3500]
    assert [c.value for c in previous] == ["黑色", 3500]
    assert not parse_constraints("给别人买", previous)
    assert not parse_constraints("改买运动水瓶", previous)


@pytest.mark.parametrize(
    "query",
    [
        "预算35",
        "500",
        "容量500",
        "预算35.001元",
        "低于100元",
        "约80元",
        "宽20",
        "高度100ml",
        "长度0.5mm",
        "容量500-300ml",
        "3英寸",
        "0件",
        "笔筒和首饰盘预算100元",
        "单价-30元",
        "只要黑色，不要黑色",
        "只要湖蓝色的笔筒",
        "材质必须是某某",
        "两件合计",
        "笔筒，预算三十元",
    ],
)
def test_ambiguous_or_unrepresentable_limits_stop(query):
    with pytest.raises(NeedClarification):
        parse_constraints(query)


@pytest.mark.parametrize(
    "query,clean",
    [
        ("只要黑色的金属笔筒", "金属笔筒"),
        ("找个绒面首饰盘，预算44.99元", "找个绒面首饰盘"),
        ("容量至少500mL的不锈钢保温杯", "不锈钢保温杯"),
        ("只要玻璃的油壶", "油壶"),
        ("陶瓷饭碗和玻璃油壶，两件合计67元", "陶瓷饭碗和玻璃油壶"),
        ("透明鞋盒和木质衣架", "透明鞋盒和木质衣架"),
        ("请下单黑色的金属笔筒，电话12345678901", "请下单金属笔筒，电话12345678901"),
        ("订单123456，预算35元", "订单123456"),
        ("找个笔筒，预算35.001元", "找个笔筒，预算35.001元"),
    ],
)
def test_only_complete_phrases_leave_the_retrieval_query(query, clean):
    assert strip_constraints(query) == clean


def test_first_product_only_and_basket_limit():
    result = parse_constraints("只要黑色的金属笔筒和绒面首饰盘合计不超过79.99元")
    assert [(c.slot, c.field, c.value) for c in result] == [
        (0, "color", "黑色"),
        (-1, "total", 7999),
    ]
    assert (
        strip_constraints("金属笔筒和绒面首饰盘两件合计80元") == "金属笔筒和绒面首饰盘"
    )


def test_price_and_color_corrections():
    old = parse_constraints("黑色金属笔筒每件不超过35元")
    new = parse_constraints("改成奶油白", old)
    assert [c.value for c in parse_constraints("它的预算只有70元", new)] == [
        "奶油白",
        7000,
    ]


@pytest.mark.parametrize(
    "text",
    ["帮我选一个能装鞋的盒子", "用什么收纳耳钉和戒指", "比较玻璃油壶和陶瓷饭碗的价格"],
)
def test_ordinary_needs_are_unchanged(text):
    assert not parse_constraints(text)
    assert strip_constraints(text) == text


def test_public_names_survive_with_or_without_spaces():
    from shop_agent_stack.fixture_routes import TITLES

    for title in TITLES:
        for q in (title, title.replace(" ", "")):
            assert not parse_constraints(q), q
            assert strip_constraints(q) == q


@pytest.mark.parametrize(
    "q",
    [
        "帮我查查电子秤和收纳鞋用的盒子，两个都想看",
        "在家里播种，希望用有透明盖的分格容器观察小苗",
        "比较这两件，哪一个适合我",
        "它的价格",
    ],
)
def test_do_not_infer_required_quantity_or_color_from_references(q):
    assert not parse_constraints(q)
    assert strip_constraints(q) == q


@pytest.mark.parametrize(
    "q",
    [
        "只要橄榄绿色的笔筒",
        "粉红色的笔筒",
        "只要藏青的笔筒",
        "总价50-80元",
        "总价50元，合计80元",
        "预算80元左右",
        "容量五百毫升",
        "高十厘米",
        "预算- 20元",
        "不要超过-20元",
        "每件50元到100升",
        "单价35.000元",
        "预算35元到",
        "长度1米左右",
        "笔筒两件预算80元",
        "键盘和笔筒，预算100元",
        "不要超过50元，至少80元",
        "两件不同款的笔筒",
        "两件都用来擦手和擦脸",
    ],
)
def test_never_keep_only_the_parseable_part_of_a_limit(q):
    with pytest.raises(NeedClarification):
        parse_constraints(q)


def test_postposed_quantity_is_counted_once_for_one_product():
    result = parse_constraints("金属笔筒两件合计70元")
    assert [(c.slot, c.field, c.value) for c in result] == [
        (0, "quantity", 2),
        (-1, "total", 7000),
    ]


def test_joint_use_has_only_one_budget():
    assert parse_constraints("能装饭菜和水果的盒子，预算100元") == (
        Constraint(0, "price", "lte", 10000, True, "预算100元"),
    )


def test_pair_explicitly_shares_a_requirement():
    result = parse_constraints("键盘和鼠标都要黑色")
    assert [(c.slot, c.value) for c in result] == [(0, "黑色"), (1, "黑色")]


@pytest.mark.parametrize("intent", ["不想要", "不能是", "不是", "不接受"])
def test_negative_attribute_is_not_a_positive_requirement(intent):
    (c,) = parse_constraints("金属笔筒，" + intent + "黑色")
    assert (c.op, c.value) == ("exclude", "黑色")


@pytest.mark.parametrize(
    "q",
    [
        "只要宝蓝的笔筒",
        "只要深红的水杯",
        "不要浅蓝的保温杯",
        "不要黑色或红色",
        "只要蓝色或红色",
    ],
)
def test_unrecognised_shades_or_disjunctions_are_not_partial_matches(q):
    with pytest.raises(NeedClarification):
        parse_constraints(q)


@pytest.mark.parametrize(
    "q,op,value,clean",
    [
        ("只要塑料笔筒", "eq", "塑料", "笔筒"),
        ("不要金属水瓶", "exclude", "金属", "水瓶"),
        ("只要玻璃材质的保温杯", "eq", "玻璃", "保温杯"),
        ("保温杯，材质要不锈钢", "eq", "不锈钢", "保温杯"),
    ],
)
def test_explicit_material_qualifies_the_generic_product(q, op, value, clean):
    (c,) = parse_constraints(q)
    assert (c.field, c.op, c.value) == ("material", op, value)
    assert strip_constraints(q) == clean


@pytest.mark.parametrize(
    "q", ["在书桌上裁纸", "用来夹纸的工具", "金属笔筒和玻璃油壶", "只要金属笔筒"]
)
def test_material_nouns_inside_needs_and_titles_are_not_specifications(q):
    assert not parse_constraints(q)
    assert strip_constraints(q) == q


def test_unambiguous_relaxation_clears_the_entire_budget():
    old = parse_constraints("两件笔筒每件不超过50元，总预算80元")
    assert [(c.field, c.value) for c in parse_constraints("预算不限", old)] == [
        ("quantity", 2)
    ]
