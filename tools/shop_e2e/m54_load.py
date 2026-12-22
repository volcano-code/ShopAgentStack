"""Closed-loop local fixture load, serialized rounds. Uses the locked Agent HTTPX dependency."""

import argparse
import asyncio
import json
from pathlib import Path
import secrets
import time
from uuid import uuid4
from tools.shop_observability.m54 import observe, failure, summary

LEVELS = (1, 4, 8, 16)
QUESTION = "请推荐一款 35 元以内的水杯"
STRATEGY = "plan_execute"


def target(options):
    port = options["port"]
    if (
        type(port) is not int
        or not 1024 <= port <= 65535
        or options.get("fixture") is not True
        or options.get("model_network") is not False
    ):
        raise ValueError("requires an isolated local fixture")
    return "http://127.0.0.1:" + str(port)


def schedule():
    for level in LEVELS:
        for repeat in (1, 2, 3):
            yield level, repeat, 60, 300


async def register(client):
    async def business(method, path, **kwargs):
        r = await client.request(method, "/api/portal/sso/" + path, **kwargs)
        if r.status_code != 200 or r.json()["code"] != 200:
            raise ValueError("synthetic setup refused")
        return r.json().get("data")

    user = dict(username="m54_" + uuid4().hex[:10], password=uuid4().hex + "aM1!")
    phone = "000" + str(secrets.randbelow(100000000)).zfill(8)
    code = await business("GET", "getAuthCode", params={"telephone": phone})
    await business("POST", "register", data=dict(user, telephone=phone, authCode=code))
    login = await business("POST", "login", data=user)
    return {"Authorization": login["tokenHead"] + login["token"]}


async def session(client, headers):
    r = await client.post("/api/agent/sessions", headers=headers, json={})
    r.raise_for_status()
    return r.json()["id"]


async def submit(client, headers, sid, question=QUESTION):
    return await client.post(
        f"/api/agent/sessions/{sid}/runs",
        headers=headers,
        json=dict(
            provider="fixture", request_id=str(uuid4()), message=question, supervisor=True, strategy=STRATEGY
        ),
    )


async def stream(client, headers, rid, after=0):
    async with client.stream(
        "GET", f"/api/agent/runs/{rid}/events", params={"after": after}, headers=headers
    ) as r:
        r.raise_for_status()
        async for line in r.aiter_lines():
            if line.startswith("data:"):
                yield json.loads(line[5:])


async def once(client, headers, sid):
    import httpx

    start = time.monotonic()

    def elapsed():
        return (time.monotonic() - start) * 1000

    accepted = False
    try:
        async with asyncio.timeout(115):
            r = await submit(client, headers, sid)
            if r.status_code == 429:
                return failure("rejected", elapsed(), False)
            r.raise_for_status()
            accepted = True
            events = []
            first = None
            async for event in stream(client, headers, r.json()["id"]):
                if not events:
                    first = elapsed()
                events.append(event)
            return observe(events, first=first, total=elapsed())
    except (httpx.TimeoutException, TimeoutError):
        return failure("timeout", elapsed(), accepted)
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return failure("transport", elapsed(), accepted)


async def window(client, actors, seconds):
    rows = []
    start = time.monotonic()

    async def lane(headers, sid):
        while time.monotonic() - start < seconds:
            row = await once(client, headers, sid)
            rows.append(row)
            if not row["accepted"]:
                await asyncio.sleep(0.25)

    await asyncio.gather(*(lane(*actor) for actor in actors))
    return summary(rows, seconds=time.monotonic() - start)


async def exercise(url, out, levels, smoke):
    import httpx

    async with httpx.AsyncClient(
        base_url=url, trust_env=False, follow_redirects=False, timeout=120
    ) as client:
        if (await client.get("/api/agent/health")).status_code != 200:
            raise ValueError("agent unavailable")
        actors = []
        for _ in range(max(levels)):
            headers = await register(client)
            actors.append((headers, await session(client, headers)))
        for n, rep, warm, duration in schedule():
            if n not in levels or (smoke and rep != 1):
                continue
            print("start", n, rep, flush=True)
            warmup = await window(client, actors[:n], 2 if smoke else warm)
            measured = await window(client, actors[:n], 4 if smoke else duration)
            record = dict(
                version=1,
                smoke=smoke,
                strategy=STRATEGY,
                concurrency=n,
                repeat=rep,
                warmup=warmup,
                measured=measured,
            )
            with (out / f"c{n}-r{rep}.json").open("x") as f:
                json.dump(record, f, indent=2, allow_nan=False)
            print(n, rep, measured["outcomes"], measured["latency"]["total"], flush=True)
            if measured["accepted"] == 0 or measured["duplicate"] or measured["completion"] < 0.9:
                raise RuntimeError("invalid measurement, retained result")


DRAIN_QUERY = "SELECT COUNT(*) FROM runs WHERE status IN ('QUEUED','RUNNING','CONFIRMING','STOPPING')"


def read_active(project):
    from tools.shop_demo import runtime
    import subprocess

    program = (
        "import sqlite3; db=sqlite3.connect('file:/data/agent.sqlite?mode=ro',uri=True); "
        f"print(db.execute({DRAIN_QUERY!r}).fetchone()[0])"
    )
    return int(
        subprocess.check_output(
            [*runtime.DOCKER, "exec", project + "-agent-1", "python", "-c", program],
            env=runtime.environment(),
            timeout=15,
        )
    )


def main():
    import sys
    if sys.argv[1:2] == ["paired"]:
        from experiments.m67.protocol import main as paired
        return paired(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--level", type=int, choices=LEVELS)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    state = args.state.resolve()
    from tools.shop_demo import runtime

    status = runtime.status(state)
    owner = json.loads((state / "owner.json").read_text())
    if not state.name.startswith("m54-") or not status["ready"] or status["phase"] != "ready":
        raise ValueError("fixture not ready")
    url = target(owner["options"])
    if read_active(status["project"]):
        raise ValueError("fixture busy")
    args.out.mkdir(parents=True, exist_ok=False)
    asyncio.run(exercise(url, args.out, [args.level] if args.level else LEVELS, args.smoke))
    if not args.smoke:
        time.sleep(60)
        active = read_active(status["project"])
        with (args.out / "drain.json").open("x") as f:
            json.dump(dict(wait_seconds=60, active=active), f)
        if active:
            raise RuntimeError("active work remains after 60 seconds")


if __name__ == "__main__":
    main()
