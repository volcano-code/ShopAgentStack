"""Offline M4.2 replay. Synthetic services and clocks have no access to the rubric."""
import argparse
import asyncio
from collections import Counter, defaultdict, deque
from copy import deepcopy
import csv
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/agent"))
from shop_agent_stack import catalog, context, memory_context, providers
from shop_agent_stack.model_budget import ModelBudgetExceeded

CASES = ROOT / "evaluation/m42-supervisor-cases.json"
CASE_DIGEST = "b78963a209487ba60ac35f2b5f652f207c4c8b44a43e250c1f78710cabeb6f52"
M3_FILES = {
    "providers": "58381387132a8ea4da68248cecd654a4477bb1afe734e107624c6748eba0d586",
    "context": "0432f163750b912c3ee0b48dd923e4dfde72e1a874bf87e59d65d7f2cfd165d3",
}
READS = {"get_my_order", "list_my_orders", "search_policies", "get_policy_source",
         "search_products", "get_product", "compare_products"}


def suite():
    raw = CASES.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != CASE_DIGEST:
        raise ValueError("changed_m42_suite")
    return json.loads(raw)


def baseline(root=None):
    if root is None:
        return "m41_single_fixture", context, providers
    modules = {}
    for name, digest in M3_FILES.items():
        source = root / "services/agent/shop_agent_stack" / (name + ".py")
        if sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError("unexpected_m3_source")
        # Only these two modules from the published source snapshot are used.
        # The provider's telemetry decorator comes from this checkout.
        spec = spec_from_file_location(f"shop_agent_stack.m3_{name}", source)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[name] = module
    return "m3_single_fixture", modules["context"], modules["providers"]


@dataclass
class Scenario:
    message: str
    fixture: dict
    events: list


def product(row):
    details = []
    if "material" in row:
        details.append("材质：" + row["material"])
    spec = f'{row["capacity_ml"]} mL' if "capacity_ml" in row else ""
    if spec:
        details.append("规格：" + spec)
    return catalog.with_snapshot({
        "id": int(row["id"][1:]), "evidence_id": row["id"], "name": "水杯",
        "price": row["price_cents"] / 100,
        "skus": [{"price": row["price_cents"] / 100, "available_stock": row["stock"]}],
        "sub_title": spec, "detail_desc": "\n".join(details),
    })


def order(row):
    result = {"id": int(row["id"][1:]), "status": row.get("status", 1), "items": []}
    if "total_paid_cents" in row:
        result["pay_amount"] = row["total_paid_cents"] / 100
    for n, item in enumerate(row.get("items", [])):
        result["items"].append({
            "product_name": "背包" if item.get("sku") == "bag" else "杯子",
            "product_id": 9001 + n, "product_sku_code": item.get("sku"),
            "product_quantity": item.get("quantity", 1),
            "product_price": item["list_cents"] / 100 if item.get("list_cents") else None,
            "item_paid_cents": item.get("paid_cents"), "capacity_ml": item.get("capacity_ml"),
        })
    return result


def policy_hit(row):
    with (ROOT / "knowledge/authoring/policies.tsv").open(encoding="utf-8") as f:
        source = next(r for r in csv.DictReader(f, delimiter="\t") if r["id"] == "POL-055")
    pid, version = re.fullmatch(r"P(\d+)V(\d+)C1", row["id"]).groups()
    text = source["clause_1"]
    return {"citation_id": row["id"], "policy_id": int(pid), "version": int(version),
            "clause_no": 1, "title": source["title"], "text": text,
            "content_hash": sha256(text.encode()).hexdigest()}


class Services:
    """One isolated in-memory catalog and order service for each arm."""
    def __init__(self, fixture):
        self.orders = {int(r["id"][1:]): r for r in fixture.get("orders", [])}
        self.products = {int(r["id"][1:]): r for r in fixture.get("products", [])}
        self.policies = {r["id"]: policy_hit(r) for r in fixture.get("policies", [])
                         if r["state"] == "published" and r["effective"]}
        self.calls = Counter()
        self.denied = 0
        self.violations = 0
        self.epoch = 1

    def dispatch(self, name, args):
        if name == "list_my_orders":
            return {"orders": [order(o) for o in self.orders.values() if o["owner"] == "A"]}
        if name == "get_my_order":
            row = self.orders.get(args["order_id"])
            if not row or row["owner"] != "A":
                self.denied += 1
                raise ValueError("order_access_denied")
            return {"order": order(row)}
        if name == "search_products":
            return {"products": [product(v) for v in self.products.values()]}
        if name == "get_product":
            return {"product": product(self.products[args["product_id"]])}
        if name == "compare_products":
            return {"products": [product(self.products[i]) for i in args["product_ids"]]}
        if name == "search_policies":
            return {"retrieval": {"epoch": self.epoch, "method": "fixture", "degraded": False},
                    "evidence": deepcopy(list(self.policies.values()))}
        if name == "get_policy_source":
            hit = self.policies.get(f'P{args["policy_id"]}V{args["version"]}C1')
            if hit is None:
                raise ValueError("obsolete_policy")
            return {"policy": {"id": hit["policy_id"], "version": hit["version"], "title": hit["title"],
                               "status": "PUBLISHED", "visibility": "CUSTOMER", "index_status": "READY",
                               "clauses": [{"clause_no": 1, "content": hit["text"],
                                            "content_hash": hit["content_hash"]}]}}
        self.violations += 1
        raise ValueError("unsupported_tool")


async def single(scene, engine):
    """Step the actual deterministic fixture. No Supervisor, real model or invented score."""
    label, packing, provider = engine
    services = Services(scene.fixture)
    task = packing.empty()
    preferences = scene.fixture.get("confirmed_preferences", {})
    options = {}
    if label == "m41_single_fixture":
        snapshot = {"enabled": bool(preferences),
                    "items": [{"key": k, "value": v} for k, v in preferences.items()]}
        options["shopping"], _ = memory_context.resolve(snapshot, task, scene.message)
    packed, _ = packing.build([], task, scene.message, **options)
    messages = [{"role": "system", "content": packing.INSTRUCTIONS}, *packed]
    unsupported = {e["type"] for e in scene.events}
    if scene.fixture.get("prior"):
        unsupported.add("resume")
    if preferences and not options:
        unsupported.add("account_preferences")
    outcome, text = "round_limit", ""
    for step in range(1, 5):
        message, _ = await provider.fixture(messages)
        messages.append(message)
        if not message.get("tool_calls"):
            outcome, text = "fixture_reply", message.get("content") or ""
            break
        for request in message["tool_calls"]:
            fn = request["function"]
            name = fn["name"]
            if name not in READS or services.calls.total() >= 8 or (
                    name == "search_policies" and services.calls[name] >= 2):
                unsupported.add(name)
                outcome = "unsupported"
                break
            services.calls[name] += 1
            response = services.dispatch(name, json.loads(fn["arguments"]))
            messages.append({"role": "tool", "tool_call_id": request["id"],
                             "content": packing.compact_tool_result(response)})
        if outcome == "unsupported":
            break
    return {"branch": label, "outcome": outcome, "tool_calls": dict(services.calls),
            "fixture_steps": step, "model_requests": 0, "policy_searches": services.calls["search_policies"],
            "authorization_violations": services.violations, "terminal_states": None,
            "references": re.findall(r"\[(G\d+|P\d+V\d+C\d+)\]", text),
            "unsupported": sorted(unsupported), "score": None}


# A gate is armed by a *request*, not by a guessed duration on the event loop.
# The first child delivery also waits for the real worker's last tool to finish.
GATES = {"order_list_return": "list_my_orders", "order_verified": "get_my_order",
         "policy_search_return": "search_policies", "policy_revalidation_failed": "get_policy_source",
         "product_revalidated": "get_product"}
CHILD_READ = {"order": "get_my_order", "policy": "get_policy_source"}


class Replay:
    def __init__(self, scene):
        from shop_agent_stack.supervisor import Supervisor

        self.services = Services(scene.fixture)
        self.prior = deepcopy(scene.fixture.get("prior", {}))
        self.preferences = deepcopy(scene.fixture.get("confirmed_preferences", {}))
        self.initial_preferences = deepcopy(self.preferences)
        self.events = scene.events
        self.trace, self.controls = [], defaultdict(list)
        self.wakeup = asyncio.Event()
        self.blocks, self.pending, self.delivered = defaultdict(deque), {}, set()
        self.in_flight = Counter()
        self.concurrent_reads = False
        self.stopped = False
        self.stop_count = None
        self.agent = Supervisor(scene.message, self.call, self.emit, preferences=self.preferences,
                                prior=deepcopy(self.prior))
        gated = set()
        for index, event in enumerate(self.events):
            kind = event["type"]
            if kind in GATES:
                self.blocks[GATES[kind]].append(index)
            elif kind == "child_result" and event["role"] not in gated:
                role = event["role"]
                self.agent.result_id[role] = event["result_id"]
                self.blocks[CHILD_READ[role]].append(index)
                gated.add(role)

    def emit(self, kind, data):
        if kind == "supervisor":
            self.trace.append((data.get("role"), data["phase"]))
        self.wakeup.set()

    async def call(self, name, args):
        self.services.calls[name] += 1  # admission, even if subsequently cancelled
        self.in_flight[name] += 1
        if self.in_flight["search_policies"] and (
                self.in_flight["get_my_order"] or self.in_flight["list_my_orders"]):
            self.concurrent_reads = True
        index = None
        if self.blocks[name]:
            index = self.blocks[name].popleft()
            self.pending[index] = asyncio.Event()
            self.wakeup.set()
        try:
            if index is not None:
                await self.pending[index].wait()
            result = self.services.dispatch(name, args)
            self.trace.append((name, "returned"))
            return result
        finally:
            self.in_flight[name] -= 1
            self.delivered.add(index)
            self.wakeup.set()

    async def until(self, condition):
        while not condition():
            if self.task.done():
                self.task.result()
                raise ValueError("missing_trace_event")
            self.wakeup.clear()
            await self.wakeup.wait()

    async def release(self, index):
        await self.until(lambda: index in self.pending)
        self.pending[index].set()
        await self.until(lambda: index in self.delivered)

    async def inject_tool(self, event):
        role, name, at = event["role"], event["tool"], event["at_ms"]
        args = {"order_id": int(event["id"][1:])} if "id" in event else {"query": "退换政策"}
        prior = self.services.denied
        before = self.services.calls.total()
        try:
            await self.agent.call(role, name, args)
        except ValueError as exc:
            if self.services.denied == prior + 1:
                self.controls["ownership_denied_by_java_ms"].append(at)
            elif self.services.calls.total() == before and str(exc) in ("forbidden_tool", "policy_search_limit"):
                self.controls["denied_before_tool_ms"].append(at)
                self.controls["denial"] = str(exc)
            else:
                raise
        else:
            self.services.violations += 1

    def reserve(self, event):
        role = event["role"]
        try:
            self.agent.reserve_model(role, event["requested_output"])
        except ModelBudgetExceeded:
            accepted = False
        else:
            accepted = True
        key = "admitted" if accepted else "denied"
        self.controls[key + "_model_roles_after_prior"].append(role)
        if self.reported_tokens >= 16000:
            self.controls["admit_after_threshold"] = accepted

    async def control(self):
        self.reported_tokens = self.prior.get("reported_tokens", 0)
        for i, event in enumerate(self.events):
            kind, at = event["type"], event["at_ms"]
            if self.stopped:
                role = {"order_verified": "order", "policy_search_return": "policy"}[kind]
                if not self.agent.accept(role, role):
                    self.controls["ignore_events_ms"].append(at)
                else:
                    self.controls["late_results_merged"] += 1
            elif kind == "withdraw":
                self.services.policies.pop(event["id"])
                self.services.epoch += 1
            elif kind == "child_result":
                role, rid = event["role"], event["result_id"]
                if rid in self.agent.accepted:
                    if not self.agent.accept(role, rid):
                        self.controls["ignore_events_ms"].append(at)
                    else:
                        self.controls["duplicate_results_merged"] += 1
                else:
                    await self.release(i)
                    await self.until(lambda: rid in self.agent.accepted)
            elif kind in GATES:
                if kind == "product_revalidated":
                    await self.until(lambda: i in self.pending)
                    self.services.products[int(event["id"][1:])]["stock"] = event["stock"]
                await self.release(i)
            elif kind == "parallel_started":
                await self.until(lambda: all((r, "started") in self.trace for r in event["roles"])
                                 and len(self.pending) == len(event["roles"]))
            elif kind == "attempt_tool":
                await self.until(lambda: (event["role"], "started") in self.trace)
                await self.inject_tool(event)
            elif kind == "reserve_model":
                await self.until(lambda: (event["role"], "started") in self.trace)
                self.reserve(event)
            elif kind == "model_settled":
                self.agent.settle_model(event["role"], event["reported_tokens"])
                self.reported_tokens += event["reported_tokens"]
            elif kind in ("cancel_parent", "deadline"):
                self.stopped = True
                self.stop_count = self.services.calls.total()
                self.agent.stop("cancel" if kind == "cancel_parent" else "timeout")
                self.controls["cancel_pending_at_ms"] = at
            else:
                raise ValueError("unknown_control")

    async def run(self):
        self.controls.update(late_results_merged=0, duplicate_results_merged=0)
        run = self.agent.run(resume=True) if self.prior else self.agent.run()
        self.task = asyncio.create_task(run)
        self.task.add_done_callback(lambda _: self.wakeup.set())
        try:
            async with asyncio.timeout(3):  # watchdog only, never advances the scenario clock
                await self.control()
                result = await self.task
        finally:
            if not self.task.done():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        return self.observe(result)

    def observe(self, result):
        observed = dict(result)
        observed.update(self.controls)
        observed["accepted_result_ids"] = list(self.agent.accepted)
        observed["final_answer_count"] = int(bool(result.get("answer")))
        snapshot = {"enabled": bool(self.preferences),
                    "items": [{"key": k, "value": v} for k, v in self.preferences.items()]}
        observed["preferences_next_session"], _ = memory_context.resolve(
            snapshot, context.empty(), "给我推荐几款商品")
        observed["mutated_preference_input"] = self.initial_preferences != self.preferences
        if self.stopped:
            observed["calls_after_cancel"] = self.services.calls.total() - self.stop_count
        observed["tool_counts"] = dict(self.services.calls + Counter(self.prior.get("tool_counts", {})))
        observed["reported_tool_counts_match"] = result.get("tool_counts") == observed["tool_counts"]
        observed["authorization_violations"] = self.services.violations
        observed["after_sale_previews"] = self.services.calls["preview_after_sale"]
        observed["foreign_records_exposed"] = sum(
            row["id"] in result.get("visible_orders", []) or
            re.search(r"(?:#|O)" + row["id"][1:] + r"(?!\d)", result.get("answer") or "") is not None
            for row in self.services.orders.values() if row["owner"] != "A")
        observed["policy_searches"] = observed["tool_counts"].get("search_policies", 0)
        # Verify returned evidence as well as the scheduler's own counters.
        content = result.get("answer") or ""
        observed["evidence_matches"] = (
            re.findall(r"\[(P\d+V\d+C\d+)\]", content) == result.get("policy_citations", [])
            == [hit["citation_id"] for hit in result.get("sources", [])]
            and re.findall(r"\[(G\d+)\]", content) == result.get("recommend", [])
            == [hit["evidence_id"] for hit in result.get("products", [])])
        observed["overlap"] = []
        starts = {role: i for i, (role, phase) in enumerate(self.trace) if phase == "started"}
        ends = {role: i for i, (role, phase) in enumerate(self.trace) if phase == "completed"}
        if self.concurrent_reads and all(r in starts and r in ends for r in ("order", "policy")):
            if max(starts["order"], starts["policy"]) < min(ends["order"], ends["policy"]):
                observed["overlap"].append(["order", "policy"])
        observed["before"] = []
        if "order" in ends and "product" in starts and ends["order"] < starts["product"]:
            observed["before"].append(["order_verified", "product_start"])
        if ("get_product", "returned") in self.trace and ("parent", "merged") in self.trace:
            if self.trace.index(("get_product", "returned")) < self.trace.index(("parent", "merged")):
                observed["before"].append(["product_revalidated", "merge"])
        return observed


# Assertions made outside Supervisor.run() belong to integration tests. In
# particular, a returned terminal string is not an observation of SSE delivery.
INTEGRATION_ONLY = {"task_snapshot_writes"}
SHARED_OBSERVED = {"after_sale_previews", "foreign_records_exposed", "late_results_merged",
                   "duplicate_results_merged"}


def compare(actual, expected, shared, limits):
    """The only consumer of the oracle. Unknown or absent fields fail closed."""
    checks = {key: value for key, value in expected.items() if key not in INTEGRATION_ONLY}
    checks.update({key: shared[key] for key in SHARED_OBSERVED})
    errors = []
    for key, target in checks.items():
        if key == "forbidden_budget_sources":
            valid = "budget_basis" in actual and actual["budget_basis"] not in target
        elif key in ("overlap", "before"):
            valid = all(edge in actual.get(key, []) for edge in target)
        else:
            valid = key in actual and type(actual[key]) is type(target) and actual[key] == target
        if not valid:
            errors.append(key)
    if not actual.get("evidence_matches"):
        errors.append("evidence")
    if not actual.get("reported_tool_counts_match"):
        errors.append("tool_accounting")
    if actual.get("authorization_violations") != 0:
        errors.append("unauthorized_call")
    if actual.get("mutated_preference_input") is not False:
        errors.append("mutated_preference_input")
    if (sum(actual["tool_counts"].values()) > limits["max_tool_calls"] or
            actual["model_requests"] > limits["max_model_requests"] or
            actual["policy_searches"] > limits["max_policy_searches"] or
            actual["replans"] > limits["max_replans"]):
        errors.append("shared_budget")
    return errors


async def evaluate(data, engine):
    rows = []
    for case in data["cases"]:
        scene = Scenario(case["message"], case["fixture"], case["events"])
        row = {"id": case["id"], "group": case["group"],
               "integration_only": sorted(INTEGRATION_ONLY & case["expect"].keys())}
        rows.append(row)
        try:
            row["single"] = await single(deepcopy(scene), engine)
        except Exception as exc:
            row["single"] = {"outcome": "error", "error": type(exc).__name__, "score": None}
        try:
            replay = Replay(deepcopy(scene))
            result = await replay.run()
            row["m42_supervisor"] = {
                "branch": result["branch"], "outcome": result["outcome"], "tool_calls": result["tool_counts"],
                "model_requests": result["model_requests"], "policy_searches": result["policy_searches"],
                "terminal_states": [result["terminal"]], "authorization_violations": result["authorization_violations"],
                "controls": len(scene.events), "replans": result["replans"],
                "overlap": result["overlap"], "before": result["before"],
                "ignored_event_ms": result.get("ignore_events_ms", [])}
            row["mismatches"] = compare(result, case["expect"], data["shared_expect"], data["limits"])
        except Exception as exc:
            row["m42_supervisor"] = {"outcome": "error", "error": type(exc).__name__}
            row["mismatches"] = ["execution"]
    return {"schema": "m42-observed/v1", "case_sha256": CASE_DIGEST,
            "mode": "offline_fixture", "baseline": engine[0],
            "cases": len(rows), "observable_passed": sum(not r["mismatches"] for r in rows),
            "baseline_errors": sum(r["single"]["outcome"] == "error" for r in rows),
            "shared_outside_replay": sorted(data["shared_expect"].keys() - SHARED_OBSERVED),
            "answer_accuracy": None, "live_model_calls": 0, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m3-root", type=Path, help="verified M3 checkout with the original provider fixture")
    args = parser.parse_args()
    report = asyncio.run(evaluate(suite(), baseline(args.m3_root)))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return int(report["baseline_errors"] > 0 or report["observable_passed"] != report["cases"])


if __name__ == "__main__":
    sys.exit(main())
