"""M6.8 paired CPU inference trials with frozen weights and development inputs.

Eight requests arrive together. A trial starts with an empty decision cache.
Only the proposal letter can be reused. Commerce checks apply to every request.
"""

from copy import deepcopy
from hashlib import sha256
import json
import random
import re
import resource
from time import perf_counter_ns


SEED = 68041
ARMS = ("single", "cache", "batch4")
REPEATS = 3
WIDTH = 4
BURST = WIDTH * 2
SCHEMA = "m68-inference-v1"


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value):
    return sha256(_canonical(value).encode()).hexdigest()


def _row(row):
    return {
        k: deepcopy(row[k]) for k in ("question", "products", "previous", "options")
    }


def cache_key(row, *, model_version, prompt_version):
    from .dataset import render

    for version in (model_version, prompt_version):
        _require(
            type(version) is str and re.fullmatch("[0-9a-f]{64}", version),
            "version digest",
        )
    # Rendering binds the key to exact candidate titles and formatting, too.
    view = _row(row)
    return _digest([SCHEMA, model_version, prompt_version, view, render(view)])


def _plan(rows, model_version, prompt_version):
    _require(
        len(rows) >= REPEATS * WIDTH and all(row["split"] == "dev" for row in rows),
        "development rows required",
    )
    keys = [
        cache_key(row, model_version=model_version, prompt_version=prompt_version)
        for row in rows
    ]
    _require(len(set(keys)) == len(rows), "duplicate model input")
    rng = random.Random(SEED)
    arms = list(ARMS)
    rng.shuffle(arms)
    order = rng.sample(range(len(rows)), REPEATS * WIDTH)
    trials = []
    for i in range(REPEATS):
        first = order[i * WIDTH : (i + 1) * WIDTH]
        again = rng.sample(first, WIDTH)
        # Latin square balances all three positions across repeats.
        for arm in arms[i:] + arms[:i]:
            trials.append(dict(repeat=i + 1, arm=arm, indices=first + again))
    return dict(
        schema=SCHEMA,
        seed=SEED,
        model_version=model_version,
        prompt_version=prompt_version,
        inputs_sha256=_digest(keys),
    ), trials


def _choices(batch, n):
    _require(
        type(batch) is list
        and len(batch) == n
        and all(type(c) is str and c in ("A", "B", "C", "D") for c in batch),
        "invalid decision batch",
    )
    return batch


def _predict(predict, batch):
    return _choices(predict([_row(r) for r in batch]), len(batch))


def burst(
    predict,
    rows,
    arm,
    *,
    model_version,
    prompt_version,
    capacity=BURST,
    timeout_ns=None,
    clock=perf_counter_ns,
):
    """A bounded single-consumer queue with a shared arrival and optional deadline."""
    _require(
        arm in ARMS and type(capacity) is int and 1 <= capacity <= BURST,
        "unknown arm or capacity",
    )
    _require(
        timeout_ns is None or type(timeout_ns) is int and timeout_ns > 0, "deadline"
    )
    _require(
        1 <= len(rows) <= BURST and all(row["split"] == "dev" for row in rows),
        "development burst",
    )
    width = WIDTH if arm == "batch4" else 1
    cache = {}
    size = len(rows)
    accepted = min(size, capacity)
    states = ["rejected"] * size
    choices = [None] * size
    elapsed = [0] * size
    cache_hits = [False] * size
    forward_sizes = []
    start = clock()
    for offset in range(0, accepted, width):
        batch = rows[offset : min(offset + width, accepted)]
        if timeout_ns is not None and clock() - start >= timeout_ns:
            states[offset:accepted] = ["expired"] * (accepted - offset)
            break
        key = None
        if arm == "cache":
            key = cache_key(
                batch[0], model_version=model_version, prompt_version=prompt_version
            )
        if key is not None and key in cache:
            output = [cache[key]]
            cache_hits[offset] = True
        else:
            forward_sizes.append(len(batch))
            output = _predict(predict, batch)
            if key is not None:
                cache[key] = output[0]
        end = clock() - start
        late = timeout_ns is not None and end >= timeout_ns
        for i, choice in enumerate(output, offset):
            states[i] = "late" if late else "ok"
            choices[i] = None if late else choice
            elapsed[i] = end
    return dict(
        states=states,
        choices=choices,
        elapsed_ns=elapsed,
        cache_hits=cache_hits,
        forward_sizes=forward_sizes,
    )


def benchmark(predict, rows, *, model_version, prompt_version):
    """Caller supplies one immutable, synchronous, base-model inference function."""
    rows = list(rows)
    info, plan = _plan(rows, model_version, prompt_version)
    warmup = [rows[i] for i in plan[0]["indices"][:WIDTH]]
    _predict(predict, warmup[:1])
    _predict(predict, warmup)
    trials = []
    for spec in plan:
        slots = [rows[i] for i in spec["indices"]]
        result = burst(
            predict,
            slots,
            spec["arm"],
            model_version=model_version,
            prompt_version=prompt_version,
        )
        _require(result.pop("states") == ["ok"] * BURST, "incomplete trial")
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        trials.append(dict(spec, **result, peak_rss_kib=peak))
    return dict(info, trials=trials, summary=_summary(trials, plan))


def _summary(trials, plan):
    _require(
        type(trials) is list and len(trials) == len(plan),
        "incomplete inference trial set",
    )
    last_peak = 0
    matrix = {}
    for trial, spec in zip(trials, plan):
        _require(
            type(trial) is dict
            and trial.keys()
            == spec.keys()
            | {"choices", "elapsed_ns", "peak_rss_kib", "cache_hits", "forward_sizes"}
            and all(_canonical(trial[k]) == _canonical(v) for k, v in spec.items()),
            "trial order or inputs",
        )
        choices = _choices(trial["choices"], BURST)
        times = trial["elapsed_ns"]
        _require(
            type(times) is list
            and len(times) == BURST
            and all(type(t) is int and 0 < t < 2**63 for t in times),
            "invalid receipt times",
        )
        width = WIDTH if spec["arm"] == "batch4" else 1
        flags = [spec["arm"] == "cache" and i >= WIDTH for i in range(BURST)]
        expected = [width] * ((BURST - sum(flags)) // width)
        _require(
            _canonical(trial["cache_hits"]) == _canonical(flags)
            and _canonical(trial["forward_sizes"]) == _canonical(expected),
            "cache or batch routing",
        )
        for i in range(1, BURST):
            _require(
                (times[i] == times[i - 1]) if i % width else (times[i] > times[i - 1]),
                "invalid dispatch times",
            )
        peak = trial["peak_rss_kib"]
        _require(
            type(peak) is int and peak > 0 and peak >= last_peak, "invalid process RSS"
        )
        last_peak = peak
        if spec["arm"] == "cache":
            seen = {}
            for index, choice in zip(spec["indices"], choices):
                _require(
                    seen.setdefault(index, choice) == choice,
                    "cache hit differs from stored output",
                )
        matrix[spec["arm"], spec["repeat"]] = trial
    summary = {}
    for arm in ARMS:
        cells = [matrix[arm, i + 1] for i in range(REPEATS)]
        latencies = sorted(t for cell in cells for t in cell["elapsed_ns"])
        n = len(latencies)
        total = sum(cell["elapsed_ns"][-1] for cell in cells)
        mismatches = sum(
            c != b
            for cell in cells
            for c, b in zip(
                cell["choices"], matrix["single", cell["repeat"]]["choices"]
            )
        )
        hits = sum(sum(cell["cache_hits"]) for cell in cells)
        summary[arm] = dict(
            requests=n,
            forward_calls=sum(len(cell["forward_sizes"]) for cell in cells),
            model_rows=sum(sum(cell["forward_sizes"]) for cell in cells),
            hits=hits,
            hit_rate=hits / n,
            throughput=n * 1e9 / total,
            elapsed_ms=total / 1e6,
            p50_ms=latencies[(50 * n - 1) // 100] / 1e6,
            p95_ms=latencies[(95 * n - 1) // 100] / 1e6,
            peak_rss_kib=max(cell["peak_rss_kib"] for cell in cells),
            mismatches=mismatches,
            equivalent=(mismatches == 0),
        )
    return summary


def audit(report, rows, *, model_version=None, prompt_version=None):
    _require(
        type(report) is dict and {"model_version", "prompt_version"} <= report.keys(),
        "missing inference report",
    )
    info, plan = _plan(
        list(rows),
        report["model_version"] if model_version is None else model_version,
        report["prompt_version"] if prompt_version is None else prompt_version,
    )
    _require(
        report.keys() == info.keys() | {"trials", "summary"}
        and all(_canonical(report[k]) == _canonical(v) for k, v in info.items()),
        "inference protocol drift",
    )
    result = _summary(report["trials"], plan)
    _require(
        _canonical(result) == _canonical(report["summary"]),
        "inference summary mismatch",
    )
    return result
