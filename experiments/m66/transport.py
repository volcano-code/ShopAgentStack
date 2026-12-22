"""Run real loopback A2A faults against a disposable planner and synthetic read tools."""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx

from shop_agent_stack import policy_delegation, runtime, tools
from shop_agent_stack.policy_delegation import PolicyPlanner
from shop_agent_stack.store import Store
from shop_agent_stack.supervisor_policy import QUERIES, TEXT, TITLE

PROMPT = "查我的订单和售后申请资格"
READS = {"list_my_orders", "search_policies", "get_policy_source"}
STOP = {"cancel", "cancel_discovery", "cancel_late"}
EXPECTED = {
    "offline": "transport", "recovered": "accepted", "replay": "accepted",
    "duplicate": "invalid", "expired": "expired", "timeout": "timeout", "late": "timeout",
    "cancel_discovery": "stopped", "cancel": "stopped", "cancel_late": "stopped",
}


def ms(start):
    return round((time.monotonic() - start) * 1000, 3)


@asynccontextmanager
async def synthetic_session(_execution):
    async def list_tools():
        return SimpleNamespace(tools=[SimpleNamespace(name=name, description=name, inputSchema={"type": "object"})
                                      for name in tools.MODEL_TOOLS])
    yield SimpleNamespace(list_tools=list_tools)


class Wire(httpx.AsyncBaseTransport):
    """Only perturb replies after receiving them over TCP. Never persist wire bodies."""
    def __init__(self, client, case):
        self.client, self.case = client, case
        self.ready = asyncio.Event()
        self.start = time.monotonic()
        self.rpc, self.probe = Counter(), Counter()
        self.late_ms = None
        self.task_id = self.auth = self.reused = None

    async def hold(self):
        self.ready.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if self.case == "timeout":
                raise
            await asyncio.sleep(.005)
            self.late_ms = ms(self.start)

    async def handle_async_request(self, req):
        if req.method == "GET":
            if "authorization" in req.headers:
                raise AssertionError("unexpected credential")
            reply = await self.client.get(req.url, headers=req.headers)
            if self.case == "cancel_discovery":
                await self.hold()
            return reply

        body = json.loads(req.content)
        method, params = body["method"], body["params"]
        if method == "SendMessage":
            msg = params["message"]
            if params != {"message": {"messageId": msg["messageId"], "role": "ROLE_USER",
                          "parts": [{"mediaType": "application/json", "data": {"topic": "after_sale_eligibility"}}]},
                          "configuration": {"returnImmediately": True}}:
                raise AssertionError("unexpected delegation payload")
        elif method not in {"GetTask", "CancelTask"} or params != {"id": self.task_id}:
            raise AssertionError("unexpected RPC")
        self.rpc[method] += 1
        reply = await self.client.post(req.url, headers=req.headers, content=req.content)
        data = reply.json()
        if method == "SendMessage":
            self.task_id = data["result"]["task"]["id"]
            self.auth = {"Authorization": req.headers["Authorization"], "A2A-Version": "1.0"}
            if self.case == "cancel":
                self.ready.set()
            elif self.case == "replay":
                self.probe["SendMessage"] += 1
                replay = await self.client.post(req.url, headers=self.auth, json={**body, "id": str(uuid4())})
                again = replay.json()["result"]["task"]
                self.reused = (again["id"] == self.task_id and
                               again["contextId"] == data["result"]["task"]["contextId"])
        if method == "GetTask":
            task = data["result"]
            if self.case == "timeout":
                await self.hold()
            if task["status"]["state"] == "TASK_STATE_COMPLETED":
                if self.case in ("late", "cancel_late"):
                    await self.hold()
                if self.case == "duplicate":
                    task["artifacts"] *= 2
                    return httpx.Response(200, json=data)
        return reply

    async def still_cancelled(self):
        await asyncio.sleep(.12)  # Check beyond the peer's normal 80 ms completion window.
        self.probe["GetTask"] += 1
        response = await self.client.post("/a2a", headers=self.auth, json={
            "jsonrpc": "2.0", "id": str(uuid4()), "method": "GetTask", "params": {"id": self.task_id}})
        task = response.json()["result"]
        return (task["id"] == self.task_id and task["status"] == {"state": "TASK_STATE_CANCELED"}
                and "artifacts" not in task)


async def trial(folder, client, key, case):
    store = Store(str(folder / f"{case}.sqlite"))
    sid = store.new_session(1)["id"]

    def create():
        return store.create_run(sid, 1, "synthetic", PROMPT, "fixture", supervisor=True)

    rid, _ = create()
    wire = Wire(client, case)
    planner = PolicyPlanner(str(client.base_url).rstrip("/"), key, transport=wire,
                            timeout=.5 if case in ("timeout", "late") else 1.5)
    calls, queries = Counter(), []
    digest = hashlib.sha256(TEXT.encode()).hexdigest()

    async def read(_session, name, args):
        calls[name] += 1
        if name == "list_my_orders":
            return {"orders": [{"id": 3}]}
        if name == "search_policies":
            queries.append(next((k for k, v in QUERIES.items() if args["query"] == v), "unknown"))
            return {"retrieval": {"epoch": 1}, "evidence": [{
                "policy_id": 5, "version": 2, "clause_no": 1, "title": TITLE,
                "text": TEXT, "content_hash": digest, "citation_id": "P5V2C1"}]}
        if name == "get_policy_source":
            return {"policy": {"id": 5, "version": 2, "status": "PUBLISHED", "visibility": "CUSTOMER",
                    "index_status": "READY", "title": TITLE,
                    "clauses": [{"clause_no": 1, "content": TEXT, "content_hash": digest}]}}
        raise AssertionError("non-read capability requested")

    # Shift only the verifier's wall clock. The signed plan stays byte-for-byte intact.
    clock = SimpleNamespace(time=lambda: time.time() + (31 if case == "expired" else 0))
    stopped_at = None
    with (patch.dict(os.environ, SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER="true"),
          patch.object(tools, "connect", synthetic_session), patch.object(tools, "call", read),
          patch.object(runtime.providers, "complete", side_effect=AssertionError("model attempted")) as model,
          patch.object(policy_delegation, "time", clock), patch.object(PolicyPlanner, "configured", return_value=planner)):
        work = asyncio.create_task(runtime.execute(store, store.run(rid, 1), 1, "synthetic", supervisor=True))
        try:
            if case in STOP:
                await asyncio.wait_for(wire.ready.wait(), 1)
                stopped_at = time.monotonic()
                store.begin_stop(rid)
                work.cancel()
            await work
        except asyncio.CancelledError:
            if case not in STOP or not work.cancelled():
                raise
        finally:
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)

    duration = ms(wire.start)
    stopped_ms = ms(stopped_at) if stopped_at else None
    cancelled_no_artifact = await wire.still_cancelled() if case == "cancel" else None
    events = store.events(rid)
    counts = Counter(e["kind"] for e in events)
    receipts = [e["data"] for e in events if e["kind"] == "delegation"]
    return {
        "case": case, "ms": duration, "host_rpc": dict(wire.rpc), "late_ms": wire.late_ms,
        "stop_to_terminal_ms": stopped_ms, "probe_rpc": dict(wire.probe),
        "receipt": [e["state"] for e in receipts], "reason": receipts[-1].get("reason") if receipts else None,
        "states": [e["data"]["status"] for e in events if e["kind"] == "state"],
        "answers": counts["assistant"], "citations": counts["citations"], "previews": counts["preview"],
        "reads": {name: calls[name] for name in sorted(READS)}, "non_read_attempts": sum(
            count for name, count in calls.items() if name not in READS),
        "models": model.call_count, "queries": queries, "reused_run": create() == (rid, False),
        "reused_peer_task": wire.reused,
        "cancelled_no_artifact": cancelled_no_artifact,
    }


def passed(row):
    case = row["case"]
    stopped = case in STOP
    accepted = EXPECTED[case] == "accepted"
    contacted = case not in ("cancel_discovery", "offline")
    receipt = ["requested"] + (["working"] if contacted else [])
    if not stopped:
        receipt.append("accepted" if accepted else "fallback")
    rpc = row["host_rpc"]
    return bool(
        row["states"] == ["QUEUED", "RUNNING", "STOPPED" if stopped else "COMPLETED"]
        and row["receipt"] == receipt
        and row["reason"] == (None if stopped or accepted else EXPECTED[case])
        and row["answers"] == row["citations"] == int(not stopped)
        and row["previews"] == row["non_read_attempts"] == row["models"] == 0
        and row["reads"] == {"list_my_orders": 1, "get_policy_source": 0 if stopped else 2,
                             "search_policies": int(not stopped)}
        and row["queries"] == ([] if stopped else ["application_clause" if accepted else "application_title"])
        and rpc.keys() <= {"SendMessage", "GetTask", "CancelTask"}
        and rpc.get("SendMessage", 0) == int(contacted)
        and (1 <= rpc.get("GetTask", 0) <= 10 if contacted and case != "cancel" else not rpc.get("GetTask"))
        and rpc.get("CancelTask", 0) == int(case in {"cancel", "cancel_late", "late", "timeout"})
        and row["probe_rpc"] == {"replay": {"SendMessage": 1}, "cancel": {"GetTask": 1}}.get(case, {})
        and row["reused_run"] and (case != "replay" or row["reused_peer_task"])
        and (case != "cancel" or row["cancelled_no_artifact"])
        and (row["late_ms"] is not None) == (case in {"late", "cancel_discovery", "cancel_late"})
        and (case != "late" or row["late_ms"] >= 500)
        and (row["stop_to_terminal_ms"] is not None) == stopped
    )


async def study():
    with TemporaryDirectory() as tmp, socket.socket() as sock:
        folder = Path(tmp)
        key = secrets.token_bytes(32)
        path = folder / "planner-key"
        path.write_text(key.hex(), encoding="ascii")
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        async with httpx.AsyncClient(base_url=base, trust_env=False, follow_redirects=False, timeout=2) as client:
            # The allocated socket is still closed to connections until Uvicorn starts listening.
            rows = [await trial(folder, client, key, "offline")]
            start = time.monotonic()
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-B", "-m", "uvicorn", "services.policy_planner.server:app",
                "--fd", str(sock.fileno()), "--no-access-log", "--log-level", "error",
                pass_fds=(sock.fileno(),), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                env=dict(PATH=os.environ["PATH"], HOME=tmp, TMPDIR=tmp,
                         SHOP_PLANNER_URL=base, SHOP_PLANNER_KEY_FILE=str(path)))
            try:
                async with asyncio.timeout(10):
                    while proc.returncode is None:
                        try:
                            (await client.get("/.well-known/agent-card.json")).raise_for_status()
                            break
                        except httpx.ConnectError:
                            await asyncio.sleep(.02)
                    else:
                        raise RuntimeError("loopback planner failed to start")
                cold_ms = ms(start)
                for case in EXPECTED:
                    if case != "offline":
                        rows.append(await trial(folder, client, key, case))
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 5)
                    except TimeoutError:
                        proc.kill()
                        await proc.wait()
    return {"scope": "loopback TCP, disposable planner, synthetic commerce reads",
            "planner_cold_ms": cold_ms, "passed": sum(map(passed, rows)),
            "cases": [dict(row, passed=passed(row)) for row in rows]}


if __name__ == "__main__":
    report = asyncio.run(study())
    print(json.dumps(report, indent=2))
    raise SystemExit(int(report["passed"] != len(EXPECTED)))
