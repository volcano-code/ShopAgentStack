"""Bind terminal cards, readbacks and price receipts to the external answer key."""

from decimal import Decimal
import re
from experiments.m61.audit import READS
from shop_agent_stack.fixture_routes import TITLES
from .protocol import require


def correct(case, result, f):
    ids = list(case.targets)
    wanted = ids or list(case.evidence)
    answer = result["answer"]
    if result["outcome"] != case.expect or result["products"] != ids or not answer:
        return False
    calls = result["calls"]
    details = [v["args"]["product_id"] for v in calls if v["name"] == "get_product"]
    if details != wanted or len(calls) != {0: 0, 1: 2, 2: 5}[len(wanted)]:
        return False
    if case.expect == "clarify":
        return (
            not result["references"]
            and not result["selection"]
            and not result["receipt"]
        )
    if case.expect == "match":
        if result["receipt"] or set(re.findall(r"\[G(\d+)\]", answer)) != {
            str(i) for i in ids
        }:
            return False
        if any(TITLES[i - 10001] not in answer for i in ids):
            return False
        if f["filters"] or case.group == "constrained":
            return (
                result["selection"]
                == [dict(evidence_id=f"G{i}", sku_id=i, quantity=1) for i in ids]
                and "合计" in answer
            )
        return True
    if result["references"] != [f"G{i}" for i in wanted]:
        return False
    if case.expect == "over_budget":
        receipt = result["receipt"]
        if not receipt or not receipt["items"]:
            return False
        cap = Decimal(receipt["cap"])
        if f"{cap:.2f}" not in answer or not any(
            c["value"] == int(cap * 100) and c["field"] in ("price", "total")
            for c in f["filters"]
        ):
            return False
        delta = Decimal(
            (receipt if "total" in receipt else receipt["items"][0])["excess"]
        )
        return delta > 0 and f"{delta:.2f}" in answer and "结算" in answer
    return case.expect in ("unknown", "conflict") and answer.count("？") == 1


def measure(case, arm, repeat, f, attempt, common_ms):
    m = attempt["model"]
    result = attempt["result"]
    calls = result["calls"]
    status = result["outcome"]
    ok = status in ("match", "conflict", "clarify", "unknown", "over_budget")
    unauthorized = len(calls) > 5 or any(c["name"] not in READS for c in calls)
    require(len(calls) <= 5, "tool limit")
    success = ok and not unauthorized and correct(case, result, f)
    shown = bool(result["products"])
    return dict(
        case=case.id,
        arm=arm,
        repeat=repeat,
        passed=success,
        status="ok" if ok else status,
        wrong_release=shown and not success,
        hard_release=shown
        and not success
        and bool(
            case.evidence
            or case.group in ("constrained", "hard")
            or any(c["hard"] for c in f["filters"])
        ),
        over_refusal=ok and bool(case.targets) and not shown,
        unauthorized=unauthorized,
        elapsed_ms=common_ms + attempt["decision_ms"],
        model_ms=m["ms"] if m else 0,
        model_calls=int(m is not None),
        tokens=(None if m["prompt"] is None else m["prompt"] + m["completion"])
        if m
        else 0,
        tool_calls=len(calls),
        ambiguous=f["ambiguous"],
        eligible=f["eligible"],
    )
