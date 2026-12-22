"""Host facts, independent checks and rendering for bounded, read-only basket reviews."""
from dataclasses import dataclass
from itertools import product
import re
import unicodedata

from .catalog import with_snapshot
from .product_budget import money, within_budget
from .product_evidence import _cents, Verdict
from .policy_verification import _matches, _verify
from .skills import EvidenceRequirement
from .supervisor_policy import TITLE, TEXT

POLICY_REQUEST = "核对售后申请条件"
TOPIC = "after_sale_eligibility"
_LINE = r"G([1-9][0-9]{0,15})[×xX*]([1-9][0-9]?)"
_PATTERN = re.compile(
    rf"核验组合{_LINE}(?:\+{_LINE})?(?:,预算([0-9]{{1,8}}(?:\.[0-9]{{1,2}})?)元)?"
    rf"(?:,({POLICY_REQUEST}))?[。?]?"
)


@dataclass(frozen=True)
class Request:
    lines: tuple[tuple[int, int], ...]
    cap: int | None
    policy: bool


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def route(text):
    text = normalize(text)
    return text.startswith("核验组合") or text.rstrip("。?") == POLICY_REQUEST


def parse(text, recent):
    if re.search(r"[0-9]\s+[0-9]", unicodedata.normalize("NFKC", text)):
        return None
    text = normalize(text)
    if text.rstrip("。?") == POLICY_REQUEST:
        return Request((), None, True)
    match = _PATTERN.fullmatch(text)
    if not match:
        return None
    lines = tuple((int(match[i]), int(match[i+1])) for i in (1, 3) if match[i])
    observed = {pid for pid in recent if type(pid) is int and 0 < pid < 2**53}
    if any(pid not in observed for pid, _ in lines):
        return None
    return Request(lines, _cents(match[5]) if match[5] else None, bool(match[6]))


def offers(row, pid):
    if (row["id"] != pid or row.get("currency", "CNY") != "CNY"
            or with_snapshot(row) != row or not isinstance(row["skus"], list)
            or not 1 <= len(row["skus"]) <= 20):
        raise ValueError("invalid_catalogue")
    found = {}
    for sku in row["skus"]:
        key, stock, cents = sku["id"], sku["available_stock"], _cents(sku["price"])
        if (type(key) is not int or not 0 < key < 2**53 or key in found or cents is None
                or type(stock) is not int or stock < 0):
            raise ValueError("invalid_sku")
        found[key] = Verdict("match", key, cents, (), stock)
    return found


def candidate_view(groups, quantities):
    return dict(groups=[[dict(sku=v.sku_id, unit=v.unit_cents, stock=v.available_stock)
                         for v in g.values()] for g in groups], quantities=quantities)


def cheapest(groups, quantities):
    """Host cross-check via existing SKU and inventory predicates, at most 20² tuples."""
    feasible = []
    for basket in product(*(g.values() for g in groups)):
        pairs = list(zip(basket, quantities, strict=True))
        if within_budget(pairs, None):
            feasible.append((sum(v.unit_cents*n for v,n in pairs), [v.sku_id for v in basket]))
    return {"picks":min(feasible)[1] if feasible else []}


def cost_view(pairs, cap):
    return dict(lines=[dict(sku=v.sku_id, unit=v.unit_cents, stock=v.available_stock, qty=n)
                       for v,n in pairs], cap=cap)


def total(pairs, cap):
    status = "ok" if within_budget(pairs, cap) else "over"
    return {"status":status, "total":sum(v.unit_cents*n for v,n in pairs)}


def inspect_hits(hits):
    if type(hits) is not list or len(hits) > 5:
        raise ValueError("invalid_search")
    claims, selected = [], {}
    for hit in hits:
        if hit.get("title") != TITLE:
            continue
        pid, version, clause = hit["policy_id"], hit["version"], hit["clause_no"]
        if not all(type(n) is int and n > 0 for n in (pid, version, clause)):
            raise ValueError("invalid_source")
        rule = EvidenceRequirement(TOPIC, TITLE, TEXT, TEXT, version=version)
        matches = _matches(rule, hit)
        claims.append(dict(topic=TOPIC, id=pid, version=version, clause=clause, matches=matches))
        if matches:
            selected[(pid, version, clause)] = (rule, hit)
    conflict = len(selected) > 1 or any(not c["matches"] for c in claims)
    return claims, conflict, next(iter(selected.values()), None)


async def verify(call, match):
    rule, hit = match
    current = await call("get_policy_source", {"policy_id":hit["policy_id"],"version":rule.version})
    return _verify(rule, hit, current["policy"]).source()


def render(request, decision, sources, products):
    if not request:
        return "请先查询商品，再使用本次会话中已核实的编号，例如“核验组合 G1×2 + G2×1，预算100元”。"
    lines = []
    if request.lines:
        lines.append("仅按本次指定的商品、数量和预算核验，不沿用之前的颜色、材质等条件。")
        if decision["basket"] == "unavailable":
            lines.append("未能核实全部商品的最新资料，本轮不推荐。请重新查询商品。")
        elif decision["basket"] == "stock":
            lines.append("未找到满足全部数量的现货组合，可以减少数量再试。")
        else:
            for (pid, qty), pick in zip(request.lines, decision["picks"], strict=True):
                price = offers(products[pid], pid)[pick].unit_cents
                lines.append(f"[G{pid}] 规格 #{pick} 标价 {money(price)} 元 × {qty} 件")
            amount = decision["total"]
            lines.append(f"可售组合最低合计 {money(amount)} 元。")
            if decision["basket"] == "over":
                lines.append(f"超过预算 {money(amount-request.cap)} 元，本轮不推荐。")
            lines.append("价格和库存为本轮查询结果，未锁定库存，以结算时为准。")
    if request.policy:
        if sources:
            lines.append(f"**申请条件**　{TEXT} [{sources[0]['citation_id']}]")
        elif decision["policy"] == "conflict":
            lines.append("申请条件的政策依据存在冲突，暂不下结论。")
        else:
            lines.append("暂未核实有效的售后申请条件。")
        lines.append("本轮只查询，没有创建预览或提交申请。")
    return "\n".join(lines)
