"""Audit a frozen M6.7 trace without loading weights or running a service."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
from . import protocol as p
from .local_model import MODEL, REVISION, WEIGHT_SHA

FILES = ("plan.json", "runs.jsonl", "resources.json")
STAGES = (
    "admission",
    "queue",
    "first",
    "answer",
    "model",
    "model_queue",
    "inference",
    "tool",
    "persist",
    "commit_at",
    "tail",
)


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def canonical(line):
    obj = json.loads(line)
    check(type(obj) is dict and p.dump(obj) == line, "expected canonical trace record")
    return obj


def validate_plan(plan):
    fixed = p.frozen()
    check(
        plan.keys() == fixed.keys() | {"hardware", "model"}
        and all(p.dump(plan[k]) == p.dump(v) for k, v in fixed.items()),
        "plan or source changed",
    )
    hw, model = plan["hardware"], plan["model"]
    check(
        type(hw) is dict
        and set(hw) == {"cpu", "cpus", "ram_kib", "os", "kernel", "packages", "python"}
        and type(hw["packages"]) is dict
        and set(hw["packages"]) == {"uvicorn", "mcp", "fastapi", "httpx"},
        "hardware fields",
    )
    locks = dict(
        model=MODEL,
        revision=REVISION,
        weight_sha256=WEIGHT_SHA,
        device="cpu",
        dtype="torch.bfloat16",
        threads=2,
        interop_threads=1,
        slots=1,
        max_tokens=16,
        decode="greedy",
        thinking=False,
        warmup_requests=4,
    )
    check(
        type(model) is dict
        and model.keys()
        == locks.keys() | {"torch", "transformers", "warmup_peak_rss_kib"}
        and all(p.dump(model[k]) == p.dump(v) for k, v in locks.items()),
        "worker configuration",
    )
    for n in (model["warmup_peak_rss_kib"], hw["cpus"], hw["ram_kib"]):
        check(type(n) is int and n > 0, "hardware counter")
    for value in [
        hw["cpu"],
        hw["kernel"],
        hw["os"],
        hw["python"],
        model["torch"],
        model["transformers"],
        *hw["packages"].values(),
    ]:
        check(
            type(value) is str and re.fullmatch(r"[- a-zA-Z0-9.()+_@,]{1,160}", value),
            "hardware version",
        )


def duration(x):
    return type(x) in (int, float) and 0 <= x <= 1_000_000 and math.isfinite(x)


def validate_row(row, spec, i):
    check(
        type(row) is dict
        and set(row)
        == {
            "index",
            "case",
            "start",
            "total",
            "events",
            "retries",
            "outcome",
            "metrics",
        },
        "unexpected record fields",
    )
    for k in ("index", "case", "events", "retries"):
        check(type(row[k]) is int and row[k] >= 0, "invalid counter")
    check(
        row["index"] == i and row["case"] == i % 4 and row["retries"] <= 240, "task mix"
    )
    check(
        duration(row["start"]) and duration(row["total"]) and row["total"] > 0,
        "invalid clock",
    )
    m = row["metrics"]
    if row["outcome"] != "ok":
        check(
            row["outcome"] in ("timeout", "transport", "invalid", "replay") and m == {},
            "invalid failure",
        )
        return
    has_model = spec["engine"] == "qwen"
    check(
        row["events"] == 10 + has_model
        and type(m) is dict
        and set(m) == set(STAGES)
        and all(duration(x) for x in m.values()),
        "missing stage or event",
    )
    check(
        m["admission"] <= m["first"] <= m["answer"] <= row["total"]
        and m["commit_at"] <= m["answer"]
        and abs(m["commit_at"] + m["tail"] - row["total"]) <= 0.000003,
        "invalid client timeline",
    )
    check(
        m["admission"] >= 49 * row["retries"]
        and m["tool"] > 0
        and m["persist"] > 0
        and sum(m[k] for k in ("admission", "queue", "tool", "model", "persist"))
        <= m["commit_at"] + 0.003,
        "inconsistent stage timing",
    )
    if has_model:
        check(
            m["inference"] > 0
            and m["inference"] + m["model_queue"] <= m["model"] + 0.001,
            "missing or invalid local inference",
        )
    else:
        check(
            m["inference"] == m["model"] == m["model_queue"] == 0,
            "unexpected inference",
        )


def percentiles(values):
    if not values:
        return {"p50": None, "p95": None}
    ordered = sorted(values)
    return {f"p{q}": ordered[(q * len(ordered) - 1) // 100] for q in (50, 95)}


def describe(trials):
    all_rows = [r for rows in trials for r in rows]
    ok = [r for r in all_rows if r["outcome"] == "ok"]

    # Measure completed requests per combined wall second, not the arithmetic
    # mean of per-round rates. Include failures and all client-side backoff.
    def nanos(ms):
        return round(ms * 1_000_000)

    elapsed = sum(
        max(nanos(r["start"]) + nanos(r["total"]) for r in batch)
        - min(nanos(r["start"]) for r in batch)
        for batch in trials
    )
    check(elapsed > 0, "empty time interval")
    latency = {k: percentiles([r["metrics"][k] for r in ok]) for k in STAGES}
    latency["total"] = percentiles([r["total"] for r in ok])
    return dict(
        count=len(all_rows),
        ok=len(ok),
        completion=len(ok) / len(all_rows),
        outcomes=dict(Counter(r["outcome"] for r in all_rows)),
        backoff_requests=sum(r["retries"] > 0 for r in all_rows),
        responses_429=sum(r["retries"] for r in all_rows),
        all_attempts_ms=percentiles([r["total"] for r in all_rows]),
        seconds=elapsed / 1e9,
        throughput=len(ok) * 1e9 / elapsed,
        latency=latency,
    )


def compare(engine, n, by_group):
    arms = {arm: describe(by_group[engine, n, arm]) for arm in p.ARMS}
    a, b = arms.values()
    before, after = [x["latency"]["total"]["p95"] for x in (a, b)]
    checks = dict(
        complete=a["completion"] == b["completion"] == 1,
        p95=bool(
            before and after and 100 * round(after * 1e6) <= 85 * round(before * 1e6)
        ),
        throughput=b["throughput"] >= a["throughput"],
    )
    change = round(100 * (before - after) / before, 6) if before and after else None
    return dict(
        engine=engine,
        concurrency=n,
        **arms,
        checks=checks,
        reduction_pct=change,
        **{"pass": all(checks.values())},
    )


def audit(folder):
    manifest = canonical((folder / "manifest.json").read_text())
    check(manifest == {name: p.sha(folder / name) for name in FILES}, "trace checksum")
    plan = canonical((folder / "plan.json").read_text())
    validate_plan(plan)
    resources = canonical((folder / "resources.json").read_text())
    check(
        set(resources) == {"driver_peak_rss_kib", "drains"}
        and type(resources["driver_peak_rss_kib"]) is int
        and resources["driver_peak_rss_kib"] > 0,
        "driver resource usage",
    )
    drains = resources["drains"]
    expected = [t["seq"] for t in plan["trials"] if t["engine"] == "qwen"]
    check(
        type(drains) is list and len(drains) == len(expected),
        "incomplete drain barriers",
    )
    previous = plan["model"]["warmup_peak_rss_kib"]
    for d, seq in zip(drains, expected):
        check(
            type(d) is dict
            and set(d) == {"seq", "peak_rss_kib", "wait_ms"}
            and type(d["seq"]) is int
            and d["seq"] == seq
            and type(d["peak_rss_kib"]) is int
            and d["peak_rss_kib"] >= previous
            and duration(d["wait_ms"])
            and 0 < d["wait_ms"] <= 120_000,
            "worker barrier",
        )
        previous = d["peak_rss_kib"]
    batches = (folder / "runs.jsonl").read_text().splitlines(keepends=True)
    check(len(batches) == len(plan["trials"]), "incomplete trial set")
    by_group = {}
    for t, line in zip(plan["trials"], batches):
        record = canonical(line)
        rows = record.pop("rows", None)
        check(
            p.dump(record) == p.dump(t)
            and type(rows) is list
            and len(rows) == t["count"],
            "invalid trial order or size",
        )
        n = t["concurrency"]
        for i, r in enumerate(rows):
            validate_row(r, t, i)
            if i >= n:
                last = rows[i - n]
                check(
                    r["start"] + 0.000003 >= last["total"] + last["start"],
                    "overlap in one client",
                )
        check(
            max(row["start"] for row in rows[:n])
            < min(row["start"] + row["total"] for row in rows[:n]),
            "requested concurrency did not overlap",
        )
        by_group.setdefault((t["engine"], n, t["arm"]), []).append(rows)
    groups = [compare(e, n, by_group) for e in p.ENGINES for n in p.LEVELS]
    # A timed-out caller can leave generation in the server queue. Publish a
    # second throughput including the barrier so this cost remains visible.
    barriers = {d["seq"]: d["wait_ms"] for d in drains}
    for group in groups:
        for arm in p.ARMS:
            data = group[arm]
            wait = sum(
                barriers.get(t["seq"], 0)
                for t in plan["trials"]
                if (t["engine"], t["concurrency"], t["arm"])
                == (group["engine"], group["concurrency"], arm)
            )
            data["drain_ms"] = wait
            data["throughput_with_drain"] = data["ok"] / (data["seconds"] + wait / 1000)
    arms = [g[a] for g in groups for a in p.ARMS]
    return dict(
        schema=plan["schema"],
        trials=len(batches),
        requests=sum(a["count"] for a in arms),
        completed=sum(a["ok"] for a in arms),
        groups=groups,
        promote=all(g["pass"] for g in groups),
        resources=resources,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("audit",))
    parser.add_argument("proof", type=Path)
    options = parser.parse_args(argv)
    print(p.dump(audit(options.proof)), end="")


if __name__ == "__main__":
    main()
