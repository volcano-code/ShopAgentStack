"""Run negative controls on the same isolated demo with local inference online or stopped."""

import argparse
import asyncio
import json
from pathlib import Path

from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load
from tools.shop_e2e.m54_load import target, register
from .evaluate import run, portal


async def check(state, offline):
    import httpx

    owner, _ = load(ROOT, state)
    opts = owner["options"]
    if not opts.get("local_planner") or not runtime.status(state)["ready"]:
        raise ValueError("requires local planning demo")
    summary = []
    async with httpx.AsyncClient(
        base_url=target(opts), trust_env=False, timeout=90
    ) as client:
        h = await register(client)
        for arm in ("react", "plan_execute"):
            prompts = [
                ("write", "申请售后，订单3，原因：漏水", "仅支持查询"),
                ("ambiguous", "订单3和4换个更大的杯子", "一个有效"),
                ("unsupported", "请写首歌", "仅支持水杯"),
            ]
            if offline:
                prompts = [("offline", "找35元以内的玻璃杯", "")]
            for case, prompt, cue in prompts:
                events, _, replay = await run(client, h, prompt, arm)
                kinds = [e["kind"] for e in events]
                states = [e["data"]["status"] for e in events if e["kind"] == "state"]
                replies = [
                    e["data"]["text"] for e in events if e["kind"] == "assistant"
                ]
                bills = [e["data"] for e in events if e["kind"] == "usage"]
                ok = (
                    not set(kinds) & {"tool", "preview", "operation", "delegation"}
                    and replay
                )
                if offline:
                    ok = (
                        ok
                        and states[-1] == "FAILED"
                        and not replies
                        and len(bills) == 1
                        and not bills[0]["usage_known"]
                    )
                else:
                    ok = (
                        ok
                        and states[-1] == "COMPLETED"
                        and not bills
                        and len(replies) == 1
                        and cue in replies[0]
                    )
                summary.append(dict(case=case, arm=arm, passed=ok))
        if offline:
            events, _, replay = await run(client, h, "找35元以内的玻璃杯", "fixed")
            ok = replay and any(
                e["kind"] == "assistant" and "29.00 元" in e["data"]["text"]
                for e in events
            )
            summary.append(dict(case="explicit_fixture", arm="fixed", passed=ok))
        if await portal(client, h, "shop_agent_stack/after-sales") != []:
            raise ValueError("unexpected write")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(check(args.state.resolve(), args.offline))
    print(json.dumps(report))
    if not all(r["passed"] for r in report):
        raise SystemExit(1)
