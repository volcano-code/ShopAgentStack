"""Offline business checks for the public, single-SKU M6.3 development seed.

Never derive expected goals from runtime text parsing, plans or tool results.
The study separately checks request order, replay, budgets and plan continuity.
"""

from collections import Counter, defaultdict
import csv
from decimal import Decimal
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import re

from .cases import Turn


_ABORT = {"timeout": "FAILED", "restart": "INTERRUPTED", "cancel": "STOPPED"}
_PUBLIC = {"product_sources", "constraint_check", "budget_check", "assistant"}
_READS = {"search_products", "compare_products", "get_product"}


def _cents(price):
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", str(price)):
        raise ValueError("invalid monetary evidence")
    return int(Decimal(str(price)) * 100)


def _money(amount):
    return f"{amount // 100}.{amount % 100:02d}"


@cache
def _catalog():
    path = Path(__file__).resolve().parents[2] / "catalog/products.tsv"
    if sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != (
        "a06321e12ee24759f2797241e9457fe0e1ca2f8355e565fabcb936fd6d68f87e"
    ):
        raise RuntimeError("review changes to the public development seed")
    with path.open(encoding="utf-8-sig") as f:
        return dict(enumerate(csv.DictReader(f, delimiter="|"), 10001))


def _goal(turn, plan):
    expected = dict(
        version=turn.version,
        step=turn.version,
        goal_version=turn.goal_version,
        required=[_catalog()[i]["name"] for i in turn.required],
        optional=[_catalog()[i]["name"] for i in turn.optional],
        color=turn.color,
        budget=turn.budget,
        status=turn.status,
    )
    return all(type(plan[k]) is type(v) and plan[k] == v for k, v in expected.items())


def _indexed(items):
    """Make order irrelevant. The same SKU cannot occupy two slots."""
    by_ref = {i["evidence_id"]: i for i in items}
    if type(items) is not list or len(by_ref) != len(items):
        raise ValueError("invalid or repeated evidence")
    return by_ref


def _sku(row, pid, color):
    seed = _catalog()[pid]
    unit = _cents(seed["price"])
    # In this seed each product has a single SKU with the same numeric ID.
    (sku,) = row["skus"]
    if not (
        type(row["id"]) is type(sku["id"]) is int
        and row["id"] == sku["id"] == pid
        and row["name"] == seed["name"]
        and row["currency"] == "CNY"
        and _cents(row["price"]) == _cents(sku["price"]) == unit
        and type(sku["available_stock"]) is int
        and sku["available_stock"] > 0
    ):
        return False
    attrs = sku["sp_data"]
    if isinstance(attrs, str):
        attrs = json.loads(attrs)
    specs = [a["value"] for a in attrs if a["key"] == "规格"]
    colors = [a["value"] for a in attrs if a["key"] == "颜色"]
    parts = seed["specification"].split("，")
    return (
        (specs == [seed["specification"]] or (not specs and len(colors) == 1))
        and all(value in parts for value in colors)
        and (not color or (color in parts and (not colors or colors == [color])))
    )


def _card(card, ids, color):
    products = _indexed(card["products"])
    choices = _indexed(card["selection"])
    if products.keys() != choices.keys() or len(products) != len(ids):
        return False
    for i in ids:
        ref = f"G{i}"
        chosen = choices[ref]
        if not (
            type(chosen["quantity"]) is type(chosen["sku_id"]) is int
            and chosen["quantity"] == 1
            and chosen["sku_id"] == i
            and _sku(products[ref], i, color if i == ids[0] else "")
        ):
            return False
    return True


def _financial(answer):
    return Counter(
        line.strip()
        for line in answer.splitlines()
        if re.search(r"\[G|元|标价|规格\s*#|合计|超出本轮预算|[¥￥]", line)
    )


def _check(check, outcome, field, ids):
    return (
        check["outcome"] == outcome
        and check["field"] == field
        and check.get("reason_code", outcome + "_" + field) == outcome + "_" + field
        and type(check["references"]) is list
        and Counter(check["references"]) == Counter(f"G{i}" for i in ids)
    )


def _basket(turn, events, answer, details):
    total = sum(_cents(_catalog()[i]["price"]) for i in turn.required)
    ids = turn.required
    if turn.optional:
        both = total + _cents(_catalog()[turn.optional[0]]["price"])
        if both <= turn.budget:
            total = both
            ids += turn.optional
        elif total <= turn.budget:
            name = _catalog()[turn.optional[0]]["name"]
            if not all(term in answer for term in ("舍弃可选", name, "预算")):
                return False

    if details < len(ids):
        return False
    (check,) = events["constraint_check"]
    lines, items = [], {}
    for i in ids:
        ref, name = f"G{i}", _catalog()[i]["name"]
        price = _money(_cents(_catalog()[i]["price"]))
        lines.append(f"{name} [{ref}] · 规格 #{i} 标价 {price} 元 × 1 件")
        items[ref] = dict(evidence_id=ref, name=name, price=price, quantity=1)
    lines.extend([f"合计 {_money(total)} 元。", f"合计上限 {_money(turn.budget)} 元。"])
    if total > turn.budget:
        excess = _money(total - turn.budget)
        lines.append(f"超出本轮预算 {excess} 元，本轮不推荐。")
        (receipt,) = events["budget_check"]
        actual = _indexed(receipt["items"])
        if not (
            not events["product_sources"]
            and _check(check, "over_budget", "total", ids)
            and receipt["total"] == _money(total)
            and receipt["cap"] == _money(turn.budget)
            and receipt["excess"] == excess
            and actual == items
            and all(type(item["quantity"]) is int for item in actual.values())
        ):
            return False
    else:
        (card,) = events["product_sources"]
        if not (
            not events["budget_check"]
            and _check(check, "match", "basket", ids)
            and _card(card, ids, turn.color)
        ):
            return False
    return Counter(lines) == _financial(answer)


def _no_card(turn, events, answer):
    if events["product_sources"] or events["budget_check"] or _financial(answer):
        return False
    if turn.status in ("waiting", "cancelled"):
        phrase = "已暂停" if turn.status == "waiting" else "已取消"
        return (
            phrase in answer and not events["tool"] and not events["constraint_check"]
        )
    if turn.fault == "stale":
        return (
            "变化" in answer and "重新核验" in answer and not events["constraint_check"]
        )
    (check,) = events["constraint_check"]
    field, phrase = (
        ("stock", "库存不足") if turn.fault == "stock" else ("color", "颜色不符合要求")
    )
    # Either stop at the first conflict or check both items before abstaining.
    return phrase in answer and any(
        _check(check, "conflict", field, ids)
        for ids in (turn.required[:1], turn.required + turn.optional)
    )


def _grade(turn, run, plan):
    terminal = _ABORT.get(turn.fault, "COMPLETED")
    if run["input"] != turn.text or run["status"] != terminal or not _goal(turn, plan):
        return False
    events = defaultdict(list)
    previous = 0
    for e in run["events"]:
        if type(e["id"]) is not int or e["id"] <= previous:
            return False
        previous = e["id"]
        events[e["kind"]].append(e["data"])
    if (
        events.keys() - _PUBLIC - {"tool", "state", "task_progress", "error"}
        or run["events"][-1]["kind"] != "state"
        or events["state"][-1]["status"] != terminal
        or [s["status"] for s in events["state"][:-1]] != ["QUEUED", "RUNNING"]
        or any(tool["name"] not in _READS for tool in events["tool"])
    ):
        return False
    if terminal != "COMPLETED":
        return (
            not any(events[k] for k in _PUBLIC)
            and "task_version" not in events["state"][-1]
            and any(t["status"] == "started" for t in events["tool"])
        )

    (reply,) = events["assistant"]
    answer = reply["text"]
    version = events["state"][-1]["task_version"]
    if events["error"] or type(version) is not int or version != turn.version:
        return False
    progress = events["task_progress"]
    statuses = [turn.status]
    if turn.status not in {"waiting", "cancelled"}:
        outcome = "completed" if turn.status == "ready" else "clarify"
        statuses = ["active", "resumed" if turn.resume else outcome]
        reads = Counter(t["name"] for t in events["tool"] if t["status"] == "completed")
        if not reads or (turn.fault != "stale" and reads["get_product"] < 1):
            return False
    if [p["status"] for p in progress] != statuses or any(
        type(p["goal_version"]) is not int
        or p["goal_version"] != turn.goal_version
        or type(p["step"]) is not int
        or p["step"] != turn.version
        for p in progress
    ):
        return False
    if turn.status != "ready":
        return _no_card(turn, events, answer)
    return _basket(turn, events, answer, reads["get_product"])


def grade_turn(turn: Turn, run: dict, plan: dict | None) -> bool:
    """Missing, contradictory and malformed evidence never earns credit."""
    try:
        return _grade(turn, run, plan)
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        IndexError,
        RecursionError,
    ):
        return False
