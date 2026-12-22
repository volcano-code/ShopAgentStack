"""Independent examples, synthetic transport, real fixture and production Agent runtime."""

import pytest
from scripts.m53_replay import Commerce, execute
from shop_agent_stack.store import Store


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    store = Store(str(tmp_path / "case.db"))
    sid = store.new_session(1)["id"]

    async def turn(q, n=1):
        service = Commerce("base", legacy=True)
        terminal, events, answers, _ = await execute(
            store, sid, q, service, "legacy", n
        )
        assert not service.forbidden
        return terminal, service.reads, "".join(answers)

    return turn


@pytest.mark.asyncio
async def test_bounded_price_and_fresh_reference(ask):
    status, reads, answer = await ask("帮我看看110至140元的远山保温杯，规格是什么")
    assert status == "COMPLETED" and "[G10003]" in answer and "500 mL" in answer
    assert reads[0][1]["min_price"] == 110 and reads[0][1]["max_price"] == 140
    _, reads, answer = await ask("那款如果预算只有90元呢？", 2)
    assert reads[0][0] == "search_products" and "[G10003]" not in answer


@pytest.mark.asyncio
async def test_comparison_resolves_three_named_products(ask):
    _, reads, answer = await ask("比较一下晨白马克杯、轻途水瓶和远山保温杯的容量")
    assert (
        answer.index("[G10008]") < answer.index("[G10003]") < answer.index("[G10001]")
    )
    assert len(reads) <= 8


@pytest.mark.asyncio
async def test_preview_requires_explicit_affirmative_and_reason(ask):
    status, reads, _ = await ask("订单3，请生成售后预览，原因：杯身破损。")
    assert status == "WAITING_CONFIRMATION"
    assert reads == [("preview_after_sale", {"order_id": 3, "reason": "杯身破损"})]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q",
    [
        "订单3，别申请售后，原因：杯身破损",
        "订单3，不要生成售后预览，原因：杯身破损",
        "订单3和订单4，申请售后，原因：破损",
        "订单3，如何申请售后，原因：杯身破损",
    ],
)
async def test_do_not_preview_ambiguous_requests(ask, q):
    status, reads, _ = await ask(q)
    assert status != "WAITING_CONFIRMATION" and all(
        t != "preview_after_sale" for t, _ in reads
    )


@pytest.mark.asyncio
async def test_policy_not_case_list(ask):
    _, reads, answer = await ask("想了解售后预览的有效时间，过期后怎么办？")
    assert reads[0][0] == "search_policies" and "[P" in answer


@pytest.mark.asyncio
async def test_preview_expiration_uses_actual_expiry_clause(ask):
    _, _, text = await ask("只咨询规则，售后预览多长时间过期？")
    assert "十分钟" in text and "[P2V1C3]" in text


@pytest.mark.asyncio
async def test_confirmation_and_expiry_are_both_answered(ask):
    _, _, text = await ask("售后预览在对话里确认可以吗，超过十分钟怎么办？")
    assert (
        "聊天" in text
        and "十分钟" in text
        and "[P2V1C2]" in text
        and "[P2V1C3]" in text
    )
