"""Replay the complete M6.2 experiment and render a local development dashboard."""

import argparse
import asyncio
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

from shop_agent_stack.product_recall import TITLES
from .amounts import verify_amounts
from . import dashboard, grade, protocol, stats, study, worker
from .protocol import decode, encode, fingerprint, read, require


# The archive predates a fix for malformed whitespace during live collection.
# Replay never calls generate(). Bind both exact trees, including the old lock.
ARCHIVE = "c9ecaaf1a835fdd23546764cfbf1d74c76c59b6eec039552efef24cdf4c22859"
WORKER = "experiments/m62/worker.py"
ORIGINAL = "eac1aded91a5a3cf8b2e1fa30fe478eae9fe1d9bb67cc3c1cf668052b9c8855a"
FIXED = "a1fe6eea83905351aa53e05480273ae263ad99476aa6bb91a315235a1f87abfc"


def verify_lock(folder):
    lock = read(folder / "manifest.json")
    expected = protocol.manifest(folder)
    if fingerprint(lock) == ARCHIVE and expected["files"][WORKER] == FIXED:
        expected["files"][WORKER] = ORIGINAL
    require(encode(expected) == encode(lock), "code or catalogue changed")
    return lock


def options(frozen):
    """Count ordered baskets, not independent slots or visible menu entries."""
    if not frozen["eligible"]:
        return []
    return [
        ids
        for ids in product(*(g["allowed"] for g in frozen["groups"]))
        if len(set(ids)) == len(ids)
    ]


def titles(ids):
    return " + ".join(TITLES[i - 10001] for i in ids)


LABELS = dict(
    match="展示",
    clarify="澄清",
    conflict="属性冲突",
    over_budget="超预算",
    unknown="证据不足",
    blocked="提案被拦截",
    unavailable="模型不可用",
    timeout="超时",
    length="截断",
)


def description(attempt):
    r, m = attempt["result"], attempt["model"]
    proposal = "" if not m else f" · 模型 {m['reply'] or m['status']}"
    return f"{LABELS.get(r['outcome'], r['outcome'])} {titles(r['products'])}{proposal}"


def card(c, frozen, choices, batches):
    arms = {}
    for arm in "ABC":
        rows = batches[c.id, arm]
        usage = [row["tokens"] for row, _ in rows]
        arms[arm] = dict(
            runs=len(rows),
            passed=sum(row["passed"] for row, _ in rows),
            answers=[description(a) for _, a in rows],
            model_calls=sum(row["model_calls"] for row, _ in rows),
            tokens=None if None in usage else sum(usage),
        )
    return dict(
        id=c.id,
        group=c.group,
        question=c.question,
        expect=LABELS[c.expect] + " " + titles(c.targets or c.evidence),
        eligible=frozen["eligible"],
        ambiguous=frozen["ambiguous"],
        options=len(choices),
        allowed=" / ".join(titles(ids) for ids in choices),
        hints=" · ".join(h for g in frozen["groups"] for h in g["hints"]),
        arms=arms,
    )


async def possible(c, choices, seed, frozen):
    # Post-hoc diagnostic only. Never feed labels into retrieval or selection.
    for picks in [(), *choices]:
        result = await worker.host(c.question, c.previous, seed, picks)
        if grade.correct(c, result, frozen):
            return True
    return False


async def analyze(folder, split, lock):
    summary, metrics = await study.audit(folder, split, lock)
    require(
        encode(summary) == encode(read(folder / split / "summary.json")),
        "report mismatch",
    )
    seed = protocol.products(folder)
    table = await study.inputs(folder, split, lock)
    records = (folder / split / "runs.jsonl").read_text(encoding="utf8").splitlines()
    batches = defaultdict(list)
    states = {arm: Counter() for arm in "ABC"}
    for line, row in zip(records, metrics, strict=True):
        attempt = decode(line)["attempt"]
        verify_amounts(seed, attempt["result"])
        states[row["arm"]][attempt["result"]["outcome"]] += 1
        batches[row["case"], row["arm"]].append((row, attempt))

    details = []
    for case, entry in table.values():
        frozen = entry["frozen"]
        choices = options(frozen)
        item = card(case, frozen, choices, batches)
        baseline = item["arms"]["A"]
        if baseline["passed"] == baseline["runs"] or not frozen["eligible"]:
            item["recoverable"] = False
        else:
            item["recoverable"] = await possible(case, choices, seed, frozen)
        details.append(item)
    alternatives = [
        item["id"] for item in details if item["ambiguous"] and item["options"] > 1
    ]
    targeted = [row for row in metrics if row["case"] in alternatives]
    comparison = (
        stats.summary(targeted, tuple(alternatives), summary["repeats"])["pairs"]["B-A"]
        if alternatives
        else None
    )
    diag = dict(
        eligible=sum(item["eligible"] for item in details),
        no_hints=sum(item["eligible"] and not item["hints"] for item in details),
        alternatives=alternatives,
        alternative_pair=comparison,
        reachable_b=[
            item["id"] for item in details if item["recoverable"] and item["ambiguous"]
        ],
        reachable_c=[item["id"] for item in details if item["recoverable"]],
        outcomes=states,
        failures={
            k: [d["id"] for d in details if d["arms"][k]["passed"] < summary["repeats"]]
            for k in "ABC"
        },
    )
    return dict(summary=summary, diagnostics=diag), details


async def run(folder, html=None, probe_dir=None):
    result = {}
    lock = verify_lock(folder)
    with protocol.environment():
        for split in protocol.SPLITS:
            result[split], items = await analyze(folder, split, lock)
            if split == "dev":
                details = items
    position = None
    if probe_dir:
        from .probe import audit

        position = await audit(folder, probe_dir)
        result["dev"]["exploratory_position"] = position
    if html:
        dashboard.build(
            report=result["dev"]["summary"],
            details=details,
            output=html,
            position=position,
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--html", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--probe", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.folder, args.html, args.probe))
    if args.json:
        args.json.write_text(encode(result) + "\n", encoding="utf8")
    for name, data in result.items():
        print(name, encode(data["diagnostics"]))
