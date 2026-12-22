"""Fault injection with live planning and a synthetic in-memory tool double."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from tools.shop_demo.state import ROOT, load

sys.path.insert(0, str(ROOT / "services/agent/tests"))
from test_supervisor_m42 import PROMPT, commerce
from shop_agent_stack import local_planner, tools
from shop_agent_stack.harness import Harness
from shop_agent_stack.supervisor import Supervisor


async def exercise():
    trace = []
    calls = []
    usage = []

    async def missing(name, args):
        calls.append(name)
        if name == "search_policies":
            return {"evidence": []}
        return await commerce(name, args)

    async def decide(messages, definitions):
        reply, bill = await local_planner.complete(messages, definitions, 128)
        usage.append(bill["total_tokens"])
        return reply

    def record(kind, data):
        if kind == "harness" and "batches" in data:
            trace.append(data["batches"])

    driver = Harness("plan_execute", tools.MODEL_TOOLS | {"get_policy_source"}, decide)
    try:
        result = await Supervisor(
            PROMPT, missing, record, live_readback=True, harness=driver
        ).run()
    except ValueError:
        return dict(plans=trace, calls=calls, tokens=usage, rejected=True)
    return dict(
        plans=trace,
        calls=calls,
        tokens=usage,
        rejected=False,
        replans=result["replans"],
        policy_citations=len(result["policy_citations"]),
        recommendations=len(result["recommend"]),
        missing=result["missing"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    state = parser.parse_args().state.resolve()
    owner, _ = load(ROOT, state)
    if not owner["options"].get("local_planner"):
        parser.error("opt-in local demo required")
    os.chdir(state / "inference")
    local_planner.SOCKET = "vllm.sock"
    os.environ["SHOP_AGENT_STACK_LOCAL_PLANNER"] = "true"
    row = asyncio.run(exercise())
    print(json.dumps(row))
    if (
        row["rejected"]
        or row["replans"] != 1
        or row["policy_citations"]
        or row["calls"].count("get_my_order") != 1
        or len(row["calls"]) > 8
    ):
        raise SystemExit(1)
