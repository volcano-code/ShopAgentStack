"""One raw shortlist per query, one frozen menu per task, independently replayable trials."""

import argparse
import asyncio
from pathlib import Path
from time import monotonic_ns
from types import SimpleNamespace

from experiments.m62 import grade, slate, stats, worker
from experiments.m62.cases import cases
from experiments.m62.protocol import (
    BUDGET,
    SPLITS,
    VERSION,
    decode,
    encode,
    environment,
    fingerprint,
    ms,
    products,
    read,
    require,
    schedule,
    write,
)
from experiments.m62.study import private, header
from shop_agent_stack import product_recall as pr
from shop_agent_stack.product_ranking import calibrate, STAGES
from . import protocol, retrieval, selector
from .grade import grade_outcome
from .contracts import evaluation_contract


async def prepare(question, previous, *, raw=None, stage="full"):
    observations = []

    async def lookup(slot):
        if raw is None:
            row = await pr.lookup(slot)
        else:
            require(len(observations) < len(raw), "missing retrieval")
            row = raw[len(observations)]
            require(row["query"] == slot, "query drift")
            row = row["ranking"]
        pr.validate(row)
        require(row["version"] == VERSION, "wrong product index")
        observations.append(dict(query=slot, ranking=row))
        return calibrate(slot, row, stage=stage)

    f = await slate.freeze(question, previous, lookup)
    hints = selector.public_hints(SimpleNamespace(question=question, previous=previous))
    for i, g in enumerate(f["groups"]):
        g["hints"] = list(hints[i])
    if f["eligible"]:
        selector.basket(selector.menu(f)).render()
    return dict(raw=observations, frozen=f)


async def inputs(folder, split, lock):
    data = read(folder / split / "input.json")
    require(
        set(data) == {"manifest", "items"} and data["manifest"] == fingerprint(lock),
        "wrong manifest",
    )
    table = {}
    for c, e in zip(cases(split), data["items"], strict=True):
        timing = ms(e["common_ms"])
        require(timing < BUDGET * 1000, "retrieval deadline")
        rebuilt = await prepare(c.question, c.previous, raw=e["raw"])
        require(
            encode(dict(case=c.id, common_ms=timing, **rebuilt)) == encode(e),
            "changed ranking or authorization",
        )
        table[c.id] = (c, e)
    return table


async def resolve(question, previous, f, seed, arm, model):
    worker.validate_model(f, "C" if selector.requested(f, arm) else "A", model)
    if model and model["status"] != "stop":
        return worker.empty(model["status"])
    try:
        picks = selector.select(f, arm, model["reply"] if model else None)
    except ValueError:
        if model is None:
            raise
        return worker.empty("blocked")
    return await worker.host(question, previous, seed, picks)


async def attempt(c, e, seed, arm, record=None):
    f = e["frozen"]
    start = monotonic_ns()
    if record is None:
        model = None
        if selector.requested(f, arm):
            model = await selector.generate(
                selector.menu(f), "", False, BUDGET - e["common_ms"] / 1000
            )
    else:
        model = record["model"]
    result = await resolve(c.question, c.previous, f, seed, arm, model)
    elapsed = worker.since(start) if record is None else ms(record["decision_ms"])
    require(elapsed >= (model["ms"] if model else 0), "invalid time")
    if elapsed + e["common_ms"] > BUDGET * 1000:
        result = dict(worker.empty("timeout"), calls=result["calls"])
    answer = dict(model=model, result=result, decision_ms=elapsed)
    require(
        record is None or encode(record) == encode(answer), "result replay mismatch"
    )
    return answer


async def collect(folder, split, lock):
    out = folder / split
    out.mkdir()
    items = []
    for c in cases(split):
        start = monotonic_ns()
        entry = await prepare(c.question, c.previous)
        items.append(dict(case=c.id, common_ms=worker.since(start), **entry))
    write(out / "input.json", dict(manifest=fingerprint(lock), items=items))
    table = await inputs(folder, split, lock)
    seed = products(folder)
    with (out / "runs.jsonl").open("x", encoding="utf8") as log:
        for key, r, arm in schedule(split):
            c, e = table[key]
            result = await attempt(c, e, seed, arm)
            print(
                encode(dict(header(lock, c, r, arm, e), attempt=result)),
                file=log,
                flush=True,
            )


def grade_terminal(c, terminal, seed):
    return grade_outcome(evaluation_contract(c), terminal, seed)


async def ablation(table, seed):
    stages = {}
    changed = []
    for stage in STAGES:
        details = {}
        slots = []
        for c, e in table.values():
            f = (await prepare(c.question, c.previous, raw=e["raw"], stage=stage))[
                "frozen"
            ]
            picks = slate.decide(f, "A")
            if stage == "full" and picks != selector.select(f, "A"):
                changed.append(c.id)
            result = await worker.host(c.question, c.previous, seed, picks)
            verdict = grade_terminal(c, result, seed)
            targets = c.targets or c.evidence
            diagnostics = []
            rankings = iter(f["rankings"])
            for i, g in enumerate(f["groups"]):
                if g["reason"] == "direct":
                    continue
                ranking = next(rankings)
                if i < len(targets):
                    diagnostic = retrieval.explain_candidate(
                        dict(ranking, allowed=g["allowed"]), (targets[i],)
                    )
                    slots.append(diagnostic)
                    diagnostics.append(dict(slot=i, **diagnostic))
            details[c.id] = dict(
                **verdict,
                picks=picks,
                outcome=result["outcome"],
                reason=f["reason"],
                diagnostics=diagnostics,
            )
        stages[stage] = dict(
            retrieval=retrieval.summarize(slots),
            tasks=len(details),
            totals={k: sum(d[k] for d in details.values()) for k in verdict},
            cases=details,
        )
    return dict(stages=stages, duplicate_changes=changed)


async def audit(folder, split, lock):
    table = await inputs(folder, split, lock)
    seed = products(folder)
    rows = []
    with (folder / split / "runs.jsonl").open(encoding="utf8") as log:
        for line, (key, r, arm) in zip(log, schedule(split), strict=True):
            c, e = table[key]
            entry = decode(line)
            record = entry.pop("attempt")
            require(
                encode(entry) == encode(header(lock, c, r, arm, e)),
                "trial order or version",
            )
            outcome = await attempt(c, e, seed, arm, record)
            f = e["frozen"]
            row = grade.measure(c, arm, r, f, outcome, e["common_ms"])
            row.update(grade_terminal(c, outcome["result"], seed))
            rows.append(row)
    summary = stats.summary(rows, tuple(table), SPLITS[split])
    failures = [
        (row["case"], row["repeat"], row["arm"]) for row in rows if not row["passed"]
    ]
    return dict(summary, failures=failures, ablation=await ablation(table, seed))


async def main(args):
    folder = args.folder
    if args.action == "lock":
        lock = protocol.freeze_trial(dict(folder=folder))
        write(folder / "manifest.json", lock)
        print(fingerprint(lock))
        return
    lock = protocol.verify(folder)
    run = args.action == "run"
    if run:
        require(args.split and args.state, "split and private demo required")
        private(args.state)
    with environment(args.state if run else None):
        for split in [args.split] if args.split else SPLITS:
            if run:
                await collect(folder, split, lock)
            report = await audit(folder, split, lock)
            summary = folder / split / "summary.json"
            if run:
                write(summary, report)
            else:
                require(encode(read(summary)) == encode(report), "summary mismatch")
            print(split, fingerprint(report), encode(report["arms"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("lock", "run", "audit"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--split", choices=list(SPLITS))
    asyncio.run(main(parser.parse_args()))
