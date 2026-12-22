"""R1 public, synthetic minimal pairs. The encoder and the selector stay offline."""

import unicodedata

import pytest

from shop_agent_stack import local_shop as shop, product_recall as recall


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


@pytest.fixture(autouse=True)
def opt_in(monkeypatch):
    for name in ("RECALL", "CONSTRAINTS", "BASKET"):
        monkeypatch.setenv("SHOP_AGENT_STACK_PRODUCT_" + name, "true")


def slots(text):
    query, _, _ = shop.prepare(normalized(text), {})
    return recall.split(query, [], shop.CUES)[0]


async def forbidden(_):
    pytest.fail("private or unsupported text reached inference")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ok,blocked",
    [
        ("USB-C 转 HDMI 接显示器", "USB-C 转 XHDMI 接显示器"),
        ("扩出 HDMI 接口", "扩出 HDMI-X 接口"),
        ("HDMI 接口，预算30元", "HD30元MI 接口"),
        ("有联系卡，预算30元", "有联系30元卡"),
        ("行李箱联系卡", "联系卡车司机"),
        ("带 HDMI 的扩展坞", "带 HDMIHDMI 的扩展坞"),
        ("U 形旅行枕", "U 盘旅行枕"),
        ("找 U 形颈枕", "找 XU 形颈枕"),
        ("挂在行李上的联系卡", "挂在行李上的联系卡，联系我13800138000"),
        ("翻盖里放联系卡", "翻盖里放联系卡，访客＠example.org"),
        ("行李挂牌带联系卡", "行李挂牌带联系卡，联系我"),
        ("带联系卡的挂牌", "带联系卡的挂牌，直接下单"),
        ("看一下 USB-C 数据线", "看一下 USB-CUSB-C 数据线"),
    ],
    ids=[
        "interface-prefix",
        "interface-suffix",
        "split-term",
        "split-contact",
        "person",
        "joined-interfaces",
        "shape",
        "shape-prefix",
        "phone",
        "email",
        "contact",
        "purchase",
        "joined-usb",
    ],
)
async def test_term_does_not_sanitize_the_rest(ok, blocked):
    assert slots(ok) == [normalized(ok).removesuffix(",预算30元")]
    try:
        query, _, _ = shop.prepare(normalized(blocked), {})
    except shop.NeedClarification:
        return
    decision = await recall.select(query, [], shop.CUES, forbidden, lookup=forbidden)
    assert not decision.targets


@pytest.mark.parametrize(
    "purpose,named,title",
    [
        (
            "开会记笔记想买带笔夹的细尖书写工具，希望是三支装",
            "开会记笔记要一本笔记本",
            "留白 点阵笔记本",
        ),
        ("想用来手写笔记", "想用来手写笔记的中性笔套装", "顺写 中性笔套装"),
        (
            "要一件能擦脸和擦手的纯棉小毛巾",
            "要一件能擦脸和擦手的运动毛巾",
            "速干 运动毛巾",
        ),
    ],
    ids=["note-taking", "writing", "general-towel"],
)
def test_only_explicit_head_locks_this_need(purpose, named, title):
    for query, targets in ((purpose, ()), (named, (title,))):
        assert slots(query) == [normalized(query)]
        indices = recall.direct(normalized(query), shop.CUES)
        assert tuple(recall.TITLES[i] for i in indices) == targets


def test_cleaning_target_is_not_an_additional_purchase():
    query = "想给玻璃杯底做清洁，哪款杯刷比较容易清洗"
    assert slots(query) == [normalized(query)]
    (brush,) = recall.direct(normalized(query), shop.CUES)
    assert recall.TITLES[brush] == "净杯 长柄杯刷"
    glass, tool = slots("想买玻璃杯和杯刷")
    assert recall.direct(tool, shop.CUES) == (brush,)
    assert recall.direct(glass, shop.CUES) == (recall.TITLES.index("澄光 直身玻璃杯"),)


def test_excluded_title_cannot_return_as_a_purpose():
    denied, excluded = recall.split("不要笔记本,改成记笔记的工具", [], shop.CUES)
    assert excluded == {recall.TITLES.index("留白 点阵笔记本")}
    assert denied == ["记笔记的工具"] and not recall.direct(denied[0], shop.CUES)
    requested, excluded = recall.split("不要中性笔套装,改成笔记本", [], shop.CUES)
    assert requested == ["笔记本"] and excluded == {
        recall.TITLES.index("顺写 中性笔套装")
    }


def test_prevent_an_event_does_not_relax_material_restrictions():
    query = "想用一个楔形的小东西卡住房门，避免门自己关上"
    assert slots(query) == [normalized(query)]
    with pytest.raises(shop.NeedClarification):
        slots(query + "，避免硅胶")


@pytest.mark.parametrize(
    "one,other",
    [
        ("一件擦脸", "另一件擦手"),
        ("一个文件夹", "一个金属笔筒"),
        ("一件计重的工具", "另一件处理蔬果的工具"),
    ],
    ids=["towel", "stationery", "kitchen"],
)
def test_explicit_pair_count_is_not_quantity_of_first_item(one, other):
    conjunction = "," if other.startswith("另") else "和"
    text = f"分别买两件,{one}{conjunction}{other}"
    query, filters, _ = shop.prepare(text + ",每件不超过50元", {})
    groups, _ = recall.split(query, [], shop.CUES)
    assert len(groups) == 2
    assert [(c.slot, c.field, c.value) for c in filters] == [
        (0, "price", 5000),
        (1, "price", 5000),
    ]
    with pytest.raises(shop.NeedClarification):
        shop.prepare(text + ",分别买两件", {})


@pytest.mark.parametrize("head", ["中性笔", "中性笔套装"])
def test_explicit_pen_can_be_requested_or_excluded(head):
    expected = recall.TITLES.index("顺写 中性笔套装")
    assert recall.direct(f"记笔记要{head}", shop.CUES) == (expected,)
    groups, excluded = recall.split(f"不要{head},换成笔记本", [], shop.CUES)
    assert groups == ["笔记本"] and excluded == {expected}


def test_part_description_does_not_override_a_requested_product():
    assert recall.direct("想买玻璃杯,杯底要厚", shop.CUES) == (
        recall.TITLES.index("澄光 直身玻璃杯"),
    )


def test_notebook_computer_is_the_source_for_video_output():
    assert not recall.direct("笔记本电脑接HDMI显示器", shop.CUES)
    assert recall.direct("想买一本点阵笔记本", shop.CUES) == (
        recall.TITLES.index("留白 点阵笔记本"),
    )


@pytest.mark.parametrize(
    "rejected,accepted,title",
    [
        ("记笔记的中性笔", "笔记本", "留白 点阵笔记本"),
        ("清洁玻璃杯底的杯刷", "玻璃杯", "澄光 直身玻璃杯"),
    ],
    ids=["purpose", "object"],
)
@pytest.mark.asyncio
async def test_negation_applies_only_to_requested_heads(rejected, accepted, title):
    question = f"不要{rejected},换成{accepted}"
    decision = await recall.select(question, [], shop.CUES, forbidden, lookup=forbidden)
    assert decision.targets == (recall.TITLES.index(title),)
    decision = await recall.select(
        f"不要{rejected},换成{rejected}", [], shop.CUES, forbidden, lookup=forbidden
    )
    assert not decision.targets


@pytest.mark.parametrize(
    "positive,negative",
    [
        ("接口支持视频输出", "接口不支持视频输出"),
        ("接口可以传输视频", "接口只能充电"),
        ("接口确认支持视频", "接口不确定是否支持视频"),
    ],
    ids=["no-video", "charging-only", "uncertain"],
)
def test_video_source_compatibility_is_not_assumed(positive, negative):
    template = "电脑的USB-C{}，想扩出HDMI接显示器"
    assert slots(template.format(positive)) == [normalized(template.format(positive))]
    assert not slots(template.format(negative))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "带联系卡的翻盖，号码一三八，零零一三，八零零零",
        "挂牌里放联系卡一三八-零零一三-八零零零",
        "电脑USB-C接口视频输出不支持，想买HDMI扩展坞",
        "USB-C接口不带视频输出，想买HDMI扩展坞",
        "要USB-C转HDMI数据线",
        "只要中性笔的替换笔芯",
        "抽真空收纳外套的打气泵",
        "我想买抽气泵给外套收纳",
        "我要一台细口加湿器放在干花旁",
    ],
)
async def test_reviewed_term_is_not_permission_for_unknown_request(query):
    try:
        cleaned, _, _ = shop.prepare(normalized(query), {})
    except shop.NeedClarification:
        return
    assert not (
        await recall.select(cleaned, [], shop.CUES, forbidden, lookup=forbidden)
    ).targets


@pytest.mark.parametrize(
    "text",
    [
        "买两张带联系卡的行李挂牌，合计30元",
        "两副立体遮光眼罩搭配U形旅行枕，合计118元",
        "两条U形旅行枕，合计100元",
    ],
)
def test_classifier_quantity_survives_term_filter(text):
    _, rules, _ = shop.prepare(normalized(text), {})
    assert [(r.slot, r.value) for r in rules if r.field == "quantity"] == [(0, 2)]


def test_pack_size_is_not_order_quantity():
    _, rules, _ = shop.prepare("想买三支装的中性笔", {})
    assert not any(c.field == "quantity" for c in rules)


@pytest.mark.parametrize(
    "text",
    [
        "各买两副立体遮光眼罩和U形旅行枕，合计160元",
        "要两副都能遮光的眼罩，合计40元",
        "需要能放下两本书的收纳箱",
        "要十六张行李挂牌",
        "两条装东西的袋子",
    ],
)
def test_dont_guess_ambiguous_count(text):
    with pytest.raises(shop.NeedClarification):
        shop.prepare(normalized(text), {})


@pytest.mark.parametrize(
    "text",
    [
        "电脑USB-C无视频输出，想买HDMI扩展坞",
        "USB-C接口仅充电，想买HDMI扩展坞",
        "想买中性笔盒",
    ],
)
def test_incompatible_or_unlisted_accessory(text):
    assert not slots(text)


def test_video_and_separate_cable():
    assert len(slots("电脑USB-C接口支持视频输出，要HDMI扩展坞和USB-C数据线")) == 2
