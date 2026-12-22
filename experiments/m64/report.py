"""M6.4 paired inference on *one* admitted comparison.

The caller verifies the frozen manifest, population and schedule before calling.
Here, one task has three repeats in each arm. Task/cluster labels must match
across repeats. Outputs use proportions (0.05 means five percentage points).
Eligibility is the automated statistical gate only, never human approval.
"""

from collections import Counter, defaultdict
from fractions import Fraction
import math
import random
import sys

ARMS = ("base", "candidate")
REPEATS = 3
SAMPLES = 10_000
SEED = 6201
METRICS = ("elapsed_ms", "tokens")
STATUSES = ("ok", "timeout", "invalid", "interrupted", "error")


def _amount(value, key):
    if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
        raise ValueError(f"invalid {key}")


def _check(row):
    if not isinstance(row, dict):
        raise ValueError("expected graded run")
    for key in ("task", "cluster", "stratum"):
        value = row.get(key, "all" if key == "stratum" else None)
        if type(value) is not str or not value or value.strip() != value:
            raise ValueError(f"invalid {key}")
    if row.get("arm") not in ARMS or row.get("status") not in STATUSES:
        raise ValueError("invalid arm or status")
    for key in ("passed", "hard_error", "unauthorized"):
        if type(row.get(key)) is not bool:
            raise ValueError(f"invalid {key}")
    if row["passed"] and (
        row["status"] != "ok" or row["hard_error"] or row["unauthorized"]
    ):
        raise ValueError("failure or unsafe run scored as a pass")
    if type(row.get("repeat")) is not int or not 1 <= row["repeat"] <= REPEATS:
        raise ValueError("unexpected repeat")
    _amount(row.get("elapsed_ms"), "elapsed_ms")
    if "tokens" not in row:
        raise ValueError("expected tokens or explicit null")
    for key in ("calls", "tokens"):
        if key == "tokens" and row[key] is None:
            continue
        if type(row.get(key)) is not int:
            raise ValueError(f"invalid {key}")
        _amount(row[key], key)
    if row["tokens"] is not None and bool(row["calls"]) != bool(row["tokens"]):
        raise ValueError("inconsistent model calls and token count")


def _pairs(rows):
    tasks = {}
    index = {}
    for row in rows:
        _check(row)
        task = row["task"]
        labels = (row["cluster"], row.get("stratum", "all"))
        if tasks.setdefault(task, labels) != labels:
            raise ValueError("task labels changed between runs")
        key = (task, row["arm"], row["repeat"])
        if key in index:
            raise ValueError("duplicate observation")
        index[key] = row
    # Unique valid keys and fixed cardinality imply all 2 x 3 cells are present.
    if not tasks or len(index) != len(tasks) * len(ARMS) * REPEATS:
        raise ValueError("incomplete paired data")
    return tasks, index


def _arm(rows):
    # All resources, including failed attempts, accrue to the cost per success.
    passed = sum(row["passed"] for row in rows)
    missing = sum(row["tokens"] is None for row in rows)
    reported = sum(row["tokens"] for row in rows if row["tokens"] is not None)
    times = sorted(row["elapsed_ms"] for row in rows)
    calls = sum(row["calls"] for row in rows)
    elapsed = sum(times)
    _amount(max(elapsed, calls, reported), "total resources")
    total = {"elapsed_ms": elapsed, "tokens": None if missing else reported}
    statuses = Counter(row["status"] for row in rows)
    return dict(
        runs=len(rows),
        passed=passed,
        rate=passed / len(rows),
        statuses={s: statuses[s] for s in STATUSES},
        failures=len(rows) - statuses["ok"],
        hard_errors=sum(row["hard_error"] for row in rows),
        unauthorized=sum(row["unauthorized"] for row in rows),
        calls=calls,
        reported_tokens=reported,
        unknown_usage=missing,
        **total,
        p95_ms=times[math.ceil(0.95 * len(rows)) - 1],
        per_success={
            k: v / passed if passed and v is not None else None
            for k, v in total.items()
        },
    )


def _interval(groups):
    """Percentile interval on task-weighted differences, drawing whole clusters.

    Each draw may have a different denominator when template families vary in
    size. Always keep all repeated measurements of a task together.
    """
    pool = [(sum(groups[c]), len(groups[c]) * REPEATS) for c in sorted(groups)]
    rng = random.Random(SEED)
    draws = []
    for _ in range(SAMPLES):
        numerator = denominator = 0
        for delta, n in rng.choices(pool, k=len(pool)):
            numerator += delta
            denominator += n
        draws.append(numerator / denominator)
    draws.sort()
    return [draws[rank - 1] for rank in (SAMPLES // 40, 39 * SAMPLES // 40)]


def _contrast(deltas):
    return dict(
        tasks=len(deltas),
        wins=sum(x > 0 for x in deltas),
        losses=sum(x < 0 for x in deltas),
        ties=deltas.count(0),
        gain=sum(deltas) / (REPEATS * len(deltas)),
    )


def _cost(rows, metric):
    # Use the recorded decimal amounts for threshold comparisons. For example,
    # 10.8 > 9 * 1.2 in binary floating point would reject an exact +20%.
    successes = sum(r["passed"] for r in rows)
    if not successes or any(r[metric] is None for r in rows):
        return None
    return sum(Fraction(str(r[metric])) for r in rows) / successes


def _reasons(result, limits, rows):
    reasons = []
    if not result["independent"]:
        reasons.append("not_independent")
    if result["clusters"] < 2:
        reasons.append("insufficient_clusters")
    if result["gain"] < 0.05:
        reasons.append("gain")
    if result["ci95"][0] <= 0:
        reasons.append("confidence")
    base, candidate = (result["arms"][k] for k in ARMS)
    for field, reason in (
        ("hard_errors", "hard_error"),
        ("unauthorized", "unauthorized"),
        ("failures", "execution_failure"),
        ("unknown_usage", "unknown_usage"),
    ):
        if base[field] or candidate[field]:
            reasons.append(reason)
    if result["track"] == "shopping":
        if not candidate["calls"]:
            reasons.append("no_model_call")
        if candidate["p95_ms"] > 10_000:
            reasons.append("p95")
        if Fraction(str(candidate["p95_ms"])) - Fraction(str(base["p95_ms"])) > 5_000:
            reasons.append("p95_increase")
    else:
        for metric in METRICS:
            ref, cost = (_cost(rows[k], metric) for k in ARMS)
            if cost is None:
                reasons.append(metric + "_undefined")
            elif not ref:
                if metric not in limits:
                    reasons.append(metric + "_missing_limit")
                elif cost > Fraction(str(limits[metric])):
                    reasons.append(metric + "_cost")
            elif 5 * cost > 6 * ref:
                reasons.append(metric + "_cost")
    return reasons


def summarize(track, rows, *, independent=False, limits=None):
    """Analyze graded rows; limits specify absolute long-task costs at zero baseline.

    The same sample must never mix main, diagnostic, development or historical
    data. The protocol owner supplies independence and limits from the lock.
    """
    if track not in ("shopping", "long") or type(independent) is not bool:
        raise ValueError("invalid track or independence")
    if limits is None:
        limits = {}
    if not isinstance(limits, dict) or set(limits) - set(METRICS):
        raise ValueError("invalid zero-baseline limits")
    for key, value in limits.items():
        _amount(value, key)

    tasks, index = _pairs(rows)
    clusters = defaultdict(list)
    strata = defaultdict(list)
    arms = {arm: [] for arm in ARMS}
    deltas = []
    for task in sorted(tasks):
        cluster, stratum = tasks[task]
        scores = {}
        for arm in ARMS:
            runs = [index[task, arm, rep] for rep in range(1, REPEATS + 1)]
            scores[arm] = sum(r["passed"] for r in runs)
            arms[arm].extend(runs)
        delta = scores["candidate"] - scores["base"]
        deltas.append(delta)
        clusters[cluster].append(delta)
        strata[stratum].append(delta)

    result = dict(
        track=track,
        independent=independent,
        repeats=REPEATS,
        clusters=len(clusters),
        bootstrap=dict(samples=SAMPLES, seed=SEED, unit="cluster"),
        arms={k: _arm(arms[k]) for k in ARMS},
        **_contrast(deltas),
        ci95=_interval(clusters),
        strata={k: _contrast(v) for k, v in strata.items()},
        limits=dict(limits),
    )
    result["reasons"] = _reasons(result, limits, arms)
    result["eligible"] = not result["reasons"]
    return result
