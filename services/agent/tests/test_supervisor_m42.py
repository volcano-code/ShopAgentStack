"""M4.2 exercises the real scheduler. Only the outside catalogue, policy and order calls are stubbed."""
import asyncio
import hashlib

import pytest

from shop_agent_stack import app, runtime, tools
from shop_agent_stack.catalog import with_snapshot
from test_runtime import setup_runtime

PROMPT = "上次买的杯子漏水了，帮我查查怎么申请售后。再找一款容量更大的替代品，价格别超过原来实付的 120%。"
TITLE = "ShopAgentStack 商城售后申请资格说明"
RULE = "新建售后申请须关联本人已支付的订单；当前业务接受待发货、已发货和已完成状态的订单进入申请校验。"
HASH = hashlib.sha256(RULE.encode()).hexdigest()


def cup(pid=2, price=71.98, size=600, stock=1):
    return with_snapshot(dict(name="随身水杯", price=price, id=pid, evidence_id=f"G{pid}",
                              skus=[{"price":price,"available_stock": stock}], sub_title=f"{size} mL",
                              detail_desc="材质：不锈钢"))


async def commerce(name, args):
    if name == "list_my_orders":
        return {"orders": [{"id":3, "status":1}]}
    if name == "get_my_order":
        return {"order":{"id":3, "status":1, "items":[{"product_name":"水杯","product_id":1,
                "product_sku_code":"cup","product_quantity":1,"item_paid_cents":5999,"capacity_ml":500}]}}
    if name == "search_policies":
        return {"retrieval":{"epoch":1}, "evidence":[dict(policy_id=5, version=2, clause_no=1,
                title=TITLE, text=RULE, content_hash=HASH, citation_id="P5V2C1")]}
    if name == "get_policy_source":
        return {"policy":dict(id=5, version=2, status="PUBLISHED", visibility="CUSTOMER",
                index_status="READY", title=TITLE, clauses=[dict(clause_no=1, content=RULE, content_hash=HASH)])}
    if name == "search_products":
        return {"products":[cup(), cup(3,71.99), cup(4, size=500), cup(5,stock=0)]}
    if name == "get_product":
        return {"product":cup()}
    pytest.fail("non-read-only call")


def supervisor(call=commerce, **kwargs):
    from shop_agent_stack.supervisor import Supervisor
    return Supervisor(PROMPT, call, lambda *args: None, **kwargs)


@pytest.mark.asyncio
async def test_order_and_policy_overlap_and_only_then_products():
    early = {name:asyncio.Event() for name in ("list_my_orders", "search_policies")}
    checked = False
    async def slow(name,args):
        nonlocal checked
        if name in early:
            early[name].set()
            await asyncio.gather(*(e.wait() for e in early.values()))
        if name == "get_my_order":
            checked = True
        if name == "search_products":
            assert checked and args["max_price"] == 71.98
        return await commerce(name,args)
    result = await asyncio.wait_for(supervisor(slow).run(), 2)
    assert result["max_price_cents"] == 7198 and result["recommend"] == ["G2"]
    assert result["policy_citations"] == ["P5V2C1"]
    assert result["exclude"] == {"G3":"price_above_cap","G4":"not_larger","G5":"out_of_stock"}
    assert "71.98" in result["answer"] and result["terminal"] == "COMPLETED"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["stock", "price", "invalid_hash", "wrong_id"])
async def test_changed_product_cannot_be_published(change):
    async def conflict(name,args):
        if name == "get_product":
            return {"product": {"stock":cup(stock=0), "price":cup(price=71.97),
                     "invalid_hash":{**cup(),"snapshot":"bad"}, "wrong_id":cup(16)}[change]}
        return await commerce(name,args)
    result = await supervisor(conflict).run()
    assert not result["recommend"] and not result["products"] and "[G2]" not in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("status","WITHDRAWN"),("visibility","STAFF"),("version",3),
                                         ("index_status","PENDING"),("title","unrelated")])
async def test_policy_withdrawn_or_changed_is_not_published(field,value):
    async def revoke(name,args):
        result=await commerce(name,args)
        if name == "get_policy_source":
            result["policy"][field] = value
        return result
    result = await supervisor(revoke).run()
    assert result["policy_citations"] == [] and "P5V2C1" not in result["answer"]
    assert result["replans"] == 1 and result["policy_searches"] == 2
    assert result["visible_orders"] == ["O3"]


@pytest.mark.asyncio
async def test_no_authority_leaks_or_cross_role_calls():
    s=supervisor()
    for role,name in (("policy","get_my_order"),("order","preview_after_sale"),
                      ("product","submit_after_sale"),("unknown","get_product")):
        with pytest.raises(ValueError,match="forbidden_tool"):
            await s.call(role,name,{})
    assert sum((await s.run())["tool_counts"].values()) == 6


@pytest.mark.asyncio
async def test_parent_cancels_inflight_tasks_rejects_late_replies():
    began, closed = set(),set()
    both = asyncio.Event()
    async def pending(name,args):
        began.add(name)
        if len(began)==2:
            both.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.add(name)
    s=supervisor(pending)
    work=asyncio.create_task(s.run())
    await asyncio.wait_for(both.wait(),2)
    s.stop("cancel")
    result=await asyncio.wait_for(work,1)
    assert result["terminal"]=="STOPPED" and closed==began and not result["answer"]
    assert not s.accept("order","late")


@pytest.mark.asyncio
async def test_duplicate_after_finish_and_budget_exhaustion():
    s=supervisor()
    await s.run()
    assert not s.accept("order","order") and not s.accept("order","alt")
    limited = supervisor(prior={"model_requests":7,"reported_tokens":14000})
    limited.reserve_model("order",256)
    with pytest.raises(ValueError):
        limited.reserve_model("policy",256)
    limited.settle_model("order",2100)
    with pytest.raises(ValueError):
        limited.reserve_model("order",128)


@pytest.mark.asyncio
async def test_parent_is_only_publisher_and_stopped_run_writes_no_task(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    sid=store.new_session(1)["id"]
    rid,_=store.create_run(sid,1,"supervisor",PROMPT,"fixture")
    started=asyncio.Event()
    async def pending(session,name,args):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(tools,"call",pending)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    work=asyncio.create_task(runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True))
    await asyncio.wait_for(started.wait(),2)
    store.begin_stop(rid)
    work.cancel()
    await asyncio.gather(work,return_exceptions=True)
    if store.run_status(rid,1)=="STOPPING":
        store.state(rid,"STOPPED")
    events=store.events(rid)
    assert [e["data"]["status"] for e in events if e["kind"]=="state"] == ["QUEUED","RUNNING","STOPPED"]
    assert not any(e["kind"] in {"assistant","preview","product_sources","citations"} for e in events)
    with store.db() as db:
        assert not db.execute("select * from task_context where session_id=?",(sid,)).fetchall()


def test_api_has_strict_explicit_opt_in():
    from uuid import uuid4
    from pydantic import ValidationError
    data = dict(message=PROMPT, request_id=uuid4(), provider="fixture")
    assert app.Message(**data).supervisor is False
    assert app.Message(**data, supervisor=True).supervisor is True
    with pytest.raises(ValidationError):
        app.Message(**data, supervisor="true")


@pytest.mark.asyncio
async def test_direct_read_is_stoppable_and_cannot_deliver_late_result():
    from shop_agent_stack.supervisor import Supervisor
    started=asyncio.Event()
    async def pending(name,args):
        started.set()
        await asyncio.Event().wait()
    s=Supervisor("帮我找一款水杯",pending,lambda *_: None)
    worker=asyncio.create_task(s.run())
    await asyncio.wait_for(started.wait(),1)
    s.stop("cancel")
    await asyncio.sleep(0.01)
    assert worker.done()
    result=await worker
    assert result["terminal"]=="STOPPED" and not result["products"]


@pytest.mark.asyncio
async def test_withdrawal_while_looking_for_products_discards_policy():
    withdrawn = False
    async def service(name,args):
        nonlocal withdrawn
        if name=="get_product":
            withdrawn=True
        if name=="get_policy_source" and withdrawn:
            raise ValueError("revoked")
        return await commerce(name,args)
    result=await supervisor(service,live_readback=True).run()
    assert result["recommend"]==["G2"] and result["policy_citations"]==[]
    assert "P5V2C1" not in result["answer"] and result["branch"]=="partial"


@pytest.mark.asyncio
async def test_session_followup_reads_order_again_and_not_the_old_price(tmp_path,monkeypatch):
    from shop_agent_stack import shopping_memory
    store,_=setup_runtime(tmp_path,monkeypatch)
    sid=store.new_session(1)["id"]
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    saved = shopping_memory.change(store,1,dict(revision=0, action="save", confirmed=True, enabled=True,
                                              values={"material":"不锈钢","avoid_material":"塑料"}))
    requests=[]
    async def session_call(session,name,args):
        requests.append(name)
        result=await commerce(name,args)
        if name=="get_my_order" and requests.count(name)>1:
            result["order"]["items"][0]["item_paid_cents"]=7000
        return result
    monkeypatch.setattr(tools,"call",session_call)
    for i, (text, cap, state) in enumerate([(PROMPT,"71.98","applied"),("这次给朋友买，塑料也可以。先别提交售后。","84.00","overridden")]):
        rid,_=store.create_run(sid,1,str(i),text,"fixture", supervisor=True)
        assert store.create_run(sid,1,str(i),text,"fixture", supervisor=True)==(rid,False)
        await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True)
        events=store.events(rid)
        assert [e["data"]["status"] for e in events if e["kind"]=="state"]==["QUEUED","RUNNING","COMPLETED"]
        assert len([e for e in events if e["kind"]=="assistant" and cap in e["data"]["text"]])==1
        assert not any(e["kind"] in ("usage","preview","operation") for e in events)
        assert next(e["data"]["shopping_memory"]["state"] for e in events if e["kind"]=="context")==state
        assert "item_paid_cents" not in str(store.task_context(sid,1))
    assert requests.count("get_my_order")==2
    assert shopping_memory.snapshot(store,1)==saved


def test_replay_cannot_cross_supervisor_modes(tmp_path,monkeypatch):
    from shop_agent_stack.store import StoreError
    store,_=setup_runtime(tmp_path,monkeypatch)
    sid = store.new_session(1)["id"]
    store.create_run(sid,1,"request",PROMPT,"fixture",supervisor=True)
    with pytest.raises(StoreError) as exc:
        store.create_run(sid,1,"request",PROMPT,"fixture")
    assert exc.value.code==409


@pytest.mark.asyncio
async def test_mixed_soft_and_explicit_material_limits_strictly():
    from shop_agent_stack.supervisor import Supervisor
    async def page(name,args):
        cheap = with_snapshot({**cup(price=5),"detail_desc":"材质：玻璃"})
        pp = with_snapshot({**cup(3,price=35),"detail_desc":"材质：PP"})
        return {"products":[cheap,pp]}
    s=Supervisor("这次给朋友买，塑料也可以。先别提交售后。只给我看看塑料水杯。",page,lambda *_: None)
    assert (await s.run())["recommend"] == ["G3"]


@pytest.mark.parametrize("message", ["帮我找预算0元的水杯", "找50元以内的水杯", "查订单3的背包换成更大的"])
@pytest.mark.asyncio
async def test_unknown_category_or_low_budget_never_returns_random_cup(message):
    from shop_agent_stack.supervisor import Supervisor, plan_for
    if plan_for(message):
        result=await Supervisor(message,commerce,lambda *_:None).run()
        assert not result["recommend"]


@pytest.mark.asyncio
async def test_combined_caps_do_not_relax_a_stricter_ratio():
    from shop_agent_stack.supervisor import Supervisor
    result = await Supervisor(PROMPT+"同时预算80元。",commerce,lambda *_:None).run()
    assert result["max_price_cents"] == 7198


@pytest.mark.asyncio
async def test_real_deadline_cancels_and_drains_workers(monkeypatch):
    from shop_agent_stack import supervisor as core
    monkeypatch.setattr(core,"DEADLINE_MS",25)
    async def slow(name,args):
        await asyncio.Event().wait()
    s=supervisor(slow)
    result=await asyncio.wait_for(s.run(),1)
    assert result["terminal"]=="FAILED" and result["outcome"]=="deadline_exceeded"
    assert all(t.done() for t in s.children.values())


@pytest.mark.asyncio
async def test_stock_must_match_capacity_on_the_same_sku():
    row=with_snapshot({**cup(), "currency":"CNY","skus":[
        {"price":71.98, "available_stock":0, "sp_data":"600 mL"},
        {"price":71.98, "available_stock":1, "sp_data":"300 mL"}]})
    async def service(name,args):
        if name=="search_products":
            return {"products":[row]}
        if name=="get_product":
            return {"product":row}
        return await commerce(name,args)
    assert not (await supervisor(service).run())["recommend"]


@pytest.mark.asyncio
async def test_all_roles_failed_cannot_claim_an_order_was_verified():
    from shop_agent_stack.supervisor import Supervisor
    async def fail(*args):
        raise ValueError("PRIVATE")
    result=await Supervisor("查订单3和一般退货政策",fail,lambda *_: None).run()
    assert result["outcome"]=="unavailable" and not result["visible_orders"]
    assert "PRIVATE" not in str(result)


@pytest.mark.asyncio
async def test_bad_order_id_or_multiple_references_must_not_pick_the_only_order(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    async def never(*args):
        pytest.fail("an ambiguous order should never reach commerce")
    monkeypatch.setattr(tools,"call",never)
    for text in ["订单ID999999999999999999999换个更大的杯子","订单3和4换成更大的水杯","订单3里的SKU:x和SKU:y想换成更大的杯子"]:
        sid=store.new_session(1)["id"]
        rid,_=store.create_run(sid,1,"bad",text,"fixture",supervisor=True)
        await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True)
        assert store.run_status(rid,1)=="COMPLETED"
        assert any(e["kind"]=="assistant" and "编号" in e["data"]["text"] for e in store.events(rid))


@pytest.mark.asyncio
async def test_transport_respects_one_shared_tool_cap_without_unverified_recommendations():
    from shop_agent_stack.supervisor import Supervisor
    s=Supervisor("订单ID3的水杯找个更大的，上限120%",commerce,lambda *_:None,
                 prior={"tool_counts":{"search_products":7}})
    result=await s.run()
    assert result["visible_orders"]==["O3"] and not result["products"]
    assert sum(result["tool_counts"].values())==8
    assert "budget_limit" in result["missing"]


@pytest.mark.asyncio
async def test_explicit_read_only_mode_cannot_create_a_preview(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    async def never(*args):
        pytest.fail("preview dispatched")
    monkeypatch.setattr(tools,"call",never)
    sid=store.new_session(1)["id"]
    rid,_=store.create_run(sid,1,"readonly","申请售后，订单3，原因：漏水","fixture",supervisor=True)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True)
    assert store.run_status(rid,1)=="COMPLETED"
    assert all(e["kind"] not in {"preview","operation","tool"} for e in store.events(rid))


@pytest.mark.asyncio
async def test_pending_order_choice_blocks_stale_context_and_preserves_user_ceiling(tmp_path, monkeypatch):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    calls = []

    async def read(session, name, args):
        calls.append((name, args))
        if name == "list_my_orders":
            return {"orders": [{"id": 3}, {"id": 4}]}
        result = await commerce(name, args)
        if name == "get_my_order":
            result["order"]["id"] = args["order_id"]
        return result

    monkeypatch.setattr(tools, "call", read)

    async def turn(text):
        calls.clear()
        rid, _ = store.create_run(sid, 1, text, text, "fixture", supervisor=True)
        await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant", supervisor=True)
        assert store.run_status(rid, 1) == "COMPLETED"
        return next(e["data"]["text"] for e in store.events(rid) if e["kind"] == "assistant")

    assert "#3" in await turn("订单3的杯子换更大的，最多贵两成")
    assert "本人订单编号" in await turn("上次买的杯子想换更大的，最多贵两成，也不超过50元")
    assert "本人订单编号" in await turn("这次给朋友买，塑料也可以。先别提交售后。")
    assert not any(name in {"get_my_order", "search_products"} for name, args in calls)
    assert store.task_context(sid, 1)["verified_order_id"] is None
    answer = await turn("订单4")
    assert "#4" in answer and "标价不超过 50.00 元" in answer
    assert calls[0] == ("get_my_order", {"order_id": 4})


@pytest.mark.parametrize("text", ["订单O11或O12", "订单11，#12", "订单O11，O12", "订单11或者12"])
def test_replacement_never_picks_first_of_two_explicit_order_numbers(text):
    from shop_agent_stack.supervisor_plan import ambiguous
    assert ambiguous(text + "里的杯子换成更大的，最多贵两成")
    assert not ambiguous("订单11，120%以内找个更大的水杯")
