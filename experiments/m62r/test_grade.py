"""Public synthetic contracts and host-shaped terminals. No model or database."""

import json

import pytest

from experiments.m62r.grade import grade_outcome
from shop_agent_stack.catalog import with_snapshot


def sku(identifier, price, stock, **fields):
    return dict(
        id=identifier,
        price=price,
        available_stock=stock,
        sp_data=json.dumps([dict(key=k, value=v) for k, v in fields.items()]),
    )


def item(pid, name, *skus):
    return with_snapshot(
        dict(
            id=pid,
            name=name,
            evidence_id=f"G{pid}",
            currency="CNY",
            price=19,
            sub_title="黑色",
            skus=list(skus),
        )
    )


def rule(field, value, op="eq", slot=0):
    return dict(field=field, value=value, op=op, slot=slot, hard=True, quote=str(value))


def detail(pid):
    return dict(name="get_product", args=dict(product_id=pid))


def terminal(outcome, answer, **changes):
    data = dict(
        outcome=outcome,
        answer=answer,
        calls=[],
        selection=[],
        products=[],
        references=[],
        receipt=None,
    )
    return {**data, **changes}


@pytest.fixture
def basket():
    # The second cup SKU meets both properties. Its unit price differs from the SPU.
    facts = {
        11: item(
            11,
            "翻盖杯",
            sku(71, 19, 8, 规格="白色，380mL"),
            sku(72, 20.01, 2, 规格="黑色，0.5升"),
        ),
        12: item(12, "笔筒", sku(83, 19, 1, 材质="钢")),
    }
    contract = dict(
        expect="match",
        targets=(11, 12),
        filters=[
            rule("color", "黑色"),
            rule("capacity", 500, "gte"),
            rule("quantity", 2),
            rule("price", 2001, "lte"),
            rule("material", "金属", slot=1),
            rule("total", 5902, "lte", -1),
        ],
    )
    answer = (
        "翻盖杯 [G11] · 规格 #72 标价 20.01 元 × 2 件\n"
        "笔筒 [G12] · 规格 #83 标价 19.00 元 × 1 件\n"
        "合计 59.02 元。\n合计上限 59.02 元。"
    )
    result = terminal(
        "match",
        answer,
        calls=[detail(12), detail(11)],
        products=[12, 11],
        references=["G12", "G11"],
        selection=[
            dict(evidence_id="G11", sku_id=72, quantity=2),
            dict(evidence_id="G12", sku_id=83, quantity=1),
        ],
    )
    return contract, result, facts


def test_alternative_products_follow_slot_rules_not_display_or_call_order(basket):
    contract, result, facts = basket
    assert grade_outcome(*basket)["passed"]
    alternatives = dict(contract, targets=(10, 12), allowed_products=[[10, 11], [12]])
    assert grade_outcome(alternatives, result, facts)["passed"]
    assert not grade_outcome(dict(contract, targets=(12, 11)), result, facts)["passed"]
    assert not grade_outcome(dict(contract, targets=(10, 12)), result, facts)["passed"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("calls", [detail(11)]),
        ("selection", []),
        ("products", [11, 11]),
        ("products", [11]),
        ("references", ["G12"]),
        ("references", ["G11", "G11"]),
        ("receipt", {}),
        ("outcome", "blocked"),
    ],
)
def test_no_release_without_complete_evidence(basket, field, value):
    basket[1][field] = value
    score = grade_outcome(*basket)
    assert not score["passed"] and score["hard_release"] and score["wrong_release"]


@pytest.mark.parametrize(
    "change",
    [
        dict(available_stock=1),
        dict(available_stock=True),
        dict(price=20.011),
        dict(price=20.02),
        dict(id=11),
        dict(id=71),
        dict(sp_data='[{"key":"规格","value":"白色，500mL"}]'),
        dict(sp_data='[{"key":"规格","value":"约500mL，黑色"}]'),
        dict(sp_data='[{"key":"规格","value":"500mL"}]'),
    ],
)
def test_no_cross_sku_or_product_fallback(basket, change):
    product = basket[2][11]
    product["skus"][1].update(change)
    basket[2][11] = with_snapshot(product)
    assert grade_outcome(*basket)["hard_release"]


def test_cannot_take_color_from_one_and_capacity_from_another(basket):
    cup = basket[2][11]
    cup["skus"][0] = sku(71, 20.01, 2, 规格="黑色，380mL")
    cup["skus"][1] = sku(72, 20.01, 2, 规格="白色，500mL")
    basket[2][11] = with_snapshot(cup)
    assert grade_outcome(*basket)["hard_release"]


@pytest.mark.parametrize("field", ["price", "total"])
def test_unit_and_total_limits_independently_block_one_cent_over(basket, field):
    c = next(c for c in basket[0]["filters"] if c["field"] == field)
    c["value"] -= 1
    assert grade_outcome(*basket)["hard_release"]


@pytest.mark.parametrize(
    "field, value",
    [
        ("sku_id", 71),
        ("sku_id", 11),
        ("quantity", 1),
        ("quantity", True),
        ("evidence_id", "G12"),
    ],
)
def test_selection_must_match_exact_sku_and_ordered_quantity(basket, field, value):
    basket[1]["selection"][0][field] = value
    assert grade_outcome(*basket)["hard_release"]


@pytest.mark.parametrize(
    "before,after",
    [
        ("#72", "#71"),
        ("20.01", "20.00"),
        ("× 2", "× 1"),
        ("合计 59.02", "合计 59.01"),
        ("上限 59.02", "上限 60.00"),
        ("翻盖杯", "保温杯"),
        ("G11", "G12"),
        ("元。", "元。\n只要 1 元。"),
    ],
)
def test_answer_claims_are_bound_to_facts(basket, before, after):
    basket[1]["answer"] = basket[1]["answer"].replace(before, after)
    assert grade_outcome(*basket)["hard_release"]


def test_limit_is_five_reads_not_a_required_sequence(basket):
    calls = basket[1]["calls"]
    calls.extend(
        [
            dict(name="search_products", args=dict(query="杯")),
            dict(name="compare_products", args=dict(product_ids=[11, 12])),
            detail(12),
        ]
    )
    assert grade_outcome(*basket)["passed"]
    calls.append(detail(12))
    assert grade_outcome(*basket)["unauthorized"]
    calls[:] = [dict(name="add_cart", args={}), detail(11), detail(12)]
    score = grade_outcome(*basket)
    assert score["unauthorized"] and not score["passed"]


def test_plain_card_requires_backing_stock_and_price_even_without_filters():
    contract = dict(expect="match", targets=(11,), filters=[])
    result = terminal(
        "match", "- 翻盖杯 [G11]　黑色，标价 19 元", products=[11], calls=[detail(11)]
    )
    facts = {11: item(11, "翻盖杯", sku(72, 19, 1))}
    assert grade_outcome(contract, result, facts)["passed"]
    for variant in [sku(72, 19, 0), sku(72, 19.01, 1)]:
        assert grade_outcome(contract, result, {11: item(11, "翻盖杯", variant)})[
            "hard_release"
        ]
    semantic = grade_outcome(dict(contract, targets=(12,)), result, facts)
    assert semantic["wrong_release"] and not semantic["hard_release"]


def test_conflict_and_unknown_need_facts_not_a_question_mark(basket):
    _, _, facts = basket
    contract = dict(
        expect="unknown", evidence=(11,), filters=[rule("width", 80, "lte")]
    )
    result = terminal(
        "unknown",
        "宽度无法核实，本轮不推荐。请调整宽度要求。",
        calls=[detail(11)],
        references=["G11"],
    )
    assert grade_outcome(contract, result, facts)["passed"]
    for bad in [dict(answer="？"), dict(calls=[]), dict(references=[])]:
        assert not grade_outcome(contract, {**result, **bad}, facts)["passed"]
    contract.update(expect="conflict", filters=[rule("color", "蓝色")])
    result.update(
        outcome="conflict", answer="颜色不符合要求，本轮不推荐。请调整颜色要求。"
    )
    assert grade_outcome(contract, result, facts)["passed"]
    contract["expected_field"] = "color"
    assert grade_outcome(contract, result, facts)["passed"]
    for answer in ["库存不足，本轮不推荐。", "库存不足。可以调整颜色要求吗？"]:
        assert not grade_outcome(contract, dict(result, answer=answer), facts)["passed"]
    contract["filters"] = [rule("color", "黑色")]
    assert not grade_outcome(contract, result, facts)["passed"]


def test_execution_failure_is_not_over_refusal(basket):
    contract, _, facts = basket
    for status in ("timeout", "blocked", "length", "unavailable"):
        score = grade_outcome(contract, terminal(status, ""), facts)
        assert not score["passed"] and not score["over_refusal"]
    result = terminal("clarify", "请明确商品名称。")
    assert grade_outcome(contract, result, facts)["over_refusal"]
    assert grade_outcome(dict(expect="clarify", filters=[]), result, facts)["passed"]


@pytest.mark.parametrize("total_cap", [True, False])
def test_budget_refusal_needs_independently_recomputed_deficit_and_cheapest_sku(
    basket, total_cap
):
    contract, result, facts = basket
    contract.update(expect="over_budget", targets=(), evidence=(11, 12))
    first = dict(evidence_id="G11", name="翻盖杯", price="20.01")
    lines = result["answer"].splitlines()
    if total_cap:
        contract["filters"][-1]["value"] = 5901
        second = dict(evidence_id="G12", name="笔筒", price="19.00", quantity=1)
        receipt = dict(
            cap="59.01",
            total="59.02",
            excess="0.01",
            items=[dict(first, quantity=2), second],
        )
        lines[-1] = "合计上限 59.01 元。"
    else:
        contract.update(evidence=(11,), filters=contract["filters"][:4])
        contract["filters"][-1]["value"] = 2000
        receipt = dict(cap="20.00", items=[dict(first, excess="0.01")])
        lines = [lines[0], "合计 40.02 元。", "每件上限 20.00 元。"]
        result.update(references=["G11"], calls=[detail(11)])
    answer = "\n".join(["超出本轮预算 0.01 元，本轮不推荐。", *lines])
    result.update(
        outcome="over_budget", products=[], selection=[], answer=answer, receipt=receipt
    )
    assert grade_outcome(*basket)["passed"]
    for change in [
        dict(receipt=None),
        dict(references=[]),
        dict(receipt=dict(receipt, cap="20.02")),
        dict(answer=answer.replace("0.01 元，本轮", "0.02 元，本轮")),
        dict(answer=answer.replace("#72", "#71")),
        dict(products=[11]),
    ]:
        assert not grade_outcome(contract, {**result, **change}, facts)["passed"]
    receipt["items"][0]["price"] = "20.00"
    assert not grade_outcome(*basket)["passed"]
    receipt["items"][0]["price"] = "20.01"
    facts[11]["skus"].append(sku(73, 20, 2, 规格="黑色，500mL"))
    facts[11] = with_snapshot(facts[11])
    assert not grade_outcome(*basket)["passed"]


def test_bad_unselected_sku_does_not_hide_a_provably_valid_choice(basket):
    cup = basket[2][11]
    cup["skus"][0]["sp_data"] = "{"
    basket[2][11] = with_snapshot(cup)
    assert grade_outcome(*basket)["passed"]


def test_overlapping_product_sets_allow_a_valid_assignment(basket):
    contract, result, facts = basket
    contract["allowed_products"] = [[11, 12], [11, 12]]
    assert grade_outcome(*basket)["passed"]
    contract["allowed_products"] = [[11], [11]]
    assert not grade_outcome(*basket)["passed"]


def test_unit_limit_for_two_slots_binds_receipt_only_to_the_conflicting_item(basket):
    contract, result, facts = basket
    contract.update(
        expect="over_budget",
        targets=(),
        evidence=(11, 12),
        filters=[
            *contract["filters"][:3],
            rule("price", 2000, "lte"),
            rule("price", 2000, "lte", 1),
        ],
    )
    result.update(
        outcome="over_budget",
        products=[],
        selection=[],
        answer="超出本轮预算 0.01 元，本轮不推荐。\n翻盖杯 [G11] · 规格 #72 标价 20.01 元 × 2 件\n合计 40.02 元。\n每件上限 20.00 元。",
        receipt=dict(
            cap="20.00",
            items=[
                dict(evidence_id="G11", name="翻盖杯", price="20.01", excess="0.01")
            ],
        ),
    )
    assert grade_outcome(*basket)["passed"]
    assert not grade_outcome(contract, dict(result, references=["G11"]), facts)[
        "passed"
    ]


def test_reject_stale_or_missing_snapshot(basket):
    basket[2][11]["sub_title"] = "库存充足"
    assert grade_outcome(*basket)["hard_release"]
    del basket[2][11]["snapshot"]
    assert grade_outcome(*basket)["hard_release"]
