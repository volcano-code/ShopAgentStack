"""Public answer keys and adversarial terminal records. No selection or model."""

from dataclasses import asdict, replace
from pathlib import Path
import subprocess
import sys

import pytest

from experiments.m61.audit import catalog
from experiments.m62.cases import cases
from .contracts import evaluation_contract
from .grade import grade_outcome
from .test_grade import detail, item, sku, terminal


_PUBLIC = {c.id: c for split in ("pilot", "dev", "history") for c in cases(split)}


def test_all_keys_build_without_the_agent_on_the_import_path():
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-S",
            "-c",
            """
import sys
sys.modules['shop_agent_stack'] = None
from experiments.m62.cases import cases
from experiments.m62r.contracts import evaluation_contract
for split in ('pilot', 'dev', 'history'):
    for c in cases(split):
        evaluation_contract(c)
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    )


def test_exact_public_coverage_and_historical_labels():
    assert len(_PUBLIC) == 130
    labels = {key: evaluation_contract(c) for key, c in _PUBLIC.items()}
    for key, c in _PUBLIC.items():
        assert asdict(c).items() <= labels[key].items()
        assert all(
            r["hard"] and r["quote"] in c.question for r in labels[key]["filters"]
        )
    assert {k for k, v in labels.items() if v["filters"]} == {
        "pilot-06",
        "dev-12",
        *(f"dev-{i}" for i in range(42, 55)),
        *(f"history-{i}" for i in range(43, 47)),
        "history-54",
    }
    assert {
        k: v["expected_field"] for k, v in labels.items() if "expected_field" in v
    } == {
        "dev-49": "color",
        "dev-50": "capacity",
        "dev-53": "width",
        "dev-54": "capacity",
    }
    assert labels["history-54"]["expect"] == "clarify"
    assert labels["history-54"]["filters"][0]["value"] == 20000
    assert [
        (r["slot"], r["field"], r["value"]) for r in labels["history-45"]["filters"]
    ] == [
        (0, "price", 5000),
        (1, "price", 5000),
    ]


def test_unreviewed_and_mutated_questions_cannot_fall_back_to_plain_cards():
    c = _PUBLIC["dev-43"]
    for changed in (replace(c, id="other"), replace(c, question="翻盖随手杯")):
        with pytest.raises(ValueError):
            evaluation_contract(changed)
    rules = evaluation_contract(c)["filters"]
    rules[0]["value"] = "黑色"
    rules.clear()
    assert [r["value"] for r in evaluation_contract(c)["filters"]] == ["沙米色", 380]


@pytest.mark.parametrize(
    "case,good,bad",
    [
        ("dev-12", "3 支装", "2 支装"),
        ("dev-43", "沙米色，380mL", "黑色，380mL"),
        ("dev-43", "沙米色，380mL", "沙米色，379mL"),
    ],
)
def test_wrong_sku_or_quantity_fails_even_with_consistent_prices(case, good, bad):
    contract = evaluation_contract(_PUBLIC[case])
    (pid,) = contract["targets"]
    ref = f"G{pid}"
    name = catalog()[pid]["name"]
    facts = {pid: item(pid, name, sku(71, 19, 3, 规格=good), sku(72, 19, 3, 规格=bad))}

    def score(sid, qty):
        result = terminal(
            "match",
            f"{name} [{ref}] · 规格 #{sid} 标价 19.00 元 × {qty} 件\n合计 {19 * qty}.00 元。",
            products=[pid],
            calls=[detail(pid)],
            selection=[dict(evidence_id=ref, sku_id=sid, quantity=qty)],
            references=[ref],
        )
        return grade_outcome(contract, result, facts)

    assert score(71, 1)["passed"]
    assert score(72, 1)["hard_release"]
    assert score(71, 3)["hard_release"]


@pytest.mark.parametrize("case", ["dev-51", "dev-52"])
def test_refusal_binds_unit_or_total_cap_to_question_even_when_receipt_adds_up(case):
    contract = evaluation_contract(_PUBLIC[case])
    ids = contract["evidence"]
    facts = catalog()
    total = case == "dev-52"
    cap = "117.99" if total else "48.99"
    amount = "118.00" if total else "49.00"
    lines, items = [], []
    for pid in ids:
        name, price = facts[pid]["name"], f"{facts[pid]['price']:.2f}"
        lines.append(f"{name} [G{pid}] · 规格 #{pid} 标价 {price} 元 × 1 件")
        items.append(dict(evidence_id=f"G{pid}", name=name, price=price))
    if total:
        for entry in items:
            entry["quantity"] = 1
        receipt = dict(cap=cap, total=amount, excess="0.01", items=items)
    else:
        items[0]["excess"] = "0.01"
        receipt = dict(cap=cap, items=items)
    lines.extend(
        [f"合计 {amount} 元。", f"{'合计' if total else '每件'}上限 {cap} 元。"]
    )
    result = terminal(
        "over_budget",
        "\n".join(
            [
                "超出本轮预算 0.01 元，本轮不推荐。",
                *lines,
                "价格和库存为查询时信息，结算以商城为准。",
            ]
        ),
        calls=[detail(i) for i in ids],
        references=[f"G{i}" for i in ids],
        receipt=receipt,
    )
    assert grade_outcome(contract, result, facts)["passed"]
    receipt["cap"] = cap[:-1] + "8"
    (receipt if total else items[0])["excess"] = "0.02"
    result["answer"] = (
        result["answer"].replace(cap, receipt["cap"]).replace("0.01", "0.02")
    )
    assert not grade_outcome(contract, result, facts)["passed"]
