"""Lock -> prepare -> run -> audit. No credential, URL or provider arguments."""

import argparse
import asyncio
from pathlib import Path
from time import monotonic_ns
from .protocol import (
    SPLITS,
    VERSION,
    environment,
    fingerprint,
    read,
    write,
    encode,
    decode,
    manifest,
    products,
    require,
    ms,
    schedule,
)
from . import slate, worker, grade, stats
from .cases import cases
from shop_agent_stack import product_recall as pr


def validate(f):
    require(
        all(r["version"] == VERSION for r in f["rankings"]),
        "seed index version mismatch",
    )
    if f["eligible"]:
        worker.request(f)
    return f


async def prepare(c, lookup):
    begin = monotonic_ns()
    f = validate(await slate.freeze(c.question, c.previous, lookup))
    return dict(case=c.id, common_ms=worker.since(begin), frozen=f)


async def inputs(folder, split, lock):
    data = read(folder / split / "input.json")
    require(
        set(data) == {"manifest", "items"} and data["manifest"] == fingerprint(lock),
        "input lock",
    )
    table = {}
    for case, entry in zip(cases(split), data["items"], strict=True):
        require(
            set(entry) == {"case", "common_ms", "frozen"} and entry["case"] == case.id,
            "wrong case",
        )
        require(0 <= ms(entry["common_ms"]) < 90000, "common timing")
        validate(await slate.replay(case.question, case.previous, entry["frozen"]))
        table[case.id] = (case, entry)
    return table


def header(lock, case, r, arm, entry):
    return dict(
        case=case.id,
        repeat=r,
        arm=arm,
        manifest=fingerprint(lock),
        input=fingerprint(entry),
    )


async def collect(folder, split, lock):
    table = await inputs(folder, split, lock)
    seed = products(folder)
    with (folder / split / "runs.jsonl").open("x", encoding="utf8") as f:
        for key, r, arm in schedule(split):
            c, e = table[key]
            result = await worker.attempt(
                c.question, c.previous, e["frozen"], seed, arm, e["common_ms"]
            )
            print(
                encode(dict(header(lock, c, r, arm, e), attempt=result)),
                file=f,
                flush=True,
            )


async def audit(folder, split, lock):
    table = await inputs(folder, split, lock)
    seed = products(folder)
    rows = []
    with (folder / split / "runs.jsonl").open(encoding="utf8") as records:
        for line, (key, r, arm) in zip(records, schedule(split), strict=True):
            c, e = table[key]
            data = decode(line)
            attempt = data.pop("attempt")
            require(
                encode(data) == encode(header(lock, c, r, arm, e)),
                "schedule or lock mismatch",
            )
            f = e["frozen"]
            await worker.recheck(
                c.question, c.previous, f, seed, arm, e["common_ms"], attempt
            )
            rows.append(grade.measure(c, arm, r, f, attempt, e["common_ms"]))
    return stats.summary(rows, tuple(table), SPLITS[split]), rows


def private(state):
    from tools.shop_demo.state import load, ROOT
    from tools.shop_e2e.m54_load import target

    owner, _ = load(ROOT, state.resolve())
    target(owner["options"])
    require(
        owner["options"].get("product_recall") and not state.stat().st_mode & 0o077,
        "private product demo required",
    )


async def main(args):
    folder = args.folder
    lock = manifest(folder)
    if args.action == "lock":
        write(folder / "manifest.json", lock)
        print(fingerprint(lock))
        return
    require(
        encode(lock) == encode(read(folder / "manifest.json")),
        "code or catalogue changed",
    )
    run = args.action == "run"
    if run:
        require(args.state and args.split, "run requires a demo and split")
        private(args.state)
    with environment(args.state if run else None):
        for split in [args.split] if args.split else SPLITS:
            out = folder / split
            if run:
                out.mkdir()
                items = [await prepare(c, pr.lookup) for c in cases(split)]
                write(out / "input.json", dict(manifest=fingerprint(lock), items=items))
                await collect(folder, split, lock)
            report, _ = await audit(folder, split, lock)
            if run:
                write(out / "summary.json", report)
            else:
                require(
                    encode(report) == encode(read(out / "summary.json")),
                    "report mismatch",
                )
            print(split, encode(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["lock", "run", "audit"])
    p.add_argument("folder", type=Path)
    p.add_argument("--state", type=Path)
    p.add_argument("--split", choices=list(SPLITS))
    asyncio.run(main(p.parse_args()))
