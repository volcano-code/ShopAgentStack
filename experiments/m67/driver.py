"""Single-host HTTP/SSE driver. Run only as a dedicated offline process."""

import asyncio
from contextlib import asynccontextmanager, nullcontext
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn
from cryptography.fernet import Fernet
from mcp.server.fastmcp import FastMCP
from shop_agent_stack import app, tools, run_metrics, local_shop, local_planner
from shop_agent_stack import product_recall as recall
from shop_agent_stack.semantic_selection import decode
from shop_agent_stack.shopping_decision import Decision
from experiments.m61.audit import catalog
from .local_model import MENUS

PRODUCTS = catalog()
SETTINGS = {
    f"SHOP_AGENT_STACK_{k}": "true"
    for k in (
        "ENABLE_TEST_PROVIDER",
        "LOCAL_PLANNER",
        "LOCAL_SHOPPING",
        "PRODUCT_RECALL",
    )
}
BASE = "http://127.0.0.1:8011"


def commerce():
    """Exercise actual MCP discovery and structured calls over a private socket."""
    service = FastMCP(
        "seed", stateless_http=True, json_response=True, log_level="ERROR"
    )

    @service.tool()
    def search_products(query: str) -> dict:
        return {"products": [p for p in PRODUCTS.values() if query in p["name"]][:5]}

    @service.tool()
    def get_product(product_id: int) -> dict:
        return {"product": PRODUCTS[product_id]}

    return service.streamable_http_app()


@asynccontextmanager
async def serve(application, sock):
    config = uvicorn.Config(
        application,
        uds=str(sock),
        access_log=False,
        log_config=None,
        log_level="error",
        ws="none",
        lifespan="on",
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    # Let asyncio.run handle Ctrl-C, including when two servers are nested.
    server.capture_signals = nullcontext
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("startup")
                await asyncio.sleep(0.005)
        yield
    finally:
        server.should_exit = True
        await task


def connection(sock):
    @asynccontextmanager
    async def connect(execution):
        if execution != "synthetic":
            raise ValueError("synthetic runs only")
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(sock)),
            trust_env=False,
            timeout=20,
        ) as client:
            async with tools.streamable_http_client(
                BASE + "/mcp", http_client=client
            ) as (r, w, _):
                async with tools.ClientSession(r, w) as session:
                    await session.initialize()
                    yield session

    return connect


async def identity(value):
    if value not in {str(i) for i in range(1, 17)}:
        raise ValueError("synthetic actor")
    return dict(memberId=int(value), executionToken="synthetic")


def selector(engine):
    # Freeze the candidate sets, varying only the decision path between engines.
    original = recall.select

    async def select(text, recent, cues, ask, **options):
        if recent or text not in dict(MENUS):
            raise ValueError("unexpected history or menu")
        indices = dict(MENUS)[text]
        if engine == "fixed":
            return await original(text, recent, cues, ask, arm="rule", **options)
        slate = recall.Slate((((text,), indices),))
        (pos,) = decode(await ask(slate), len(indices))
        return Decision("model", (indices[pos],), reason="use")

    return select


@asynccontextmanager
async def isolated(root, engine, source):
    if engine not in {"fixed", "qwen"} or app.tasks:
        raise RuntimeError("require a clean dedicated worker")
    timings = {}
    key = root / "key"
    key.write_bytes(Fernet.generate_key())
    settings = dict(
        SETTINGS,
        SHOP_AGENT_STACK_AGENT_DB=str(root / "initial.db"),
        SHOP_AGENT_STACK_KEY_FILE=str(key),
    )
    original = local_planner.request

    async def request(body):
        rid = run_metrics.current_run_id()
        if engine != "qwen" or not rid or rid in timings:
            raise ValueError("unexpected inference")
        try:
            data = await original(body)
        except httpx.TimeoutException:
            timings[rid] = {"timeout": True}
            raise
        timings[rid] = data["timing"]
        return data

    with (
        patch.dict(os.environ, settings, clear=True),
        patch.object(app, "identity", identity),
        patch.object(tools, "connect", connection(root / "mcp")),
        patch.object(recall, "SOCKET", str(root / "no-index")),
        patch.object(local_planner, "SOCKET", str(source / "model.sock")),
        patch.object(local_planner, "request", request),
        patch.object(recall, "select", selector(engine)),
        run_metrics.capture_commits() as commits,
    ):
        async with serve(commerce(), root / "mcp"), serve(app.app, root / "agent"):
            yield commits, timings


def ms(seconds):
    return round(seconds * 1000, 6)


async def receive(client, url, headers, events, marks):
    async with client.stream("GET", url, headers=headers) as response:
        response.raise_for_status()
        cursor = None
        async for line in response.aiter_lines():
            if line.startswith("id: "):
                cursor = int(line[4:])
            if not line.startswith("data: "):
                continue
            now = monotonic()
            event = json.loads(line[6:])
            if cursor != event["id"] or (events and cursor <= events[-1]["id"]):
                raise ValueError("invalid event offset")
            cursor = None
            events.append(event)
            marks.setdefault("first", now)
            if (
                event["kind"] in ("assistant", "assistant_delta")
                and event["data"]["text"].strip()
            ):
                marks.setdefault("answer", now)


def validate(events, case, engine):
    states = [e["data"] for e in events if e["kind"] == "state"]
    tools_done = [
        e["data"]["name"]
        for e in events
        if e["kind"] == "tool" and e["data"]["status"] == "completed"
    ]
    cards = [e["data"]["products"] for e in events if e["kind"] == "product_sources"]
    hint, ids = MENUS[case]
    expected = PRODUCTS[10001 + ids[case]]
    usage = [e["data"] for e in events if e["kind"] == "usage"]
    texts = [e["data"]["text"] for e in events if e["kind"] == "assistant"]
    return (
        [s["status"] for s in states] == ["QUEUED", "RUNNING", "COMPLETED"]
        and tools_done == ["search_products", "get_product"]
        and cards == [[expected]]
        and hint in expected["name"]
        and len(texts) == 1
        and expected["name"] in texts[0]
        and len(usage) == int(engine == "qwen")
        and all(u["usage_known"] and u["finish_reason"] == "stop" for u in usage)
    )


async def once(client, sid, lane, index, origin, engine, commits, timings):
    case = index % len(MENUS)
    headers = {"authorization": str(lane + 1)}
    body = dict(
        provider=local_shop.PROVIDER, request_id=str(uuid4()), message=MENUS[case][0]
    )
    marks, events = {}, []
    start = monotonic()
    retries = 0
    rid = None
    outcome = "invalid"
    detail = {}
    try:
        async with asyncio.timeout(90):
            while True:
                sent = monotonic()
                response = await client.post(
                    f"/sessions/{sid}/runs", headers=headers, json=body
                )
                if response.status_code != 429 or retries >= 240:
                    break
                retries += 1
                await asyncio.sleep(min(0.05 * retries, 0.25))
            response.raise_for_status()
            rid = response.json()["id"]
            await receive(client, f"/runs/{rid}/events", headers, events, marks)
        end = monotonic()
        if timings.get(rid, {}).get("timeout"):
            outcome = "timeout"
        elif validate(events, case, engine) and rid in commits:
            entered, committed = commits[rid]
            ops = next(
                e["data"]["ops"]
                for e in events
                if e["kind"] == "state" and e["data"]["status"] == "COMPLETED"
            )
            timing = (
                timings[rid] if engine == "qwen" else {"queue_ms": 0, "infer_ms": 0}
            )
            detail = dict(
                admission=ms(sent - start),
                queue=ops["queue"],
                first=ms(marks["first"] - start),
                answer=ms(marks["answer"] - start),
                model=ops["model"],
                tool=ops["tool"],
                model_queue=timing["queue_ms"],
                inference=timing["infer_ms"],
                persist=ms(committed - entered),
                commit_at=ms(committed - start),
                tail=ms(end - committed),
            )
            outcome = "ok"
    except (TimeoutError, httpx.TimeoutException):
        outcome, end = "timeout", monotonic()
    except (ValueError, KeyError, httpx.HTTPError):
        outcome, end = "transport", monotonic()
    result = dict(
        index=index,
        case=case,
        start=ms(start - origin),
        total=ms(end - start),
        retries=retries,
        events=len(events),
        outcome=outcome,
        metrics=detail,
    )
    return result, rid, events


async def trial(root, engine, label, n, count, observers):
    # Fresh Store plus an equal empty session per arrival. No output from a
    # previous arm, including a failed arm, can become history in this one.
    if app.tasks:
        raise RuntimeError("previous trial has not drained")
    app.store = app.Store(str(root / f"{label}.db"))
    app.preferences = app.Preferences(app.store)
    sessions = [app.store.new_session(1 + i % n)["id"] for i in range(count)]
    async with httpx.AsyncClient(
        base_url=BASE,
        transport=httpx.AsyncHTTPTransport(uds=str(root / "agent")),
        trust_env=False,
        timeout=100,
    ) as client:
        origin = monotonic()

        async def lane(j):
            return [
                await once(client, sessions[i], j, i, origin, engine, *observers)
                for i in range(j, count, n)
            ]

        groups = await asyncio.gather(*(lane(j) for j in range(n)))
    rows = []
    for group in groups:
        for row, rid, events in group:
            if rid and events != app.store.run(rid, 1 + row["index"] % n)["events"]:
                row.update(outcome="replay", metrics={})
            rows.append(row)
    with app.store.db() as db:
        active = db.execute(
            "SELECT count(*) FROM runs WHERE status IN ('RUNNING','QUEUED','STOPPING','CONFIRMING')"
        ).fetchone()[0]
    if active or app.tasks:
        raise RuntimeError("undrained trial")
    return sorted(rows, key=lambda r: r["index"])


async def drain(source, seq):
    """A closed HTTP client can leave real inference running on the worker."""
    start = monotonic()
    async with (
        asyncio.timeout(120),
        httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(source / "model.sock")),
            trust_env=False,
            timeout=10,
        ) as client,
    ):
        while True:
            status = (
                (await client.get("http://localhost/idle")).raise_for_status().json()
            )
            peak = status["peak_rss_kib"]
            if type(peak) is not int or peak <= 0 or type(status["idle"]) is not bool:
                raise ValueError("invalid worker probe")
            if status["idle"]:
                return dict(seq=seq, peak_rss_kib=peak, wait_ms=ms(monotonic() - start))
            await asyncio.sleep(0.1)


async def run(plan, source, save):
    drains = []
    for engine in dict.fromkeys(t["engine"] for t in plan):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            async with isolated(root, engine, source) as observers:
                if engine == "qwen":
                    await drain(source, -1)
                for arm in ("poll", "wake"):
                    os.environ["SHOP_AGENT_STACK_SSE_WAKE"] = str(arm == "wake").lower()
                    rows = await trial(root, engine, arm, 1, 1, observers)
                    if rows[0]["outcome"] != "ok":
                        raise RuntimeError(
                            f"{engine} {arm} warmup {rows[0]['outcome']}"
                        )
                for t in plan:
                    if t["engine"] == engine:
                        os.environ["SHOP_AGENT_STACK_SSE_WAKE"] = str(
                            t["arm"] == "wake"
                        ).lower()
                        rows = await trial(
                            root,
                            engine,
                            t["seq"],
                            t["concurrency"],
                            t["count"],
                            observers,
                        )
                        save(t, rows)
                        if engine == "qwen":
                            drains.append(await drain(source, t["seq"]))
    return drains
