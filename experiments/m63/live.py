"""Serial development trial in a disposable, private demo only. No provider calls."""

import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns
from unittest.mock import patch
from uuid import uuid4

from shop_agent_stack import tools, runtime
from shop_agent_stack.business import identity
from shop_agent_stack.store import Store
from .study import digest, encode, require, schedule, spec


def _send(kind, value):
    print(encode(dict(kind=kind, value=value)), flush=True)


def _fixture(action):
    _send("fixture", action)
    require(input() == "ok", "fixture acknowledgement")


def _replay(store, rid, member, expected, initial):
    rows = list(initial)
    while True:
        page = store.events_page(
            rid, member, after=rows[-1]["id"] if rows else 0, limit=3
        )
        rows.extend(page["events"])
        if not page["has_more"]:
            break
    return encode(rows) == encode(expected)


async def turn(store, sid, auth, t):
    member = auth["memberId"]
    key = str(uuid4())
    start = monotonic_ns()
    rid, created = store.create_run(sid, member, key, t.text, "local_shop")
    require(created, "new request")
    fired = t.fault == "none"
    first = None
    requests = []
    contact = tools.call
    finish = store.finish_task
    partial = []
    changed = False

    def finish_timed(*args, **kwargs):
        nonlocal first
        result = finish(*args, **kwargs)
        first = (monotonic_ns() - start) / 1e6
        return result

    async def instrument(session, name, args):
        nonlocal fired, changed
        requests.append([name, digest(args)])
        if not fired and t.fault == "timeout":
            fired = True
            async with asyncio.timeout(0):
                await asyncio.sleep(0)
        result = await contact(session, name, args)
        if len(requests) == 1:
            if t.fault == "restart":
                # A new Store instance runs actual startup recovery over the same DB.
                recovered = Store(store.path)
                fired = recovered.run_status(rid, member) == "INTERRUPTED"
            elif t.fault == "cancel":
                store.begin_stop(rid)
                fired = True
            elif t.fault == "disconnect":
                partial.extend(store.events_page(rid, member, limit=2)["events"])
            elif t.fault == "stale":
                require(
                    name == "search_products"
                    and any(p["id"] == 10066 for p in result["products"]),
                    "stale target",
                )
                _fixture("stale")
                changed = fired = True
        return result

    try:
        if t.fault == "stock":
            _fixture("stock")
            changed = fired = True
        with (
            patch.object(tools, "call", instrument),
            patch.object(store, "finish_task", finish_timed),
        ):
            try:
                await runtime.execute(
                    store, store.run(rid, member), member, auth["executionToken"]
                )
            except asyncio.CancelledError:
                if not fired or t.fault not in ("restart", "cancel"):
                    raise
        elapsed = (monotonic_ns() - start) / 1e6
        current = store.run(rid, member)
        if t.fault == "replay":
            replay, new = store.create_run(sid, member, key, t.text, "local_shop")
            fired = not new and replay == rid and store.run(rid, member) == current
        if t.fault == "disconnect":
            fired = bool(partial) and _replay(
                store, rid, member, current["events"], partial
            )
        # No authorization data, customer identifiers, or transport payloads.
        public = {k: current[k] for k in ("input", "events", "status")}
        require(
            all(
                e["kind"]
                in (
                    "state",
                    "tool",
                    "assistant",
                    "constraint_check",
                    "budget_check",
                    "task_progress",
                    "product_sources",
                    "error",
                )
                for e in public["events"]
            ),
            "unexpected event",
        )
        return dict(
            run=public,
            plan=store.plan_context(sid, member),
            fault=t.fault,
            injected=fired,
            elapsed_ms=elapsed,
            first_ms=first,
            requests=requests,
        )
    finally:
        if changed:
            _fixture("restore")


async def main():
    require(
        os.getenv("SHOP_AGENT_STACK_M63_FIXTURE") == "isolated"
        and os.getenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER") == "true"
        and os.getenv("SHOP_AGENT_STACK_PRODUCT_SELECTOR") == "deterministic",
        "isolated demo required",
    )
    sys.path.insert(0, "/app/tests")
    from test_mcp_integration import customer

    lock = spec()
    _send("protocol", lock)
    require(input() == "ok", "lock mismatch")
    bearer = await customer()
    with TemporaryDirectory() as temp:
        for i, (case, arm) in enumerate(schedule()):
            auth = await identity(bearer)
            db = str(Path(temp) / f"task-{i}.db")
            store = Store(db)
            sid = store.new_session(auth["memberId"])["id"]
            rows = []
            with patch.dict(os.environ, SHOP_AGENT_STACK_TASK_STRATEGY=arm):
                for t in case.turns:
                    rows.append(await turn(store, sid, auth, t))
                    if t.fault == "restart":
                        store = Store(db)
            _send(
                "case", dict(case=case.id, arm=arm, manifest=digest(lock), turns=rows)
            )


if __name__ == "__main__":
    asyncio.run(main())
