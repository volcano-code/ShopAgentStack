"""Frozen paired scheduler. This module runs without a model or a database."""

from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import random
import resource

SEED = 670322
LEVELS = (1, 4, 8, 16)
ENGINES = ("fixed", "qwen")
ARMS = ("poll", "wake")
ROOT = Path(__file__).resolve().parents[2]
SOURCES = (
    "experiments/m67/protocol.py",
    "experiments/m67/driver.py",
    "experiments/m67/local_model.py",
    "tools/shop_e2e/m54_load.py",
    "catalog/products.tsv",
    *(
        f"services/agent/shop_agent_stack/{name}.py"
        for name in (
            "app",
            "runtime",
            "run_metrics",
            "observability",
            "local_shop",
            "product_recall",
            "tools",
            "providers",
            "store",
        )
    ),
)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def schedule():
    rng = random.Random(SEED)
    result = []
    for engine in ENGINES:
        pairs = [(n, r) for n in LEVELS for r in (1, 2, 3)]
        rng.shuffle(pairs)
        # Each concurrency gets both AB and BA. Balance starts within an engine.
        starts = [0, 0, 1, 1]
        rng.shuffle(starts)
        orders = {}
        for n, start in zip(LEVELS, starts):
            orders[n] = [0, 1, start]
            rng.shuffle(orders[n])
        for n, r in pairs:
            first = orders[n][r - 1]
            for i in (first, 1 - first):
                result.append(
                    dict(
                        seq=len(result),
                        engine=engine,
                        arm=ARMS[i],
                        concurrency=n,
                        repeat=r,
                        count=max(4, n),
                    )
                )
    return result


def frozen():
    return dict(
        schema="shop-m67-v1",
        seed=SEED,
        trials=schedule(),
        cases=["保温杯", "切菜板", "运动水瓶", "杯刷"],
        history=0,
        poll_ms=500,
        gate=dict(min_completion=1, p95_ratio_max=0.85, throughput_ratio_min=1),
        sources={p: sha(ROOT / p) for p in SOURCES},
    )


def dump(data):
    return (
        json.dumps(
            data,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    )


def system():
    cpu = next(
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith("model name")
    )
    return dict(
        cpu=cpu,
        cpus=len(os.sched_getaffinity(0)),
        ram_kib=int(Path("/proc/meminfo").read_text().split()[1]),
        os=platform.system(),
        kernel=platform.release(),
        python=platform.python_version(),
        packages={
            name: version(name) for name in ("mcp", "uvicorn", "fastapi", "httpx")
        },
    )


def main(argv):
    import argparse
    import asyncio
    from .driver import run

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    source, out = args.worker.resolve(), args.out
    if not (source / "model.sock").is_socket():
        raise ValueError("start the local worker first")
    meta = json.loads((source / "metadata.json").read_text())
    from .local_model import MODEL, REVISION, WEIGHT_SHA

    if not (
        meta["model"] == MODEL
        and meta["revision"] == REVISION
        and meta["weight_sha256"] == WEIGHT_SHA
        and meta["device"] == "cpu"
        and meta["slots"] == 1
    ):
        raise ValueError("unexpected worker")
    plan = dict(frozen(), hardware=system(), model=meta)
    out.mkdir(parents=True, exist_ok=False)
    (out / "plan.json").write_text(dump(plan))
    with (out / "runs.jsonl").open("x") as log:

        def save(t, rows):
            log.write(dump(dict(t, rows=rows)))
            log.flush()
            print(
                t["seq"],
                t["engine"],
                t["concurrency"],
                t["arm"],
                sum(r["outcome"] == "ok" for r in rows),
                "/",
                len(rows),
                flush=True,
            )

        drains = asyncio.run(run(plan["trials"], source, save))
    (out / "resources.json").write_text(
        dump(
            dict(
                drains=drains,
                driver_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        )
    )
    manifest = {p: sha(out / p) for p in ("plan.json", "runs.jsonl", "resources.json")}
    (out / "manifest.json").write_text(dump(manifest))
