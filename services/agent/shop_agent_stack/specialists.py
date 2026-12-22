"""Pure, bounded advice. The host owns evidence, tools, authorization and publication."""
from collections import Counter
from itertools import product

from . import skills


def _record(value, fields):
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(k) is not str or k not in fields for k in value)):
        raise ValueError("invalid_advice_record")


def _rows(value, minimum, maximum):
    if type(value) is not list or not minimum <= len(value) <= maximum:
        raise ValueError("invalid_advice_rows")


def _number(value, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError("invalid_advice_number")
    return value


def _sku(row, snapshots):
    sku = _number(row["sku"], 1)
    facts = (_number(row["unit"]), _number(row["stock"]))
    if snapshots.setdefault(sku, facts) != facts:
        raise ValueError("inconsistent_sku")
    return sku


def _candidate(payload):
    _record(payload, {"groups", "quantities"})
    groups, quantities = payload["groups"], payload["quantities"]
    _rows(groups, 1, 2)
    _rows(quantities, len(groups), len(groups))
    snapshots, options = {}, []
    for group, qty in zip(groups, quantities, strict=True):
        _rows(group, 0, 20)
        _number(qty, 1, 99)
        available = []
        for row in group:
            _record(row, {"sku", "unit", "stock"})
            sku = _sku(row, snapshots)
            if row["stock"] >= qty:
                available.append(sku)
        options.append(available)

    # At most 20 x 20 combinations. The only cross-slot constraint is a
    # shared stock pool when both slots select the same SKU.
    best = None
    for picks in product(*options):
        if len(picks) == 2 and picks[0] == picks[1] and sum(quantities) > snapshots[picks[0]][1]:
            continue
        total = sum(snapshots[sku][0] * qty for sku, qty in zip(picks, quantities, strict=True))
        if best is None or (total, picks) < best:
            best = (total, picks)
    return {"picks": list(best[1]) if best is not None else []}


def _budget(payload):
    _record(payload, {"lines", "cap"})
    lines, cap = payload["lines"], payload["cap"]
    _rows(lines, 1, 2)
    if cap is not None:
        _number(cap)
    snapshots, required = {}, Counter()
    for row in lines:
        _record(row, {"sku", "unit", "stock", "qty"})
        sku = _sku(row, snapshots)
        required[sku] += _number(row["qty"], 1, 99)
    total = sum(snapshots[sku][0] * qty for sku, qty in required.items())
    status = "ok"
    if any(qty > snapshots[sku][1] for sku, qty in required.items()):
        status = "stock"
    elif cap is not None and total > cap:
        status = "over"
    return {"status": status, "total": total}


def _policy(payload):
    _record(payload, {"claims"})
    _rows(payload["claims"], 0, 10)  # Two searches, up to five hits each.
    reviewed = {r.topic: (r.version, r.clause_no) for r in skills.RULES}
    # The supervisor verifies the first clause against the current published version.
    reviewed["after_sale_eligibility"] = (None, 1)
    sources, conflicts = {}, set()
    for claim in payload["claims"]:
        _record(claim, {"topic", "id", "version", "clause", "matches"})
        topic = claim["topic"]
        if type(topic) is not str or topic not in reviewed or type(claim["matches"]) is not bool:
            raise ValueError("invalid_advice_claim")
        source = tuple(_number(claim[k], 1) for k in ("id", "version", "clause"))
        version, clause = reviewed[topic]
        if (not claim["matches"] or sources.setdefault(topic, source) != source
                or source[2] != clause or (version is not None and source[1] != version)):
            conflicts.add(topic)
    return {"conflicts": sorted(conflicts)}


def advise(role: str, payload: dict) -> dict:
    """Accept only closed host projections. Never take a caller-defined implementation."""
    name = skills.specialist(role).name
    return {"candidate": _candidate, "budget": _budget, "policy": _policy}[name](payload)
