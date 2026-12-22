"""Evaluate one product slot on a single Java SKU, after MCP readback."""

import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .catalog import with_snapshot
from .product_constraints import COLOR_ALIASES, PACK, Constraint, pack_size


@dataclass(frozen=True)
class Verdict:
    status: Literal["match", "conflict", "unknown"]
    sku_id: int | None = None
    unit_cents: int | None = None
    reasons: tuple[str, ...] = ()
    available_stock: int | None = None


_LENGTH = {"mm": 1, "厘米": 10, "cm": 10, "毫米": 1, "m": 1000, "米": 1000}
_VOLUME = {"ml": 1, "毫升": 1, "l": 1000, "升": 1000}
_AXES = {"长": "length", "宽": "width", "高": "height"}
_NUMBER = r"[0-9]{1,9}(?:\.[0-9]{1,6})?"
_SIZE = re.compile(
    rf"({_NUMBER})[×x*]({_NUMBER})(?:[×x*]({_NUMBER}))?(mm|cm|m|毫米|厘米|米)"
)
_MEASURE = re.compile(
    rf"(?:全|单片)?([长宽高]度?|容量)?[:]?({_NUMBER})(mm|cm|ml|m|l|毫米|厘米|米|升|毫升)"
)
# Explicit material labels only. An unrecognised component cannot prove an exclusion.
_FAMILIES = {
    "金属": {"钢", "不锈钢", "铝合金", "铁架", "金属框"},
    "钢": {"不锈钢"},
    "塑料": {"pp", "abs", "pe", "pvc", "亚克力"},
    "木": {"榉木"},
    "纸": {"纸绳"},
    "棉": {"纯棉", "棉麻", "棉麻混纺", "棉帆布", "棉绳"},
    "棉麻": {"棉麻混纺"},
    "聚酯纤维": {"涂层聚酯纤维"},
    "尼龙": {"锦纶"},
    "皮革": {"真皮"},
}
_MATERIALS = set(_FAMILIES).union(
    *_FAMILIES.values(),
    {
        "玻璃",
        "陶瓷",
        "竹",
        "亚麻",
        "黄麻",
        "硅胶",
        "橡胶",
        "绒布",
        "植物蜡",
        "腈纶",
    },
)


def _cents(price):
    # Match the catalog's DECIMAL(10,2) range. No rounding or SPU fallback.
    if re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", str(price)):
        return int(Decimal(str(price)) * 100)
    return None


def _measure(number, scale):
    value = Decimal(number) * scale
    return int(value) if value > 0 and value == int(value) else None


def _specification(text):
    # Consume whole clauses. A cap colour, screen compatibility or approximate
    # capacity is not a claim about the whole product's exact attributes.
    for part in re.split(r"[,;、]", text):
        color = COLOR_ALIASES.get(re.sub(r"^颜色:?", "", part))
        if color:
            yield "color", color
        elif part.startswith(("颜色", "色系")) or part.endswith("色"):
            yield "color", None
        elif pack := PACK.fullmatch(part):
            yield "pack_size", pack_size(pack)
        elif size := _SIZE.fullmatch(part):
            for axis, n in zip(_AXES.values(), size.groups()[:3]):
                if n:
                    yield axis, _measure(n, _LENGTH[size[4]])
        elif measure := _MEASURE.fullmatch(part):
            label, number, unit = measure.groups()
            if unit in _VOLUME and label in (None, "容量"):
                yield "capacity", _measure(number, _VOLUME[unit])
            elif unit in _LENGTH and label != "容量":
                if label or unit in ("米", "m"):
                    yield (
                        _AXES[label[0]] if label else "length",
                        _measure(number, _LENGTH[unit]),
                    )
            elif label:
                yield "capacity" if label == "容量" else _AXES[label[0]], None
        elif part.startswith(("材质", "材料")):
            yield "material", None
        elif part.startswith(("容量", "容积")) or re.search(
            r"\d(?:ml|l|毫升|升)", part
        ):
            yield "capacity", None
        elif re.match(r"^[长宽高](?:度|:|[0-9])", part):
            yield _AXES[part[0]], None


def _normal(text):
    return "".join(unicodedata.normalize("NFKC", text).lower().split())


def _attributes(key, value):
    text = _normal(value)
    if key == "容积":
        key = "容量"
    if key in ("规格", "尺寸"):
        yield from _specification(text)
    elif key in ("颜色", "色系"):
        yield "color", COLOR_ALIASES.get(text)
    elif key in ("材质", "材料"):
        yield "material", frozenset(re.split(r"[,、/+]", text))
    elif key in ("容量", "长", "宽", "高", "长度", "宽度", "高度"):
        field = "capacity" if key == "容量" else _AXES[key[0]]
        match = _MEASURE.fullmatch(key + text)
        units = _VOLUME if field == "capacity" else _LENGTH
        yield (
            field,
            _measure(match[2], units[match[3]])
            if match and match[3] in units
            else None,
        )


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _facts(sku, product):
    entries = sku.get("sp_data")
    if entries is None:
        entries = []
    elif isinstance(entries, str):
        entries = json.loads(entries, object_pairs_hook=_unique_object)
    if not isinstance(entries, list):
        raise ValueError("sp_data")
    pairs = []
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(k), str) and entry[k].strip() for k in ("key", "value")
        ):
            raise ValueError("sp_data")
        pairs.append((entry["key"].strip(), entry["value"]))

    # Only an unambiguous single-SKU product can inherit these Java fields.
    if len(product["skus"]) == 1:
        pairs.append(("规格", product.get("sub_title") or ""))
        details = product.get("detail_desc") or ""
        if not isinstance(details, str):
            raise ValueError("detail_desc")
        for line in details.splitlines():
            key, _, value = line.partition("：")
            if key in ("材质", "规格") and value:
                pairs.append((key, value))
    facts = {}
    for key, text in pairs:
        for field, value in _attributes(key, text):
            if field in facts and facts[field] != value:
                value = None  # Conflicting evidence stays unresolved.
            facts[field] = value
    return facts


def _satisfies(value, rule):
    if value is None:
        return None
    expected = rule.value
    if rule.field == "material":
        name = _normal(expected)
        equal = name in value or not value.isdisjoint(_FAMILIES.get(name, ()))
        if not equal and (
            not value <= _MATERIALS or any(name in _FAMILIES.get(v, ()) for v in value)
        ):
            return None
    else:
        equal = value == expected
    if rule.op == "eq":
        return equal
    if rule.op == "exclude":
        return not equal
    if type(expected) is int and type(value) is int:
        if rule.op == "lte":
            return value <= expected
        if rule.op == "gte":
            return value >= expected
    return None


def _ranked(product, constraints, quantity):
    if type(quantity) is not int or quantity < 1:
        return (Verdict("unknown", reasons=("quantity",)),)
    if len({c.slot for c in constraints}) > 1 or any(c.slot < 0 for c in constraints):
        return (Verdict("unknown", reasons=("constraint",)),)
    try:
        if not isinstance(product, dict) or with_snapshot(product)[
            "snapshot"
        ] != product.get("snapshot"):
            raise ValueError("snapshot")
    except (TypeError, ValueError, RecursionError):
        return (Verdict("unknown", reasons=("snapshot",)),)

    skus = product.get("skus")
    if (
        not isinstance(skus, list)
        or not 1 <= len(skus) <= 20
        or not all(
            isinstance(s, dict) and type(s.get("id")) is int and s["id"] > 0
            for s in skus
        )
        or len({s["id"] for s in skus}) != len(skus)
    ):
        return (Verdict("unknown", reasons=("sku",)),)

    matches, unknown, conflicts = [], [], []
    for sku in skus:
        stock = sku.get("available_stock")
        cents = (
            _cents(sku.get("price"))
            if product.get("currency", "CNY") == "CNY"
            else None
        )
        try:
            facts = _facts(sku, product)
        except (ValueError, TypeError, RecursionError):
            unknown.append("spec")
            continue
        facts.update(price=cents, quantity=quantity)
        missing, failed, preference = [], [], []
        for rule in constraints:
            passed = _satisfies(facts.get(rule.field), rule)
            if not rule.hard:
                preference.append(passed is True)
            elif passed is None:
                missing.append(rule.field)
            elif not passed:
                failed.append(rule.field)
        if failed:
            conflicts.append(failed[0])
        elif type(stock) is not int or stock < 0:
            unknown.append("stock")
        elif stock < quantity:
            conflicts.insert(0, "stock")
        elif missing or cents is None:
            unknown.append(missing[0] if missing else "price")
        else:
            matches.append((preference, Verdict("match", sku["id"], cents, (), stock)))

    if matches:
        return tuple(
            v for _, v in sorted(matches, key=lambda pair: pair[0], reverse=True)
        )
    if unknown:
        return (Verdict("unknown", reasons=(unknown[0],)),)
    return (Verdict("conflict", reasons=(conflicts[0],)),)


def available_at_display_price(product):
    """Require a saleable SKU at the public card price on priced catalogues."""
    cents = _cents(product.get("price"))
    return cents is not None and any(
        v.unit_cents == cents for v in matching_skus(product, ())
    )


def check_product(
    product: dict, constraints: tuple[Constraint, ...], quantity: int = 1
) -> Verdict:
    """Check a single slot. The caller verifies freshness and the basket total."""
    return _ranked(product, constraints, quantity)[0]


def matching_skus(
    product: dict, constraints: tuple[Constraint, ...], quantity: int = 1
) -> tuple[Verdict, ...]:
    """All feasible choices in soft-preference order, stable in Java order."""
    return tuple(
        v for v in _ranked(product, constraints, quantity) if v.status == "match"
    )
