"""Synthetic contrast pairs. No encoder, saved output or business service required."""

from copy import deepcopy
import hashlib
import json

import pytest

from experiments.m511.index import documents
from experiments.m62.slate import SEED, _retrieved
from experiments.m62r.retrieval import explain_candidate, summarize
from shop_agent_stack.product_ranking import STAGES, calibrate
from shop_agent_stack.product_recall import validate


VERSION = hashlib.sha256(json.dumps(documents(), sort_keys=True).encode()).hexdigest()
BAG = "换季 衣物压缩袋"
BOX = "叠序 带盖收纳盒"
POT = "茶间 玻璃滤茶壶"
SIEVE = "叶语 手柄滤茶器"
VASE = "枝影 陶瓷花瓶"
POTTERY = "植白 陶瓷花盆"
CLOTH = "清屏 超细纤维擦拭布"
FORK = "简食 不锈钢餐具套装"
TOWEL = "云棉 纯棉面巾"
BOARD = "木作 榉木切菜板"
FOLDER = "归档 风琴文件夹"


def ranking(name, competitor, *, reverse=False, high=False, joint=None):
    rest = ["平域 桌面软垫", "滴澄 玻璃油壶", "素日 陶瓷饭碗"]
    names = [name, competitor, *rest]
    row = dict(
        version=VERSION,
        dense=names[:],
        fused=names[:],
        lexical=names[:2],
        ranked=[competitor, name, *rest] if reverse else names[:],
        cosine=[0.65, 0.60, 0.52, 0.40, 0.38],
        scores=[0.96, 0.77, 0.05, 0.01, 0.005]
        if high
        else [0.07, 0.03, 0.02, 0.01, 0.005],
        joint=joint or [],
    )
    validate(row)
    return row


def admitted(q, row, stage="full"):
    before = deepcopy(row)
    result = calibrate(q, row, stage=stage)
    assert row == before
    validate(result)
    for key in ("dense", "cosine", "lexical", "fused", "version"):
        assert result[key] == before[key]
    assert set(result["ranked"]) == set(before["ranked"])
    return _retrieved(q, (), [], result)["allowed"]


def test_action_distinguishes_compression_from_ordinary_storage():
    row = ranking(BAG, BOX, reverse=True)
    row["lexical"] = row["fused"] = row["ranked"][:]
    assert admitted("厚外套想抽气存起来", row) == [SEED[BAG]]
    assert admitted("厚外套想放进普通收纳箱存起来", row) == []


def test_action_alone_is_not_an_object():
    row = ranking(BAG, BOX, reverse=True)
    assert admitted("抽气压扁棉衣", row) == [SEED[BAG]]
    assert admitted("抽气压扁塑料饮料瓶", row) == []


def test_low_score_needs_qualified_feature_and_object():
    row = ranking(VASE, POTTERY)
    assert admitted("桌上插干花找个细口的", row) == [SEED[VASE]]
    assert admitted("桌上插干花找个自动加湿器", row) == []


def test_route_conflict_does_not_rescue_low_score():
    q = "桌上插干花找个细口的"
    row = ranking(VASE, POTTERY)
    assert admitted(q, row) == [SEED[VASE]]
    row["fused"][:2] = [POTTERY, VASE]
    assert admitted(q, row) == []


def test_removable_filter_vs_cup_rim():
    row = ranking(POT, SIEVE, reverse=True, high=True)
    assert admitted("壶内泡散茶，泡好提起滤网", row) == [SEED[POT]]
    assert admitted("杯口泡散茶，想搭个长柄细网", row) == [SEED[SIEVE]]


def test_negative_phrase_never_promotes_the_rejected_object():
    row = ranking(BAG, BOX, reverse=True)
    assert admitted("想抽气收纳外套", row) == [SEED[BAG]]
    assert admitted("不想抽气收纳外套", row) == []


def test_changed_generation_cannot_reuse_seed_descriptions():
    row = ranking(VASE, POTTERY)
    q = "窄口的，想插几枝干花"
    assert admitted(q, row) == [SEED[VASE]]
    assert admitted(q, dict(row, version="0" * 64)) == []


def test_joint_support_must_not_depend_on_measure_words_or_generic_nouns():
    row = ranking(CLOTH, FORK, high=True, joint=[CLOTH, FORK])
    assert admitted("同一件工具擦拭屏幕与眼镜的表面", row) == [SEED[CLOTH]]
    assert admitted("同一件工具擦拭屏幕与汽车的表面", row) == []


@pytest.mark.parametrize(
    ("name", "positive", "negative"),
    [
        (TOWEL, "擦脸和擦手", "擦脸和修车"),
        (BOARD, "处理蔬果与面包", "处理蔬果与汽车"),
        (FOLDER, "归档文件和票据", "归档文件和加湿器"),
    ],
)
def test_independent_evidence_on_both_sides(name, positive, negative):
    row = ranking(name, FORK, high=True, joint=[name])
    assert admitted(positive, row) == [SEED[name]]
    assert admitted(negative, row) == []


def test_stages_separate_rerank_description_and_calibration():
    assert STAGES == ("base", "synonyms", "description", "full")
    row = ranking(BAG, BOX, reverse=True)
    q = "衣物抽气收纳"
    assert calibrate(q, row, stage="base") == row
    assert calibrate(q, row, stage="synonyms")["ranked"][0] == BAG
    assert admitted(q, row, "description") == []
    assert admitted(q, row) == [SEED[BAG]]
    row = ranking(POT, SIEVE, reverse=True, high=True)
    q = "壶里的茶叶泡好后，把滤网取出"
    assert admitted(q, row, "synonyms") == [SEED[SIEVE]]
    assert admitted(q, row, "description") == [SEED[POT]]
    with pytest.raises(ValueError):
        calibrate(q, row, stage="unknown")


def test_explain_candidate_keeps_ranking_separate_from_admission():
    row = ranking(POT, SIEVE, reverse=True, high=True)
    row.update(allowed=[SEED[SIEVE]], lexical=[SIEVE])
    report = explain_candidate(row, (SEED[POT],))
    assert report["positions"] == {
        "dense": [1],
        "lexical": [None],
        "fused": [1],
        "ranked": [2],
    }
    assert report["recall_at_5"] and not report["top_hit"]
    assert report["coverage"] == 0 and report["failure_stage"] == "authorization"
    assert report["wrong"] and not report["rejected"]
    also_ok = explain_candidate(row, (SEED[POT], SEED[SIEVE]))
    assert also_ok["coverage"] == 0.5
    assert also_ok["top_hit"] and not also_ok["wrong"]
    assert also_ok["failure_stage"] is None


def test_explain_candidate_accounts_for_removal_and_correct_refusal():
    row = dict(ranking(BAG, BOX), allowed=[])
    row["ranked"][0] = VASE
    report = explain_candidate(row, (SEED[BAG],))
    assert report["failure_stage"] == "rerank" and not report["recall_at_5"]
    assert report["rejected"] and not report["wrong"]
    negative = explain_candidate(row, ())
    assert negative["failure_stage"] is None and negative["coverage"] is None
    assert not negative["wrong"] and negative["rejected"]
    assert explain_candidate(dict(row, allowed=[SEED[BOX]]), ())["wrong"]
    for field, values in (("allowed", [SEED[BAG]]), ("ranked", [VASE, VASE])):
        with pytest.raises(ValueError):
            explain_candidate(dict(row, **{field: values}), (SEED[BAG],))


@pytest.mark.parametrize(
    ("name", "competitor", "query", "unsupported"),
    [
        (BAG, BOX, "外套抽气存放", "外套抽气存放的收纳箱"),
        (BAG, BOX, "外套抽气存放", "给外套抽气存放的真空泵"),
        (BAG, BOX, "外套抽气存放", "外套禁止抽气存放"),
        (BAG, BOX, "外套抽气存放", "外套抽气存放还可折叠"),
        (VASE, POTTERY, "找个细口的插干花", "找个细口的插干花的加湿器"),
    ],
)
def test_grounded_purpose_cannot_override_other_demands(
    name, competitor, query, unsupported
):
    row = ranking(name, competitor)
    assert admitted(query, row) == [SEED[name]]
    assert admitted(unsupported, row) == []


def test_same_removal_action_in_a_different_container():
    row = ranking(POT, SIEVE, reverse=True, high=True)
    assert admitted("在壶里泡散茶，能整个取出滤网", row) == [SEED[POT]]
    assert admitted("在杯口泡散茶，能整个取出滤网", row) == [SEED[SIEVE]]


@pytest.mark.parametrize(
    ("name", "q"),
    [
        ("顺写 中性笔套装", "记笔记想买有笔夹的细尖书写工具"),
        ("扩界 USB-C 扩展坞", "USB-C视频输出想扩出HDMI接口"),
        ("识途 行李挂牌", "想把联系卡放在翻盖里"),
    ],
)
def test_supported_raw_winner_is_preserved_after_input_repair(name, q):
    row = ranking(name, BOX, high=True)
    assert calibrate(q, row) == row
    assert admitted(q, row) == [SEED[name]]


@pytest.mark.parametrize(
    ("fields", "stage"),
    [
        ((), "recall"),
        (("dense",), "fusion"),
        (("lexical",), "fusion"),
        (("fused",), "rerank"),
        (("ranked",), "authorization"),
    ],
)
def test_only_identifies_failures_observable_in_logged_lists(fields, stage):
    row = {key: [SEED[BOX]] for key in ("dense", "lexical", "fused", "ranked")}
    for key in fields:
        row[key].append(SEED[BAG])
    result = explain_candidate(dict(row, allowed=[]), (SEED[BAG],))
    assert result["failure_stage"] == stage


def test_wrong_first_allowed_distinct_from_not_authorized():
    row = dict(ranking(POT, SIEVE, reverse=True), allowed=[SEED[SIEVE], SEED[POT]])
    report = explain_candidate(row, (SEED[POT],))
    assert report["coverage"] == 1 and report["wrong"]
    assert report["failure_stage"] == "selection"
    with pytest.raises(ValueError):
        explain_candidate(row, (SEED[POT], SEED[POT]))
    with pytest.raises(ValueError):
        explain_candidate(dict(row, allowed=row["allowed"][::-1]), (SEED[POT],))


def test_unrecognized_joint_name_rejected_before_computing_evidence():
    row = ranking(CLOTH, FORK, high=True, joint=[CLOTH, VASE])
    with pytest.raises(ValueError):
        calibrate("擦拭屏幕与眼镜", row)


def test_summary_distinguishes_slots_alternatives_and_true_refusals():
    row = ranking(POT, SIEVE)
    one = dict(row, allowed=[SEED[POT]])
    none = dict(row, allowed=[])
    result = summarize(
        [
            explain_candidate(one, (SEED[POT], SEED[SIEVE])),
            explain_candidate(none, (SEED[BAG],)),
            explain_candidate(one, (SEED[SIEVE],)),
            explain_candidate(one, ()),
            explain_candidate(none, ()),
        ]
    )
    assert result["total"] == 5 and result["targets"] == 3
    assert result["recall_at_5"] == dict(count=2, denominator=3, rate=2 / 3)
    assert result["top_hit"] == dict(count=1, denominator=3, rate=1 / 3)
    assert result["coverage"] == dict(count=1, denominator=4, rate=1 / 4)
    assert result["wrong"] == dict(count=2, denominator=5, rate=2 / 5)
    assert result["rejected"] == dict(count=2, denominator=5, rate=2 / 5)
    assert result["false_reject"] == dict(count=1, denominator=3, rate=1 / 3)
    assert result["false_positive"] == dict(count=1, denominator=2, rate=1 / 2)
    assert result["failure_stages"] == dict(recall=1, authorization=1, false_positive=1)


def test_summary_empty_denominators_are_not_zero_percent():
    empty = summarize([])
    assert empty["total"] == empty["targets"] == 0
    for name in (
        "coverage",
        "top_hit",
        "wrong",
        "rejected",
        "recall_at_5",
        "false_reject",
        "false_positive",
    ):
        assert empty[name] == dict(count=0, denominator=0, rate=None)
    only_negative = summarize(
        [explain_candidate(dict(ranking(BAG, BOX), allowed=[]), ())]
    )
    assert only_negative["rejected"]["rate"] == 1
    assert only_negative["false_reject"]["rate"] is None
    assert only_negative["false_positive"]["rate"] == 0


@pytest.mark.parametrize(
    "name,negative",
    [
        ("轻容 折叠洗衣篮", "想把衣物折叠整齐"),
        ("暮营 便携营地灯", "悬挂帐篷"),
        (POT, "要从罐里取出茶叶"),
        (BAG, "请推荐衣物压缩机一台"),
        (BAG, "我想买抽气泵给外套收纳"),
        (VASE, "我要一台细口加湿器放在干花旁"),
    ],
)
def test_action_is_not_evidence_of_its_subject(name, negative):
    assert admitted(negative, ranking(name, BOX)) == []


def test_lighting_not_tent_hardware():
    row = ranking("暮营 便携营地灯", BOX)
    assert admitted("帐篷附近照明，能挂起来的灯", row)
    assert not admitted("用来悬挂帐篷的五金件", row)


@pytest.mark.parametrize(
    "name,phrase",
    [(BAG, "给衣物抽气的收纳箱放在家里"), (VASE, "我要细口干花收纳罐一只")],
)
def test_container_not_at_clause_end(name, phrase):
    assert admitted(phrase, ranking(name, BOX)) == []
