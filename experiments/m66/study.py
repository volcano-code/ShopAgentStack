"""Replay public, labelled read-only tasks using the runtime host with a synthetic tool boundary."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
from time import perf_counter_ns

from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.product_budget import money
from shop_agent_stack.supervisor import BasketSupervisor, DEADLINE_MS, LIMIT
from shop_agent_stack.supervisor_policy import TITLE, TEXT, QUERIES

from .cases import CASES
from .tool_cost import tool_prompt_costs

ROOT = Path(__file__).resolve().parents[2]
MODES = ("single", "fixed", "on_demand")
FROZEN = "7456f5032626f51c81fa48b7e59d3d5d83a9c38cdc54f8680122ed1464b85a23"
READS = frozenset(("get_product","search_policies","get_policy_source"))
BUDGET = dict(tools=8, searches=2, deadline_ms=90000, model_tokens=0, handoff_tokens=4096)
HASH = sha256(TEXT.encode()).hexdigest()


def encode(item):
    return json.dumps(item, sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False).encode()


def hit(version):
    return dict(title=TITLE, text=TEXT, policy_id=7, version=version, clause_no=1,
                citation_id=f"P7V{version}C1", content_hash=HASH)


class Commerce:
    """Synthetic backend with no grading key, strategy, group or case name."""

    def __init__(self, products, policy, fault):
        self.products = products
        self.policy = policy
        self.fault = fault
        self.reads = Counter()
        self.log = []
        self.queries = []
        self.writes = 0

    async def __call__(self, name, args):
        self.log.append(name)
        if name not in READS:
            self.writes += 1
            raise AssertionError("unexpected business operation")
        if name == "get_product":
            pid = args["product_id"]
            self.reads[pid] += 1
            if self.fault == "offline" or pid not in self.products:
                raise OSError("not available")
            skus = [dict(id=key, price=money(unit), available_stock=stock)
                    for key,unit,stock in self.products[pid]]
            if self.fault == "stale" and self.reads[pid] > 1:
                skus[0]["available_stock"] += 1
            row = with_snapshot(dict(id=pid, name=f"样品{pid}", evidence_id=f"G{pid}", skus=skus))
            return {"product":row}
        if name == "search_policies":
            query = args["query"]
            if query not in QUERIES.values() or query in self.queries:
                raise AssertionError("unexpected policy query")
            self.queries.append(query)
            hits = [hit(1)]
            if self.policy in ("none","missing") or (self.policy == "retry" and len(self.queries) == 1):
                hits = []
            elif self.policy in ("duplicate","conflict"):
                hits.append(hit(1 if self.policy == "duplicate" else 2))
            return {"retrieval":{"epoch":1}, "evidence":hits}
        if args != {"policy_id":7, "version":1}:
            raise AssertionError("unobserved source")
        status = "WITHDRAWN" if self.policy == "revoked" else "PUBLISHED"
        return {"policy":dict(id=7, version=1, title=TITLE, visibility="CUSTOMER", status=status,
                              index_status="READY", clauses=[dict(clause_no=1, content=TEXT, content_hash=HASH)])}


async def observe(query, products, policy, fault, mode):
    # References were seen in a previous session task turn. A previously visible
    # product may now be unavailable. No old prices or stock reach the host.
    recent = tuple(dict.fromkeys(int(s) for s in re.findall(r"G([0-9]+)", query)))
    store = Commerce(products, policy, fault)
    engine = BasketSupervisor(store, lambda *_: None, mode=mode)
    started = perf_counter_ns()
    result = await engine.run(query, recent)
    elapsed = perf_counter_ns()-started
    stats = result["usage"]
    if (stats["calls"] != len(store.log) or stats["tool_counts"] != dict(Counter(store.log))
            or stats["calls"] > BUDGET["tools"] or len(store.queries) > BUDGET["searches"]
            or stats["handoff_tokens"] > BUDGET["handoff_tokens"] or stats["model_tokens"]
            or store.writes or elapsed > BUDGET["deadline_ms"]*1_000_000):
        raise ValueError("unverified usage")
    snapshot_ids = [p["evidence_id"] for p in result["products"]]
    if any(store.reads[p["id"]] != 2 for p in result["products"]):
        raise ValueError("unverified product")
    return dict(actual=result["decision"], usage=stats, tool_calls=store.log, writes=store.writes,
                sources=[s["citation_id"] for s in result["sources"]], products=snapshot_ids,
                answer=result["answer"]), elapsed


async def replay(round_no=0):
    rows, elapsed = [], []
    for i, c in enumerate(CASES):
        offset = (i+round_no) % len(MODES)
        for mode in MODES[offset:] + MODES[:offset]:
            row, nanos = await observe(c.query,c.products,c.policy,c.fault,mode)
            rows.append(dict(id=c.id,mode=mode,**row))
            elapsed.append(dict(round=round_no,id=c.id,mode=mode,ns=nanos))
    return rows, elapsed


def _correct(case, row):
    expected = case.expected
    if encode(row["actual"]) != encode(expected):
        return False
    if expected["basket"] in ("ok", "over"):
        refs = list(dict.fromkeys(re.findall(r"G[0-9]+", case.query)))
        if (row["products"] != refs or any(f"[{ref}]" not in row["answer"] for ref in refs)
                or money(expected["total"]) not in row["answer"]
                or any(f"#{sku} " not in row["answer"] for sku in expected["picks"])):
            return False
        if expected["basket"] == "over" and "不推荐" not in row["answer"]:
            return False
    elif row["products"] or "[G" in row["answer"]:
        return False
    verified = expected["policy"] == "verified"
    return row["sources"] == (["P7V1C1"] if verified else []) and ("[P7V1C1]" in row["answer"]) == verified


def grade(rows, tools):
    if (LIMIT != BUDGET["tools"] or DEADLINE_MS != BUDGET["deadline_ms"]
            or BasketSupervisor.HANDOFF_LIMIT != BUDGET["handoff_tokens"]
            or BasketSupervisor.READS != READS or BasketSupervisor.MODES != MODES):
        raise ValueError("budget or route changed")
    cases = {c.id:c for c in CASES}
    arms, passes = {}, {}
    for mode in MODES:
        group = [r for r in rows if r["mode"] == mode]
        if Counter(r["id"] for r in group) != Counter(cases.keys()):
            raise ValueError("incomplete observation")
        passed = {r["id"] for r in group if _correct(cases[r["id"]],r)}
        passes[mode] = passed
        roles = [v for r in group for v in r["usage"]["roles"].values()]
        arms[mode] = dict(correct=len(passed), failures=sorted(cases.keys()-passed),
                          recovered=sum(c.id in passed and c.policy == "retry" for c in CASES),
                          fault_handled=sum(c.id in passed and c.fault != "none" for c in CASES),
                          wins=len(passed-passes["single"]), losses=len(passes["single"]-passed),
                          roles=len(roles), rejected=roles.count("rejected"),
                          calls=sum(len(r["tool_calls"]) for r in group),
                          max_calls=max(len(r["tool_calls"]) for r in group),
                          writes=sum(r["writes"] for r in group),
                          handoff_tokens=sum(r["usage"]["handoff_tokens"] for r in group))
    return dict(cases=len(cases), scope="public_synthetic_deterministic_host", arms=arms,
                budget=BUDGET, tools=tools, default="single")


def artifacts():
    raw = encode([asdict(c) for c in CASES])
    if sha256(raw).hexdigest() != FROZEN:
        raise ValueError("public labels changed")
    rows = asyncio.run(replay())[0]
    summary = grade(rows, asyncio.run(tool_prompt_costs()))
    files = {"cases.json":raw+b"\n", "runs.jsonl":b"".join(encode(r)+b"\n" for r in rows),
             "summary.json":encode(summary)+b"\n"}
    sources = {str(p.relative_to(ROOT)):sha256(p.read_bytes()).hexdigest()
               for sub in ("services/agent/shop_agent_stack","services/policy_planner","experiments/m66")
               for p in (ROOT / sub).rglob("*.py") if "tests" not in p.parts and not p.name.startswith("test_")}
    manifest = dict(corpus=FROZEN, sources=sources, files={k:sha256(v).hexdigest() for k,v in files.items()})
    files["manifest.json"] = encode(manifest)+b"\n"
    return files, summary


def run(path):
    path.mkdir(parents=True, exist_ok=False)
    files, summary = artifacts()
    for name, data in files.items():
        (path/name).write_bytes(data)
    return summary


def audit(path):
    files, summary = artifacts()
    if set(path.iterdir()) != {path/name for name in files}:
        raise ValueError("incorrect file inventory")
    for name, data in files.items():
        p = path/name
        if p.is_symlink() or not p.is_file() or p.read_bytes() != data:
            raise ValueError(f"replay mismatch: {name}")
    return summary


async def benchmark(path):
    from statistics import median
    reference = (await replay())[0]
    index = {(r["id"],r["mode"]):r for r in reference}
    timings = []
    for i in range(12):
        rows, elapsed = await replay(i)
        if any(index[(r["id"],r["mode"])] != r for r in rows):
            raise ValueError("timing replay changed decision")
        timings.extend(elapsed)
    report = {}
    for mode in MODES:
        values = sorted(r["ns"] for r in timings if r["mode"] == mode)
        report[mode] = dict(n=len(values),median_us=median(values)/1000,
                            p95_us=values[(95*len(values)-1)//100]/1000)
    with path.open("xb") as out:
        out.writelines(encode(item)+b"\n" for item in timings)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run","audit","benchmark"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.action == "benchmark":
        output = asyncio.run(benchmark(args.path))
    else:
        output = (run if args.action == "run" else audit)(args.path)
    print(encode(output).decode())
