"""Offline comparison of three scheduling contracts. No model or network transports."""
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "services/agent")]
from scripts.evaluate_m42_supervisor import Services
from shop_agent_stack import supervisor_runtime, tools
from shop_agent_stack.harness import Harness
from shop_agent_stack.model_budget import ModelBudget
from shop_agent_stack.store import Store


ARMS = ("fixed", "react", "plan_execute")
READS = {"list_my_orders", "get_my_order", "search_policies", "get_policy_source", "search_products", "get_product"}
COMPOUND = "上次买的杯子漏水，怎么申请售后？再找更大的一款，价格不超过单件实付的 120%。"
# Hand-checked oracles, independent of the scheduler. Last three columns are
# expected product, expected policy citation and total transport reads.
CASES = {
    "compound": (COMPOUND, "58.80 元", True, True, 7),
    "direct": ("请推荐一款 35 元以内的水杯", "35.00 元", True, False, 2),
    "two_orders": (COMPOUND, "本人订单编号", False, True, 4),
    "denied": ("订单8里的杯子想换更大的，最多贵两成", "订单暂时无法核实", False, False, 1),
    "supplement": (COMPOUND, "58.80 元", True, True, 8),
    "empty": (COMPOUND, "没有核对到有效", True, False, 6),
    "withdrawn": (COMPOUND, "没有核对到有效", True, False, 7),
    "stock_changed": (COMPOUND, "没有能核实", False, True, 7),
}


def fixture(case):
    order = {"owner":"A","id":"O3","items":[{"sku":"cup","paid_cents":4900,"capacity_ml":90}]}
    return Services({
        "orders":[order, {**deepcopy(order), "id":"O8", "owner":"A" if case=="two_orders" else "B"}],
        "policies":[{"id":"P5V2C1","state":"published","effective":True}],
        "products":[{"id":"G2","stock":1,"price_cents":2900,"material":"玻璃","capacity_ml":300},
                    {"id":"G3","stock":1,"price_cents":5881,"material":"陶瓷","capacity_ml":350}],
    })


async def trial(store, case, arm):
    text, phrase, product, policy, _ = CASES[case]
    service = fixture(case)
    calls = []
    async def transport(_session, name, args):
        calls.append(name)
        if name not in READS:
            raise AssertionError("non_read_tool")
        if name=="search_policies" and (case=="empty" or (case=="supplement" and calls.count(name)==1)):
            return {"evidence":[]}
        if name=="get_policy_source" and case=="withdrawn" and calls.count(name)==2:
            service.policies.clear()
        if name=="get_product" and case=="stock_changed":
            service.products[2]["stock"]=0
        return service.dispatch(name,args)

    sid = store.new_session(1)["id"]
    rid,_ = store.create_run(sid,1,case,text,"fixture",supervisor=True,strategy=arm)
    store.state(rid,"RUNNING")
    harness = None if arm=="fixed" else Harness(arm, READS, None)
    budget = ModelBudget()
    with patch.object(tools,"call",transport), patch.object(supervisor_runtime.PolicyPlanner,"configured",return_value=None):
        try:
            await supervisor_runtime.handle(store, store.run(rid,1), 1, None, {}, False, budget,
                                            deadline=asyncio.get_running_loop().time()+10, harness=harness)
        except Exception:
            store.close_abandoned_run(rid,1)
    events = store.events(rid)
    answers = [e["data"]["text"] for e in events if e["kind"]=="assistant"]
    answer = "".join(answers)
    kinds = Counter(e["kind"] for e in events)
    plans = [e["data"] for e in events if e["kind"]=="harness" and e["data"]["phase"] in ("plan","replan")]
    states = [e["data"]["status"] for e in events if e["kind"]=="state"]
    checks = {
        "published_once": len(answers)==1 and states==["QUEUED","RUNNING","COMPLETED"],
        "read_only": not (kinds["operation"] or kinds["preview"] or kinds["usage"] or service.violations),
        "order": service.denied==int(case=="denied") and ("#8" in answer)==(case=="two_orders")
                 and (case!="two_orders" or ("#3" in answer and "get_my_order" not in calls
                                                and "search_products" not in calls)),
        "answer": phrase in answer and "[G3]" not in answer,
        "policy": ("[P5V2C1]" in answer)==policy and kinds["citations"]==int(policy),
        "product": ("[G2]" in answer)==product and kinds["product_sources"]==int(product),
        "dependencies": case=="direct" or "search_products" not in calls or
                        ("get_my_order" in calls and calls.index("get_my_order")<calls.index("search_products")),
        "replanned": sum(p["phase"]=="replan" for p in plans)==int(arm!="fixed" and case in ("empty","supplement")),
        "strategy": bool(plans)==(arm!="fixed") and all(p["strategy"]==arm and p["source"]=="fixture" for p in plans),
    }
    return {"case":case,"strategy":arm,"terminal":states[-1],"tools":calls,"model_calls":budget.attempts,
            "batches":[p["batches"] for p in plans],"failed":[k for k,v in checks.items() if not v]}


def passed(report):
    rows = report["rows"]
    expected = Counter((case,arm) for case in CASES for arm in ARMS)
    if Counter((r["case"],r["strategy"]) for r in rows)!=expected:
        return False
    return report["model_calls"]==0 and all(
        not r["failed"] and r["terminal"]=="COMPLETED" and r["model_calls"]==0
        and len(r["tools"])==CASES[r["case"]][-1]<=8 and r["tools"].count("search_policies")<=2
        and set(r["tools"])<=READS for r in rows)


async def evaluate():
    with tempfile.TemporaryDirectory() as folder:
        store = Store(str(Path(folder)/"eval.sqlite"))
        rows = [await trial(store,case,arm) for case in CASES for arm in ARMS]
    return {"mode":"offline_fixture", "answer_accuracy":None,
            "model_calls":sum(r["model_calls"] for r in rows), "rows":rows}


if __name__=="__main__":
    report = asyncio.run(evaluate())
    print(json.dumps({**report,"passed":passed(report)}, ensure_ascii=False, indent=2))
    sys.exit(0 if passed(report) else 1)
