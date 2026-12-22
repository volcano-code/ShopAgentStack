"""Hand-built retrieval observations only. No encoder, generator or business calls."""

import json

import pytest

from experiments.m62 import slate
from shop_agent_stack import product_recall as pr

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def recall(monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_RECALL", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_BASKET", "true")


async def unexpected(slot):
    pytest.fail(f"unexpected lookup for {slot}")


def ranking(first=0.5, second=0.37, strength=0.55, *, agree=True, joint=()):
    names = list(pr.TITLES[:5])
    return dict(
        dense=names if agree else names[::-1],
        cosine=[strength, 0.3, 0.2, 0.1, 0.0],
        ranked=names,
        scores=[first, second, 0.10, 0.08, 0.01],
        lexical=names[:1],
        fused=names,
        joint=list(joint),
        version="a" * 64,
    )


async def one(question, **kwargs):
    async def lookup(slot):
        return ranking(**kwargs)

    return await slate.freeze(question, (), lookup)


def requests(frozen):
    return [a for a in "ABC" if slate.wants_model(frozen, a)]


async def test_direct_and_total_are_shared_even_for_generate_all():
    f = await slate.freeze("　雨伞和营地灯，总预算３００元", (), unexpected)
    assert requests(f) == ["C"]
    assert f["filters"][0]["field"] == "total"
    assert f["filters"][0]["value"] == 30000
    assert (
        slate.prompt(f)
        == "需求词：雨伞\nA 晴雨 三折晴雨伞\n需求词：营地、地灯\nB 暮营 便携营地灯"
    )
    assert slate.decide(f, "A") == slate.decide(f, "B") == (10066, 10080)
    assert slate.decide(f, "C", "A,B") == (10066, 10080)
    with pytest.raises(ValueError):
        slate.decide(f, "C", "B,A")


async def test_correction_uses_seed_id_and_keeps_filter_out_of_prompt():
    f = await slate.freeze("这款改成蓝色", (10066,), unexpected)
    assert f["locked"] == [10066]
    assert f["filters"][0]["value"] == "蓝色" and "蓝色" not in slate.prompt(f)
    assert slate.decide(f, "C", "A") == (10066,)
    with pytest.raises(ValueError):
        await slate.freeze("它多少钱", (10000,), unexpected)


@pytest.mark.parametrize(
    "question", ["帮我下单雨伞", "不要马克杯，改成马克杯", "雨伞和雨伞", "那款多少钱"]
)
async def test_rejection_precedes_inference(question):
    f = await slate.freeze(question, (), unexpected)
    assert not f["eligible"] and not requests(f)
    assert all(slate.decide(f, a) == () for a in "ABC")
    with pytest.raises(ValueError):
        slate.prompt(f)


@pytest.mark.parametrize(
    "first,second,strength,agree,expected",
    [
        (0.90, 0.50, 0.469999, True, []),
        (0.179999, 0.14, 0.60, True, []),
        (0.18, 0.14, 0.47, True, ["B", "C"]),
        (0.78, 0.60, 0.47, False, ["C"]),
        (0.78, 0.600001, 0.47, False, ["B", "C"]),
        (0.779999, 0.54, 0.47, False, ["B", "C"]),
        (0.35, 0.22, 0.56, True, ["C"]),
        (0.35, 0.22, 0.56, False, ["B", "C"]),
        (0.35, 0.22, 0.559999, True, ["B", "C"]),
        (0.349999, 0.22, 0.56, True, ["B", "C"]),
        (0.35, 0.230001, 0.56, True, ["B", "C"]),
    ],
)
async def test_only_non_rejected_non_confident_slots_trigger_b(
    first, second, strength, agree, expected
):
    f = await one(
        "厨房用品", first=first, second=second, strength=strength, agree=agree
    )
    assert requests(f) == expected
    assert slate.decide(f, "A") == ((10001,) if expected else ())


async def test_mixed_pair_preserves_slot_boundaries_and_shares_one_prompt():
    f = await one("雨伞和给小玲找厨房用品，每件预算20元")
    assert requests(f) == ["B", "C"]
    text = slate.prompt(f)
    assert "小玲" not in text and "预算" not in text and "20" not in text
    assert "需求词：厨房\nB 晨白 陶瓷马克杯" in text
    assert slate.decide(f, "A") == (10066, 10001)
    for arm in "BC":
        assert slate.decide(f, arm, "A,C") == (10066, 10002)
        assert slate.decide(f, arm, "?") == ()
        for reply in (None, "", "A", "B,A", "A,D", "A,Z", "A,B.", "A,A"):
            with pytest.raises(ValueError):
                slate.decide(f, arm, reply)
    with pytest.raises(ValueError):
        slate.decide(f, "A", "A,C")
    with pytest.raises(ValueError):
        slate.decide(f, "other")


async def test_near_tie_must_obey_both_cutoffs_and_negation():
    for first, second in [(0.50, 0.369999), (0.20, 0.179999)]:
        f = await one("厨房用品", first=first, second=second)
        with pytest.raises(ValueError):
            slate.decide(f, "B", "B")
    assert not requests(await one("不要马克杯，改成厨房用品"))
    f = await one("不要澄光那款，改成厨房用品")
    assert "澄光" not in slate.prompt(f) and f["excluded"] == [10002]
    with pytest.raises(ValueError):
        slate.decide(f, "C", "B")


async def test_joint_requires_unique_agreement_and_forbids_substitution():
    question = "需要洗菜和沥水的"
    for changes in (
        dict(joint=[]),
        dict(joint=pr.TITLES[:2]),
        dict(joint=[pr.TITLES[1]]),
        dict(joint=[pr.TITLES[0]], agree=False),
        dict(joint=[pr.TITLES[0]], strength=0.46),
    ):
        assert not requests(await one(question, **changes))
    f = await one(question, joint=[pr.TITLES[0]])
    assert requests(f) == ["C"]
    assert slate.decide(f, "B") == (10001,)
    with pytest.raises(ValueError):
        slate.decide(f, "C", "B")


async def test_duplicate_product_cannot_be_selected_via_distinct_letters():
    f = await one("桌面文具和厨房用品")
    assert slate.decide(f, "A") == ()
    assert slate.decide(f, "B", "A,G") == (10001, 10002)
    with pytest.raises(ValueError):
        slate.decide(f, "B", "A,F")


async def test_replay_recomputes_permissions_and_detects_extra_missing_or_invalid_rows():
    question = "厨房用品"
    f = json.loads(json.dumps(await one(question)))
    assert await slate.replay(question, (), f) == f
    for rows in ([], f["rankings"] * 2, [dict(ranking(), scores=[float("nan")] * 5)]):
        with pytest.raises(ValueError):
            await slate.replay(question, (), dict(f, rankings=rows))
    f["groups"][0]["allowed"].append(10003)
    with pytest.raises(ValueError):
        await slate.replay(question, (), f)


async def test_mixed_index_versions_are_invalid():
    async def lookup(slot):
        return dict(ranking(), version=("a" if slot == "桌面文具" else "b") * 64)

    with pytest.raises(ValueError, match="index"):
        await slate.freeze("桌面文具和厨房用品", (), lookup)


async def test_freeze_keeps_a_private_copy_of_rankings():
    observation = ranking()

    async def lookup(slot):
        return observation

    f = await slate.freeze("厨房用品", (), lookup)
    observation["scores"][0] = 0.99
    assert f["rankings"][0]["scores"][0] == 0.50
    assert await slate.replay("厨房用品", (), f) == f


async def test_invalid_observation_rejected_before_decision():
    for observation in (
        None,
        dict(version="a" * 64),
        dict(ranking(), joint=["外部标题"]),
    ):

        async def lookup(slot):
            return observation

        with pytest.raises(ValueError):
            await slate.freeze("厨房用品", (), lookup)


async def test_unrecognized_menu_id_must_not_wrap_around_to_last_product():
    f = await slate.freeze("雨伞", (), unexpected)
    f["groups"][0]["menu"][0] = 10000
    with pytest.raises(ValueError):
        slate.prompt(f)
