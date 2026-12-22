import asyncio
from types import SimpleNamespace
import pytest
from shop_agent_stack import local_shop, tools
from shop_agent_stack.catalog import with_snapshot


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_RECALL", "true")
    state = SimpleNamespace(
        task={}, events={}, running=True, calls=[], stale=False, stop=False
    )

    def row(i, name, color, price):
        return with_snapshot(
            dict(
                id=i,
                evidence_id=f"G{i}",
                name=name,
                price=35,
                skus=[
                    dict(
                        id=i + 50,
                        price=price,
                        available_stock=2,
                        sp_data=[dict(key="颜色", value=color)] if color else [],
                    )
                ],
            )
        )

    state.rows = {
        1: row(1, "笔立 金属笔筒", "奶油白", 35),
        2: row(2, "拾光 绒面首饰盘", None, 45),
    }

    async def read(_, name, args):
        state.calls.append(name)
        if name == "search_products":
            return dict(products=list(state.rows.values()))
        if name == "compare_products":
            return dict(products=[state.rows[k] for k in args["product_ids"]])
        assert name == "get_product"
        p = state.rows[args["product_id"]]
        if state.stop:
            state.running = False
        return dict(product=with_snapshot(dict(p, price=99)) if state.stale else p)

    monkeypatch.setattr(tools, "call", read)

    def finish(_, __, task, *args, publications):
        state.events.update(publications)
        state.task = task

    state.finish_task = finish
    state.emit = lambda _, name, data: state.events.update({name: data})
    state.run_status = lambda *_: "RUNNING" if state.running else "STOPPED"
    state.interrupted_shopping = lambda *_: None

    async def run(text):
        state.events.clear()
        state.calls.clear()
        await local_shop.execute(
            state,
            dict(id=1, input=text),
            1,
            state.task,
            None,
            list(local_shop.READS),
            None,
        )
        assert len(state.calls) <= 5
        return state.events

    state.run = run
    return state


pytestmark = pytest.mark.asyncio


async def test_conflict_no_card(shop):
    e = await shop.run("只要黑色的金属笔筒")
    assert "product_sources" not in e
    assert e["constraint_check"]["outcome"] == "conflict"
    assert not shop.task["recent_products"]


async def test_unknown_asks_once(shop):
    e = await shop.run("只要黑色的绒面首饰盘")
    assert "product_sources" not in e
    assert e["constraint_check"]["outcome"] == "unknown"
    assert e["assistant"]["text"].count("？") == 1


async def test_updated_constraint_wins(shop):
    await shop.run("只要黑色的金属笔筒")
    e = await shop.run("改成奶油白")
    assert e["product_sources"]["products"][0]["id"] == 1
    assert "product_sources" not in await shop.run("改成黑色")
    assert "product_sources" in await shop.run("本次颜色不限")


async def test_stopped_run_preserves_task(shop):
    await shop.run("只要奶油白的金属笔筒")
    old = repr(shop.task)
    shop.stop = True
    with pytest.raises(asyncio.CancelledError):
        await shop.run("改成黑色")
    assert repr(shop.task) == old and "product_sources" not in shop.events


async def test_stale_candidate_not_published(shop):
    shop.stale = True
    with pytest.raises(ValueError):
        await shop.run("只要奶油白的金属笔筒")
    assert "product_sources" not in shop.events


async def test_pair(shop):
    e = await shop.run("金属笔筒和绒面首饰盘合计不超过79.99元")
    assert "product_sources" not in e and "0.01" in e["assistant"]["text"]
    assert len(shop.calls) == 5
    assert "product_sources" in await shop.run("金属笔筒和绒面首饰盘两件合计80元")
    assert "product_sources" not in await shop.run("比较黑色的金属笔筒和绒面首饰盘")


async def test_sku_price_and_quantity(shop):
    p = shop.rows[1]
    shop.rows[1] = with_snapshot(dict(p, skus=[dict(p["skus"][0], price=36)]))
    assert "product_sources" not in await shop.run("金属笔筒预算35元")
    assert "product_sources" not in await shop.run("两件金属笔筒合计70元")
    e = await shop.run("两件金属笔筒合计72元")
    assert "product_sources" in e and "72.00" in e["assistant"]["text"]


async def test_block_and_switch(shop, monkeypatch):
    for q in ["请下单黑色的金属笔筒", "电话13800138000只要黑色金属笔筒"]:
        assert "product_sources" not in await shop.run(q)
        assert not shop.calls
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "false")
    assert "product_sources" not in await shop.run("只要奶油白的金属笔筒")


@pytest.mark.parametrize(
    "q",
    [
        "金属笔筒不能要奶油白",
        "两件金属笔筒不超过35元",
        "塑料笔筒",
        "十一件金属笔筒",
        "笔筒必须是塑料的",
        "别给我奶油白的笔筒",
        "不要给我奶油白的金属笔筒",
    ],
)
async def test_ambiguous_or_incompatible_never_published(shop, q):
    assert "product_sources" not in await shop.run(q)


async def test_named_revision_preserves_previous_budget(shop):
    await shop.run("金属笔筒预算20元")
    e = await shop.run("金属笔筒改成奶油白")
    assert "product_sources" not in e and "15.00" in e["assistant"]["text"]


@pytest.mark.parametrize(
    "q",
    [
        "金属笔筒和绒面首饰盘，都不要奶油白",
        "金属笔筒和绒面首饰盘，第一款只要浅灰色",
        "金属笔筒和绒面首饰盘，各两件，合计130元",
        "买十一件金属笔筒，总预算100元",
    ],
)
async def test_postposed_scope(shop, q):
    shop.rows[2] = with_snapshot(
        dict(shop.rows[2], sub_title="20 × 15 cm，浅灰色，分格")
    )
    assert "product_sources" not in await shop.run(q)


async def test_count_change_requires_unambiguous_price(shop):
    await shop.run("金属笔筒预算35元")
    assert "product_sources" not in await shop.run("两件")


@pytest.mark.parametrize(
    "q",
    [
        "不能是35元的金属笔筒",
        "不能是高10厘米的金属笔筒",
        "只要高10厘米的金属笔筒，不能有钢",
    ],
)
async def test_residual_negation(shop, q):
    shop.rows[1] = with_snapshot(dict(shop.rows[1], sub_title="高10厘米"))
    assert "product_sources" not in await shop.run(q)


async def test_clarify_budget_scope(shop):
    assert (
        "每件" in (await shop.run("金属笔筒和绒面首饰盘预算80元"))["assistant"]["text"]
    )
    assert not shop.calls


async def test_legacy_with_real_sku_rechecks_price(shop, monkeypatch):
    monkeypatch.delenv("SHOP_AGENT_STACK_PRODUCT_RECALL")
    p = shop.rows[1]
    shop.rows[1] = with_snapshot(
        dict(p, name="远山 不锈钢保温杯", skus=[dict(p["skus"][0], price=36)])
    )
    assert "product_sources" not in await shop.run("保温杯预算35元")


@pytest.mark.parametrize(
    "q",
    [
        "金属笔筒和绒面首饰盘，每款两件，合计130元",
        "金属笔筒和绒面首饰盘，分别两件，合计130元",
        "三套金属笔筒总预算50元",
        "金属笔筒，必须是实木的",
        "金属笔筒和绒面首饰盘，都排除奶油白",
    ],
)
async def test_unclear_scope_never_best_effort(shop, q):
    shop.rows[2] = with_snapshot(dict(shop.rows[2], sub_title="浅灰色"))
    assert "product_sources" not in await shop.run(q)


@pytest.mark.parametrize("q", ["笔筒改成奶油白", "笔立金属笔筒改成奶油白"])
async def test_alias_revisions(shop, q):
    await shop.run("金属笔筒预算20元")
    assert "product_sources" not in await shop.run(q)


@pytest.mark.parametrize("q", ["玻璃保温杯", "陶瓷保温杯"])
async def test_material_prefix(shop, q):
    shop.rows[1] = with_snapshot(
        dict(shop.rows[1], name="远山 不锈钢保温杯", detail_desc="材质：不锈钢")
    )
    assert "product_sources" not in await shop.run(q)


@pytest.mark.parametrize("color,cards", [("奶油白", True), ("黑色", False)])
async def test_comparison_skill_uses_same_gate(shop, color, cards):
    from shop_agent_stack import runtime

    text = f"比较{color}的金属笔筒和绒面首饰盘"
    definitions = [{"function": {"name": name}} for name in local_shop.READS]
    await runtime._execute_skill(
        shop, {"id": 1, "input": text}, 1, None, definitions, {}, [], True, None
    )
    assert ("product_sources" in shop.events) == cards
    assert len(shop.calls) == 5


async def test_generation_changed_after_live_read(shop, monkeypatch):
    from shop_agent_stack import product_recall as r

    old = shop.run_status

    def check(*args):
        if len(shop.calls) == 2:
            monkeypatch.setattr(r, "catalogue", lambda: (r.TITLES, "b" * 64))
        return old(*args)

    shop.run_status = check
    with pytest.raises(ValueError):
        await shop.run("只要奶油白的金属笔筒")
    assert "product_sources" not in shop.events


async def test_comparison_constraint_detection():
    from shop_agent_stack import product_comparison

    assert product_comparison.requires_verification("比较黑色的金属笔筒和绒面首饰盘")
    assert not product_comparison.requires_verification(
        "对比这三款杯子的容量、标价和材质。"
    )


@pytest.mark.parametrize(
    "scope",
    [
        "都必须是浅灰色",
        "两款只要浅灰色",
        "均不要奶油白",
        "只要浅灰色",
        "高度至少11厘米",
    ],
)
async def test_ambiguous_shared_suffix(shop, scope):
    shop.rows[2] = with_snapshot(
        dict(shop.rows[2], sub_title="20 × 15 × 12 cm，浅灰色，分格")
    )
    assert "product_sources" not in await shop.run("金属笔筒和绒面首饰盘，" + scope)


async def test_total_count_does_not_replace_individual_quantity(shop):
    assert "product_sources" not in await shop.run(
        "金属笔筒两件和绒面首饰盘两件合计120元"
    )


@pytest.mark.parametrize(
    "text", ["比较金属笔筒和绒面首饰盘，每款三件", "比较三件金属笔筒和三件绒面首饰盘"]
)
async def test_comparison_quantity_requires_stock(shop, text):
    from shop_agent_stack import product_comparison

    assert product_comparison.requires_verification(text)
    assert "product_sources" not in await shop.run(text)


@pytest.mark.parametrize(
    "scope,show",
    [
        ("合计不超过117.99元", False),
        ("合计不超过118元", True),
        ("每件不超过117.99元", True),
    ],
    ids=["cent-over", "on-cap", "unit-cap"],
)
async def test_shape_with_two_readbacks_and_exact_cents(shop, scope, show):
    for i, title, price in ((1, "晚安 立体遮光眼罩", 39), (2, "旅枕 U 形旅行枕", 79)):
        p = shop.rows[i]
        shop.rows[i] = with_snapshot(
            dict(p, name=title, price=price, skus=[dict(p["skus"][0], price=price)])
        )
    events = await shop.run("立体遮光眼罩搭配U 形旅行枕，" + scope)
    answer = events["assistant"]["text"]
    assert events["constraint_check"]["references"] == ["G1", "G2"]
    assert "#51" in answer and "#52" in answer and "合计 118.00 元" in answer
    if show:
        assert [s["sku_id"] for s in events["product_sources"]["selection"]] == [51, 52]
    else:
        assert "product_sources" not in events
        receipt = events["budget_check"]
        assert [r["evidence_id"] for r in receipt["items"]] == ["G1", "G2"]
        assert (receipt["total"], receipt["cap"], receipt["excess"]) == (
            "118.00",
            "117.99",
            "0.01",
        )
