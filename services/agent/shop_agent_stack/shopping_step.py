"""Verified multi-turn selection. Business evidence is scoped to one run."""

import asyncio
from dataclasses import replace
import os

from . import context, local_shop, product_recall, tools
from .catalog import with_snapshot
from .harness import ShoppingHarness
from .product_budget import assess
from .product_constraints import Constraint
from .task_plan import TaskEvent, TaskState, change, parse, next_step, INVALID

STALE = "商品资料发生变化，本轮不推荐。请重新核验。"
MISSING = "未能核实必需商品的当前规格与库存。可以放宽哪项条件？"


def progress(plan, status, message):
    return (
        "task_progress",
        dict(
            status=status,
            goal_version=plan.goal_version if plan else 0,
            step=plan.step if plan else 0,
            message=message,
        ),
    )


def _rules(plan):
    rules = [Constraint(-1, "total", "lte", plan.budget, True, "")]
    if plan.color:
        rules.append(Constraint(0, "color", "eq", plan.color, True, ""))
    return tuple(rules)


class Changed(Exception):
    pass


async def _select(title, catalogue):
    async def forbidden(*_):
        raise Changed

    menu, _ = catalogue
    # This interface accepts explicit, reviewed kinds. Do not generalize an
    # obsolete catalogue title into a similar but different product.
    if title not in menu:
        return False
    result = await product_recall.select(
        "".join(title.split()),
        [],
        local_shop.CUES,
        forbidden,
        selector="deterministic",
        catalogue=catalogue,
        lookup=forbidden,
    )
    return result.targets == (menu.index(title),)


def _checked(row):
    if not row or with_snapshot(row)["snapshot"] != row.get("snapshot"):
        raise Changed
    return row


async def _execute(start, harness):
    decision = next_step(start, TaskEvent("begin"))
    names = start.required + start.optional
    menu = product_recall.catalogue()
    rules = _rules(start)
    hits = {}
    details = {}
    assessment = None
    omitted = ""
    while decision.action in ShoppingHarness.READS or decision.action in (
        "assess",
        "reduce",
    ):
        action, s = decision.action, decision.state
        slot = int(action.endswith("second"))
        signal = "ok"
        facts = ()
        if action.startswith("search_"):
            title = names[slot]
            offers = []
            if await _select(title, menu):
                result = await harness.invoke(decision, {"query": title.split()[0]})
                offers = [row for row in result["products"] if row["name"] == title]
            if len(offers) != 1:
                signal = "missing"
            else:
                hits[slot] = _checked(offers[0])
        elif action == "compare":
            ids = [hits[i]["id"] for i in (0, 1)]
            if len(set(ids)) != 2:
                raise Changed
            out = await harness.invoke(decision, {"product_ids": ids})
            if out["products"] != [hits[0], hits[1]]:
                raise Changed
        elif action.startswith("read_"):
            out = await harness.invoke(decision, {"product_id": hits[slot]["id"]})
            row = _checked(out["product"])
            if row != hits[slot]:
                raise Changed
            details[slot] = row
            if slot == 0 and s.strategy == "dynamic":
                feasibility = assess([row], rules)[0]
                if feasibility in ("conflict", "unknown") or (
                    feasibility == "over_budget" and s.optional
                ):
                    signal = "infeasible"
        else:
            rows = [details[i] for i in sorted(details)]
            facts = tuple(row["snapshot"] for row in rows)
            chosen = rows[:1] if action == "reduce" else rows
            assessment = assess(chosen, rules)
            signal = assessment[0]
            if (
                action == "assess"
                and s.optional
                and (len(rows) < 2 or signal != "match")
            ):
                mandatory = assess(rows[:1], rules)
                if mandatory[0] != "match":
                    details = {0: details[0]}
                    assessment = mandatory
                    signal = mandatory[0]
                else:
                    signal = "shed"
                    omitted = (
                        "超出整单预算"
                        if assessment[0] == "over_budget"
                        else "可售规格或库存无法满足"
                    )
            if action == "reduce":
                details = {0: details[0]}
        decision = next_step(s, TaskEvent(action, signal, facts))
    product_recall.current_catalogue(menu)
    s = decision.state
    if assessment is None or (decision.action == "clarify" and omitted):
        text = "可选项已多次变化，请重新说明条件。" if omitted else MISSING
        return s, [], [local_shop.event("unknown", "availability", [])], text
    rows = [details[i] for i in sorted(details)]
    status, field, answer, selection, receipt = assessment
    publications = [local_shop.event(status, field, rows)]
    if receipt:
        publications.append(("budget_check", receipt))
    shown = []
    if status == "match" and decision.action == "publish":
        shown = rows
        publications.append(
            ("product_sources", dict(products=rows, selection=selection))
        )
        if omitted:
            answer = (
                f"舍弃可选的{s.optional[0]}，原因是{omitted}。只保留必需品。\n" + answer
            )
    return s, shown, publications, answer


async def handle(store, run, member, task, session, names):
    """Return False for the existing single-turn selector, including legacy demos."""
    from . import basket_review
    if basket_review.route(run["input"]):
        from .supervisor_runtime import handle as review
        return await review(store, run, member, session, task, True, None, deadline=None)
    if not product_recall.enabled():
        return False
    rid = run["id"]
    current = store.plan_context(run["session_id"], member)
    old = TaskState.load(current) if current else None
    try:
        command = parse(run["input"], active=bool(old and old.status != "cancelled"))
        if not command:
            return False
        if (
            os.getenv("SHOP_AGENT_STACK_PRODUCT_BASKET", "true") != "true"
            or os.getenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "true") != "true"
        ):
            raise ValueError(INVALID)
        plan = change(
            old, command, rid, os.getenv("SHOP_AGENT_STACK_TASK_STRATEGY", "fixed")
        )
    except ValueError as err:
        answer = str(err) if str(err).startswith("任务已暂停") else INVALID
        store.finish_task(
            rid,
            member,
            context.observe_products(task, []),
            "COMPLETED",
            "需要补充条件",
            expected_version=old.version if old else 0,
            publications=[
                progress(old, "clarify", answer),
                ("assistant", {"text": answer}),
            ],
        )
        return True

    def active():
        if store.run_status(rid, member) != "RUNNING":
            raise asyncio.CancelledError

    async def read(name, args, n):
        active()
        event = dict(name=name, tool_call_id=f"plan-{n}")
        store.emit(rid, "tool", dict(event, status="started"))
        try:
            value = await tools.call(session, name, args)
        except TimeoutError:
            raise
        except Exception as exc:
            active()
            store.emit(rid, "tool", dict(event, status="failed"))
            raise ValueError("未能重新核实商品，本轮未保存更改。") from exc
        active()
        store.emit(rid, "tool", dict(event, status="completed"))
        return value

    active()
    publications = []
    shown = []
    if plan.status in ("waiting", "cancelled"):
        status = "waiting" if plan.status == "waiting" else "cancelled"
        answer = (
            "任务已暂停，等待你继续或取消。" if status == "waiting" else "任务已取消。"
        )
    else:
        store.emit(rid, *progress(plan, "active", "正在重新核实价格与库存"))
        try:
            plan, shown, publications, answer = await _execute(
                plan, ShoppingHarness(names, read)
            )
        except Changed:
            plan = replace(plan, todo=("clarify",), facts=())
            answer = STALE
        status = "clarify" if plan.todo == ("clarify",) else "completed"
        if command.kind == "resume":
            answer = "已恢复任务，已重新核验。\n" + answer
            status = "resumed"
        plan = replace(plan, status="clarify" if plan.todo == ("clarify",) else "ready")
    if plan.todo:
        plan = replace(
            plan,
            completed=plan.completed + plan.todo,
            cursor=plan.cursor + len(plan.todo),
            todo=(),
        )
    active()
    publications.extend(
        [progress(plan, status, "本轮只读核验结束"), ("assistant", dict(text=answer))]
    )
    store.finish_task(
        rid,
        member,
        context.observe_products(task, shown),
        "COMPLETED",
        "只读任务已处理",
        publications=publications,
        plan=plan.dump(),
        expected_version=old.version if old else 0,
    )
    return True
