"""The parent alone can use the run's authenticated transport and commit events."""
import asyncio
import os
from copy import deepcopy

from . import basket_review, context, memory_context, skills, tools
from .policy_delegation import PolicyPlanner
from .supervisor import BasketSupervisor, Supervisor
from .supervisor_plan import plan_for, ambiguous


async def handle(store, run, member, session, task, memory_enabled, budget, *, deadline, harness=None):
    rid = run["id"]

    def check_running():
        if store.run_status(rid, member) != "RUNNING":
            raise asyncio.CancelledError

    def emit(kind, data):
        check_running()
        store.emit(rid, kind, data)

    async def call(name, args):
        check_running()
        return await tools.call(session, name, args)

    if harness is None and basket_review.route(run["input"]):
        # This is a read-only side query, not an edit of a paused shopping goal.
        saved = store.task_context(run["session_id"], member)
        goal = store.plan_context(run["session_id"], member)
        version = goal["version"] if goal else 0
        local = run["provider"] == "local_shop"
        if local and basket_review.POLICY_REQUEST in basket_review.normalize(run["input"]):
            store.finish_task(rid, member, saved, "COMPLETED", "回复已完成", expected_version=version,
                              publications=[("assistant", {"text":"本机只读选购仅核验商品组合，请分开查询售后政策。"})])
            return True
        mode = os.getenv("SHOP_AGENT_STACK_BASKET_REVIEW", "single")
        events = []

        def progress(kind, data):
            # Publish the merge receipt in the same transaction as answer and sources.
            if kind == "supervisor" and data.get("phase") == "merged":
                events.append((kind, data))
            else:
                emit(kind, data)

        engine = BasketSupervisor(call, progress, mode=mode if mode in BasketSupervisor.MODES else "single",
                                  planner=None if local else PolicyPlanner.configured(), deadline=deadline)
        recent = tuple(p["id"] for p in task.get("recent_products", ())) if memory_enabled else ()
        report = await engine.run(run["input"], recent)
        check_running()
        if report["sources"]:
            events.append(("citations", {"sources":report["sources"]}))
        if report["products"]:
            events.append(("product_sources", {"products":report["products"],"selection":report["selection"]}))
        events.append(("assistant", {"message_id":f"{rid}:parent", "text":report["answer"]}))
        store.finish_task(rid, member, saved, "COMPLETED", "回复已完成", publications=events,
                          expected_version=version)
        return True

    if ambiguous(run["input"]):
        store.finish_task(rid,member,task,"COMPLETED","回复已完成",publications=[
            ("assistant", {"text":"请一次提供一个有效的本人订单编号。多件商品时请同时指定一个 SKU。"})])
        return True
    if ("申请售后" in run["input"] or "提交售后" in run["input"]) and not (
        skills.read_only_request(run["input"]) or any(key in run["input"] for key in
            ("怎么", "如何", "步骤", "规则", "流程", "政策", "资格", "条件"))):
        store.finish_task(rid, member, task, "COMPLETED", "回复已完成", publications=[
            ("assistant", {"text":"多角色协作仅支持查询。本轮没有创建预览或提交申请。"
                                   "如要申请，请关闭协作，另发订单编号和原因，在页面核对预览。" })])
        return True
    plan = plan_for(run["input"], task)
    if not plan:
        return False

    # An unrelated clarification must not silently pick a previous order,
    # even if the current order list has since shrunk to one row.
    if plan.replacement and not plan.order_id and task.get("replacement", {}).get("ask_order"):
        store.finish_task(rid, member, task, "COMPLETED", "回复已完成", publications=[
            ("assistant", {"text": "请先提供要核对的本人订单编号，再继续筛选替代品。"})])
        return True

    preferences = {}
    meta = {"state":"irrelevant", "applied_keys":[], "overridden_keys":[]}
    if plan.branch == "direct" or plan.replacement:
        preferences, meta = await asyncio.to_thread(memory_context.for_run, store, member,
                                                   task, plan.shopping_query, memory_enabled)
    engine = Supervisor(run["input"], call, emit, task=task, preferences=preferences,
                        budget=budget, live_readback=True, deadline=deadline, harness=harness,
                        planner=PolicyPlanner.configured() if plan.policy else None)
    result = await engine.run()
    check_running()
    if result["terminal"] != "COMPLETED":
        if result["terminal"] == "FAILED":
            raise TimeoutError()
        raise asyncio.CancelledError

    # Do not store paid amounts, computed caps, preferences or product stock.
    # Re-read the order even when a follow-up refers to the same cup.
    updated = deepcopy(task)
    if memory_enabled:
        updated.pop("replacement", None)
        if "unique_order" in result["missing"]:
            updated = context.empty()
        if result.get("verified_order"):
            updated = context.observe_order(updated, int(result["verified_order"][1:]))
        if plan.replacement and (result["verified_order"] or "unique_order" in result["missing"]):
            updated["replacement"] = {"ratio": plan.ratio, "ask_order": "unique_order" in result["missing"]}
            if plan.cap:
                updated["replacement"]["user_cap"] = plan.cap
        if plan.replacement or plan.branch == "direct":
            updated = context.observe_products(updated, result["products"])
    if not result["applied_preferences"] and meta["state"]=="applied":
        meta = {**meta, "state":"irrelevant", "applied_keys":[]}
    events = [("context", {"shopping_memory":meta})]
    if result["sources"]:
        events.append(("citations", {"sources":result["sources"]}))
    if result["products"]:
        events.append(("product_sources", {"products":result["products"]}))
    events.append(("assistant", {"message_id":f"{rid}:parent", "text":result["answer"]}))
    store.finish_task(rid, member, updated, "COMPLETED", "回复已完成", publications=events)
    return True
