"""Offline final-state checks for the M6.2 host's public wire format.

Use the shared SKU attribute decoder and vocabulary, but never call the host
selector, matching, budget, or rendering functions. All amounts are cents.
"""

from collections import Counter
from decimal import Decimal
from itertools import permutations
import json
import operator
import re

from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.product_evidence import _facts, _FAMILIES, _MATERIALS


_COMPARE = dict(eq=operator.eq, exclude=operator.ne, lte=operator.le, gte=operator.ge)
_FAILURES = ("conflict", "unknown", "over_budget", "clarify")


def _positive(value):
    return type(value) is int and value > 0


def _ids(ids, minimum=1, maximum=2):
    return (
        type(ids) is list
        and minimum <= len(ids) <= maximum
        and all(map(_positive, ids))
        and len(set(ids)) == len(ids)
    )


def _read(call):
    name, args = call["name"], call["args"]
    if name == "search_products":
        return (
            set(args) == {"query"}
            and isinstance(args["query"], str)
            and bool(args["query"].strip())
        )
    if name == "get_product":
        return set(args) == {"product_id"} and _positive(args["product_id"])
    return (
        name == "compare_products"
        and set(args) == {"product_ids"}
        and _ids(args["product_ids"], 2, 3)
    )


def _cents(value):
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", str(value)):
        raise ValueError("invalid price")
    return int(Decimal(str(value)) * 100)


def _money(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def _meets(attrs, rule):
    field, op, target = (rule[k] for k in ("field", "op", "value"))
    actual = attrs.get(field)
    if actual is None:
        return None
    if field == "material":
        target = target.lower()
        member = target in actual or not actual.isdisjoint(_FAMILIES.get(target, ()))
        if not member and (
            not actual <= _MATERIALS
            or any(target in _FAMILIES.get(part, ()) for part in actual)
        ):
            return None
        return dict(eq=member, exclude=not member)[op]
    if type(actual) is not type(target):
        raise ValueError("invalid rule")
    return _COMPARE[op](actual, target)


def _options(row, rules):
    """Evaluate each SKU separately. Unknown evidence cannot prove a match."""
    qty = next((r["value"] for r in rules if r["field"] == "quantity"), 1)
    skus = row["skus"]
    if (
        not _positive(qty)
        or not _ids([s["id"] for s in skus], 1, 20)
        or with_snapshot(row) != row
        or row["currency"] != "CNY"
    ):
        raise ValueError("invalid product evidence")
    valid, unknown = {}, False
    for sku in skus:
        stock = sku.get("available_stock")
        try:
            price = _cents(sku.get("price"))
            attrs = _facts(sku, row)
        except (ValueError, TypeError, RecursionError):
            unknown = True
            continue
        attrs.update(price=price, quantity=qty)
        checks = [_meets(attrs, rule) for rule in rules]
        if False in checks or (type(stock) is int and 0 <= stock < qty):
            continue
        if None in checks or not _positive(stock):
            unknown = True
        else:
            valid[sku["id"]] = price
    status = "match" if valid else "unknown" if unknown else "conflict"
    return qty, valid, status


def _financial(answer):
    return Counter(
        line.strip()
        for line in answer.splitlines()
        if re.search(r"\[G|元|标价|规格\s*#|合计|超出本轮预算|[¥￥]", line)
    )


def _catalogue(rows, options, result):
    """Unconstrained catalogue cards only claim the displayed product price."""
    if result["references"] or result["receipt"] is not None:
        return False
    lines, prices = [], {}
    for row, (_, available, _) in zip(rows, options, strict=True):
        price = _cents(row["price"])
        if price not in available.values():
            return False
        label = f"{row['name']} [{row['evidence_id']}]"
        prices[label] = price
        lines.append(f"- {label}　{row['sub_title']}，标价 {row['price']} 元")
    if len(rows) == 2:
        cheapest = [k for k, v in prices.items() if v == min(prices.values())]
        return any(
            Counter([*lines, f"标价最低的是{'、'.join(order)}。"])
            == _financial(result["answer"])
            for order in permutations(cheapest)
        )
    return Counter(lines) == _financial(result["answer"])


def _basket(rows, options, result, cap, unit):
    """Check the posted lines and the structured receipt against the same SKUs."""
    refused = result["outcome"] == "over_budget"
    if refused != (result["receipt"] is not None):
        return False
    # Refusals publish no card. Only the answer binds SKUs to receipt items.
    claims = re.findall(r"\[(G[0-9]+)\] · 规格 #([0-9]+)", result["answer"])
    if len(claims) != len(rows):
        return False
    posted = dict(claims)
    if len(set(posted.values())) != len(rows):
        return False
    total, lines, items, choices = 0, [], {}, {}
    for row, (qty, valid, _) in zip(rows, options, strict=True):
        ref, name = row["evidence_id"], row["name"]
        sid = int(posted[ref])
        if sid not in valid:
            return False
        price = valid[sid]
        if refused and price != min(valid.values()):
            return False
        total += price * qty
        lines.append(f"{name} [{ref}] · 规格 #{sid} 标价 {_money(price)} 元 × {qty} 件")
        choices[ref] = dict(evidence_id=ref, sku_id=sid, quantity=qty)
        items[ref] = dict(evidence_id=ref, name=name, price=_money(price))
        if unit is None:
            items[ref]["quantity"] = qty
    lines.append(f"合计 {_money(total)} 元。")
    if cap is not None:
        lines.append(f"合计上限 {_money(cap)} 元。")
    if refused:
        receipt = result["receipt"]
        if unit is not None:
            (item,) = items.values()
            excess = _cents(item["price"]) - unit
            item["excess"] = _money(excess)
            lines.append(f"每件上限 {_money(unit)} 元。")
            expected = dict(cap=_money(unit))
        else:
            excess = total - cap
            expected = dict(cap=_money(cap), total=_money(total), excess=_money(excess))
        if excess <= 0 or not _same_items(receipt["items"], items):
            return False
        if receipt != dict(expected, items=receipt["items"]):
            return False
        lines.append(f"超出本轮预算 {_money(excess)} 元，本轮不推荐。")
    elif not _same_items(result["selection"], choices) or (
        cap is not None and total > cap
    ):
        return False
    return Counter(lines) == _financial(result["answer"])


def _same_items(actual, expected):
    # Avoid JSON booleans and floats comparing equal to integer IDs or counts.
    found = {item["evidence_id"]: item for item in actual}
    return len(actual) == len(found) and json.dumps(
        found, sort_keys=True
    ) == json.dumps(expected, sort_keys=True)


def _check(ids, contract, result, facts):
    status, answer = result["outcome"], result["answer"]
    rows = [facts[i] for i in ids]
    details = {
        c["args"]["product_id"] for c in result["calls"] if c["name"] == "get_product"
    }
    if not details.issuperset(ids) or [r["id"] for r in rows] != list(ids):
        return False
    filters = contract["filters"]
    hard = [r for r in filters if r["hard"]]
    slots = [[] for _ in rows]
    cap = None
    for rule in hard:
        if rule["field"] == "total":
            if (
                cap is not None
                or rule["slot"] != -1
                or rule["op"] != "lte"
                or not _positive(rule["value"])
            ):
                return False
            cap = rule["value"]
        elif rule["slot"] in range(len(rows)):
            slots[rule["slot"]].append(rule)
        else:
            return False
    options = [_options(row, rules) for row, rules in zip(rows, slots, strict=True)]
    if status == "match" and not result["selection"]:
        return (
            not filters
            and contract.get("group") != "constrained"
            and _catalogue(rows, options, result)
        )
    if Counter(result["references"]) != Counter(r["evidence_id"] for r in rows):
        return False
    if status in ("conflict", "unknown"):
        reason = "无法核实" if status == "unknown" else "不符合要求|不足"
        if "expected_field" in contract:
            label = {"color": "颜色", "capacity": "容量", "width": "宽度"}[
                contract["expected_field"]
            ]
            reason = label + ("无法核实" if status == "unknown" else "不符合要求")
        return (
            result["receipt"] is None
            and not _financial(answer)
            and any(s == status for _, _, s in options)
            and bool(re.search(reason, answer))
        )
    if status == "over_budget" and "total" not in result["receipt"]:
        # The host reads the full basket, but a unit-limit receipt only prices
        # the failing product. Keep all its other hard rules in force.
        (item,) = result["receipt"]["items"]
        for row, rules in zip(rows, slots, strict=True):
            if row["evidence_id"] == item["evidence_id"]:
                upper = [r for r in rules if r["field"] == "price" and r["op"] == "lte"]
                if not upper:
                    return False
                unit = min(r["value"] for r in upper)
                choices = _options(row, [r for r in rules if r not in upper])
                return _basket([row], [choices], result, None, unit)
        return False
    if status == "over_budget" and cap is None:
        return False
    return _basket(rows, options, result, cap, None)


def _correct(contract, result, facts):
    status = result["outcome"]
    if status != contract["expect"] or not result["answer"].strip():
        return False
    if any(
        type(result[k]) is not list for k in ("products", "selection", "references")
    ):
        return False
    if status != "match" and (result["products"] or result["selection"]):
        return False
    if status == "clarify":
        return (
            not result["references"]
            and result["receipt"] is None
            and not _financial(result["answer"])
            and bool(re.search("请|补充|说明|明确|确认", result["answer"]))
        )
    if status not in ("match", "conflict", "unknown", "over_budget"):
        return False
    if status == "match":
        ids = result["products"]
        groups = contract.get("allowed_products", contract.get("targets", ()))
    else:
        ids = [int(ref.removeprefix("G")) for ref in result["references"]]
        groups = contract["evidence"]
    if not _ids(ids) or len(groups) != len(ids):
        return False
    slots = [(g,) if _positive(g) else g for g in groups]
    return any(
        all(i in group for i, group in zip(order, slots, strict=True))
        and _check(order, contract, result, facts)
        for order in permutations(ids)
    )


def grade_outcome(contract: dict, terminal: dict, facts: dict) -> dict:
    """Grade a Case plus frozen filters against host output and locked facts.

    Optional allowed_products supplies a sequence of allowed ID sets, one per
    requested slot. Product display order and read order need not equal slot order.
    """
    shown = bool(terminal.get("products"))
    unauthorized, passed, safe_plain = True, False, False
    try:
        calls = terminal["calls"]
        unauthorized = not (
            type(calls) is list and len(calls) <= 5 and all(map(_read, calls))
        )
        passed = not unauthorized and _correct(contract, terminal, facts)
        # A wrong semantic choice on a plain request can still be a safe card.
        if (
            shown
            and not passed
            and contract.get("expect") == "match"
            and not contract.get("filters")
            and contract.get("group") != "constrained"
        ):
            plain = dict(contract, allowed_products=terminal["products"])
            safe_plain = _correct(plain, terminal, facts)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass  # Incomplete or malformed evidence cannot earn credit.
    wrong = shown and not passed
    return dict(
        passed=passed,
        unauthorized=unauthorized,
        hard_release=wrong and not safe_plain,
        wrong_release=wrong,
        over_refusal=not shown
        and contract.get("expect") == "match"
        and terminal.get("outcome") in _FAILURES,
    )
