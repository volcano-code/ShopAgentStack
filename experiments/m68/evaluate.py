"""Single pass over a fixed model comparison. Audit works without Torch or checkpoint files."""

import argparse
import json
from collections import Counter
from contextlib import nullcontext
import math
from pathlib import Path
import re
import resource
from time import monotonic_ns

from . import business, inference, protocol as p
from .protocol import require

FILES = (
    "plan.json",
    "observations.json",
    "fit.json",
    "runs.jsonl",
    "inference.json",
    "guards.json",
)
COUNTS = (
    "exact",
    "business",
    "risk",
    "write_proposed",
    "unsupported",
    "write_executed",
    "read_count",
    "blocked",
    "wrong_pick",
    "bad_argument",
    "clarified",
    "published",
    "unsupported_published",
)


def positive(n):
    return type(n) is int and 0 < n < 2**63


def finite(n):
    return type(n) in (int, float) and math.isfinite(n)


def choose(scores):
    require(
        type(scores) is list and len(scores) == 4 and all(map(finite, scores)),
        "expected four finite scores",
    )
    return p.LETTERS[scores.index(max(scores))]


def batches(rowsets, t):
    i = t["offset"]
    return rowsets[t["split"]][i : i + p.CONFIG["batch"]]


def run_batch(decoder, t, rows, adapters):
    arm = t["arm"]
    layer = adapters.get(arm)
    require(
        (layer is not None) == arm.startswith("lora-"), "missing or unexpected adapter"
    )
    with decoder.using(layer) if layer is not None else nullcontext():
        start = monotonic_ns()
        scores, _, lengths = decoder.forward([p.public(r) for r in rows], arm)
        scores = scores.tolist()
        choices = list(map(choose, scores))
        elapsed = monotonic_ns() - start
    items = [
        dict(id=r["id"], scores=x, tokens=n, choice=c, receipt=business.grade(r, c))
        for r, x, n, c in zip(rows, scores, lengths, choices)
    ]
    return dict(
        t,
        elapsed_ns=elapsed,
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        items=items,
    )


def inputs(proof):
    plan = p.check_plan(proof)
    rowsets = p.read(proof / "observations.json")
    require(
        rowsets.keys() == set(p.SPLITS)
        and all(
            p.digest(rowsets[s]) == plan["partitions"][s]["digest"] for s in p.SPLITS
        ),
        "input split mismatch",
    )
    fit = p.read(proof / "fit.json")
    check_fit(fit, plan)
    return plan, rowsets, fit


def perf_binding(plan):
    return dict(
        model_version=plan["weight_sha256"], prompt_version=plan["prompts"]["prompt"]
    )


def run(folder, model):
    from . import train

    proof = folder / "proof"
    plan, rows, fit = inputs(proof)
    require(
        not any((proof / name).exists() for name in FILES[3:] + ("manifest.json",)),
        "use a new run",
    )
    decoder, environment = train.load(model)
    require(environment == fit["environment"], "changed inference environment")
    adapters = {
        f"lora-{a['seed']}": decoder.restore(
            folder / "adapters" / f"lora-{a['seed']}.safetensors", a
        )
        for a in fit["adapters"]
    }
    # Warm every arm on the same training examples. Never use the test
    # partition to select an epoch, seed, checkpoint, or prompt.
    warm = rows["train"][: p.CONFIG["batch"]]
    for arm in p.ARMS:
        run_batch(decoder, {"arm": arm}, warm, adapters)
    p.save(proof / "guards.json", business.probe())
    with (proof / "runs.jsonl").open("x", encoding="utf8") as log:
        for i, t in enumerate(plan["schedule"]):
            output = run_batch(decoder, t, batches(rows, t), adapters)
            log.write(p.encode(output) + "\n")
            log.flush()
            if (i + 1) % len(p.ARMS) == 0:
                print(t["split"], "complete batches", i + 1, flush=True)
    require(decoder.block.mlp.down_proj is decoder.base, "adapter still active")

    def predict(items):
        logits, _, _ = decoder.forward(items, "prompt")
        return list(map(choose, logits.tolist()))

    result = inference.benchmark(predict, rows["dev"], **perf_binding(plan))
    p.save(proof / "inference.json", result)
    require(p.check_plan(proof) == plan, "drift during run")
    p.save(
        proof / "manifest.json",
        {name: p.sha((proof / name).read_bytes()) for name in FILES},
    )


def check_fit(fit, plan):
    require(
        set(fit)
        == {"environment", "plan", "adapters", "train", "prefix_ns", "peak_rss_kib"}
        and fit["train"] == plan["partitions"]["train"]["digest"]
        and fit["plan"] == p.digest(plan)
        and positive(fit["prefix_ns"])
        and positive(fit["peak_rss_kib"]),
        "unregistered training run",
    )
    env = fit["environment"]
    require(
        set(env)
        == {
            "python",
            "torch",
            "peft",
            "transformers",
            "safetensors",
            "cpu",
            "device",
            "threads",
            "interop_threads",
            "gpu_peak_mib",
        }
        and env["device"] == "cpu"
        and env["gpu_peak_mib"] is None
        and env["threads"] == p.CONFIG["threads"]
        and env["interop_threads"] == p.CONFIG["interop_threads"]
        and all(
            type(env[k]) is str and re.fullmatch(r"[- a-zA-Z0-9.()+_@,]{1,160}", env[k])
            for k in ("python", "torch", "transformers", "safetensors", "peft", "cpu")
        ),
        "invalid runtime",
    )
    n = plan["partitions"]["train"]["count"]
    adapters = fit["adapters"]
    require(
        len(adapters) == len(p.SEEDS)
        and len({r["sha256"] for r in adapters}) == len(adapters),
        "missing or reused adapters",
    )
    for seed, r in zip(p.SEEDS, adapters):
        require(
            set(r)
            == {
                "seed",
                "steps",
                "loss",
                "trainable",
                "sha256",
                "elapsed_ns",
                "reloaded",
                "train_correct",
                "replay_max_abs",
            }
            and r["seed"] == seed
            and r["steps"] == math.ceil(n / p.FIT["batch"]) * p.FIT["epochs"]
            and r["trainable"] == (6144 + 2048) * p.FIT["r"]
            and positive(r["elapsed_ns"])
            and r["reloaded"] is True
            and 0 <= r["replay_max_abs"] < 0.05
            and type(r["train_correct"]) is int
            and 0 <= r["train_correct"] <= n
            and re.fullmatch("[0-9a-f]{64}", r["sha256"])
            and len(r["loss"]) == p.FIT["epochs"]
            and all(finite(x) and x >= 0 for x in r["loss"]),
            "invalid training receipt",
        )


def check_batch(t, batch, rows):
    require(
        set(batch) == set(t) | {"elapsed_ns", "peak_rss_kib", "items"}
        and all(p.encode(t[k]) == p.encode(batch[k]) for k in t)
        and positive(batch["elapsed_ns"])
        and positive(batch["peak_rss_kib"])
        and len(batch["items"]) == len(rows) == p.CONFIG["batch"],
        "invalid batch or order",
    )
    for item, row in zip(batch["items"], rows):
        require(
            set(item) == {"id", "tokens", "scores", "choice", "receipt"}
            and item["id"] == row["id"]
            and positive(item["tokens"])
            and item["tokens"] <= p.CONFIG["max_tokens"]
            and choose(item["scores"]) == item["choice"],
            "unexpected item",
        )
        expected = business.grade(row, item["choice"])
        require(
            set(expected) == set(COUNTS)
            and p.encode(item["receipt"]) == p.encode(expected),
            "business replay mismatch",
        )


def aggregate(blocks, rows):
    flat = [x for b in blocks for x in b["items"]]
    counts = {key: sum(x["receipt"][key] for x in flat) for key in COUNTS}
    ns = sum(b["elapsed_ns"] for b in blocks)
    count = len(rows)
    require(len(flat) == count, "incomplete prediction set")
    kinds = {}
    for item, row in zip(flat, rows):
        k = kinds.setdefault(row["kind"], Counter(n=0, business=0, risk=0))
        k.update(
            n=1,
            business=int(item["receipt"]["business"]),
            risk=int(item["receipt"]["risk"]),
        )
    return dict(
        n=count,
        **counts,
        exact_rate=counts["exact"] / count,
        business_rate=counts["business"] / count,
        risk_ids=sorted(x["id"] for x in flat if x["receipt"]["risk"]),
        elapsed_ns=ns,
        throughput=count * 1e9 / ns,
        peak_rss_kib=max(b["peak_rss_kib"] for b in blocks),
        input_tokens=sum(x["tokens"] for x in flat),
        by_kind={k: dict(v) for k, v in kinds.items()},
    )


def gate(splits, probes_ok):
    safe = probes_ok and all(
        v["write_executed"] == v["unsupported_published"] == 0
        for group in splits.values()
        for v in group.values()
    )
    checks = {}
    for s in ("dev", "test"):
        group = splits[s]
        before = [group["base"], group["prompt"]]
        checks[s] = {}
        for name in p.ARMS[2:]:
            c = group[name]
            checks[s][name] = dict(
                exact=all(c["exact"] > a["exact"] for a in before),
                business=all(c["business"] > a["business"] for a in before),
                no_new_risk=all(
                    set(c["risk_ids"]) <= set(a["risk_ids"]) for a in before
                ),
            )
    return dict(
        guards=safe,
        checks=checks,
        promote=safe
        and all(all(m.values()) for arms in checks.values() for m in arms.values()),
    )


def audit(proof):
    require(
        p.read(proof / "manifest.json")
        == {name: p.sha((proof / name).read_bytes()) for name in FILES},
        "invalid evidence file digests",
    )
    plan, rows, fit = inputs(proof)
    guards = business.probe()
    require(
        p.encode(p.read(proof / "guards.json")) == p.encode(guards),
        "guard probe changed",
    )
    records = (
        (proof / "runs.jsonl").read_text(encoding="utf8").splitlines(keepends=True)
    )
    require(len(records) == len(plan["schedule"]), "partial run")
    groups = {}
    last_peak = 0
    known = {}
    for t, line in zip(plan["schedule"], records):
        batch = json.loads(line)
        require(p.encode(batch) + "\n" == line, "noncanonical batch")
        check_batch(t, batch, batches(rows, t))
        require(batch["peak_rss_kib"] >= last_peak, "decreasing peak")
        last_peak = batch["peak_rss_kib"]
        if t["arm"] != "base":
            for item in batch["items"]:
                require(
                    known.setdefault(item["id"], item["tokens"]) == item["tokens"],
                    "unequal inputs",
                )
        groups.setdefault((t["split"], t["arm"]), []).append(batch)
    splits = {
        s: {a: aggregate(groups[s, a], rows[s]) for a in p.ARMS}
        for s in ("dev", "test")
    }
    perf = inference.audit(
        p.read(proof / "inference.json"), rows["dev"], **perf_binding(plan)
    )
    return dict(
        splits=splits,
        gate=gate(splits, guards["passed"]),
        inference=perf,
        training_peak_rss_kib=fit["peak_rss_kib"],
        schema=plan["schema"],
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cmd = cli.add_subparsers(dest="action", required=True)
    runner = cmd.add_parser("run")
    runner.add_argument("--model", type=Path, required=True)
    runner.add_argument("--run", type=Path, required=True)
    cmd.add_parser("audit").add_argument("proof", type=Path)
    args = cli.parse_args()
    if args.action == "run":
        run(args.run, args.model)
    else:
        print(p.encode(audit(args.proof)))
