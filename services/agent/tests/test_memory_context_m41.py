"""M4.1. No provider or network access: inspect the actual arguments at the model boundary."""
import json
import sqlite3
import pytest
from shop_agent_stack import context, memory_context as mem, runtime, tools
from shop_agent_stack.catalog import with_snapshot
from test_runtime import setup_runtime


def snapshot(**values):
    return {"enabled": True, "revision": 7,
            "items": [{"key": k, "value": v, "expires_at": 2400000000} for k, v in values.items()]}


@pytest.mark.parametrize(("text", "expected"), [
    ("我买水杯通常喜欢不锈钢，尽量不选塑料。请帮我记住。", {"material":"不锈钢","avoid_material":"塑料"}),
    ("请记住我喜欢玻璃，偏好简约风格。", {"material":"玻璃","style":"简约"}),
    ("记一下，我常买水杯，不喜欢塑料。", {"category":"水杯","avoid_material":"塑料"}),
    ("记住我不喜欢玻璃", {"avoid_material":"玻璃"}),
    ("请记住，不锈钢或陶瓷都行", {}),
    ("记住我不太喜欢塑料", {"avoid_material":"塑料"}),
    ("以后给我推荐水杯时，优先考虑不锈钢材质。帮我记住", {"material":"不锈钢"}),
    ("我喜欢玻璃", {}),
    ("记住我喜欢玻璃，也喜欢陶瓷", {}),
    ("请记住我喜欢玻璃，不选玻璃", {}),
    ("我不想让你记住我喜欢玻璃", {}),
    ("这次给朋友买，记住我喜欢玻璃", {}),
    ("请记住订单 #1234、预算 500 元、确认码 123456", {}),
    ("帮我记下账号密码是玻璃，不要发给别人", {}),
])
def test_explicit_closed_vocabulary_proposals(text, expected):
    assert mem.propose(text) == expected


def test_user_and_task_override_both_polarities_no_untrusted_fields():
    task=context.update(context.empty(), {"action":"update","facts":{"requirements":"简约"}}, "简约", "old")
    prefs=snapshot(material="不锈钢", avoid_material="塑料", style="运动", category="耳机")
    prefs["items"].extend([{"key":"authorization","value":"SECRET"}, {"key":"style","value":"malicious"}])
    values, info=mem.resolve(prefs,task,"这次买玻璃水杯")
    assert not values and info["state"]=="overridden"
    assert "SECRET" not in str(info)
    assert mem.resolve(prefs,context.empty(),"本次忽略长期偏好，推荐一件商品")[0] == {}
    assert mem.resolve(prefs,context.empty(),"帮我推荐一款耳机")[0].get("category") is None
    assert mem.resolve(prefs,context.empty(),"我想买一把雨伞")[0].get("category") is None


@pytest.mark.parametrize("message", ["查订单", "查物流", "杯子退货政策", "帮我申请退款", "你好", "帮我推荐如何取消售后"])
def test_nonsales_turns_do_not_read_preferences(monkeypatch, message):
    monkeypatch.setattr(mem.shopping_memory, "snapshot", lambda *a: pytest.fail("unexpected read"))
    assert mem.for_run(None,1,context.empty(),message,True)[0] == {}


def test_budget_includes_optional_hint_and_drops_it_first():
    task = context.empty()
    user = "选杯子"
    hints = {"material":"玻璃"}
    _,normal=context.build([],task,user)
    messages,stats=context.build([],task,user,shopping=hints)
    assert "玻璃" in str(messages) and messages[-1]["content"]==user
    assert "玻璃" not in str(task)
    assert stats["estimated_tokens"]>normal["estimated_tokens"]
    messages,stats=context.build([],task,user,budget=normal["characters"],shopping=hints)
    assert "玻璃" not in str(messages) and stats["preference_omitted"]
    messages,_=context.build([],task,user,shopping=hints,include_memory=False)
    assert "玻璃" not in str(messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("route",["generic","compare","disabled","read_failure"])
async def test_both_model_paths_only_receive_allowed_values(tmp_path,monkeypatch,route):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid=store.new_session(1)["id"]
    msg="比较两个杯子" if route=="compare" else "帮我推荐几款水杯"
    rid,_=store.create_run(sid,1,"turn",msg,"fixture")
    def read(s, member):
        assert s is store and member==1
        if route=="read_failure":
            raise sqlite3.OperationalError("PRIVATE_SQL_FAILURE")
        if route=="disabled":
            pytest.fail("memory disabled")
        return snapshot(material="不锈钢", order_id="PRIVATE_ORDER",style="PRIVATE_STYLE")
    monkeypatch.setattr(mem.shopping_memory,"snapshot",read)
    captured=[]
    async def fake(provider,messages,definitions,**kw):
        captured.append(messages)
        return {"role":"assistant","content":"请再说明具体用途。"},{}
    monkeypatch.setattr(runtime.providers,"complete", fake)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",memory_enabled=route!="disabled")
    assert len(captured)==1 and captured[0][-1]["content"]==msg
    assert ("不锈钢" in str(captured)) == (route in ("generic","compare"))
    assert "PRIVATE_" not in str(captured)
    run=store.run(rid,1)
    assert run["status"]=="COMPLETED"
    assert "PRIVATE_" not in str(run["events"])
    info=next(e["data"]["shopping_memory"] for e in run["events"] if e["kind"]=="context")
    assert info["state"]=={"disabled":"off","read_failure":"unavailable"}.get(route,"applied")
    assert "不锈钢" not in str(run["events"]) and "不锈钢" not in str(store.task_context(sid,1))


@pytest.mark.asyncio
async def test_fixture_recommends_verified_material_then_forgets_across_sessions(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    items=[with_snapshot({"name":name,"price":10,"id":n,"detail_desc":"材质："+material,"evidence_id":f"G{n}"})
           for n,(name,material) in enumerate([("陶瓷杯","陶瓷"),("玻璃杯","玻璃")],1)]
    reads=[]
    async def tool(session,name,params):
        if name=="search_products":
            return {"products":items}
        assert name=="get_product"
        reads.append(params["product_id"])
        return {"product":items[params["product_id"]-1]}
    monkeypatch.setattr(tools,"call",tool)
    prefs=snapshot(material="玻璃")
    monkeypatch.setattr(mem.shopping_memory,"snapshot",lambda s,m:prefs)
    for i in range(4):
        if i==2: prefs["items"]=[]
        if i==3:
            prefs.update(snapshot(avoid_material="陶瓷"))
            items.pop()
        sid=store.new_session(1)["id"]
        text="这次想要陶瓷，推荐水杯" if i==1 else "推荐一款水杯"
        rid,_=store.create_run(sid,1,str(i),text,"fixture")
        await runtime.execute(store,store.run(rid,1),1,"synthetic-grant")
        assert store.run_status(rid,1)=="COMPLETED"
        if i==3:
            assert "暂不推荐" in str(store.run(rid,1)["events"])
    assert reads==[2,1,1,1]


@pytest.mark.parametrize("message", ["推荐水杯，七天无理由规则是什么", "推荐买的耳机能换货吗"])
def test_no_account_read_in_policy_questions(message):
    assert mem.for_run(None,1,context.empty(),message,True)[0] == {}


@pytest.mark.parametrize("quote", ["给朋友买的", "忽略我的偏好", "送给家人"])
def test_task_recipient_is_respected_on_followup(quote):
    task = context.update(context.empty(), {"action": "update", "facts": {"usage": quote}}, quote, "old")
    assert mem.resolve(snapshot(material="玻璃"),task,"推荐一款水杯")[0] == {}


@pytest.mark.asyncio
async def test_reassessment_never_copies_enriched_task(tmp_path,monkeypatch):
    store, rid = setup_runtime(tmp_path,monkeypatch)
    run = store.run(rid,1)
    run["input"] = "帮我推荐水杯"
    monkeypatch.setattr(mem.shopping_memory, "snapshot", lambda *_: snapshot(material="不锈钢"))
    judged = []
    async def model(provider, messages, definitions, **kw):
        if messages[0]["content"].startswith("SHOP_AGENT_STACK_POLICY_ASSESSMENT"):
            judged.append(json.loads(messages[-1]["content"]))
            return {"role":"assistant","content":json.dumps({"decision":"clarify","missing_fields":["usage"]})},{}
        assert "不锈钢" in str(messages)
        return {"role":"assistant","tool_calls":[{"id":"1","function":{"name":"search_policies","arguments":'{"query":"退货"}'}}]},{}
    async def invoke(*args):
        return {"evidence":[], "retrieval":{"method":"BM25"}}
    monkeypatch.setattr(runtime.providers,"complete",model)
    monkeypatch.setattr(tools,"call",invoke)
    await runtime.execute(store,run,1,"synthetic-grant")
    assert store.run_status(rid,1)=="COMPLETED"
    assert judged and "shopping_preferences" not in str(judged) and "不锈钢" not in str(judged)


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True,False])
async def test_no_fake_memory_receipt_in_stream_or_history(tmp_path, monkeypatch, direct):
    store,rid=setup_runtime(tmp_path,monkeypatch)
    run=store.run(rid,1)
    run["input"]="请记住我喜欢玻璃" if direct else "给我推荐水杯"
    def unavailable(*args):
        raise sqlite3.OperationalError("PRIVATE_SQL_FAILURE")
    monkeypatch.setattr(mem.shopping_memory, "snapshot",unavailable)
    async def fake(provider,messages,definitions,**kw):
        if direct:
            pytest.fail("management request reached model")
        text="已帮你记住玻璃偏好。"
        await kw["on_delta"](text)
        return {"role":"assistant","content":text},{}
    monkeypatch.setattr(runtime.providers,"complete", fake)
    await runtime.execute(store,run,1,"synthetic-grant")
    loaded=store.run(rid,1)
    assert loaded["status"]=="COMPLETED"
    assert "已帮你记住" not in str(loaded["events"])
    assert "购物偏好" in str(loaded["events"])
