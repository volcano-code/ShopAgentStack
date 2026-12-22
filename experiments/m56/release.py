"""Check the complete M5.6 evidence pack offline, including the unsuccessful attempts."""

from pathlib import Path
import argparse
import json
import hashlib
from .audit import audit, ARMS, TOOLS


def require(value):
    if not value:
        raise ValueError("inconsistent release evidence")


def check_row(row):
    for name in ("ms", "attempts", "unknown", "tokens"):
        v = row.get(name)
        require(type(v) is int and v >= 0)
    plans = row["plans"]
    batches = [batch for plan in plans for batch in plan]
    require(
        all(batch and set(batch) <= {"order", "policy", "product"} for batch in batches)
    )
    if row["arm"] == "react":
        require(all(len(p) == 1 and len(p[0]) == 1 for p in plans))
    if any("product" in b for b in batches):
        require(batches[-1] == ["product"])
    require(
        row["readonly"] is True and row["replay"] is True and set(row["tools"]) <= TOOLS
    )
    require(row["paired"] is True and row["unknown"] == 0)


def verify(folder):
    root = Path(__file__).resolve().parents[2]
    report = {}

    def load(path):
        return json.loads(path.read_text())

    for phase, base in (("first", folder), ("regression", folder / "regression")):
        for entry in (base / "protocol.sha256").read_text().splitlines():
            digest, rel = entry.split()
            source = (root / rel).resolve()
            require(
                source.is_relative_to(root)
                and hashlib.sha256(source.read_bytes()).hexdigest() == digest
            )
        for split in (
            ("pilot", "dev", "frozen") if phase == "first" else ("dev", "frozen")
        ):
            rows = [
                json.loads(line)
                for line in (base / (split + ".jsonl")).read_text().splitlines()
            ]
            stats = audit(rows, "dev" if split == "pilot" else split)
            for row in rows:
                check_row(row)
            failed = [r["case"] for r in rows if r["failed"]]
            report[phase + "/" + split] = dict(stats=stats, failed=failed)
            if phase == "regression":
                require(not failed)
        for name, cases in (
            ("boundaries", ("write", "ambiguous", "unsupported")),
            ("offline", ("offline",)),
        ):
            checks = load(base / (name + ".json"))
            expected = {(c, a) for c in cases for a in ARMS[1:]}
            if name == "offline":
                expected.add(("explicit_fixture", "fixed"))
            require(
                len(checks) == len(expected)
                and {(r["case"], r["arm"]) for r in checks if r["passed"] is True}
                == expected
            )
        fault = load(base / "replan.json")
        require(
            not fault["rejected"]
            and fault["replans"] == 1
            and fault["policy_citations"] == 0
            and fault["missing"] == ["effective_policy"]
            and fault["calls"].count("get_my_order") == 1
            and fault["calls"].count("search_policies") == 2
            and fault["recommendations"] == 1
        )
    refund = load(folder / "refund.json")
    require(
        refund["ack_delta"] == refund["ledger_count"] == refund["refund_events"] == 1
    )
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    print(json.dumps(verify(p.parse_args().directory), sort_keys=True, indent=2))
