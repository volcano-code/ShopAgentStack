"""Same-host read-only recovery probe. Only child workers on a new temporary DB exit."""

import asyncio
from contextlib import aclosing
import json
import multiprocessing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from shop_agent_stack.run_lease import LeasedStore, LostLease
from tools.shop_e2e.m54_faults import ensure, verify_resume

TTL_MS = 2_000
FAULT_EXIT = 67


def _receive(pipe):
    if not pipe.poll(20):
        raise TimeoutError("worker coordination")
    return pipe.recv()


def _compete(path, rid, index, barrier, pipe):
    store = LeasedStore(path)
    worker = f"worker-{index}"
    barrier.wait(timeout=15)
    token = store.claim(rid, 1, worker, ttl_ms=TTL_MS)
    if token:
        # The next event is durable but will not reach the first SSE reader.
        ids = [store.publish_once(token, seq, "status", {"step": seq}) for seq in (1, 2)]
        pipe.send((token, ids))
        ensure(_receive(pipe) == "exit")
        os._exit(FAULT_EXIT)  # intentionally skip worker teardown and renewal

    pipe.send(None)
    ensure(_receive(pipe) == "takeover")
    deadline = time.monotonic() + 10
    while (token := store.claim(rid, 1, worker)) is None:
        if time.monotonic() >= deadline:
            raise TimeoutError("expired lease not reclaimed")
        time.sleep(0.02)
    store.renew(token)
    # Retry both writes as if their acknowledgements to the worker were lost.
    ids = [store.publish_once(token, seq, "status", {"step": seq}) for seq in (1, 2, 3)]
    pipe.send((token, ids))
    ensure(_receive(pipe) == "finish")
    store.complete(token, "已完成只读查询", {"step": 3})


async def _read_sse(store, rid, *, after=0, disconnect_at=None):
    """Use the application StreamingResponse and a synthetic ASGI disconnect."""
    from starlette.requests import Request
    from shop_agent_stack import app

    async def identity(_):
        return {"memberId": 1}

    disconnected = False

    async def receive():
        return {"type": "http.disconnect"} if disconnected else {"type": "http.request", "body": b""}

    events = []
    with patch.object(app, "store", store, create=True), patch.object(app, "identity", identity):
        request = Request({"type": "http"}, receive)
        response = await app.events(rid, request, after)
        ensure(response.media_type == "text/event-stream")
        async with aclosing(response.body_iterator) as stream:
            async for chunk in stream:
                if chunk.startswith(":"):
                    continue
                event_id, payload = chunk.strip().splitlines()
                event = json.loads(payload.removeprefix("data: "))
                ensure(event_id == f"id: {event['id']}")
                events.append(event)
                if event["id"] == disconnect_at:
                    disconnected = True
        ensure(disconnect_at is None or await request.is_disconnected())
    return events


def _rejected(call):
    try:
        call()
    except LostLease:
        return True
    raise ValueError("unfenced writer")


def _scenario(store, sid, rid, children, pipes):
    entries = [_receive(pipe) for pipe in pipes]
    ensure(sum(entry is not None for entry in entries) == 1)
    loser = entries.index(None)
    winner = 1 - loser
    old, saved = entries[winner]
    head = asyncio.run(_read_sse(store, rid, disconnect_at=saved[0]))
    ensure(head[-1]["id"] == saved[0])
    pipes[winner].send("exit")
    children[winner].join(timeout=10)
    ensure(children[winner].exitcode == FAULT_EXIT)
    # Another opener must not interrupt the task or steal a live lease.
    reopened = LeasedStore(store.path)
    ensure(reopened.claim(rid, 1, "early") is None)
    pipes[loser].send("takeover")
    current, retry = _receive(pipes[loser])
    ensure((old.version, current.version) == (1, 2) and retry[:2] == saved)
    # Deliver delayed work with the actual token held by the dead worker.
    stale = {
        "renew": _rejected(lambda: store.renew(old)),
        "event": _rejected(lambda: store.publish_once(old, 4, "status", {"step": 4})),
        "completion": _rejected(lambda: store.complete(old, "旧结果", {})),
        "failure": _rejected(lambda: store.fail(old)),
    }
    pipes[loser].send("finish")
    children[loser].join(timeout=10)
    ensure(children[loser].exitcode == 0)
    duplicate_rejected = _rejected(lambda: store.complete(current, "重复结果", {}))
    tail = asyncio.run(_read_sse(reopened, rid, after=head[-1]["id"]))
    events = reopened.run(rid, 1)["events"]
    verify_resume(head, tail, events)
    ensure(tail[0]["id"] == saved[1])
    with reopened.db() as db:
        writes = db.execute("SELECT COUNT(*) FROM snapshot_writes").fetchone()[0]
    ensure(reopened.task_context(sid, 1) == {"step": 3})
    terminals = sum(e["kind"] == "state" and e["data"]["status"] == "COMPLETED" for e in events)
    answers = sum(e["kind"] == "assistant" for e in events)
    progress = [e["data"]["step"] for e in events if e["kind"] == "status"]
    ensure(writes == answers == terminals == 1 and progress == [1, 2, 3])
    received = [e["id"] for e in head + tail]
    committed = [e["id"] for e in events]
    return dict(
        schema="m67-lease-v1", scope="same_host_sqlite_wal_read_only", workers=len(children),
        first_claims=sum(entry is not None for entry in entries), injected_exit=children[winner].exitcode,
        ttl_ms=TTL_MS, versions=[old.version, current.version], stale_rejected=stale,
        duplicate_completion_rejected=duplicate_rejected, durable_before_exit=saved, retried_ids=retry,
        sse=dict(transport="asgi_body_iterator", ack=head[-1]["id"], head=[e["id"] for e in head],
                 tail=[e["id"] for e in tail], committed=committed),
        snapshot_writes=writes, answers=answers, terminals=terminals, duplicate_terminals=terminals - 1,
        duplicate_writes=writes-1, missing_replay=len(set(committed) - set(received)),
        duplicate_replay=len(received) - len(set(received)),
    )


def run():
    # Import before starting the short lease so cold FastAPI startup is untimed.
    from shop_agent_stack import app  # noqa: F401

    ctx = multiprocessing.get_context("spawn")
    with TemporaryDirectory(prefix="m67-lease-") as temp:
        path = Path(temp) / "probe.sqlite"
        store = LeasedStore(path)
        with store.db() as db:
            ensure(db.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
            # Count actual committed writes, including same-value UPSERT retries.
            db.execute("CREATE TABLE snapshot_writes(kind TEXT NOT NULL)")
            for operation in ("INSERT", "UPDATE"):
                db.execute(f"""
                    CREATE TRIGGER count_{operation} AFTER {operation} ON task_context
                    BEGIN INSERT INTO snapshot_writes VALUES('{operation}'); END
                """)
        sid = store.new_session(1)["id"]
        rid, _ = store.create_run(sid, 1, "synthetic", "查商品", "fixture")
        children, pipes = [], []
        barrier = ctx.Barrier(2)
        try:
            for index in range(2):
                parent, child = ctx.Pipe()
                pipes.append(parent)
                process = ctx.Process(target=_compete, args=(path, rid, index, barrier, child))
                process.start()
                child.close()
                children.append(process)
            return _scenario(store, sid, rid, children, pipes)
        finally:
            for pipe in pipes:
                pipe.close()
            for process in children:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join()
                process.close()
