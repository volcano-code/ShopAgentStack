"""Host-validated, read-only skill scheduling. No provider text reaches commerce."""
from .observability import timed
import asyncio
from collections import Counter
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class Skill:
    tools: frozenset[str]
    description: str


# Only reviewed host implementations can be registered. MCP descriptions and
# extra tools discovered at runtime never become planner instructions.
SKILLS = {
    "order": Skill(frozenset({"list_my_orders", "get_my_order"}), "核对本人订单和所需单件信息"),
    "policy": Skill(frozenset({"search_policies", "get_policy_source"}), "查找并核对售后申请政策"),
    "product": Skill(frozenset({"search_products", "get_product"}), "按已核实的条件选品并核对库存"),
    "supplement": Skill(frozenset({"search_policies", "get_policy_source"}), "换模板补查一次"),
    "abstain": Skill(frozenset(), "放弃政策结论，保留证据缺口"),
}
STRATEGIES = ("react", "plan_execute")
INVALID = "未能核实执行计划，本轮已停止"
INSTRUCTIONS = """只调用一次 submit_schedule。react 每次仅选择一个可执行技能。
plan_execute 分批安排全部剩余技能，每个恰好一次。order 与 policy 可并行。
遇到选择项时先单独选 supplement 或 abstain 之一，再安排其余批次。
product 必须最后单独执行。仅提交技能名，不返回解释、业务参数或答案。"""


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError(INVALID)
    return data


def _decode(message):
    try:
        calls = message["tool_calls"]
        if (message.get("role") != "assistant" or type(calls) is not list or len(calls) != 1
                or calls[0]["type"] != "function" or message.get("content")):
            raise ValueError
        fn = calls[0]["function"]
        raw = fn["arguments"]
        if fn["name"] != "submit_schedule" or type(raw) is not str or len(raw) > 1024:
            raise ValueError
        obj = json.loads(raw, object_pairs_hook=_unique)
        if type(obj) is not dict or set(obj) != {"batches"}:
            raise ValueError
        return obj["batches"]
    except (AttributeError, KeyError, IndexError, ValueError, TypeError, RecursionError):
        raise ValueError(INVALID) from None


def _definition(names):
    batch = {"type":"array", "items":{"type":"string", "enum":names}, "minItems":1, "maxItems":2}
    return {"type":"function", "function":{
        "name":"submit_schedule", "description":"提交一份分批只读执行计划",
        "parameters":{"type":"object", "properties":{
            "batches":{"type":"array", "items":batch, "minItems":1, "maxItems":3}},
            "required":["batches"], "additionalProperties":False}}}


def _validate(batches, strategy, pending, alternatives):
    if (type(batches) is not list or not 1 <= len(batches) <= 3 or
            any(type(b) is not list or not 1 <= len(b) <= 2 or
                any(type(s) is not str for s in b) for b in batches)):
        raise ValueError(INVALID)
    steps = [s for b in batches for s in b]
    if alternatives and (len(batches[0]) != 1 or steps[0] not in alternatives):
        raise ValueError(INVALID)
    if strategy == "react":
        ready = alternatives or [s for s in pending if s != "product" or len(pending) == 1]
        if len(steps) != 1 or steps[0] not in ready:
            raise ValueError(INVALID)
    else:
        if Counter(steps[int(bool(alternatives)):]) != Counter(pending):
            raise ValueError(INVALID)
        if "product" in pending and batches[-1] != ["product"]:
            raise ValueError(INVALID)


class Harness:
    """Per-run state only. A decision may reorder reads, never relax their predicates."""

    def __init__(self, strategy, discovered, decide):
        if strategy not in STRATEGIES:
            raise ValueError(INVALID)
        self.strategy = strategy
        self.discovered = Counter(discovered)
        self.decide = decide
        self.observations = {}
        self.pending = []
        self.queue = []
        self.decisions = 0
        self.alternatives = []

    def event(self, host, phase, **detail):
        host._guard()
        host.emit("harness", {
            "strategy": self.strategy, "source":"fixture" if self.decide is None else "model",
            "phase":phase, "decision":self.decisions, "elapsed_ms":host.elapsed,
            "tool_calls":host.calls.total(), "observations":dict(self.observations), **detail,
        })

    def fixture(self):
        """Deterministic scheduling baseline, never used on provider failure."""
        if self.strategy == "react":
            return [[(self.alternatives or self.pending)[0]]]
        first = [s for s in self.pending if s != "product"]
        return ([["supplement"]] if self.alternatives else []) + (
            [first] if first else []) + ([["product"]] if "product" in self.pending else [])

    @timed("planning", "agent.plan")
    async def next_batch(self, host):
        host._guard()
        if not self.queue:
            self.decisions += 1
            if self.decisions > 4:
                raise ValueError(INVALID)
            if self.decide is None:
                batches = self.fixture()
            else:
                names = self.pending + self.alternatives
                request = {"strategy":self.strategy, "required":self.pending, "choose_one":self.alternatives,
                           "skills":{k:SKILLS[k].description for k in names},
                           "intent":host.plan.branch, "observations":self.observations,
                           "tool_slots":host.remaining_calls}
                messages = [{"role":"system","content":INSTRUCTIONS},
                            {"role":"user","content":json.dumps(request, ensure_ascii=False)}]
                # The parent owns cancellation while waiting for a planning reply.
                host._direct = asyncio.create_task(self.decide(messages, [_definition(names)]))
                message = await host._direct
                if host.halt:
                    raise asyncio.CancelledError
                host._guard()
                batches = _decode(message)
            _validate(batches, self.strategy, self.pending, self.alternatives)
            self.event(host, "replan" if self.alternatives else "plan", batches=batches)
            self.queue = list(batches)
        return self.queue.pop(0)

    async def initial(self, host):
        plan = host.plan
        self.pending = list(plan.initial)
        if plan.replacement or plan.branch == "direct":
            self.pending.append("product")
        if any(self.discovered[t] != 1 for s in self.pending for t in SKILLS[s].tools):
            raise ValueError("所需只读工具不可用")
        results = {}
        while self.alternatives or any(s != "product" for s in self.pending):
            batch = await self.next_batch(host)
            if self.alternatives:
                choice, = batch
                self.alternatives = []
                if choice == "supplement":
                    results["policy"] = await host.supplement()
                self.observations[choice] = "skipped" if choice == "abstain" else (
                    "gap" if results["policy"]["gaps"] else "ok")
            else:
                for name, result in zip(batch, await host._group(batch), strict=True):
                    self.pending.remove(name)
                    results[name] = result
                    self.observations[name] = "gap" if result["gaps"] else "ok"
                if "policy" in batch and results["policy"]["gaps"] and host.can_supplement():
                    host.replans += 1
                    self.queue.clear()
                    self.alternatives = ["supplement","abstain"]
            self.event(host, "observed", batch=batch)
        return [results[name] for name in plan.initial]

    async def before_product(self, host):
        if await self.next_batch(host) != ["product"]:
            raise ValueError(INVALID)
        self.pending.remove("product")

    def finish(self, host, result):
        if "effective_policy" in result["missing"] and (
                self.observations.get("policy") == "ok" or self.observations.get("supplement") == "ok"):
            self.observations["policy"] = "revoked"
        if "product" in self.pending:
            self.observations["product"] = "blocked"
        elif "product" in host.roles or host.plan.branch == "direct":
            self.observations["product"] = "ok" if result["recommend"] else "no_verified_match"
        self.event(host, "finished", gaps=result["missing"])


class ShoppingHarness:
    """The scheduler chooses a registered action, never an MCP name or arguments."""

    READS = {
        "search_first": "search_products", "search_second": "search_products",
        "read_first": "get_product", "read_second": "get_product",
        "compare": "compare_products",
    }

    def __init__(self, discovered, read):
        self.discovered = Counter(discovered)
        self.read = read
        self.sent = set()

    async def invoke(self, decision, args):
        step = decision.action
        name = self.READS.get(step)
        if (not name or self.discovered[name] != 1 or not decision.state.todo
                or decision.state.todo[0] != step or step in self.sent or len(self.sent) >= 5):
            raise ValueError("只读执行步骤不可用")
        self.sent.add(step)
        return await self.read(name, args, len(self.sent))
