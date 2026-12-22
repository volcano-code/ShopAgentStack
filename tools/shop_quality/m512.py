"""Recompute archived synthetic observations without starting services or models."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from experiments.m59 import review
from experiments.m511 import live as recall
from experiments.m5116 import live, study
from tools.shop_quality.m57_review import require


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_pair(split, actual, saved):
    # Compare serialized values because Python considers True equal to 1.
    require(json.dumps(actual, sort_keys=True) == json.dumps(saved, sort_keys=True))
    if split == "fresh":
        require(actual["accepted"] is True)
    elif split == "regression":
        require(all(actual["checks"].values()) and not actual["losses"])


def check_live(result, *, require_model=False):
    require(result["replay"] is True and result["readonly"] is True)
    require(result["failed"] == [])
    if require_model:
        require(type(result["model_calls"]) is int and result["model_calls"] > 0)


def pairs(folder, split):
    path = folder / split
    lock = load_json(path / "lock.json")
    require(lock["split"] == split)
    rows = [json.loads(line) for line in (path / "rows.jsonl").read_text().splitlines()]
    result = study.audit(rows, lock)
    check_pair(split, result, load_json(path / "summary.json"))
    return {
        "tasks": result["tasks"],
        "passed": {key: arm["passed"] for key, arm in result["arms"].items()},
        "wins": len(result["wins"]),
        "losses": len(result["losses"]),
    }


def audit(root, human=None):
    historical = root / "m5116"
    paired = {k: pairs(historical, k) for k in ("dev", "fresh", "regression")}
    checks = {
        "previous": live.verify(historical / "live.jsonl"),
        "language": live.verify(root / "live.jsonl"),
        "recall": recall.verify(root / "recall.jsonl"),
    }
    for name, check in checks.items():
        check_live(check, require_model=name == "recall")
    notes = root / "p0"
    digests = (notes / "ratings.sha256").read_text().splitlines()
    require(
        digests
        == [
            sha256((notes / f"{k}-ai.json").read_bytes()).hexdigest() + f"  {k}-ai.json"
            for k in review.CARDS
        ]
    )
    reviews = {}
    for key in review.CARDS:
        reviews[key] = review.check(
            root / "original",
            key,
            notes / f"{key}-ai.json",
            human / f"m58-{key}-reviews.json" if human else None,
        )
    return {
        "paired": paired,
        "http": checks,
        "m58": reviews,
        # No file can establish who supplied the ratings or their independence.
        "human_review": "files_validated" if human else "pending",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument(
        "--human", type=Path, help="directory with both M5.8 rating exports"
    )
    args = parser.parse_args()
    print(json.dumps(audit(args.evidence, args.human), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
