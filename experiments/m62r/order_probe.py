"""Paired diagnostics on the original M6.2 dev raw top two. Never publish cards.

A valid proposal is an A/B answer, even if the frozen policy forbids it.
"first" and letter counts use valid proposals. Both-hit counts span all tasks,
while "same_product" and "both_first" are conditional on two valid replies.
"""

import argparse
import asyncio
from dataclasses import asdict
from hashlib import sha256
from math import ceil
from pathlib import Path
from types import SimpleNamespace

from shop_agent_stack.product_recall import TITLES
from experiments.m62 import probe, study, worker
from experiments.m62.cases import cases
from experiments.m62.protocol import (
    BUDGET,
    DECODE,
    ROOT,
    decode,
    encode,
    environment,
    fingerprint,
    read,
    require,
    write,
)
from experiments.m62.report import ARCHIVE

from . import selector

DEV_SHA = "37a91a5b639822528a0edf595adcecd4525a41c2418c3bfd83be1deb775fa9e6"
SCHEDULE_SHA = "87bcae561ab68b125167ef291af1ee0a3d0769839e07d7f185259fd76fd64ac9"
TITLES_SHA = "675aacd0a1fcdf239f24a83916e95731df4f416e661193acffc7e1001be77247"

# The position-only pairs preserve each product's letter while moving its line.
PAIRS = {
    "order_ab": ("normal_ab", "swapped_ab"),
    "order_ba": ("normal_ba", "swapped_ba"),
    "position_ab": ("normal_ab", "swapped_ba"),
    "position_ba": ("normal_ba", "swapped_ab"),
    "labels_normal": ("normal_ab", "normal_ba"),
    "labels_swapped": ("swapped_ab", "swapped_ba"),
    "ranking_prompt": ("normal_ab", "ranked"),
    "hints_normal": ("normal_ab", "new_normal"),
    "hints_swapped": ("swapped_ab", "new_swapped"),
    "order_new": ("new_normal", "new_swapped"),
}


def schedule(table):
    old = probe.schedule(table)
    require(fingerprint(old) == SCHEDULE_SHA, "original probe schedule changed")
    normal = [j for j in old if j["order"] == "normal"]
    require(len(normal) == len({j["case"] for j in normal}) == 29, "probe size")
    jobs = []
    for i, job in enumerate(normal):
        key = job["case"]
        case = table[key][0]
        (new,) = selector.public_hints(
            SimpleNamespace(question=case.question, previous=case.previous)
        )
        original = job["menu"]
        swapped = original[::-1]
        old_words = job["hints"]
        block = [
            dict(
                case=key,
                condition=name,
                menu=menu,
                labels=labels,
                ordered=name == "ranked",
                hints=hints,
            )
            for name, menu, labels, hints in (
                ("normal_ab", original, "AB", old_words),
                ("swapped_ab", swapped, "AB", old_words),
                ("normal_ba", original, "BA", old_words),
                ("swapped_ba", swapped, "BA", old_words),
                ("ranked", original, "AB", old_words),
                ("new_normal", original, "AB", list(new)),
                ("new_swapped", swapped, "AB", list(new)),
            )
        ]
        # Each 14-task cycle balances both ordinal position and pair precedence.
        offset = (i // 2) % len(block)
        block = block[offset:] + block[:offset]
        jobs.extend(block[::-1] if i % 2 else block)
    return jobs


def request(job):
    groups = ((tuple(job["hints"]), tuple(job["menu"])),)
    return groups, job["labels"], job["ordered"]


def design(proof):
    # Verify the original bytes directly. Current retrieval cannot re-create an
    # old slate and must never be used to choose or alter these two products.
    lock = read(proof / "manifest.json")
    require(fingerprint(lock) == ARCHIVE, "original manifest changed")
    raw = (proof / "dev" / "input.json").read_bytes()
    require(sha256(raw).hexdigest() == DEV_SHA, "original input changed")
    data = decode(raw)
    require(data["manifest"] == ARCHIVE, "input manifest")
    dev = cases("dev")
    require(
        fingerprint([asdict(c) for c in dev]) == lock["labels"]["dev"],
        "dev labels changed",
    )
    require(fingerprint(TITLES) == TITLES_SHA, "catalogue changed")
    table = {}
    for case, entry in zip(dev, data["items"], strict=True):
        require(entry["case"] == case.id, "dev order")
        table[case.id] = case, entry
    jobs = schedule(table)
    # Check the vocabulary, letters and titles before the first generation.
    prompts = [selector.basket(*request(j)) for j in jobs]
    files = (
        [
            "experiments/m62/" + name + ".py"
            for name in (
                "cases",
                "probe",
                "protocol",
                "report",
                "study",
                "slate",
                "worker",
            )
        ]
        + [
            "services/agent/shop_agent_stack/" + name + ".py"
            for name in (
                "product_choices",
                "product_recall",
                "product_language",
                "local_shop",
                "local_planner",
                "fixture_routes",
                "shopping_decision",
                "product_constraints",
            )
        ]
        + ["experiments/m62r/order_probe.py", "experiments/m62r/selector.py"]
    )
    plan = dict(
        schema="m62r-dev-raw-position-v1",
        source=ARCHIVE,
        dev_sha256=DEV_SHA,
        original_schedule=SCHEDULE_SHA,
        titles=TITLES_SHA,
        files={name: sha256((ROOT / name).read_bytes()).hexdigest() for name in files},
        prompts=fingerprint([(p.instruction(), p.render()) for p in prompts]),
        expected_model={
            k: lock[k] for k in ("model", "weights", "device", "seed", "generation")
        },
        output_tokens=DECODE,
        timeout_seconds=BUDGET,
        retries=0,
        pairs=PAIRS,
        schedule=jobs,
    )
    return table, plan


def proposal(job, model, target, allowed):
    status = model["status"]
    if model["ms"] > BUDGET * 1000:
        status = "timeout"
    letter = model["reply"]
    if status == "stop":
        if letter in ("A", "B"):
            status = "valid"
        else:
            status = "abstain" if letter == "?" else "invalid"
    index = job["labels"].index(letter) if status == "valid" else None
    pick = job["menu"][index] if index is not None else None
    return dict(
        status=status,
        pick=pick,
        hit=pick == target,
        first=index == 0,
        letter=letter if pick is not None else None,
        unauthorized=pick is not None and pick not in allowed,
        first_hit=job["menu"][0] == target,
        hints=bool(job["hints"]),
    )


def counts(rows):
    result = {
        k: sum(r["status"] == k for r in rows)
        for k in ("valid", "abstain", "invalid", "timeout", "unavailable", "length")
    }
    return dict(
        result,
        hints=sum(r["hints"] for r in rows),
        hits=sum(r["hit"] for r in rows),
        first_hits=sum(r["first_hit"] for r in rows),
        first=sum(r["first"] for r in rows),
        letter_a=sum(r["letter"] == "A" for r in rows),
        letter_b=sum(r["letter"] == "B" for r in rows),
        unauthorized=sum(r["unauthorized"] for r in rows),
        unauthorized_hits=sum(r["unauthorized"] and r["hit"] for r in rows),
    )


def paired(pairs):
    valid = [
        (a, b) for a, b in pairs if a["pick"] is not None and b["pick"] is not None
    ]
    return dict(
        both_valid=len(valid),
        same_product=sum(a["pick"] == b["pick"] for a, b in valid),
        both_first=sum(a["first"] and b["first"] for a, b in valid),
        same_letter=sum(a["letter"] == b["letter"] for a, b in valid),
        both_hits=sum(a["hit"] and b["hit"] for a, b in pairs),
        left_only_hits=sum(a["hit"] and not b["hit"] for a, b in pairs),
        right_only_hits=sum(b["hit"] and not a["hit"] for a, b in pairs),
    )


def summary(rows):
    conditions = sorted({c for pair in PAIRS.values() for c in pair})
    return dict(
        tasks=len(rows),
        target_in_menu=sum(
            r["normal_ab"]["first_hit"] or r["swapped_ab"]["first_hit"] for r in rows
        ),
        conditions={k: counts([r[k] for r in rows]) for k in conditions},
        pairs={k: paired([(r[a], r[b]) for r in rows]) for k, (a, b) in PAIRS.items()},
    )


def replay(out, table, plan):
    lock = fingerprint(plan)
    by_case = {}
    models = []
    with (out / "runs.jsonl").open(encoding="utf8") as file:
        for job, line in zip(plan["schedule"], file, strict=True):
            row = decode(line)
            require(
                isinstance(row, dict) and isinstance(row.get("model"), dict),
                "probe record",
            )
            model = row.pop("model")
            require(
                row == dict(manifest=lock, job=fingerprint(job)), "probe order or lock"
            )
            worker.validate_model(probe.request(job), "C", model)
            models.append(model)
            key = job["case"]
            case, entry = table[key]
            allowed = entry["frozen"]["groups"][0]["allowed"]
            by_case.setdefault(key, {})[job["condition"]] = proposal(
                job, model, case.targets[0], allowed
            )
    rows = list(by_case.values())
    reported = sum(
        m["prompt"] + m["completion"] for m in models if m["prompt"] is not None
    )
    unknown = sum(m["prompt"] is None for m in models)
    times = sorted(m["ms"] for m in models)
    return dict(
        manifest=lock,
        responses=fingerprint(models),
        all=summary(rows),
        no_hints=summary([r for r in rows if not r["normal_ab"]["hints"]]),
        no_new_hints=summary([r for r in rows if not r["new_normal"]["hints"]]),
        cost=dict(
            model_calls=len(models),
            tokens=None if unknown else reported,
            reported_tokens=reported,
            unknown_usage=unknown,
            model_ms=sum(times),
            p95_ms=times[ceil(0.95 * len(times)) - 1],
        ),
    )


def audit(proof, out):
    with environment():
        table, plan = design(proof)
        require(
            encode(read(out / "manifest.json")) == encode(plan), "probe plan mismatch"
        )
        result = replay(out, table, plan)
        require(
            encode(read(out / "summary.json")) == encode(result),
            "probe summary mismatch",
        )
        return result


async def collect(proof, out, state):
    study.private(state)
    with environment(state):
        table, plan = design(proof)
        out.mkdir()
        write(out / "manifest.json", plan)
        lock = fingerprint(plan)
        with (out / "runs.jsonl").open("x", encoding="utf8") as file:
            for job in plan["schedule"]:
                model = await selector.generate(*request(job), BUDGET)
                worker.validate_model(probe.request(job), "C", model)
                print(
                    encode(dict(manifest=lock, job=fingerprint(job), model=model)),
                    file=file,
                    flush=True,
                )
        write(out / "summary.json", replay(out, table, plan))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    if args.state is not None:
        asyncio.run(collect(args.proof, args.out, args.state))
    print(encode(audit(args.proof, args.out)))


if __name__ == "__main__":
    main()
