import json

import httpx
import pytest
from shop_agent_stack import context, providers


def test_adaptive_summary_keeps_only_topics_and_whole_turns():
    history = [{"role": r, "content": text} for i in range(6)
               for r, text in (("user", f"订单{100+i}退款"), ("assistant", f"旧结论{i}"))]
    msgs, stats = context.build(history, context.empty(), "现在呢？")
    assert stats["topic_summary"] and stats["history_messages"] == 6
    assert "订单查询" in msgs[0]["content"] and "售后规则" in msgs[0]["content"]
    assert "100" not in str(msgs) and "旧结论0" not in str(msgs)
    assert msgs[-1]["content"] == "现在呢？"
    assert stats["estimated_tokens"] <= 6000 and stats["characters"] <= 12000
    for arm in ("history", "snapshot"):
        messages, meta = context.build(history, context.empty(), "现在呢？", strategy=arm)
        assert meta["history_messages"] == 12 and not meta["topic_summary"]
        assert ("会话任务数据" in str(messages)) == (arm == "snapshot")


def test_cjk_budget_and_whole_record_trimming():
    with pytest.raises(ValueError):
        context.build([], context.empty(), "问" * 501, token_budget=500)
    value = {"products": [{"id": i, "price": 123, "spec": "双层" * 80} for i in range(10)]}
    compact = json.loads(context.compact_tool_result(value, token_budget=550))
    assert compact["products_total"] == 10 and len(value["products"]) == 10
    assert 0 < len(compact["products"]) < 10 and compact["products"][0] == value["products"][0]
    with pytest.raises(ValueError):
        context.compact_tool_result({"evidence": [{"text":"条例"*5000}]})


def test_switch_category_invalidates_old_references_but_budget_survives():
    task = context.update(context.empty(), {"action":"update", "facts":{"category":"杯子","budget":"50元"}}, "50元杯子", "a")
    task = context.observe_products(task, [{"id":1,"name":"水杯"}])
    task = context.update(task, {"action":"update","facts":{"category":"耳机"}}, "换成耳机", "b")
    assert task["recent_products"] == [] and task["facts"]["budget"]["quote"] == "50元"


@pytest.mark.asyncio
async def test_flash_request_disables_thinking_for_all_tool_rounds(monkeypatch):
    original = httpx.AsyncClient
    def respond(request):
        assert json.loads(request.content)["thinking"] == {"type":"disabled"}
        return httpx.Response(200, json={"choices":[{"message":{"role":"assistant","content":"答"}}]})
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    await providers.complete("deepseek", [], [{"type":"function"}], config={
        "key":"example", "model":"deepseek-flash", "url":"https://model.example"})


def test_run_observations_are_optional_scoped_and_redacted():
    from shop_agent_stack.run_metrics import measure, annotate
    state = {"status":"COMPLETED"}
    with measure({"provider":"deepseek","id":"a"}, {"model":"deepseek-flash",
            "url":"https://api.deepseek.com","key":"never-emit"}, "ab"*16):
        assert annotate("b", "state", state) == state
        assert annotate("a", "usage", {"usage_known":False}) == {"usage_known":False}
        usage = annotate("a","usage",{"usage_known":True,"reported_tokens":200,"completion_tokens":20})
        assert usage["reference_cost_micros_cny"] == 520
        annotate("a","assistant_delta",{"text":"only-timing"})
        result = annotate("a","state",state)
        assert result["run_ms"] >= result["first_text_ms"] >= 0
        assert result["trace_id"] == "ab"*16 and "only-timing" not in str(result) and "never-emit" not in str(result)
    assert annotate("a","state",state) == state
