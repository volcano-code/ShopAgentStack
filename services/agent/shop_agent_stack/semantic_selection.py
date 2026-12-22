"""Read-only candidate selection for synthetic evaluations, no account or LLM client."""

import re
from decimal import Decimal
from .catalog import with_snapshot
from .product_comparison import readback


def decode(text, size):
    value = text.strip().upper()
    if value == "?":
        return []
    if not 1 <= size <= 26 or not re.fullmatch("[A-Z](,[A-Z])?", value):
        raise ValueError("invalid choice")
    picks = [ord(c) - 65 for c in value.split(",")]
    if max(picks) >= size or len(set(picks)) != len(picks):
        raise ValueError("invalid choice")
    return picks


def literal(question, names, recent):
    # Longest unique catalogue phrase per mention. No matching on price or label index.
    q = "".join(question.split())
    found = []
    for i, title in enumerate(names):
        series, kind = title.split(" ", 1)
        for word in [series, *(kind[-k:] for k in range(2, len(kind) + 1))]:
            if word in q and sum(word in t for t in names) == 1:
                found.append((q.index(word), i))
                break
    if found:
        return [i for _, i in sorted(found)] if len(found) <= 2 else []
    if len(recent) == 1 and re.search("那款|这款|刚才|上一个|上面|^它", q):
        return recent[:]
    return []


async def fulfill(question, selected, names, call, *, check_skus=False):
    if not selected:
        return "clarify", [], "请补充具体用途或商品名称。"
    if (
        len(selected) > 2
        or len(set(selected)) != len(selected)
        or any(type(i) is not int or not 0 <= i < len(names) for i in selected)
    ):
        raise ValueError("invalid candidate")
    prices = re.findall(r"(\d+(?:\.\d{1,2})?)\s*元", question)
    cap = min(map(Decimal, prices), default=None)
    rows = []
    for i in selected:
        target = names[i]
        result = await call("search_products", {"query": target.split()[0]})
        hits = [p for p in result["products"] if p["name"] == target]
        if len(hits) != 1:
            return "unavailable", [], "未能核实指定商品。"
        p = hits[0]
        if with_snapshot(p)["snapshot"] != p.get("snapshot") or (
            not check_skus
            and not any(s.get("available_stock", 0) > 0 for s in p.get("skus", []))
        ):
            return "unavailable", [], "商品资料或现货无法核实。"
        rows.append(p)
    if len(rows) == 2:
        checked = await call(
            "compare_products", {"product_ids": [p["id"] for p in rows]}
        )
        if checked["products"] != rows:
            raise ValueError("candidate changed")
    # The existing host re-reads every current snapshot before publishing prices.
    text = await readback(rows, question, call)
    if cap is not None and any(Decimal(str(p["price"])) > cap for p in rows):
        return "over_budget", [], "所选商品超出本轮预算。"
    if len(rows) == 1:
        text = "\n".join(
            line for line in text.splitlines() if not line.startswith("标价最低的是")
        )
    return "compare" if len(rows) == 2 else "detail", selected, text
