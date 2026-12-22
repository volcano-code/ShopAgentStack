"""Explicit demo only. Names are query hints, never facts or business IDs."""

import json
import re

from .memory_context import _normalize
from .product_comparison import _label
from .shopping_fixture import _task
from .skills import read_only_request
from .supervisor_plan import ambiguous

# Public seed vocabulary from catalog/products.tsv. Confirm every match against this run.
TITLES = (
    "晨白 陶瓷马克杯",
    "澄光 直身玻璃杯",
    "远山 不锈钢保温杯",
    "茶间 玻璃滤茶壶",
    "随行 翻盖随手杯",
    "清夏 冷水壶",
    "浓时 浓缩咖啡杯碟",
    "轻途 运动水瓶",
    "叶语 手柄滤茶器",
    "净杯 长柄杯刷",
    "素日 陶瓷饭碗",
    "月白 平口餐盘",
    "青岚 深口沙拉碗",
    "木作 榉木切菜板",
    "柔焙 硅胶刮刀",
    "鲜存 玻璃保鲜盒",
    "简食 不锈钢餐具套装",
    "沥净 双耳沥水篮",
    "滴澄 玻璃油壶",
    "轻衡 厨房电子秤",
    "叠序 带盖收纳盒",
    "藤间 编织收纳篮",
    "格序 抽屉分隔板",
    "步藏 透明鞋盒",
    "拾光 绒面首饰盘",
    "藏线 桌面理线盒",
    "轻容 折叠洗衣篮",
    "桌序 木质桌面收纳架",
    "换季 衣物压缩袋",
    "轻挂 木质壁挂钩",
    "云棉 纯棉面巾",
    "沐云 纯棉浴巾",
    "织间 亚麻靠垫套",
    "午后 针织盖毯",
    "素眠 纯棉床单",
    "安枕 纯棉枕套",
    "席间 棉麻桌旗",
    "小厨 棉质围裙",
    "餐序 编织餐垫",
    "晚安 立体遮光眼罩",
    "留白 点阵笔记本",
    "顺写 中性笔套装",
    "笔立 金属笔筒",
    "平域 桌面软垫",
    "页停 金属书立",
    "归档 风琴文件夹",
    "页签 彩色便签组合",
    "阅木 折叠阅读架",
    "剪序 办公剪刀",
    "时序 桌面指针钟",
    "轻点 无线鼠标",
    "方寸 有线紧凑键盘",
    "扩界 USB-C 扩展坞",
    "抬望 铝合金电脑支架",
    "立屏 手机桌面支架",
    "织连 USB-C 数据线",
    "护行 电脑内胆包",
    "声栖 耳机支架",
    "清屏 超细纤维擦拭布",
    "理线 硅胶桌边线夹",
    "日携 帆布托特包",
    "城市 轻量双肩包",
    "漫步 小号斜挎包",
    "途整 洗漱收纳包",
    "行格 旅行整理袋套装",
    "晴雨 三折晴雨伞",
    "旅枕 U 形旅行枕",
    "识途 行李挂牌",
    "证序 旅行证件夹",
    "轻装 折叠旅行袋",
    "舒展 TPE 瑜伽垫",
    "稳式 瑜伽砖",
    "轻练 弹力带",
    "松弛 泡沫滚轴",
    "跃动 可调节跳绳",
    "速干 运动毛巾",
    "野餐 折叠野餐垫",
    "小憩 折叠户外凳",
    "岸行 卷口收纳袋",
    "暮营 便携营地灯",
    "枝影 陶瓷花瓶",
    "烛光 无香杯蜡",
    "留影 原木相框",
    "映日 桌面圆镜",
    "纸间 木盖纸巾盒",
    "净手 陶瓷皂液瓶",
    "晨净 陶瓷漱口杯",
    "归家 棉织地垫",
    "衣栖 木质衣架",
    "停门 楔形门挡",
    "植白 陶瓷花盆",
    "细雨 长嘴浇水壶",
    "晨露 玻璃喷雾瓶",
    "松土 园艺小铲",
    "修枝 园艺修枝剪",
    "护植 园艺手套",
    "识苗 竹制植物标签",
    "植台 木质花盆架",
    "育苗 十二格育苗盘",
    "束枝 黄麻园艺绳",
)


def answer(text):
    return {"role": "assistant", "content": text}, {}


def request(name, *calls):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": f"demo_{name}_{i}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
            for i, args in enumerate(calls)
        ],
    }, {}


def named(text):
    hits = []
    for title in TITLES:
        series, _, kind = title.partition(" ")
        if (
            len(series) >= 2
            and series in text
            and (kind[-1:] in text or re.search("对比|比较", text))
        ):
            hits.append((text.index(series), title))
    return [t for _, t in sorted(hits)]


def price(text):
    def number(m):
        a, _, b = m.group().partition("十")
        return str(
            (int("一二三四五六七八九".index(a) + 1) if a else 1) * 10
            + ("一二三四五六七八九".index(b) + 1 if b else 0)
        )

    s = re.sub("[一二三四五六七八九]?十[一二三四五六七八九]?(?=元)", number, text)
    m = re.search(r"(\d+(?:\.\d+)?)元?(?:到|至|-)(\d+(?:\.\d+)?)元", s)
    if m:
        return dict(min_price=float(m[1]), max_price=float(m[2]))
    m = re.search(r"(\d+(?:\.\d+)?)元", s)
    if m and (re.search("预算|不超过|最多|以内|以下|元内|上限", s) or "只有" in s):
        return dict(max_price=float(m[1]))
    return {}


# Retrieval hints are never issued as factual claims. Publish only returned clauses.
TOPICS = (
    ("预览.*(?:多久|多长|过期|分钟|有效|超时)", "预览有效期过期后重新生成"),
    ("预览.*(?:确认|回复|聊天|对话)", "聊天中回复确认页面操作"),
    ("断网|网络中断|掉线|重复提交", "提交后连接中断时先查询原操作状态"),
    ("提交.*(?:完成|已退款|退款成功)", "售后申请已提交客服受理和退款完成"),
    ("银行卡|钱包|转账", "模拟退款不向银行卡支付钱包转账"),
    ("到货破损|包装破损", "到货破损位置包装情况"),
    ("拆封", "拆封商品使用情况和售后原因"),
)


def resolve(messages):
    index = max(i for i, m in enumerate(messages) if m["role"] == "user")
    text = _normalize(messages[index]["content"])
    results = [
        json.loads(m["content"]) for m in messages[index + 1 :] if m["role"] == "tool"
    ]
    compare = messages[0]["content"].startswith("本轮只做商品比较")
    targets = named(text)
    if compare:
        if not targets:
            return None
        if not 2 <= len(targets) <= 3:
            return answer("请明确要比较的两至三款商品。")
        if not results:
            return request(
                "search_products", *(dict(query=t.split()[0]) for t in targets)
            )
        rows = {p["name"]: p["id"] for r in results for p in r.get("products", [])}
        if not all(t in rows for t in targets):
            return answer("未查齐待比较的商品。")
        return request("compare_products", dict(product_ids=[rows[t] for t in targets]))
    # Mixed order/replacement requests belong to the existing supervisor flow.
    if re.search("更大|替代品|大一号|订单.{0,6}售后(?:申请资格|条件)", text):
        return None
    queries = [hint for pattern, hint in TOPICS if re.search(pattern, text)]
    if queries and results and all("evidence" in r for r in results):
        # The policy gate merges all searches, so each tool message can contain
        # the same union. Recover one relevant clause per requested topic.
        hits = {}
        candidates = [h for r in results for h in r["evidence"]]
        for query in queries[:2]:
            grams = {query[i : i + 2] for i in range(len(query) - 1)}

            def score(hit):
                return sum(term in hit["text"] for term in grams)

            best = max(candidates, key=score, default=None)
            if best and score(best) >= 2:
                hits[best["citation_id"]] = best
        if hits:
            extra = "请补充使用情况和售后原因。" if "拆封" in text else ""
            return answer(
                "\n".join(h["text"] + " [" + cid + "]" for cid, h in hits.items())
                + extra
            )
    # Only an explicit, unambiguous affirmative action may create a preview.
    if not results:
        if (
            "订单" in text
            and re.search("列出|最近|近期|所有订单", text)
            and read_only_request(text)
        ):
            return request("list_my_orders", {})
        action = re.search("申请售后|(?:生成|创建|发起)(?:一份|一个)?售后预览", text)
        if action and "原因" in text:
            order = re.search(r"订单(?:号)?#?(\d{1,18})(?!\d)", text)
            reason = re.search("原因[：:是]([^。！？；]+)", text)
            if (
                not order
                or not reason
                or ambiguous(text)
                or read_only_request(text)
                or re.search(
                    r"怎么|如何|是否|[?？]|咨询|(?:不|别|勿|无需).{0,5}(?:生成|申请|创建|发起)",
                    text,
                )
            ):
                return answer("本轮未生成预览，请核对单个本人订单和操作意图。")
            return request(
                "preview_after_sale", dict(order_id=int(order[1]), reason=reason[1])
            )
        if not re.search("别再讲|不要讲", text) and re.search(
            "退货|退款|能.{0,3}退|拆封|破损|售后.*(?:预览|流程|规则|资格|提交|确认)|预览.*(?:过期|有效)",
            text,
        ):
            return request(
                "search_policies",
                *(dict(query=q) for q in (queries or [text[:160]])[:2]),
            )
    if re.search("订单|申请售后|退款|政策|规则|售后进度", text):
        return None
    recent = _task(messages, index).get("recent_products", [])
    if not targets and re.search("刚才那|那款|这款|^它|上面那", text):
        if len(recent) != 1:
            return answer("请明确要重新查询的商品。")
        targets = [recent[0]["name"]]
    keyword = next(
        (
            k
            for k in ("保温杯", "杯刷", "咖啡杯碟", "滤茶壶", "冷水壶", "运动水瓶")
            if k in text
        ),
        None,
    )
    if len(targets) > 1:
        return answer("请说明要查询的单款商品，或明确要求对比。")
    if not targets and not keyword:
        return None
    query = targets[0].split()[0] if targets else keyword
    limits = price(text)
    if not results:
        return request("search_products", dict(query=query, **limits))
    rows = [
        p
        for p in results[-1].get("products", [])
        if (p["name"] in targets if targets else keyword in p["name"])
        and type(p.get("price")) in (int, float)
        and limits.get("min_price", 0)
        <= p["price"]
        <= limits.get("max_price", float("inf"))
    ]
    if not rows:
        return answer("当前查询范围没有能核实符合要求的商品。")
    p = rows[0]
    return answer(
        f"{_label(p['name'])} [{p['evidence_id']}] 标价 {p['price']:.2f} 元，"
        f"{_label(p.get('sub_title') or '')}。{_label(p.get('detail_desc') or '')}"
    )
