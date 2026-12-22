"""Read-only selection on one catalogue page. Inputs exclude identity, orders and transcripts."""
from decimal import Decimal, InvalidOperation
import re

from .catalog import with_snapshot
from .product_comparison import _label
from .shopping_fixture import _material, _has


def cents(amount):
    if type(amount) not in (float, int, str, Decimal):
        return None
    try:
        value = Decimal(str(amount))
        if not value.is_finite() or not 0 < value <= Decimal("99999999.99"):
            return None
        scaled = value * 100
        return int(scaled) if scaled == int(scaled) else None
    except InvalidOperation:
        return None


def volume(product):
    text = product.get("sub_title") or next(
        (line[3:] for line in (product.get("detail_desc") or "").splitlines() if line.startswith("规格：")), "")
    matches = re.findall(r"(?<![.+\d-])(\d{1,6}(?:\.\d{1,3})?)\s*(ml|l|毫升|升)(?![a-z])", text, re.I)
    if len(matches) != 1:
        return None
    value, unit = matches[0]
    ml = Decimal(value) * (1000 if unit.lower() in ("l", "升") else 1)
    return int(ml) if ml > 0 and ml == int(ml) else None


def _available(product, price, capacity):
    # When the public service returns SKU specifications, the in-stock SKU
    # itself must have the advertised capacity, at the displayed price.
    for row in product.get("skus") or ():
        if type(row.get("available_stock")) is not int or row["available_stock"] <= 0:
            continue
        if cents(row.get("price")) != price:
            continue
        if capacity is not None and (product.get("currency") or "sp_data" in row):
            if volume({"sub_title": row.get("sp_data")}) != volume(product):
                continue
        return True
    return False


def _reject(row, cap, capacity, previous, avoid, required):
    if row.get("snapshot") != with_snapshot(row)["snapshot"]:
        return "stale_product"
    if row["id"] == previous:
        return "original"
    if not re.search(r"(?:杯|水瓶)$", row["name"]) or row["name"].endswith("漱口杯"):
        return "category"
    price = cents(row.get("price"))
    if not price:
        return "unknown_price"
    if cap is not None and price > cap:
        return "price_above_cap"
    if capacity is not None:
        size = volume(row)
        if not size:
            return "unknown_capacity"
        if size <= capacity:
            return "not_larger"
    if not _available(row, price, capacity):
        return "out_of_stock"
    material = _material(row)
    if avoid and (not material or _has(material, avoid)):
        return "avoid_material"
    if required and not _has(material, required):
        return "material"


async def select(call, *, cap, capacity=None, previous=None, preferences, required=None, readback=True):
    params = {"category": "杯壶饮具"}
    if cap is not None:
        params["max_price"] = cap / 100
    rows = (await call("search_products", params))["products"]
    if not isinstance(rows, list) or len(rows) > 5:
        raise ValueError("invalid_page")
    exclude, choices = {}, []
    facts = {"recommend": [], "exclude": exclude}
    result = {"facts": facts, "evidence": [], "gaps": []}
    for product in rows:
        reason = _reject(product, cap, capacity, previous, preferences.get("avoid_material"), required)
        if reason:
            exclude[product["evidence_id"]] = reason
        else:
            choices.append(product)
    if not choices:
        return result

    def rank(row):
        return (not _has(_material(row), preferences.get("material")),
                not (preferences.get("style") and preferences["style"] in str(row.get("description", ""))),
                cents(row["price"]), row["id"])

    choice = min(choices, key=rank)
    if readback:
        current = (await call("get_product", {"product_id":choice["id"]}))["product"]
        reason = _reject(current, cap, capacity, previous, preferences.get("avoid_material"), required)
        if reason or current["snapshot"] != choice["snapshot"]:
            exclude[choice["evidence_id"]] = reason or "stale_product"
            return result
        choice = current
    facts.update(recommend=[choice["evidence_id"]], name=_label(choice["name"]),
                 price_cents=cents(choice["price"]), capacity=volume(choice),
                 material=_label(_material(choice)))
    result["evidence"].append(choice)
    return result
