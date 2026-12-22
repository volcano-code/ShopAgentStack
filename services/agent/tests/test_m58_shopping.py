"""New synthetic cases, real runtime, stand-in transport only."""

import pytest
from uuid import uuid4
from shop_agent_stack import providers, tools, runtime, local_planner
from shop_agent_stack.catalog import with_snapshot
from test_runtime import setup_runtime


@pytest.fixture
def desk(tmp_path, monkeypatch):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_PLANNER", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_SHOPPING", "true")
    log = []
    rows = [
        with_snapshot(
            dict(
                name=n,
                id=i,
                evidence_id=f"G{i}",
                price=p,
                skus=[dict(available_stock=2)],
            )
        )
        for i, (n, p) in enumerate(
            [
                ("轻衡 厨房电子秤", 89.0),
                ("轻点 无线鼠标", 89.0),
                ("方寸 有线紧凑键盘", 169.0),
            ],
            1,
        )
    ]

    async def call(session, name, args):
        log.append(name)
        if name == "search_products":
            return dict(products=[p for p in rows if args["query"] in p["name"]])
        if name == "get_product":
            return dict(product=rows[args["product_id"] - 1])
        if name == "compare_products":
            return dict(products=[rows[i - 1] for i in args["product_ids"]])
        pytest.fail("unexpected tool")

    monkeypatch.setattr(tools, "call", call)

    async def turn(q):
        rid, _ = store.create_run(sid, 1, str(uuid4()), q, "local_shop")
        await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant")
        run = store.run(rid, 1)
        assert not any(e["kind"] in ("operation", "preview") for e in run["events"])
        return run["status"], {e["kind"]: e["data"] for e in run["events"]}

    return turn, log, rows


def test_separate_enablement(desk, monkeypatch):
    def available():
        return any(p["id"] == "local_shop" for p in providers.public_providers())

    assert available()
    for flag in ("LOCAL_SHOPPING", "LOCAL_PLANNER", "ENABLE_TEST_PROVIDER"):
        with monkeypatch.context() as m:
            m.delenv("SHOP_AGENT_STACK_" + flag)
            assert not available()


@pytest.mark.asyncio
async def test_direct_compare_and_ambiguous_followup(desk):
    turn, log, _ = desk
    status, data = await turn("对比无线鼠标和紧凑键盘")
    assert status == "COMPLETED" and len(data["product_sources"]["products"]) == 2
    assert "usage" not in data and len(log) == 5
    status, data = await turn("刚才那款什么价格？")
    assert status == "COMPLETED" and "product_sources" not in data and len(log) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "找一台家用烘干机",
        "请帮我下单鼠标",
        "退掉键盘",
        "想要鼠标和烤箱",
        "不买键盘了，改成投影仪",
        "我想买80到100元的键盘",
        "两个都想要",
        "鼠标多少钱，订单号123456",
    ],
)
async def test_not_supported_is_zero_calls(desk, question):
    turn, log, _ = desk
    status, data = await turn(question)
    assert (
        status == "COMPLETED"
        and "product_sources" not in data
        and not log
        and "usage" not in data
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["F", "M", "?", "F,A", "F extra", "F,F"])
async def test_verified_use_and_unrelated_proposals(desk, monkeypatch, choice):
    turn, log, _ = desk

    async def request(body):
        assert "PRIVATE" not in str(body)
        return dict(
            model="base",
            choices=[
                dict(
                    message=dict(role="assistant", content=choice), finish_reason="stop"
                )
            ],
            usage=dict(prompt_tokens=12, completion_tokens=2, total_tokens=14),
        )

    monkeypatch.setattr(local_planner, "request", request)
    status, data = await turn("PRIVATE 烘焙需要称重")
    assert data["usage"]["reported_tokens"] == 14
    if choice == "F":
        assert (
            status == "COMPLETED"
            and "[G1]" in data["assistant"]["text"]
            and len(log) == 2
        )
    else:
        assert not log and "product_sources" not in data and "PRIVATE" not in str(data)


@pytest.mark.asyncio
async def test_recheck_price_and_stop_when_stale(desk, monkeypatch):
    turn, log, rows = desk
    status, data = await turn("选一款无线鼠标")
    assert "product_sources" in data
    status, data = await turn("刚才那件预算只有40元")
    assert "超出" in data["assistant"]["text"] and "product_sources" not in data
    original = tools.call

    async def changed(s, n, args):
        if n == "get_product":
            return {"product": with_snapshot(dict(rows[1], price=799.0))}
        return await original(s, n, args)

    monkeypatch.setattr(tools, "call", changed)
    status, data = await turn("无线鼠标多少钱")
    assert (
        status == "FAILED" and "assistant" not in data and "product_sources" not in data
    )


@pytest.mark.parametrize(
    "condition",
    ["same", "expired", "other", "cancelled", "superseded", "broken", "wrong_menu"],
)
def test_recovery_is_for_one_owned_interrupted_run_only(tmp_path, condition):
    from shop_agent_stack.store import Store
    from shop_agent_stack.local_shop import VERSION

    path = str(tmp_path / "recovery.db")
    store = Store(path)
    sid = store.new_session(1)["id"]

    def run(question):
        return store.create_run(sid, 1, str(uuid4()), question, "local_shop")[0]

    first = run("烘焙称重")
    store.state(first, "RUNNING")
    store.emit(
        first,
        "shopping",
        dict(
            route="model",
            menu=VERSION if condition != "wrong_menu" else "mismatch",
            indices=[5],
        ),
    )
    if condition == "cancelled":
        store.state(first, "STOPPED")
    if condition == "expired":
        with store.db() as db:
            db.execute("UPDATE runs SET created=created-400")
    if condition == "broken":
        with store.db() as db:
            db.execute("UPDATE events SET payload='bad data' WHERE kind='shopping'")
    store = Store(path)
    if condition == "superseded":
        store.state(run("别的内容"), "COMPLETED")
    rid = run("问题已变" if condition == "other" else "烘焙称重")
    store.state(rid, "RUNNING")
    assert store.interrupted_shopping(rid, 2, VERSION) == []
    assert store.interrupted_shopping(rid, 1, VERSION) == (
        [5] if condition == "same" else []
    )


@pytest.mark.parametrize("text", ["对比一下无线鼠标和键盘", "无线鼠标还有吗"])
def test_filler_words_do_not_add_phantom_items(text):
    from shop_agent_stack.local_shop import plan

    assert plan(text, [])[0] == "literal"


@pytest.mark.parametrize(
    "text",
    [
        "想要无线鼠标垫",
        "找个保温杯套",
        "键盘膜",
        "请找和电脑搭配的鼠标和投影仪",
        "帮我找键盘、鼠标、杯刷",
        "无线鼠标不买了",
        "把无线鼠标加入购物车",
    ],
)
def test_accessory_or_write_request_does_not_select_base_product(text):
    from shop_agent_stack.local_shop import plan

    assert plan(text, [])[0] == "clarify"


@pytest.mark.asyncio
async def test_no_stock_does_not_publish_a_price(desk):
    turn, log, rows = desk
    rows[1] = with_snapshot(dict(rows[1], skus=[dict(available_stock=0)]))
    status, data = await turn("看一下鼠标")
    assert status == "COMPLETED" and log == ["search_products"]
    assert "product_sources" not in data and "89" not in data["assistant"]["text"]


@pytest.mark.asyncio
async def test_local_outage_never_becomes_another_provider(desk, monkeypatch):
    turn, log, _ = desk

    async def unavailable(*args):
        raise OSError("PRIVATE")

    monkeypatch.setattr(local_planner, "request", unavailable)
    status, data = await turn("准备做饼干，需要称量")
    assert status == "FAILED" and not log and "assistant" not in data
    assert not data["usage"]["usage_known"] and "PRIVATE" not in str(data)


@pytest.mark.asyncio
async def test_unknown_transport_input_is_never_sent(desk, monkeypatch):
    from shop_agent_stack import local_shop

    async def forbidden(*args):
        pytest.fail("unapproved hint")

    monkeypatch.setattr(local_planner, "request", forbidden)
    with pytest.raises(ValueError):
        await local_shop.complete(("明文会话",), [], 16)
