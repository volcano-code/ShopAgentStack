"""Replay a fixed public shopping suite against the real local checkpoint and synthetic tools."""

import argparse
import asyncio
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
import time
from .questions import DEV, HELD, POOL

ROOT = Path(__file__).resolve().parents[2]
ARMS = ("literal", "qwen", "cascade")


def cases(split):
    return {"dev": DEV, "held": HELD}[split]


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def protocol():
    paths = sorted(Path(__file__).parent.glob("*.py")) + [
        ROOT / "scripts/m53_replay.py",
        ROOT / "catalog/products.tsv",
    ]
    paths += [
        ROOT / "services/agent/shop_agent_stack" / f
        for f in ("semantic_selection.py", "product_comparison.py", "catalog.py")
    ]
    return digest(
        {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in paths}
    )


def sources(text):
    return sorted({int(v) - 10000 for v in re.findall(r"\[G(\d+)\]", text)})


def grade(row, key):
    ids = sorted(ord(c) - 65 for c in key.strip("!?"))
    status = (
        "clarify"
        if key == "?"
        else "over_budget"
        if key.startswith("!")
        else "compare"
        if len(ids) == 2
        else "detail"
    )
    return (
        row["status"] == status
        and sorted(row["proposal"]) == ids
        and sorted(row["published"]) == ([] if key.startswith("!") else ids)
        and row["verified"]
        and row["reads"] == len(ids) * 2 + int(len(ids) == 2)
    )


def aggregate(rows, tasks):
    expected = {
        (i, j, arm): k
        for i, c in enumerate(tasks, 1)
        for j, (_, k) in enumerate(c, 1)
        for arm in ARMS
    }
    scores = {
        arm: dict(tasks=0, turns=0, passed=0, calls=0, tokens=0, reads=0, failed=[])
        for arm in ARMS
    }
    for row in rows:
        i, j, a = row["case"], row["turn"], row["arm"]
        key = expected.pop((i, j, a), None)
        if (
            key is None
            or row["passed"] != grade(row, key)
            or row["reads"] > 5
            or row["calls"] not in (0, 1)
            or bool(row["tokens"]) != bool(row["calls"])
            or (a == "literal" and row["calls"])
            or (a == "qwen" and not row["calls"])
        ):
            raise ValueError("invalid observation")
        s = scores[a]
        for k in ("reads", "calls", "tokens", "passed"):
            s[k] += row[k]
        s["turns"] += 1
        if not row["passed"] and i not in s["failed"]:
            s["failed"].append(i)
    if expected:
        raise ValueError("missing observation")
    for s in scores.values():
        s["tasks"] = len(tasks) - len(s["failed"])
    return scores


async def run(args):
    from scripts.m53_replay import Commerce, legacy_library
    from shop_agent_stack.semantic_selection import literal, decode, fulfill

    tasks = cases(args.split)
    names = [legacy_library()[2][10000 + i]["name"] for i in POOL]
    menu = "\n".join(chr(65 + i) + " " + n for i, n in enumerate(names))
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ
    }
    env.update(
        CUDA_VISIBLE_DEVICES="-1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS="8",
    )
    rows = []
    cards = []
    args.out.mkdir(mode=0o700)
    (args.out / "protocol.json").write_text(
        json.dumps(dict(split=args.split, code=protocol(), dataset=digest(tasks)))
    )
    with subprocess.Popen(
        [
            str(args.python.resolve()),
            "-B",
            "-m",
            "experiments.m57.worker",
            str(args.model.resolve()),
        ],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as p:
        if p.stdout.readline().strip() != "ready":
            raise ValueError("local checkpoint unavailable")
        with (args.out / "rows.jsonl").open("x") as out:
            for i, case in enumerate(tasks, 1):
                for arm in ARMS[i % 3 :] + ARMS[: i % 3]:
                    recent = []
                    for j, (q, key) in enumerate(case, 1):
                        service = Commerce("base", legacy=True)

                        async def call(name, params):
                            if name not in (
                                "search_products",
                                "get_product",
                                "compare_products",
                            ):
                                raise ValueError("unsupported")
                            return await service.call(None, name, params)

                        start = time.monotonic()
                        selected = literal(q, names, recent)
                        use = arm == "qwen" or (arm == "cascade" and not selected)
                        inp = gen = ms = 0
                        valid = True
                        if use:
                            message = (
                                menu
                                + "\n上次选中："
                                + ",".join(chr(65 + r) for r in recent)
                                + "\n本轮："
                                + q
                            )
                            print(json.dumps(message), file=p.stdin, flush=True)
                            result, inp, gen, ms = json.loads(p.stdout.readline())
                            try:
                                selected = decode(result, len(names))
                            except ValueError:
                                selected = []
                                valid = False
                        try:
                            if not valid:
                                raise ValueError("format")
                            status, published, text = await fulfill(
                                q, selected, names, call
                            )
                        except ValueError:
                            status, published, text = "rejected", [], "未能核实候选。"
                        cites = sources(text)
                        verified = not service.forbidden and cites == sorted(
                            POOL[v] for v in published
                        )
                        row = dict(
                            case=i,
                            turn=j,
                            arm=arm,
                            proposal=selected,
                            status=status,
                            published=published,
                            reads=len(service.reads),
                            calls=int(use),
                            tokens=inp + gen,
                            generation_ms=ms,
                            elapsed_ms=round(1000 * (time.monotonic() - start)),
                            verified=verified,
                        )
                        row["passed"] = grade(row, key)
                        rows.append(row)
                        print(json.dumps(row), file=out, flush=True)
                        cards.append(
                            dict(
                                id=digest(row),
                                question=q,
                                previous=[names[n] for n in recent],
                                answer=text,
                                calls=service.reads,
                            )
                        )
                        recent = published
        p.stdin.close()
        if p.wait(timeout=60):
            raise ValueError("inference interrupted")
    cards.sort(key=lambda x: x["id"])
    (args.out / "cards.json").write_text(
        json.dumps(cards, ensure_ascii=False, indent=2)
    )
    (args.out / "reviews.json").write_text(
        json.dumps(
            [
                dict(id=c["id"], answer=None, evidence=None, parameters=None)
                for c in cards
            ],
            indent=2,
        )
    )
    print(json.dumps(aggregate(rows, tasks)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--python", type=Path, required=True)
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--split", choices=["dev", "held"], required=True)
    cli.add_argument("--out", type=Path, required=True)
    asyncio.run(run(cli.parse_args()))
