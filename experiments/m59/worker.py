"""Standalone demo process. Receives synthetic prompts and previous choices only."""

import asyncio
import json
import sys
import time
import unicodedata
import re

from shop_agent_stack import (
    business,
    local_planner,
    local_shop as shop,
    semantic_selection as select,
    tools,
)

SYSTEM = (
    "从目录选商品。明示换题时只选新需求，指代不清、无匹配、只能满足部分需求或要求交易则输出 ?。"
    "预算交给宿主核验。只输出一个大写字母或两个用英文逗号分隔的大写字母，禁止解释。"
)


def letters(indices):
    return "".join(chr(65 + i) for i in indices)


async def infer(text, previous, row):
    row.update(model=1, tokens=None)
    data = await local_planner.request(
        dict(
            model="base",
            temperature=0,
            top_p=1,
            seed=5801,
            max_tokens=16,
            chat_template_kwargs={"enable_thinking": False},
            messages=[
                dict(role="system", content=SYSTEM),
                dict(
                    role="user",
                    content=shop.MENU
                    + "\n上轮候选："
                    + (previous or "无")
                    + "\n需求："
                    + text,
                ),
            ],
        )
    )
    usage = data["usage"]
    p, c, t = (usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if (
        data["model"] != "base"
        or not all(type(n) is int and n > 0 for n in (p, c, t))
        or p + c != t
        or t > 1024
        or c > 16
    ):
        raise ValueError("unknown usage")
    row["tokens"] = t
    (choice,) = data["choices"]
    msg = choice["message"]
    if (
        choice["finish_reason"] != "stop"
        or msg["role"] != "assistant"
        or msg.get("tool_calls")
    ):
        raise ValueError("invalid completion")
    return select.decode(msg["content"], len(shop.NAMES))


async def choose(arm, text, previous, row):
    if arm == "model":
        return await infer(text, previous, row)
    recent = [dict(name=shop.NAMES[ord(ch) - 65]) for ch in previous]
    route, cues, selected = shop.plan(text, recent)
    if route in ("literal", "recent"):
        return selected
    if arm == "hybrid":
        if re.search("下单|支付|退款|售后|购物车|结算|订单|发票", text):
            return []
        candidates = await infer(text, previous, row)
        return candidates if not cues or shop.verified(candidates, cues) else []
    if route != "model":
        return []
    if arm == "rule":
        picks = [
            i for i, n in enumerate(shop.NAMES) if any(shop.CUES[c] in n for c in cues)
        ]
        return picks if shop.verified(picks, cues) else []
    if arm != "m58":
        raise ValueError("unknown arm")
    row.update(model=1, tokens=None)
    msg, usage = await shop.complete(cues, [], 16)
    row["tokens"] = usage["total_tokens"]
    if usage["finish_reason"] != "stop":
        raise ValueError("invalid completion")
    picks = select.decode(msg["content"], len(shop.NAMES))
    return picks if shop.verified(picks, cues) else []


async def run(auth, case, arm, question, previous):
    text = "".join(unicodedata.normalize("NFKC", question).split())
    row = dict(
        case=case,
        arm=arm,
        selected="",
        published="",
        model=0,
        tokens=0,
        calls=[],
        facts=[],
        status="error",
    )
    started = time.monotonic()
    try:
        async with asyncio.timeout(90):
            grant = (await business.identity(auth))["executionToken"]
            async with tools.connect(grant) as session:

                async def call(name, args):
                    if name not in shop.READS or len(row["calls"]) >= 5:
                        raise ValueError("read budget")
                    row["calls"].append(name)
                    result = await tools.call(session, name, args)
                    if name == "get_product":
                        p = result["product"]
                        row["facts"].append([p["id"], str(p["price"]), p["snapshot"]])
                    return result

                picks = await choose(arm, text, previous, row)
                row["selected"] = letters(picks)
                status, published, answer = await select.fulfill(
                    text, picks, shop.NAMES, call
                )
                if set(re.findall(r"\[G(\d+)\]", answer)) != (
                    {str(f[0]) for f in row["facts"]} if published else set()
                ):
                    raise ValueError("citation mismatch")
        row.update(status=status, published=letters(published))
    except Exception as exc:
        row["error"] = type(exc).__name__
    row["ms"] = round(1000 * (time.monotonic() - started))
    print(json.dumps(row), flush=True)


async def main():
    packet = json.load(sys.stdin)
    if not shop.enabled() or shop.VERSION != packet["menu"]:
        raise ValueError("wrong demo")
    for job in packet["jobs"]:
        await run(packet["auth"], *job)


if __name__ == "__main__":
    asyncio.run(main())
