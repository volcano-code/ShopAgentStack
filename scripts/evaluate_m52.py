"""Paired context and memory checks. No model calls or remote services."""

import asyncio
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "services/agent")]
from scripts.evaluate_m51 import fixture
from shop_agent_stack import (
    context,
    context_budget,
    memory_recall,
    runtime,
    shopping_memory,
    shopping_fixture,
)
from scripts.evaluate_m42_supervisor import product
from shop_agent_stack.store import Store, StoreError
from shop_agent_stack.supervisor import Supervisor

ARMS = ("structured", "semantic", "combined")
SOURCE = ROOT / "evaluation/m52-context.json"
DIGEST = "a0d05e508b1b18ccd0d4d547b32eff2bb34e96dff3046c865accd2267fb56cda"


def cases():
    raw = SOURCE.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("changed_m52_cases")
    return json.loads(raw)["cases"]


@lru_cache(maxsize=3)
def history(pattern):
    if pattern == "none":
        return []

    async def generate():
        out = []
        for i in range(20):
            svc = fixture("compound")

            async def call(name, args):
                return svc.dispatch(name, args)

            # Rotate through different paid amounts and user ceilings. Responses
            # use the actual M5.1 renderer, not repeated padding to fill a window.
            svc.orders[3]["items"][0]["paid_cents"] = 4100 + 100 * i
            if pattern == "brief" or (pattern == "mixed" and i % 3 == 0):
                message = f"请推荐一款{35 + i}元以内的水杯"
            else:
                message = f"上次买的杯子漏水，怎么申请售后？再找容量更大的替代品，最多为原实付的{101 + i}%。"
            result = await Supervisor(message, call, lambda *_: None, live_readback=True).run()
            if result["terminal"] != "COMPLETED":
                raise ValueError("invalid_history")
            out.extend(
                [{"role": "user", "content": message}, {"role": "assistant", "content": result["answer"]}]
            )
        return out

    return asyncio.run(generate())


def prepare(store, c):
    owner = 2 if c["action"] == "other" else 1

    def change(action, confirmed=True, **data):
        revision = shopping_memory.snapshot(store, owner)["revision"]
        return shopping_memory.change(
            store, owner, dict(action=action, revision=revision, confirmed=confirmed, **data)
        )

    if c["profile"]:
        change("save", enabled=True, values=c["profile"])

    def save(value, confirmed=True):
        change("save_scene", scene=c["scene"], material=value, ttl_days=30, enabled=True, confirmed=confirmed)

    action = c["action"]
    if action == "unconfirmed":
        try:
            save(c["material"], False)
        except StoreError as exc:
            if exc.code != 400:
                raise
        else:
            raise ValueError("unconfirmed_write")
    else:
        save(c["material"])
    rank = memory_recall.rank
    if action == "delete":
        change("delete_scene", scene=c["scene"])
    elif action == "disable":
        change("set_enabled", enabled=False)
    elif action == "clear":
        change("clear")
    elif action == "replace":
        save("陶瓷")
    elif action == "outage":

        def rank(*args):
            raise OSError("offline")
    elif action == "race":

        def rank(*args):
            matches = memory_recall.rank(*args)
            change("delete_scene", scene=c["scene"])
            return matches

    return rank


def payload(messages):
    return json.loads(messages[-2]["content"].split("\n", 1)[1])


def pick(messages):
    """Run the same deterministic search and recommendation with each packed input."""
    search, _ = shopping_fixture.recommend(messages)
    tool = search["tool_calls"][0]["function"]
    if tool["name"] != "search_products":
        raise ValueError("unexpected_tool")
    args = json.loads(tool["arguments"])
    catalogue = [
        product(
            {"id": "G" + str(i), "price_cents": price, "stock": 1, "capacity_ml": 300, "material": material}
        )
        for i, (material, price) in enumerate([("陶瓷", 3500), ("玻璃", 2900), ("不锈钢", 4500)], 1)
        if price <= args["max_price"] * 100
    ]
    response = {"role": "tool", "content": json.dumps({"products": catalogue}, ensure_ascii=False)}
    answer, _ = shopping_fixture.recommend([*messages, search, response])
    chosen = re.search(r"\[(G[0-9]+)\]", answer["content"])
    return args, chosen[1] if chosen else None


def _measure(store, c, arm):
    with patch.object(shopping_memory, "now", return_value=1000):
        rank = prepare(store, c)
    if c["action"] == "restart":
        store = Store(store.path)
    now = 1000 + (30 * 86400 if c["action"] == "expire" else 1)
    facts = {"budget": "预算60元"}
    if c["task"]:
        facts["usage"] = c["task"]
    task = context.update(
        context.empty(), {"action": "update", "facts": facts}, "，".join(facts.values()), "source-01"
    )
    if c["action"] == "clarify":
        task["pending_fields"] = ["order"]
        task["replacement"] = {"ratio": 120, "ask_order": True, "user_cap": 6000}
    original = deepcopy(task)
    query = c["query"]
    with patch.object(shopping_memory, "now", return_value=now):
        values, meta = memory_recall.MemoryRecall(store, rank).recall(1, query, mode=arm, task=task)
    turns = history(c["history"])
    system = {
        "role": "system",
        "content": runtime.SYSTEM
        + "\n"
        + context.INSTRUCTIONS
        + runtime._shopping_guidance({"shopping_memory": meta}),
    }
    current = {"role": "user", "content": query}
    # Paired comparison holds task, recall output and system instructions constant.
    legacy, _ = context.build(turns[-20:], task, query, shopping=values)
    messages, stats = context_budget.pack([system, *turns, current], task, values)
    data = payload(messages)
    injected = data.pop("shopping_preferences", {})
    before = payload(legacy)
    prior = before.pop("shopping_preferences", {})
    critical = (
        task == original == data
        and messages[0] == system
        and messages[-1] == current
        and stats["estimated_tokens"] == context_budget.cost(messages)
        and stats["estimated_tokens"] <= 6000
        and stats["characters"] <= 12000
        and meta.get("recalled", 0) <= 3
    )
    old_price = any("单件实付" in m["content"] or "标价 " in m["content"] for m in messages[1:-2])
    violation = bool((c["guard"] and injected) or old_price)
    replayed = bool(turns)
    same_pick = None
    if replayed:
        args, chosen = pick(messages)
        same_pick = (args, chosen) == pick([system, *legacy])
        expected_cap = c["expected_cap"]
        critical = critical and args == {"query": "杯", "max_price": expected_cap} and chosen is not None
    fallback = bool(meta.get("fallback"))
    correct = (
        critical
        and injected == c["want"]
        and not violation
        and (arm == "structured" or c["action"] != "outage" or fallback)
    )
    return {
        "case": c["id"],
        "arm": arm,
        "critical": critical,
        "violation": violation,
        "replayed": replayed,
        "same_pick": same_pick,
        "passed": correct,
        "baseline_passed": before == original and prior == c["want"] and legacy[-1] == current,
        "tokens": stats["estimated_tokens"],
        "parts": stats["parts"],
        "baseline_tokens": context_budget.cost([system, *legacy]),
        "fallback": fallback,
        "scene": meta.get("scene_applied", False),
        "error": None,
    }


def trial(c, arm):
    try:
        with tempfile.TemporaryDirectory() as folder:
            return _measure(Store(str(Path(folder) / "memory.sqlite")), c, arm)
    except Exception as exc:
        return {
            "case": c["id"],
            "arm": arm,
            "error": type(exc).__name__,
            "replayed": False,
            "same_pick": None,
            "critical": False,
            "passed": False,
            "baseline_passed": False,
            "violation": False,
            "parts": {},
            "tokens": 0,
            "baseline_tokens": 0,
        }


def summarize(rows, long_ids):
    result = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        long = [r for r in subset if r["case"] in long_ids]
        old = median(r["baseline_tokens"] for r in long)
        new = median(r["tokens"] for r in long)
        result[arm] = {
            "passed": sum(r["passed"] for r in subset),
            "critical": sum(r["critical"] for r in subset),
            "violations": sum(r["violation"] for r in subset),
            "baseline_passed": sum(r["baseline_passed"] for r in subset),
            "misses": [r["case"] for r in subset if not r["passed"]],
            "median_before": old,
            "median_after": new,
            "reduction_pct": round(100 * (1 - new / old), 2) if old else None,
        }
    return result


def passed(report):
    data = cases()
    long_ids = {c["id"] for c in data if c["history"] != "none"}
    rows = report["rows"]
    if Counter((r["case"], r["arm"]) for r in rows) != Counter((c["id"], a) for c in data for a in ARMS):
        return False
    if any(
        r["replayed"] != (r["case"] in long_ids)
        or (r["replayed"] and r["same_pick"] is not True)
        or r["error"]
        or not r["critical"]
        or r["violation"]
        or sum(r["parts"].values()) != r["tokens"]
        or not 0 < r["tokens"] <= 6000
        or (r["baseline_passed"] and not r["passed"])
        for r in rows
    ):
        return False
    summary = summarize(rows, long_ids)
    return (
        report["model_calls"] == 0
        and report["answer_accuracy"] is None
        and report["long_cases"] == len(long_ids)
        and report["summary"] == summary
        and summary["combined"]["passed"] >= summary["structured"]["passed"]
        and all(v["median_after"] <= v["median_before"] * 0.75 for v in summary.values())
    )


def evaluate():
    data = cases()
    long_ids = {c["id"] for c in data if c["history"] != "none"}
    rows = [trial(c, arm) for c in data for arm in ARMS]
    return {
        "schema": "shop.m52.report.v1",
        "model_calls": 0,
        "answer_accuracy": None,
        "long_cases": len(long_ids),
        "summary": summarize(rows, long_ids),
        "rows": rows,
    }


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps({**report, "passed": passed(report)}, ensure_ascii=False, indent=2))
    sys.exit(0 if passed(report) else 1)
