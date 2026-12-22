"""Exercise the Agent SSE route over two private HTTP connections after takeover."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from shop_agent_stack import app
from shop_agent_stack.run_lease import LeasedStore, LostLease
from .driver import BASE, identity, serve
from .protocol import dump


def _frame(lines):
    if (
        len(lines) != 2
        or not lines[0].startswith("id: ")
        or not lines[1].startswith("data: ")
    ):
        raise ValueError("malformed SSE frame")
    event = json.loads(lines[1][6:])
    if type(event.get("id")) is not int or lines[0] != f"id: {event['id']}":
        raise ValueError("SSE offset differs from payload")
    return event


async def _read(sock, rid, *, after=0, stop_at=None):
    # Never reuse a pool across disconnect and resume.
    events = []
    async with httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=str(sock)), trust_env=False, timeout=10
    ) as client:
        async with client.stream(
            "GET",
            f"{BASE}/runs/{rid}/events",
            headers={"authorization": "1"},
            params={"after": after},
        ) as response:
            response.raise_for_status()
            if response.headers["content-type"].split(";")[0] != "text/event-stream":
                raise ValueError("expected SSE")
            lines = []
            async for line in response.aiter_lines():
                if line.startswith(":"):
                    continue
                if line:
                    lines.append(line)
                elif lines:
                    event = _frame(lines)
                    lines.clear()
                    events.append(event)
                    if event["id"] == stop_at:
                        # Only complete frames advance the consumer cursor.
                        break
            if lines:
                raise ValueError("truncated SSE frame")
    return events


async def _exercise(root):
    now = 10_000

    class TimedStore(LeasedStore):
        @staticmethod
        def _now_ms():
            return now

    path, sock = root / "journal.db", root / "http"
    old = TimedStore(path)
    reader = TimedStore(path)
    sid = old.new_session(1)["id"]
    rid, _ = old.create_run(sid, 1, "read", "只读查询", "fixture")
    token = old.claim(rid, 1, "first", ttl_ms=100)
    ack = old.publish_once(token, 1, "status", {"step": 1})
    # Interleave unrelated offsets. The next ID this reader needs is not ack+1.
    other = old.new_session(2)["id"]
    noise, _ = old.create_run(other, 2, "other", "其他会话", "fixture")
    old.fail(old.claim(noise, 2, "other"))
    unseen = old.publish_once(token, 2, "status", {"step": 2})

    # Mount only the actual production GET route. The normal lifespan would
    # open the single-worker database instead of this temporary leased store.
    web = FastAPI(openapi_url=None)
    web.router.routes.append(
        next(r for r in app.app.routes if getattr(r, "endpoint", None) is app.events)
    )
    disconnected = asyncio.Event()
    closed = asyncio.Event()

    async def observe(scope, receive, send):
        if scope["type"] != "http" or closed.is_set():
            return await web(scope, receive, send)

        async def watched_receive():
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected.set()
            return message

        try:
            await web(scope, watched_receive, send)
        finally:
            closed.set()

    pages = []
    original = reader.events_page

    def page(*args, **kwargs):
        result = original(*args, **kwargs)
        if result["events"]:
            pages.append(len(result["events"]))
        return result

    with (
        patch.object(app, "store", reader, create=True),
        patch.object(app, "identity", identity),
    ):
        async with serve(observe, sock):
            head = await _read(sock, rid, stop_at=ack)
            async with asyncio.timeout(5):
                await disconnected.wait()
                await closed.wait()
            if head[-1]["id"] != ack or reader.run_status(rid, 1) != "RUNNING":
                raise ValueError("first reader did not disconnect during execution")

            new = TimedStore(path)
            if new.claim(rid, 1, "second") is not None:
                raise ValueError("live worker displaced")
            now += 100
            current = new.claim(rid, 1, "second")
            if current is None or current.version != token.version + 1:
                raise ValueError("missing takeover")
            try:
                old.complete(token, "stale", {})
            except LostLease:
                pass
            else:
                raise ValueError("stale completion accepted")
            if new.publish_once(current, 2, "status", {"step": 2}) != unseen:
                raise ValueError("retry duplicated the unseen event")
            for seq in range(3, 205):
                new.publish_once(current, seq, "status", {"step": seq})
            new.complete(current, "只读查询已完成", {"step": 204})
            with patch.object(reader, "events_page", page):
                tail = await _read(sock, rid, after=head[-1]["id"])

    wire = head + tail
    committed = reader.run(rid, 1)["events"]
    foreign = {e["id"] for e in reader.run(noise, 2)["events"]}
    ids = [e["id"] for e in wire]
    statuses = [e["data"]["status"] for e in wire if e["kind"] == "state"]
    steps = [e["data"]["step"] for e in wire if e["kind"] == "status"]
    if (
        dump(wire) != dump(committed)
        or not tail
        or tail[0]["id"] != unseen
        or ids != sorted(set(ids))
        or foreign.intersection(ids)
        or steps != list(range(1, 205))
        or pages != [100, 100, 5]
        or statuses != ["QUEUED", "RUNNING", "COMPLETED"]
        or sum(e["kind"] == "assistant" for e in wire) != 1
    ):
        raise ValueError("resume did not reproduce the committed stream")
    return dict(
        schema="m67-reconnect-v1",
        transport="uvicorn_http_uds",
        clock="controlled",
        versions=[token.version, current.version],
        disconnect_observed=disconnected.is_set(),
        ack=ack,
        first_resumed=tail[0]["id"],
        head=len(head),
        tail=len(tail),
        pages=pages,
        committed=len(committed),
        foreign_excluded=len(foreign),
        duplicate_replay=len(ids) - len(set(ids)),
        missing_replay=len({e["id"] for e in committed} - set(ids)),
        wire_sha256=sha256(dump(wire).encode()).hexdigest(),
        committed_sha256=sha256(dump(committed).encode()).hexdigest(),
    )


async def run():
    if app.tasks:
        raise RuntimeError("requires a dedicated offline process")
    with TemporaryDirectory(prefix="m67-sse-") as directory:
        async with asyncio.timeout(30):
            return await _exercise(Path(directory))


if __name__ == "__main__":
    print(dump(asyncio.run(run())), end="")
