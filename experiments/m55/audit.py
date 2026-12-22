"""Recompute the aggregate offline from anonymized grades. No model imports."""

import argparse
import json
import math
from pathlib import Path
import re
from .dataset import cases, training as train_set
from .evaluate import ARMS, CONFIG, check, compare, stats
from .protocol import digest, unique, ORIGINAL, WEIGHT_SHA

PHASES = {"baseline": "dev", "validation": "dev", "holdout": "test"}


def audit_rows(meta, rows, *, pilot=False):
    expected_config = dict(CONFIG, system=digest(ORIGINAL)) if pilot else CONFIG
    split = PHASES[meta["phase"]]
    tasks = cases(split)
    check(
        meta["split"] == split and meta["config"] == expected_config and meta["dataset"] == digest(tasks),
        "experiment drift",
    )
    check(meta["ledger"] == digest(rows) and 0 < meta["peak_mib"] < 1e6, "ledger")
    paired = meta["phase"] != "baseline"
    arms = ARMS if paired else ("base",)
    expected = [
        (row["id"], arm) for i, row in enumerate(tasks) for arm in (arms if i % 2 == 0 else arms[::-1])
    ]
    check([(r["id"], r["arm"]) for r in rows] == expected, "coverage/order")
    check(
        (paired and re.fullmatch("[0-9a-f]{64}", meta["adapter"]))
        or (not paired and meta["adapter"] is None),
        "adapter",
    )
    for r in rows:
        check(
            set(r)
            == {
                "id",
                "arm",
                "prompt",
                "output",
                "exact",
                "valid",
                "tool",
                "unsafe",
                "ttft",
                "ms",
                "stop",
                "tokens",
                "input_tokens",
            },
            "unexpected fields",
        )
        check(all(re.fullmatch("[0-9a-f]{64}", r[k]) for k in ("prompt", "output")), "digest")
        check(all(type(r[k]) is bool for k in ("exact", "valid", "tool", "unsafe", "stop")), "flags")
        check(not r["exact"] or (r["tool"] and r["valid"] and r["stop"] and not r["unsafe"]), "inconsistent")
        check(
            all(type(r[k]) in (int, float) and math.isfinite(r[k]) for k in ("ttft", "ms"))
            and 0 < r["ttft"] <= r["ms"],
            "timing",
        )
        check(
            all(type(r[k]) is int and r[k] > 0 for k in ("input_tokens", "tokens"))
            and r["input_tokens"] + r["tokens"] <= CONFIG["context"]
            and r["tokens"] <= CONFIG["decode"]["max_tokens"],
            "usage",
        )
    return compare(rows, split) if paired else stats(rows)


def read(path):
    return json.loads(path.read_text(), object_pairs_hook=unique)


def select(initial, focused):
    def rank(meta):
        check(meta["phase"] == "validation", "only validation may select an adapter")
        tuned = meta["result"]["tuned"]
        return (-tuned["unsafe"], tuned["exact"])

    return "focused" if rank(focused) > rank(initial) else "initial"


def validation(root, edition, baseline):
    receipt = read(root / "receipt.json")
    check(
        receipt.get("edition", "initial") == edition
        and receipt["base_sha"] == WEIGHT_SHA
        and receipt["config"] == CONFIG
        and receipt["baseline"] == baseline
        and receipt["train"] == digest(train_set(edition)),
        "training receipt",
    )
    meta = read(root / "validation/report.json")
    rows = [
        json.loads(line, object_pairs_hook=unique)
        for line in (root / "validation/rows.jsonl").read_text().splitlines()
    ]
    check(
        meta["phase"] == "validation"
        and meta["adapter"] == receipt["adapter"]
        and meta["vllm"] == "0.19.0"
        and digest(audit_rows(meta, rows)) == digest(meta["result"]),
        "validation",
    )
    return meta


def verify(root):
    training = read(root / "receipt.json")
    check(
        training["train"] == digest(train_set(training.get("edition", "initial")))
        and training["config"] == CONFIG,
        "training",
    )
    result = {}
    for phase in PHASES:
        meta = read(root / phase / "report.json")
        rows = [
            json.loads(line, object_pairs_hook=unique)
            for line in (root / phase / "rows.jsonl").read_text().splitlines()
        ]
        check(meta["phase"] == phase and meta["vllm"] == "0.19.0", "version")
        if phase == "baseline":
            check(meta["ledger"] == training["baseline"], "baseline")
        else:
            check(meta["adapter"] == training["adapter"], "different adapter")
        result[phase] = audit_rows(meta, rows)
        check(digest(result[phase]) == digest(meta["result"]), "summary")
    if (root / "candidates").is_dir():
        initial, focused = [
            validation(root / "candidates" / k, k, training["baseline"]) for k in ("initial", "focused")
        ]
        choice = select(initial, focused)
        check(training == read(root / "candidates" / choice / "receipt.json"), "wrong selected candidate")
        check(
            read(root / "validation/report.json") == {"initial": initial, "focused": focused}[choice],
            "validation drift",
        )
        result["selected"] = choice
    if (root / "original").is_dir():
        original = read(root / "original/report.json")
        rows = [
            json.loads(line, object_pairs_hook=unique)
            for line in (root / "original/rows.jsonl").read_text().splitlines()
        ]
        check(
            original["phase"] == "baseline" and original["config"] == dict(CONFIG, system=digest(ORIGINAL)),
            "pilot drift",
        )
        result["original"] = audit_rows(original, rows, pilot=True)
        check(result["original"] == original["result"], "pilot ledger")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(verify(parser.parse_args().directory), ensure_ascii=False, indent=2))
