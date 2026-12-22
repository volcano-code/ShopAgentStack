"""No service or provider calls. Check fixture search and host-selected evidence."""
import json

import pytest

from shop_agent_stack import context, shopping_fixture


def recommend(text, *, facts=None, defaults=None, materials=None):
    task = context.empty()
    task["facts"] = {k: {"quote": v} for k,v in (facts or {}).items()}
    messages, _ = context.build([], task, text, shopping=defaults)
    messages.insert(0, {"role": "system", "content": "material avoid_material"})
    if materials is not None:
        rows = [{"name": m+"杯", "detail_desc": "材质："+m, "evidence_id": f"G{i}"}
                for i,m in enumerate(materials,1)]
        messages.append({"role":"tool", "content":json.dumps({"products":rows})})
    answer, _ = shopping_fixture.recommend(messages)
    if "tool_calls" in answer:
        call = answer["tool_calls"][0]["function"]
        assert call["name"] == "search_products"
        return json.loads(call["arguments"])
    return answer["content"]


@pytest.mark.parametrize("avoid", ["避免塑料", "不考虑塑料", "不太喜欢塑料", "尽量不选塑料"])
def test_negative_material_beats_account(avoid):
    result = recommend("帮我买个水杯，"+avoid, defaults={"material":"塑料"}, materials=["聚丙烯", "陶瓷"])
    assert "[G2]" in result


def test_task_and_current_outrank_default():
    task = {"category":"水杯", "budget":"50元", "requirements":"避开塑料"}
    defaults = {"material":"塑料", "category":"台灯"}
    assert recommend("推荐一下", facts=task, defaults=defaults) == {"query":"杯", "max_price":50}
    assert recommend("推荐一款耳机，预算改为100", facts=task, defaults=defaults) == {
        "query":"耳机", "max_price":100}
    assert "[G2]" in recommend("推荐一下", facts=task, defaults=defaults, materials=["塑料", "陶瓷"])
    assert "[G1]" in recommend("这次推荐塑料水杯", facts=task, materials=["塑料", "陶瓷"])


def test_unmatched_or_missing_data():
    assert "请说明" in recommend("帮我买一个")
    assert "没有找到" in recommend("推荐一个水杯", materials=[])
    answer = recommend("推荐水杯，避免塑料", materials=["PP"])
    assert "暂不推荐" in answer and "[G1]" in answer
    assert recommend("推荐一款水杯，预算不超过 80 元") == {"query":"杯", "max_price":80}


def test_unsupported_new_category_does_not_search_previous_one():
    assert "请说明" in recommend("这次帮我选购雨伞", facts={"category":"水杯"})
    assert recommend("搜索水杯，最多 80 元") == {"query":"杯", "max_price":80}


def test_aliases_and_accessories_must_not_outrank_requested_product():
    def choose(text, rows):
        messages, _ = context.build([], context.empty(), text,
                                    shopping={"material":"不锈钢", "avoid_material":"塑料"})
        messages.insert(0, {"role":"system","content":"material avoid_material"})
        messages.append({"role":"tool","content":json.dumps({"products":[
            {"name":name, "evidence_id":f"G{i}", "detail_desc":"材质："+material}
            for i,(name,material) in enumerate(rows,1)]})})
        response,_=shopping_fixture.recommend(messages)
        return response["content"]
    reply=choose("推荐一款水杯", [("滤茶壶","玻璃、不锈钢"), ("杯刷","不锈钢"),
                              ("保温杯","不锈钢、PP"), ("马克杯","陶瓷")])
    assert "[G4]" in reply and "未找到完全匹配" in reply
    reply=choose("推荐一款耳机", [("耳机支架","不锈钢")])
    assert "暂不推荐" in reply and "[G1]" in reply
