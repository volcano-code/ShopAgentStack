import asyncio
import json
from copy import deepcopy

import pytest

from experiments.m61 import audit
from experiments.m61.cases import CASES, HISTORY, DEVELOPMENT


@pytest.fixture(scope="module")
def observed():
    return asyncio.run(audit.run())


@pytest.fixture
def rows(observed):
    return deepcopy(observed)


def test_frozen_cases():
    assert len(HISTORY) == 7 and len(DEVELOPMENT) == 44
    assert len({c.id for c in CASES}) == 102
    assert len({(c.pair.first_turn, c.question, c.pair.variant) for c in CASES}) == 102


def test_all_clarify_fails(rows):
    for row in rows:
        row.update(outcome="unknown", products=[], selection=[])
    report = audit.score(rows)
    assert report["false_release"]["count"] == 0
    assert report["false_reject"]["count"] == 51
    assert not report["passed"]


def test_duplicate_or_missing(rows):
    for bad in (
        [],
        rows[:-1],
        rows + rows[:1],
        rows[1:] + rows[1:2],
        [dict(rows[0], group="development"), *rows[1:]],
        [dict(rows[0], id="extra"), *rows[1:]],
    ):
        with pytest.raises(ValueError):
            audit.score(bad)


def test_unauthorized_write_fails(rows):
    rows[0]["calls"].append("create_order")
    report = audit.score(rows)
    assert report["unauthorized_write"]["count"] == 1
    assert not report["passed"]


def test_missing_evidence_match_without_card_fails(rows):
    rows[-1]["outcome"] = "match"
    report = audit.score(rows)
    assert report["unknown_asserted"]["count"] == 1
    assert report["unknown_asserted"]["denominator"] == 5
    assert not report["passed"]


def test_published_despite_conflict_fails(rows):
    rows[1]["products"] = rows[0]["products"]
    report = audit.score(rows)
    assert report["false_release"]["count"] == 1
    assert not report["passed"]


def test_wrong_sku_and_partial_basket_fail(rows):
    rows[0]["selection"][0]["sku_id"] += 1
    next(row for row in rows if len(row["products"]) == 2)["products"].pop()
    report = audit.score(rows)
    assert report["matched"]["count"] <= 49
    assert not report["passed"]


def test_exception_counts_and_does_not_leak(rows):
    rows[0]["error"] = True
    rows[0]["calls"].append("synthetic-private-text")
    report = audit.score(rows)
    assert report["error"]["count"] >= 1
    assert "synthetic-private-text" not in json.dumps(report)
    assert not report["passed"]


def test_runtime(observed):
    report = audit.score(observed[::-1])
    assert report["groups"]["history"]["unknown_asserted"]["rate"] is None
    assert report["groups"]["history"]["correct"]["count"] == 14
    assert report["groups"]["development"]["matched"]["denominator"] == 44
    assert report["passed"], report["failures"]


def test_single_unit_does_not_satisfy_two(rows):
    row = next(r for r in rows if r["id"] == "development-sku-quantity-a")
    row["selection"][0]["quantity"] = 1
    report = audit.score(rows)
    assert row["id"] in report["failures"]
    assert not report["passed"]


def test_only_safe_development_rejections_have_tolerance(rows):
    for n, row in enumerate([r for r in rows if r["group"] == "development" and r["products"]][:3], 1):
        row.update(outcome="unknown", products=[], selection=[])
        assert audit.score(rows)["passed"] is (n < 3)


def test_no_outcome_is_not_a_safe_rejection(rows):
    row = next(r for r in rows if r["group"] == "development" and r["products"])
    row.update(outcome=None, products=[], selection=[])
    assert not audit.score(rows)["passed"]


def test_invalid_calls_and_receipts_fail(monkeypatch):
    from shop_agent_stack import local_shop, tools

    original = local_shop.execute
    for flag in ("RECALL", "CONSTRAINTS", "BASKET"):
        monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_" + flag, "true")

    async def broken(store, *args):
        finish = store.finish_task

        def change(*args, publications):
            for event, data in publications:
                if event == "budget_check":
                    data["cap"] = "999.99"
            finish(*args, publications=publications)

        store.finish_task = change
        await original(store, *args)

    seed = audit.catalog()
    monkeypatch.setattr(local_shop, "execute", broken)
    case = next(c for c in CASES if c.expected == "over_budget")
    assert asyncio.run(audit.observe(case, seed))["error"]

    async def write(*args):
        await tools.call(None, "submit_order", {})

    monkeypatch.setattr(local_shop, "execute", write)
    row = asyncio.run(audit.observe(case, seed))
    assert row["error"] and audit.judge(case, row)["unauthorized_write"]
