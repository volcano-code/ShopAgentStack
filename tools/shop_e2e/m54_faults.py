"""Serial M5.4 demo disruptions or a standalone M6.7 worker recovery probe."""

import argparse
import asyncio
from contextlib import contextmanager, aclosing
import json
from pathlib import Path
import subprocess
import time
from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked
from tools.shop_e2e.m54_load import register, session, stream, submit, target
from tools.shop_observability.m54 import observe

POLICY = "查一下我的订单和售后条件"


def ensure(ok):
    if not ok:
        raise ValueError("unexpected recovery result")


def verify_resume(head, tail, authoritative):
    events = head + tail
    ensure(head and tail and events == authoritative)
    ensure(observe(events, first=0, total=0)["result"] == "completed")
    return len(events)


@contextmanager
def disruption(execute, service):
    ensure(service in ("milvus", "policy-planner", "commerce-mcp"))
    pause = service == "commerce-mcp"
    try:
        execute("pause" if pause else "stop", service)
        yield
    finally:
        execute("unpause" if pause else "start", service)


def command(*args, timeout=90):
    return subprocess.check_output(
        [*runtime.DOCKER, *args], text=True, timeout=timeout, env=runtime.environment()
    )


def lifecycle(project, action, name):
    container = f"{project}-{name}-1"
    command(action, container)
    if action in ("start", "unpause"):
        for _ in range(75):
            if command("inspect", "--format", "{{.State.Health.Status}}", container).strip() == "healthy":
                return
            time.sleep(1)
        raise TimeoutError("recovery")


async def check_http(url, execute, record):
    import httpx

    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=120) as http:
        headers = await register(http)
        sid = await session(http, headers)

        async def begin():
            result = await submit(http, headers, sid, POLICY)
            result.raise_for_status()
            return result.json()["id"]

        async def check(planner):
            rid = await begin()
            events = [event async for event in stream(http, headers, rid)]
            ensure(observe(events, first=0, total=0)["result"] == "completed")
            ensure(any(e["kind"] == "delegation" and e["data"]["state"] == planner for e in events))
            ensure(any(e["kind"] == "citations" and e["data"]["sources"] for e in events))
            return events

        rid = await begin()
        async with aclosing(stream(http, headers, rid)) as feed:
            head = [await anext(feed)]
        tail = [event async for event in stream(http, headers, rid, head[-1]["id"])]
        saved = await http.get("/api/agent/runs/" + rid, headers=headers)
        record("resume", events=verify_resume(head, tail, saved.json()["events"]))
        await check("accepted")
        start = time.monotonic()
        with disruption(execute, "policy-planner"):
            await check("fallback")
            record("fallback")
        await check("accepted")
        record("planner_restored", seconds=time.monotonic() - start)
        with disruption(execute, "commerce-mcp"):
            rid = await begin()
            await asyncio.sleep(2)
            r = await http.post("/api/agent/runs/" + rid + "/stop", headers=headers, json={})
            ensure(r.json()["status"] == "STOPPED")
            events = [event async for event in stream(http, headers, rid)]
            ensure(observe(events, first=0, total=0)["result"] == "cancelled")
            record("slow_cancel", seconds=2)
        await check("accepted")
        record("tools_restored")


def hybrid(project, execute, record):
    def probe(outage):
        command(
            "exec",
            "-e",
            "SHOP_AGENT_STACK_P3C_LIVE=true",
            "-e",
            "SHOP_AGENT_STACK_P3C_OUTAGE=" + str(outage).lower(),
            project + "-agent-1",
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/test_p3c_live.py::test_hybrid_availability",
            timeout=180,
        )

    probe(False)
    start = time.monotonic()
    with disruption(execute, "milvus"):
        probe(True)
        record("bm25_fallback")
    probe(False)
    record("hybrid_restored", seconds=time.monotonic() - start)
    start = time.monotonic()
    initial = None
    samples = 0
    while True:
        status = command(
            "inspect",
            "--format",
            "{{.State.StartedAt}} {{.State.Health.Status}} {{.RestartCount}}",
            project + "-milvus-1",
        ).strip()
        if initial is None:
            initial = status
        ensure(status == initial and status.split()[1] == "healthy")
        elapsed = time.monotonic() - start
        if samples % 10 == 0 or elapsed >= 1800:
            probe(False)
        samples += 1
        record("health", seconds=elapsed, samples=samples)
        if elapsed >= 1800:
            return
        time.sleep(min(30, 1800 - elapsed))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--scenario", required=True, choices=["http", "milvus", "lease"])
    args = p.parse_args()
    if args.scenario == "lease":
        if args.state is not None:
            p.error("lease runs only on its own temporary database")
        from experiments.m67.faults import run
        with args.out.open("x", encoding="utf-8") as output:
            try:
                result = run()
            except Exception as exc:
                print(json.dumps(dict(stage="failed", error=type(exc).__name__)), file=output)
                raise
            print(json.dumps(result, sort_keys=True), file=output)
        return
    if args.state is None:
        p.error("--state is required for demo scenarios")
    state = args.state.resolve()
    ensure(state.name.startswith("m54-"))
    with locked(ROOT, state), args.out.open("x") as f:

        def record(stage, **values):
            print(json.dumps(dict(stage=stage, **values)), file=f, flush=True)

        owner, spec = load(ROOT, state)
        options = owner["options"]
        url = target(options)
        project = owner["project"]
        runtime.local_engine(state)

        def check_stack():
            resources = runtime.resources(state, project)
            runtime.require_volumes(runtime._life(state), resources)
            ensure(runtime._status(state, owner, spec, resources)["ready"])

        check_stack()

        def execute(action, name):
            lifecycle(project, action, name)

        try:
            if args.scenario == "http":
                ensure(options["a2a"] and options["seed_import"])
                asyncio.run(check_http(url, execute, record))
            else:
                ensure(options["retrieval"] == "hybrid")
                hybrid(project, execute, record)
        finally:
            check_stack()
        record("verified")


if __name__ == "__main__":
    main()
