"""Post-run descriptions only. Revalidate the frozen observations before grouping."""

import argparse
import json
from math import comb
from pathlib import Path
from .pairs import audit, suite


def failure_type(publication, label):
    if not publication:
        return "no_publication"
    if label == "?":
        return "must_abstain"
    if label.startswith("!"):
        return "over_cap"
    if set(publication) < set(label):
        return "partial"
    if sorted(publication) != sorted(label):
        return "wrong_item"
    return "other_contract"


def paired_p(wins, losses):
    n = wins + losses
    return min(1, 2 * sum(comb(n, i) for i in range(min(wins, losses) + 1)) / 2**n)


def describe(folder):
    lock = json.loads((folder / "lock.json").read_text())
    tasks = suite(lock["split"])
    rows = [
        json.loads(line) for line in (folder / "rows.jsonl").read_text().splitlines()
    ]
    report = audit(rows, tasks, lock)
    result = {}
    for arm, stats in report["arms"].items():
        failures = {}
        for r in rows:
            i = r["case"]
            if r["arm"] == arm and i in stats["failed"]:
                key = failure_type(r["published"], tasks[i - 1][3])
                failures.setdefault(key, []).append(i)
        result[arm] = dict(
            failures=failures,
            paired_p_vs_rule=paired_p(len(stats["wins"]), len(stats["losses"])),
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(describe(parser.parse_args().folder), indent=2))
