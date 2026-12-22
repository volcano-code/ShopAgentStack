"""Compare separate AI notes and optional independent ratings to frozen M5.8 rows."""

import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path
from hashlib import sha256

from experiments.m58.report import E, verify
from tools.shop_quality.m57_review import require

CARDS = {
    "dev": "d100b546718ae6939ebc8326efe10860c5ce97a5eca141f650abfecbd9c7e9f7",
    "fresh": "c2200f4ac4485ce1b95a93d2c0211fecf2460a6f220ecdb4ed83f3762c46a9f6",
}
KEYS = ("answer", "evidence", "path")


def adjudicate(rows, sheet):
    require(type(sheet) is list and len(sheet) == len(rows) > 0)
    for item in sheet:
        require(
            type(item) is dict
            and set(item) == {"id", "reason", *KEYS}
            and isinstance(item["id"], str)
            and isinstance(item["reason"], str)
            and item["reason"].strip()
            and all(type(item[k]) is bool for k in KEYS)
        )
    index = {r["id"]: r for r in sheet}
    require(set(index) == {E.digest(r) for r in rows} and len(index) == len(rows))
    failed, diff, good = set(), [], 0
    for row in rows:
        note = index[E.digest(row)]
        ok = all(note[k] for k in KEYS)
        good += ok
        if not ok:
            failed.add(row["case"])
        if ok != (not row["failed"]):
            diff.append(
                dict(
                    case=row["case"],
                    turn=row["turn"],
                    automatic_failed=row["failed"],
                    review_failed=[k for k in KEYS if not note[k]],
                    reason=note["reason"],
                )
            )
    return dict(
        passed=len({r["case"] for r in rows}) - len(failed),
        turns_passed=good,
        failed=sorted(failed),
        disagreements=diff,
        dimensions={k: sum(n[k] for n in sheet) for k in KEYS},
    )


def check(folder, split, ratings, human=None):
    path = folder / split
    cards = path / "cards.json"
    require(sha256(cards.read_bytes()).hexdigest() == CARDS[split])
    result = verify(path, E.DEV if split == "dev" else E.FRESH, human)
    rows = [json.loads(s) for s in (path / "rows.jsonl").read_text().splitlines()]
    with Path("catalog/products.tsv").open() as f:
        products = list(csv.DictReader(f, delimiter="|"))
    count = 0
    for card in json.loads(cards.read_text()):
        for p in card["evidence"]:
            item = products[int(p["evidence_id"][1:]) - 10001]
            require(
                p["name"] == item["name"]
                and Decimal(str(p["price"])) == Decimal(item["price"])
                and all(
                    item[k] in card["answer"]
                    for k in ("specification", "material", "care")
                )
            )
            count += 1
    result["catalog_references"] = count
    result["ai_second_opinion"] = adjudicate(rows, json.loads(ratings.read_text()))
    if human:
        votes = json.loads(human.read_text())
        result["submitted_comparison"] = adjudicate(
            rows,
            [
                dict(
                    id=v["id"],
                    answer=v["answer"],
                    evidence=v["evidence"],
                    path=v["parameters"],
                    reason="提交表仅含三项判定，分歧原因需评审人说明",
                )
                for v in votes
            ],
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("notes", type=Path)
    parser.add_argument(
        "--human", type=Path, help="directory with both original M5.8 exports"
    )
    args = parser.parse_args()
    print(
        json.dumps(
            {
                k: check(
                    args.original,
                    k,
                    args.notes / f"{k}-ai.json",
                    args.human / f"m58-{k}-reviews.json" if args.human else None,
                )
                for k in CARDS
            },
            ensure_ascii=False,
            indent=2,
        )
    )
