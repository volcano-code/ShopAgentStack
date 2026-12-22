"""Closed-catalogue shopping constraints. Only canonical public hints reach inference."""

from dataclasses import dataclass
from decimal import Decimal
import re

# The right-hand side must be a published cue. Never forward arbitrary matches.
ALIASES = {
    "量食材重量|称东西|秤重量|称份量": "称重",
    "去茶垢|清理杯子|清洁瓶子|刷洗杯子": "清洁水杯",
    "保暖饮品|喝热水|装热水": "热饮",
    "冷藏饭菜|装剩菜|装饭菜": "冷藏",
    "修剪树枝|剪树枝|修整花木": "剪枝",
    "花盆浇水|给绿植浇水|浇盆栽": "浇花",
    "补妆|看妆容|整理仪容": "梳妆",
    "防止淋雨|避雨": "挡雨",
    "遮眼|挡光睡觉|睡眠挡光": "遮光",
    "擦干全身|洗完澡擦身": "擦身体",
    "垫高笔记本|升高笔记本|抬升笔记本": "垫高电脑",
    "录入文字|输入文字": "电脑打字",
    "整理鞋子|收鞋": "装鞋",
    "压缩棉被|压缩被褥": "压缩衣物",
    "行李标识|辨认行李": "识别行李",
    "帐内照明|露营用灯": "露营照明",
}
PROTECTED = re.compile(
    r"购物车|购物袋|结算|预览|订单|售后|支付|下单|提交|购买确认|退款|物流|退掉|退货|取消|付款|代购|结账|加购|拍下|发货|收货|账户|手机号码|地址|电话|密码|发票|验证码"
    r"|鼠标垫|杯套|杯盖|键盘膜|键帽|键盘套|鼠标套|保护[壳膜套]|配件|替换装|备用件|电池|收纳包|充电器|转接头|鼠标线|键盘线"
)
BLOCK = re.compile(
    PROTECTED.pattern + r"|合计|共计|总共|总价|总预算|一共|加起来|至少|不低于|高于|元起|小于|不到|低于|[<>±¥￥]|[一二三四五六七八九十百千]+元"
    r"|三[个件款样种]|[或还]是|或者"
)
NEG = re.compile(
    r"不[要买看用选想找]|不再|不需要|不考虑|不打算|不喜欢|(?<!分)别(?:选|要|买|找|推荐|看|给)|排除|去掉|算了|先放下|放一边|放弃|暂缓|先不|并非|不是|无需|除了"
)
SWITCH = re.compile(
    r"改成|换成|改看|换看|改要|改选|换为|改为(?!\d)|改买|换个|改找|换一[个件款]"
)
JOIN = re.compile(
    r"以及|还有(?!吗)|和|与|、|及其|跟|搭配|再配|配一|再加|加上|另外|另一个|另一件|还要|再来|再选|再给|顺便|加一|加购|\+"
)
DUAL = re.compile(
    r"两[个件款样种]|各[选要买来挑]|分别|整套|一套|成套|对比|比较|哪个|哪件|哪款|组合购买"
)
MONEY = re.compile(r"(?<![.\d+-])\d{1,5}(?:\.\d{1,2})?元")
SINGLE = re.compile(
    r"(?:刚才|之前|上面|前面)?(?:它|上一个|那款|这款|那件|这件)(?:的|现在|预算|价格|多少钱|还有吗|什么价格|只有|改为|改成|以内|能买到吗|可以吗|\d|元|[.,?。])*"
)


@dataclass(frozen=True)
class Decision:
    route: str = "clarify"
    targets: tuple[int, ...] = ()
    cues: tuple[str, ...] = ()
    reason: str = "scope"

    def accepts(self, indices):
        return (
            bool(self.targets)
            and len(indices) == len(self.targets)
            and all(type(i) is int for i in indices)
            and set(indices) == set(self.targets)
        )

    def notice(self, default):
        return {
            "pair": "请分别说明两件商品的名称或用途。两件都能核实后再一起展示。",
            "negative": "请直接说明现在需要的商品或用途，已排除的商品不会作为本轮推荐。",
            "budget": "请给出一个明确的单件预算上限，例如每件不超过 100 元。",
            "mismatch": "候选商品未能匹配全部需求，请补充具体的商品名称。",
        }.get(self.reason, default)


def mentions(text, names, cues):
    """Return ordered, unique categories, canonical hints and literal targets."""
    found = []
    direct = set()
    for i, title in enumerate(names):
        series, kind = title.split(" ", 1)
        # A packaged set may also be named by its contents, e.g. 中性笔.
        words = [series, *(kind[-k:] for k in range(2, len(kind) + 1))]
        if kind.endswith("套装") and len(kind) >= 4:
            words.append(kind[:-2])
        for word in words:
            if word in text and sum(word in n for n in names) == 1:
                found.append((text.index(word), i))
                direct.add(i)
                break
    hints = {c: text.index(c) for c in cues if c in text}
    for pattern, c in ALIASES.items():
        match = re.search(pattern, text)
        if match:
            hints.setdefault(c, match.start())
    for c, pos in hints.items():
        matches = [i for i, name in enumerate(names) if cues[c] in name]
        if len(matches) != 1:
            return (), (), set()
        found.append((pos, matches[0]))
    return (
        tuple(dict.fromkeys(i for _, i in sorted(found))),
        tuple(hints),
        direct,
    )


def decide(text, recent, names, cues):
    if not text or len(text) > 160 or BLOCK.search(text):
        return Decision()
    text = text.replace("不要超过", "不超过")
    money = MONEY.findall(text)
    if re.search("超过", text.replace("不超过", "")) or (
        re.search(r"\d|预算|上限|限价", text)
        and (len(money) != 1 or re.search(r"\d", MONEY.sub("", text)))
    ):
        return Decision(reason="budget")
    if SINGLE.fullmatch(text):
        if len(recent) == 1 and recent[0]["name"] in names:
            return Decision(
                "recent", (names.index(recent[0]["name"]),), reason="reference"
            )
        return Decision()
    excluded = set()
    shifted = False
    if NEG.search(text) or SWITCH.search(text):
        parts = SWITCH.split(text)
        if len(parts) == 1:
            parts = re.split(r"[,。;]", text, maxsplit=1)
        if len(parts) != 2 or not parts[1] or "元" in parts[0] or NEG.search(parts[1]):
            return Decision(reason="negative")
        before, text = parts
        excluded.update(mentions(before, names, cues)[0])
        if not excluded and NEG.search(before):
            excluded.update(
                i for i, n in enumerate(names) if any(p["name"] == n for p in recent)
            )
        shifted = True
    # Count independently expressed needs before considering a proposal.
    chunks = [p.strip(",。;") for p in JOIN.split(text)]
    if len(chunks) > 2:
        return Decision(reason="pair")
    targets, hints, direct = mentions(text, names, cues)
    if excluded.intersection(targets):
        return Decision(reason="negative")
    dual = bool(DUAL.search(text)) or len(chunks) > 1 or len(targets) > 1
    if dual:
        if len(targets) != 2 or (
            len(chunks) == 2
            and any(len(mentions(p, names, cues)[0]) != 1 for p in chunks)
        ):
            return Decision(reason="pair")
        if money and not re.search("每[件款个样]|单[件个价]|各自", text):
            return Decision(reason="budget")
        return Decision(
            "literal" if len(direct) == 2 else "constraints", targets, reason="pair"
        )
    if len(targets) != 1 or len(hints) > 4:
        return Decision()
    if direct or shifted:
        return Decision(
            "literal" if direct else "constraints",
            targets,
            reason="switch" if shifted else "title",
        )
    return Decision("model", targets, hints, "use")


def budget_receipt(text, products):
    """Only live re-read facts justify a refusal. Never reuse them as recommendations."""
    cap = Decimal(MONEY.search(text)[0][:-1])
    items = []
    for product in products:
        price = Decimal(str(product["price"]))
        if price > cap:
            items.append(
                dict(
                    evidence_id=product["evidence_id"],
                    name=product["name"],
                    price=f"{price:.2f}",
                    excess=f"{price - cap:.2f}",
                )
            )
    if not items:
        raise ValueError("missing budget evidence")
    answer = [f"超出本轮预算，本轮不推荐。每件上限 {cap:.2f} 元。"]
    for item in items:
        answer.append(
            f"{item['name']} [{item['evidence_id']}] 本次查询标价 {item['price']} 元，超出 {item['excess']} 元。"
        )
    return dict(cap=f"{cap:.2f}", items=items), "\n".join(answer)
