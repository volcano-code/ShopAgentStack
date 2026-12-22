"""Host authorization, current evidence, role isolation and commit boundaries."""
import asyncio
from copy import deepcopy

import pytest

from shop_agent_stack import context, runtime, supervisor, tools
from shop_agent_stack.catalog import with_snapshot
from test_runtime import setup_runtime
from test_supervisor_m42 import commerce

QUERY = "核验组合 G1×2 + G2×1，预算40.00元，核对售后申请条件"


def product(pid):
    return with_snapshot(dict(id=pid, name=f"样品{pid}", evidence_id=f"G{pid}",
                              skus=[dict(id=pid*10, price="10.00", available_stock=3),
                                    dict(id=pid*10+1, price="20.00", available_stock=8)]))


async def call(name, args):
    if name == "get_product":
        return {"product":product(args["product_id"])}
    return await commerce(name, args)


async def run(q=QUERY, read=call, mode="fixed", recent=(1, 2), **kwargs):
    events = []
    engine = supervisor.BasketSupervisor(read, lambda k,d:events.append((k,d)), mode=mode, **kwargs)
    result = await engine.run(q, recent)
    assert "样品" not in str(events) and "secret" not in str(events)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["single", "fixed", "on_demand"])
async def test_combined_host(mode):
    result = await run(mode=mode)
    assert result["decision"] == dict(basket="ok", picks=[10,20], total=3000, policy="verified")
    assert result["usage"]["calls"] == 6
    assert "30.00" in result["answer"] and "[P5V2C1]" in result["answer"]
    assert "[G1]" in result["answer"] and result["usage"]["model_tokens"] == 0
    assert result["usage"]["roles"] == ({} if mode == "single" else
            ({"candidate":"accepted", "budget":"accepted", "policy":"accepted"} if mode == "fixed"
             else {"candidate":"accepted", "budget":"accepted"}))


@pytest.mark.asyncio
async def test_joint_allocation_and_strict_integer_budget():
    result = await run("核验组合 G1×2 + G1×2，预算59.99元")
    assert result["decision"] == dict(basket="over", picks=[10,11], total=6000, policy="none")
    assert "0.01" in result["answer"] and "不推荐" in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["核验组合 G1×0", "核验组合 G1×1，预算0.001元",
                                    "核验组合 G1×1，提交申请", "核验组合 G3×1",
                                    "核验组合 G01×1", "核验组合 G1×100", "核验组合 G1×1，预算1e3元"])
async def test_ungrounded_or_bad_requests_never_dispatch(query):
    async def never(*args):
        pytest.fail("unexpected dispatch")
    result = await run(query, read=never)
    assert result["usage"]["calls"] == 0 and result["decision"]["basket"] == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["stale", "wrong_id", "price", "duplicated", "currency", "false_stock"])
async def test_revalidate_before_publishing(fault):
    count = 0
    async def changed(name, args):
        nonlocal count
        count += 1
        row = product(1)
        if fault == "stale" and count > 1:
            row["skus"][0]["price"] = "90.00"
        if fault == "wrong_id":
            row = product(2)
        if fault == "price":
            row["skus"][0]["price"] = "0.009"
        if fault == "duplicated":
            row["skus"].append(row["skus"][0])
        if fault == "currency":
            row["currency"] = "USD"
        if fault == "false_stock":
            row["skus"][0]["available_stock"] = True
        return {"product":with_snapshot(row)}
    r = await run("核验组合 G1×1", read=changed)
    assert r["decision"]["basket"] == "unavailable" and not r["products"]


@pytest.mark.asyncio
async def test_bad_role_cannot_decide_or_touch_host(monkeypatch):
    from shop_agent_stack import specialists
    observed = {}

    def corrupt(role, payload):
        observed[role] = deepcopy(payload)
        payload.clear()
        return {"picks":[999]} if role == "candidate" else {"status":"ok", "total":0}

    monkeypatch.setattr(specialists, "advise", corrupt)
    result = await run(QUERY.replace("40.00","29.99"))
    assert result["decision"]["basket"] == "over"
    assert set(observed) == {"candidate","budget","policy"}
    assert all(v == "rejected" for v in result["usage"]["roles"].values())
    assert "样品" not in str(observed) and "政策" not in str(observed)
    assert set(observed["budget"]) == {"lines","cap"} and "cap" not in observed["candidate"]


@pytest.mark.asyncio
async def test_cancellation_deadline_and_duplicate():
    engine = supervisor.BasketSupervisor(call, lambda *_: None, mode="single")
    await engine.run(QUERY,(1,2))
    with pytest.raises(ValueError):
        await engine.run(QUERY,(1,2))
    with pytest.raises(TimeoutError):
        await run(deadline=asyncio.get_running_loop().time()-1)
    entered = asyncio.Event()

    async def late(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return {"product":product(1)}

    task = asyncio.create_task(run("核验组合 G1×1", read=late))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_runtime_real_store_no_side_effect_on_task(tmp_path,monkeypatch):
    store, rid = setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    monkeypatch.setenv("SHOP_AGENT_STACK_BASKET_REVIEW","fixed")
    sid = store.run(rid,1)["session_id"]
    task = context.observe_products(context.empty(),[product(1),product(2)])
    assert store.claim_run(rid,1)
    store.finish_task(rid,1,task,"COMPLETED","ok")
    rid,_ = store.create_run(sid,1,"review",QUERY,"fixture",supervisor=True)
    async def fake(session,name,args):
        return await call(name,args)
    monkeypatch.setattr(tools,"call",fake)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True)
    assert store.run_status(rid,1) == "COMPLETED"
    assert store.task_context(sid,1) == task
    events = store.events(rid)
    assert [e["kind"] for e in events if e["kind"] in ("operation","assistant","citations","product_sources")] == [
        "citations","product_sources","assistant"]
    assert "30.00" in str(events) and "申请条件" in str(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["fixture", "local_shop"])
@pytest.mark.parametrize("pause", [False, True])
async def test_review_preserves_active_or_paused_goal_and_two_sku_prices(tmp_path, monkeypatch, provider, pause):
    from shop_agent_stack.task_plan import change, parse
    store, old = setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    monkeypatch.setattr(runtime.providers.local_shop, "enabled", lambda:True)
    sid = store.run(old,1)["session_id"]
    task = context.observe_products(context.empty(),[product(1)])
    task["selection_filter"] = {"source":"previous"}
    plan = change(None,parse("晴雨伞必需，营地灯可选，预算300元"),old,"fixed")
    assert store.claim_run(old,1)
    store.finish_task(old,1,task,"COMPLETED","ok",plan=plan.dump(),expected_version=0)
    if pause:
        prior,_ = store.create_run(sid,1,"pause","暂停任务","local_shop")
        assert store.claim_run(prior,1)
        plan = change(plan,parse("暂停任务"),prior,"fixed")
        store.finish_task(prior,1,task,"COMPLETED","ok",plan=plan.dump(),expected_version=1)
    before = store.plan_context(sid,1)
    supervise = provider == "fixture"
    rid,_ = store.create_run(sid,1,"review","核验组合 G1×2 + G1×2，预算60元",provider,supervisor=supervise)

    async def fake(session,name,args):
        assert name == "get_product"
        return await call(name,args)
    monkeypatch.setattr(tools,"call",fake)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=supervise)
    assert store.run_status(rid,1) == "COMPLETED"
    assert store.plan_context(sid,1) == before
    assert store.task_context(sid,1) == task
    card, = [e["data"] for e in store.events(rid) if e["kind"] == "product_sources"]
    assert card["selection"] == [{"evidence_id":"G1","sku_id":key,"quantity":2} for key in (10,11)]
    assert len(card["products"]) == 1


@pytest.mark.asyncio
async def test_stock_gap_is_revalidated():
    n = 0
    async def refill(name, args):
        nonlocal n
        n += 1
        row = product(1)
        if n == 1:
            for sku in row["skus"]:
                sku["available_stock"] = 0
        return {"product":with_snapshot(row)}
    result = await run("核验组合 G1×2",read=refill)
    assert n == 2 and result["decision"]["basket"] == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["duplicate", "version", "epoch", "withdrawn", "missing", "same"])
async def test_review_remote_planner_is_only_a_template_selector(kind):
    from shop_agent_stack.supervisor_policy import QUERIES
    from shop_agent_stack.policy_delegation import TOPICS

    class Planner:
        async def choose(self, topic, deadline, emit):
            assert topic == "after_sale_eligibility"
            return TOPICS[topic]

    searches = []
    async def read(name, args):
        data = await call(name,args)
        if name == "search_policies":
            searches.append(args["query"])
            if kind == "version":
                data["evidence"].append(dict(data["evidence"][0],version=3,citation_id="P5V3C1"))
            if kind == "duplicate":
                data["evidence"] *= 2
            if kind in ("epoch","missing"):
                if len(searches) == 1 or kind == "missing":
                    data["evidence"] = []
                data["retrieval"]["epoch"] = len(searches) if kind == "epoch" else 1
        if name == "get_policy_source" and kind == "withdrawn":
            data["policy"]["status"] = "WITHDRAWN"
        return data
    result = await run(read=read,planner=Planner())
    assert searches == list(QUERIES.values())[::-1][:len(searches)] and 1 <= len(searches) <= 2
    assert result["decision"]["basket"] == "ok"
    assert bool(result["sources"]) == (kind in ("same","duplicate"))
    assert result["usage"]["calls"] <= 8


@pytest.mark.asyncio
async def test_unavailable_planner_uses_only_host_queries():
    from shop_agent_stack.policy_delegation import PolicyPlanner
    bad = PolicyPlanner("",b"")
    result = await run(planner=bad)
    assert result["decision"]["policy"] == "verified" and result["usage"]["calls"] == 6


@pytest.mark.asyncio
async def test_rejects_a_numeric_separator_even_for_visible_id():
    result = await run("核验组合 G1 2×1，预算3 0元",recent=(12,))
    assert result["usage"]["calls"] == 0


@pytest.mark.asyncio
async def test_explain_scope_separately_from_saved_requirements():
    result = await run("核验组合 G1×2")
    assert "不沿用" in result["answer"]


@pytest.mark.asyncio
async def test_rollback_does_not_announce_a_completed_merge(tmp_path, monkeypatch):
    store, old = setup_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    sid = store.run(old, 1)["session_id"]
    assert store.claim_run(old, 1)
    saved = context.observe_products(context.empty(), [product(1)])
    store.finish_task(old, 1, saved, "COMPLETED", "ok")
    rid, _ = store.create_run(sid,1,"roll","核验组合 G1×1","fixture",supervisor=True)
    original = store._event

    def interrupt(db, run_id, kind, data):
        if kind == "assistant":
            raise TimeoutError()
        return original(db, run_id, kind, data)

    async def read(session, name, args):
        return await call(name,args)

    monkeypatch.setattr(store, "_event", interrupt)
    monkeypatch.setattr(tools, "call", read)
    await runtime.execute(store, store.run(rid,1), 1,"synthetic-grant",supervisor=True)
    assert store.run_status(rid, 1) == "FAILED"
    assert store.task_context(sid, 1) == saved
    assert not any(e["kind"] in ("assistant", "product_sources") or e["data"].get("phase") == "merged"
                   for e in store.events(rid))
