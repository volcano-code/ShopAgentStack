"""Exercise the real runtime, SQLite log and SSE reader with synthetic transports."""
import asyncio
import importlib
import json

import pytest

from shop_agent_stack import runtime, skills, tools
from test_runtime import setup_runtime


def _turn(tmp_path, monkeypatch, text):
    store, old = setup_runtime(tmp_path, monkeypatch)
    store.state(old, "STOPPED")
    sid = store.run(old, 1)["session_id"]
    rid, _ = store.create_run(sid, 1, "policy", text, "fixture")
    return store, store.run(rid, 1)


def hit(index):
    rule = skills.RULES[index]
    # Deliberately unrelated to any offline POL-xxx fixture IDs.
    pid = 721 + index
    return {"policy_id": pid, "citation_id": f"P{pid}V1C1", "version": 1,
            "clause_no": 1, "title": rule.title, "text": rule.text,
            "content_hash": rule.content_hash}


def source(item):
    return {"id": item["policy_id"], "version": item["version"], "title": item["title"],
            "status": "PUBLISHED", "visibility": "CUSTOMER", "index_status": "READY",
            "clauses": [{"clause_no": 1, "content": item["text"], "content_hash": item["content_hash"]}]}


def retrieved(items, epoch=4):
    return {"evidence": items, "retrieval": {"method": "BM25", "epoch": epoch}}


@pytest.fixture
def no_model(monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("a model could skip lookup or contradict the source")
    monkeypatch.setattr(runtime.providers, "complete", forbidden)


@pytest.mark.parametrize("text,expected", [
    ("按本店政策，我可以只退一件商品吗？", ("partial_refund",)),
    ("昨天两单能合在一起退吗？", ("cross_order",)),
    ("整单退款金额按标价还是按实付金额算？", ("refund_basis",)),
    ("两笔订单各挑一件合起来退，金额按标价算可以吗？", tuple(r.topic for r in skills.RULES)),
    ("帮我生成售后预览，原因是包装破损。", ()),
    ("查查这款商品的标价。", ()),
    ("确认页金额变了，还能按之前预览的价格退吗？", ()),
    ("只问售后预览会不会直接退款。", ()),
])
def test_policy_routing(text, expected):
    assert skills.policy_topics(text) == expected


@pytest.mark.asyncio
async def test_three_claims_retrieved_once_per_topic_with_one_retry(tmp_path, monkeypatch, no_model):
    question = "两笔订单各挑一件合起来退，金额按标价算可以吗？顺便查订单7123456状态并申请售后预览。"
    store, run = _turn(tmp_path, monkeypatch, question)
    queries, reads = [], []
    rid = run["id"]

    async def call(session, name, args):
        assert not any(e["kind"] in ("assistant_delta", "assistant", "citations") for e in store.events(rid))
        if name == "search_policies":
            queries.append(args["query"])
            return retrieved([hit(0), hit(1)] if len(queries) == 1 else [hit(1), hit(2)])
        assert name == "get_policy_source"
        reads.append(args)
        return {"policy": source(hit(args["policy_id"] - 721))}

    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    assert store.run_status(rid, 1) == "COMPLETED"
    assert len(set(queries)) == 2 and "7123456" not in str(queries)
    assert reads == [{"policy_id": pid, "version": 1} for pid in (721, 722, 723)]
    events = store.events(rid)
    assert not any(e["kind"] in ("assistant_delta", "usage", "preview", "operation") for e in events)
    assert [e["data"]["route"] for e in events if e["kind"] == "status"] == ["deterministic"]
    checks = [e["data"] for e in events if e["kind"] == "policy_check"]
    assert [e["decision"] for e in checks] == ["retry", "sufficient"]
    assert checks[0]["missing_topics"] == ["refund_basis"]
    text = next(e["data"]["text"] for e in events if e["kind"] == "assistant")
    assert all(f"{rule.statement} [P{721 + i}V1C1]" in text for i, rule in enumerate(skills.RULES))
    assert "没有生成预览" in text and "尚未查询具体订单" in text
    assert [m["content"] for m in store.history(run["session_id"], 1, "next")
            if m["role"] == "assistant"] == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["wrong_text", "stale_hash", "wrong_title", "version", "forged_id", "empty"])
async def test_missing_clause_never_yields_partial_claim_or_action(tmp_path, monkeypatch, no_model, fault):
    store, run = _turn(tmp_path, monkeypatch, "可跨单、单件退款吗？可以的话给我预览。")
    bad = {**hit(1), **{"wrong_text": {"text": "可以申请单件退款。"}, "stale_hash": {"content_hash": "other"},
                        "wrong_title": {"title": "已修订"}, "version": {"version": 2, "citation_id": "P722V2C1"},
                        "forged_id": {"citation_id": "P721V1C1"}, "empty": {}}[fault]}
    searches = []

    async def call(session, name, args):
        assert name == "search_policies"
        searches.append(args)
        return retrieved([hit(0)] if fault == "empty" else [hit(0), bad])

    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(run["id"])
    assert len(searches) == 2 and searches[0] != searches[1]
    assert not any(e["kind"] in ("citations", "assistant_delta", "preview", "operation") for e in events)
    assert "可以申请单件退款" not in str(events)
    assert "暂时无法确认" in str(events) and "insufficient" in str(events)
    assert not any(rule.statement in str(events) for rule in skills.RULES)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["version", "identity", "staff", "withdrawn", "text", "hash", "epoch", "stop"])
async def test_publication_requires_revalidation_and_active_run(tmp_path, monkeypatch, no_model, fault):
    store, run = _turn(tmp_path, monkeypatch, "本店支持单件退款吗？")
    rid = run["id"]
    count = 0

    async def call(session, name, args):
        nonlocal count
        count += 1
        if name == "search_policies":
            if fault == "epoch":
                return retrieved([] if count == 1 else [hit(1)], epoch=count)
            return retrieved([hit(1)])
        assert name == "get_policy_source"
        current = source(hit(1))
        if fault == "stop":
            store.begin_stop(rid)
        if fault == "version":
            current["version"] = 2
        if fault == "identity":
            current["id"] = 10
        if fault == "staff":
            current["visibility"] = "STAFF"
        if fault == "withdrawn":
            current["status"] = "WITHDRAWN"
        if fault == "text":
            current["clauses"][0]["content"] = "可以申请单件退款"
        if fault == "hash":
            current["clauses"][0]["content_hash"] = "mismatch"
        return {"policy": current}

    monkeypatch.setattr(tools, "call", call)
    if fault == "stop":
        with pytest.raises(asyncio.CancelledError):
            await runtime.execute(store, run, 1, "synthetic-grant")
    else:
        await runtime.execute(store, run, 1, "synthetic-grant")
    assert store.run_status(rid, 1) == ("STOPPED" if fault == "stop" else "FAILED")
    assert count == 2
    assert not any(e["kind"] in ("assistant", "assistant_delta", "citations", "preview") for e in store.events(rid))
    assert store.history(run["session_id"], 1, "next") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", ["可以单件退款。", "可以只退一件。 [P722V1C1]"])
async def test_unsolicited_claim_not_disclosed_by_stream_replay_or_final(tmp_path, monkeypatch, draft):
    store, run = _turn(tmp_path, monkeypatch, "我想咨询这里的售后政策。")
    rid = run["id"]
    calls = []

    async def model(*args, on_delta, **kwargs):
        # Test a draft long enough to trigger an ordinary incremental flush.
        calls.append("model")
        await on_delta(draft * 15)
        assert not any(e["kind"] == "assistant_delta" for e in store.events(rid))
        return {"role": "assistant", "content": draft}, {}

    monkeypatch.setattr(runtime.providers, "complete", model)
    await runtime.execute(store, run, 1, "synthetic-grant")
    assert calls == ["model"]
    app = importlib.import_module("shop_agent_stack.app")

    async def identity(header):
        return {"memberId": 1}

    class Request:
        async def is_disconnected(self):
            return False
    monkeypatch.setattr(app, "store", store, raising=False)
    monkeypatch.setattr(app, "identity", identity)
    for after in (0, store.events(rid)[1]["id"]):
        response = await app.events(rid, Request(), after, "synthetic")
        frames = [json.loads(x.split("data: ", 1)[1]) async for x in response.body_iterator]
        assert frames[-1]["data"]["status"] == "COMPLETED"
        assert not any(e["kind"] in ("assistant_delta", "citations") for e in frames)
        assert draft not in str(frames)
    assert draft not in str(store.history(run["session_id"], 1, "next"))


@pytest.mark.asyncio
async def test_just_ask_denies_model_preview_even_when_policy_check_succeeds(tmp_path, monkeypatch):
    store, run = _turn(tmp_path, monkeypatch, "只问政策，不要发起申请。")
    names = []

    async def model(provider, messages, definitions, **kwargs):
        assert all(t["function"]["name"] != "preview_after_sale" for t in definitions)
        if messages[0]["content"].startswith("SHOP_AGENT_STACK_POLICY_ASSESSMENT_V1"):
            return {"role": "assistant", "content": '{"decision":"sufficient","evidence_ids":["P721V1C1"]}'}, {}
        return {"role": "assistant", "tool_calls": [
            {"id": name, "function": {"name": name, "arguments": "{}"}}
            for name in ("preview_after_sale", "search_policies")]}, {}

    async def call(session, name, args):
        names.append(name)
        assert name == "search_policies"
        return retrieved([hit(0)])

    monkeypatch.setattr(runtime.providers, "complete", model)
    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    assert names == ["search_policies"]
    assert not any(e["kind"] in ("preview", "operation") for e in store.events(run["id"]))


@pytest.mark.asyncio
async def test_sufficient_judge_and_valid_citation_do_not_authorize_reversed_claim(tmp_path, monkeypatch):
    store, run = _turn(tmp_path, monkeypatch, "我想了解售后政策。")
    draft = "可以单件退款。 [P722V1C1]"

    async def model(provider, messages, definitions, on_delta, **kwargs):
        if messages[0]["content"].startswith("SHOP_AGENT_STACK_POLICY_ASSESSMENT_V1"):
            return {"role": "assistant", "content": '{"decision":"sufficient","evidence_ids":["P722V1C1"]}'}, {}
        if messages[-1]["role"] == "tool":
            await on_delta(draft)
            return {"role": "assistant", "content": draft}, {}
        return {"role": "assistant", "tool_calls": [
            {"id": "read", "function": {"name": "search_policies", "arguments": '{"query":"售后范围"}'}}]}, {}

    async def call(session, name, args):
        assert name == "search_policies"
        return retrieved([hit(1)])

    monkeypatch.setattr(runtime.providers, "complete", model)
    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(run["id"])
    assert "unverified_rule_claim" in str(events) and draft not in str(events)
    assert not any(e["kind"] in ("assistant_delta", "citations", "preview") for e in events)
    assert draft not in str(store.history(run["session_id"], 1, "next"))


@pytest.mark.asyncio
async def test_real_mcp_handlers_with_bm25_and_synthetic_java(tmp_path, monkeypatch, no_model):
    from shop_agent_stack import mcp_server
    from shop_agent_stack.policy_catalog_cache import PublishedCatalogSnapshot
    from shop_agent_stack.policy_cache import PublishedPolicyIndexCache

    store, run = _turn(tmp_path, monkeypatch, "两笔订单各挑一件合起来退，金额按标价算可以吗？")
    monkeypatch.setattr(mcp_server, "_PUBLIC_CATALOG", PublishedCatalogSnapshot())
    monkeypatch.setattr(mcp_server, "_POLICY_CACHE", PublishedPolicyIndexCache())
    monkeypatch.setenv("SHOP_AGENT_STACK_RETRIEVAL_MODE", "bm25")
    catalog = []
    for i in range(3):
        item = hit(i)
        pid = item["policy_id"]
        catalog.append({"clause_cursor": pid, "family_id": pid, "content": item["text"],
                        **{k: item[k] for k in ("policy_id", "clause_no", "version", "title", "content_hash")}})

    async def java(ctx, path, body=None):
        assert ctx == "synthetic"
        if path == "/policies/checkpoint":
            return {"epoch": 5, "serverTimeUs": 123, "nextTransitionUs": None}
        if path == "/policies?after=0":
            return {"epoch": 5, "items": catalog, "next": 723, "more": False}
        for i in range(3):
            if path == f"/policies/{721 + i}?version=1":
                return source(hit(i))
        raise AssertionError(path)

    async def dispatch(session, name, args):
        assert name in {"search_policies", "get_policy_source"}
        return await getattr(mcp_server, name)(ctx="synthetic", **args)

    monkeypatch.setattr(mcp_server, "invoke", java)
    monkeypatch.setattr(tools, "call", dispatch)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(run["id"])
    assert events[-1]["data"]["status"] == "COMPLETED"
    sources = next(e["data"]["sources"] for e in events if e["kind"] == "citations")
    assert sources == [hit(i) for i in range(3)]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_stream", [False, True])
async def test_unexpected_refund_draft_in_plain_chat_stays_out_of_sse(tmp_path, monkeypatch, fail_stream):
    store, run = _turn(tmp_path, monkeypatch, "你好，能介绍一下这个商城吗？")
    rid = run["id"]
    draft = "可以只退一件商品，退款按标价计算。"

    async def model(*args, on_delta, **kwargs):
        await on_delta("可以只")
        await on_delta("退")
        await on_delta("一件商品，退款按标价计算。" * 15)
        if fail_stream:
            raise ValueError("synthetic disconnect")
        return {"role": "assistant", "content": draft}, {}

    monkeypatch.setattr(runtime.providers, "complete", model)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(rid)
    assert not any(e["kind"] == "assistant_delta" for e in events)
    assert draft not in str(events)
    if not fail_stream:
        assert any(e["data"].get("reason") == "unverified_rule_claim" for e in events)
