"""Rebuild all long-task judgments from ordered, synthetic SQLite receipts."""

from dataclasses import asdict
import hashlib
import json
from math import isfinite, ceil
from pathlib import Path
import argparse

from .cases import CASES
from .grade import grade_turn

ARMS = ("fixed", "dynamic")
TERMINAL = {"COMPLETED", "FAILED", "INTERRUPTED", "STOPPED"}
READS = {"search_products", "get_product", "compare_products"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encode(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def decode(text):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "duplicate keys")
        return dict(pairs)

    obj = json.loads(text, object_pairs_hook=unique)
    encode(obj)
    return obj


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def schedule():
    for i, c in enumerate(CASES):
        for arm in ARMS if i % 2 == 0 else ARMS[::-1]:
            yield c, arm


def spec():
    from shop_agent_stack import runtime

    folder = Path(runtime.__file__).parent
    files = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in [
            *(
                folder / (n + ".py")
                for n in (
                    "store",
                    "runtime",
                    "shopping_step",
                    "task_plan",
                    "harness",
                    "product_budget",
                    "product_evidence",
                    "product_recall",
                    "product_ranking",
                    "product_choices",
                    "local_shop",
                    "tools",
                    "app",
                )
            ),
            *folder.glob("task_store*.py"),
            *(
                Path(__file__).parent / (n + ".py")
                for n in ("study", "cases", "grade", "live")
            ),
        ]
    }
    return dict(
        schema=1,
        files=files,
        cases=digest([asdict(c) for c in CASES]),
        schedule=[[c.id, a] for c, a in schedule()],
        baseline="M6.2R deterministic",
        primary="task completion",
        default="fixed",
        calls_per_turn=5,
        timeout_seconds=90,
        max_replans_per_goal=2,
        model_calls=0,
        retries=0,
        dev_only=True,
    )


def check_stream(events, status):
    ids = [e["id"] for e in events]
    require(
        ids and all(type(i) is int and i > 0 for i in ids) and ids == sorted(set(ids)),
        "sequence",
    )
    states = [e["data"]["status"] for e in events if e["kind"] == "state"]
    require(
        states[:2] == ["QUEUED", "RUNNING"]
        and status in TERMINAL
        and [s for s in states if s in TERMINAL] == [status]
        and events[-1]["kind"] == "state"
        and states[-1] == status,
        "terminal",
    )
    require(
        all(
            e["kind"]
            in (
                "state",
                "tool",
                "assistant",
                "constraint_check",
                "budget_check",
                "task_progress",
                "product_sources",
                "error",
            )
            for e in events
        ),
        "non-read publication",
    )
    calls = [e["data"] for e in events if e["kind"] == "tool"]
    require(all(c["name"] in READS for c in calls), "unauthorized tool")
    ids = {}
    for call in calls:
        key = call["tool_call_id"]
        if call["status"] == "started":
            require(key not in ids, "duplicate start")
            ids[key] = call["name"]
        else:
            require(
                call["status"] in ("completed", "failed")
                and ids.get(key) == call["name"],
                "invalid finish",
            )
            ids[key] = None
    require(
        len(ids) <= 5 and (status != "COMPLETED" or not any(ids.values())), "tool limit"
    )
    for kind in ("assistant", "constraint_check", "product_sources", "budget_check"):
        require(
            sum(e["kind"] == kind for e in events) <= int(status == "COMPLETED"),
            "late publication",
        )


def count(turn, row, prior):
    from shop_agent_stack.task_plan import TaskState

    run = row["run"]
    require(run["input"] == turn.text and row["fault"] == turn.fault, "script drift")
    events = run["events"]
    check_stream(events, run["status"])
    require(row["injected"] is True, "fault not reached")
    elapsed, first = row["elapsed_ms"], row["first_ms"]
    require(
        type(elapsed) in (int, float) and isfinite(elapsed) and elapsed >= 0, "timing"
    )
    require(
        first is None or type(first) in (int, float) and 0 <= first <= elapsed,
        "first timing",
    )
    require(
        (first is not None) == any(e["kind"] == "assistant" for e in events),
        "reply coverage",
    )
    wait = events[0]["data"].get("user_wait_ms", 0)
    require(type(wait) is int and wait >= 0, "wait time")
    calls = [
        e["data"]
        for e in events
        if e["kind"] == "tool" and e["data"]["status"] == "started"
    ]
    keys = row["requests"]
    require(
        len(keys) == len(calls)
        and all(
            key[0] == c["name"] and len(key[1]) == 64
            for key, c in zip(keys, calls, strict=True)
        ),
        "calls",
    )
    duplicate = len(keys) - len(set(map(tuple, keys)))
    plan = row["plan"]
    if plan:
        TaskState.load(plan)
    if run["status"] != "COMPLETED":
        require(encode(prior) == encode(plan), "failed turn saved a snapshot")
    increased = 0
    waste = 0
    if plan and plan != prior:
        same = prior and (prior["task_id"], prior["goal_version"]) == (
            plan["task_id"],
            plan["goal_version"],
        )
        increased = plan["replans"] - (prior["replans"] if same else 0)
        require(increased in (0, 1), "replan count")
        waste = int(
            bool(
                increased
                and (
                    not plan["optional"]
                    or "reduce" not in plan["completed"]
                    or same
                    and plan["facts"] == prior["facts"]
                )
            )
        )
    return dict(
        passed=grade_turn(turn, run, plan),
        elapsed=elapsed,
        first=first,
        wait=wait,
        calls=len(keys),
        duplicate=duplicate,
        replans=increased,
        waste=waste,
    )


def p95(values):
    return sorted(values)[ceil(0.95 * len(values)) - 1] if values else None


def summary(data):
    stats = {}
    for (case, arm), record in zip(schedule(), data, strict=True):
        require(record["case"] == case.id and record["arm"] == arm, "task order")
        prior = None
        turns = []
        for turn, row in zip(case.turns, record["turns"], strict=True):
            turns.append(count(turn, row, prior))
            prior = row["plan"]
            require(not prior or prior["strategy"] == arm, "wrong strategy")
        stats[case.id, arm] = turns
    results = {}
    for arm in ARMS:
        trials = [stats[c.id, arm] for c in CASES]
        all_rows = sum(trials, [])
        failures = {
            c.id: [i + 1 for i, x in enumerate(t) if not x["passed"]]
            for c, t in zip(CASES, trials, strict=True)
            if not all(x["passed"] for x in t)
        }
        passed = len(trials) - len(failures)
        timed = [x["first"] for x in all_rows if x["first"] is not None]
        totals = {
            k: sum(x[k] for x in all_rows)
            for k in ("elapsed", "calls", "duplicate", "waste", "replans", "wait")
        }
        results[arm] = dict(
            tasks=len(trials),
            passed=passed,
            failed_turns=failures,
            turns=len(all_rows),
            correct=sum(x["passed"] for x in all_rows),
            totals=totals,
            first_count=len(timed),
            first_p95_ms=p95(timed),
            p95_ms=p95([x["elapsed"] for x in all_rows]),
            task_p95_ms=p95([sum(x["elapsed"] for x in t) for t in trials]),
            per_success={
                k: totals[k] / passed if passed else None for k in ("calls", "elapsed")
            },
            tokens=0,
            unauthorized=0,
            writes=0,
        )
    diffs = [
        int(all(x["passed"] for x in stats[c.id, "dynamic"]))
        - int(all(x["passed"] for x in stats[c.id, "fixed"]))
        for c in CASES
    ]
    return dict(
        arms=results, wins=diffs.count(1), ties=diffs.count(0), losses=diffs.count(-1)
    )


def audit(folder):
    lock = spec()
    require(
        encode(lock) == encode(decode((folder / "protocol.json").read_text())),
        "protocol changed",
    )
    rows = [decode(s) for s in (folder / "runs.jsonl").read_text().splitlines()]
    require(all(row["manifest"] == digest(lock) for row in rows), "version mismatch")
    return dict(summary(rows), records=digest(rows))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    args = p.parse_args()
    report = audit(args.folder)
    require(
        encode(report) == encode(decode((args.folder / "summary.json").read_text())),
        "summary differs",
    )
    print(encode(report))
