"""Comparison selection is untrusted. Facts and presentation belong to the host."""
import json

import pytest

from shop_agent_stack import context, runtime, skills, tools
from shop_agent_stack.catalog import with_snapshot
from test_runtime import setup_runtime


def _item(pid, size, price):
    return with_snapshot({"id": pid, "name": f"演示杯{pid}", "evidence_id": f"G{pid}",
                          "price": price, "sub_title": size, "detail_desc": "材质：玻璃\n养护：不可加热",
                          "skus": [{"available_stock": 2}]})


PRODUCTS = [_item(1, "500 mL", 90), _item(2, "1.2 L", 100), _item(3, "380 毫升", 25)]


def _tool(name, **args):
    return {"id": name, "function": {"name": name, "arguments": json.dumps(args)}}


def _start(tmp_path, monkeypatch, *, with_prior=False):
    store, rid = setup_runtime(tmp_path, monkeypatch)
    sid = store.run(rid, 1)["session_id"]
    store.state(rid, "RUNNING")
    task = context.observe_products(context.empty(), PRODUCTS) if with_prior else context.empty()
    store.finish_task(rid, 1, task, "COMPLETED", "")
    rid, _ = store.create_run(sid, 1, "compare", "对比这三款杯子的容量、标价和材质。", "fixture")
    return store, store.run(rid, 1)


@pytest.mark.parametrize("question, expected", [
    ("比较一下这两个杯子", True), ("两款耳机有什么区别？", True),
    ("杯子和茶壶哪个容量更大？", True), ("找比较便宜的杯子", False),
    ("对比一下两个订单的售后规则", False),
])
def test_comparison_is_read_only_and_preserves_general_mixed_requests(question, expected):
    assert skills.comparison_requested(question) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("with_prior", [False, True])
async def test_verifies_observed_ids_and_renders_fresh_facts(tmp_path, monkeypatch, with_prior):
    store, run = _start(tmp_path, monkeypatch, with_prior=with_prior)
    calls = []
    draft = "草稿销售价只要一元"

    async def model(provider, messages, definitions, **kw):
        assert {t["function"]["name"] for t in definitions} == {"search_products", "compare_products"}
        assert kw["on_delta"] is None
        request = (_tool("compare_products", product_ids=[1, 2, 3]) if calls or with_prior
                   else _tool("search_products", query="杯"))
        return {"role": "assistant", "content": draft, "tool_calls": [request]}, {"total_tokens": 21}

    async def call(session, name, args):
        calls.append(name)
        assert not any(e["kind"] in ("assistant", "assistant_delta", "product_sources")
                       for e in store.events(run["id"]))
        if name == "get_product":
            return {"product": PRODUCTS[args["product_id"] - 1]}
        assert name in {"search_products", "compare_products"}
        return {"products": PRODUCTS}

    monkeypatch.setattr(runtime.providers, "complete", model)
    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(run["id"])
    assert calls == ([] if with_prior else ["search_products"]) + ["compare_products"] + ["get_product"] * 3
    assert events[-1]["data"]["status"] == "COMPLETED"
    assert draft not in str(events)
    assert not any(e["kind"] in ("assistant_delta", "preview", "operation") for e in events)
    text = next(e["data"]["text"] for e in events if e["kind"] == "assistant")
    assert text.index("[G2]") < text.index("[G1]") < text.index("[G3]")
    assert "不可加热" in text and "标价最低的是演示杯3" in text
    assert next(e["data"] for e in events if e["kind"] == "status")["skill"] == "product_comparison"
    refs = store.task_context(run["session_id"], 1)["recent_products"]
    assert len(refs) == 3 and all(set(ref) == {"id", "name"} for ref in refs)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["guessed", "duplicate", "preview", "excess", "bad_order", "stale", "changed", "no_lookup"])
async def test_no_unauthorised_tool_or_stale_partial_comparison(tmp_path, monkeypatch, fault):
    store, run = _start(tmp_path, monkeypatch, with_prior=fault != "guessed")
    calls = []

    async def model(*args, **kwargs):
        batch = [_tool("compare_products", product_ids=[1, 1] if fault == "duplicate" else [1, 2, 3])]
        if fault == "preview":
            batch.append(_tool("preview_after_sale"))
        if fault == "excess":
            batch = [_tool("search_products", query="杯")] * 4
        if fault == "no_lookup":
            batch = []
        return {"role": "assistant", "tool_calls": batch, "content": "错误草稿一元"}, {}

    async def call(session, name, args):
        calls.append(name)
        assert name in {"compare_products", "get_product"}
        if name == "compare_products":
            if fault == "bad_order":
                return {"products": list(reversed(PRODUCTS))}
            if fault == "stale":
                return {"products": [dict(PRODUCTS[0], price=0), *PRODUCTS[1:]]}
            return {"products": PRODUCTS}
        item = PRODUCTS[args["product_id"] - 1]
        if fault == "changed" and item["id"] == 3:
            item = with_snapshot(dict(item, price=37))
        return {"product": item}

    monkeypatch.setattr(runtime.providers, "complete", model)
    monkeypatch.setattr(tools, "call", call)
    await runtime.execute(store, run, 1, "synthetic-grant")
    events = store.events(run["id"])
    assert events[-1]["data"]["status"] == ("COMPLETED" if fault == "no_lookup" else "FAILED")
    assert not any(e["kind"] in ("product_sources", "assistant_delta", "preview", "operation") for e in events)
    assert "错误草稿" not in str(events)
    if fault not in {"bad_order", "changed", "stale"}:
        assert not calls
    if fault == "no_lookup":
        assert "请明确" in str(events)
