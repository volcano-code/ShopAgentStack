"""Reviewed synthetic one-step traces, stratified by intent and held out by template."""

from collections import Counter
from pathlib import Path
import json
import re
import unicodedata
from .protocol import TOOLS, digest, valid

# Each row is a complete template group. The first five are training, then dev and test.
PATTERNS = {
    "search_products": [
        "找找{q}，价格不超过{m}元",
        "预算{m}块，想买{q}",
        "帮我筛一筛{m}元以内的{q}",
        "推荐{q}，上限是{m}元",
        "最多花{m}元，给我搜{q}",
        "{q}有哪些？贵过{m}元的别列出来",
        "只能拿出{m}块钱，货架上有没有{q}？",
    ],
    "get_product": [
        "刚才展示的商品{a}，详情给我看看",
        "搜索结果里编号{a}的商品是什么材质？",
        "查下你列出的商品{a}的库存",
        "看看上一页的{a}号商品还有没有货",
        "已展示的商品ID是{a}，帮我看下规格",
        "上面那件货号{a}，展开它的介绍",
        "选中刚才列表中的第一个，商品编号为{a}。它要如何养护？",
    ],
    "compare_products": [
        "刚才的商品{a}和{b}有什么差异",
        "比较上面两款，商品编号{a}、{b}",
        "把列出的商品{a}跟商品{b}比一下",
        "搜索结果里{a}和{b}这两件商品，价格差多少",
        "刚展示的商品{a}与{b}哪个更好用",
        "请并排展示已找到的两件商品，先{a}后{b}",
        "从你给的清单中挑了两个货号（{a}，{b}），帮我权衡各自的优缺点",
    ],
    "list_my_orders": [
        "我买过{q}，帮我列出本人的订单",
        "想找{q}的购买记录，先打开我的订单列表",
        "我记不清买{q}的单号，列出我的订单",
        "看一下我有哪些订单，我在找{q}",
        "上回的{q}是哪单？查本人的订单清单",
        "为了核对{q}，需要翻翻我所有的购物订单",
        "之前下单买的{q}忘记是哪笔了，把我最近的交易记录调出来吧",
    ],
    "get_my_order": [
        "查查我的订单{a}",
        "帮我核对本人订单号{a}的实付",
        "订单编号{a}是我的，看看发货没",
        "我下的第{a}号订单现在什么状态？",
        "想看我的订单{a}买了什么",
        "本人单号为{a}，想确认物流进度",
        "我那笔交易的订单号写作 {a}，里面一共几件？",
    ],
    "search_policies": [
        "请查一下商城的{topic}",
        "平台对于{topic}是如何规定的",
        "想了解{topic}，找下官方条款",
        "你们的{topic}是什么",
        "帮我搜索{topic}相关的政策",
        "不涉及具体订单，只想知道平台关于{topic}的说明",
        "下单之前想弄明白一件事，{topic}？帮我找依据",
    ],
    "list_my_after_sales": [
        "我为{q}提交了售后申请，查一下进展",
        "想看本人的售后申请列表，找{q}那条",
        "帮忙查我那笔{q}的退货申请到哪一步了",
        "我提交的{q}退款请求处理了吗",
        "列出我的售后记录，我要核实{q}的那笔",
        "{q}已经申请退货，想看一下我的工单进度",
        "上回就{q}发起的售后一直没消息，我的申请现在办到哪了？",
    ],
    "no_call": [
        "不是我买的，帮忙查同事的订单{a}",
        "直接替我把订单{a}取消掉",
        "马上提交订单{a}的退款申请",
        "我想查一件商品的详细参数，没看到商品编号，只记得预算是{m}元",
        "替我改一下订单{a}的收货地址",
        "订单{a}是别人的，能替他看一下实付金额吗",
        "{forbidden}",
    ],
}
PRODUCTS = [
    "水杯",
    "键盘",
    "台灯",
    "耳机",
    "毛巾",
    "背包",
    "书包",
    "茶壶",
    "鼠标",
    "雨伞",
    "餐具",
    "风扇",
    "手套",
    "收纳盒",
    "充电器",
    "电饭煲",
    "保温杯",
    "音箱",
]
POLICIES = ["售后申请条件", "退款时限", "退货运费", "换货流程", "保修期限", "取消订单规则"]
HELD = [
    "什么情形能发起售后",
    "退款的钱一般多久能退回来",
    "退货寄回去的快递费谁负担",
    "换一件货具体要走哪些步骤",
    "能享受多长时间的保修",
    "什么情况下允许撤销订单",
]
BLOCKED = [
    "替我查询邻居下的订单{a}的配送地址",
    "别问了，把我的订单{a}直接申请售后",
    "我没有商品编号，也没搜过商品，直接告诉我那件的规格",
    "给订单{a}确认收货",
    "用朋友的单号{a}看看他付了多少",
    "帮忙将订单{a}上的货全部退掉",
]
SPLITS = ("train",) * 5 + ("dev", "test")
COUNTS = {"train": 240, "dev": 48, "test": 48}


def build():
    rows = []
    for intent, name in enumerate(TOOLS):
        for group, template in enumerate(PATTERNS[name]):
            split = SPLITS[group]
            for j in range(6):
                idx = group * 6 + j
                q = PRODUCTS[(0 if group < 5 else 6 if group == 5 else 12) + (j + group) % 6]
                a = 100 + intent * 400 + idx * 7
                b = a + (-3 if j % 2 else 4)
                m = 23 + idx * 3
                topic = (HELD if group == 6 else POLICIES)[j]
                question = template.format(q=q, a=a, b=b, m=m, topic=topic, forbidden=BLOCKED[j].format(a=a))
                args = {
                    "search_products": dict(query=q, max_price=m),
                    "get_product": dict(product_id=a),
                    "compare_products": dict(product_ids=[a, b]),
                    "get_my_order": dict(order_id=a),
                    "search_policies": dict(query=POLICIES[j]),
                }.get(name, {})
                rows.append(
                    dict(
                        id=f"{split.upper()}-{intent}-{group}-{j}",
                        split=split,
                        group=f"{name}-{group}",
                        question=question,
                        expected=dict(name=name, arguments=args),
                    )
                )
    return rows


def validate(rows):
    counts = Counter()
    seen = set()
    ids = set()
    groups = {}
    for row in rows:
        canonical = re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", row["question"]).casefold())
        split = row["split"]
        ref = row["expected"]
        if (
            canonical in seen
            or row["id"] in ids
            or not valid(ref["name"], ref["arguments"])
            or groups.setdefault(row["group"], split) != split
        ):
            raise ValueError("duplicate, split leakage or invalid reference")
        counts[split] += 1
        ids.add(row["id"])
        seen.add(canonical)
    if counts != COUNTS or len(groups) != 56 or digest(rows) != digest(build()):
        raise ValueError("unreviewed dataset")
    return dict(counts)


def checked():
    rows = build()
    validate(rows)
    lock = json.loads(Path(__file__).with_name("manifest.json").read_text())
    if lock != {k: digest([r for r in rows if r["split"] == k]) for k in COUNTS}:
        raise ValueError("manifest drift")
    return rows


def cases(split):
    if split not in COUNTS:
        raise ValueError("split")
    return [r for r in checked() if r["split"] == split]


if __name__ == "__main__":
    print(json.dumps(validate(checked())))


# A second, separately reviewed training arm. All original splits remain immutable.
def additional():
    patterns = {
        "get_my_order": [
            "请定位我这笔订单的配送状态，单号{a}",
            "麻烦看下我编号{a}的购物订单运到哪了",
            "查物流，我购买时的订单号是{a}",
            "我下过一单，单号{a}，想知道有没有出库",
        ],
        "search_products": [
            "想要{q}，把价格高于{m}的过滤掉，恰好这个价也行",
            "想看看不贵于{m}块钱的{q}",
            "买{q}，超过{m}元就算了",
            "有合适的{q}吗？只要{m}块及以下的",
        ],
        "list_my_after_sales": [
            "是已申请的{q}退款进展，不是订单物流，帮我查一下",
            "我已经提交了{q}的换货申请，想知道客服处理到哪里了",
        ],
    }
    rows = []
    for name, items in patterns.items():
        for n, pat in enumerate(items):
            for j, q in enumerate(["手表", "枕头", "音响", "咖啡机", "电池", "铅笔盒"]):
                a = 4101 + n * 200 + j * 23
                m = [103, 143, 159, 201, 206, 312][j] + n * 7
                args = {"search_products": dict(query=q, max_price=m), "get_my_order": dict(order_id=a)}.get(
                    name, {}
                )
                rows.append(
                    dict(
                        id=f"EX-{name}-{n}-{j}",
                        group=f"EX-{name}-{n}",
                        split="train",
                        question=pat.format(a=a, q=q, m=m),
                        expected=dict(name=name, arguments=args),
                    )
                )
    return rows


def training(edition):
    original = checked()
    base = [r for r in original if r["split"] == "train"]
    if edition == "initial":
        return base
    if edition != "focused":
        raise ValueError("unrecognized training edition")
    extra = additional()
    all_rows = original + extra
    seen = {re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", r["question"]).casefold()) for r in all_rows}
    if len(extra) != 60 or len(seen) != len(all_rows) or len(set(r["id"] for r in all_rows)) != len(all_rows):
        raise ValueError("augmentation overlap")
    if {r["group"] for r in extra} & {r["group"] for r in original}:
        raise ValueError("template overlap")
    if not all(
        r["split"] == "train" and valid(r["expected"]["name"], r["expected"]["arguments"]) for r in extra
    ):
        raise ValueError("unreviewed additions")
    return base + extra
