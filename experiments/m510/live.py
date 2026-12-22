"""Exercise actual HTTP, SSE replay and the separation of rejection and product cards."""

import argparse
import asyncio
from decimal import Decimal
import json
from pathlib import Path
import re
from uuid import uuid4
from experiments.m58.evaluate import demo
from experiments.m59.pairs import catalog, READS, PAIR
from tools.shop_quality.m57_review import require

SCENARIOS = (
    (
        ("查查有线紧凑键盘", "N"),
        ("键盘先不看了，换成无线鼠标", "M"),
        ("它的预算只有88.99元", "!M"),
        ("这款现在多少钱", "?"),
    ),
    (("分别选个浴巾和能遮雨的东西", "IQ"), ("刚才那件多少钱", "?")),
    (("查看运动水瓶和保温杯，每件上限50元", "!AB"),),
    (("给我一个保温杯，另一个想要洗衣机", "?"),),
    (("鼠标先不要了，改看鼠标", "?"),),
    (("鼠标和键盘每件上限80元", "!MN"),),
    (("我烘焙时需要称重", "F"),),
    (("查下眼罩，不超过39元", "J"),),
    (("请下单买一把雨伞", "?"),),
)


def check(card):
    require(card["complete"] and card["readonly"] and card["replay"])
    label = card["label"]
    items = catalog()
    answer = card["answer"]
    citations = {int(k) for k in re.findall(r"\[G(\d+)\]", answer)}
    keys = label.strip("!?")
    require(
        bool(answer)
        and card["calls"] == ([] if not keys else READS if len(keys) == 1 else PAIR)
    )
    if label.startswith("!"):
        cap = Decimal(re.search(r"(\d+(?:\.\d+)?)元", card["question"])[1])
        require(not card["ids"] and "超出" in answer and f"{cap:.2f}" in answer)
        evidence = []
        for k in keys:
            pid, p = items[k]
            price = Decimal(p["price"])
            if price > cap:
                evidence.append(
                    dict(
                        name=p["name"],
                        evidence_id=f"G{pid}",
                        price=f"{price:.2f}",
                        excess=f"{price - cap:.2f}",
                    )
                )
        require(
            evidence and card["receipts"] == [dict(cap=f"{cap:.2f}", items=evidence)]
        )
        require(all(v in answer for item in evidence for v in item.values()))
        require(citations == {int(e["evidence_id"][1:]) for e in evidence})
    else:
        ids = [items[k][0] for k in keys]
        require(
            not card["receipts"]
            and sorted(card["ids"]) == sorted(ids)
            and citations == set(ids)
        )
        require(
            all(
                items[k][1]["name"] in answer
                and str(float(items[k][1]["price"])) in answer
                for k in keys
            )
        )


async def turn(client, auth, sid, q, label):
    from tools.shop_e2e.m54_load import stream

    url = f"/api/agent/sessions/{sid}/runs"
    body = dict(provider="local_shop", request_id=str(uuid4()), message=q)
    post = await client.post(url, headers=auth, json=body)
    post.raise_for_status()
    rid = post.json()["id"]
    events = [e async for e in stream(client, auth, rid)]
    repeat = await client.post(url, headers=auth, json=body)
    replay = [e async for e in stream(client, auth, rid)]

    def of(kind):
        return [e["data"] for e in events if e["kind"] == kind]

    calls = [e["name"] for e in of("tool") if e["status"] == "started"]
    ended = [e["name"] for e in of("tool") if e["status"] == "completed"]
    return dict(
        question=q,
        label=label,
        ids=[p["id"] for d in of("product_sources") for p in d["products"]],
        calls=calls,
        receipts=of("budget_check"),
        answer=of("assistant")[0]["text"] if len(of("assistant")) == 1 else "",
        complete=[e["status"] for e in of("state")]
        == ["QUEUED", "RUNNING", "COMPLETED"]
        and calls == ended,
        replay=events == replay and repeat.json().get("id") == rid,
        readonly=not (of("operation") or of("preview")) and set(calls) <= set(PAIR),
        model_calls=len(of("usage")),
    )


async def collect(state, path):
    import httpx
    from tools.shop_e2e.m54_load import register, session

    url, _ = demo(state.resolve())
    with path.open("x") as f:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=100) as c:
            auth = await register(c)
            for scenario in SCENARIOS:
                sid = await session(c, auth)
                for q, label in scenario:
                    row = await turn(c, auth, sid, q, label)
                    print(json.dumps(row, ensure_ascii=False), file=f, flush=True)


def verify(path):
    cards = [json.loads(s) for s in path.read_text().splitlines()]
    require(
        [(r["question"], r["label"]) for r in cards]
        == [t for scenario in SCENARIOS for t in scenario]
    )
    for card in cards:
        check(card)
    require(sum(c["model_calls"] for c in cards) > 0)
    return dict(
        turns=len(cards),
        budget_checks=sum(len(c["receipts"]) for c in cards),
        replay=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    if args.state:
        asyncio.run(collect(args.state, args.path))
    print(json.dumps(verify(args.path)))
