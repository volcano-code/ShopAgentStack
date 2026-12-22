"""Render allowlisted local fixture measurements with no remote requests."""

import argparse
import json
from math import isfinite
from pathlib import Path
from .m54 import gate, TIMES, OUTCOMES


def number(value):
    if type(value) not in (float, int) or not isfinite(value) or value < 0:
        raise ValueError("expected nonnegative number")
    return value


def public_row(trial):
    m = trial["measured"]
    row = {key: number(trial[key]) for key in ("concurrency", "repeat")}
    for key in (
        "accepted",
        "submitted",
        "completion",
        "throughput",
        "unknown",
        "fallback",
        "duplicate",
        "seconds",
    ):
        row[key] = number(m[key])
    row["outcomes"] = {k: number(m["outcomes"][k]) for k in OUTCOMES}
    row["latency"] = {
        k: {
            q: number(m["latency"][k][q]) if m["latency"][k][q] is not None else None
            for q in ("p50", "p95", "n")
        }
        for k in TIMES
    }
    return row


def load(folder):
    return sorted(
        [json.loads(p.read_text(encoding="utf8")) for p in folder.glob("c*-r*.json")],
        key=lambda x: (x["concurrency"], x["repeat"]),
    )


def main():
    import sys
    if sys.argv[1:2] == ["paired"]:
        from experiments.m67.study import main as report
        return report(["audit", *sys.argv[2:]])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--drain", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    before, after = load(args.baseline), load(args.candidate)
    drain = json.loads(args.drain.read_text())
    if number(drain["wait_seconds"]) < 60:
        raise ValueError("insufficient drain window")
    active = number(drain["active"])
    result = gate(before, after, active_after_60s=active)
    data = dict(
        before=list(map(public_row, before)), after=list(map(public_row, after)), result=result, active=active
    )
    template = Path(__file__).with_name("m54.html").read_text(encoding="utf8")
    args.out.write_text(template.replace("REPORT_DATA", json.dumps(data, allow_nan=False)), encoding="utf8")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
