"""Real HTTP checks for single-purpose grouping, budgets, true comparisons and rejection."""

import argparse
import asyncio
import json
from pathlib import Path
from experiments.m511.live import check, turn, demo
from tools.shop_quality.m57_review import require

SCENARIOS = (
    (
        ("找个装戒指和耳钉的盘子", (25,)),
        ("它的预算只有44.99元", (-25,)),
        ("那款现在多少钱", ()),
    ),
    (("需要一个用来搅拌面糊和刮取残留的工具", (15,)),),
    (("我想要比较轻便的斜挎包", (63,)), ("不看斜挎包了，改看无线鼠标", (51,))),
    (("比较一下点阵笔记本和金属书立", (41, 45)), ("刚才那件多少钱", ())),
    (("帮我比较一下金属笔筒", ()),),
    (("买笔筒和激光打印机，缺一不可", ()),),
    (("帮我下单一件能装茶和咖啡的杯子", ()),),
    (("需要能同时收纳项链和货车的东西", ()),),
)


async def collect(path, state):
    import httpx
    from tools.shop_e2e.m54_load import register, session

    url, _ = demo(state.resolve())
    with path.open("x") as f:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=100) as c:
            auth = await register(c)
            for group in SCENARIOS:
                sid = await session(c, auth)
                for q, label in group:
                    row = await turn(c, auth, sid, q, label)
                    print(json.dumps(row, ensure_ascii=False), file=f, flush=True)


def verify(path):
    rows = list(map(json.loads, path.read_text().splitlines()))
    expected = [t for group in SCENARIOS for t in group]
    require(len(rows) == len(expected))
    failed = []
    for i, (r, (q, label)) in enumerate(zip(rows, expected), 1):
        require(r["question"] == q and tuple(r["label"]) == label)
        try:
            check(r, label)
        except ValueError:
            failed.append(i)
    return dict(
        turns=len(rows),
        failed=failed,
        replay=all(r["replay"] for r in rows),
        readonly=all(r["readonly"] for r in rows),
        calls=sum(len(r["calls"]) for r in rows),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    if args.state:
        asyncio.run(collect(args.path, args.state))
    result = verify(args.path)
    print(json.dumps(result))
    if result["failed"]:
        raise SystemExit(1)
