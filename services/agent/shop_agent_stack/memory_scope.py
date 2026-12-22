"""Conservative routing for a closed set of user-confirmed shopping scopes."""
import re

from . import shopping_memory

_PEOPLE = {
    "father": re.compile(r"爸爸|父亲|老爸|我爸|给爸|帮爸|为爸"),
    "mother": re.compile(r"妈妈|母亲|老妈|我妈|给妈|帮妈|为妈"),
    "friend": re.compile(r"朋友|好友"),
    "self": re.compile(r"自己|自用|本人|我用|我(?:和|与|跟|、)|(?:和|与|跟|、)我"),
}
_UNKNOWN = re.compile(
    r"女朋友|男朋友|小朋友|爸妈|父母|家人|长辈|孩子|同学|同事|老婆|老公|爱人|"
    r"女儿|儿子|老师|领导|对象|亲戚|兄弟|姐妹|哥哥|姐姐|弟弟|妹妹|外婆|爷爷|奶奶|"
    r"丈母娘|岳父|岳母|外公|媳妇|舅舅|外甥|侄[女子]|别人|他人|闺蜜|送人|其他人"
)
_GIFT = re.compile(
    r"送|礼物|礼品|给(?!我|自己|本人)|帮(?!我|忙|自己)|为(?!我|自己|了|[0-9])|"
    r"(?:给|帮|为)我(?!记|保存|推荐|买|挑|选|找|搜|看|下单|查|换|比较|对比|[一几两]|$)"
)
_PAIR = re.compile(r"(?:爸爸?|妈妈?|父亲|母亲|朋友|好友)(?:和|跟|与|、|以及)")
_FOLLOW = re.compile(r"再|另|换|其他|其余|还有|类似|便宜|贵点|这[款个件]|那[款个件]")
_ACCESSORY = re.compile(r"(?:耳机|背包|键盘|台灯|杯)(?:的)?(?:防雨罩|保护套|收纳盒|收纳包|配件|防尘罩|充电盒|替换件)")
_DIRECT = {"办公":"desk", "通勤":"commute", "户外":"hike"}
NEGATED = re.compile(r"不(?!超过|锈钢)|别|非|无需|排除|避免")
# Lexical inventory only. Structural mode must not load the vector table or infer
# which purpose an indirect term means. A test pins both vocabularies together.
CUES = tuple("通勤 上班路上 坐地铁 公交 乘车 地铁 赶早班 写字楼 工位 办公室 书桌 办公 桌面 公司 "
             "开会 户外 登山 远足 爬山 徒步 露营 郊游 野营".split())


def recipient(text, *, recent=False):
    """Omission means self only on a fresh request. Decline ambiguous gifts."""
    people = [key for key, pattern in _PEOPLE.items() if pattern.search(text)]
    if len(people) > 1 or _UNKNOWN.search(text) or _PAIR.search(text):
        return None
    if re.search(r"(?:不是|不要|不想|别|并非)(?:送)?给", text):
        return None
    who = people[0] if people else None
    for pronoun, target in (("他", "father"), ("她", "mother")):
        if re.search(rf"(?:[给帮为]{pronoun}|{pronoun}用)", text) and who != target:
            return None
    if who:
        return who
    if _GIFT.search(text) or (recent and _FOLLOW.search(text)):
        return None
    return "self"


def category(text):
    found = {v for v in shopping_memory.OPTIONS["category"] if v in text}
    if "杯" in text:
        found.add("水杯")
    return next(iter(found)) if len(found) == 1 else None


def cues(text):
    # Prefer the longest phrase in nested matches such as 坐地铁 and 地铁.
    terms = [term for term in CUES if term in text]
    return [t for t in terms if not any(t != other and t in other for other in terms)]


def merge(snapshot, text, selected, *, recent=False):
    """Layer only applicable records. Never widen a gift to personal defaults."""
    who, item = recipient(text, recent=recent), category(text)
    if not who or _ACCESSORY.search(text):
        return {}, set(), None
    values = {}
    if who == "self":
        values.update((r["key"], r["value"]) for r in snapshot["items"])
    scenes = {r["scene"]:r["values"] for r in snapshot.get("scopes", ())
              if r["recipient"] == who and r["category"] == item}
    defaults = scenes.pop("any", {})
    values.update(defaults)
    specific = {}
    # Legacy material scenes were always personal, semantic and cup-only.
    if who == "self" and item == "水杯" and "material" not in defaults:
        for row in snapshot.get("scenes", ()):
            if row["scene"] == selected and row["material"] != values.get("avoid_material"):
                specific["material"] = row["material"]
    terms = cues(text)
    if len(terms) == 1 and not NEGATED.search(text):
        purpose = _DIRECT.get(terms[0], selected)
        if purpose:
            specific.update(scenes.get(purpose, {}))
        else:
            # An unresolved purpose could override a broader default. Abstain
            # on those fields instead of applying a potentially wrong default.
            for candidate in scenes.values():
                for key in candidate:
                    values.pop(key, None)
    values.update(specific)
    if values.get("material") == values.get("avoid_material"):
        values.pop("material", None)
    return values, specific.keys() & values.keys(), who
