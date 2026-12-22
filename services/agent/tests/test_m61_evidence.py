"""Read-only checks using the ProductQueryService + MCP wire shape."""

import json

import pytest

from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.product_constraints import Constraint, parse_constraints
from shop_agent_stack.product_evidence import Verdict, check_product, matching_skus


def sku(identifier=81, stock=2, price=35, **attributes):
    return dict(
        id=identifier,
        sku_code=f"S-{identifier}",
        price=price,
        available_stock=stock,
        sp_data=json.dumps(
            [dict(key=k, value=v) for k, v in attributes.items()], ensure_ascii=False
        ),
    )


def product(*skus, **extra):
    return with_snapshot(
        dict(
            id=10043,
            evidence_id="G10043",
            name="笔立 金属笔筒",
            price=35,
            currency="CNY",
            skus=list(skus),
            **extra,
        )
    )


def rule(field, value, op="eq", hard=True):
    return Constraint(0, field, op, value, hard, str(value))


@pytest.fixture
def black_empty_white_stocked():
    return product(sku(stock=0, 颜色="黑色"), sku(82, 颜色="白色"))


@pytest.fixture
def missing_color():
    return product(
        sku(规格="直径 8 cm，高 10 cm", 材质="钢"), description="黑色款可能会补货"
    )


@pytest.fixture
def sku_price_differs():
    return product(sku(price=35.01, 颜色="黑色"), sku(82, price=33, 颜色="白色"))


@pytest.fixture
def stale_snapshot():
    item = product(sku())
    item["skus"][0]["price"] = 30
    return item


def test_same_sku_required(black_empty_white_stocked, missing_color):
    hard = parse_constraints("只要黑色的金属笔筒")
    assert check_product(black_empty_white_stocked, hard) == Verdict(
        "conflict", reasons=("stock",)
    )
    assert check_product(missing_color, hard) == Verdict("unknown", reasons=("color",))
    assert (
        check_product(missing_color, (rule("color", "红色", "exclude"),)).status
        == "unknown"
    )


def test_sku_price_and_stock_boundaries(sku_price_differs):
    hard = (rule("color", "黑色"),)
    assert check_product(
        sku_price_differs, hard + (rule("price", 3500, "lte"),)
    ).reasons == ("price",)
    exact = hard + (rule("price", 3501, "lte"), rule("quantity", 2))
    assert check_product(sku_price_differs, exact, 2) == Verdict(
        "match", 81, 3501, (), 2
    )
    assert check_product(sku_price_differs, hard, 3).status == "conflict"


def test_soft_preference_keeps_fallbacks(sku_price_differs, black_empty_white_stocked):
    prefer_black = (rule("color", "黑色", hard=False),)
    prefer_white = (rule("color", "白色", hard=False),)
    assert [v.sku_id for v in matching_skus(sku_price_differs, prefer_white)] == [
        82,
        81,
    ]
    assert [v.sku_id for v in matching_skus(sku_price_differs, prefer_black)] == [
        81,
        82,
    ]
    assert check_product(black_empty_white_stocked, prefer_black).sku_id == 82


def test_snapshot_integrity(stale_snapshot):
    assert check_product(stale_snapshot, ()) == Verdict(
        "unknown", reasons=("snapshot",)
    )
    stale_snapshot.pop("snapshot")
    assert matching_skus(stale_snapshot, ()) == ()


def test_seed_format_and_unit_conversion():
    item = product(
        sku(规格="1.2 L，奶油白，旋盖", 材质="玻璃、不锈钢"),
        sub_title="1.2 L，奶油白，旋盖",
        detail_desc="材质：玻璃、不锈钢\n规格：1.2 L，奶油白，旋盖",
    )
    requested = (
        rule("capacity", 1200, "gte"),
        rule("material", "玻璃"),
        rule("material", "金属"),
        rule("color", "奶油白"),
    )
    assert check_product(item, requested).status == "match"
    assert check_product(item, (rule("capacity", 1201, "gte"),)).status == "conflict"
    assert (
        check_product(item, (rule("material", "不锈钢", "exclude"),)).status
        == "conflict"
    )
    assert check_product(item, (rule("color", "白色"),)).status == "conflict"


@pytest.mark.parametrize(
    ("spec", "field", "expected"),
    [
        ("32 × 22 × 2 cm，原木色", "width", 220),
        ("23 × 15 × 7.5 cm", "height", 75),
        ("直径 8 cm，高 10 cm，奶油白", "height", 100),
        ("长 1.5 m，紫色", "length", 1500),
        ("全长 28 cm，圆柱刷头", "length", 280),
        ("500 mL，旋盖", "capacity", 500),
    ],
)
def test_measurements(spec, field, expected):
    item = product(sku(规格=spec))
    assert check_product(item, (rule(field, expected),)).status == "match"
    assert check_product(item, (rule(field, expected - 1, "lte"),)).status == "conflict"


@pytest.mark.parametrize(
    ("spec", "field", "value"),
    [
        ("适配盆径不超过 20 cm", "width", 200),
        ("金色泵头", "color", "金色"),
        ("约 12 L", "capacity", 12000),
        ("直径 8 cm", "length", 80),
    ],
)
def test_other_or_approximate_properties_are_not_proof(spec, field, value):
    assert (
        check_product(product(sku(规格=spec)), (rule(field, value),)).status
        == "unknown"
    )


def test_single_sku_only_inherits_product_facts():
    requested = (rule("color", "黑色"), rule("material", "玻璃"))
    facts = dict(sub_title="黑色", detail_desc="材质：玻璃")
    assert check_product(product(sku(), **facts), requested).status == "match"
    assert (
        check_product(product(sku(颜色="白色"), **facts), requested).status == "unknown"
    )
    assert (
        check_product(product(sku(), sku(82), **facts), requested).status == "unknown"
    )


def test_no_mixing_skus_or_borrowing_from_subtitle():
    item = product(
        sku(颜色="黑色", 容量="300毫升"),
        sku(82, 颜色="白色", 容量="0.5升"),
        sub_title="黑色",
    )
    assert (
        check_product(item, (rule("color", "黑色"), rule("capacity", 500))).status
        == "conflict"
    )
    assert (
        check_product(
            item, (rule("color", "黑色", "exclude"), rule("capacity", 500))
        ).sku_id
        == 82
    )


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "{}",
        "[{}]",
        '[{"key":"颜色","value":null}]',
        '[{"key":"颜色","value":"黑色"},{"key":"规格","value":"白色"}]',
    ],
)
def test_broken_or_inconsistent_specs_do_not_fall_back(raw):
    item = product({**sku(), "sp_data": raw}, sub_title="黑色")
    assert check_product(item, (rule("color", "黑色"),)).status == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        {"id": True},
        {"id": None},
        {"price": None},
        {"price": False},
        {"price": -1},
        {"price": "NaN"},
        {"price": "1.001"},
        {"available_stock": True},
        {"available_stock": None},
    ],
)
def test_invalid_sku_fields_are_not_sellable(change):
    item = product({**sku(), **change})
    assert check_product(item, ()).status == "unknown"
    assert matching_skus(item, ()) == ()


def test_missing_duplicate_ids_and_invalid_quantity():
    assert check_product(product(), ()).status == "unknown"
    assert check_product(product(sku(), sku()), ()).status == "unknown"
    assert check_product(product(sku()), (), True).status == "unknown"
    assert check_product(product(sku()), (), 0).status == "unknown"


@pytest.mark.parametrize("material", ["未知", "待确认", "玻璃、其他"])
def test_unknown_components_cannot_prove_material_exclusion(material):
    item = product(sku(材质=material))
    assert check_product(item, parse_constraints("不要塑料")).status == "unknown"


@pytest.mark.parametrize(
    ("material", "excluded"),
    [
        ("PP", "塑料"),
        ("钢", "金属"),
        ("不锈钢", "钢"),
        ("棉麻混纺", "棉"),
        ("锦纶", "尼龙"),
    ],
)
def test_material_exclusion_includes_known_members(material, excluded):
    item = product(sku(材质=material))
    assert (
        check_product(item, (rule("material", excluded, "exclude"),)).status
        == "conflict"
    )


def test_unreliable_numeric_evidence():
    requested = (rule("capacity", 500),)
    assert (
        check_product(product(sku(容量="1 L，500 ml")), requested).status == "unknown"
    )
    assert (
        check_product(product(sku(容量="500"), sub_title="500 mL"), requested).status
        == "unknown"
    )


@pytest.mark.parametrize(
    "raw", ["null", '[{"key":"颜色","value":"红色","value":"黑色"}]']
)
def test_invalid_wire_object_cannot_inherit_matching_subtitle(raw):
    item = product({**sku(), "sp_data": raw}, sub_title="黑色")
    assert check_product(item, (rule("color", "黑色"),)).status == "unknown"


def test_scope_must_be_resolved_before_checking_one_slot():
    rules = (rule("color", "黑色"), Constraint(1, "price", "lte", 3500, True, "35元"))
    assert check_product(product(sku(颜色="黑色")), rules) == Verdict(
        "unknown", reasons=("constraint",)
    )


def test_generic_material_cannot_guarantee_absence_of_specific_member():
    assert (
        check_product(
            product(sku(材质="金属")), (rule("material", "钢", "exclude"),)
        ).status
        == "unknown"
    )


@pytest.mark.parametrize(
    "spec,base,q",
    [("颜色:深红色", "黑色", "只要黑色"), ("容量:300", "500mL", "容量500mL")],
)
def test_unparseable_sku_overrides_inherited(spec, base, q):
    p = product(sku(规格=spec), sub_title=base)
    assert check_product(p, parse_constraints(q)).status == "unknown"


@pytest.mark.parametrize(
    "attrs,q",
    [
        ({"容积": "300mL"}, "容量500mL"),
        ({"规格": "约300mL"}, "容量500mL"),
        ({"规格": "材质:玻璃"}, "不要玻璃"),
    ],
)
def test_sku_conflicts_with_inherited(attrs, q):
    assert (
        check_product(
            product(sku(**attrs), sub_title="500mL", detail_desc="材质：钢"),
            parse_constraints(q),
        ).status
        == "unknown"
    )
