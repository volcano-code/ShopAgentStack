"""Offline verification for synthetic M5.7 study cards and independent reviews."""

from pathlib import Path
import argparse
import json
from experiments.m57.study import aggregate, cases, protocol, digest, sources
from experiments.m57.questions import POOL

FIELDS = ("answer", "evidence", "parameters")


def require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent evaluation")


def review(ids, sheet):
    require(
        type(sheet) is list and len(ids) == len(sheet) > 0 and len(set(ids)) == len(ids)
    )
    require(
        all(
            type(r) is dict
            and set(r) == {"id", *FIELDS}
            and all(type(r[k]) is bool for k in FIELDS)
            for r in sheet
        )
    )
    require({r["id"] for r in sheet} == set(ids))
    return {k: sum(r[k] for r in sheet) for k in FIELDS}


def audit(folder, reviews=None):
    info = json.loads((folder / "protocol.json").read_text())
    tasks = cases(info["split"])
    require(info["code"] == protocol() and digest(tasks) == info["dataset"])
    rows = [json.loads(s) for s in (folder / "rows.jsonl").read_text().splitlines()]
    stats = aggregate(rows, tasks)
    ids = [digest(row) for row in rows]
    cards = json.loads((folder / "cards.json").read_text())
    require(len(cards) == len(ids) and {c["id"] for c in cards} == set(ids))
    by_id = {c["id"]: c for c in cards}
    for row in rows:
        card = by_id[digest(row)]
        require(card["question"] == tasks[row["case"] - 1][row["turn"] - 1][0])
        require(
            len(card["calls"]) == row["reads"]
            and all(
                c[0] in {"search_products", "compare_products", "get_product"}
                for c in card["calls"]
            )
        )
        require(sources(card["answer"]) == sorted(POOL[v] for v in row["published"]))
        require(
            all(
                type(row[k]) is int and row[k] >= 0
                for k in ("elapsed_ms", "generation_ms", "tokens", "reads")
            )
        )
    result = dict(stats=stats, independent=None)
    if reviews:
        ratings = json.loads(reviews.read_text())
        review(ids, ratings)
        result["independent"] = {}
        for arm in stats:
            group = [digest(r) for r in rows if r["arm"] == arm]
            result["independent"][arm] = review(
                group, [r for r in ratings if r["id"] in group]
            )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--reviews", type=Path)
    args = p.parse_args()
    print(json.dumps(audit(args.folder, args.reviews), sort_keys=True, indent=2))
