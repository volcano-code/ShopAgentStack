"""Allowlisted aggregate projection. Never serialize source events or arbitrary label values."""

from collections import Counter
from math import isfinite
from tools.shop_quality.metrics import quantile

OUTCOMES = ("completed", "failed", "cancelled", "interrupted", "invalid", "timeout", "rejected", "transport")
TIMES = ("first", "total", "queue", "run", "tool", "model", "planning", "retrieval")
TERMINALS = {
    "COMPLETED": "completed",
    "FAILED": "failed",
    "STOPPED": "cancelled",
    "INTERRUPTED": "interrupted",
    "WAITING_CONFIRMATION": "invalid",
    "UNCERTAIN": "invalid",
}


def duration(value):
    if type(value) in (int, float) and 0 <= value <= 3600000 and isfinite(value):
        return round(value, 3)
    return None


def failure(result, total, accepted):
    if result not in OUTCOMES or result == "completed" or type(accepted) is not bool:
        raise ValueError("outcome")
    return dict(result=result, total=duration(total), accepted=accepted, unknown=0, fallback=0, duplicate=0)


def observe(events, *, first, total):
    terminal = []
    cursor = 0
    valid = True
    row = failure("invalid", total, True)
    row["first"] = duration(first)
    for event in events:
        eid = event.get("id")
        if type(eid) is not int or eid <= cursor:
            valid = False
        else:
            cursor = eid
        d = event["data"]
        kind = event["kind"]
        if kind == "state" and d.get("status") in TERMINALS:
            terminal.append(d)
        if kind == "usage" and d.get("usage_known") is not True:
            row["unknown"] += 1
        if kind == "delegation" and d.get("state") == "fallback":
            row["fallback"] += 1
        if kind in ("preview", "operation"):
            valid = False
    row["duplicate"] = int(len(terminal) > 1)
    if valid and len(terminal) == 1:
        end = terminal[0]
        row["result"] = TERMINALS[end["status"]]
        degraded = end.get("retrieval_fallbacks", 0)
        if type(degraded) is int and 0 <= degraded <= 2:
            row["fallback"] += degraded
        else:
            row["result"] = "invalid"
        row["run"] = duration(end.get("run_ms"))
        for k in ("queue", "tool", "model", "planning", "retrieval"):
            row[k] = duration(end.get("ops", {}).get(k))
    return row


def summary(rows, *, seconds):
    if not rows or not isfinite(seconds) or seconds <= 0:
        raise ValueError("empty measurement")
    outcomes = Counter(x["result"] for x in rows)
    if set(outcomes) - set(OUTCOMES):
        raise ValueError("invalid outcome")
    accepted = [x for x in rows if x["accepted"]]
    latency = {}
    for key in TIMES:
        values = [r[key] for r in accepted if r.get(key) is not None]
        latency[key] = {"n": len(values), "p50": quantile(values, 0.5), "p95": quantile(values, 0.95)}
    return dict(
        submitted=len(rows),
        accepted=len(accepted),
        outcomes={k: outcomes[k] for k in OUTCOMES},
        completion=outcomes["completed"] / len(accepted) if accepted else None,
        throughput=outcomes["completed"] / seconds,
        seconds=seconds,
        latency=latency,
        **{k: sum(r[k] for r in rows) for k in ("unknown", "fallback", "duplicate")},
    )


def gate(baseline, current, *, active_after_60s):
    """Compare only c4 against c4. A short probe cannot satisfy the full protocol."""
    from statistics import median

    def matrix(rows, levels):
        expected = {(n, r) for n in levels for r in (1, 2, 3)}
        if len(rows) != len(expected) or {(x["concurrency"], x["repeat"]) for x in rows} != expected:
            raise ValueError("incomplete trial matrix")
        for x in rows:
            if x["smoke"] is not False or x["version"] != 1 or x["strategy"] != "plan_execute":
                raise ValueError("incompatible trial")
            for stage, seconds in (("warmup", 60), ("measured", 300)):
                m = x[stage]
                counts = m["outcomes"]
                if (
                    not isfinite(m["seconds"])
                    or m["seconds"] < seconds
                    or set(counts) != set(OUTCOMES)
                    or any(type(i) is not int or i < 0 for i in counts.values())
                    or sum(counts.values()) != m["submitted"]
                    or not 0 < m["accepted"] <= m["submitted"]
                    or not counts["completed"] <= m["accepted"] <= m["submitted"] - counts["rejected"]
                    or m["latency"]["total"]["n"] != m["accepted"]
                    or duration(m["latency"]["total"]["p95"]) is None
                    or m["completion"] != counts["completed"] / m["accepted"]
                    or m["throughput"] != counts["completed"] / m["seconds"]
                ):
                    raise ValueError("inconsistent trial")
        groups = [x["measured"] for x in rows if x["concurrency"] == 4]
        return dict(
            p95=median(m["latency"]["total"]["p95"] for m in groups),
            throughput=sum(m["outcomes"]["completed"] for m in groups) / sum(m["seconds"] for m in groups),
            min_completion=min(m["completion"] for m in groups),
        )

    old = matrix(baseline, [4])
    new = matrix(current, [1, 4, 8, 16])
    qualified = (
        type(active_after_60s) is int
        and active_after_60s == 0
        and new["min_completion"] >= 0.99
        and all(
            x[phase]["duplicate"] == 0 and x[phase]["outcomes"]["invalid"] == 0
            for x in current
            for phase in ("warmup", "measured")
        )
    )
    reduction = 1 - new["p95"] / old["p95"] if old["p95"] else None
    return dict(
        baseline=old,
        candidate=new,
        qualified=qualified,
        reduction=reduction,
        optimized=qualified
        and old["min_completion"] >= 0.99
        and old["p95"] > 0
        and new["p95"] <= old["p95"] * 0.85
        and new["throughput"] >= old["throughput"],
    )
