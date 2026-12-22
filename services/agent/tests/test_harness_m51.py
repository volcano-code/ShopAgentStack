"""Exercise host admission, the real scheduler, SQLite and the HTTP boundary."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from shop_agent_stack import app, runtime, tools
from shop_agent_stack.store import Store
from shop_agent_stack.supervisor import Supervisor
from test_runtime import setup_runtime
from test_supervisor_m42 import PROMPT, commerce


def proposal(batches):
    return {"role":"assistant", "reasoning_content":"PRIVATE", "tool_calls":[
        {"type":"function", "function":{"name":"submit_schedule",
          "arguments":json.dumps({"batches":batches})}}]}


def driver(strategy="plan_execute", plans=None, names=None):
    from shop_agent_stack.harness import Harness
    replies = iter(plans or [])
    async def sample(messages, definitions):
        return next(replies)
    return Harness(strategy, names if names is not None else tools.MODEL_TOOLS | {"get_policy_source"},
                   sample if plans is not None else None)


@pytest.mark.parametrize("batches", [
    [["product"], ["order","policy"]], [["order"],["policy","product"]],
    [["order"],["order"],["policy"],["product"]], [["order"],["product"]],
    [["order","policy"],["submit_after_sale"]], ["order","policy","product"],
    [[]], [[True]], [[{"name":"order","order_id":8}]], [["supplement"]],
])
@pytest.mark.asyncio
async def test_invalid_schedule_never_starts_transport(batches):
    with pytest.raises(ValueError, match="计划"):
        await Supervisor(PROMPT, forbidden, quiet, harness=driver(plans=[proposal(batches)])).run()


async def forbidden(*args):
    pytest.fail("unexpected transport")


def quiet(*args):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    '{"batches":[["order","policy"],["product"]],"price":1}',
    '{"batches":[],"batches":[["order","policy"],["product"]]}',
    'PRIVATE', '{}', '[]', '{"batches":null}',
])
async def test_arguments_are_strict_and_errors_are_redacted(invalid):
    msg = proposal([])
    msg["tool_calls"][0]["function"]["arguments"] = invalid
    with pytest.raises(ValueError, match="计划") as exc:
        await Supervisor(PROMPT, forbidden, quiet, harness=driver(plans=[msg])).run()
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
async def test_discovery_limits_skills_and_excludes_unknown_tools():
    partial = (tools.MODEL_TOOLS - {"get_policy_source"}) | {"extra_private"}
    with pytest.raises(ValueError, match="工具"):
        await Supervisor(PROMPT, forbidden, quiet, harness=driver(names=partial)).run()
    result = await Supervisor("推荐一款水杯", commerce, quiet, live_readback=True,
                              harness=driver(names=partial)).run()
    assert result["recommend"] == ["G2"] and result["tool_counts"] == {"search_products":1,"get_product":1}


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", [("order","policy"),("policy","order")])
async def test_model_controls_execution_order_but_not_prices_or_publications(sequence):
    trace, calls = [], []
    async def service(name, args):
        calls.append(name)
        return await commerce(name, args)
    schedule = [[r] for r in (*sequence,"product")]
    h = driver(plans=[proposal(schedule)])
    result = await Supervisor(PROMPT, service, lambda k,d:trace.append((k,d)),
                              live_readback=True, harness=h).run()
    assert calls[0] == ("list_my_orders" if sequence[0]=="order" else "search_policies")
    assert calls[-3:] == ["search_products","get_product","get_policy_source"]
    assert result["max_price_cents"] == 7198 and result["recommend"] == ["G2"]
    assert result["policy_citations"] == ["P5V2C1"]
    assert "PRIVATE" not in str(trace) and "PRIVATE" not in result["answer"]


@pytest.mark.asyncio
async def test_react_observes_before_selecting_another_step():
    from shop_agent_stack.harness import Harness
    prompts = []
    async def decide(messages, definitions):
        assert "PRIVATE" not in str(messages) and "5999" not in str(messages)
        assert "preview_after_sale" not in str(definitions)
        prompts.append(json.loads(messages[-1]["content"]))
        return proposal([[["order","policy","product"][len(prompts)-1]]])
    result = await Supervisor(PROMPT+" PRIVATE", commerce, quiet,
                              harness=Harness("react", tools.MODEL_TOOLS | {"get_policy_source"}, decide)).run()
    assert prompts[1]["observations"] == {"order":"ok"}
    assert prompts[2]["observations"] == {"order":"ok","policy":"ok"}
    assert result["recommend"] == ["G2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [True,False])
async def test_gap_replaces_only_the_remaining_schedule(retry):
    queries, trace = [], []
    async def missing(name, args):
        if name == "search_policies":
            queries.append(args["query"])
            if len(queries) == 1:
                return {"evidence":[]}
        return await commerce(name,args)
    suffix = [["supplement"],["product"]] if retry else [["abstain"],["product"]]
    plans = [proposal([["order","policy"],["product"]]), proposal(suffix)]
    result = await Supervisor(PROMPT,missing,lambda k,d:trace.append((k,d)),
                              live_readback=True, harness=driver(plans=plans)).run()
    assert result["replans"] == 1 and result["tool_counts"]["get_my_order"] == 1
    assert result["policy_citations"] == (["P5V2C1"] if retry else [])
    assert len(set(queries)) == len(queries) == (2 if retry else 1)
    assert sum(result["tool_counts"].values()) <= 8
    assert any(k=="harness" and d["phase"]=="replan" for k,d in trace)


@pytest.mark.asyncio
async def test_order_gap_supersedes_the_planned_product_step():
    async def two(name, args):
        if name=="list_my_orders":
            return {"orders":[{"id":3},{"id":4}]}
        assert name not in {"get_my_order","search_products"}
        return await commerce(name,args)
    result = await Supervisor(PROMPT,two,quiet,harness=driver()).run()
    assert result["outcome"]=="ask_order" and not result["recommend"]


def environment(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    store, _ = setup_runtime(tmp_path,monkeypatch)
    sid = store.new_session(1)["id"]
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    monkeypatch.delenv("SHOP_AGENT_STACK_ENABLE_MODEL_PLANNING",raising=False)
    monkeypatch.setattr(app,"store",store,raising=False)
    monkeypatch.setattr(app,"tasks",{})
    async def identity(_):
        return {"memberId":1,"executionToken":"synthetic-grant"}
    monkeypatch.setattr(app,"identity",identity)
    monkeypatch.setattr(app,"preferences",SimpleNamespace(
        catalog=lambda _: [{"id":"fixture","configured":True}]), raising=False)

    class Session:
        async def list_tools(self):
            names = tools.MODEL_TOOLS | {"get_policy_source","submit_after_sale"}
            return SimpleNamespace(tools=[SimpleNamespace(name=n,description="PRIVATE",inputSchema={}) for n in names])

    @asynccontextmanager
    async def connect(execution):
        assert execution=="synthetic-grant"
        yield Session()

    async def read(session,name,args):
        return await commerce(name,args)
    monkeypatch.setattr(tools,"connect",connect)
    monkeypatch.setattr(tools,"call",read)
    monkeypatch.setattr(runtime.providers,"complete",forbidden)
    return store,sid


@pytest.mark.asyncio
async def test_api_strategy_is_opt_in_idempotent_and_replayable(tmp_path,monkeypatch):
    store,sid = environment(tmp_path,monkeypatch)
    url = f"/sessions/{sid}/runs"
    body = dict(message=PROMPT, provider="fixture", supervisor=True, strategy="react", request_id=str(uuid4()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),base_url="http://test") as client:
        for edit,status in [({"supervisor":False},400),({"strategy":"invalid"},422),({"provider":"custom"},400)]:
            assert (await client.post(url,json=body|edit)).status_code == status
        first = await client.post(url,json=body)
        assert first.status_code == 200
        rid = first.json()["id"]
        await asyncio.gather(*list(app.tasks.values()))
        replay = (await client.post(url,json=body)).json()
        assert replay["id"]==rid and replay["status"]=="COMPLETED"
        assert (await client.post(url,json=body|{"strategy":"fixed"})).status_code==409
        events = replay["events"]
        plans = [e for e in events if e["kind"]=="harness" and e["data"]["phase"]=="plan"]
        assert len(plans)==3 and all(e["data"]["source"]=="fixture" for e in plans)
        cursor = plans[0]["id"]
        assert store.events(rid,cursor)==[e for e in events if e["id"]>cursor]
        assert [e["data"]["status"] for e in events if e["kind"]=="state"]==["QUEUED","RUNNING","COMPLETED"]
        assert sum(e["kind"]=="assistant" for e in events)==1
        assert not any(e["kind"] in ("usage","preview","operation") for e in events)


async def run_dynamic(store,sid,provider="fixture",message=PROMPT,strategy="plan_execute"):
    rid,_ = store.create_run(sid,1,str(uuid4()),message,provider,supervisor=True,strategy=strategy)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True,strategy=strategy)
    return store.run(rid,1)


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["申请售后，订单3，原因：漏水","请写首歌","两笔订单能一起退吗？","订单3和4换个更大的杯子"])
async def test_no_fallthrough_to_other_skills_or_model(tmp_path,monkeypatch,message):
    store,sid = environment(tmp_path,monkeypatch)
    monkeypatch.setattr(tools,"call",forbidden)
    run = await run_dynamic(store,sid,message=message)
    assert run["status"]=="COMPLETED"
    assert len([e for e in run["events"] if e["kind"]=="assistant"])==1
    assert not any(e["kind"] in ("preview","operation","tool","usage") for e in run["events"])


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok","missing_usage","over_budget","truncated","error","wrong_tool","double"])
async def test_model_adapter_no_silent_fixture_fallback(tmp_path,monkeypatch,outcome):
    store,sid = environment(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_MODEL_PLANNING","true")
    decisions=[]
    async def fake(provider,messages,definitions,**kwargs):
        assert provider=="custom" and "PRIVATE" not in str(messages)+str(definitions)
        assert kwargs["max_output_tokens"]<=512
        decisions.append(1)
        msg=proposal([[["policy","order","product"][len(decisions)-1]]])
        usage={"total_tokens":100,"finish_reason":"tool_calls"}
        if outcome=="error":
            raise ValueError("PRIVATE")
        if outcome=="over_budget":
            usage["total_tokens"]=16001
        if outcome=="missing_usage":
            usage.pop("total_tokens")
        if outcome=="truncated":
            usage["finish_reason"]="length"
        if outcome=="wrong_tool":
            msg["tool_calls"][0]["function"]["name"]="preview_after_sale"
        if outcome=="double":
            msg["tool_calls"]*=2
        return msg,usage
    monkeypatch.setattr(runtime.providers,"complete",fake)
    run = await run_dynamic(store,sid,provider="custom",strategy="react")
    events = run["events"]
    assert len(decisions)==(3 if outcome=="ok" else 1)
    assert len([e for e in events if e["kind"]=="usage"])==len(decisions)
    assert "PRIVATE" not in str(events)
    assert run["status"] == ("COMPLETED" if outcome=="ok" else "FAILED")
    assert sum(e["kind"]=="assistant" for e in events)==int(outcome=="ok")
    if outcome!="ok":
        assert not any(e["kind"]=="tool" for e in events)
        assert not store.task_context(sid,1)["verified_order_id"]


@pytest.mark.asyncio
async def test_restart_preserves_only_trace_without_reissuing_calls(tmp_path,monkeypatch):
    store,sid = environment(tmp_path,monkeypatch)
    rid,_ = store.create_run(sid,1,"restart",PROMPT,"fixture",supervisor=True,strategy="react")
    store.state(rid,"RUNNING")
    store.emit(rid,"harness",{"phase":"observed","batch":["order"]})
    recovered = Store(store.path)
    assert recovered.create_run(sid,1,"restart",PROMPT,"fixture",supervisor=True,strategy="react")== (rid,False)
    assert recovered.run_status(rid,1)=="INTERRUPTED"
    assert recovered.events(rid)[-2]["kind"]=="harness"
    assert not recovered.task_context(sid,1)["verified_order_id"]


@pytest.mark.asyncio
async def test_stop_cancels_pending_decision_and_late_plan_is_discarded():
    from shop_agent_stack.harness import Harness
    started = asyncio.Event()
    async def late(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return proposal([["order"]])
    h = Harness("react",tools.MODEL_TOOLS | {"get_policy_source"},late)
    host = Supervisor(PROMPT, forbidden, quiet, harness=h)
    running = asyncio.create_task(host.run())
    await asyncio.wait_for(started.wait(),1)
    host.stop("cancel")
    result=await asyncio.wait_for(running,1)
    assert result["terminal"]=="STOPPED" and not result["answer"] and not result["tool_counts"]


@pytest.mark.asyncio
async def test_timeout_discards_plan_even_if_decider_swallows_cancel(monkeypatch):
    from shop_agent_stack import supervisor
    from shop_agent_stack.harness import Harness
    monkeypatch.setattr(supervisor,"DEADLINE_MS",25)
    async def late(*args):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return proposal([["order"]])
    h=Harness("react",tools.MODEL_TOOLS | {"get_policy_source"},late)
    result = await asyncio.wait_for(Supervisor(PROMPT,forbidden,quiet,harness=h).run(),1)
    assert result["terminal"]=="FAILED" and not result["tool_counts"]


@pytest.mark.asyncio
async def test_supplement_trace_ends_completed_instead_of_stuck_retry():
    trace = []
    async def miss(name,args):
        if name=="search_policies" and "说明" in args["query"]:
            return {"evidence":[]}
        return await commerce(name,args)
    result = await Supervisor(PROMPT,miss,lambda k,d:trace.append((k,d)),
                              harness=driver("react"),live_readback=True).run()
    assert result["policy_citations"]==["P5V2C1"]
    assert [d["phase"] for k,d in trace if k=="supervisor" and d["role"]=="policy"][-2:]==["retry","completed"]
    assert [d["branch"] for k,d in trace if k=="supervisor" and d["phase"]=="plan"]==["react"]


@pytest.mark.asyncio
async def test_dynamic_readback_drops_withdrawn_citation_and_marks_role_blocked():
    trace=[]
    checks=0
    async def withdraw(name,args):
        nonlocal checks
        data=await commerce(name,args)
        if name=="get_policy_source":
            checks+=1
            if checks==2:
                data["policy"]["status"]="WITHDRAWN"
        return data
    result=await Supervisor(PROMPT,withdraw,lambda k,d:trace.append((k,d)),
                            live_readback=True,harness=driver()).run()
    assert result["recommend"]==["G2"] and not result["policy_citations"]
    assert [d for k,d in trace if k=="harness"][-1]["observations"]["policy"]=="revoked"


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy,supervisor",[("plan_execute",True),("react",True),("fixed",True),("react",False)])
async def test_local_shopping_is_not_a_supervisor_skill(tmp_path,monkeypatch,strategy,supervisor):
    store,rid=setup_runtime(tmp_path,monkeypatch)
    run=dict(store.run(rid,1),provider="local_shop",input="晴雨伞必需，营地灯可选，预算300元")
    await runtime.execute(store,run,1,"synthetic-grant",strategy=strategy,supervisor=supervisor)
    record=store.run(rid,1)
    assert record["status"]=="FAILED"
    assert not any(e["kind"] in ("tool","product_sources","task_progress") for e in record["events"])
