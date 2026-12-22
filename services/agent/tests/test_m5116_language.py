"""New grammar examples only. Prior benchmark wording stays in the regression set."""

import unicodedata
import pytest
from shop_agent_stack import product_recall as pr, local_shop as shop


def slots(q):
    return pr.split(unicodedata.normalize("NFKC", q), [], shop.CUES)[0]


@pytest.mark.parametrize(
    "q",
    [
        "找个装戒指和耳钉的盘子",
        "我想把票据与文件放在一起归档",
        "有没有能擦手、擦脸的东西",
        "需要一个用来搅拌面糊和刮取残留的工具",
        "一件就行，收纳毛衣和围巾",
        "用什么把工具跟文具分开整理",
        "既能收纳票据又能整理合同的文件夹",
        "笔筒选哪个比较耐用",
        "我想要比较轻便的斜挎包",
        "找个临时坐着比较舒服的户外凳",
        "选个比较容易清洗的饭碗",
        "需要一件既能擦手又能擦脸的用品",
    ],
)
def test_single_item_keeps_the_entire_need(q):
    assert slots(q) == [unicodedata.normalize("NFKC", q)]


@pytest.mark.parametrize(
    "q",
    [
        "比较一下点阵笔记本和金属书立",
        "我想买一把伞和一个电子秤",
        "要一只保温杯，另外再来一个杯刷",
        "买个能装面包和水果的盒子，另一个要毛巾",
        "请比较玻璃油壶和陶瓷饭碗的价格",
        "能擦手的面巾和能遮光的眼罩",
        "一件用来浇花，另一件用于剪枝",
        "分别给我一个装饭菜的和一个装鞋的",
        "帮我选比较小巧的鼠标与键盘",
        "挑一个收纳文件的夹子和一台复印机",
    ],
)
def test_separate_product_heads_and_explicit_pairs_stay_separate(q):
    assert len(slots(q)) == 2


@pytest.mark.parametrize(
    "q",
    [
        "帮我比较一下金属笔筒",
        "哪款更便宜",
        "键盘、鼠标、笔筒三个都看",
        "给我一个电子秤和",
        "比较两件的价格",
        "比较便宜的键盘和鼠标合计150元",
        "电子秤和键盘每件不低于30元",
        "帮我下单一件能装茶和咖啡的杯子",
        "两件都用来擦手和擦脸",
        "想买两个不同款式的笔筒",
    ],
)
def test_unsupported_or_incomplete_requests_do_not_shrink_to_one(q):
    assert not slots(q)


def test_independent_clause_is_not_a_second_need():
    assert len(slots("要能挂包的挂钩，出门时还能省点时间")) == 1
    assert len(slots("装剪刀的收纳盒和给画笔用的器具")) == 2
    assert not slots("比较轻量双肩包")


@pytest.mark.asyncio
async def test_shared_request_requires_joint_catalogue_support():
    async def forbidden(_):
        pytest.fail("do not ask the model to waive an unsupported shared need")

    from test_m511_recall import sample

    async def both(_):
        return dict(sample(24), joint=[pr.TITLES[24]])

    async def one(_):
        return dict(sample(24), joint=[])

    question = "需要能收纳耳钉和戒指的小东西"
    assert (
        await pr.select(question, [], shop.CUES, forbidden, lookup=both)
    ).targets == (24,)
    assert not (await pr.select(question, [], shop.CUES, forbidden, lookup=one)).targets


@pytest.mark.parametrize(
    "shared,separate",
    [
        ("需要一个便于归档文件和票据的多格夹子", "分别买归档文件和票据的多格夹子"),
        ("我想用一块板来处理蔬果与面包", "分别买板来处理蔬果与面包"),
        ("需要同一件工具擦拭屏幕与眼镜的表面", "分别买工具擦拭屏幕与眼镜的表面"),
        ("同一条毛巾擦脸和擦手", "分别买毛巾擦脸和擦手"),
    ],
    ids=["archive", "food-prep", "surface", "towel"],
)
def test_shared_action_keeps_both_objects(shared, separate):
    assert slots(shared) == [shared]
    parts = slots(separate)
    assert len(parts) == 2 and all(parts)
    assert parts[0] + ("与" if "与" in separate else "和") + parts[1] == separate
