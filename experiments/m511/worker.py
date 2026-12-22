"""One read-only plan per arm. No oracle labels are passed to this process."""

import asyncio
import json
import re
import sys
import unicodedata
from hashlib import sha256
from pathlib import Path
from shop_agent_stack import (
    business,
    tools,
    local_shop as shop,
    product_recall as pr,
    semantic_selection as selection,
)


async def attempt(auth, arm, text, recent, cache, *, legacy=False):
    row = dict(
        arm=arm,
        selected=[],
        published=[],
        calls=[],
        facts=[],
        model=0,
        tokens=0,
        status="error",
        route="error",
    )

    async def ask(slate):
        row.update(model=1, tokens=None)
        msg, bill = await shop.complete(slate, [], 16)
        row["tokens"] = bill["total_tokens"]
        if bill["finish_reason"] != "stop":
            raise ValueError("generation incomplete")
        return msg["content"]

    async def lookup(q):
        return cache[q]

    try:
        async with asyncio.timeout(90):
            grant = (await business.identity(auth))["executionToken"]
            async with tools.connect(grant) as session:

                async def call(name, args):
                    if name not in shop.READS or len(row["calls"]) >= 5:
                        raise ValueError("tool boundary")
                    row["calls"].append(name)
                    result = await tools.call(session, name, args)
                    if name == "get_product":
                        p = result["product"]
                        row["facts"].append([p["id"], str(p["price"]), p["snapshot"]])
                    return result

                d = await pr.select(
                    text, recent, shop.CUES, ask, arm=arm, lookup=lookup, legacy=legacy
                )
                row.update(route=d.route, selected=[k + 1 for k in d.targets])
                status, published, answer = await selection.fulfill(
                    text, list(d.targets), pr.TITLES, call
                )
                if set(re.findall(r"\[G(\d+)\]", answer)) != (
                    {str(f[0]) for f in row["facts"]} if published else set()
                ):
                    raise ValueError("citation mismatch")
                row.update(status=status, published=[k + 1 for k in published])
    except Exception as exc:
        row.update(error=type(exc).__name__, status="error")
    return row


async def main():
    packet = json.load(sys.stdin)
    if not pr.enabled() or not shop.enabled():
        raise ValueError("opt-in required")
    for mod in (shop, pr, selection):
        path = Path(mod.__file__)
        if sha256(path.read_bytes()).hexdigest() != packet["code"][path.name]:
            raise ValueError("old image")
    for i, previous, q, arms in packet["jobs"]:
        text = "".join(unicodedata.normalize("NFKC", q).split())
        recent = [dict(name=pr.TITLES[k - 1]) for k in previous]
        slots, _ = pr.split(text, recent, shop.CUES)
        cache = {}
        rankings = []
        for slot in slots:
            r = await pr.lookup(slot)
            pr.validate(r)
            cache[slot] = r
            rankings.append(
                dict(
                    r,
                    **{
                        key: [pr.TITLES.index(n) + 1 for n in r[key]]
                        for key in ("dense", "lexical", "fused", "ranked")
                    },
                )
            )
        rows = [await attempt(packet["auth"], arm, text, recent, cache) for arm in arms]
        print(json.dumps(dict(case=i, rankings=rankings, rows=rows)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
