"""Business-level checks with a synthetic catalogue and real run state machine."""

import pytest
import test_m58_shopping as m58

desk = m58.desk


@pytest.mark.asyncio
async def test_mixed_needs_require_both_evidenced_products(desk):
    turn, log, _ = desk
    status, data = await turn("一个要无线鼠标，另一个用来称面粉，分开选")
    assert status == "COMPLETED"
    assert [p["id"] for p in data["product_sources"]["products"]] == [2, 1]
    assert log == ["search_products"] * 2 + ["compare_products"] + ["get_product"] * 2
    assert "[G2]" in data["assistant"]["text"] and "[G1]" in data["assistant"]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "无线鼠标再配一台碎纸机",
        "各来一件，键盘和蓝牙音箱",
        "先看电子秤，另一个我还没定",
        "键盘搭配鼠标再加一个电子秤",
        "鼠标先不要了，改看无线鼠标",
        "别买键盘，也不要鼠标",
        "键盘算了",
        "看看鼠标的保护壳",
        "我想买电子秤电池",
        "鼠标和键盘合计预算200元",
        "鼠标和键盘预算200元",
        "两样办公用品，先看键盘",
        "帮忙付款买一只鼠标",
        "无线鼠标不要超过-10元",
    ],
)
async def test_unresolved_or_excluded_never_parts_out_a_set(desk, query):
    turn, log, _ = desk
    status, data = await turn(query)
    assert status == "COMPLETED" and not log
    assert "product_sources" not in data and "usage" not in data
    assert data["shopping"]["route"] == "clarify"


@pytest.mark.asyncio
async def test_topic_switch_excludes_previous_on_next_turn(desk):
    turn, log, _ = desk
    await turn("我先了解紧凑键盘")
    status, data = await turn("键盘先不考虑了，换成无线鼠标")
    assert status == "COMPLETED" and [
        p["id"] for p in data["product_sources"]["products"]
    ] == [2]
    assert len(log) == 4
    _, data = await turn("那款现在多少钱")
    assert (
        "[G2]" in data["assistant"]["text"] and "[G3]" not in data["assistant"]["text"]
    )


@pytest.mark.asyncio
async def test_price_evidence_is_not_a_recommendation_or_memory(desk):
    turn, log, _ = desk
    status, data = await turn("键盘与鼠标每件限价100元")
    assert status == "COMPLETED" and "product_sources" not in data
    assert len(log) == 5
    answer = data["assistant"]["text"]
    assert all(s in answer for s in ["键盘", "169.00", "100.00", "69.00", "[G3]"])
    assert "[G2]" not in answer
    assert data["budget_check"]["items"][0]["evidence_id"] == "G3"
    assert data["budget_check"]["items"][0]["excess"] == "69.00"
    _, data = await turn("它的价格")
    assert "product_sources" not in data and len(log) == 5


@pytest.mark.asyncio
async def test_exact_cap_and_one_cent_difference(desk):
    turn, _, _ = desk
    _, data = await turn("鼠标上限89元")
    assert "product_sources" in data and "budget_check" not in data
    _, data = await turn("它的预算改为88.99元")
    assert "product_sources" not in data and "0.01" in data["assistant"]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query", ["鼠标与键盘分别多少钱", "键盘和鼠标每件不要超过200元"]
)
async def test_each_is_not_a_negation(desk, query):
    turn, _, _ = desk
    _, data = await turn(query)
    assert len(data["product_sources"]["products"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "键盘，再给我一个打印机",
        "不需要鼠标和键盘，改看键盘",
        "不看鼠标改成键盘，鼠标也要",
        "不是鼠标，是鼠标",
        "键盘鼠标加一台打印机",
        "我想看办公椅，顺便看键盘",
        "电子秤换成键盘不要鼠标",
    ],
)
async def test_extra_request_or_contradiction_is_not_ignored(desk, query):
    turn, log, _ = desk
    _, data = await turn(query)
    assert "product_sources" not in data and not log


def test_model_proposal_cannot_change_cardinality_or_category():
    from shop_agent_stack.shopping_decision import Decision

    d = Decision("constraints", (5, 12))
    assert d.accepts([12, 5])
    for ids in ([5], [12, 12], [5, 11], [5, 12, 13], [5, True], []):
        assert not d.accepts(ids)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query", ["分别选一件鼠标和键盘", "请分别给我一个键盘和一个鼠标"]
)
async def test_distribution_marker_does_not_hide_a_pair(desk, query):
    turn, _, _ = desk
    _, data = await turn(query)
    assert len(data["product_sources"]["products"]) == 2


@pytest.mark.asyncio
async def test_explicit_negative_is_still_rejected(desk):
    turn, log, _ = desk
    _, data = await turn("别选无线鼠标")
    assert data["shopping"]["route"] == "clarify" and not log
