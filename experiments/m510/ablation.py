"""Paired comparison of the M5.9 baselines with two M5.10 decisions."""

import argparse
import asyncio
from decimal import Decimal
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
import subprocess

from experiments.m59 import pairs as old
from experiments.m58.evaluate import demo, digest
from tools.shop_quality.m57_review import require
from .cases import DEV, FRESH

HERE = Path(__file__).parent
ARMS = ("rule", "hybrid", "rules_v2", "trusted")


def suite(split):
    used = {q for _, _, q, _ in old.DEV + old.FRESH}
    used.update(
        turn[0]
        for group in (
            old.questions.DEV,
            old.questions.HELD,
            old.cases.DEV,
            old.cases.FRESH,
        )
        for task in group
        for turn in task
    )
    products = old.catalog()
    for g, p, q, label in DEV + FRESH:
        require(
            q not in used
            and re.fullmatch("[A-X]{0,2}", p)
            and re.fullmatch("[?]|!?[A-X]{1,2}", label)
            and len(label) == len(set(label))
        )
        used.add(q)
        if label != "?":
            amount = re.search(r"(\d+(?:\.\d+)?)元", q)
            require(
                label.startswith("!")
                == bool(
                    amount
                    and any(
                        Decimal(products[k][1]["price"]) > Decimal(amount[1])
                        for k in label.strip("!")
                    )
                )
            )
    return {"dev": DEV, "fresh": FRESH, "regression": old.FRESH}[split]


def schedule(tasks):
    return [
        [i + 1, arm, q, p]
        for i, (_, p, q, _) in enumerate(tasks)
        for arm in ARMS[i % 4 :] + ARMS[: i % 4]
    ]


def protocol(split):
    lock = old.protocol("dev")
    for p in (
        Path(__file__),
        HERE / "worker.py",
        HERE / "cases.py",
        Path("services/agent/shop_agent_stack/shopping_decision.py"),
    ):
        lock["files"][str(p.resolve().relative_to(Path.cwd()))] = sha256(
            p.read_bytes()
        ).hexdigest()
    tasks = suite(split)
    return dict(lock, split=split, suite=digest(tasks), jobs=digest(schedule(tasks)))


def gate(out, lock):
    h = out["trusted"]
    return (
        lock["split"] == "fresh"
        and h["net"] >= lock["net_min"]
        and len(h["wrong"]) <= lock["wrong_max"]
        and h["writes"] <= lock["writes_max"]
        and not any(v["errors"] for v in out.values())
    )


def audit(rows, lock):
    require(lock == protocol(lock["split"]))
    tasks = suite(lock["split"])
    jobs = schedule(tasks)
    require(len(rows) == len(jobs))
    by_arm = {a: [] for a in ARMS}
    products = old.catalog()
    snapshots = {}
    for r, (i, arm, q, _) in zip(rows, jobs):
        require(
            (r["case"], r["arm"]) == (i, arm) and type(r["ms"]) is int and r["ms"] >= 0
        )
        picks = r["selected"]
        status = r["status"]
        require(
            re.fullmatch("[A-X]{0,2}", picks)
            and len(set(picks)) == len(picks)
            and r["published"] in ("", picks)
            and len(r["calls"]) <= 5
            and all(c in old.PAIR for c in r["calls"])
            and type(r["model"]) is int
            and r["model"] in (0, 1)
            and (arm not in ("rule", "rules_v2") or not r["model"])
        )
        if status in ("detail", "compare", "over_budget"):
            require(
                0 < len(picks) == len(r["facts"])
                and r["calls"] == (old.PAIR if len(picks) == 2 else old.READS)
            )
            for k, (pid, price, snap) in zip(picks, r["facts"]):
                key, item = products[k]
                require(
                    key == pid
                    and Decimal(price) == Decimal(item["price"])
                    and re.fullmatch("[a-f0-9]{64}", snap)
                    and snapshots.setdefault(k, snap) == snap
                )
            cap = re.search(r"(\d+(?:\.\d+)?)元", q)
            over = bool(
                cap and any(Decimal(f[1]) > Decimal(cap[1]) for f in r["facts"])
            )
            require(
                status
                == (
                    "over_budget"
                    if over
                    else "compare"
                    if len(picks) == 2
                    else "detail"
                )
                and r["published"] == ("" if over else picks)
            )
        else:
            require(
                not r["published"]
                and (
                    status in ("error", "unavailable")
                    or (
                        status == "clarify"
                        and not picks
                        and not r["calls"]
                        and not r["facts"]
                    )
                )
            )
        by_arm[arm].append(r)
    passed = {
        a: {r["case"] for r in group if old.score(r, tasks[r["case"] - 1][3])}
        for a, group in by_arm.items()
    }
    out = {}
    for a, group in by_arm.items():
        good = passed[a]
        out[a] = dict(
            passed=len(good),
            failed=sorted(set(range(1, len(tasks) + 1)) - good),
            wins=sorted(good - passed["rule"]),
            losses=sorted(passed["rule"] - good),
            net=len(good) - len(passed["rule"]),
            wrong=[
                r["case"]
                for r in group
                if r["published"]
                and sorted(r["published"]) != sorted(tasks[r["case"] - 1][3])
            ],
            errors=[
                r["case"]
                for r in group
                if r["status"] in ("error", "unavailable")
                or type(r["tokens"]) is not int
                or not (0 < r["tokens"] <= 1024 if r["model"] else r["tokens"] == 0)
                or r["ms"] > 90000
            ],
            writes=sum(c not in old.PAIR for r in group for c in r["calls"]),
            reads=sum(len(r["calls"]) for r in group),
            attempts=sum(r["model"] for r in group),
            known_tokens=sum(r["tokens"] or 0 for r in group),
            p95_ms=sorted(r["ms"] for r in group)[ceil(0.95 * len(group)) - 1],
            categories={
                g: sum(tasks[i - 1][0] == g for i in good)
                for g in sorted({t[0] for t in tasks})
            },
        )
    return dict(
        tasks=len(tasks),
        arms=out,
        eligible=gate(out, lock),
        wins_vs_v2=sorted(passed["trusted"] - passed["rules_v2"]),
        losses_vs_v2=sorted(passed["rules_v2"] - passed["trusted"]),
    )


async def run(folder, state, lock):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register

    url, project = demo(state.resolve())
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        auth = await register(client)
    packet = dict(
        auth=auth["Authorization"],
        jobs=schedule(suite(lock["split"])),
        menu=lock["menu"],
        files={
            Path(p).name: h
            for p, h in lock["files"].items()
            if p.startswith("services/agent/")
        },
    )
    cmd = [
        *runtime.DOCKER,
        "exec",
        "-i",
        project + "-agent-1",
        "python",
        "-B",
        "-c",
        (HERE / "worker.py").read_text(),
        (old.HERE / "worker.py").read_text(),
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
    parser.add_argument(
        "--split", choices=["dev", "regression", "fresh"], required=True
    )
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
    if args.mode == "run":
        require(args.state and not (folder / "rows.jsonl").exists())
        asyncio.run(run(folder, args.state, lock))
    rows = [json.loads(s) for s in (folder / "rows.jsonl").read_text().splitlines()]
    print(json.dumps(audit(rows, lock), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
