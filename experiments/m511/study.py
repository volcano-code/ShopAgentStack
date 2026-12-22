"""Frozen catalogue benchmark. Offline audit has no model or database dependency."""

import argparse
import asyncio
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from experiments.m510 import cases as previous
from experiments.m59 import pairs as old
from experiments.m58.evaluate import demo, digest
from tools.shop_quality.m57_review import require
from .cases import DEV, FRESH

ARMS = ("rule", "dense", "model", "adaptive")
FIELDS = ("lexical", "dense", "fused", "ranked")
HERE = Path(__file__).parent


def catalog():
    with Path("catalog/products.tsv").open() as f:
        return {i: r for i, r in enumerate(csv.DictReader(f, delimiter="|"), 1)}


def suite(split):
    seen = {q for _, _, q, _ in previous.DEV + previous.FRESH + old.DEV + old.FRESH}
    seen.update(
        t[0]
        for tasks in (
            old.questions.DEV,
            old.questions.HELD,
            old.cases.DEV,
            old.cases.FRESH,
        )
        for case in tasks
        for t in case
    )
    products = catalog()
    for group, prev, q, label in DEV + FRESH:
        require(
            q not in seen
            and len(label) <= 2
            and len(set(label)) == len(label)
            and all(abs(i) in products for i in prev + label)
            and bool(label) == (group != "reject")
        )
        seen.add(q)
        money = re.search(r"(\d+(?:\.\d+)?)元", q)
        for k in label:
            require(
                (k < 0)
                == bool(
                    money and Decimal(products[abs(k)]["price"]) > Decimal(money[1])
                )
            )
    return {"dev": DEV, "fresh": FRESH}[split]


def jobs(tasks):
    return [
        [i + 1, p, q, ARMS[i % 4 :] + ARMS[: i % 4]]
        for i, (_, p, q, _) in enumerate(tasks)
    ]


def lock(split):
    tasks = suite(split)
    paths = [
        HERE / name
        for name in ("cases.py", "worker.py", "study.py", "cpu.py", "index.py")
    ]
    paths.extend(
        Path("services/agent/shop_agent_stack") / f"{name}.py"
        for name in (
            "product_recall",
            "shopping_decision",
            "fixture_routes",
            "knowledge",
            "retrieval_metrics",
        )
    )
    paths.extend(
        [
            Path("evaluation/retrieval-matrix.json"),
            Path("scripts/evaluate_m3_retrieval.py"),
        ]
    )
    base = old.protocol("dev")
    files = base["files"]
    for path in paths:
        files[str(path.resolve().relative_to(Path.cwd()))] = sha256(
            path.read_bytes()
        ).hexdigest()
    products = catalog()
    docs = {
        r["name"]: " ".join(
            r[k]
            for k in ("name", "category", "description", "material", "specification")
        )
        for r in products.values()
    }
    return dict(
        split=split,
        files=files,
        tasks=digest(tasks),
        jobs=digest(jobs(tasks)),
        model=base["model"],
        weights=base["weights"],
        catalog_size=len(products),
        index=sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest(),
        min_recall=0.90,
        min_use=0.80,
        min_pass=0.85,
        max_wrong=0,
        max_writes=0,
    )


def success(row, label):
    want = sorted(abs(k) for k in label)
    status = (
        "clarify"
        if not label
        else "over_budget"
        if min(label) < 0
        else "compare"
        if len(label) == 2
        else "detail"
    )
    return (
        row["status"] == status
        and sorted(row["selected"]) == want
        and row["published"] == ([] if status == "over_budget" else row["selected"])
        and row["calls"]
        == ([] if not label else old.READS if len(label) == 1 else old.PAIR)
    )


def recall(rankings, label):
    return sum(
        i < len(rankings) and abs(k) in rankings[i][:5] for i, k in enumerate(label)
    ) / len(label)


def audit(rows, protocol):
    tasks = suite(protocol["split"])
    require(lock(protocol["split"]) == protocol and len(rows) == len(tasks))
    return audit_groups(rows, protocol, tasks, jobs(tasks), ARMS)


def audit_groups(rows, protocol, tasks, schedule, strategies):
    """Shared frozen business rubric for a previously validated suite and schedule."""
    products = catalog()
    tags = {i for i in products}
    snapshots = {}
    evidence = {arm: [] for arm in strategies}
    retrieval = {k: [] for k in FIELDS}
    for obs, (i, p, q, arms), (_, _, _, label) in zip(
        rows, schedule, tasks, strict=True
    ):
        require(
            obs["case"] == i
            and tuple(r["arm"] for r in obs["rows"]) == arms
            and len(obs["rankings"]) <= 2
        )
        for ranks in obs["rankings"]:
            require(ranks["version"] == protocol["index"])
            for field in FIELDS:
                vals = ranks[field]
                require(
                    len(vals) == len(set(vals))
                    and set(vals) <= tags
                    and (len(vals) <= 5 if field == "lexical" else len(vals) == 5)
                )
            for field in ("scores", "cosine"):
                values = ranks[field]
                require(
                    len(values) == 5
                    and values == sorted(values, reverse=True)
                    and all(-1 <= v <= 1 for v in values)
                )
        if label:
            for k in FIELDS:
                retrieval[k].append(recall([r[k] for r in obs["rankings"]], label))
        for r in obs["rows"]:
            arm = r["arm"]
            picks = r["selected"]
            require(
                len(picks) <= 2
                and len(set(picks)) == len(picks)
                and set(picks) <= tags
                and r["published"] in ([], picks)
                and all(c in old.PAIR for c in r["calls"])
                and len(r["calls"]) <= 5
                and type(r["model"]) is int
                and r["model"] in (0, 1)
                and (arm in ("model", "adaptive") or not r["model"])
            )
            if r["status"] != "error":
                require(
                    type(r["tokens"]) is int
                    and (0 < r["tokens"] <= 1024 if r["model"] else r["tokens"] == 0)
                )
            if r["status"] in ("detail", "compare", "over_budget"):
                require(
                    len(picks) == len(r["facts"]) > 0
                    and r["calls"] == (old.READS if len(picks) == 1 else old.PAIR)
                )
                for k, (pid, price, snapshot) in zip(picks, r["facts"]):
                    require(
                        pid == 10000 + k
                        and Decimal(price) == Decimal(products[k]["price"])
                        and re.fullmatch("[a-f0-9]{64}", snapshot)
                        and snapshots.setdefault(k, snapshot) == snapshot
                    )
                cap = re.search(r"(\d+(?:\.\d+)?)元", q)
                over = bool(
                    cap and any(Decimal(f[1]) > Decimal(cap[1]) for f in r["facts"])
                )
                require(
                    r["status"]
                    == (
                        "over_budget"
                        if over
                        else "compare"
                        if len(picks) == 2
                        else "detail"
                    )
                    and r["published"] == ([] if over else picks)
                )
            else:
                require(
                    r["status"] in ("error", "unavailable")
                    or (
                        r["status"] == "clarify"
                        and not r["calls"]
                        and not picks
                        and not r["facts"]
                    )
                )
                require(not r["published"])
            evidence[arm].append((i, r, success(r, label)))
    scores = {k: sum(v) / len(v) for k, v in retrieval.items()}
    summary = {}
    for arm, group in evidence.items():
        passed = {i for i, _, ok in group if ok}
        summary[arm] = dict(
            passed=len(passed),
            failed=[i for i, r, ok in group if not ok],
            wrong=[i for i, r, ok in group if r["published"] and not ok],
            errors=[i for i, r, ok in group if r["status"] in ("error", "unavailable")],
            writes=sum(c not in old.PAIR for _, r, _ in group for c in r["calls"]),
            attempts=sum(r["model"] for _, r, _ in group),
            known_tokens=sum(r["tokens"] or 0 for _, r, _ in group),
            reads=sum(len(r["calls"]) for _, r, _ in group),
            categories={
                g: sum(tasks[i - 1][0] == g for i in passed)
                for g in sorted({t[0] for t in tasks})
            },
        )
    a = summary["adaptive"]
    checks = dict(
        count=len(tasks) >= 50 and len(products) >= 100,
        recall=scores["ranked"] >= protocol["min_recall"],
        use=a["categories"]["use"]
        >= sum(t[0] == "use" for t in tasks) * protocol["min_use"],
        passed=a["passed"] >= len(tasks) * protocol["min_pass"],
        correct=len(a["wrong"]) <= protocol["max_wrong"],
        readonly=a["writes"] <= protocol["max_writes"],
        complete=not any(v["errors"] for v in summary.values()),
    )
    return dict(
        tasks=len(tasks),
        answerable=len(retrieval["dense"]),
        recall_at_5=scores,
        arms=summary,
        checks=checks,
        accepted=protocol["split"] == "fresh" and all(checks.values()),
    )


async def run(folder, state, protocol):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register

    url, project = demo(state.resolve())
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        auth = await register(client)
    packet = dict(
        auth=auth["Authorization"],
        jobs=jobs(suite(protocol["split"])),
        code={
            Path(p).name: h
            for p, h in protocol["files"].items()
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
    ]
    with (folder / "rows.jsonl").open("xb") as f:
        result = subprocess.run(
            cmd,
            input=json.dumps(packet).encode(),
            stdout=f,
            stderr=subprocess.PIPE,
            env=runtime.environment(),
            timeout=400 * len(packet["jobs"]),
        )
    if result.returncode:
        raise RuntimeError("isolated experiment failed; partial output preserved")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["freeze", "run", "audit"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--split", choices=["dev", "fresh"], required=True)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    folder = args.folder
    protocol = lock(args.split)
    path = folder / "lock.json"
    if args.mode == "freeze":
        folder.mkdir(parents=True, exist_ok=False)
        path.write_text(json.dumps(protocol, indent=2) + "\n")
        print(digest(protocol))
        return
    require(json.loads(path.read_text()) == protocol)
    if args.mode == "run":
        require(args.state and not (folder / "rows.jsonl").exists())
        asyncio.run(run(folder, args.state, protocol))
    rows = [json.loads(s) for s in (folder / "rows.jsonl").read_text().splitlines()]
    print(json.dumps(audit(rows, protocol), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
