"""Opt-in, read-only selector. Map public hints to current products only through MCP."""

import asyncio
import os
import re
import unicodedata
from hashlib import sha256

from . import context, local_planner, product_recall, semantic_selection, tools
from .product_language import constraint_text
from dataclasses import asdict
from .product_budget import assess
from .product_evidence import available_at_display_price
from .product_constraints import (
    Constraint,
    NeedClarification,
    parse_constraints,
    strip_constraints,
)
from .fixture_routes import TITLES
from .shopping_decision import Decision, decide, budget_receipt

PROVIDER = "local_shop"
NAMES = tuple(
    TITLES[i - 1]
    for i in (
        3,
        8,
        10,
        14,
        16,
        20,
        24,
        29,
        32,
        40,
        41,
        47,
        51,
        52,
        54,
        56,
        66,
        68,
        71,
        75,
        80,
        84,
        92,
        95,
    )
)
READS = frozenset({"search_products", "compare_products", "get_product"})
MENU = "\n".join(f"{chr(65 + i)} {name}" for i, name in enumerate(NAMES))
VERSION = sha256(MENU.encode()).hexdigest()[:16]
NOTICE = "这次没有足够依据推荐商品。请说明一到两件商品的名称或具体用途。这里只支持目录内的只读选购。"
# A finite vocabulary is also the outbound data boundary. No dialogue or identifiers
# are placed into the model prompt. These words are never used as product facts.
USES = (
    ("保温|热饮|热茶|水温|泡茶", "保温杯"),
    ("运动补水|跑步喝水|健身喝水|运动喝水", "运动水瓶"),
    ("刷杯底|瓶底|杯底|清洗水瓶|清洁水杯", "杯刷"),
    ("切菜|切水果|案板", "切菜板"),
    ("冷藏|保鲜|存放剩饭|带饭", "保鲜盒"),
    ("称重|称量|称面粉|称食材|克数|称克重", "电子秤"),
    ("收纳鞋|装鞋|存放鞋", "鞋盒"),
    ("压缩衣物|收纳被子|抽真空|压缩羽绒服", "压缩袋"),
    ("擦身体|擦干身体|洗澡后擦|洗浴擦干", "浴巾"),
    ("遮光|睡觉挡光|睡觉遮光|挡住光线|遮住眼睛", "眼罩"),
    ("记手账|手写笔记|记笔记", "笔记本"),
    ("留言贴|贴在书上|标记书页", "便签"),
    ("移动光标|控制光标|移动指针", "鼠标"),
    ("电脑打字|文字录入|敲字", "键盘"),
    ("抬高电脑|笔记本增高|垫高电脑|电脑增高", "电脑支架"),
    ("传输文件|手机传数据|传输数据", "数据线"),
    ("遮雨|挡雨|防雨|下雨防淋", "雨伞"),
    ("识别行李|标记行李|挂在行李箱|认领行李", "行李挂牌"),
    ("做瑜伽|练瑜伽|下犬式|地面拉伸", "瑜伽垫"),
    ("跳跃训练|弹跳练习|跳绳锻炼", "跳绳"),
    ("帐篷照明|野外照明|露营照明|营地照明|帐篷里照明", "营地灯"),
    ("照脸|梳妆|化妆照镜", "圆镜"),
    ("浇花|浇灌|给花浇水|盆栽补水", "浇水壶"),
    ("剪枝|修剪枝条|剪掉枯枝|修剪花枝", "修枝剪"),
)
CUES = {term: kind for words, kind in USES for term in words.split("|")}
SYSTEM = "只选目录中适合给定用途的商品。输出一个英文字母，多用途需两件则用英文逗号隔开。没有匹配则只输出 ?。不输出其他文字。"
INVALID = "无法核实本机选购结果，请稍后重试。"


def enabled():
    return (
        local_planner.enabled()
        and os.getenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER") == "true"
        and os.getenv("SHOP_AGENT_STACK_LOCAL_SHOPPING") == "true"
    )


async def complete(cues, definitions, limit):
    from .product_choices import Basket

    slate = type(cues) in (product_recall.Slate, Basket) and product_recall.enabled()
    if (
        not enabled()
        or definitions
        or (
            not slate
            and (
                type(cues) is not tuple
                or not 1 <= len(cues) <= 4
                or any(type(c) is not str or c not in CUES for c in cues)
            )
        )
        or type(limit) is not int
        or not 1 <= limit <= 32
    ):
        raise ValueError(INVALID)
    try:
        if slate:
            system = "每组需求各选一个最合适的候选，按组顺序只输出大写字母，多组以英文逗号隔开。候选已按相关性排序。没有合适候选时只输出 ?。"
            if type(cues) is Basket:
                system = cues.instruction()
            prompt = cues.render()
        else:
            system = SYSTEM
            prompt = MENU + "\n用途：" + "，".join(cues)
        data = await local_planner.request(
            dict(
                model="base",
                temperature=0,
                top_p=1,
                seed=5801,
                max_tokens=limit,
                chat_template_kwargs={"enable_thinking": False},
                messages=[
                    dict(role="system", content=system),
                    dict(role="user", content=prompt),
                ],
            )
        )
        (choice,) = data["choices"]
        msg = choice["message"]
        usage = {
            k: data["usage"][k]
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        if (
            data["model"] != "base"
            or msg["role"] != "assistant"
            or msg.get("tool_calls")
            or any(type(v) is not int or v <= 0 for v in usage.values())
            or usage["total_tokens"]
            != usage["prompt_tokens"] + usage["completion_tokens"]
            or usage["total_tokens"] > 1024
            or usage["completion_tokens"] > limit
        ):
            raise ValueError(INVALID)
        reply = msg.get("content")
        valid = (
            choice["finish_reason"] == "stop"
            and type(reply) is str
            and len(reply) <= 32
        )
        return dict(role="assistant", content=reply if valid else ""), dict(
            usage, finish_reason="stop" if valid else "length"
        )
    except Exception:
        raise ValueError(INVALID) from None


def plan(text, recent):
    """Frozen M5.8 baseline for replay and ablation. Live runs use decide()."""
    if (
        len(text) > 160
        or re.search(
            r"购物车|购物袋|结算|预览|鼠标垫|杯套|杯盖|键盘膜|键帽|键盘套|鼠标套|订单|售后|支付|下单|提交|购买确认|退款|物流|退掉|退货|取消|账户|手机号码|地址|电话|密码|发票|验证码|\d{6}",
            text,
        )
        or re.search(
            r"至少|不低于|高于|超过(?!.*(?:以内|元内))|元起|小于|不到|低于|[<>]|[一二三四五六七八九十百千]+元",
            text.replace("不超过", ""),
        )
        or len(re.findall(r"\d+(?:\.\d+)?", text)) > 1
        or (
            re.search(r"\d|预算|上限", text)
            and not re.search(r"(?<![.\d])\d{1,5}(?:\.\d\d?)?元", text)
        )
    ):
        return "clarify", (), []
    if re.search("不要|不买|不看|不用|不需要|不想|别选|排除", text):
        parts = re.split("改成|换成|改看|换看", text)
        if len(parts) != 2 or "元" in parts[0]:
            return "clarify", (), []
        text = parts[1]
    pieces = re.split(r"以及|还有(?!吗)|和|与|、|及其|跟|还是|或者", text)
    references = [i for p in recent for i, n in enumerate(NAMES) if p["name"] == n]
    if len(pieces) > 2:
        return "clarify", (), []
    explicit = semantic_selection.literal(text, NAMES, [])
    cues = tuple(c for c in CUES if c in text)
    kinds = {CUES[c] for c in cues}
    comparative = (
        bool(re.search("对比|比较|哪件|哪个|哪款|各选", text)) or len(pieces) > 1
    )
    if len(pieces) > 1 and any(
        not semantic_selection.literal(q, NAMES, []) and not any(c in q for c in cues)
        for q in pieces
    ):
        return "clarify", (), []
    if explicit:
        if (comparative and len(explicit) != 2) or any(
            not any(kind in NAMES[i] for i in explicit) for kind in kinds
        ):
            return "clarify", (), []
        return "literal", (), explicit
    if (
        cues
        and len(cues) <= 4
        and len(kinds) <= 2
        and (not comparative or len(kinds) == 2)
    ):
        return "model", cues, []
    if (
        not cues
        and not comparative
        and len(recent) == len(references) == 1
        and re.fullmatch(
            r"(?:刚才|之前|上面|前面)?(?:它|上一个|那款|这款|那件|这件)(?:的|现在|预算|价格|多少钱|还有吗|什么价格|只有|改为|改成|以内|能买到吗|可以吗|\d|元|[.,?。])*",
            text,
        )
    ):
        return "recent", (), references
    return "clarify", (), []


def verified(indices, cues):
    return (
        all(type(i) is int and 0 <= i < len(NAMES) for i in indices)
        and len(indices) == len(set(indices)) == len({CUES[c] for c in cues})
        and all(any(CUES[c] in NAMES[i] for i in indices) for c in cues)
    )


async def execute(
    store, run, member, task, session, names, metered, *, explicit_pair=False
):
    rid = run["id"]
    text = "".join(unicodedata.normalize("NFKC", run["input"]).split())

    def check():
        if store.run_status(rid, member) != "RUNNING":
            raise asyncio.CancelledError

    recent = task.get("recent_products", [])
    locked = ()
    try:
        query, filters, locked = prepare(text, task)
    except NeedClarification as problem:
        clarification = str(problem)
        query, filters = "", ()
    menu = NAMES
    version = VERSION
    if not query:
        decision = Decision()
        route, selected = "clarify", []
    elif explicit_pair:
        # Other providers neither invoke the local LLM nor choose the order of slots.
        decision = Decision(reason="pair")
        if product_recall.enabled() and filters:
            menu, version = product_recall.catalogue()
            slots, excluded = product_recall.split(query, [], CUES, titles=menu)
            parts = [product_recall.direct(slot, CUES, titles=menu) for slot in slots]
            if (
                len(parts) == 2
                and not excluded
                and all(len(p) == 1 for p in parts)
                and parts[0] != parts[1]
            ):
                decision = Decision(
                    "constraints", tuple(p[0] for p in parts), reason="pair"
                )
        route, selected = decision.route, list(decision.targets)
    elif product_recall.enabled():
        menu, version = product_recall.catalogue()

        async def ask(slate):
            check()
            msg, usage, count = await metered(
                "selection", slate, [], requested_output=16
            )
            if not count or usage.get("finish_reason") != "stop":
                raise ValueError(INVALID)
            return msg["content"]

        decision = await product_recall.select(
            query,
            recent,
            CUES,
            ask,
            resume=store.interrupted_shopping(rid, member, version),
            catalogue=(menu, version),
            selector=os.getenv("SHOP_AGENT_STACK_PRODUCT_SELECTOR"),
        )
        route, selected = decision.route, list(decision.targets)
    else:
        decision = decide(query, recent, NAMES, CUES)
        route, cues = decision.route, decision.cues
        selected = list(decision.targets) if route != "model" else []

        if route == "model":
            hint = store.interrupted_shopping(rid, member, VERSION)
            if hint and decision.accepts(hint):
                route, selected = "resume", hint
        if route == "model":
            msg, usage, count = await metered(
                "selection", cues, [], requested_output=16
            )
            check()
            if not count or usage.get("finish_reason") != "stop":
                raise ValueError(INVALID)
            try:
                selected = semantic_selection.decode(msg["content"], len(NAMES))
            except ValueError:
                selected = []
            if not decision.accepts(selected):
                route, selected = "clarify", []
                decision = Decision(reason="mismatch")
    if selected and (
        any(c.slot >= len(selected) for c in filters)
        or (locked and tuple(menu[i] for i in selected) != locked)
        or (
            filters
            and len(selected) > 1
            and os.getenv("SHOP_AGENT_STACK_PRODUCT_BASKET", "true") != "true"
        )
    ):
        route, selected, decision = "clarify", [], Decision(reason="pair")
    # Commit the validated indices before reading live data. A resumed run
    # cannot propagate a prior hint or prolong its 5-minute lifetime.
    check()
    checkpoint = dict(menu=version, indices=selected) if route == "model" else {}
    store.emit(rid, "shopping", dict(route=route, reason=decision.reason, **checkpoint))
    sources = []
    calls = 0

    async def call(name, args):
        nonlocal calls
        check()
        if name not in READS or names.count(name) != 1 or calls >= 5:
            raise ValueError(INVALID)
        calls += 1
        event = dict(name=name, tool_call_id=f"shop-{calls}")
        store.emit(rid, "tool", dict(event, status="started"))
        try:
            result = await tools.call(session, name, args)
            check()
            if name == "get_product":
                sources.append(result["product"])
            store.emit(rid, "tool", dict(event, status="completed"))
            return result
        except Exception:
            store.emit(rid, "tool", dict(event, status="failed"))
            raise ValueError(INVALID) from None

    if selected:
        status, published, answer = await semantic_selection.fulfill(
            query, selected, menu, call, check_skus=bool(filters)
        )
    else:
        status, published, answer = "clarify", [], decision.notice(NOTICE)
    check()
    publications = []
    if status in ("detail", "compare", "over_budget"):
        if not decision.accepts(selected) or [p["name"] for p in sources] != [
            menu[i] for i in selected
        ]:
            raise ValueError(INVALID)
    refs = []
    if not query:
        answer = clarification or "请明确商品名称、规格或预算范围，本轮只支持只读选购。"
        publications.append(event("unknown", "scope", []))
    elif (
        filters
        and status in ("detail", "compare", "over_budget")
        and (
            product_recall.enabled()
            or any(
                "price_kind" in p or any("id" in v or "price" in v for v in p["skus"])
                for p in sources
            )
        )
    ):
        outcome, field, answer, refs, receipt = assess(sources, filters)
        publications.append(event(outcome, field, sources))
        if receipt:
            publications.append(("budget_check", receipt))
        elif (
            outcome == "unknown"
            and len(sources) == len(filters) == 1
            and filters[0].field == "price"
            and filters[0].op == "lte"
            and all("price" not in v and "id" not in v for v in sources[0]["skus"])
            and isinstance(sources[0].get("price"), (int, float))
            and sources[0]["price"] > filters[0].value / 100
        ):
            # Old read-only fixtures can only show the catalogue price, never a SKU.
            receipt, _ = budget_receipt(text, sources)
            publications.append(("budget_check", receipt))
        published = selected if outcome == "match" else []
    elif filters and status not in ("detail", "compare", "over_budget"):
        publications.append(event("unknown", "availability", []))
    elif (
        published
        and product_recall.enabled()
        and any(
            ("price_kind" in row or any("price" in s or "id" in s for s in row["skus"]))
            and not available_at_display_price(row)
            for row in sources
        )
    ):
        published = []
        answer = "无法核实标价对应的可售规格，本轮不推荐。"
        publications.append(event("unknown", "availability", sources))
    elif status == "over_budget":
        receipt, answer = budget_receipt(text, sources)
        publications.append(("budget_check", receipt))
    if published:
        payload = dict(products=sources)
        if refs:
            payload["selection"] = refs
        publications.append(("product_sources", payload))
    task = context.observe_products(task, sources if published else [])
    if (
        filters
        and selected
        and status in ("detail", "compare")
        and product_recall.enabled()
        and not explicit_pair
    ):
        task["selection_filter"] = dict(
            titles=[menu[i] for i in selected],
            rules=[
                dict(
                    asdict(c),
                    quote="每件"
                    if c.field == "price"
                    and re.search("每[件款个样]|单[件个价]|各自", c.quote)
                    else "",
                )
                for c in filters
            ],
        )
    if sources and product_recall.enabled():
        product_recall.current_catalogue((menu, version))
    store.finish_task(
        rid,
        member,
        task,
        "COMPLETED",
        "只读选购已完成",
        publications=publications + [("assistant", {"text": answer})],
    )


def event(outcome, field, rows):
    return (
        "constraint_check",
        dict(
            outcome=outcome,
            field=field,
            reason_code=outcome + "_" + field,
            references=[p["evidence_id"] for p in rows],
        ),
    )


def prepare(text, task):
    """Only reopen a pending request for an explicit correction. Never restore facts."""
    if len(text) > 160 or product_recall.rules.PROTECTED.search(text):
        raise NeedClarification
    clean = strip_constraints(text)
    if not product_recall.safe_terms(text, clean):
        raise NeedClarification
    old = task.get("selection_filter", {})
    prior = tuple(old.get("titles", ())) or tuple(
        p["name"] for p in task.get("recent_products", [])
    )
    locked = ()
    previous = ()
    correction = not clean or re.fullmatch(
        r"(?:刚才|上面)?(?:它|这款|那款|这件|那件|改成|换成|改为|的|只买第[一二]款|[,.?。])*",
        clean,
    )
    if old and len(prior) == 1 and re.search("改成|改为|换成|不限|改预算", text):
        titles, _ = product_recall.catalogue()
        known = product_recall.direct(clean, CUES, titles=titles)
        correction = correction or (len(known) == 1 and titles[known[0]] == prior[0])
    if correction and prior and ("给别人买" not in text):
        locked = prior
        previous = tuple(Constraint(**c) for c in old.get("rules", ()))
        if "只买第二款" in text:
            if len(prior) != 2:
                raise NeedClarification
            locked = prior[1:]
        elif "只买第一款" in text:
            locked = prior[:1]
        elif len(prior) > 1 and not re.search("总预算|合计|每件|两款|两件", text):
            raise NeedClarification
        # Rejected candidates are never implicit references.
        if not task.get("recent_products") and clean == text and "只买第" not in text:
            raise NeedClarification
        clean = "和".join(locked)
    scoped = "和".join(locked) + "," + text if len(locked) == 2 else text
    filters = parse_constraints(constraint_text(scoped), previous)
    if (
        not product_recall.enabled()
        and not previous
        and all(c.field == "price" for c in filters)
    ):
        # Keep the narrower legacy routing rules, including unsupported ranges.
        if (
            filters
            and os.getenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "true") != "true"
        ):
            raise NeedClarification
        return text, filters, ()

    if (filters or clean != text) and (
        os.getenv("SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS", "true") != "true"
        or not product_recall.enabled()
        and any(c.field != "price" for c in filters)
    ):
        raise NeedClarification
    if len(filters) > 16 or not clean:
        raise NeedClarification
    return clean, filters, locked
