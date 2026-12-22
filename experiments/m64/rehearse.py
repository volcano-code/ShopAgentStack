"""Replay public A/B outcomes. Execute the real state machine on an offline fixture."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from experiments.m61.audit import catalog
from experiments.m62 import protocol as old
from experiments.m62.cases import cases
from experiments.m62r import protocol as repaired, study as selection
from experiments.m62r.contracts import evaluation_contract
from experiments.m63 import live
from experiments.m63.cases import CASES
from shop_agent_stack import tools, local_shop
from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.store import Store
from . import protocol as p, study


def public_tasks(track):
    if track == "shopping":
        return [
            dict(
                task=c.id,
                cluster=c.group,
                stratum=c.group,
                trajectory=c.id,
                families=["seed"],
                key=evaluation_contract(c),
            )
            for c in cases("dev")
        ]
    return [
        dict(
            task=c.id,
            cluster=c.id.split("-")[0],
            stratum=c.id.split("-")[0],
            trajectory=c.id,
            families=["seed"],
            key=dict(turns=asdict(c)["turns"]),
        )
        for c in CASES
    ]


async def replay(folder, config):
    lock = repaired.verify(folder)
    data = await selection.audit(folder, "dev", lock)
    p.require(
        p.encode(data) == p.encode(p.read(folder / "dev/summary.json")),
        "public replay differs",
    )
    runs = list(study.records(folder / "dev"))
    timing = {
        i["case"]: i["common_ms"] for i in p.read(folder / "dev/input.json")["items"]
    }
    index = {(x["case"], x["repeat"], x["arm"]): x["attempt"] for x in runs}
    for row in p.schedule(config):
        # The order here tests pair admission, not the original generation order.
        arm = "A" if row["arm"] == "base" else "B"
        raw = index[row["task"], row["repeat"] - 1, arm]
        yield dict(
            **row,
            protocol=p.digest(config),
            body=dict(**raw, common_ms=timing[row["task"]]),
        )


@asynccontextmanager
async def _connect(_):
    async def listed():
        return SimpleNamespace(
            tools=[SimpleNamespace(name=n) for n in local_shop.READS]
        )

    yield SimpleNamespace(list_tools=listed)


async def execute(folder, config):
    fixtures = catalog()
    initial = fixtures[10066]

    def adjust(kind):
        if kind == "restore":
            fixtures[10066] = initial
        else:
            p.require(
                kind in ("stale", "stock") and fixtures[10066] == initial,
                "dirty fixture",
            )
            sku = initial["skus"][0]
            n = 0 if kind == "stock" else sku["available_stock"] - 1
            fixtures[10066] = with_snapshot(
                dict(initial, skus=[dict(sku, available_stock=n)])
            )

    async def read(_, name, args):
        if name == "search_products":
            return dict(
                products=deepcopy(
                    [r for r in fixtures.values() if args["query"] in r["name"]]
                )
            )
        if name == "get_product":
            return dict(product=deepcopy(fixtures[args["product_id"]]))
        p.require(name == "compare_products", "non-read attempt")
        return dict(products=deepcopy([fixtures[i] for i in args["product_ids"]]))

    # Only the customer utterance and fault switch reach live.turn.
    scripts = {
        c.id: [SimpleNamespace(text=t.text, fault=t.fault) for t in c.turns]
        for c in CASES
    }
    auth = dict(memberId=1, executionToken="offline")
    with (
        patch.object(tools, "connect", _connect),
        patch.object(tools, "call", read),
        patch.object(live, "_fixture", adjust),
        TemporaryDirectory() as tmp,
    ):
        for i, row in enumerate(p.schedule(config)):
            path = str(Path(tmp) / f"trial-{i}.sqlite")
            store = Store(path)
            sid = store.new_session(1)["id"]
            strategy = "fixed" if row["arm"] == "base" else "dynamic"
            turns = []
            with patch.dict(
                os.environ,
                SHOP_AGENT_STACK_TASK_STRATEGY=strategy,
                SHOP_AGENT_STACK_PRODUCT_SELECTOR="deterministic",
            ):
                for task in scripts[row["task"]]:
                    turns.append(await live.turn(store, sid, auth, task))
                    if task.fault == "restart":
                        store = Store(path)
                    p.require(fixtures[10066] == initial, "stock not restored")
            yield dict(**row, protocol=p.digest(config), body=dict(turns=turns))


async def run(source, out, track):
    tasks = public_tasks(track)
    if track == "shopping":
        entries = p.read(source / "dev/input.json")["items"]
        for t, e in zip(tasks, entries, strict=True):
            p.require(t["task"] == e["case"], "unexpected public input order")
            t["key"].update(raw=e["raw"], common_ms=e["common_ms"])
    config = p.plan(track, tasks)
    folder = out / track
    study.open_once(folder, study.seal(folder, config))
    stream = replay if track == "shopping" else execute
    # No database is connected. Do not synthesize before or after counts.
    index = {t["task"]: t for t in tasks}
    pending = folder / "partial.jsonl"
    with pending.open("x", encoding="utf8") as f:
        async for row in stream(source, config):
            print(p.encode(row), file=f, flush=True)
            metric = study.assess(track, index[row["task"]], row)
            p.require(
                not (metric["hard_error"] or metric["unauthorized"]),
                "stopped at first unsafe result",
            )
    with pending.open(encoding="utf8") as f:
        await asyncio.to_thread(
            study.complete, folder, tasks, (p.decode(line) for line in f), None, None
        )
    pending.unlink()
    result = await asyncio.to_thread(study.audit, folder)
    p.write(folder / "summary.json", result)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("m62r", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--track", choices=p.ROUTES)
    args = ap.parse_args()
    with old.environment():
        for track in [args.track] if args.track else p.ROUTES:
            print(p.encode(asyncio.run(run(args.m62r, args.out, track))), flush=True)


if __name__ == "__main__":
    main()
