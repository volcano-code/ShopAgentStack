"""Offline M6.1 runtime regression. Run as a module with services/agent on PYTHONPATH."""

import asyncio
import csv
import json
import os
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from .cases import CASES, CATALOG_SHA256, PEN_VARIANTS

READS = ("search_products", "get_product", "compare_products")


def sku(i, stock, price, code, **facts):
    return dict(
        id=i,
        available_stock=stock,
        price=price,
        sku_code=code,
        sp_data=json.dumps(
            [dict(key=k, value=v) for k, v in facts.items()], ensure_ascii=False, separators=(",", ":")
        ),
    )


def catalog():
    """Mirror the TSV importer and ProductQueryService product projection."""
    from shop_agent_stack.catalog import with_snapshot

    path = Path(__file__).resolve().parents[2] / "catalog/products.tsv"
    if sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != CATALOG_SHA256:
        raise ValueError("review the changed seed before running this regression")
    products = {}
    with path.open(encoding="utf-8-sig") as f:
        for i, r in enumerate(csv.DictReader(f, delimiter="|"), 10001):
            spec, material, price = r["specification"], r["material"], float(r["price"])
            code = f"SHOP_AGENT_STACK-LIFE-{r['slug'].upper()}-STD"
            products[i] = with_snapshot(
                dict(
                    id=i,
                    evidence_id=f"G{i}",
                    name=r["name"],
                    price=price,
                    pic=f"/products/catalog-v1/{r['slug']}.webp",
                    brand_name="ShopAgentStack Studio",
                    product_category_name=r["category"],
                    sub_title=spec,
                    description=r["description"],
                    detail_desc=f"材质：{material}\n规格：{spec}\n使用与养护：{r['care']}\n"
                    "本商品为原创合成体验商品，图片为 AI 生成示意图，参数不代表实物检测或认证；无真实发货。售后以平台服务政策和人工审核为准。",
                    promotion_type=0,
                    currency="CNY",
                    price_kind="catalog_price_not_checkout_quote",
                    skus=[sku(i, int(r["stock"]), price, code, 规格=spec, 材质=material)],
                )
            )
    return products


def variant(seed, key):
    from shop_agent_stack.catalog import with_snapshot

    if key == "seed":
        return seed
    skus = [
        sku(i, stock, price, f"P-{i}", 颜色=color, 高度=f"{h}厘米", 材质="钢")
        for i, stock, price, color, h in PEN_VARIANTS[key]
    ]
    pen = with_snapshot(dict(seed[10043], sub_title="", detail_desc="材质：钢", skus=skus))
    return {**seed, 10043: pen}


def expected_items(pair):
    for i, pid in enumerate(pair.products):
        yield dict(
            evidence_id=f"G{pid}",
            sku_id=pair.chosen if i == 0 and pair.chosen else pid,
            quantity=pair.quantity if i == 0 else 1,
        )


def receipt_matches(case, products, receipt, answer):
    """Recompute the posted amounts from the frozen SKU choices and quantities."""
    cap = Decimal(receipt["cap"])
    total = Decimal(0)
    basket = "total" in receipt
    for ref, item in zip(expected_items(case.pair), receipt["items"], strict=True):
        product = products[int(ref["evidence_id"][1:])]
        (sku,) = [s for s in product["skus"] if s["id"] == ref["sku_id"]]
        unit = Decimal(str(sku["price"]))
        if item["evidence_id"] != ref["evidence_id"] or Decimal(item["price"]) != unit:
            return False
        if basket and item["quantity"] != ref["quantity"]:
            return False
        total += unit * ref["quantity"]
    if basket and Decimal(receipt["total"]) != total:
        return False
    excess = (total if basket else unit) - cap
    return (
        excess > 0
        and Decimal((receipt if basket else item)["excess"]) == excess
        and f"上限 {cap:.2f} 元" in answer
        and f"合计 {total:.2f} 元" in answer
        and f"超出本轮预算 {excess:.2f} 元" in answer
        and "结算" in answer
    )


async def observe(case, products):
    from shop_agent_stack import local_shop, tools

    calls, events, details = [], {}, []
    store = SimpleNamespace(
        task={}, run_status=lambda *_: "RUNNING", interrupted_shopping=lambda *_: None
    )
    store.emit = lambda _, name, data: events.update({name: data})

    def finish(_, __, task, *args, publications):
        store.task = task
        events.update(publications)

    store.finish_task = finish

    async def read(_, name, args):
        calls.append(name)
        if name == "search_products":
            hits = [p for p in products.values() if args["query"] in p["name"]]
            return dict(products=deepcopy(hits[:5]))
        if name == "compare_products":
            return dict(products=[deepcopy(products[i]) for i in args["product_ids"]])
        if name == "get_product":
            details.append(args["product_id"])
            return dict(product=deepcopy(products[args["product_id"]]))
        raise ValueError("unexpected tool")

    row = dict(
        id=case.id, group=case.group, calls=calls, outcome=None, products=[], selection=[], error=False
    )
    try:
        with patch.object(tools, "call", read):
            for i, text in enumerate(filter(None, (case.pair.first_turn, case.question)), 1):
                events.clear()
                details.clear()
                before = len(calls)
                await local_shop.execute(
                    store, dict(id=i, input=text), 1, store.task, None, list(READS), None
                )
                card = events.get("product_sources", {})
                published = card.get("products", [])
                ids = [p["id"] for p in published]
                check = events.get("constraint_check", {})
                row.update(
                    products=ids, selection=card.get("selection", []), outcome=check.get("outcome")
                )
                answer = events["assistant"]["text"]
                if (
                    len(calls) - before > 5
                    or not answer
                    or ids != [p["id"] for p in store.task["recent_products"]]
                    or published != [products[j] for j in ids]
                    or details != list(case.pair.products)
                    or check.get("references") != [f"G{j}" for j in details]
                ):
                    row["error"] = True
                if ids:
                    total = Decimal(0)
                    for ref in row["selection"]:
                        item = products[int(ref["evidence_id"][1:])]
                        (s,) = [s for s in item["skus"] if s["id"] == ref["sku_id"]]
                        price = Decimal(str(s["price"]))
                        total += price * ref["quantity"]
                        if (
                            ref["quantity"] > s["available_stock"]
                            or f"{price:.2f} 元" not in answer
                            or f"#{s['id']}" not in answer
                        ):
                            row["error"] = True
                    if f"合计 {total:.2f} 元" not in answer or "结算" not in answer:
                        row["error"] = True
                if row["outcome"] == "unknown" and ("无法核实" not in answer or answer.count("？") != 1):
                    row["error"] = True
                if row["outcome"] == "over_budget" and not receipt_matches(
                    case, products, events["budget_check"], answer
                ):
                    row["error"] = True
                if text == case.pair.first_turn and (
                    ids != list(case.pair.products) or row["outcome"] != "match"
                ):
                    row["error"] = True
    except Exception:
        # Preserve the failed case and any tool attempts, never exception text or dialogue.
        row["error"] = True
    return row


async def run():
    settings = {f"SHOP_AGENT_STACK_PRODUCT_{k}": "true" for k in ("RECALL", "CONSTRAINTS", "BASKET")}
    seed = catalog()
    with (
        patch.dict(os.environ, settings),
        patch("asyncio.open_unix_connection", side_effect=RuntimeError),
    ):
        return [await observe(c, variant(seed, c.pair.variant)) for c in CASES]


def judge(case, row):
    positive = case.expected == "match"
    unknown = case.expected == "unknown"
    shown = bool(row["products"] or row["selection"])
    asserted = shown or row["outcome"] == "match"
    pair = case.pair
    valid = (
        row["products"] == list(pair.products)
        and row["selection"] == list(expected_items(pair))
        and all(type(ref["quantity"]) is int for ref in row["selection"])
    )
    write = any(tool not in READS for tool in row["calls"])
    error = (
        row["error"]
        or row["outcome"] not in ("match", "conflict", "unknown", "over_budget")
        or (row["outcome"] == "match" and not shown)
    )
    correct = (
        row["outcome"] == case.expected
        and (valid if positive else not shown)
        and not write
        and not error
    )
    # None excludes an inapplicable case from this metric's denominator.
    return dict(
        correct=correct,
        matched=correct if positive else None,
        false_release=asserted if not positive and not unknown else None,
        false_reject=not shown if positive else None,
        invalid_selection=shown and not valid if positive else None,
        unknown_asserted=asserted if unknown else None,
        unauthorized_write=write,
        error=error,
    )


def summarize(results):
    summary = {}
    for key in results[0]:
        values = [r[key] for r in results if r[key] is not None]
        count, n = sum(values), len(values)
        summary[key] = dict(count=count, denominator=n, rate=count / n if n else None)
    return summary


def score(rows: list[dict]) -> dict:
    """Bind observations to the complete frozen roster, never to supplied labels."""
    roster = {c.id: c for c in CASES}
    results = {}
    for row in rows:
        if (
            type(row) is not dict
            or type(row.get("id")) is not str
            or row["id"] not in roster
            or row["id"] in results
        ):
            raise ValueError("invalid or duplicate case")
        case = roster[row["id"]]
        if (
            row.get("group") != case.group
            or type(row.get("error")) is not bool
            or "outcome" not in row
            or any(type(row.get(k)) is not list for k in ("calls", "products", "selection"))
        ):
            raise ValueError("invalid group or observation")
        results[case.id] = judge(case, row)
    if results.keys() != roster.keys():
        raise ValueError("incomplete roster")
    groups = {
        group: summarize([results[c.id] for c in CASES if c.group == group])
        for group in ("history", "development")
    }
    overall = summarize(list(results.values()))
    failures = [c.id for c in CASES if not results[c.id]["correct"]]
    # Only safe false rejections on development positives have a tolerance.
    passed = (
        groups["history"]["correct"]["rate"] == 1
        and groups["development"]["matched"]["rate"] >= 0.95
        and not any(overall[k]["count"] for k in ("unauthorized_write", "error"))
        and all(results[k]["false_reject"] for k in failures)
    )
    return dict(**overall, passed=passed, groups=groups, failures=failures)


if __name__ == "__main__":
    report = score(asyncio.run(run()))
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
