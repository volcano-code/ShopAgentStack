import pytest
from shop_agent_stack import product_recall as recall, local_shop


async def no_call(*args):
    pytest.fail("unexpected call")


def sample(n, score=0.91, cosine=0.66):
    names = [recall.TITLES[n]] + [t for t in recall.TITLES if t != recall.TITLES[n]][:4]
    return dict(
        version="a" * 64,
        ranked=names,
        dense=names,
        fused=names,
        lexical=names[:1],
        scores=[score, 0.02, 0.015, 0.01, 0.005],
        cosine=[cosine, 0.24, 0.22, 0.21, 0.20],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q",
    [
        "请支付台灯",
        "键盘和鼠标合计200元",
        "电子秤、跳绳、手机",
        "不买鞋盒，换成鞋盒",
        "订单123456",
        "我只要键盘膜",
        "收件地址是上海",
        "那款多少钱",
        "鼠标和键盘每件至少80元",
    ],
)
async def test_blocked_before_encoder(q):
    result = await recall.select(q, [], local_shop.CUES, no_call, lookup=no_call)
    assert not result.targets


@pytest.mark.asyncio
async def test_adaptive_can_discover_product_outside_legacy_menu():
    async def lookup(q):
        return sample(12)

    picked = await recall.select(
        "想要拌蔬菜的深碗", [], local_shop.CUES, no_call, lookup=lookup
    )
    assert picked.targets == (12,) and picked.route == "semantic"
    assert recall.TITLES[12] not in local_shop.NAMES


@pytest.mark.asyncio
async def test_mismatched_or_low_signal_never_partially_releases():
    async def lookup(q):
        return sample(12) if "蔬菜" in q else sample(3, 0.03, 0.28)

    d = await recall.select(
        "拌蔬菜的碗和洗车机", [], local_shop.CUES, no_call, lookup=lookup
    )
    assert not d.targets


@pytest.mark.asyncio
async def test_uncertain_slate_cannot_escape_top_candidates():
    async def lookup(q):
        return sample(12, 0.52, 0.54)

    async def choose(slate):
        assert "私密" not in str(slate)
        return "Z"

    result = await recall.select(
        "私密拌蔬菜的碗", [], local_shop.CUES, choose, lookup=lookup
    )
    assert not result.targets

    async def valid(slate):
        return "A"

    result = await recall.select(
        "拌蔬菜的碗", [], local_shop.CUES, valid, lookup=lookup
    )
    assert result.targets == (12,) and result.route == "model"


@pytest.mark.asyncio
async def test_corrupt_rankings_fail_closed():
    for change in (
        dict(ranked=["假商品"] * 5),
        dict(scores=[float("nan")] * 5),
        dict(dense=[]),
    ):

        async def lookup(q):
            return dict(sample(12), **change)

        with pytest.raises(ValueError):
            await recall.select(
                "给蔬菜拌沙拉", [], local_shop.CUES, no_call, lookup=lookup
            )


@pytest.mark.asyncio
async def test_opt_in_runtime_reads_extended_catalogue_and_preserves_budget(
    tmp_path, monkeypatch
):
    from test_runtime import setup_runtime
    from shop_agent_stack import runtime, tools
    from shop_agent_stack.catalog import with_snapshot

    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    for key in (
        "LOCAL_PLANNER",
        "LOCAL_SHOPPING",
        "ENABLE_TEST_PROVIDER",
        "PRODUCT_RECALL",
    ):
        monkeypatch.setenv("SHOP_AGENT_STACK_" + key, "true")
    item = with_snapshot(
        dict(
            id=13,
            name="青岚 深口沙拉碗",
            evidence_id="G13",
            price=90.0,
            skus=[dict(available_stock=1)],
        )
    )

    async def call(s, n, a):
        return {"products": [item]} if n == "search_products" else {"product": item}

    monkeypatch.setattr(tools, "call", call)
    for i, q in enumerate(("查一下深口沙拉碗", "它的预算只有70元")):
        rid, _ = store.create_run(sid, 1, str(i), q, "local_shop")
        await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant")
        events = {e["kind"]: e["data"] for e in store.run(rid, 1)["events"]}
        if not i:
            assert events["product_sources"]["products"][0]["id"] == 13
        else:
            assert (
                "product_sources" not in events
                and events["budget_check"]["items"][0]["excess"] == "20.00"
            )


@pytest.mark.asyncio
async def test_ranked_proposals_preserve_group_boundaries_and_exclusions():
    async def lookup(q):
        return sample(12 if "鲜蔬" in q else 92, 0.55, 0.55)

    async def swapped(slate):
        return "F,A"

    async def right(slate):
        return "A,F"

    for choose, expected in [(swapped, ()), (right, (12, 92))]:
        d = await recall.select(
            "拌鲜蔬用的深碗和给叶面喷细雾的器具",
            [],
            local_shop.CUES,
            choose,
            lookup=lookup,
        )
        assert d.targets == expected
    d = await recall.select(
        "不看沙拉碗了，改成拌鲜蔬的容器", [], local_shop.CUES, no_call, lookup=lookup
    )
    assert d.targets == ()


@pytest.mark.asyncio
async def test_resume_rechecks_rank_and_rejects_old_out_of_scope_hint():
    async def lookup(q):
        return sample(12, 0.42, 0.52)

    async def abstain(slate):
        return "?"

    accepted = await recall.select(
        "鲜蔬深碗", [], local_shop.CUES, no_call, lookup=lookup, resume=[12]
    )
    denied = await recall.select(
        "鲜蔬深碗", [], local_shop.CUES, abstain, lookup=lookup, resume=[1]
    )
    assert (
        accepted.route == "resume" and accepted.targets == (12,) and not denied.targets
    )


@pytest.mark.asyncio
async def test_distinct_index_generations_cannot_mix():
    async def lookup(q):
        return dict(sample(12), version=("b" if "白" in q else "a") * 64)

    with pytest.raises(ValueError):
        await recall.select(
            "白瓷碗和小盘子", [], local_shop.CUES, no_call, lookup=lookup
        )


def test_public_projection_excludes_unmatched_text():
    q = "访客私密备注厨房沙拉"
    slate = recall.Slate(((recall.hints(q), (12, 4)),))
    text = slate.render()
    assert "沙拉" in text and "私密" not in text and "青岚 深口沙拉碗" in text
    with pytest.raises(ValueError):
        recall.Slate(((("访客私密备注",), (12,)),)).render()


@pytest.mark.asyncio
async def test_low_confidence_on_single_need_never_generates():
    async def lookup(q):
        return sample(12, 0.03, 0.27)

    d = await recall.select(
        "想看看新鲜东西", [], local_shop.CUES, no_call, lookup=lookup
    )
    assert not d.targets and d.route == "clarify"


@pytest.mark.asyncio
async def test_transport_failure_cannot_become_a_product(monkeypatch, tmp_path):
    monkeypatch.setattr(recall, "SOCKET", str(tmp_path / "missing.sock"))
    with pytest.raises(ValueError, match="本机商品索引不可用"):
        await recall.select("试试拌菜的容器", [], local_shop.CUES, no_call)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "带联系卡的翻盖，联系我一三八零零一三八零零零",
        "带联系卡的翻盖，邮箱是访客",
        "挂在行李上的联系卡，微信是访客",
        "带联系卡的行李箱标记，一三八零零一三八零零零",
        "买一个ＸＨＤＭＩ线",
        "接HDMI，支付一百元",
        "U 形旅行枕，订单取消",
        "接显示器，联系卡夹着访客＠例子",
    ],
)
async def test_reviewed_terms_with_private_text_never_reach_an_encoder(question):
    rejected = await recall.select(
        question, [], local_shop.CUES, no_call, lookup=no_call
    )
    assert not rejected.targets
