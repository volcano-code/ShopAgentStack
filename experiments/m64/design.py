"""Offline development-only opportunity audit and template-cluster sensitivity analysis."""

import argparse
import asyncio
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
from random import Random
from statistics import fmean

from experiments.m62.protocol import (
    SPLITS,
    decode,
    encode,
    environment,
    fingerprint,
    products,
    read,
    require,
    schedule,
)
from experiments.m62r import protocol, selector, study

SEED = 6401
TRIALS = 2000
ALPHA = 0.05


def opportunity(rows):
    """One task. Each row is (intervened, A passed, B passed, legal success exists)."""
    require(
        rows
        and all(len(row) == 4 and all(type(v) is bool for v in row) for row in rows),
        "expected complete boolean pilot receipts",
    )
    flags = [b and not a and legal for b, a, _, legal in rows]
    return dict(
        rounds=len(rows),
        interventions=sum(b for b, *_ in rows),
        baseline_misses=sum(not a for _, a, *_ in rows),
        correctable=flags,
        ceiling=fmean(flags),
        win_rate=fmean(b and not a for _, a, b, _ in rows),
        loss_rate=fmean(a and not b for _, a, b, _ in rows),
    )


def aggregate(tasks):
    """No pooling of repeats as independent units."""
    require(tasks, "no development tasks")
    return dict(
        tasks=len(tasks),
        rounds=sum(t["rounds"] for t in tasks),
        interventions=sum(t["interventions"] for t in tasks),
        baseline_misses=sum(t["baseline_misses"] for t in tasks),
        **{k: fmean(t[k] for t in tasks) for k in ("ceiling", "win_rate", "loss_rate")},
    )


async def legal_actions(case, frozen, catalog):
    """Enumerate exactly what B could propose, then use the original host and grader.

    This is an oracle bound ignoring latency. The model cannot change a locked
    deterministic choice. '?' is a legal abstention only when routed to B.
    """
    route = selector.requested(frozen, "B")
    replies = [None]
    if route:
        replies = [*selector.basket(selector.menu(frozen)).choices(), "?"]
    passes = 0
    for reply in replies:
        picks = selector.select(frozen, "B", reply)
        outcome = await study.worker.host(case.question, case.previous, catalog, picks)
        passes += study.grade_terminal(case, outcome, catalog)["passed"]
    return len(replies), passes


async def read_split(folder, split, lock, catalog):
    """M6.2R development splits only. Replay each receipt and require the archived score."""
    require(split in ("dev", "pilot"), "only public pilot and development splits")
    summary = await study.audit(folder, split, lock)
    require(
        encode(summary) == encode(read(folder / split / "summary.json")),
        "summary differs",
    )
    table = await study.inputs(folder, split, lock)
    log = (folder / split / "runs.jsonl").read_text(encoding="utf8")
    trials = {}
    for line, key in zip(log.splitlines(), schedule(split), strict=True):
        row = decode(line)
        case, repeat, arm = key
        c, entry = table[case]
        attempt = row.pop("attempt")
        require(
            encode(row) == encode(study.header(lock, c, repeat, arm, entry)), "order"
        )
        model = attempt["model"] is not None
        require(model == selector.requested(entry["frozen"], arm), "routing")
        trials[key] = (
            model,
            study.grade_terminal(c, attempt["result"], catalog)["passed"],
        )

    tasks = {}
    for cid, (case, entry) in table.items():
        count, passing = await legal_actions(case, entry["frozen"], catalog)
        rows = []
        for r in range(SPLITS[split]):
            _, a = trials[cid, r, "A"]
            called, b = trials[cid, r, "B"]
            require(not b or passing, "observed B success missing from legal actions")
            rows.append((called, a, b, bool(passing)))
        tasks[cid] = dict(
            group=case.group, legal=count, passing=passing, **opportunity(rows)
        )
    totals = aggregate(list(tasks.values()))
    return dict(
        **totals,
        below_5pp=totals["ceiling"] < 0.05,
        groups=dict(Counter(t["group"] for t in tasks.values())),
        receipts=fingerprint(summary),
        by_task=tasks,
    )


@lru_cache(maxsize=4096)
def _tail(histogram):
    """Exact lower-tail mass under resampling whole equal-size paired clusters."""
    n = sum(count for _, count in histogram)
    if histogram[-1][0] <= 0:
        return 1.0
    if histogram[0][0] >= 0:
        return (dict(histogram).get(0, 0) / n) ** n
    # Count ordered bootstrap samples, convolving the empirical distribution n times.
    ways = {0: 1}
    for _ in range(n):
        updated = {}
        for score, count in histogram:
            for total, weight in ways.items():
                s = total + score
                updated[s] = updated.get(s, 0) + weight * count
        ways = updated
    return sum(v for k, v in ways.items() if k <= 0) / n**n


def nonpositive_tail(scores):
    require(scores and all(type(s) is int for s in scores), "integer cluster totals")
    return _tail(tuple(sorted(Counter(scores).items())))


def simulate(*, win, loss, n, cluster, rho, trials, seed):
    """Power under specified alternatives, not a measurement of the deployed system.

    Every task has equal weight. Each template draws one shared result with
    probability rho, independent results otherwise. This gives correlation rho
    for nondegenerate deltas. A task's three repeats agree in this sensitivity
    model. Paired percentile CI uses the exact bootstrap tail, not a Wald test.
    """
    require(
        all(type(x) in (int, float) and 0 <= x <= 1 for x in (win, loss, rho))
        and win + loss <= 1
        and all(type(x) is int and x > 0 for x in (n, cluster, trials))
        and type(seed) is int
        and n % cluster == 0,
        "bad design assumptions",
    )
    rng = Random(seed)

    def draw():
        p = rng.random()
        return 1 if p < win else -1 if p < win + loss else 0

    def template():
        if cluster == 1:
            return draw()
        if rng.random() < rho:
            return draw() * cluster
        return sum(draw() for _ in range(cluster))

    detect = joint = 0
    for _ in range(trials):
        scores = [template() for _ in range(n // cluster)]
        if sum(scores) > 0 and nonpositive_tail(scores) < ALPHA / 2:
            detect += 1
            joint += sum(scores) * 100 >= 5 * n
    return dict(
        n=n,
        clusters=n // cluster,
        cluster_size=cluster,
        rho=rho,
        win=win,
        loss=loss,
        effect_pp=round(100 * (win - loss), 10),
        trials=trials,
        seed=seed,
        detect=detect / trials,
        joint=joint / trials,
        meets_80pct=joint / trials >= 0.8,
    )


def sensitivity(observed):
    # The pilot provides the measured discordance baseline. Effects exceeding
    # the ceiling require a different task distribution or different routing.
    loss = observed["loss_rate"]
    scenarios = [("observed", observed["win_rate"], loss)]
    for extra_loss in (0, 0.05):
        for delta in (0.05, 0.10):
            scenarios.append(
                ("hypothetical", loss + extra_loss + delta, loss + extra_loss)
            )
    return [
        dict(
            source=source,
            **simulate(
                win=win, loss=lose, n=n, cluster=k, rho=rho, trials=TRIALS, seed=SEED
            ),
        )
        for source, win, lose in scenarios
        for n in (60, 120)
        for k, rho in ((1, 0), (3, 0.5))
    ]


async def design(folder, long_folder=None):
    lock = protocol.verify(folder)
    catalog = products(folder)
    with environment():
        shopping = {
            split: await read_split(folder, split, lock, catalog)
            for split in ("pilot", "dev")
        }
    result = dict(
        schema="m64-design-v1",
        scope="public_development_only",
        formal=False,
        manifest=fingerprint(lock),
        shopping=shopping,
        assumptions=dict(
            weight="equal task weights, common outcome distribution in all scenarios",
            repeat="identical outcomes within task; template ICC hypothetical, not estimated",
            alpha_two_sided=ALPHA,
            target=0.8,
            max_mc_se=0.5 / TRIALS**0.5,
            detect="positive lower bound, exact equal-cluster percentile bootstrap",
            joint="detect and observed net gain >=5pp; no resource or safety gates",
            warning="Positive effects are sensitivity scenarios, not forecasts or new evidence.",
        ),
        shopping_power=sensitivity(shopping["pilot"]),
    )
    if long_folder is not None:
        from experiments.m63.study import audit

        report = audit(long_folder)
        require(
            encode(report) == encode(read(long_folder / "summary.json")),
            "long summary differs",
        )
        size = report["wins"] + report["losses"] + report["ties"]
        long = dict(
            tasks=size,
            win_rate=report["wins"] / size,
            loss_rate=report["losses"] / size,
            records=report["records"],
        )
        result.update(long=long, long_power=sensitivity(long))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="verified M6.2R proof root")
    parser.add_argument("--long", type=Path, help="optional M6.3 development proof")
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(design(args.folder, args.long)), sort_keys=True, indent=2
        )
    )
