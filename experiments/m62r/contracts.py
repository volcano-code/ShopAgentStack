"""Scoring-only annotations for the public pilot, development and history cases.

Each target already denotes one sale unit. Ordinary classifiers such as
“一件”, intended uses and words in a product name are covered by the product
labels. A pack count describes the SKU, never a multiplier on its price.
Amounts are cents, lengths millimetres and volumes millilitres.
"""

from dataclasses import asdict

from experiments.m62.cases import Case, cases


_PUBLIC = {c.id: c for split in ("pilot", "dev", "history") for c in cases(split)}


def _rule(quote, field, value, op="eq", slot=0):
    return dict(quote=quote, field=field, value=value, op=op, slot=slot, hard=True)


# Hand-labelled from the public questions. Keep the original text alongside
# each normalized requirement so unit conversions and scope can be reviewed.
_RULES = {
    "pilot-06": (_rule("最多20元", "price", 2000, "lte"),),
    "dev-12": (_rule("三支装", "pack_size", "3支"),),
    "dev-42": (_rule("合计不超过258元", "total", 25800, "lte", -1),),
    "dev-43": (
        _rule("沙米色", "color", "沙米色"),
        _rule("容量至少0.38升", "capacity", 380, "gte"),
    ),
    "dev-44": (
        _rule("容量300毫升", "capacity", 300),
        _rule("预算35元", "price", 3500, "lte"),
    ),
    "dev-45": (
        _rule("宽度不超过16厘米", "width", 160, "lte"),
        _rule("材质必须是尼龙", "material", "尼龙"),
    ),
    "dev-46": (
        _rule("材质必须是不锈钢", "material", "不锈钢"),
        _rule("容量至少1升", "capacity", 1000, "gte"),
    ),
    "dev-47": (
        _rule("只要雾蓝色", "color", "雾蓝色"),
        _rule("单价不超过70元", "price", 7000, "lte"),
    ),
    "dev-48": (
        _rule("高度至少180毫米", "height", 180, "gte"),
        _rule("预算50元", "price", 5000, "lte"),
    ),
    "dev-49": (_rule("只要深绿色", "color", "深绿色"),),
    "dev-50": (_rule("容量至少650毫升", "capacity", 650, "gte"),),
    "dev-51": (_rule("单价不超过48.99元", "price", 4899, "lte"),),
    "dev-52": (_rule("合计不超过117.99元", "total", 11799, "lte", -1),),
    "dev-53": (_rule("宽度不超过12厘米", "width", 120, "lte"),),
    "dev-54": (_rule("容量18升", "capacity", 18000),),
    "history-43": (_rule("预算49元", "price", 4900, "lte"),),
    "history-44": (_rule("最多70元", "price", 7000, "lte"),),
    "history-45": (
        _rule("每件不超过50元", "price", 5000, "lte", 0),
        _rule("每件不超过50元", "price", 5000, "lte", 1),
    ),
    "history-46": (_rule("预算只有38.99元", "price", 3899, "lte"),),
    # The original history label remains "clarify" despite the explicit cap.
    "history-54": (_rule("加起来不超过200元", "total", 20000, "lte", -1),),
}


def evaluation_contract(c: Case) -> dict:
    """Build a fresh scoring key without consulting any run or parser state."""
    if _PUBLIC.get(c.id) != c:
        raise ValueError("unreviewed public case")
    filters = [rule.copy() for rule in _RULES.get(c.id, ())]
    if any(rule["quote"] not in c.question for rule in filters):
        raise ValueError("requirement no longer present in public case")
    contract = dict(asdict(c), filters=filters)
    if c.expect in ("unknown", "conflict"):
        (reason,) = filters
        contract["expected_field"] = reason["field"]
    return contract
