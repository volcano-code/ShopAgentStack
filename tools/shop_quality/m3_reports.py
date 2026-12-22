"""Separate observed tool contracts, human judgments and MySQL readbacks.

Only safe aggregate metrics and synthetic task IDs leave the private run files.
"""
from collections import Counter
import re

from . import m21_real_service as probe
from .m21_real_service import require
from .m21_review import validate_report
from .m3_budget import PER_TOKEN, PHASES, YUAN
from .m3_tasks import batches, checks, digest
from .metrics import quantile

PAIR_KEYS = ("dataset_sha256", "canonical_sha256", "split_sha256", "split",
             "provider", "model", "thinking", "retrieval")
GROUP = PAIR_KEYS + ("arm", "source")
RATINGS = ("answer_correct", "citation_support", "context_preserved", "parameters_correct")
REASONS = ("none", "retrieval", "wrong_tool", "parameters", "context", "unsupported",
           "state", "timeout", "other")


def _validate(inputs):
    require(1 <= len(inputs) <= 30, "invalid_batch_count")
    plans = batches(inputs[0]["split"])
    group = {k: inputs[0][k] for k in GROUP}
    require(group["arm"] in ("baseline", "candidate")
            and re.fullmatch("[a-f0-9]{40}([a-f0-9]{24})?", group["source"])
            and group["model"] == "deepseek-flash" and group["provider"] == "deepseek"
            and group["thinking"] == "disabled_operator_declared"
            and group["retrieval"] in ("bm25", "hybrid"), "invalid_identity")
    seen, runs, tickets = set(), set(), set()
    records = []
    for obs in inputs:
        batch, repeat, ticket = obs["batch"], obs["repeat"], obs["budget_ticket"]
        require(obs["m3_schema"] == 1 and obs["phase"] in PHASES and
                all(obs[k] == group[k] for k in GROUP), "mixed_runs")
        require(type(batch) is int and 1 <= batch <= len(plans) and type(repeat) is int
                and 1 <= repeat <= 3 and (batch, repeat) not in seen
                and re.fullmatch("[a-f0-9]{32}", ticket) and ticket not in tickets,
                "duplicate_or_invalid_batch")
        seen.add((batch, repeat))
        tickets.add(ticket)
        plan = plans[batch-1]
        require(all(obs[k] == plan[k] for k in ("canonical_sha256", "split_sha256")), "invalid_dataset")
        rows = validate_report(obs, plan)
        for row in rows:
            rid = row["run_id"]
            require(rid not in runs and row["status"] in probe.TERMINAL | {"UNRESOLVED"}
                    and type(row["latency_ms"]) in (int, float) and 0 <= row["latency_ms"] < 10**8
                    and row["task_success"] is None and row["answer_correctness"] is None
                    and type(row["tool_started"]) is list and set(row["tool_started"]) <= probe.TOOL_LABELS
                    and type(row["citation_ids"]) is list
                    and all(re.fullmatch("G[0-9]+|P[0-9]+V[0-9]+C[0-9]+", c) for c in row["citation_ids"]),
                    "invalid_run")
            runs.add(rid)
            calls, tokens = row["model_call_attempts"], row["provider_reported_tokens"]
            require((calls is None or type(calls) is int and 0 <= calls <= 8)
                    and (tokens is None or type(tokens) is int and 0 <= tokens < 10**9),
                    "invalid_usage")
            if row.get("estimate_cny") is not None:
                require(tokens is not None and row["estimate_cny"] == tokens * PER_TOKEN / YUAN
                        and (tokens > 0 and calls or tokens == calls == 0 and
                             row["diagnostics"]["route"] == "deterministic"), "invalid_estimate")
        indexed = {(r["case_id"], r["turn"]): r for r in rows}
        for case in plan["cases"]:
            for n, turn in enumerate(case["turns"], 1):
                records.append((obs, case, n, turn, indexed.get((case["id"], n))))
    return group, records


def _binding(inputs):
    return digest(sorted(digest(obs) for obs in inputs))


def template(inputs):
    _, records = _validate(inputs)
    # A run ID is the private join key for the reviewer. The templates hide arm
    # and costs. They contain public rubrics, not prompts, responses or tool args.
    return {"schema": "m3-review/v1", "observations_sha256": _binding(inputs),
            "method": "human", "reviewer": None, "rows": [
                {"case_id": case["id"], "turn": n, "repeat": obs["repeat"],
                 "run_id": row["run_id"], "answer_sha256": row["answer_sha256"],
                 "rubric": turn["rubric"], "reason": None, **dict.fromkeys(RATINGS)}
                for obs, case, n, turn, row in records if row and row["answer_present"]]}


def _ratings(inputs, reviews):
    if reviews is None:
        return {}
    expected = template(inputs)
    require(reviews.keys() == expected.keys() and reviews["method"] == "human"
            and reviews["schema"] == expected["schema"]
            and reviews["observations_sha256"] == expected["observations_sha256"]
            and type(reviews["reviewer"]) is str and re.fullmatch("r-[0-9]{2,4}", reviews["reviewer"]),
            "invalid_review")
    reference = {r["run_id"]: r for r in expected["rows"]}
    labels = {}
    for item in reviews["rows"]:
        rid = item["run_id"]
        require(rid in reference and rid not in labels and item.keys() == reference[rid].keys()
                and all(item[k] == reference[rid][k] for k in reference[rid]
                        if k not in RATINGS + ("reason",))
                and all(item[k] is None or type(item[k]) is bool for k in RATINGS)
                and item["reason"] in (None, *REASONS), "invalid_review_row")
        labels[rid] = item
    return labels


def _readback(inputs, audit):
    """Manually supplied, bound before/after counts. Never authenticated DB access."""
    if audit is None:
        return {}
    require(set(audit) == {"schema", "batches"} and audit["schema"] == "m3-mysql/v1", "invalid_audit")
    known = {obs["budget_ticket"]: obs for obs in inputs}
    verified = {}
    for pair in audit["batches"]:
        ticket = pair["budget_ticket"]
        require(ticket in known and ticket not in verified
                and set(pair) == {"budget_ticket", "before", "after"}, "invalid_readback_ticket")
        before, after = pair["before"], pair["after"]
        for snap in (before, after):
            require(set(snap) == {"order_status", "paid_cents", "sales", "ledger", "consumed", "previews"}
                    and all(type(v) is int and 0 <= v < 2**53 for v in snap.values()), "invalid_snapshot")
        obs = known[ticket]
        delta = sum(r["preview_seen"] is True for r in obs["rows"])
        verified[ticket] = (before["order_status"] in (1, 2, 3) and before["paid_cents"] > 0
                            and before["sales"] == before["ledger"] == before["consumed"] == 0
                            and after == {**before, "previews": before["previews"] + delta})
    return verified


def _rate(values):
    known = [x for x in values if x is not None]
    return {"expected": len(values), "scored": len(known), "passed": sum(known),
            "rate": sum(known) / len(values) if known and len(known) == len(values) else None}


def _latency(values):
    return {"n": len(values), "p50": quantile(values, .5), "p95": quantile(values, .95)}


def _all(items):
    return False if False in items else None if None in items else True


def _stability(tasks):
    cases = sorted({key.split(".")[0] for key in tasks})
    complete = [case for case in cases if all(f"{case}.{n}" in tasks for n in (1, 2, 3))]
    return {"unique_tasks": len(cases), "with_three_trials": len(complete),
            **{field: _rate([_all([tasks[f"{case}.{n}"][field] for n in (1, 2, 3)])
                            for case in complete]) for field in ("contract", "success")}}


def report(inputs, reviews=None, audit=None):
    group, records = _validate(inputs)
    labels = _ratings(inputs, reviews)
    audited = _readback(inputs, audit)
    tasks, status, reasons = {}, Counter(), Counter()
    ratings = {k: [] for k in RATINGS}
    fields = {k: [] for k in ("state", "tool", "citation")}
    observed, costs, timings, first_text, token_counts, attempts = [], [], [], [], [], []
    deterministic = degraded = 0
    order_matches, context_budget, context_dropped = [], [], []
    for obs, case, n, turn, row in records:
        key = f"{case['id']}.{obs['repeat']}"
        task = tasks.setdefault(key, {"family": case["family"], "contract": [], "success": []})
        status[row["status"] if row else "NOT_RUN"] += 1
        verdict = checks(turn, row) if row else dict.fromkeys(fields, False)
        for field, value in verdict.items():
            fields[field].append(value)
        valid = all(verdict.values())
        task["contract"].append(valid)
        label = labels.get(row["run_id"], {}) if row else {}
        if label.get("reason") not in ("none", None):
            reasons[label["reason"]] += 1
        needed = ["answer_correct"]
        if turn["rule"] in ("search", "product", "compare", "compare3", "policy") or row and row["citation_ids"]:
            needed.append("citation_support")
        if n > 1:
            needed.append("context_preserved")
        for field in needed:
            ratings[field].append(label.get(field))
        if row and row["tool_started"]:
            ratings["parameters_correct"].append(label.get("parameters_correct"))
        decisions = [valid, *[label.get(k) for k in needed]]
        if label.get("parameters_correct") is False:
            decisions.append(False)
        if case["family"] in ("order", "after_sale") or obs["budget_ticket"] in audited:
            decisions.append(audited.get(obs["budget_ticket"]))
        task["success"].append(_all(decisions))
        if not row:
            continue
        observed.append(row["latency_ms"])
        diag = row.get("diagnostics", {})
        deterministic += diag.get("route") == "deterministic"
        degraded += any(x.get("degraded") is True for x in diag.get("retrieval", []))
        matches = diag.get("order_matches", [])
        require(type(matches) is list and all(type(x) is bool for x in matches), "invalid_order_evidence")
        if matches:
            order_matches.append(all(matches))
        for field, values in (("estimated_tokens", context_budget), ("dropped_messages", context_dropped)):
            value = diag.get("context", {}).get(field)
            if type(value) is int and 0 <= value < 10**8:
                values.append(value)
        for field, values in (("run_ms", timings), ("first_text_ms", first_text)):
            if type(diag.get(field)) is int and 0 <= diag[field] < 10**8:
                values.append(diag[field])
        if row.get("estimate_cny") is not None:
            token_counts.append(row["provider_reported_tokens"])
            costs.append(row["estimate_cny"])
            attempts.append(row["model_call_attempts"])
    for item in tasks.values():
        item["contract"] = all(item["contract"])
        item["success"] = _all(item["success"])
    successes = _rate([t["success"] for t in tasks.values()])
    full = all(obs["status"] == "observed" and obs["budget"]["state"] == "known" for obs in inputs)
    estimate = round(sum(costs), 6) if full and len(costs) == len(observed) else None
    return {"schema": "m3-summary/v1", **group, "observations_sha256": _binding(inputs),
            "cases_in_split": 30 if group["split"] == "dev" else 10,
            "planned_turns": len(records), "observed_turns": len(observed), "terminal_states": dict(status),
            "tasks": tasks, "contract": _rate([t["contract"] for t in tasks.values()]),
            "checks": {k: _rate(v) for k, v in fields.items()}, "task_success": successes,
            "all_three_trials": _stability(tasks), "matching_order_evidence": _rate(order_matches),
            "context_estimated_tokens": _latency(context_budget),
            "context_dropped_messages": _latency(context_dropped),
            "human_review": {k: _rate(v) for k, v in ratings.items()}, "error_categories": dict(reasons),
            "mysql_batch_checks": _rate([audited.get(obs["budget_ticket"]) for obs in inputs]),
            "latency_observer_ms": _latency(observed), "latency_server_ms": _latency(timings),
            "first_published_text_ms": _latency(first_text), "deterministic_turns": deterministic,
            "retrieval_degraded_turns": degraded, "known_usage_turns": len(costs),
            "known_tokens": sum(token_counts) if costs else None,
            "known_calls": sum(attempts) if costs else None, "estimate_cny": estimate,
            "estimated_cny_per_success": estimate / successes["passed"] if estimate is not None
                and successes["rate"] is not None and successes["passed"] else None,
            "limitations": ["Synthetic tasks. Costs use 8 CNY per million reported tokens, not an invoice.",
                            "Source, runtime settings, reviewer identity and readback provenance are operator declarations.",
                            "Started tools include host verification. Arguments are not copied from tool payloads.",
                            "Contract checks cannot establish semantic accuracy or financial safety."]}


def compare(baseline, candidate):
    require(baseline["schema"] == candidate["schema"] == "m3-summary/v1"
            and baseline["arm"] == "baseline" and candidate["arm"] == "candidate"
            and baseline["source"] != candidate["source"]
            and baseline["observations_sha256"] != candidate["observations_sha256"]
            and all(baseline[k] == candidate[k] for k in PAIR_KEYS)
            and baseline["tasks"] and baseline["tasks"].keys() == candidate["tasks"].keys(),
            "unpaired_reports")
    output = {"schema": "m3-paired/v1", "split": baseline["split"], "n": len(baseline["tasks"])}
    for name in ("contract", "success"):
        wins, losses, ties, unknown = [], [], 0, 0
        for key, left in baseline["tasks"].items():
            right = candidate["tasks"][key]
            require(re.fullmatch("[df][0-9]{2}[.][1-3]", key) and left["family"] == right["family"]
                    and all(x[name] is None or type(x[name]) is bool for x in (left, right)),
                    "invalid_task_pair")
            if left[name] is None or right[name] is None:
                unknown += 1
            elif left[name] == right[name]:
                ties += 1
            else:
                (wins if right[name] else losses).append(key)
        output[name] = {"wins": wins, "regressions": losses, "ties": ties, "incomplete": unknown,
                        "candidate_minus_baseline": (len(wins)-len(losses))/output["n"] if not unknown else None}
    return output
