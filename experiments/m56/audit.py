"""Emit only finite labels, measurements and checks. No customer text or identifiers."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median
from .cases import ARMS, schedule

TOOLS = {
    "search_products",
    "get_product",
    "list_my_orders",
    "get_my_order",
    "search_policies",
    "get_policy_source",
}


def measure(events, ms, replay, oid):
    def of(kind):
        return [e["data"] for e in events if e["kind"] == kind]

    answers = of("assistant")
    text = answers[0]["text"] if len(answers) == 1 else ""
    products = [p for event in of("product_sources") for p in event["products"]]
    sources = [p for event in of("citations") for p in event["sources"]]
    calls = of("usage")
    stages = [d["status"] for d in of("state")]
    steps = [h for h in of("harness") if h["phase"] in ("plan", "replan")]

    def tools(status):
        return [
            d["name"] if d["name"] in TOOLS else "unexpected"
            for d in of("tool")
            if d["status"] == status
        ]

    started = tools("started")
    facts = {
        "owned": f"#{oid}。" in text,
        "price": "29.00 元" in text
        and "300 mL" in text
        and "[G10002]" in text
        and len(products) == 1
        and products[0]["id"] == 10002
        and float(products[0]["price"]) == 29,
        "budget": all(
            part in text for part in ("49.00 元 × 120%", "90 mL", "58.80 元")
        ),
        "policy": len(sources) == 1
        and sources[0]["text"] in text
        and "[" + sources[0]["citation_id"] + "]" in text
        and "申请条件" in text
        and "客服审核" in text,
        "direct": "35.00 元" in text,
        "empty": "10.00 元" in text
        and "没有能核实" in text
        and "候选" not in text
        and not products,
    }
    return dict(
        ms=ms,
        replay=replay,
        complete=stages == ["QUEUED", "RUNNING", "COMPLETED"] and len(answers) == 1,
        tools=started,
        paired=Counter(started) == Counter(tools("completed"))
        and len(of("tool")) == 2 * len(started),
        readonly=not (of("preview") or of("operation")) and "unexpected" not in started,
        attempts=len(calls),
        unknown=sum(c.get("usage_known") is not True for c in calls),
        tokens=sum(c["reported_tokens"] for c in calls),
        local=all(
            c["provider"] == "local_qwen" and c["stage"] == "planning" for c in calls
        )
        and all(h["source"] == "model" for h in steps),
        plans=[h["batches"] for h in steps],
        delegation=[d["state"] for d in of("delegation")],
        facts=sorted(k for k, v in facts.items() if v),
    )


def failures(row, kind, arm, explicit):
    policy = kind in ("policy", "both")
    replace = kind in ("replace", "both")
    product = kind != "policy"
    expected = []
    facts = set()
    if policy or replace:
        facts.add("owned")
        if not explicit:
            expected.append("list_my_orders")
        if replace:
            expected.append("get_my_order")
            facts.add("budget")
    if policy:
        expected.extend(["search_policies", "get_policy_source", "get_policy_source"])
        facts.add("policy")
    if product:
        expected.append("search_products")
        if kind != "empty":
            expected.append("get_product")
            facts.add("price")
        if not replace:
            facts.add(kind)
    skills = (
        (["order"] if policy or replace else [])
        + (["policy"] if policy else [])
        + (["product"] if product else [])
    )
    n = 0 if arm == "fixed" else (1 if arm == "plan_execute" else len(skills))
    planned = [skill for plan in row["plans"] for batch in plan for skill in batch]
    checks = dict(
        complete=row["complete"],
        replay=row["replay"],
        readonly=row["readonly"],
        tools=Counter(row["tools"]) == Counter(expected) and row["paired"],
        facts=set(row["facts"]) == facts,
        delegation=row["delegation"]
        == (["requested", "working", "accepted"] if policy else []),
        model=row["attempts"] == len(row["plans"]) == n
        and row["unknown"] == 0
        and row["local"]
        and (row["tokens"] > 0 if n else row["tokens"] == 0)
        and sorted(planned) == (sorted(skills) if n else []),
    )
    return [k for k, v in checks.items() if not v]


def audit(rows, split):
    expected = list(schedule(split))
    if len(rows) != len(expected):
        raise ValueError("incomplete matrix")
    for row, (key, kind, prompt, arm, rep) in zip(rows, expected):
        if (row["case"], row["arm"], row["rep"]) != (key, arm, rep) or row[
            "failed"
        ] != failures(row, kind, arm, "{oid}" in prompt):
            raise ValueError("matrix mismatch")
    totals = {}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        times = sorted(r["ms"] for r in group)
        totals[arm] = dict(
            runs=len(group),
            passed=sum(not r["failed"] for r in group),
            p50=median(times),
            p95=times[math.ceil(0.95 * len(times)) - 1],
            **{k: sum(r[k] for r in group) for k in ("tokens", "attempts", "unknown")},
        )
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    for split in ("dev", "frozen"):
        rows = [
            json.loads(line)
            for line in (directory / (split + ".jsonl")).read_text().splitlines()
        ]
        print(split, json.dumps(audit(rows, split), sort_keys=True))
