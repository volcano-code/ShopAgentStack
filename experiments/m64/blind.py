"""Offline human review. Keep the mapping and signed forms with the custodian.

Inputs must be redacted before use. A batch checksum identifies the exact deck,
not its attendees. Declarations are not authentication or evidence of identity.
"""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets

from .review_ui import render

VERSION = "m64-review-v1"
DIMENSIONS = ("sufficient", "clarification")
MIN_OVERLAP = 30


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load(file):
    def unique(items):
        _require(len(dict(items)) == len(items), "duplicate JSON keys")
        return dict(items)

    return json.loads(Path(file).read_text(encoding="utf-8"), object_pairs_hook=unique)


def _fields(obj, *keys):
    _require(type(obj) is dict and set(obj) == set(keys), "unexpected review fields")


def _text(text, limit):
    return type(text) is str and text.strip() and len(text) <= limit


def _code(name):
    _require(
        type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name),
        "use a pseudonymous reviewer code",
    )
    return name.lower()


def _exclusions(scope, exclude):
    _require(
        scope in ("development", "diagnostic", "independent"), "unknown review scope"
    )
    _require(isinstance(exclude, (list, tuple)), "missing exclusions")
    people = {_code(p) for p in exclude}
    _require(len(people) == len(exclude), "repeated identity")
    if scope == "independent":
        _require(len(people) >= 3, "exclude developer, author and custodian")
    return sorted(people)


def _digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


def _group(cards):
    _require(type(cards) is list and cards, "no cards")
    groups = defaultdict(list)
    for i, card in enumerate(cards):
        _fields(card, "prompt", "answer")
        _require(
            all(_text(value, 64000) for value in card.values()),
            "blank or oversized card",
        )
        groups[_digest(card)].append(i)
    return dict(groups)


def _validate(private):
    _fields(private, "schema", "scope", "exclude", "cards", "batch")
    bundle = {key: value for key, value in private.items() if key != "batch"}
    _require(
        private["schema"] == VERSION and _digest(bundle) == private["batch"],
        "wrong deck version or batch",
    )
    exclude = _exclusions(private["scope"], private["exclude"])
    _require(exclude == private["exclude"], "invalid exclusion list")
    entries = private["cards"]
    _require(type(entries) is list and entries, "no review cards")
    index, ids, bindings = [], {}, set()
    for entry in entries:
        _fields(entry, "id", "binding", "indices")
        key, binding, indices = entry["id"], entry["binding"], entry["indices"]
        _require(
            type(key) is str and re.fullmatch(r"[a-f0-9]{24}", key) and key not in ids,
            "unknown or repeated card",
        )
        _require(
            type(binding) is str
            and re.fullmatch(r"[a-f0-9]{64}", binding)
            and binding not in bindings,
            "wrong or repeated binding",
        )
        _require(
            type(indices) is list and indices and all(type(i) is int for i in indices),
            "invalid mapping",
        )
        ids[key] = binding
        bindings.add(binding)
        index.extend(indices)
    _require(sorted(index) == list(range(len(index))), "incomplete mapping")
    return ids


def check_cards(private, cards):
    """Verify original ordered inputs, including repetitions, without exposing them."""
    _validate(private)
    actual = {r["binding"]: r["indices"] for r in private["cards"]}
    _require(actual == _group(cards), "source cards changed")


def prepare(cards, out, *, scope="development", exclude=()):
    """Generate a freshly shuffled deck. Only review.html may go to reviewers."""
    exclusions = _exclusions(scope, exclude)
    entries = [
        {"id": secrets.token_hex(12), "binding": key, "indices": indices}
        for key, indices in _group(cards).items()
    ]
    secrets.SystemRandom().shuffle(entries)
    private = dict(schema=VERSION, scope=scope, exclude=exclusions, cards=entries)
    private["batch"] = _digest(private)
    check_cards(private, cards)
    public = [
        dict(id=r["id"], binding=r["binding"], **cards[r["indices"][0]])
        for r in entries
    ]
    page = render(VERSION, private["batch"], scope, public)
    root = Path(out)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (root / "private.json").open("x", encoding="utf-8") as handle:
        json.dump(private, handle, indent=2)
    with (root / "review.html").open("x", encoding="utf-8") as handle:
        handle.write(page)
    return private


def _read(form, private, ids, occupied):
    _fields(
        form, "schema", "batch", "reviewer", "reviewer_type", "independent", "ratings"
    )
    _require(
        form["batch"] == private["batch"] and form["schema"] == VERSION,
        "foreign or obsolete review",
    )
    _require(
        form["reviewer_type"] == "human" and form["independent"] is True,
        "independent human declaration required",
    )
    person = _code(form["reviewer"])
    _require(person not in occupied, "ineligible or repeated reviewer")
    occupied.add(person)
    incoming = form["ratings"]
    _require(type(incoming) is list, "ratings must be a list")
    rows = {}
    for row in incoming:
        _fields(row, "id", "binding", "reason", *DIMENSIONS)
        card = row["id"]
        _require(
            type(card) is str
            and card in ids
            and card not in rows
            and row["binding"] == ids[card],
            "unbound or repeated rating",
        )
        _require(
            all(type(row[k]) is bool for k in DIMENSIONS) and _text(row["reason"], 500),
            "both dimensions and a brief reason required",
        )
        rows[card] = row
    return rows


def report(private, reviews=(), arbitration=None):
    """A third blinded reader settles disagreements only. Keep raw ratings private."""
    ids = _validate(private)
    _require(
        isinstance(reviews, (tuple, list)) and len(reviews) <= 2, "two primary readers"
    )
    occupied = set(private["exclude"])
    readers = [_read(r, private, ids, occupied) for r in reviews]
    if arbitration is not None:
        _require(len(readers) == 2, "need both primary readers before arbitration")
        third = _read(arbitration, private, ids, occupied)
    else:
        third = {}
    missing, conflicts, overlap, resolved = [], [], 0, 0
    dimensions = {
        key: dict(agreed=0, positive=0, negative=0, unresolved=0) for key in DIMENSIONS
    }
    for card in ids:
        rows = [r[card] for r in readers if card in r]
        if not rows:
            missing.append(card)
            continue
        overlap += len(rows) == 2
        for key, tally in dimensions.items():
            values = {r[key] for r in rows}
            if len(values) == 1:
                tally["agreed"] += len(rows) == 2
                value = rows[0][key]
            else:
                value = third[card][key] if card in third else None
                conflicts.append(dict(id=card, dimension=key, decision=value))
                if value is None:
                    tally["unresolved"] += 1
                    continue
                resolved += 1
            tally["positive" if value else "negative"] += 1
    for tally in dimensions.values():
        tally["agreement"] = tally["agreed"] / overlap if overlap else None
    complete = not missing and overlap >= MIN_OVERLAP and len(conflicts) == resolved
    eligible = private["scope"] == "independent"
    return dict(
        scope=private["scope"],
        batch=private["batch"],
        cards=len(ids),
        status=("signed_off" if complete else "pending")
        if eligible
        else private["scope"],
        signed_off=eligible and complete,
        identity_verified=False,
        reviewers=len(readers),
        overlap=overlap,
        minimum_overlap=MIN_OVERLAP,
        dimensions=dimensions,
        conflicts=conflicts,
        arbitration=resolved,
        missing=missing,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("prepare", help="shuffle reviewed prompt/answer pairs")
    create.add_argument("cards")
    create.add_argument("out")
    create.add_argument(
        "--scope",
        choices=["development", "diagnostic", "independent"],
        default="development",
    )
    create.add_argument("--exclude", nargs="+", default=[])
    summarize = commands.add_parser(
        "report", help="only supplied human declarations count"
    )
    summarize.add_argument("private")
    summarize.add_argument("reviews", nargs="*")
    summarize.add_argument("--arbitration")
    summarize.add_argument("--cards", help="verify original ordered input file")
    args = parser.parse_args()
    if args.command == "prepare":
        private = prepare(
            load(args.cards), args.out, scope=args.scope, exclude=args.exclude
        )
        result = report(private)
    else:
        private = load(args.private)
        if args.cards:
            check_cards(private, load(args.cards))
        result = report(
            private,
            [load(file) for file in args.reviews],
            load(args.arbitration) if args.arbitration else None,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
