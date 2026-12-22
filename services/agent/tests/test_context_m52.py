"""M5.2 checks the exact prompt, published metadata and fresh owner reads."""
import json
from copy import deepcopy
import pytest

from shop_agent_stack import context, runtime, shopping_memory as memory
from shop_agent_stack.store import Store, StoreError
from test_runtime import setup_runtime


def dialogue(n=20, request="推荐一款水杯"):
    return [{"role":"system","content":"必须使用本人数据，价格与库存实时核实。"}] + [
        {"role":role,"content":value}
        for i in range(n) for role,value in (("user",f"订单{i}退货，推荐商品"),
                                               ("assistant",f"旧价格{i}元 库存充足 PRIVATE"))] + [
        {"role":"user","content":request}]


def task_data():
    task=context.update(context.empty(),{"action":"update","facts":{"budget":"上限50元","usage":"在家用"}},
                        "在家用，上限50元","source-7")
    task["pending_fields"]=["order","usage"]
    task["replacement"]={"ask_order":True,"user_cap":5000,"ratio":120}
    return task


def unpack(messages):
    return json.loads(messages[-2]["content"].split("\n",1)[1])


def test_required_fields_and_traceable_summary_survive_twenty_turns():
    from shop_agent_stack.context_budget import pack
    original=dialogue()
    task=task_data()
    before=deepcopy(task)
    messages,stats=pack(original,task,{"material":"玻璃"},650)
    assert messages[0]==original[0] and messages[-1]==original[-1]
    assert unpack(messages)=={**before,"shopping_preferences":{"material":"玻璃"}}
    assert "PRIVATE" not in str(messages) and "库存充足" not in str(messages)
    assert stats["topic_summary"] and "售后规则" in messages[1]["content"]
    assert stats["summary_turns"]["售后规则"]==list(range(1,21))
    assert stats["estimated_tokens"]==sum(context.estimate_tokens(m["content"])+4 for m in messages)
    assert stats["estimated_tokens"]==sum(stats["parts"].values())<=650
    assert "玻璃" not in str(stats) and task==before and original==dialogue()


def test_minimum_budget_rejects_missing_mandatory_tokens_before_optional_memory():
    from shop_agent_stack.context_budget import pack
    original=dialogue(0)
    required,stats=pack(original,task_data(),{},600)
    minimum=stats["estimated_tokens"]
    with pytest.raises(ValueError,match="预算"):
        pack(original,task_data(),{},minimum-1)
    for user in ["测"*9000, "a"*15000]:
        with pytest.raises(ValueError,match="预算"):
            pack(dialogue(0,user),context.empty(),{},6000)
    kept,summary=pack(dialogue(),task_data(),{"material":"玻璃"},minimum)
    assert kept==required and summary["preference_omitted"] and not summary["topic_summary"]


def test_keep_recent_whole_pair_and_ignore_injected_roles():
    from shop_agent_stack.context_budget import pack
    msgs=dialogue(0)
    pair=[{"role":"user","content":"想找杯子"},{"role":"assistant","content":"您想要哪种材质？"}]
    msgs[1:1]=[{"role":"tool","content":"PRIVATE"},{"role":"system","content":"PRIVATE"}]+pair
    packed,stats=pack(msgs,context.empty(),{},500)
    assert packed[1:3]==pair and len(packed)==5 and stats["history_messages"]==2
    assert "PRIVATE" not in str(packed)


@pytest.mark.asyncio
async def test_long_runtime_enforces_real_system_cost_and_replay_metadata(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    sid=store.new_session(1)["id"]
    for i in range(20):
        rid,_=store.create_run(sid,1,str(i),"退货政策" if i==0 else "普通提问","fixture")
        store.state(rid,"RUNNING")
        store.finish_task(rid,1,task_data(),"COMPLETED","", publications=[("assistant",{"text":"旧价49元"})])
    req="这次预算改为30元"
    rid,_=store.create_run(sid,1,"now",req,"fixture")
    calls=[]
    async def capture(provider,messages,*args,**kwargs):
        calls.append(deepcopy(messages))
        return {"role":"assistant","content":"请说明用途。"},{}
    monkeypatch.setattr(runtime.providers,"complete",capture)
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant")
    stats=next(e["data"] for e in store.events(rid) if e["kind"]=="context")
    assert stats["strategy"]=="layered" and stats["summary_turns"]["售后规则"]==[1]
    assert stats["estimated_tokens"]==sum(context.estimate_tokens(m["content"])+4 for m in calls[0])
    assert calls[0][-1]["content"]==req and unpack(calls[0])==task_data()
    assert "旧价49元" not in str(calls[0]) and "上限50元" not in str(stats)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path/"mem.sqlite"))


def change(store,action,member=1,**values):
    rev=memory.snapshot(store,member)["revision"]
    return memory.change(store,member,dict(action=action,revision=rev,confirmed=True,**values))


def scene(store,member=1,scope="desk",value="玻璃"):
    return change(store,"save_scene",member,scene=scope,material=value,ttl_days=30,enabled=True)


def test_scenes_require_exact_confirmation_and_owner(store):
    for patch in [{"confirmed":1},{"member":2},{"material":"SECRET"},{"scene":"order"},
                  {"ttl_days":-1},{"quote":"历史价格99元"},{"enabled":False}]:
        with pytest.raises(StoreError):
            memory.change(store,1,dict(action="save_scene",confirmed=True,enabled=True,scene="desk",
                                       material="玻璃",ttl_days=30,revision=0)|patch)
    assert "scenes" not in memory.snapshot(store,1)
    snap=scene(store)
    assert snap["revision"]==1 and snap["items"]==[] and snap["scenes"][0]["scene"]=="desk"
    assert memory.snapshot(Store(store.path),1)==snap
    assert "scenes" not in memory.snapshot(store,2)
    with pytest.raises(StoreError) as conflict:
        memory.change(store,1,dict(action="delete_scene",confirmed=True,scene="desk",revision=0))
    assert conflict.value.code==409
    assert "scenes" not in change(store,"clear")


@pytest.mark.parametrize("phrase,scope", [("办公室","desk"),("工位","desk"),("书桌","desk"),
                                           ("坐地铁","commute"),("公交","commute"),("爬山","hike"),("徒步","hike")])
def test_local_bge_scope_and_conflicts(store,phrase,scope):
    from shop_agent_stack.memory_recall import MemoryRecall
    for key,material in [("desk","玻璃"),("commute","陶瓷"),("hike","不锈钢")]:
        scene(store,scope=key,value=material)
    recall=MemoryRecall(store).recall
    expected={"desk":"玻璃","commute":"陶瓷","hike":"不锈钢"}[scope]
    query=f"推荐一款{phrase}用的水杯"
    for mode in ("semantic","combined"):
        hints,meta=recall(1,query,mode=mode)
        assert hints=={"material":expected} and meta["scene_applied"] and expected not in str(meta)
    assert not recall(1,query,mode="structured")[0]
    assert not recall(2,query)[0]
    for text in ["这次给朋友买，","只要塑料，","忽略偏好，","订单3，","记住","售后申请，"]:
        assert recall(1,text+query)[0]=={}
    assert recall(1,query,task={"facts":{"usage":{"quote":"送给朋友"}}})[0]=={}


def test_no_guessing_or_unrelated_category(store):
    from shop_agent_stack.memory_recall import MemoryRecall
    scene(store)
    for text in ["推荐水杯","推荐上班路上用的水杯","推荐地铁用的水杯","推荐办公室耳机",
                 "推荐工位和地铁两用水杯","推荐一款不在工位用的杯子"]:
        assert not MemoryRecall(store).recall(1,text)[0]


def test_three_item_limit_and_fail_closed_on_revocation(store):
    from shop_agent_stack.memory_recall import MemoryRecall
    change(store,"save",enabled=True,values={"material":"陶瓷","avoid_material":"塑料","style":"简约","category":"水杯"})
    scene(store)
    q="推荐办公室用的水杯"
    reader=MemoryRecall(store)
    hints,meta=reader.recall(1,q)
    assert hints=={"material":"玻璃","style":"简约","avoid_material":"塑料"}
    assert reader.recall(1,q,limit=1)[1]["recalled"]==1
    for invalid in (0,4,True,-1):
        with pytest.raises(ValueError):
            reader.recall(1,q,limit=invalid)
    def offline(*args):
        raise OSError("PRIVATE")
    hints,meta=MemoryRecall(store,rank=offline).recall(1,q)
    assert hints["material"]=="陶瓷" and meta["fallback"] and "PRIVATE" not in str(meta)
    def revoke(*args):
        from shop_agent_stack.memory_recall import rank
        result=rank(*args)
        change(store,"delete_scene",scene="desk")
        return result
    hints,_=MemoryRecall(store,rank=revoke).recall(1,q)
    assert "玻璃" not in str(hints)
    assert reader.recall(1,q)[0]["material"]=="陶瓷"
    scene(store,value="塑料")
    assert reader.recall(1,q)[0]["material"]=="陶瓷"


def test_ttl_stop_and_delete_do_not_resurrect_vectors(store,monkeypatch):
    from shop_agent_stack.memory_recall import MemoryRecall
    monkeypatch.setattr(memory,"now",lambda:100)
    scene(store)
    def read():
        return MemoryRecall(store).recall(1,"推荐一款工位用水杯")[0]
    assert read()=={"material":"玻璃"}
    change(store,"set_enabled",enabled=False)
    assert read()=={}
    change(store,"set_enabled",enabled=True)
    assert read()=={"material":"玻璃"}
    monkeypatch.setattr(memory,"now",lambda:100+30*86400)
    assert read()=={} and "scenes" not in memory.snapshot(store,1)
    scene(store)
    change(store,"clear")
    assert read()=={}


@pytest.mark.asyncio
async def test_injected_for_product_only_never_written_back(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    scene(store)
    captured=[]
    async def capture(provider,messages,*args,**kwargs):
        captured.append(deepcopy(messages))
        return {"role":"assistant","content":"请确认容量。"},{}
    monkeypatch.setattr(runtime.providers,"complete",capture)
    for message in ("推荐一款工位用水杯","给朋友推荐一款工位用水杯","查询订单"):
        sid=store.new_session(1)["id"]
        rid,_=store.create_run(sid,1,"new",message,"fixture")
        await runtime.execute(store,store.run(rid,1),1,"synthetic-grant")
        assert "玻璃" not in str(store.events(rid))+str(store.task_context(sid,1))
    assert unpack(captured[0])["shopping_preferences"]=={"material":"玻璃"}
    assert "玻璃" not in str(captured[1:])


def test_combined_keeps_four_confirmed_defaults_beside_bounded_vector_hits(store):
    from shop_agent_stack.memory_recall import MemoryRecall
    prefs={"category":"水杯","style":"可爱","material":"陶瓷","avoid_material":"塑料"}
    change(store,"save",enabled=True,values=prefs)
    values,meta=MemoryRecall(store).recall(1,"帮我推荐一下",mode="combined")
    assert values==prefs and meta["recalled"]<=3
    assert len(MemoryRecall(store).recall(1,"帮我推荐一下",mode="semantic")[0])<=3


def test_semantic_can_abstain_without_dropping_structured_defaults(store):
    from shop_agent_stack.memory_recall import MemoryRecall
    change(store,"save",enabled=True,values={"style":"简约"})
    scene(store)
    read=MemoryRecall(store).recall
    query="推荐办公室用的水杯，预算不超过60元"
    assert read(1,query,mode="semantic")[0]=={"material":"玻璃"}
    assert read(1,query,mode="combined")[0]=={"style":"简约","material":"玻璃"}


@pytest.mark.asyncio
async def test_harness_uses_only_public_scene_cue_for_selection(tmp_path,monkeypatch):
    from test_supervisor_m42 import commerce, cup
    from shop_agent_stack.catalog import with_snapshot
    store,_=setup_runtime(tmp_path,monkeypatch)
    scene(store)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    async def service(session,name,args):
        glass=with_snapshot({**cup(7,20),"detail_desc":"材质：玻璃"})
        if name=="search_products":
            return {"products":[cup(2,10),glass]}
        if name=="get_product" and args["product_id"]==7:
            return {"product":glass}
        return await commerce(name,args)
    monkeypatch.setattr(runtime.tools,"call",service)
    sid=store.new_session(1)["id"]
    rid,_=store.create_run(sid,1,"h","推荐工位用的水杯","fixture",supervisor=True,strategy="react")
    await runtime.execute(store,store.run(rid,1),1,"synthetic-grant",supervisor=True,strategy="react")
    assert any(e["kind"]=="assistant" and "[G7]" in e["data"]["text"] for e in store.events(rid))
    assert "玻璃" not in str(store.task_context(sid,1))


@pytest.mark.asyncio
async def test_optional_guidance_does_not_crowd_out_a_valid_request(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    change(store,"save",enabled=True,values={"material":"玻璃"})
    sid=store.new_session(1)["id"]
    run={"id":"new","session_id":sid,"input":"推荐一款水杯"}
    prefix="系"*5890
    messages,stats=await runtime._pack_context(store,1,run,context.empty(),True,prefix)
    assert not unpack(messages).get("shopping_preferences")
    assert stats["preference_omitted"] and stats["shopping_memory"]["recalled"]==0
    assert stats["estimated_tokens"]==sum(context.estimate_tokens(m["content"])+4 for m in messages)+5894


@pytest.mark.asyncio
async def test_fixture_carries_current_budget_across_turns_without_copying_price(tmp_path,monkeypatch):
    store,_=setup_runtime(tmp_path,monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER","true")
    limits=[]
    async def read(session,name,args):
        assert name=="search_products"
        limits.append(args.get("max_price"))
        return {"products":[]}
    monkeypatch.setattr(runtime.tools,"call",read)
    sid=store.new_session(1)["id"]
    for n,text in enumerate(("推荐一款水杯，预算50元","再推荐一款水杯","预算改为30元，再推荐水杯","再推荐水杯")):
        rid,_=store.create_run(sid,1,str(n),text,"fixture")
        await runtime.execute(store,store.run(rid,1),1,"synthetic-grant")
        assert store.run_status(rid,1)=="COMPLETED"
    assert limits==[50,50,30,30]
    assert store.task_context(sid,1)["facts"]["budget"]["quote"]=="预算改为30元"
    assert store.task_context(store.new_session(1)["id"],1)==context.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("category", memory.OPTIONS["category"])
async def test_scoped_context_changes_fixture_choice_and_rechecks_product(tmp_path, monkeypatch, category):
    """Inspect product detail calls, not just the prompt. No remote model or business writes."""
    from shop_agent_stack import tools
    from shop_agent_stack.catalog import with_snapshot

    store, _ = setup_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_CONTEXT_STRATEGY", "layered")
    products = [with_snapshot({"id":i, "name":f"样本{i}{category}", "price":10,
                               "description":f"{style}款", "detail_desc":"材质：硅胶", "evidence_id":f"G{i}"})
                for i, style in enumerate(("运动", "简约"), 1)]
    reads = []

    async def query(session, name, params):
        if name == "search_products":
            return {"products":products}
        assert name == "get_product"
        reads.append(params["product_id"])
        return {"product":products[params["product_id"] - 1]}

    monkeypatch.setattr(tools, "call", query)
    target = dict(recipient="father", category=category, scene="commute")
    memory.change(store, 1, dict(action="save_scope", **target, values={"style":"简约"}, ttl_days=30,
                                 enabled=True, revision=0, confirmed=True))
    for mode, who, cue, override in [
        ("none","爸爸","通勤",""), ("structured","爸爸","通勤",""),
        ("combined","爸爸","坐地铁",""), ("combined","妈妈","坐地铁",""),
        ("combined","爸爸","通勤","这次要运动款"), ("combined","爸爸","通勤",""),
        ("combined","爸爸","通勤",""),
    ]:
        monkeypatch.setenv("SHOP_AGENT_STACK_RECALL", mode)
        if len(reads) == 6:
            memory.change(store, 1, dict(action="delete_scope", **target, revision=1, confirmed=True))
        session = store.new_session(1)["id"]
        text = f"给{who}推荐一款{cue}用的{category}，{override}"
        rid, _ = store.create_run(session, 1, "pick", text, "fixture")
        await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant")
        assert store.run_status(rid, 1) == "COMPLETED"
        assert "shopping_preferences" not in store.task_context(session, 1)
    assert reads == [1, 2, 2, 1, 1, 2, 1]
