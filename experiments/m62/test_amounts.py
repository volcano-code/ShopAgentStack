import pytest

from experiments.m61.audit import catalog
from .amounts import verify_amounts


@pytest.fixture
def seed():
    return catalog()


def test_comparison_binds_price_and_minimum_to_product(seed):
    answer = (
        "- 留白 点阵笔记本 [G10041]　A5，160 页，灰蓝色，标价 39.0 元\n"
        "- 笔立 金属笔筒 [G10043]　直径 8 cm，高 10 cm，奶油白，标价 35.0 元\n"
        "标价最低的是笔立 金属笔筒 [G10043]。"
    )
    result = dict(products=[10041, 10043], selection=[], answer=answer, receipt=None)
    verify_amounts(seed, result)
    for bad in (
        answer.replace("39.0", "35.0"),
        answer.replace(
            "最低的是笔立 金属笔筒 [G10043]", "最低的是留白 点阵笔记本 [G10041]"
        ),
        answer + "\n合计 0.01 元。",
    ):
        with pytest.raises(ValueError):
            verify_amounts(seed, dict(result, answer=bad))


def test_fixed_sku_and_limit(seed):
    choice = dict(evidence_id="G10043", sku_id=10043, quantity=1)
    answer = "笔立 金属笔筒 [G10043] · 规格 #10043 标价 35.00 元 × 1 件\n合计 35.00 元。\n合计上限 35.00 元。"
    result = dict(
        products=[10043],
        references=["G10043"],
        selection=[choice],
        answer=answer,
        receipt=None,
    )
    verify_amounts(seed, result)
    for change in (
        dict(quantity=True),
        dict(quantity=2),
        dict(sku_id=10041),
        dict(evidence_id="G10041"),
    ):
        with pytest.raises(ValueError):
            verify_amounts(seed, dict(result, selection=[dict(choice, **change)]))
    for limit in ("34.99", "NaN", "Infinity", "35.001"):
        with pytest.raises(ValueError):
            verify_amounts(
                seed, dict(result, answer=answer.replace("上限 35.00", f"上限 {limit}"))
            )
    seed[10043]["skus"][0]["available_stock"] = 0
    with pytest.raises(ValueError):
        verify_amounts(seed, result)


@pytest.mark.parametrize("basket", [False, True])
def test_budget_conflicts(seed, basket):
    first = dict(evidence_id="G10043", name="笔立 金属笔筒", price="35.00")
    answer = "超出本轮预算 0.01 元，本轮不推荐。\n笔立 金属笔筒 [G10043] · 规格 #10043 标价 35.00 元 × 1 件\n"
    if basket:
        first["quantity"] = 1
        other = dict(
            evidence_id="G10041", name="留白 点阵笔记本", price="39.00", quantity=1
        )
        receipt = dict(cap="73.99", items=[first, other], total="74.00", excess="0.01")
        answer += "留白 点阵笔记本 [G10041] · 规格 #10041 标价 39.00 元 × 1 件\n合计 74.00 元。\n合计上限 73.99 元。"
    else:
        first["excess"] = "0.01"
        receipt = dict(cap="34.99", items=[first])
        answer += "合计 35.00 元。\n每件上限 34.99 元。"
    refs = [item["evidence_id"] for item in receipt["items"]]
    result = dict(
        outcome="over_budget",
        products=[],
        references=refs,
        selection=[],
        receipt=receipt,
        answer=answer,
    )
    verify_amounts(seed, result)
    for field, replacement in (
        ("answer", answer.replace("0.01", "0.02")),
        ("answer", answer.replace("35.00", "35.01", 1)),
        ("answer", answer.replace("× 1", "× 2")),
        ("receipt", dict(receipt, cap="0.00")),
        ("receipt", dict(receipt, cap=None)),
        ("receipt", None),
        ("products", [10043]),
    ):
        with pytest.raises(ValueError):
            verify_amounts(seed, dict(result, **{field: replacement}))
    if basket:
        first["quantity"] = True
    else:
        first["excess"] = "0.02"
    with pytest.raises(ValueError):
        verify_amounts(seed, result)
