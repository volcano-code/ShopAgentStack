"""Select one current, in-stock SKU per item. Monetary arithmetic is in cents."""

from decimal import Decimal
from itertools import product
from .product_evidence import Verdict, check_product, matching_skus
from .product_comparison import _label


def within_budget(items: list[tuple[Verdict, int]], total_cents: int | None) -> bool:
    if not items or (
        total_cents is not None and (type(total_cents) is not int or total_cents < 0)
    ):
        return False
    used = {}
    facts = {}
    total = 0
    for v, n in items:
        if (
            v.status != "match"
            or type(v.sku_id) is not int
            or v.sku_id <= 0
            or type(n) is not int
            or n <= 0
            or type(v.unit_cents) is not int
            or v.unit_cents < 0
        ):
            return False
        key = v.sku_id
        if facts.setdefault(key, v) != v:
            return False
        used[key] = used.get(key, 0) + n
        if v.available_stock is None:
            # A single verdict already certifies its requested quantity.
            if used[key] != n:
                return False
        elif type(v.available_stock) is not int or used[key] > v.available_stock:
            return False
        total += n * v.unit_cents
    return total_cents is None or total <= total_cents


def choose_basket(groups, quantities, cap):
    if len(groups) != len(quantities) or not 1 <= len(groups) <= 2:
        return []
    for choices in product(*groups):
        items = list(zip(choices, quantities, strict=True))
        if within_budget(items, cap):
            return items
    return []


def money(cents):
    return f"{Decimal(cents) / 100:.2f}"


LABELS = dict(
    color="颜色",
    material="材质",
    capacity="容量",
    length="长度",
    width="宽度",
    height="高度",
    price="单价",
    total="合计",
    stock="库存",
    quantity="数量",
    pack_size="包装规格",
    sku="规格",
    spec="规格",
)


def assess(rows, constraints):
    """Return a public status, rendered answer, chosen SKU refs and optional receipt."""
    cap = next((c.value for c in constraints if c.field == "total"), None)
    amounts = []
    groups = []
    for i, row in enumerate(rows):
        rules = tuple(c for c in constraints if c.slot == i)
        n = next((c.value for c in rules if c.field == "quantity"), 1)
        amounts.append(n)
        options = matching_skus(row, rules, n)
        if not options:
            result = check_product(row, rules, n)
            field = next(iter(result.reasons), "sku")
            unit = next(
                (c.value for c in rules if c.field == "price" and c.op == "lte"), None
            )
            if unit is not None and result.status == "conflict":
                other = tuple(c for c in rules if c.field != "price" or c.op != "lte")
                valid = matching_skus(row, other, n)
                if valid and all(v.unit_cents > unit for v in valid):
                    lowest = min(valid, key=lambda v: v.unit_cents)
                    return explain([row], [(lowest, n)], "price", unit)
            label = LABELS.get(field, "规格")
            message = "无法核实" if result.status == "unknown" else "不符合要求"
            if field == "stock" and result.status == "conflict":
                message = "不足"
            return (
                result.status,
                field,
                f"第{i + 1}款的{label}{message}，本轮不推荐。可以调整{label}要求吗？",
                [],
                None,
            )
        groups.append(options)
    chosen = choose_basket(groups, amounts, cap)
    if chosen:
        result = explain(rows, chosen, "basket", cap)
        if any(not c.hard for c in constraints):
            return (
                result[0],
                result[1],
                result[2] + "\n偏好仅用于排序，未保证全部满足。",
                *result[3:],
            )
        return result
    cheapest = choose_basket(
        [sorted(group, key=lambda v: v.unit_cents) for group in groups], amounts, None
    )
    if cheapest and cap is not None:
        return explain(rows, cheapest, "total", cap)
    return "conflict", "stock", "库存不足，可以减少数量吗？", [], None


def explain(rows, chosen, field, cap):
    over = field != "basket"
    lines = []
    refs = []
    items = []
    total = 0
    for row, (v, n) in zip(rows, chosen, strict=True):
        name = _label(row["name"])
        ref = row["evidence_id"]
        cents = v.unit_cents
        total += cents * n
        lines.append(
            f"{name} [{ref}] · 规格 #{v.sku_id} 标价 {money(cents)} 元 × {n} 件"
        )
        refs.append(dict(evidence_id=ref, sku_id=v.sku_id, quantity=n))
        item = dict(evidence_id=ref, name=name, price=money(cents))
        if field == "price":
            item["excess"] = money(cents - cap)
        if field == "total":
            item["quantity"] = n
        items.append(item)
    lines.append(f"合计 {money(total)} 元。")
    receipt = None
    if cap is not None:
        label = "每件" if field == "price" else "合计"
        lines.append(f"{label}上限 {money(cap)} 元。")
        if over:
            excess = money(
                (total if field == "total" else chosen[0][0].unit_cents) - cap
            )
            lines.insert(0, f"超出本轮预算 {excess} 元，本轮不推荐。")
            receipt = dict(cap=money(cap), items=items)
            if field == "total":
                receipt.update(total=money(total), excess=excess)
    lines.append("价格和库存为查询时信息，结算以商城为准。")
    return "over_budget" if over else "match", field, "\n".join(lines), refs, receipt
