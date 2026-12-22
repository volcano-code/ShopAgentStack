"""Offline-only evaluator. No paid command or provider/environment selection."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "services/agent")]
from tools.shop_quality import m53_pairs as pairs


def replay(split, repeats, cards=None):
    from scripts.m53_replay import run

    return asyncio.run(run(split, repeats, cards))


def write(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("validate")
    play = sub.add_parser("replay")
    play.add_argument("--split", choices=["dev", "frozen"], default="dev")
    play.add_argument("--repeats", type=int, choices=(1, 2, 3), default=1)
    play.add_argument("--out", type=Path, required=True)
    audit = sub.add_parser("audit")
    audit.add_argument("observation", type=Path)
    audit.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    if args.action == "validate":
        summary = pairs.validate()
    elif args.action == "replay":
        pairs.validate()
        args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
        cards = []
        result = replay(args.split, args.repeats, cards)
        write(args.out / "observations.json", result)
        summary = pairs.audit(result)
        pairs.verify_cards(result, cards)
        write(args.out / "summary.json", summary)
        write(args.out / "reviews.json", pairs.template(result))
        write(args.out / "cards.json", sorted(cards, key=lambda c: c["id"]))
    else:
        data = pairs.strict_json(args.observation.read_text(encoding="utf8"))
        sheet = pairs.strict_json(args.reviews.read_text(encoding="utf8")) if args.reviews else None
        summary = pairs.audit(data, sheet)
        cards_path = args.observation.with_name("cards.json")
        if cards_path.exists() or args.reviews:
            pairs.verify_cards(data, pairs.strict_json(cards_path.read_text(encoding="utf8")))
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
        raise SystemExit(f"Evaluation refused ({type(exc).__name__}): {exc}") from None
