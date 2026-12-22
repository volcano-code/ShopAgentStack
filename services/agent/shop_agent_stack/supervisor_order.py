"""Owner-scoped order lookup. Only Java determines access and per-unit payment."""
import re


def _positive(value):
    return value if type(value) is int and 0 < value <= 2**63 - 1 else None


def _sku(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,50}", value):
        return value
    return None


def _cup(item):
    name = item.get("product_name")
    return isinstance(name, str) and "杯" in name and not re.search("杯垫|杯套|杯刷|杯架|杯盖", name)


async def lookup(call, *, order_id: int | None, replacement: bool, sku: str | None = None) -> dict:
    """List at most once, then verify a single order. Return no raw records.

    The replacement workflow currently handles cups only. Never infer a price
    from the order total, SKU list price, client quote or quantity.
    """
    facts = {"visible_orders": [], "verified_order": None, "order_status": None,
             "selected_sku": None, "product_id": None, "item_paid_cents": None,
             "capacity_ml": None}
    result = {"facts": facts, "evidence": [], "gaps": []}

    if order_id is None:
        rows = (await call("list_my_orders", {}))["orders"]
        if not isinstance(rows, list) or len(rows) > 20:
            raise ValueError("订单列表格式无效")
        for row in rows:
            if not isinstance(row, dict) or _positive(row.get("id")) is None:
                raise ValueError("订单摘要格式无效")
            facts["visible_orders"].append(f'O{row["id"]}')
        if not replacement:
            return result
        if len(rows) != 1:
            result["gaps"].append("unique_order")
            return result
        order_id = rows[0]["id"]

    if _positive(order_id) is None:
        raise ValueError("订单编号无效")
    order = (await call("get_my_order", {"order_id": order_id}))["order"]
    if not isinstance(order, dict) or _positive(order.get("id")) != order_id:
        raise ValueError("订单明细与查询不一致")
    status = order.get("status")
    facts["visible_orders"] = [f"O{order_id}"]
    facts["verified_order"] = f"O{order_id}"
    facts["order_status"] = status if type(status) is int and 0 <= status <= 5 else None
    if not replacement:
        return result

    items = order.get("items", [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError("订单商品格式无效")
    candidates = [i for i in items if _cup(i)]
    if sku is not None:
        candidates = [i for i in candidates if _sku(i.get("product_sku_code")) == sku]
    if len(candidates) != 1:
        result["gaps"].append("unique_item")
        return result

    item = candidates[0]
    facts["selected_sku"] = _sku(item.get("product_sku_code"))
    facts["product_id"] = _positive(item.get("product_id"))
    if facts["order_status"] in (1, 2, 3) and _positive(item.get("product_quantity")):
        facts["item_paid_cents"] = _positive(item.get("item_paid_cents"))
    facts["capacity_ml"] = _positive(item.get("capacity_ml"))
    result["gaps"] = [key for key in ("item_paid_cents", "capacity_ml") if facts[key] is None]
    return result
