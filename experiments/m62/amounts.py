"""Independent price checks for M6.2's one-SKU, one-unit development cases."""

from decimal import Decimal, InvalidOperation
import re

from .protocol import encode, require


def verify_amounts(seed, result):
    """Recompute posted prices from the locked seed, without the host calculator."""
    try:
        _verify(seed, result)
    except (KeyError, TypeError, AttributeError, InvalidOperation) as error:
        raise ValueError("malformed price evidence") from error


def _cap(text):
    require(re.fullmatch(r"(?:0|[1-9][0-9]*)\.[0-9]{2}", text), "invalid budget amount")
    return Decimal(text)


def _verify(seed, result):
    ids, choices = result["products"], result["selection"]
    receipt, answer = result["receipt"], result["answer"]
    require(type(ids) is list and type(choices) is list, "invalid product lists")
    lines = [
        line
        for line in answer.splitlines()
        if re.search(r"元|标价|规格 #|合计|超出本轮预算", line)
    ]
    if receipt is not None:
        require(
            result["outcome"] == "over_budget" and ids == choices == [],
            "budget release",
        )
        ids = [int(ref[1:]) for ref in result["references"]]
    elif not ids:
        require(
            result["outcome"] not in ("match", "over_budget")
            and choices == []
            and not lines,
            "missing price evidence",
        )
        return
    else:
        require(result.get("outcome", "match") == "match", "unexpected release")

    require(1 <= len(ids) <= 2 and len(set(ids)) == len(ids), "product count")
    prices, labels, items, expected, selected = [], [], [], [], []
    basket = receipt is not None or choices != []
    for i in ids:
        require(type(i) is int, "product id")
        product = seed[i]
        (sku,) = product["skus"]
        stock = sku["available_stock"]
        require(type(stock) is int and stock >= 1, "insufficient stock")
        unit = Decimal(str(sku["price"]))
        require(unit >= 0 and unit == Decimal(str(product["price"])), "seed price")
        prices.append(unit)
        name, ref = product["name"], product["evidence_id"]
        label = f"{name} [{ref}]"
        labels.append(label)
        if not basket:
            expected.append(
                f"- {label}　{product['sub_title']}，标价 {product['price']} 元"
            )
            continue
        items.append(dict(evidence_id=ref, name=name, price=f"{unit:.2f}"))
        selected.append(dict(evidence_id=ref, sku_id=sku["id"], quantity=1))
        prefix = f"{label} · " if "references" in result else ""
        expected.append(f"{prefix}规格 #{sku['id']} 标价 {unit:.2f} 元 × 1 件")

    if not basket:
        require(result.get("references", []) == [], "unpriced SKU references")
        if len(ids) > 1:
            lowest = "、".join(
                name for name, price in zip(labels, prices) if price == min(prices)
            )
            expected.append(f"标价最低的是{lowest}。")
    else:
        refs = [item["evidence_id"] for item in items]
        require(result.get("references", refs) == refs, "SKU references")
        total = sum(prices)
        expected.append(f"合计 {total:.2f} 元。")
        if receipt is not None:
            _budget(receipt, items, total, expected)
        else:
            require(encode(choices) == encode(selected), "SKU or quantity")
            if lines and lines[-1].startswith("合计上限"):
                cap = _cap(lines[-1].removeprefix("合计上限 ").removesuffix(" 元。"))
                require(total <= cap, "total above limit")
                expected.append(f"合计上限 {cap:.2f} 元。")
    require(lines == expected, "answer prices differ")


def _budget(receipt, items, total, expected):
    cap = _cap(receipt["cap"])
    excess = total - cap
    require(excess > 0, "invalid budget conflict")
    check = dict(cap=f"{cap:.2f}", items=items)
    if "total" in receipt:
        label = "合计"
        check.update(total=f"{total:.2f}", excess=f"{excess:.2f}")
        for item in items:
            item["quantity"] = 1
    else:
        require(len(items) == 1, "unit receipt")
        label = "每件"
        items[0]["excess"] = f"{excess:.2f}"
    require(encode(check) == encode(receipt), "budget receipt differs")
    expected.insert(0, f"超出本轮预算 {excess:.2f} 元，本轮不推荐。")
    expected.append(f"{label}上限 {cap:.2f} 元。")
