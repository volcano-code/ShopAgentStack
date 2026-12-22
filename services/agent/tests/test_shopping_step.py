from copy import deepcopy
from types import SimpleNamespace
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from shop_agent_stack import runtime, tools, local_shop
from shop_agent_stack.store import Store
from shop_agent_stack.catalog import with_snapshot
from test_task_plan import START


@pytest.fixture(params=("fixed", "dynamic"))
def shop(request, tmp_path, monkeypatch):
    for k in (
        "LOCAL_PLANNER",
        "LOCAL_SHOPPING",
        "PRODUCT_RECALL",
        "PRODUCT_CONSTRAINTS",
        "PRODUCT_BASKET",
        "ENABLE_TEST_PROVIDER",
    ):
        monkeypatch.setenv("SHOP_AGENT_STACK_" + k, "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_TASK_STRATEGY", request.param)
    path = str(tmp_path / "tasks.sqlite")
    state = SimpleNamespace(
        store=Store(path),
        path=path,
        calls=[],
        rows={},
        stale=False,
        strategy=request.param,
    )
    state.sid = state.store.new_session(2)["id"]
    for i, name, color, price in [
        (14, "晴雨 三折晴雨伞", "藏蓝色", 89),
        (32, "暮营 便携营地灯", "浅绿色", 139),
    ]:
        state.rows[i] = with_snapshot(
            dict(
                id=i,
                name=name,
                price=price,
                evidence_id=f"G{i}",
                skus=[
                    dict(
                        id=i + 7,
                        price=price,
                        available_stock=3,
                        sp_data=[dict(key="颜色", value=color)],
                    )
                ],
            )
        )

    async def listed():
        return SimpleNamespace(
            tools=[
                SimpleNamespace(name=n)
                for n in [*local_shop.READS, "submit_after_sale"]
            ]
        )

    @asynccontextmanager
    async def connect(_):
        yield SimpleNamespace(list_tools=listed)

    async def call(_, name, args):
        assert name in local_shop.READS
        state.calls.append(name)
        if name == "search_products":
            return dict(
                products=deepcopy(
                    [p for p in state.rows.values() if args["query"] in p["name"]]
                )
            )
        if name == "compare_products":
            return dict(products=deepcopy([state.rows[i] for i in args["product_ids"]]))
        p = state.rows[args["product_id"]]
        return dict(
            product=with_snapshot(dict(p, price=1)) if state.stale else deepcopy(p)
        )

    monkeypatch.setattr(tools, "connect", connect)
    monkeypatch.setattr(tools, "call", call)

    async def run(text):
        state.calls.clear()
        store = state.store
        rid, _ = store.create_run(state.sid, 2, str(uuid4()), text, "local_shop")
        await runtime.execute(store, store.run(rid, 2), 2, "test")
        result = store.run(rid, 2)
        assert len(state.calls) <= 5
        assert result["status"] == "COMPLETED", result
        return {e["kind"]: e["data"] for e in result["events"]}

    state.run = run
    return state


@pytest.mark.asyncio
async def test_amend_without_weakening_requirements(shop):
    events = await shop.run(START)
    assert "228.00" in events["assistant"]["text"]
    assert [s["sku_id"] for s in events["product_sources"]["selection"]] == [21, 39]
    revised = await shop.run("预算改为200元")
    assert [p["id"] for p in revised["product_sources"]["products"]] == [14]
    assert "舍弃可选" in revised["assistant"]["text"]
    both = await shop.run("两件都必需")
    assert "product_sources" not in both
    assert both["budget_check"]["excess"] == "28.00"
    assert both["task_progress"]["goal_version"] == 3
    assert (await shop.run("暂停任务"))["task_progress"]["status"] == "waiting"
    assert not shop.calls
    shop.store = Store(shop.path)
    again = await shop.run("继续任务")
    assert (
        again["task_progress"]["status"] == "resumed"
        and "28.00" in again["assistant"]["text"]
    )
    assert len(shop.calls) == 5
    assert (await shop.run("取消任务"))["task_progress"]["status"] == "cancelled"
    assert not shop.calls
    assert "请重新说明" in (await shop.run("继续任务"))["assistant"]["text"]
    assert not shop.calls


@pytest.mark.asyncio
async def test_fresh_price_stock_and_changed_snapshot(shop):
    await shop.run(START)
    old = shop.rows[14]
    shop.rows[14] = with_snapshot(
        dict(old, skus=[dict(old["skus"][0], available_stock=0)])
    )
    e = await shop.run("重新核验")
    assert "product_sources" not in e and "库存" in e["assistant"]["text"]
    assert len(shop.calls) == (2 if shop.strategy == "dynamic" else 5)
    shop.rows[14] = old
    shop.stale = True
    e = await shop.run("重新核验")
    assert "product_sources" not in e and "budget_check" not in e
    assert "变化" in e["assistant"]["text"]


@pytest.mark.asyncio
async def test_optional_missing_and_mandatory_missing(shop):
    shop.rows.pop(32)
    e = await shop.run(START)
    assert len(e["product_sources"]["products"]) == 1
    assert "舍弃可选" in e["assistant"]["text"]
    assert "product_sources" not in await shop.run("两件都必需")


@pytest.mark.asyncio
async def test_unaffordable_required_item_never_hidden_in_optional_total(shop):
    await shop.run(START)
    e = await shop.run("预算改为88.99元")
    assert e["budget_check"]["total"] == "89.00"
    assert e["budget_check"]["excess"] == "0.01" and "product_sources" not in e
    assert len(shop.calls) == (2 if shop.strategy == "dynamic" else 5)


@pytest.mark.asyncio
async def test_no_new_evidence_no_additional_replans(shop):
    await shop.run(START)
    await shop.run("预算改为200元")
    await shop.run("重新核验")
    assert shop.store.plan_context(shop.sid, 2)["replans"] == 1
    for price in (150, 170):
        row = shop.rows[32]
        shop.rows[32] = with_snapshot(
            dict(row, price=price, skus=[dict(row["skus"][0], price=price)])
        )
        e = await shop.run("重新核验")
    assert "product_sources" not in e and "多次变化" in e["assistant"]["text"]
    assert shop.store.plan_context(shop.sid, 2)["replans"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message", ["换成白色", "那件改为白色", "换成白色的晴雨伞", "改成白色"]
)
async def test_unsupported_edits_never_escape_task_budget(shop, message):
    row = shop.rows[14]
    shop.rows[14] = with_snapshot(
        dict(
            row,
            skus=row["skus"]
            + [
                dict(
                    id=121,
                    price=250,
                    available_stock=3,
                    sp_data=[dict(key="颜色", value="白色")],
                )
            ],
        )
    )
    await shop.run(START)
    await shop.run("预算改为200元")
    prior = shop.store.plan_context(shop.sid, 2)
    e = await shop.run(message)
    assert not shop.calls and "product_sources" not in e
    assert shop.store.plan_context(shop.sid, 2) == prior
    edit = await shop.run("第一件改为白色")
    assert edit["budget_check"]["excess"] == "50.00"


@pytest.mark.asyncio
async def test_ambiguous_edit_does_not_clear_a_pause(shop):
    await shop.run(START)
    await shop.run("先暂停")
    await shop.run("预算调到200元")
    assert not shop.calls
    assert shop.store.plan_context(shop.sid, 2)["status"] == "waiting"
    assert "228.00" in (await shop.run("继续任务"))["assistant"]["text"]
