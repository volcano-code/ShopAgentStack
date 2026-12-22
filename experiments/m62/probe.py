"""Post-hoc dev position probe. No host, authorization changes or policy scores."""

import argparse
import asyncio
from hashlib import sha256
from math import ceil
from pathlib import Path

from . import study, worker
from .protocol import (
    BUDGET,
    DECODE,
    decode,
    encode,
    environment,
    fingerprint,
    read,
    require,
    write,
)


def schedule(table):
    jobs = []
    for key, (case, entry) in table.items():
        f = entry["frozen"]
        if (
            case.group not in ("use", "contrast")
            or not f["eligible"]
            or len(f["groups"]) != 1
        ):
            continue
        group = f["groups"][0]
        menu = group["menu"][:2]
        if len(menu) != 2:
            continue
        pair = [
            dict(case=key, order=order, hints=group["hints"], menu=ids)
            for order, ids in (("normal", menu), ("swapped", menu[::-1]))
        ]
        jobs.extend(pair[::-1] if len(jobs) % 4 else pair)
    require(jobs, "empty probe")
    return jobs


def request(job):
    return dict(eligible=True, groups=[dict(menu=job["menu"], hints=job["hints"])])


async def design(proof):
    from .report import verify_lock

    lock = verify_lock(proof)
    table = await study.inputs(proof, "dev", lock)
    jobs = schedule(table)
    plan = dict(
        schema="post-hoc-dev-position-v1",
        source=fingerprint(lock),
        inputs=fingerprint([entry for _, entry in table.values()]),
        probe=sha256(Path(__file__).read_bytes()).hexdigest(),
        worker=sha256(Path(worker.__file__).read_bytes()).hexdigest(),
        output_tokens=DECODE,
        timeout_seconds=BUDGET,
        schedule=jobs,
    )
    return table, plan


def counts(pairs):
    result = dict(
        tasks=len(pairs), target_in_menu=0, same_product=0, both_first=0, both_valid=0
    )
    for order in ("normal", "swapped"):
        result[order] = dict(
            hits=0,
            first_hits=0,
            first=0,
            valid=0,
            invalid=0,
            abstain=0,
            unavailable=0,
            timeout=0,
            length=0,
        )
    for target, pair in pairs:
        picks = []
        for order in ("normal", "swapped"):
            menu, m = pair[order]
            part = result[order]
            part["first_hits"] += menu[0] == target
            reply = m["reply"]
            if m["status"] != "stop":
                part[m["status"]] += 1
            elif reply not in ("A", "B"):
                part["abstain" if reply == "?" else "invalid"] += 1
            else:
                pick = menu[0 if reply == "A" else 1]
                part["valid"] += 1
                part["first"] += reply == "A"
                part["hits"] += pick == target
                picks.append(pick)
        original = pair["normal"][0]
        result["target_in_menu"] += target in original
        result["both_valid"] += len(picks) == 2
        result["same_product"] += len(set(picks)) == 1 and len(picks) == 2
        result["both_first"] += picks == original
    return result


def replay(out, table, plan):
    lock = fingerprint(plan)
    pairs = {}
    no_hints = set()
    models = []
    with (out / "runs.jsonl").open(encoding="utf8") as file:
        for job, line in zip(plan["schedule"], file, strict=True):
            row = decode(line)
            m = row.pop("model")
            require(
                row == dict(manifest=lock, job=fingerprint(job)), "probe order or lock"
            )
            # Reuse only the response schema for a guaranteed call, never run an arm.
            worker.validate_model(request(job), "C", m)
            models.append(m)
            key = job["case"]
            pairs.setdefault(key, {})[job["order"]] = job["menu"], m
            if not job["hints"]:
                no_hints.add(key)
    graded = {key: (table[key][0].targets[0], pair) for key, pair in pairs.items()}
    reported = sum(
        m["prompt"] + m["completion"] for m in models if m["prompt"] is not None
    )
    unknown = sum(m["prompt"] is None for m in models)
    times = sorted(m["ms"] for m in models)
    return dict(
        manifest=lock,
        responses=fingerprint(models),
        all=counts(graded.values()),
        no_hints=counts([graded[k] for k in no_hints]),
        cost=dict(
            model_calls=len(models),
            tokens=None if unknown else reported,
            reported_tokens=reported,
            unknown_usage=unknown,
            model_ms=sum(times),
            p95_ms=times[ceil(0.95 * len(times)) - 1],
        ),
    )


async def audit(proof, out):
    with environment():
        table, plan = await design(proof)
        require(
            encode(read(out / "manifest.json")) == encode(plan), "probe plan mismatch"
        )
        summary = replay(out, table, plan)
        require(
            encode(read(out / "summary.json")) == encode(summary),
            "probe summary mismatch",
        )
        return summary


async def collect(proof, out, state):
    study.private(state)
    with environment(state):
        table, plan = await design(proof)
        out.mkdir()
        write(out / "manifest.json", plan)
        lock = fingerprint(plan)
        with (out / "runs.jsonl").open("x", encoding="utf8") as file:
            for job in plan["schedule"]:
                model = await worker.generate(request(job), BUDGET)
                print(
                    encode(dict(manifest=lock, job=fingerprint(job), model=model)),
                    file=file,
                    flush=True,
                )
        write(out / "summary.json", replay(out, table, plan))


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("proof", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--state", type=Path)
    args = p.parse_args()
    if args.state is not None:
        await collect(args.proof, args.out, args.state)
    print(encode(await audit(args.proof, args.out)))


if __name__ == "__main__":
    asyncio.run(main())
