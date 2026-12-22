"""Offline check of live synthetic observations and optional human ratings."""

from hashlib import sha256
import argparse
import json
from pathlib import Path
import re

from . import evaluate as E
from .restart import validate
from tools.shop_quality.m57_review import review


def review_sheet(ids, path):
    return review(ids, json.loads(path.read_text()))


def verify(folder, cases, reviews=None):
    lock = json.loads((folder / "lock.json").read_text())
    if lock != dict(
        suite=E.digest(cases), program=sha256(Path(E.__file__).read_bytes()).hexdigest()
    ):
        raise ValueError("protocol mismatch")
    rows = [
        json.loads(line) for line in (folder / "rows.jsonl").read_text().splitlines()
    ]
    result = E.audit(rows, cases)
    cards = json.loads((folder / "cards.json").read_text())
    indexed = {c["id"]: c for c in cards}
    if len(cards) != len(rows) or len(indexed) != len(rows):
        raise ValueError("incomplete review set")
    for row in rows:
        card = indexed[E.digest(row)]
        ids = [int(p["evidence_id"][1:]) - 10000 for p in card["evidence"]]
        cit = {int(n) - 10000 for n in re.findall(r"\[G(\d+)\]", card["answer"])}
        if row["turn"] == 1:
            previous = []
        if (
            card["question"] != cases[row["case"] - 1][row["turn"] - 1][0]
            or ids != row["ids"]
            or card["calls"] != row["calls"]
            or cit != set(ids)
            or card["previous"] != previous
            or any(
                p["name"] not in card["answer"] or str(p["price"]) not in card["answer"]
                for p in card["evidence"]
            )
            or any(
                type(row[k]) is not int or row[k] < 0 for k in ("ms", "tokens", "usage")
            )
        ):
            raise ValueError("review card mismatch")
        previous = [p["name"] for p in card["evidence"]]
    result["human"] = review_sheet(list(indexed), reviews) if reviews else None
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--split", choices=("dev", "fresh"), default="fresh")
    p.add_argument("--reviews", type=Path)
    args = p.parse_args()
    validate(json.loads((args.folder / "recovery.json").read_text()))
    result = verify(
        args.folder / args.split,
        E.DEV if args.split == "dev" else E.FRESH,
        args.reviews,
    )
    print(json.dumps(result, sort_keys=True))
