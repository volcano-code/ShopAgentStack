"""M3 paired evaluation. Only 'run' with dedicated consent may contact a loopback Agent."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from . import m21_real_service as probe, m3_budget as budget
from .m21_real_service import require
from .m3_tasks import batches
from .m3_reports import compare, report, template
from .m21_review import read_report

DEFAULT_LEDGER = probe.ROOT / ".local/m3-budget.sqlite"


def record_usage(row, evidence, usage):
    """No bill inferred from a missing observation, including failed requests."""
    counts = row["model_call_attempts"]
    tokens = row["provider_reported_tokens"]
    row["diagnostics"] = evidence["diagnostics"] if evidence else {}
    row["estimate_cny"] = None
    require(usage and usage.get("complete") is True and type(counts) is int and 0 <= counts <= 8
            and usage.get("usage_unknown_calls") == 0, "unknown_usage")
    if counts == 0:
        # The versioned deterministic path emits an explicit route and never
        # invokes a provider. Zero receipts on other paths prove no such thing.
        require(row["diagnostics"].get("route") == "deterministic"
                and tokens is None and usage.get("reported_token_sum") == 0, "unknown_usage")
        row["provider_reported_tokens"] = 0
    else:
        require(type(tokens) is int and tokens > 0 and usage.get("reported_token_sum") == tokens
                and usage.get("usage_reported_calls") == counts, "unknown_usage")
    row["estimate_cny"] = row["provider_reported_tokens"] * budget.PER_TOKEN / budget.YUAN
    require(row["estimate_cny"] <= budget.RESERVE_PER_TURN / budget.YUAN, "turn_cost_overrun")
    require(not row["operation_event_seen"], "unexpected_operation")


def execute(args, env, plan):
    args.provider = "deepseek"
    args.turn_count = plan["turn_count"]
    args.max_model_attempts = plan["max_possible_model_attempts"]
    endpoint, bearer = probe.approve_execution(args, env)
    require(args.nonthinking_ack and args.model == "deepseek-flash", "explicit_non_thinking_flash_required")
    require(bool(re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", args.source)), "invalid_source")
    if plan["split"] == "frozen":
        require(args.frozen_ack and args.phase in ("baseline", "final"), "frozen_execution_refused")
    require(args.phase not in ("baseline", "dev") or (args.phase == "baseline") ==
            (args.arm == "baseline"), "wrong_phase_for_arm")
    require(not plan["needs_order"] or args.order_id is not None, "synthetic_order_required")
    require(1 <= args.repeat <= 3, "invalid_repeat")
    require(args.out.suffix == ".json" and args.out.parent.is_dir()
            and not args.out.exists() and not args.out.is_symlink(), "invalid_or_existing_output")
    ticket = budget.reserve(args.ledger, args.phase, args.turn_count)
    try:
        client = probe.LoopbackAgent(endpoint, bearer)
        catalog = client.call("GET", "/providers")
        require(type(catalog) is list and any(type(p) is dict and p.get("id") == args.provider
                and p.get("model") == args.model and p.get("configured") is True
                and p.get("test") is False for p in catalog), "model_not_configured")
    except Exception:
        # The lookup cannot invoke the model. Settle before propagating failure.
        budget.settle(args.ledger, ticket, 0)
        raise
    # No automatic retries. Exceptions leave a pending reservation in the ledger.
    result = probe.observe({**plan, "order_id": args.order_id}, client, args.provider,
                           on_turn=record_usage, max_polls=100)
    rows = result["rows"]
    tokens = None
    if result["status"] == "observed" or result["failure_code"] in ("turn_cost_overrun", "unexpected_operation"):
        tokens = sum(row["provider_reported_tokens"] for row in rows)
    receipt = budget.settle(args.ledger, ticket, tokens)
    result.update({k: plan[k] for k in ("batch", "canonical_sha256", "split_sha256")})
    result.update({"m3_schema": 1, "source": args.source, "arm": args.arm, "phase": args.phase,
                   "model": args.model, "thinking": "disabled_operator_declared",
                   "retrieval": args.retrieval, "repeat": args.repeat,
                   "budget": receipt, "budget_ticket": ticket})
    probe.private_write(args.out, result)
    return {"status": result["status"], "observed_turns": len(rows), "expected_turns": args.turn_count,
            "failure_code": result["failure_code"], "budget": receipt,
            "budget_ticket": ticket, "estimate_cny": None if tokens is None else
            tokens * budget.PER_TOKEN / budget.YUAN}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    preflight, run = [commands.add_parser(name) for name in ("preflight", "run")]
    for sub in (preflight, run):
        sub.add_argument("--split", choices=("dev", "frozen"), default="dev")
        sub.add_argument("--batch", type=int, required=sub is run)
        sub.add_argument("--order-id", type=int)
    run.add_argument("--arm", choices=("baseline", "candidate"), required=True)
    run.add_argument("--phase", choices=tuple(budget.PHASES), required=True)
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--source", required=True, help="Operator-declared deployment commit or SHA256.")
    run.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    run.add_argument("--endpoint", required=True)
    run.add_argument("--model", choices=("deepseek-flash",), default="deepseek-flash")
    run.add_argument("--retrieval", choices=("bm25", "hybrid"), default="bm25")
    run.add_argument("--consent", default="")
    run.add_argument("--isolated-ack", default="")
    run.add_argument("--execute-live", action="store_true")
    run.add_argument("--nonthinking-ack", action="store_true")
    run.add_argument("--frozen-ack", action="store_true")
    review, summary, paired = [commands.add_parser(name) for name in ("review", "report", "compare")]
    for sub in (review, summary):
        sub.add_argument("--input", type=Path, nargs="+", required=True)
    summary.add_argument("--reviews", type=Path)
    summary.add_argument("--audit", type=Path)
    paired.add_argument("--baseline", type=Path, required=True)
    paired.add_argument("--candidate", type=Path, required=True)
    for sub in (preflight, run, review, summary, paired):
        sub.add_argument("--out", type=Path, required=sub in (run, review))
    return p


def main(argv=None, env=None):
    args = parser().parse_args(argv)
    try:
        if args.command in ("preflight", "run"):
            plans = batches(args.split, order_id=args.order_id)
            if args.batch is not None:
                require(1 <= args.batch <= len(plans), "invalid_batch")
                plans = [plans[args.batch-1]]
            if args.command == "run":
                output = execute(args, os.environ if env is None else env, plans[0])
                print(json.dumps(output, sort_keys=True))
                return 0 if (output["status"] == "observed" and
                             output["observed_turns"] == output["expected_turns"]) else 2
            output = {"mode": "preflight_only", "split": args.split, "network_called": False,
                      "paid_model_called": False, "phase_limits_cny": budget.PHASES,
                      "stop_new_cny": 80, "ceiling_cny": 100,
                      "batches": [{k: v for k, v in b.items() if k != "cases"} for b in plans]}
        elif args.command == "compare":
            output = compare(read_report(args.baseline), read_report(args.candidate))
        else:
            observations = [read_report(path) for path in args.input]
            if args.command == "review":
                output = template(observations)
            else:
                output = report(observations, read_report(args.reviews) if args.reviews else None,
                                read_report(args.audit) if args.audit else None)
        if args.out:
            probe.private_write(args.out, output)
        else:
            print(json.dumps(output, sort_keys=True, allow_nan=False))
        return 0
    except probe.ProbeError as exc:
        print(f"M3 refused: {exc.args[0]}", file=sys.stderr)
    except (sqlite3.Error, OSError, TypeError, KeyError, ValueError, UnicodeError, OverflowError):
        print("M3 invalid input or storage unavailable. Verify ledger and private evidence.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
