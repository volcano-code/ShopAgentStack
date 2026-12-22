import pytest


def test_restrict_choices_to_one_or_two_different_catalog_items():
    from shop_agent_stack.semantic_selection import decode

    assert decode("A,C", 3) == [0, 2]
    assert decode("?", 3) == []
    for s in ("A,A", "ABC", "D", "订单", "A,B,C", "B:89", "Z"):
        with pytest.raises(ValueError):
            decode(s, 3)


def test_literal_only_handles_unambiguous_mentions_and_recent_scope():
    from shop_agent_stack.semantic_selection import literal

    names = ["木作 榉木切菜板", "屏立 桌面支架", "立靠 户外支架"]
    assert literal("要切菜板", names, []) == [0]
    assert literal("支架", names, []) == []
    assert literal("刚才那款还有吗", names, [1]) == [1]
    assert literal("刚才那款还有吗", names, [1, 2]) == []


@pytest.mark.asyncio
async def test_price_and_readback_apply_after_proposal():
    from shop_agent_stack.semantic_selection import fulfill
    from scripts.m53_replay import Commerce

    c = Commerce("base", legacy=True)

    async def call(name, args):
        return await c.call(None, name, args)

    names = ["轻点 无线鼠标", "方寸 有线紧凑键盘"]
    assert (await fulfill("预算80元", [0], names, call))[0] == "over_budget"
    assert [name for name, _ in c.reads] == ["search_products", "get_product"]
    c = Commerce("base", legacy=True)
    status, items, answer = await fulfill("对比", [0, 1], names, call)
    assert (
        status == "compare"
        and items == [0, 1]
        and "[G10051]" in answer
        and "[G10052]" in answer
    )
    assert sum(t == "get_product" for t, _ in c.reads) == 2
    assert (await fulfill("看看", [], names, call))[0] == "clarify"


def test_heldout_is_distinct_and_metric_cannot_hide_missing_turns():
    from experiments.m57.study import cases, aggregate

    tasks = cases("held")
    assert len(tasks) >= 30 and len(set(q for case in tasks for q, _ in case)) == sum(
        map(len, tasks)
    )
    with pytest.raises(ValueError):
        aggregate([], tasks)


def test_repeated_reference_is_one_source():
    from experiments.m57.study import sources

    assert sources("商品 [G10052] 和 [G10051]。最低价 [G10051]。") == [51, 52]
