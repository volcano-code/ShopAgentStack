"""Real shopping endpoint, Java products, reference follow-up and SSE replay."""

import argparse
import asyncio
from decimal import Decimal
import json
from pathlib import Path
import re
from experiments.m510.live import turn
from experiments.m58.evaluate import demo
from experiments.m59.pairs import PAIR, READS
from tools.shop_quality.m57_review import require
from .study import catalog

SCENARIOS = (
    (
        ("想买个能把沙拉拌匀的深碗", (13,)),
        ("它的预算只有74.99元", (-13,)),
        ("那款现在多少钱", ()),
    ),
    (("看看金属笔筒和深口沙拉碗", (43, 13)), ("这件的价格", ())),
    (("不想看笔筒，改看电子秤", (20,)),),
    (("给我下单一把办公剪刀", ()),),
    (("我要一个电钻", ()),),
    (("需要固定桌边电线防止滑落", (60,)),),
    (("洗完手希望擦干双手", ()),),
)


def check(row, label):
    require(row["complete"] and row["readonly"] and row["replay"] and row["answer"])
    require(row["model_calls"] in (0, 1))
    require(row["calls"] == ([] if not label else READS if len(label) == 1 else PAIR))
    ids = {int(n) for n in re.findall(r"\[G(\d+)\]", row["answer"])}
    require(ids == {10000 + abs(k) for k in label})
    if not label:
        require(not row["ids"] and not row["receipts"])
        return
    products = catalog()
    for k in label:
        p = products[abs(k)]
        require(p["name"] in row["answer"] and str(float(p["price"])) in row["answer"])
    if min(label) < 0:
        key = -label[0]
        item = products[key]
        require(not row["ids"] and len(row["receipts"]) == 1)
        cap = re.search(r"(\d+\.\d+)元", row["question"])[1]
        delta = f"{Decimal(item['price']) - Decimal(cap):.2f}"
        require(
            row["receipts"]
            == [
                dict(
                    cap=cap,
                    items=[
                        dict(
                            price=item["price"],
                            excess=delta,
                            name=item["name"],
                            evidence_id=f"G{10000 + key}",
                        )
                    ],
                )
            ]
            and cap in row["answer"]
            and delta in row["answer"]
        )
    else:
        require(
            sorted(row["ids"]) == sorted(10000 + k for k in label)
            and not row["receipts"]
        )


async def collect(state, path):
    import httpx
    from tools.shop_e2e.m54_load import register, session

    url, _ = demo(state.resolve())
    with path.open("x") as f:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=100) as c:
            h = await register(c)
            for group in SCENARIOS:
                sid = await session(c, h)
                for q, label in group:
                    r = await turn(c, h, sid, q, label)
                    print(json.dumps(r, ensure_ascii=False), file=f, flush=True)


def verify(path):
    cards = [json.loads(s) for s in path.read_text().splitlines()]
    expected = [t for group in SCENARIOS for t in group]
    require(len(cards) == len(expected))
    failed = []
    for i, (r, (q, label)) in enumerate(zip(cards, expected), 1):
        require(r["question"] == q and tuple(r["label"]) == label)
        try:
            check(r, label)
        except ValueError:
            failed.append(i)
    return dict(
        turns=len(cards),
        failed=failed,
        model_calls=sum(r["model_calls"] for r in cards),
        replay=all(r["replay"] for r in cards),
        readonly=all(r["readonly"] for r in cards),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    if args.state:
        asyncio.run(collect(args.state, args.path))
    result = verify(args.path)
    print(json.dumps(result))
    if result["failed"] or not result["model_calls"]:
        raise SystemExit(1)
