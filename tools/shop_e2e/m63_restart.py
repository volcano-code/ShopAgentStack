"""Restart ONLY the disposable M6.3 Agent, with a paused and an active session."""

from time import sleep
from uuid import uuid4

import httpx

from experiments.m63.study import require
from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked
from .m62r_sku import mysql_id, require_fixture
from .m63_confirm import fixture_customer
from .m63_study import STATE


def run(client, container):
    _, _, portal, agent = fixture_customer(client)
    sid = agent("/sessions", {})["id"]

    def turn(message):
        r = agent(
            f"/sessions/{sid}/runs",
            dict(provider="local_shop", message=message, request_id=str(uuid4())),
        )
        for _ in range(150):
            r = agent("/runs/" + r["id"])
            if r["status"] == "COMPLETED":
                return r
            require(r["status"] in ("QUEUED", "RUNNING"), "shopping failed")
            sleep(0.1)
        raise ValueError("shopping timeout")

    def answer(r):
        (e,) = [e for e in r["events"] if e["kind"] == "assistant"]
        return e["data"]["text"]

    first = turn("我有背包，藏蓝晴雨伞必需，营地灯可选，预算300元")
    require("228.00" in answer(first), "initial total")
    require("89.00" in answer(turn("预算改为200元")), "budget update")
    pause = turn("暂停任务")
    require("已暂停" in answer(pause), "pause")
    other = agent("/sessions", {})["id"]
    url = f"/sessions/{other}/runs"
    request = dict(provider="fixture", message="测试慢响应", request_id=str(uuid4()))
    running = agent(url, request)
    path = "/runs/" + running["id"]
    for _ in range(60):
        if agent(path)["status"] == "RUNNING":
            break
        sleep(0.05)
    else:
        raise ValueError("fixture not running")
    runtime.command(
        STATE,
        "m63-restart",
        [*runtime.DOCKER, "restart", "--time", "0", container],
        timeout=40,
    )
    for _ in range(120):
        try:
            if client.get("/api/agent/health").status_code == 200:
                break
        except httpx.TransportError:
            pass
        sleep(0.25)
    else:
        raise ValueError("agent not ready")
    interrupted = agent(path)
    require(interrupted["status"] == "INTERRUPTED", "missing interruption")
    replay = agent(url, request)
    require(replay["id"] == running["id"], "duplicate execution")
    require(agent(path)["events"] == interrupted["events"], "changed replay")
    states = [
        e["data"]["status"] for e in interrupted["events"] if e["kind"] == "state"
    ]
    require(
        states.count("INTERRUPTED") == 1 and states[-1] == "INTERRUPTED", "terminal"
    )
    print(
        "Active fixture interrupted exactly once, same request replayed without execution."
    )
    require(agent("/runs/" + pause["id"])["events"] == pause["events"], "pause lost")
    result = turn("继续任务")
    text = answer(result)
    require("已恢复" in text and "89.00" in text and "舍弃可选" in text, "lost budget")
    reads = [
        e["data"]["name"]
        for e in result["events"]
        if e["kind"] == "tool" and e["data"]["status"] == "completed"
    ]
    require(reads.count("get_product") == 2 and len(reads) <= 5, "missing fact reads")
    require(any(e["data"].get("user_wait_ms", 0) > 0 for e in result["events"]), "wait")
    require(not portal("/shop_agent_stack/after-sales"), "unexpected application")
    print(
        f"Paused plan survived restart, 200 CNY cap, 89 CNY result, {len(reads)} fresh reads, wait recorded."
    )


def main():
    with locked(ROOT, STATE):
        owner, layout = load(ROOT, STATE)
        options = owner["options"]
        require_fixture(options)
        runtime.local_engine(STATE)
        current = runtime.resources(STATE, owner["project"])
        runtime.require_volumes(runtime._life(STATE), current)
        require(
            runtime._status(STATE, owner, layout, current)["ready"], "demo not ready"
        )
        mysql_id(current, owner["project"], options)
        (container,) = (
            row["Id"]
            for row in current["container"]
            if row["Config"]["Labels"]["com.docker.compose.service"] == "agent"
        )
        with httpx.Client(
            base_url=f"http://127.0.0.1:{options['port']}", trust_env=False, timeout=20
        ) as client:
            run(client, container)


if __name__ == "__main__":
    main()
