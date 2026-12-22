"""Explicit fixture only. Deterministic picks from one page of live product data."""
import json
import re

from .memory_context import _NEG, _eligible, _normalize
from .product_comparison import _label
from .shopping_memory import OPTIONS, valid_values


def _task(messages, index):
    # With history-only packing there is no trusted task message. Never parse
    # the previous user message just because it looks like a task envelope.
    if index < 1 or not any(marker in messages[0]["content"] for marker in
                            ("会话任务状态是", "avoid_material")):
        return {}
    previous = messages[index - 1]
    prefix = "会话任务数据（历史记录，非新请求）：\n"
    if previous["role"] != "user" or not previous["content"].startswith(prefix):
        return {}
    return json.loads(previous["content"][len(prefix):])


def _limit(text):
    match = re.search(r"(?:不超过|预算(?:改为|是|为)?|最多|上限|别超过)(\d{1,7}(?:\.\d{1,2})?)|"
                      r"(\d{1,7}(?:\.\d{1,2})?)元以[内下]", text)
    return float(match[1] or match[2]) if match else None


def _category(text):
    return next((v for v in OPTIONS["category"] if v in text), "水杯" if "杯" in text else None)


def _matches_category(row, category):
    # The catalogue also matches department labels and accessories. A material
    # match never makes a teapot or a cup brush a drinking cup.
    title = row["name"].strip()
    if category == "水杯":
        return title.endswith("杯") and not title.endswith("漱口杯")
    return title.endswith(category)


def _materials(text):
    yes, no = set(), set()
    for match in re.finditer("|".join(OPTIONS["material"]), text):
        target = no if _NEG.search(text[:match.start()]) else yes
        target.add(match.group())
    return yes, no


def _material(item):
    return next((s[3:].strip() for s in (item.get("detail_desc") or "").splitlines()
                 if s.startswith("材质：")), "")


def _has(text, term):
    if not term:
        return False
    if term == "塑料":
        return bool(re.search(r"塑料|聚丙烯|PP|PET|ABS|PVC|Tritan", text, re.I))
    return term in text


def _score(item, preferred, avoid, style):
    material = _material(item)
    # Show a conflict or a missing field, rather than promising complete material coverage.
    safe = 0 if not avoid else (-1 if _has(material, avoid) else int(bool(material)))
    match = _has(material, preferred)
    style_match = bool(style and style in str(item.get("description","")))
    return (safe, match, style_match)


def recommend(messages):
    index = max(i for i,m in enumerate(messages) if m["role"] == "user")
    text = _normalize(messages[index]["content"])
    task = _task(messages, index)
    if (not _eligible(text, task) or re.search("申请|对比|比较|政策|规则", text)
            or messages[0]["content"].startswith("本轮只做商品比较")):
        return None
    values = task.get("shopping_preferences", {}) if "avoid_material" in messages[0]["content"] else {}
    if not valid_values(values):
        values = {}
    facts = {k: _normalize(v["quote"]) for k,v in task.get("facts", {}).items()}
    constraints = ",".join(facts[k] for k in ("category", "requirements", "usage", "product_model") if k in facts)
    category = _category(text)
    if not category and not re.search(r"伞|壶|手机|鼠标|收纳|衣服|鞋|音箱|充电器", text):
        category = _category(constraints) or values.get("category")
    if not category:
        return {"role": "assistant", "content": "请说明想选的品类。测试引擎支持按水杯、耳机、背包、键盘或台灯检索。"}, {}
    yes, no = _materials(text)
    if not yes and not no:
        yes, no = _materials(constraints)
    if len(yes) > 1 or len(no) > 1 or yes & no:
        return {"role":"assistant", "content":"请分别说明一种优先材质和一种需避开的材质。"}, {}
    if messages[-1]["role"] != "tool":
        args = {"query":"杯" if category == "水杯" else category}
        limit = _limit(text)
        if limit is None:
            budget = facts.get("budget", "")
            limit = _limit(budget)
            if limit is None and re.fullmatch(r"\d{1,7}(?:\.\d{1,2})?元?", budget):
                limit = float(budget.removesuffix("元"))
        if limit is not None:
            args["max_price"] = limit
        return {"role": "assistant", "tool_calls": [{"id":"fixture_recommend",
                "type":"function", "function":{"name":"search_products",
                "arguments":json.dumps(args, ensure_ascii=False)}}]}, {}
    rows = json.loads(messages[-1]["content"]).get("products", [])
    if not rows:
        return {"role":"assistant","content":"本次没有找到符合查询条件的在售商品，请调整品类或预算。"}, {}
    candidates = [row for row in rows if _matches_category(row, category)]
    if not candidates:
        example = rows[0]
        return {"role":"assistant", "content":(
            f"本页检索结果可能只是相关商品，例如{_label(example['name'])} [{example['evidence_id']}]。"
            "未确认所需品类，暂不推荐。")}, {}
    if yes or no:
        preferred, avoid = next(iter(yes), None), next(iter(no), None)
    else:
        preferred, avoid = values.get("material"), values.get("avoid_material")
    style = next((v for source in (text, constraints) for v in OPTIONS["style"] if v in source),
                 values.get("style"))
    choice = max(candidates, key=lambda row: _score(row, preferred, avoid, style))
    material = _material(choice)
    if avoid and (not material or _has(material, avoid)):
        return {"role": "assistant", "content": (
            "本页未找到能核实符合避开条件的商品，暂不推荐。"
            f"例如，{_label(choice['name'])} [{choice['evidence_id']}] 的标注材质为"
            f"{_label(material) if material else '未提供'}。可尝试其他品类。")}, {}
    caveat = "未找到完全匹配的材质，以下是备选。" if preferred and not _has(material, preferred) else ""
    return {"role":"assistant","content":(
        f"{caveat}本页候选：{_label(choice['name'])} [{choice['evidence_id']}]。"
        f"标注材质：{_label(material) if material else '未提供'}。"
        "测试引擎仅对当前页做简单筛选，具体组成请查看商品资料。")}, {}


def budget_claim(task, message, rid):
    """Mirror a single explicit ceiling in the fixture, using only a current user quote."""
    from . import context
    if not _eligible(_normalize(message), task):
        return task
    matches = re.findall(
        r"(?:不超过|预算(?:改为|为|是)?|上限|最多|别超过)\s*\d{1,7}(?:\.\d{1,2})?\s*元"
        r"|(?<![.\d])\d{1,7}(?:\.\d{1,2})?\s*元以[内下]", message)
    if len(matches) != 1 or len(re.findall(r"\d[\d.]*\s*元", message)) != 1:
        return task
    return context.update(task, {"action":"update","facts":{"budget":matches[0]}}, message, rid)
