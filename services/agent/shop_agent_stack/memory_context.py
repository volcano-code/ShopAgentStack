"""Projection of confirmed shopping defaults into *one* product request.

The editor may suggest values from this message alone. The runtime never extracts
defaults from previous messages, assistant output, product data or task snapshots.
Only key names are returned as display metadata. No memory mutation lives here.
"""
import os
import re
import sqlite3
import unicodedata

from . import memory_scope, shopping_memory
from .store import StoreError

OPTIONS = shopping_memory.OPTIONS
_REQUEST = re.compile(r"记住|记一下|记下|记着|保存.{0,5}偏好|以后都|下次也")
_IGNORE = re.compile(
    r"(?:本次|这次|本轮|今天)?(?:先)?(?:忽略|跳过|不用|不考虑|别用|不要用|不要参考|别参考|不参考|关闭|停用).{0,6}(?:偏好|记忆|喜好|习惯)"
    r"|(?:先)?不按.{0,6}(?:偏好|习惯)|不要个性化")
_PRIVATE = re.compile(r"订单|密码|口令|账号|账户|身份证|验证码|确认码|银行卡|凭据|密钥|电话|手机号码|地址|退款|令牌|授权|api.?key|token", re.I)
_NOT_SALES = re.compile(r"订单|物流|快递|支付|取消|退货|退款|售后|保修|退换|条款|政策|规则|无理由|换货|退回|能退|拒收|运费|赔付|维修|工单|投诉|发票")
_SHOP = re.compile(r"推荐|搜索|搜一下|查找|选购|挑选|挑[一几两款个件]|买|对比|比较|换[一个款成]|找[一几款个件]|选[哪个一两款]|哪[款个件].{0,8}(?:好|合适|更)|有什么区别")
_MATERIAL = re.compile(r"不锈钢|玻璃|陶瓷|塑料|木质|硅胶|金属|木头|纯棉|棉质|竹制|钛|铝合金|皮革|材质|材料|树脂|聚丙烯|\bPP\b", re.I)
_STYLE = re.compile(r"风格|款式|样式|简约|复古|运动|可爱|极简|商务|简洁|北欧|中式|工业风")
_CATEGORY = re.compile(
    r"杯|饮具|耳机|背包|键盘|台灯|雨伞|保温壶|水壶|茶壶|收纳|鼠标|音箱|笔记本|手机|背袋|桌椅|厨具|衣服|鞋|文具|充电器"
    r"|(?:推荐|搜索|搜一下|查找|想买|选购|挑选|找)(?:给我|几款|一款|一件|一个|一把|两款)?(?!商品|产品|东西|好物|礼物|一下|几款|一款|一件|一个|一把|两款)[\u4e00-\u9fff]{2,}")
_NEG = re.compile(r"(?:不(?:太|再|怎么)?喜欢|不想要|不想买|不爱|不要|避免|避开|不选|讨厌|排除|拒绝|不买|不考虑|别选|不接受)(?:用|买|选|的)?$")
_POS = re.compile(r"(?:喜欢|最爱|偏爱|偏好|优先(?:考虑)?|常买|想买|想要|选购|偏向|常用|爱买|爱用|只要|首选|爱)(?:选|用|买|的)?$")


def _normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


NOTICE = "请打开“购物偏好”核对并确认修改。聊天回复无法保存或删除账户偏好。"


def management_request(text):
    return bool(_REQUEST.search(_normalize(text)))


def claims_change(text):
    # Defensive check only. The management API is the sole source of receipts.
    return bool(re.search(
        r"(?:已|帮你|为你|我会|我将|成功|替你).{0,9}(?:记住|记下|记在|牢记)"
        r"|(?:记住|记下)(?:了|啦|你的)|(?:偏好|记忆|喜好|习惯).{0,9}(?:已|成功|保存|更新|删除|清空|存好|记录)"
        r"|(?:保存|更新|删除|清空|记录|存储|添加|修改|更改).{0,16}(?:偏好|记忆|喜好|习惯)",
        _normalize(text)))


def propose(message: str) -> dict:
    """Pre-fill a confirmation dialog, never silently infer or store a preference."""
    text = _normalize(message)
    if (memory_scope.recipient(text) != "self" or not _REQUEST.search(text) or _PRIVATE.search(text) or _IGNORE.search(text)
            or re.search(r"这次|本次|临时|送人|给朋友|仅限|删除|忘掉|忘记|清空|撤销|(?:不|别|勿|无需)[^。,.!?]{0,6}(?:记|存)", text)):
        return {}
    found = {}
    for part in re.split(r"[。.,，;；!！?？\n]", text):
        for key in ("material", "style", "category"):
            matches = [(part.index(v), v) for v in OPTIONS[key] if v in part]
            for index, value in sorted(matches):
                prefix = part[:index]
                target = key
                if _NEG.search(prefix):
                    if key != "material":
                        continue
                    target = "avoid_material"
                elif not _POS.search(prefix):
                    # Ambiguous alternatives are safer left blank for manual input.
                    if len(matches) > 1:
                        return {}
                    continue
                if target in found and found[target] != value:
                    return {}
                found[target] = value
    return found if shopping_memory.valid_values(found) else {}


def _meta(state, used=(), overridden=()):
    return {"state": state, "applied_keys": sorted(used), "overridden_keys": sorted(overridden)}


def _eligible(text, task):
    if _NOT_SALES.search(text) or _PRIVATE.search(text) or _REQUEST.search(text):
        return False
    return bool(_SHOP.search(text) or
                (task.get("recent_products") and re.search(r"还有|换个|类似|便宜|贵点|再来", text)))


def constraints(text, task):
    facts = task.get("facts", {})
    return [text] + [_normalize(facts[k]["quote"]) for k in
                     ("requirements", "usage", "category", "product_model") if k in facts]


def resolve(snapshot: dict, task: dict, message: str) -> tuple[dict, dict]:
    """A narrower or conflicting current constraint shadows the whole attribute."""
    if snapshot.get("enabled") is not True:
        return {}, _meta("off")
    text = _normalize(message)
    if not _eligible(text, task):
        return {}, _meta("irrelevant")
    allowed = {i["key"]: i["value"] for i in snapshot.get("items", [])
               if i.get("value") in OPTIONS.get(i.get("key"), ())}
    if not allowed:
        return {}, _meta("irrelevant")
    if not shopping_memory.valid_values(allowed):
        return {}, _meta("unavailable")
    facts = task.get("facts", {})
    signals = constraints(text, task)
    suppressed = set()
    recipient = memory_scope.recipient("，".join(signals), recent=bool(task.get("recent_products")))
    if (any(_IGNORE.search(s) for s in signals) or not recipient
            or recipient != snapshot.get("recipient", "self")):
        suppressed.update(allowed)
    if any(_MATERIAL.search(s) for s in signals):
        suppressed.update(("material", "avoid_material"))
    if any(_STYLE.search(s) for s in signals):
        suppressed.add("style")
    if ("category" in facts or "product_model" in facts or task.get("recent_products")
            or _CATEGORY.search(text)):
        suppressed.add("category")
    applied = {k:v for k,v in allowed.items() if k not in suppressed}
    return applied, _meta("applied" if applied else "overridden", applied, suppressed.intersection(allowed))


def for_run(store, member, task, message, enabled):
    if not enabled:
        return {}, _meta("off")
    if not _eligible(_normalize(message), task):
        return {}, _meta("irrelevant")
    try:
        from .memory_recall import MemoryRecall, MODES
        mode = os.getenv("SHOP_AGENT_STACK_RECALL", "combined")
        return MemoryRecall(store).recall(member,message,task=task,mode=mode if mode in MODES else "structured")
    except (StoreError, sqlite3.Error, OSError):
        # Optional data. Do not retry, expose DB details or revive a cached copy.
        return {}, _meta("unavailable")
