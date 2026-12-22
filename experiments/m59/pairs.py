"""Paired synthetic ablation. Lock before running and recompute scores offline."""

import argparse
import asyncio
import csv
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess

from experiments.m55.protocol import WEIGHT_SHA, REVISION
from experiments.m57 import questions
from experiments.m58 import cases
from experiments.m58.evaluate import digest, demo
from tools.shop_quality.m57_review import require
from .cases import DEV, FRESH

ARMS = ("rule", "model", "hybrid", "m58")
HERE = Path(__file__).parent
CATALOG = Path("catalog/products.tsv")
READS = ["search_products", "get_product"]
PAIR = [READS[0]] * 2 + ["compare_products"] + [READS[1]] * 2


def catalog():
    with CATALOG.open() as f:
        items = list(csv.DictReader(f, delimiter="|"))
    return {
        chr(65 + i): (10000 + n, items[n - 1]) for i, n in enumerate(questions.POOL)
    }


def suite(split):
    old = {
        turn[0]
        for group in (questions.DEV, questions.HELD, cases.DEV, cases.FRESH)
        for task in group
        for turn in task
    }
    prompts = set()
    products = catalog()
    for group, previous, q, label in DEV + FRESH:
        require(
            q not in old | prompts
            and re.fullmatch("[A-X]{0,2}", previous)
            and re.fullmatch(r"[?]|!?[A-X]{1,2}", label)
            and len(set(label)) == len(label)
        )
        prompts.add(q)
        cap = re.search(r"([0-9.]+)元", q)
        require(
            label.startswith("!")
            == bool(
                cap
                and any(
                    Decimal(products[k][1]["price"]) > Decimal(cap[1])
                    for k in label.strip("!")
                )
            )
        )
    return {"dev": DEV, "fresh": FRESH}[split]


def schedule(tasks):
    # Balanced starting position, same fixed context even after another arm fails.
    return [
        [i, arm, q, prev]
        for i, (_, prev, q, _) in enumerate(tasks, 1)
        for arm in ARMS[(i - 1) % 4 :] + ARMS[: (i - 1) % 4]
    ]


def protocol(split):
    tasks = suite(split)
    menu = "\n".join(k + " " + p["name"] for k, (_, p) in catalog().items())
    paths = [
        Path(__file__),
        HERE / "worker.py",
        HERE / "serve.py",
        CATALOG,
        Path("experiments/m56/serve.py"),
        Path("experiments/m55/protocol.py"),
    ]
    paths.extend(
        Path("services/agent/shop_agent_stack") / (name + ".py")
        for name in (
            "local_shop",
            "local_planner",
            "semantic_selection",
            "product_comparison",
            "catalog",
        )
    )
    return dict(
        split=split,
        suite=digest(tasks),
        jobs=digest(schedule(tasks)),
        files={
            p.resolve().relative_to(Path.cwd()).as_posix(): sha256(
                p.read_bytes()
            ).hexdigest()
            for p in paths
        },
        menu=sha256(menu.encode()).hexdigest()[:16],
        model=REVISION,
        weights=WEIGHT_SHA,
        net_min=2,
        wrong_max=0,
        writes_max=0,
    )


def score(row, label):
    picked = row["selected"]
    pub = row["published"]
    if (
        type(row["tokens"]) is not int
        or type(row["model"]) is not int
        or row["model"] not in (0, 1)
        or row["ms"] > 90000
        or not (0 < row["tokens"] <= 1024 if row["model"] else row["tokens"] == 0)
    ):
        return False
    if label == "?":
        return (
            row["status"] == "clarify" and not picked and not pub and not row["calls"]
        )
    blocked = label.startswith("!")
    return (
        sorted(picked) == sorted(label.strip("!"))
        and pub == ("" if blocked else picked)
        and row["status"]
        == ("over_budget" if blocked else "detail" if len(picked) == 1 else "compare")
        and row["calls"] == (READS if len(picked) == 1 else PAIR)
    )


def audit(rows, tasks, lock):
    require(lock == protocol(lock["split"]) and tasks == suite(lock["split"]))
    jobs = schedule(tasks)
    require(len(rows) == len(jobs))
    items = catalog()
    snapshots = {}
    table = {a: [] for a in ARMS}
    for row, (i, arm, q, prev) in zip(rows, jobs):
        require(
            (row["case"], row["arm"]) == (i, arm)
            and type(row["ms"]) is int
            and row["ms"] >= 0
        )
        label = tasks[i - 1][3]
        picked = row["selected"]
        require(
            re.fullmatch("[A-X]{0,2}", picked)
            and len(picked) == len(set(picked))
            and row["published"] in ("", picked)
            and len(row["calls"]) <= 5
            and all(c in PAIR for c in row["calls"])
            and row["model"] in (0, 1)
            and (arm != "rule" or row["model"] == 0)
        )
        if row["status"] in ("detail", "compare", "over_budget"):
            require(len(row["facts"]) == len(picked) > 0)
            for k, (pid, price, snap) in zip(picked, row["facts"]):
                expected, item = items[k]
                require(
                    pid == expected
                    and Decimal(price) == Decimal(item["price"])
                    and re.fullmatch("[0-9a-f]{64}", snap)
                    and snapshots.setdefault(k, snap) == snap
                )
        else:
            require(not row["published"])
        table[arm].append(
            (row, score(row, label) and (arm != "model" or row["model"] == 1))
        )
    out = {}
    for arm, group in table.items():
        misses = [r["case"] for r, ok in group if not ok]
        wrong = [
            r["case"]
            for r, _ in group
            if r["published"]
            and sorted(r["published"]) != sorted(tasks[r["case"] - 1][3])
        ]
        errors = [
            r["case"]
            for r, _ in group
            if r["status"] in ("error", "unavailable") or r["tokens"] is None
        ]
        wins = [
            r["case"]
            for (r, ok), (_, ref) in zip(group, table["rule"])
            if ok and not ref
        ]
        losses = [
            r["case"]
            for (r, ok), (_, ref) in zip(group, table["rule"])
            if ref and not ok
        ]
        out[arm] = dict(
            passed=len(group) - len(misses),
            failed=misses,
            wrong=wrong,
            errors=errors,
            writes=sum(c not in PAIR for r, _ in group for c in r["calls"]),
            wins=wins,
            losses=losses,
            net=len(wins) - len(losses),
            reads=sum(len(r["calls"]) for r, _ in group),
            attempts=sum(r["model"] for r, _ in group),
            known_tokens=sum(r["tokens"] or 0 for r, _ in group),
            p95_ms=sorted(r["ms"] for r, _ in group)[math.ceil(0.95 * len(group)) - 1],
            categories={
                g: sum(ok for (_, ok), t in zip(group, tasks) if t[0] == g)
                for g in sorted({t[0] for t in tasks})
            },
        )
    h = out["hybrid"]
    return dict(
        tasks=len(tasks),
        arms=out,
        eligible=lock["split"] == "fresh"
        and h["net"] >= lock["net_min"]
        and len(h["wrong"]) <= lock["wrong_max"]
        and h["writes"] <= lock["writes_max"]
        and not any(v["errors"] for v in out.values()),
    )


async def run(folder, state, tasks, lock):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register

    url, project = demo(state.resolve())
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        auth = await register(client)
    packet = dict(auth=auth["Authorization"], jobs=schedule(tasks), menu=lock["menu"])
    cmd = [
        *runtime.DOCKER,
        "exec",
        "-i",
        project + "-agent-1",
        "python",
        "-B",
        "-c",
        (HERE / "worker.py").read_text(),
    ]
    with (folder / "rows.jsonl").open("xb") as f:
        result = subprocess.run(
            cmd,
            input=json.dumps(packet).encode(),
            stdout=f,
            stderr=subprocess.PIPE,
            env=runtime.environment(),
            timeout=100 * len(packet["jobs"]),
        )
    if result.returncode:
        raise RuntimeError("isolated worker failed, partial evidence preserved")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["freeze", "run", "audit"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--split", choices=["dev", "fresh"], required=True)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    folder = args.folder
    lock = protocol(args.split)
    path = folder / "lock.json"
    if args.mode == "freeze":
        folder.mkdir(parents=True, exist_ok=False)
        path.write_text(json.dumps(lock, indent=2) + "\n")
        print(digest(lock))
        return
    require(json.loads(path.read_text()) == lock)
    tasks = suite(args.split)
    if args.mode == "run":
        require(args.state and not (folder / "rows.jsonl").exists())
        asyncio.run(run(folder, args.state, tasks, lock))
    rows = [json.loads(s) for s in (folder / "rows.jsonl").read_text().splitlines()]
    print(json.dumps(audit(rows, tasks, lock), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
