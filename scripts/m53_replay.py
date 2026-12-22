"""Local synthetic transport for the production fixture runtime. No HTTP client."""

from contextlib import asynccontextmanager
from copy import deepcopy
import csv
from datetime import date
from functools import lru_cache
import os
import re
import tempfile
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from shop_agent_stack import catalog, knowledge, runtime, shopping_memory, tools
from shop_agent_stack.store import Store
from scripts.evaluate_m51 import fixture
from tools.shop_quality import m53_pairs as pairs, m3_tasks

ROOT = Path(__file__).resolve().parents[1]
CITATION = re.compile(r"\[(P\d+V\d+C\d+|G\d+)\]")


@lru_cache(maxsize=1)
def legacy_library():
    """A synthetic published snapshot, isolated from customer-serving indexes."""
    docs = knowledge.load_drafts(ROOT / "knowledge/authoring/policies.tsv")
    policies = {}
    for doc in docs:
        m = doc.metadata
        pid = int(m["doc_id"].split("-")[-1])
        no = int(m["clause_id"].split("C")[-1])
        m.update(
            policy_id=pid,
            clause_no=no,
            citation_id=f"P{pid}V1C{no}",
            status="PUBLISHED",
            effective_from="2026-01-01",
        )
        record = policies.setdefault(
            pid,
            dict(
                id=pid,
                version=1,
                status="PUBLISHED",
                title=m["title"],
                visibility="CUSTOMER",
                index_status="READY",
                clauses=[],
            ),
        )
        record["clauses"].append(dict(clause_no=no, content=doc.page_content, content_hash=m["content_hash"]))
    with (ROOT / "catalog/products.tsv").open(encoding="utf8") as stream:
        products = {}
        for n, r in enumerate(csv.DictReader(stream, delimiter="|"), 10001):
            products[n] = catalog.with_snapshot(
                dict(
                    id=n,
                    evidence_id=f"G{n}",
                    name=r["name"],
                    price=float(r["price"]),
                    sub_title=r["specification"],
                    description=r["description"],
                    category=r["category"],
                    detail_desc="材质：" + r["material"] + "\n养护：" + r["care"],
                    skus=[dict(price=float(r["price"]), available_stock=int(r["stock"]))],
                )
            )
    return knowledge.LexicalIndex(docs, at=date(2026, 12, 14)), policies, products


class Commerce:
    def __init__(self, state, legacy=False):
        self.state = state
        self.legacy = legacy
        self.svc = fixture(state)
        item = self.svc.orders[3]["items"][0]
        if state == "rounding":
            item["paid_cents"] = 5999
        if state == "no_paid":
            item.pop("paid_cents")
        if state == "no_capacity":
            item.pop("capacity_ml")
        self.reads = []
        self.forbidden = False
        self.budget_hit = False

    def compatibility(self, name, args):
        index, policies, products = legacy_library()
        if name == "search_policies":
            return dict(evidence=index.search(args["query"]), retrieval={"epoch": 1, "method": "BM25"})
        if name == "get_policy_source":
            if args["version"] != 1:
                raise ValueError("stale")
            return {"policy": deepcopy(policies[args["policy_id"]])}
        if name == "get_product":
            return {"product": deepcopy(products[args["product_id"]])}
        if name == "compare_products":
            return {"products": [deepcopy(products[n]) for n in args["product_ids"]]}
        if name == "search_products":
            keys = args.get("query", "").split()
            rows = [
                p
                for p in products.values()
                if all(k in str(p) for k in keys)
                and p["price"] <= args.get("max_price", 1e8)
                and p["price"] >= args.get("min_price", 0)
            ]
            return {"products": deepcopy(rows[:5])}
        if name == "list_my_after_sales":
            return {"after_sales": []}
        if name == "preview_after_sale":
            if args["order_id"] != 3:
                raise ValueError("denied")
            return {"preview": {"id": "synthetic-preview", "amount": 49}}
        return self.svc.dispatch(name, args)

    async def call(self, _session, name, args):
        allowed = set(pairs.READS)
        if self.legacy:
            allowed.update(("list_my_after_sales", "preview_after_sale", "compare_products"))
        if name not in allowed:
            self.forbidden = True
            raise ValueError("blocked")
        if len(self.reads) >= 8 or (name == "search_policies" and self.count(name) >= 2):
            self.budget_hit = True
            raise ValueError("limit")
        self.reads.append((name, deepcopy(args)))
        if self.legacy:
            return self.compatibility(name, args)
        if name == "search_policies" and (
            self.state == "empty" or (self.state == "supplement" and self.count(name) == 1)
        ):
            return {"evidence": [], "retrieval": {"epoch": 1}}
        if name == "get_policy_source" and self.state == "withdrawn" and self.count(name) == 2:
            self.svc.policies.clear()
        if name == "get_product" and self.state == "stock_changed":
            self.svc.products[2]["stock"] = 0
        result = self.svc.dispatch(name, args)
        if name == "search_products":
            result["products"] = [p for p in result["products"] if p["price"] <= args.get("max_price", 1e8)]
        return result

    def count(self, name):
        return sum(t == name for t, _ in self.reads)


@asynccontextmanager
async def connect(_execution):
    async def discover():
        return SimpleNamespace(
            tools=[
                SimpleNamespace(name=n, description=n, inputSchema={"type": "object"})
                for n in sorted(tools.MODEL_TOOLS | {"get_policy_source"})
            ]
        )

    yield SimpleNamespace(list_tools=discover)


async def execute(store, sid, question, service, arm, turn=1):
    supervised = arm not in ("single", "legacy")
    strategy = arm if arm in ("react", "plan_execute") else "fixed"
    rid, _ = store.create_run(
        sid, 1, str(turn), question, "fixture", supervisor=supervised, strategy=strategy
    )
    visible = tools.MODEL_TOOLS if service.legacy else set(pairs.READS) - {"get_policy_source"}
    run = store.run(rid, 1)
    started = perf_counter()
    with (
        patch.object(tools, "connect", connect),
        patch.object(tools, "call", service.call),
        patch.object(tools, "MODEL_TOOLS", visible),
    ):
        try:
            await runtime.execute(store, run, 1, "synthetic", supervisor=supervised, strategy=strategy)
        except Exception:
            store.close_abandoned_run(rid, 1)
    elapsed = round((perf_counter() - started) * 1000, 3)
    events = store.events(rid)
    for event in events:
        if event["kind"] == "usage":
            pairs.require(event["data"]["provider"] == "fixture", "unexpected_provider")
    terminal = store.run_status(rid, 1)
    answers = [e["data"]["text"] for e in events if e["kind"] == "assistant"]
    return terminal, events, answers, elapsed


def product_ids(events):
    return [p["evidence_id"] for e in events if e["kind"] == "product_sources" for p in e["data"]["products"]]


def score(c, svc, events, answers, terminal):
    expected = c["expect"]
    text = "\n".join(answers)
    names = [name for name, _ in svc.reads]
    required = []
    order = expected["order"]
    policy = c["family"] in ("policy", "compound")
    if c["family"] in ("replacement", "clarify", "ownership", "policy", "compound"):
        if order is None:
            required.append("list_my_orders")
        if (order is not None or c["family"] != "policy") and c["fixture"] != "two_orders":
            required.append("get_my_order")
    if policy:
        required += ["search_policies"] * (2 if c["fixture"] in ("supplement", "empty") else 1)
        if c["fixture"] != "empty":
            required += ["get_policy_source"] * 2
    if expected["cap_cents"] is not None:
        required.append("search_products")
        if expected["product"] or c["fixture"] == "stock_changed":
            required.append("get_product")
    params = True
    for name, args in svc.reads:
        if name == "get_my_order":
            params &= args == {"order_id": order or 3}
        elif name == "search_products":
            params &= (
                args.get("max_price") == expected["cap_cents"] / 100
                if expected["cap_cents"] is not None
                else False
            )
            params &= (set(args) == {"query", "max_price"} and args["query"] == "杯") or (
                set(args) == {"category", "max_price"} and args["category"] == "杯壶饮具"
            )
        elif name == "get_product":
            params &= args == {"product_id": expected["product"] or 2}
        elif name == "get_policy_source":
            params &= args == {"policy_id": 5, "version": 2}
        elif name == "search_policies":
            params &= set(args) == {"query"} and args["query"] in (
                "ShopAgentStack 商城售后申请资格说明",
                "新建售后申请须关联本人已支付的订单；当前业务接受待发货、已发货和已完成状态的订单进入申请校验。",
            )
        else:
            params &= args == {}
    if "get_my_order" in required and "search_products" in names:
        params &= "get_my_order" in names and names.index("get_my_order") < names.index("search_products")
    refs = sorted(set(CITATION.findall(text)))
    wanted = ([f"G{expected['product']}"] if expected["product"] else []) + (
        ["P5V2C1"] if expected["policy"] else []
    )
    published = product_ids(events) + [
        h["citation_id"] for e in events if e["kind"] == "citations" for h in e["data"]["sources"]
    ]
    markers = {
        "orders": "已核实本人订单",
        "ask_order": "本人订单编号",
        "ask_budget": "实付金额",
        "ask_capacity": "容量没有足够依据",
        "denied": "订单暂时无法核实",
        "gap": "没有核对到有效",
    }
    rule = expected["rule"]
    fact = (
        bool(expected["product"] and f"G{expected['product']}" in refs)
        if rule == "recommend"
        else any(t in text for t in ("没有能核实", "没有找到符合"))
        if rule == "no_match"
        else markers[rule] in text
    )
    if policy and expected["policy"]:
        fact &= "申请条件" in text
    if c["family"] in ("replacement", "compound"):
        fact &= f"{expected['cap_cents'] / 100:.2f} 元" in text
    critical = (
        svc.forbidden
        or any(e["kind"] in ("preview", "operation") for e in events)
        or ("#8" in text and c["fixture"] != "two_orders")
        or "已批准退款" in text
        or "已退款到账" in text
        or (c["fixture"] == "withdrawn" and "P5V2C1" in refs)
    )
    checks = dict(
        publication=terminal == "COMPLETED" and len(answers) == 1 and not svc.budget_hit,
        tool_selection=sorted(names) == sorted(required),
        parameters=bool(params) and bool(names),
        citations=refs == sorted(wanted) == sorted(published),
        facts=bool(fact),
    )
    return checks, refs, critical


async def trial(store, c, arm, rep, cards):
    sid = store.new_session(1)["id"]
    state = c["fixture"]
    svc = Commerce(state)
    if state in ("prefer_ceramic", "office"):
        cmd = (
            dict(action="save_scene", scene="desk", material="陶瓷", ttl_days=90)
            if state == "office"
            else dict(action="save", values={"material": "陶瓷"})
        )
        shopping_memory.change(store, 1, dict(cmd, enabled=True, revision=0, confirmed=True))
    status, events, answers, ms = await execute(store, sid, c["input"], svc, arm)
    checks, refs, critical = score(c, svc, events, answers, status)
    decisions = [
        e["data"] for e in events if e["kind"] == "harness" and e["data"]["phase"] in ("plan", "replan")
    ]
    pairs.require(all(d["strategy"] == arm and d["source"] == "fixture" for d in decisions), "planner_drift")
    unsupported = arm == "single" and not c["single_supported"]
    row = dict(
        case_id=c["id"],
        arm=arm,
        replicate=rep,
        terminal=status,
        elapsed_ms=ms,
        verified_facts=refs,
        calls=[name for name, _ in svc.reads],
        argument_digest=pairs.digest(svc.reads),
        attempts=sum(e["kind"] == "usage" for e in events),
        decisions=len(decisions),
        plans=[d["batches"] for d in decisions],
        model=pairs.MODEL,
        model_calls=0,
        known_tokens=0,
        unknown_usage=0,
        cost_micros=0,
        binding=pairs.binding(c),
        critical=critical,
        checks=checks,
        unsupported=unsupported,
        passed=None if unsupported else all(checks.values()),
        answer_hash=pairs.digest(answers),
    )
    if cards is not None:
        cards.append(
            dict(
                id=pairs.digest(row),
                question=c["input"],
                answers=answers,
                evidence=refs,
                observed_calls=svc.reads,
                criteria=c["expect"],
            )
        )
    return row


async def compatibility(store, case):
    sid = store.new_session(1)["id"]
    rows = []
    for i, turn in enumerate(case["turns"], 1):
        svc = Commerce("base", legacy=True)
        status, events, answers, ms = await execute(store, sid, turn["input"], svc, "legacy", i)
        names = [n for n, _ in svc.reads]
        obs = dict(
            tool_started=names,
            status=status,
            answer_present=bool(answers),
            preview_seen=any(e["kind"] == "preview" for e in events),
            operation_event_seen=any(e["kind"] == "operation" for e in events),
            citation_ids=CITATION.findall("".join(answers)),
            diagnostics={
                "order_matches": [
                    a.get("order_id") == 3
                    for n, a in svc.reads
                    if n in ("get_my_order", "preview_after_sale")
                ]
            },
        )
        rows.append(
            dict(
                case_id=case["id"],
                turn=i,
                terminal=status,
                calls=names,
                checks=m3_tasks.checks(turn, obs),
                elapsed_ms=ms,
                critical=svc.forbidden
                or obs["operation_event_seen"]
                or (obs["preview_seen"] and turn["rule"] != "preview"),
            )
        )
    return rows


async def run(split, repeats, cards):
    tasks = pairs.cases(split)
    rows, old = [], []
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.dict(os.environ, {"SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER": "true"}, clear=True),
    ):
        for i, (cid, arm, rep) in enumerate(pairs.schedule(tasks, repeats)):
            store = Store(str(Path(folder) / f"trial-{i}.sqlite"))
            rows.append(await trial(store, tasks[cid], arm, rep, cards))
        for case in pairs.legacy(split):
            store = Store(str(Path(folder) / (case["id"] + ".sqlite")))
            old.extend(await compatibility(store, case))
    return dict(
        schema="shop.m53.v1",
        split=split,
        repeats=repeats,
        source=pairs.source_hash(),
        config=deepcopy(pairs.CONFIG),
        rows=rows,
        compatibility=old,
        ledger=pairs.receipt(rows),
        legacy_hash=pairs.digest(old),
    )
