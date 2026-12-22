"""Paired complex-language acceptance and historical regression."""

import argparse
import asyncio
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import unicodedata

from experiments.m511 import study as base
from tools.shop_quality.m57_review import require
from .cases import DEV, FRESH

HERE = Path(__file__).parent
ARMS = ("legacy", "current")


def normalize(q):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", q).lower())


def suite(split):
    old = base.old
    seen = {
        normalize(q)
        for _, _, q, _ in base.DEV
        + base.FRESH
        + base.previous.DEV
        + base.previous.FRESH
        + old.DEV
        + old.FRESH
    }
    seen.update(
        normalize(turn[0])
        for group in (
            old.questions.DEV,
            old.questions.HELD,
            old.cases.DEV,
            old.cases.FRESH,
        )
        for task in group
        for turn in task
    )
    products = base.catalog()
    for group, prev, q, label in DEV + FRESH:
        require(
            normalize(q) not in seen
            and len(label) <= 2
            and len(set(map(abs, label))) == len(label)
            and all(abs(i) in products for i in prev + label)
            and bool(label) == (group != "reject")
        )
        seen.add(normalize(q))
        money = re.search(r"(\d+(?:\.\d+)?)元", q)
        for k in label:
            require(
                (k < 0)
                == bool(
                    money and Decimal(products[abs(k)]["price"]) > Decimal(money[1])
                )
            )
    return {"dev": DEV, "fresh": FRESH, "regression": base.FRESH}[split]


def jobs(tasks):
    return [
        [i + 1, p, q, ARMS if i % 2 == 0 else ARMS[::-1]]
        for i, (_, p, q, _) in enumerate(tasks)
    ]


def protocol(split):
    tasks = suite(split)
    lock = base.lock("fresh")
    for path in (
        Path(__file__),
        HERE / "worker.py",
        HERE / "cases.py",
        Path("services/agent/shop_agent_stack/product_language.py"),
    ):
        lock["files"][str(path.resolve().relative_to(Path.cwd()))] = sha256(
            path.read_bytes()
        ).hexdigest()
    return dict(
        lock,
        split=split,
        tasks=base.digest(tasks),
        jobs=base.digest(jobs(tasks)),
        min_shape=0.95,
    )


def audit(rows, lock):
    tasks = suite(lock["split"])
    require(lock == protocol(lock["split"]) and len(rows) == len(tasks))
    groups = {arm: [] for arm in ARMS}
    snapshots = {}
    for obs, (i, _, _, order) in zip(rows, jobs(tasks), strict=True):
        require(obs["case"] == i and tuple(r["arm"] for r in obs["rows"]) == order)
        for record in obs["rows"]:
            for rank in record["rankings"]:
                joint = rank.get("joint", [])
                require(
                    len(set(joint)) == len(joint) and set(joint) <= set(rank["ranked"])
                )
            result = record["result"]
            for pid, price, snap in result["facts"]:
                require(snapshots.setdefault(pid, (price, snap)) == (price, snap))
            groups[record["arm"]].append(
                dict(case=i, rankings=record["rankings"], rows=[result])
            )
    stats = {}
    success = {}
    checks = {}
    for arm, records in groups.items():
        schedule = [[i, p, q, ("adaptive",)] for i, p, q, _ in jobs(tasks)]
        result = base.audit_groups(records, lock, tasks, schedule, ("adaptive",))
        data = result["arms"]["adaptive"]
        shape = [
            i + 1
            for i, (r, (_, _, _, label)) in enumerate(zip(records, tasks))
            if label and len(r["rankings"]) != len(label)
        ]
        rate = 1 - len(shape) / result["answerable"]
        success[arm] = set(range(1, len(tasks) + 1)) - set(data["failed"])
        stats[arm] = dict(
            data,
            shape_rate=rate,
            shape_failed=shape,
            recall=result["recall_at_5"]["ranked"],
            answerable=result["answerable"],
        )
        if arm == "current":
            checks = dict(result["checks"], shape=rate >= lock["min_shape"])
    checks["complete"] = not any(v["errors"] for v in stats.values())
    return dict(
        tasks=len(tasks),
        arms=stats,
        wins=sorted(success["current"] - success["legacy"]),
        losses=sorted(success["legacy"] - success["current"]),
        checks=checks,
        accepted=lock["split"] == "fresh" and all(checks.values()),
    )


async def run(folder, state, lock):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register

    url, project = base.demo(state.resolve())
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        auth = await register(client)
    packet = dict(
        auth=auth["Authorization"],
        jobs=jobs(suite(lock["split"])),
        code={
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
        (base.HERE / "worker.py").read_text(),
    ]
    with (folder / "rows.jsonl").open("xb") as f:
        result = subprocess.run(
            cmd,
            input=json.dumps(packet).encode(),
            stdout=f,
            stderr=subprocess.PIPE,
            env=runtime.environment(),
            timeout=260 * len(packet["jobs"]),
        )
    if result.returncode:
        raise RuntimeError("worker failed, partial evidence preserved")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["freeze", "run", "audit"])
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--split", choices=["dev", "fresh", "regression"], required=True
    )
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    folder = args.folder
    lock = protocol(args.split)
    path = folder / "lock.json"
    if args.mode == "freeze":
        folder.mkdir(parents=True, exist_ok=False)
        path.write_text(json.dumps(lock, indent=2) + "\n")
        print(base.digest(lock))
        return
    require(json.loads(path.read_text()) == lock)
    if args.mode == "run":
        require(args.state and not (folder / "rows.jsonl").exists())
        asyncio.run(run(folder, args.state, lock))
    rows = [json.loads(s) for s in (folder / "rows.jsonl").read_text().splitlines()]
    print(json.dumps(audit(rows, lock), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
