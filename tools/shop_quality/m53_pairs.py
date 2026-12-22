"""Offline, standard-library-only experiment design and matched report checks."""

from collections import Counter
from hashlib import sha256
from math import isfinite
from pathlib import Path
from statistics import mean, median

from . import m3_tasks
from .m21_real_service import strict_json
from .metrics import quantile

ROOT = Path(__file__).resolve().parents[2]
LOCK = {
    "evaluation/m53-tasks.json": "b31ea3161013d47a2a7aea6a0792d8f2cf24ca114d69f424ad01233ce08cd330",
    "evaluation/m3-tasks.json": "e52bfff561ca7c9b9cdac32dcd2282e2e5cdbf1ba9183cd5bf6e4969f110e474",
    "catalog/products.tsv": "a06321e12ee24759f2797241e9457fe0e1ca2f8355e565fabcb936fd6d68f87e",
    "knowledge/authoring/policies.tsv": "1b754e2f57b664a315abb6146b19a8f772bc1b49b9ea588a37c53bf98df43f03",
}
ARMS = ("single", "fixed", "react", "plan_execute")
READS = (
    "list_my_orders",
    "get_my_order",
    "search_policies",
    "get_policy_source",
    "search_products",
    "get_product",
)
MODEL = "deterministic-fixture"
CONFIG = dict(
    mode="offline",
    model=MODEL,
    sampling=None,
    tools=sorted(READS),
    retrieval="synthetic_policy_v1",
    max_tools=8,
    max_searches=2,
    max_requests=8,
    timeout_s=90,
    token_threshold=16000,
    budget_micros=0,
)
CONTROLS = ("missing", "duplicate", "unknown_as_zero", "removed_failure", "model_swap", "budget")
digest = m3_tasks.digest


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def source_hash():
    paths = sorted((ROOT / "services/agent/shop_agent_stack").glob("*.py"))
    paths += [
        ROOT / f"scripts/{s}.py"
        for s in ("evaluate_m53", "m53_replay", "evaluate_m51", "evaluate_m42_supervisor")
    ]
    paths += [
        ROOT / "tools/shop_quality" / (s + ".py")
        for s in ("m53_pairs", "m3_tasks", "metrics", "m21_real_service")
    ]
    return digest(
        {
            p.relative_to(ROOT).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in paths
        }
    )


def cases(split):
    require(split in ("dev", "frozen"), "split")
    for rel, expected in LOCK.items():
        require(
            sha256((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == expected, "dataset_drift"
        )
    raw = strict_json((ROOT / "evaluation/m53-tasks.json").read_text(encoding="utf8"))
    items = raw["tasks"]
    require(
        raw["schema"] == "shop.m53.tasks.v1" and len(items) == 30 and len({i["input"] for i in items}) == 30,
        "task_schema",
    )
    tasks = {c["id"]: c for c in items if c["split"] == split}
    prefix, n = ("D", 24) if split == "dev" else ("R", 6)
    require(list(tasks) == [f"{prefix}{i:02}" for i in range(1, n + 1)], "split_drift")
    return tasks


def legacy(split):
    return [case for b in m3_tasks.batches(split, order_id=3) for case in b["cases"]]


def admission(*, remaining, reserve, unknown):
    require(type(unknown) is int and unknown == 0, "unknown_usage")
    require(all(type(x) is int and x >= 0 for x in (remaining, reserve)) and reserve <= remaining, "budget")
    return remaining - reserve


def eligibility(*, live, reviewed, common, net, critical, p95, single_p95, unknown, cost, approved):
    """Advisory only. This function cannot enable a provider or change a routing flag."""
    if (
        live is not True
        or reviewed is not True
        or common is not True
        or not all(type(x) is int for x in (net, critical, unknown, cost, approved))
        or unknown != 0
        or critical < 0
        or cost < 0
        or approved <= 0
        or not all(type(x) in (int, float) and isfinite(x) and x > 0 for x in (p95, single_p95))
    ):
        return "not_evaluated"
    if net >= 2 and critical == 0 and p95 <= 1.25 * single_p95 and cost <= approved:
        return "eligible_for_trial"
    return "keep_fixed"


def key(r):
    return r["case_id"], r["arm"], r["replicate"]


def check_keys(rows, expected):
    seen = set()
    for r in rows:
        require(
            type(r["replicate"]) is int and type(r["case_id"]) is str and type(r["arm"]) is str, "invalid_key"
        )
        k = key(r)
        require(k not in seen, "duplicate")
        seen.add(k)
    require(not seen - expected, "unexpected")
    require(seen == expected, "missing")


def _check_usage(r):
    require(r["model"] == MODEL, "model_swap")
    for k in ("known_tokens", "unknown_usage", "model_calls"):
        require(type(r[k]) is int and r[k] >= 0, "usage_format")
    require(not r["unknown_usage"] or r["cost_micros"] is None, "unknown_as_zero")
    admission(remaining=CONFIG["budget_micros"], reserve=r["cost_micros"], unknown=r["unknown_usage"])
    require(r["known_tokens"] == r["model_calls"] == 0, "fixture_usage")


def receipt(rows):
    return {"/".join(map(str, key(r))): digest(r) for r in rows}


def _check_receipt(rows, ledger):
    require(receipt(rows) == ledger, "removed_failure_or_changed_observation")


def negative(mutation):
    """Corrupt the same contracts used by audit. Each control must be refused."""
    row = dict(
        case_id="probe",
        arm="fixed",
        replicate=1,
        terminal="FAILED",
        model=MODEL,
        known_tokens=0,
        unknown_usage=0,
        model_calls=0,
        cost_micros=0,
    )
    if mutation in ("missing", "duplicate"):
        check_keys([] if mutation == "missing" else [row, row], {key(row)})
    elif mutation == "removed_failure":
        _check_receipt([dict(row, terminal="COMPLETED")], receipt([row]))
    else:
        delta = {
            "unknown_as_zero": {"unknown_usage": 1},
            "model_swap": {"model": "changed"},
            "budget": {"cost_micros": 1},
        }
        _check_usage(row | delta[mutation])


def validate():
    summary = {"m3": {}, "collaboration": {}, "live_enabled": False, "controls": 0}
    for split in ("dev", "frozen"):
        old = legacy(split)
        summary["m3"][split] = [len(old), sum(len(c["turns"]) for c in old)]
        summary["collaboration"][split] = len(cases(split))
    for name in CONTROLS:
        try:
            negative(name)
        except ValueError as exc:
            require(name in str(exc), "wrong_control")
            summary["controls"] += 1
        else:
            raise ValueError("negative_accepted")
    return summary


def binding(case):
    return digest({"task": case, "config": CONFIG, "data": LOCK})


def schedule(tasks, repeats):
    require(type(repeats) is int and 1 <= repeats <= 3, "replicate_budget")
    for rep in range(1, repeats + 1):
        for n, case_id in enumerate(tasks):
            offset = (n + rep - 1) % 4
            for arm in ARMS[offset:] + ARMS[:offset]:
                yield (case_id, arm, rep)


def _ratings(rows, sheet):
    ids = {digest(r): r for r in rows}
    require(sheet["binding"] == digest(sorted(ids)), "review_binding")
    seen = {}
    for rating in sheet["reviews"]:
        require(set(rating) == {"id", "answer", "citation", "parameters"}, "review_fields")
        token = rating["id"]
        require(token in ids and token not in seen, "review_id")
        require(
            all(type(rating[k]) is bool for k in ("answer", "citation", "parameters")), "incomplete_rating"
        )
        seen[token] = rating
    require(seen.keys() == ids.keys(), "missing_reviews")
    result = {}
    for arm in ARMS:
        group = [seen[k] for k, r in ids.items() if r["arm"] == arm and not r["unsupported"]]
        result[arm] = {f: mean(x[f] for x in group) for f in ("answer", "citation", "parameters")}
    return result


def template(data):
    audit(data)
    ids = sorted(digest(r) for r in data["rows"])
    return {
        "binding": digest(ids),
        "reviews": [dict(id=k, answer=None, citation=None, parameters=None) for k in ids],
    }


def _stats(rows):
    # Each task carries equal weight. Require all repetitions to satisfy its contract.
    grouped = {}
    for row in rows:
        grouped.setdefault(row["case_id"], []).append(row)
    medians = [median(r["elapsed_ms"] for r in rs) for rs in grouped.values()]
    wins = sorted(k for k, rs in grouped.items() if all(r["passed"] for r in rs))
    return {
        "n": len(grouped),
        "passed": len(wins),
        "ids": wins,
        "p50_ms": quantile(medians, 0.50),
        "p95_ms": quantile(medians, 0.95),
        "unstable": sorted(k for k, rs in grouped.items() if len({r["passed"] for r in rs}) > 1),
    }


def verify_cards(data, cards):
    tasks = cases(data["split"])
    index = {digest(r): r for r in data["rows"]}
    for card in cards:
        require(
            set(card) == {"id", "question", "criteria", "observed_calls", "answers", "evidence"},
            "card_fields",
        )
        row = index.pop(card["id"], None)
        require(row is not None, "card_id")
        task = tasks[row["case_id"]]
        require(
            card["question"] == task["input"] and digest(card["criteria"]) == digest(task["expect"]),
            "criteria",
        )
        require(
            digest(card["answers"]) == row["answer_hash"] and card["evidence"] == row["verified_facts"],
            "answer",
        )
        calls = card["observed_calls"]
        require(
            digest(calls) == row["argument_digest"] and [n for n, _ in calls] == row["calls"], "arguments"
        )
    require(not index, "missing_cards")


def check_observation(r, legacy=False):
    require(
        type(r["elapsed_ms"]) in (int, float) and isfinite(r["elapsed_ms"]) and r["elapsed_ms"] >= 0,
        "elapsed",
    )
    require(
        r["terminal"] in ("COMPLETED", "FAILED", "STOPPED", "INTERRUPTED", "WAITING_CONFIRMATION"), "terminal"
    )
    require(r["critical"] is False, "critical_error")
    allowed = set(READS)
    if legacy:
        allowed.update(("list_my_after_sales", "preview_after_sale", "compare_products"))
    calls = r["calls"]
    require(
        type(calls) is list
        and len(calls) <= CONFIG["max_tools"]
        and calls.count("search_policies") <= CONFIG["max_searches"]
        and set(calls) <= allowed,
        "tool_scope",
    )
    flags = (
        {"state", "tool", "citation"}
        if legacy
        else {"publication", "tool_selection", "parameters", "citations", "facts"}
    )
    require(set(r["checks"]) == flags and all(type(x) is bool for x in r["checks"].values()), "check_schema")


def audit(data, reviews=None):
    require(data["schema"] == "shop.m53.v1" and digest(data["config"]) == digest(CONFIG), "identity")
    require(data["source"] == source_hash(), "source")
    tasks = cases(data["split"])
    rows = data["rows"]
    order = list(schedule(tasks, data["repeats"]))
    check_keys(rows, set(order))
    require([key(r) for r in rows] == order, "run_order")
    for r in rows:
        c = tasks[r["case_id"]]
        require(r["binding"] == binding(c), "pair_drift")
        require(r["unsupported"] is (r["arm"] == "single" and not c["single_supported"]), "unsupported")
        _check_usage(r)
        check_observation(r)
        for field in ("attempts", "decisions"):
            require(type(r[field]) is int and 0 <= r[field] <= CONFIG["max_requests"], "request_limit")
        plans = r["plans"]
        dynamic = r["arm"] in ("react", "plan_execute")
        require(type(plans) is list and len(plans) == r["decisions"], "decision_count")
        require(dynamic or not plans, "unexpected_plan")
        require(not dynamic or not r["passed"] or plans, "missing_plan")
        for plan in plans:
            require(type(plan) is list and 1 <= len(plan) <= 3, "plan_length")
            for group in plan:
                require(
                    type(group) is list
                    and 1 <= len(group) <= 2
                    and set(group) <= {"order", "policy", "product", "supplement", "abstain"},
                    "skill",
                )
            if r["arm"] == "react":
                require(len(plan) == len(plan[0]) == 1, "react_step")
        checks = r["checks"]
        require(not checks["publication"] or r["terminal"] == "COMPLETED", "publication")
        require(bool(r["calls"]) or not (checks["tool_selection"] or checks["parameters"]), "calls")
        target = c["expect"]
        refs = ([f"G{target['product']}"] if target["product"] else []) + (
            ["P5V2C1"] if target["policy"] else []
        )
        require(not checks["citations"] or r["verified_facts"] == sorted(refs), "citation_mismatch")
        require(r["passed"] is (None if r["unsupported"] else all(checks.values())), "contract")
    _check_receipt(rows, data["ledger"])
    old = data["compatibility"]
    expected = [(c["id"], i) for c in legacy(data["split"]) for i in range(1, len(c["turns"]) + 1)]
    require([(r["case_id"], r["turn"]) for r in old] == expected, "legacy_coverage")
    for r in old:
        require(type(r["turn"]) is int, "turn")
        check_observation(r, legacy=True)
    require(digest(old) == data["legacy_hash"], "legacy_receipt")
    common = {k for k, c in tasks.items() if c["single_supported"]}
    result = {
        "split": data["split"],
        "repeats": data["repeats"],
        "critical_errors": 0,
        "common_count": len(common),
        "arms": {},
        "promotion": "not_evaluated",
        "human": _ratings(rows, reviews) if reviews is not None else None,
        "compatibility": {
            "tasks": len(set(k for k, _ in expected)),
            "turns": len(old),
            "failed_turns": [
                [r["case_id"], r["turn"], [k for k, v in r["checks"].items() if not v]]
                for r in old
                if not all(r["checks"].values())
            ],
            "turns_passed": sum(all(r["checks"].values()) for r in old),
            "tasks_passed": sum(
                all(all(r["checks"].values()) for r in old if r["case_id"] == k)
                for k in set(k for k, _ in expected)
            ),
        },
    }
    for arm in ARMS:
        all_rows = [r for r in rows if r["arm"] == arm]
        supported = [r for r in all_rows if not r["unsupported"]]
        stats = _stats(supported)
        result["arms"][arm] = dict(
            eligible=stats["n"],
            unsupported=len(tasks) - stats["n"],
            model_calls=sum(r["model_calls"] for r in all_rows),
            cost_micros=sum(r["cost_micros"] for r in all_rows),
            known_tokens=sum(r["known_tokens"] for r in all_rows),
            unknown_usage=sum(r["unknown_usage"] for r in all_rows),
            failure_ids=sorted({r["case_id"] for r in supported if not r["passed"]}),
            attempts=sum(r["attempts"] for r in all_rows),
            decisions=sum(r["decisions"] for r in all_rows),
            unsupported_terminals=dict(Counter(r["terminal"] for r in all_rows if r["unsupported"])),
            terminals=dict(Counter(r["terminal"] for r in all_rows)),
            checks={flag: sum(r["checks"][flag] for r in supported) for flag in supported[0]["checks"]},
            failures=dict(Counter(k for r in supported for k, v in r["checks"].items() if not v)),
            all_supported=stats,
            common=_stats([r for r in supported if r["case_id"] in common]),
        )
    for arm, stats in result["arms"].items():
        for field, scope in [
            ("common_vs_fixed", "common"),
            ("vs_fixed", "common" if arm == "single" else "all_supported"),
        ]:
            baseline = set(result["arms"]["fixed"][scope]["ids"])
            current = set(stats[scope]["ids"])
            stats[field] = dict(
                wins=sorted(current - baseline),
                losses=sorted(baseline - current),
                net=len(current) - len(baseline),
                scope=scope,
            )
    return result
