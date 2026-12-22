"""Bounded Chinese routing for the local cup-replacement and return-guidance demo."""
from dataclasses import dataclass
import re

from . import memory_context, memory_scope, shopping_memory
from .supervisor_product import cents


@dataclass(frozen=True)
class Plan:
    branch: str
    order_id: int | None
    sku: str | None
    replacement: bool
    policy: bool
    ratio: int | None
    cap: int | None
    required: str | None
    avoid: str | None
    shopping_query: str

    @property
    def initial(self):
        if self.branch == "direct":
            return ()
        return ("order", "policy") if self.policy else ("order",)


ORDER_ID = re.compile(r"订单(?:号|编号|ID)?[为:#]*O?(\d{1,18})(?!\d)", re.I)
SKU = re.compile(r"SKU[:#]?([a-z0-9_.-]{1,50})", re.I)


def ambiguous(message):
    text = memory_context._normalize(message)
    ids = ORDER_ID.findall(text)
    return (len(ids)>1 or "0" in ids or len(SKU.findall(text)) > 1
            or bool(re.search(r"订单.{0,18}(?:(?:和|、|与|或者?)[Oo#]?|[,/][Oo#])\d", text))
            or bool(re.search(r"订单(?:号|编号|ID|[为:#]*O?\d)",text,re.I) and not ids)
            or bool("SKU" in text.upper() and not SKU.search(text)))


def plan_for(message, task=None):
    text = memory_context._normalize(message)
    task = task or {}
    ref = task.get("replacement") or {}
    if ambiguous(message):
        return None
    ids = ORDER_ID.findall(text)
    oid = int(ids[0]) if ids else None
    sku = SKU.search(text)
    asking = re.sub(r"(?:暂时|先)?(?:别|不|不要|不用|无需)(?:提交|申请|办理|发起|预览)?售后", "", text)
    policy = bool(re.search(r"售后|退货|退换|规则|政策", asking))
    cup = "杯" in text or "水瓶" in text
    if re.search(r"背包|键盘|台灯|手机|耳机|衣服|鼠标|鞋子|雨伞", text):
        return None
    order = bool(re.search(r"订单|上次买|上次购|原来.*实付|原实付", text))
    replace = order and bool(re.search(r"更大|大一[号点]|更高容量|替代|换成|再找", text))
    follow = (not order or (oid is not None and ref.get("ask_order"))) and ref and re.search(
        r"这次|给朋友|也可以|改成|换个|预算|上限|不超过|SKU|订单", text, re.I)
    if follow:
        replace = True
        if not ref.get("ask_order"):
            oid = oid or task.get("verified_order_id")
    if not (replace or (order and policy) or
            (cup and not order and not policy and re.search(r"推荐|找|看|买|选购|搜索", text))):
        return None
    branch = ("parallel_then_dependent" if replace else "parallel") if policy else (
        "dependent" if replace else "direct")
    amounts = re.findall(r"(?<![.\d])(\d{1,8}(?:\.\d{1,2})?)元", text)
    cap = min((cents(v) or 0 for v in amounts), default=None)
    if "元" in text and not amounts:
        cap = 0
    percent = re.search(r"(?<![.\d])(\d{1,3})%", text)
    ratio = int(percent[1]) if percent else 120 if re.search(r"(?:贵|加)两成", text) else None
    if follow and ratio is None and "%" not in text and cap is None:
        ratio = ref.get("ratio")
        cap = ref.get("user_cap")
    if ratio is not None and not 1 <= ratio <= 500:
        ratio = None
    positive = negative = None
    for match in re.finditer("|".join(shopping_memory.OPTIONS["material"]), text):
        if memory_context._NEG.search(text[:match.start()]):
            negative = match[0]
        elif not re.match(r"(?:也行|也可以|可以|也能接受)", text[match.end():]):
            positive = match[0]
    # Restrict the projection to the shopping purpose. No order identifier,
    # complaint text, grant, policy or raw transcript reaches the product role.
    # Decide whether personal defaults are safe before stripping recipient and follow-up cues.
    signals = "，".join(memory_context.constraints(text, task))
    override = (memory_context._IGNORE.search(text)
                or memory_scope.recipient(signals, recent=bool(task.get("recent_products"))) != "self")
    from .memory_recall import projection_cue
    projection = "推荐一款水杯" + projection_cue(message)
    if override:
        projection += "，本次忽略长期偏好"
    if memory_context._MATERIAL.search(text):
        projection += "，本次指定材质"
    if memory_context._STYLE.search(text):
        projection += "，本次指定风格"
    return Plan(branch, oid, sku[1] if sku else None, replace, policy, ratio,
                cap, positive, negative, projection)


def project(preferences, plan, task):
    if not preferences or not shopping_memory.valid_values(preferences):
        return {}
    snap = {"enabled":True, "items":[{"key":k, "value":v} for k,v in preferences.items()]}
    return memory_context.resolve(snap, task, plan.shopping_query)[0]
