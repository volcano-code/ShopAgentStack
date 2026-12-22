"""Parse explicit requirements before retrieving products. Quotes stay local."""

from dataclasses import dataclass, replace
from decimal import Decimal
import re

from . import product_language as language
from . import shopping_decision as rules


@dataclass(frozen=True)
class Constraint:
    slot: int
    field: str
    op: str
    value: str | int
    hard: bool
    quote: str


class NeedClarification(ValueError):
    """A requirement cannot safely be applied to a product."""


_COLORS = (
    "黑色 白色 红色 粉色 蓝色 绿色 黄色 紫色 灰色 棕色 橙色 金色 银色 米色 咖色 "
    "暖白色 雾绿色 沙米色 炭灰色 半透明烟灰色 米白色 鼠尾草绿 原木色 奶油色 "
    "银灰色 浅棕色 浅灰色 雾白色 原麻色 奶油白 暖灰色 燕麦色 米灰色 雾蓝色 "
    "墨绿色 石墨灰 灰蓝色 深灰色 原白色 深绿色 炭黑色 藏蓝色 焦糖色 深棕色 "
    "雾紫色 浅绿色 琥珀色 灰绿色 透明"
).split()
COLOR_ALIASES = {c: c for c in _COLORS}
for _name in _COLORS:
    if not _name.endswith("色") and _name != "透明":
        COLOR_ALIASES[_name + "色"] = _name
    elif len(_name) > 2 and _name not in (
        "原木色",
        "奶油色",
        "燕麦色",
        "琥珀色",
        "焦糖色",
    ):
        COLOR_ALIASES[_name[:-1]] = _name


def _alternatives(words):
    return "|".join(sorted(words, key=len, reverse=True))


_MATERIALS = (
    "玻璃 陶瓷 金属 不锈钢 铝合金 棉 纯棉 棉质 棉麻 亚麻 榉木 木 木质 竹 竹制 "
    "聚酯纤维 尼龙 硅胶 塑料 钢 ABS PP TPE 皮革 真皮 绒布 橡胶 纸"
).split()
_MATERIAL_ALIASES = {"棉质": "棉", "木质": "木", "竹制": "竹"}
_NEGATIVE = (
    "不能要",
    "不想要",
    "不是",
    "不要",
    "排除",
    "不选",
    "不喜欢",
    "不能是",
    "不接受",
    "不考虑",
    "别选",
)
_SOFT = ("最好", "优先", "偏好", "尽量", "首选")
_LOWER = ("最少", "至少", "不低于", "不少于", "大于等于", "≥", ">=")
_UPPER = (
    "最多",
    "不高于",
    "不超过",
    "不能超过",
    "不要超过",
    "至多",
    "小于等于",
    "≤",
    "<=",
)
_TOTAL = r"(?:两件|2件)?(?:合计|共计|总共|总价|总额|总预算|一共|加起来)"
_EACH = r"每[件款个样]|单[件个价]|各自"
_AXIS = {"长": "length", "宽": "width", "高": "height"}
_SCALE = {
    "元": 100,
    "ml": 1,
    "毫升": 1,
    "升": 1000,
    "l": 1000,
    "mm": 1,
    "毫米": 1,
    "cm": 10,
    "厘米": 10,
    "m": 1000,
    "米": 1000,
}
_NUMBER = r"\d{1,5}(?:\.\d{1,3})?"
_UNIT = rf"(?:{_alternatives(_SCALE)})(?![a-z])"
_AMOUNT = re.compile(
    rf"(?<![.\d+\-])(?P<scope>{_TOTAL}|{_EACH})?"
    r"(?P<label>全长|[长宽高]度?|容量|容积|预算|价格|限价|上限)?"
    r"(?:改为|改成|只有|为|是|在)?"
    rf"(?P<op>{_alternatives(_LOWER + _UPPER)})?\s*"
    rf"(?P<low>{_NUMBER})\s*(?:(?P<first>{_UNIT})?\s*[-至到~–]\s*(?P<high>{_NUMBER})\s*)?"
    rf"(?P<unit>{_UNIT})(?P<end>以内|以下|以上|内|起)?",
    re.I,
)
_ATTRIBUTE = re.compile(
    r"(?P<both>都要|都是|都(?=不|排除|别选|只要))?(?P<label>材质|材料|颜色)?"
    rf"(?P<intent>{_alternatives(_NEGATIVE + _SOFT)}|只要|必须|改成|换成|改为)?"
    r"(?(label)(?:是|为|用|要)?|(?:是|为|用)?)"
    rf"(?:(?P<color>{_alternatives(COLOR_ALIASES)})(?!鞋盒|盖)"
    rf"|(?P<material>{_alternatives(_MATERIALS)})(?:材质)?)"
    r"(?P<soft>优先|也行|也可以)?的?"
)
_UNITS = "件个只张副条支把顶本瓶袋台枚块盏根座幅"
PACK = re.compile(
    rf"(?<![.\d+\-十])(?P<count>[一两二三四五六七八九十]|\d{{1,2}})(?P<unit>[{_UNITS}片])装"
)
_COUNT = re.compile(
    rf"(?<![.\d+\-十另一这那])(?P<count>[两二三四五六七八九十]|\d{{1,2}})[{_UNITS}](?!都|不同|装)"
)
_RELAX = re.compile(r"(?:本次|这次)?(?P<field>颜色|材质|容量|预算)不限")
_TRIM = " \t\n，,。;；"


def _scaled(number, unit):
    exact = Decimal(number) * _SCALE[unit]
    if (
        exact <= 0
        or exact != int(exact)
        or (unit == "元" and len(number.partition(".")[2]) > 2)
    ):
        raise NeedClarification("请确认数值和单位。")
    return int(exact)


def _amount(m):
    before, after = m.string[: m.start()].rstrip(), m.string[m.end() :].lstrip()
    if before.endswith(("-", "+", "约", "近")) or after.startswith(
        ("左右", "上下", "到", "至")
    ):
        raise NeedClarification("请确认确切的预算或规格。")
    scope, label, op, end = (m[k] or "" for k in ("scope", "label", "op", "end"))
    unit = m["unit"].lower()
    basket = bool(re.fullmatch(_TOTAL, scope))
    if unit == "元":
        if label and label not in ("价格", "预算", "上限", "限价"):
            raise NeedClarification("请确认金额单位。")
        field = "total" if basket else "price"
    elif scope:
        raise NeedClarification("请确认金额单位。")
    elif unit in ("升", "毫升", "ml", "l") and label in ("", "容量", "容积"):
        field = "capacity"
    elif unit in ("毫米", "厘米", "米", "mm", "cm", "m") and label[:1] in _AXIS:
        field = _AXIS[label[0]]
    elif label == "全长" and unit in ("毫米", "厘米", "米", "mm", "cm", "m"):
        field = "length"
    else:
        raise NeedClarification("请说明限制的是长度、宽度、高度还是容量。")
    low = _scaled(m["low"], (m["first"] or unit).lower())
    if m["high"]:
        high = _scaled(m["high"], unit)
        if (
            basket
            or op
            or end
            or low > high
            or (m["first"] and m["first"].lower() != unit)
        ):
            raise NeedClarification("请确认范围和单位。")
        return field, [("gte", low), ("lte", high)]
    lower = op in _LOWER or end in ("以上", "起")
    upper = op in _UPPER or end in ("以内", "以下", "内")
    if (lower and upper) or (basket and lower):
        raise NeedClarification("请确认预算或规格范围。")
    mode = "gte" if lower else "lte" if upper or unit == "元" else "eq"
    return field, [(mode, low)]


def _attribute(m):
    intent = m["intent"]
    hard = not m["soft"] and intent not in _SOFT
    op = "exclude" if intent in _NEGATIVE else "eq"
    if m["color"] and m["label"] in (None, "颜色"):
        # Never match a suffix of an unknown shade, e.g. 绿色 in 橄榄绿色.
        before = m.string[: m.start()].rstrip()
        if (
            not (m["both"] or intent or m["label"])
            and before
            and not re.search(
                r"(?:[，,。;；:：和与跟、的个只件款要找看选买来挑为是配换]|比较|对比|推荐|需要|偏爱|下单)$",
                before,
            )
        ):
            raise NeedClarification("请确认具体颜色。")
        return "color", COLOR_ALIASES[m["color"]], op, hard
    if m["material"] and m["label"] != "颜色":
        value = m["material"]
        return "material", _MATERIAL_ALIASES.get(value, value), op, hard
    raise NeedClarification("请确认颜色或材质。")


def _material_phrase(m):
    # A request for a title (金属笔筒) or an action (裁纸) is not an
    # independent material requirement. Preserve these words for retrieval.
    if m["label"] or "材质" in m[0]:
        return True
    start = m.start("material")
    if m["intent"] or len(m["material"]) > 1:
        from .fixture_routes import TITLES

        # Keep literal title words, but treat a different material before a
        # unique category suffix as an independent, verifiable requirement.
        if not m["intent"] and not m[0].endswith("的") and not m["soft"]:
            tail = m.string[m.end() :]
            if (
                tail
                and tail[0] not in "，,。;；！？!?"
                and not any(
                    tail.startswith(name[-k:])
                    for name in TITLES
                    for k in range(2, len(name.split(" ", 1)[1]) + 1)
                )
            ):
                return False

        return not any(
            m.string[start:]
            .replace(" ", "")
            .startswith(name.split(" ", 1)[1].replace(" ", ""))
            for name in TITLES
        )
    before, after = m.string[:start].rstrip(), m.string[m.end() :].lstrip()
    return (
        not before or before.endswith(("，", ",", "。", ";", "；", "要", "是", "为"))
    ) and (
        not after or m[0].endswith("的") or m["soft"] or after[0] in "，,。;；！？!?"
    )


def _count(m):
    raw = m["count"]
    return (
        int(raw)
        if raw.isdecimal()
        else "零一二三四五六七八九十".index(raw.replace("两", "二"))
    )


def pack_size(m):
    return f"{_count(m)}{m['unit']}" if _count(m) else None


def _matches(text):
    # Start at each position so a quantity cannot consume the prefix of a total.
    pos = 0
    while pos < len(text):
        m = (
            _AMOUNT.match(text, pos)
            or _RELAX.match(text, pos)
            or _ATTRIBUTE.match(text, pos)
            or PACK.match(text, pos)
            or _COUNT.match(text, pos)
        )
        if not m:
            pos += 1
            continue
        pos = m.end()
        # In "一个装…的", 装 introduces the contents of a container.
        # Keep explicit packaging ("一个装的", "三支装") as a fact to verify.
        if (
            m.re is PACK
            and m["count"] == "一"
            and m["unit"] in "个件只"
            and re.match(r"(?!的)[一-鿿]{1,12}?的", text[pos:])
        ):
            continue
        if m.re is _ATTRIBUTE and m["material"] and not _material_phrase(m):
            continue
        yield m


def _clean(text, matches):
    parts = []
    start = 0
    for m in matches:
        parts.append(text[start : m.start()])
        start = m.end()
        if text.startswith("的", start):
            start += 1
    parts.append(text[start:])
    clean = "".join(parts).strip(_TRIM)
    return "它" if clean == "它的" else clean


def strip_constraints(text: str) -> str:
    """Keep unrecognised text for the original privacy and business filters."""
    accepted = []
    for m in _matches(text):
        try:
            if m.re is _AMOUNT:
                _amount(m)
            elif m.re is _ATTRIBUTE:
                _attribute(m)
        except NeedClarification:
            continue
        # Preserve Chinese packaging cues for retrieval. Digits must stay local.
        if m.re is PACK and not m["count"].isdecimal() and m["unit"] not in "件个":
            continue
        accepted.append(m)
    return _clean(text, accepted)


def _second_start(text):
    boundary = language.BOUNDARY.search(text)
    if boundary:
        return boundary.end()
    boundary = language.WEAK.search(text)
    if boundary:
        from .fixture_routes import TITLES

        def identify(part):
            return [name for name in TITLES if name[-2:] in part]

        if len(language.segment(text.replace("，", ","), identify)) == 2:
            return boundary.end()
    return None


def _validate(clean):
    if re.search(
        r"\d|预算|上限|限价|总价|合计|共计|总额|至少|至多|不超过|约$|大于|小于|高于|低于|不到"
        r"|超过|少于|多于|容量|容积|材质|材料|[一二三四五六七八九十百千]元"
        r"|[零一二两三四五六七八九十百千]+(?:厘米|毫米|毫升|升|米)|两[个件]不同"
        r"|(?:只要|不要|必须是|改成|换成)[一-鿿]{0,4}[青黑白红蓝黄绿紫橙金银粉灰棕](?:的|款|$)"
        r"|必须是|必须为|必须用|只接受|不能|不可|不应|不许|不得|不准|(?<!分)别给|不含|排除|拒绝|避免|前者|后者|第[一二12][个款件]"
        rf"|[零十百千][{_UNITS}]|各(?=[件个，,]|$)"
        r"|(?<!彩)色(?!彩)|[<>±¥￥≈]|[长宽高]度(?:为|要|是)",
        clean,
    ):
        raise NeedClarification("请明确商品的颜色、材质或带单位的数值。")


def _conditions(text, matches, paired, boundary):
    prefix_end = boundary
    for m in matches:
        slot = int(boundary is not None and m.start() >= boundary)
        quote = m[0].strip()
        if m.re is _RELAX:
            continue
        # Shared suffixes require an explicit scope. A trailing requirement
        # cannot be assumed to belong only to the last named product.
        if slot and not (m.re is _AMOUNT and m["unit"] == "元"):
            shared = m.re is _ATTRIBUTE and m["both"]
            if not shared and text[prefix_end : m.start()].strip(_TRIM):
                raise NeedClarification("请把每款的规格和件数写在对应品名前。")
            prefix_end = m.end()
        if m.re is _ATTRIBUTE:
            field, value, op, hard = _attribute(m)
            for target in (0, 1) if paired and m["both"] else (slot,):
                yield Constraint(target, field, op, value, hard, quote)
        elif m.re in (_COUNT, PACK):
            value = pack_size(m) if m.re is PACK else _count(m)
            if not value:
                raise NeedClarification("请确认所需数量。")
            field = "pack_size" if m.re is PACK else "quantity"
            yield Constraint(slot, field, "eq", value, True, quote)
        else:
            field, limits = _amount(m)
            if field == "total":
                if (
                    paired
                    and quote.startswith(("两件", "2件"))
                    and any(v.re is _COUNT for v in matches)
                ):
                    raise NeedClarification("请确认两款的件数和整单上限。")
                if not paired and quote.startswith(("两件", "2件")):
                    yield Constraint(0, "quantity", "eq", 2, True, quote[:2])
                slots = (-1,)
            elif field == "price" and paired:
                if not m["scope"]:
                    raise NeedClarification("预算是每件上限，还是两件合计上限？")
                slots = (0, 1)
            else:
                slots = (slot,)
            for target in slots:
                for op, value in limits:
                    yield Constraint(target, field, op, value, True, quote)


def _consistent(items):
    if sum(c.field == "total" for c in items) > 1:
        raise NeedClarification("请确认整单预算上限。")
    if any(c.field == "quantity" and c.value > 1 for c in items) and any(
        c.field == "price" and not re.search(_EACH, c.quote) for c in items
    ):
        raise NeedClarification("预算是每件上限，还是合计上限？")
    for c in items:
        if not c.hard:
            continue
        for other in items:
            if not other.hard or (c.slot, c.field) != (other.slot, other.field):
                continue
            if (
                c.op == "eq"
                and other.op == "exclude"
                and c.value == other.value
                or c.op == other.op == "eq"
                and c.value != other.value
                or c.op == "gte"
                and other.op == "lte"
                and c.value > other.value
            ):
                raise NeedClarification("请确认同一商品的限制条件。")


def parse_constraints(
    text: str, previous: tuple[Constraint, ...] = ()
) -> tuple[Constraint, ...]:
    """The host passes previous only for the same active shopping task."""
    if re.search("两[件个]都(?:用|想|看|能)", text) and not _second_start(text):
        raise NeedClarification("请分别说明两件商品。")
    if re.search("给别人买|换个需求|改买|改看|换看", text):
        previous = ()
    only = re.search("只买第([一二])[款件个]", text)
    if only:
        selected = int(only[1] == "二")
        previous = tuple(
            replace(c, slot=0) if c.slot == selected else c
            for c in previous
            if c.slot in (-1, selected)
        )
    if re.search(
        rf"[一二三四五六七八九十两百千万零0-9]{{2,}}[{_UNITS}](?<![0-9]{{2}}[{_UNITS}])"
        r"|[一二三四五六七八九十两百零0-9][套餐组对箱包盒打双份批颗粒卷桶捆扎]|[两二三四五六七八九十0-9]排"
        # Individual units need an explicit pack size before they can be
        # mapped to a saleable SKU. Never charge four packs for four pens.
        r"|[一两二三四五六七八九十0-9]支(?!装)|双份|双倍|成双|加倍"
        rf"|[两二三四五六七八九十0-9][{_UNITS}](?:都(?!想看|看看|要看)|不同|装(?!$|[的，,。]))"
        rf"|(?:能放|装下|容纳|放下|收纳|用来放|可装|存放|装入).{{0,3}}[两二三四五六七八九十0-9][{_UNITS}]",
        text,
    ):
        raise NeedClarification("请用明确的件数说明数量。")
    matches = list(_matches(text))
    clean = _clean(text, matches)
    _validate(clean.replace("只买第二款", "").replace("只买第一款", ""))
    if re.search(
        rf"(?:各|每款|每样|每种|分别|都)[要买选来]?(?:[两二三四五六七八九十]|[0-9]+)[{_UNITS}]",
        text,
    ):
        raise NeedClarification("请分别说明各款所需的数量。")
    # Retrieval discards the rejected clause, but still uses its product
    # name for exclusions. Never apply a rejected count to the new product.
    if rules.NEG.search(clean):
        switch = rules.SWITCH.search(text) or re.search("[，,。;；]", text)
        if switch and rules.NEG.search(strip_constraints(text[: switch.start()])):
            prior = [m for m in matches if m.start() < switch.start()]
            if prior:
                if any(m.re not in (_COUNT, PACK) for m in prior):
                    raise NeedClarification("请说明新商品的规格和预算。")
                text = text[switch.end() :]
                matches = list(_matches(text))
    boundary = _second_start(text)
    paired = boundary is not None or any(c.slot == 1 for c in previous)
    new = tuple(_conditions(text, matches, paired, boundary))
    reset = {"颜色": "color", "材质": "material", "容量": "capacity", "预算": "price"}
    dropped = {reset[m["field"]] for m in matches if m.re is _RELAX}
    if "price" in dropped:
        dropped.add("total")
    changed = {(c.slot, c.field) for c in new}
    kept = (
        c
        for c in previous
        if c.field not in dropped and (c.slot, c.field) not in changed
    )
    result = tuple(
        sorted((*kept, *new), key=lambda c: (c.slot == -1, c.field == "price", c.slot))
    )
    _consistent(result)
    return result
