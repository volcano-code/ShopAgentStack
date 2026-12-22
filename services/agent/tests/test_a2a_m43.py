"""Host acceptance tests. The peer is deliberately untrusted, including after cancellation."""
import asyncio
import hmac
import json
import secrets
import time
from uuid import uuid4

import httpx
import pytest

from shop_agent_stack import runtime, tools
from shop_agent_stack.policy_delegation import PolicyPlanner
from shop_agent_stack.supervisor import Supervisor
from test_runtime import setup_runtime
from test_supervisor_m42 import PROMPT, RULE, TITLE, commerce

BASE = "http://127.0.0.1:18743"
TOPIC = "after_sale_application"
TEMPLATES = ("application_title", "application_clause")


class Peer:
    def __init__(self, fault=None):
        self.fault = fault
        self.key = secrets.token_bytes(32)
        self.task_id, self.context = str(uuid4()), str(uuid4())
        self.started = asyncio.Event()
        self.methods = []
        self.requests = []

    async def handle(self, req):
        assert req.headers["A2A-Version"] == "1.0"
        self.requests.append(req)
        if req.method == "GET":
            assert str(req.url) == BASE + "/.well-known/agent-card.json"
            assert "authorization" not in req.headers
            if self.fault == "redirect":
                return httpx.Response(307, headers={"Location": "http://untrusted.invalid/"})
            return httpx.Response(200, json={
                "name": "foreign" if self.fault == "identity" else "ShopAgentStack Policy Planner",
                "securitySchemes": {"planner": {"httpAuthSecurityScheme": {"scheme": "Bearer"}}},
                "securityRequirements": [] if self.fault == "scheme" else [{"schemes": {"planner": {}}}],
                "version": "1.0.0", "skills": [{"id": "plan-application"}],
                "supportedInterfaces": [{"url": BASE + "/a2a", "protocolBinding": "JSONRPC",
                                         "protocolVersion": "1.0"}]})
        assert str(req.url) == BASE + "/a2a" and req.method == "POST"
        assert req.headers["authorization"] == "Bearer " + hmac.new(self.key, b"access-v1", "sha256").hexdigest()
        payload = json.loads(req.content)
        method = payload["method"]
        self.methods.append(method)
        task = {"id": self.task_id, "contextId": self.context, "status": {"state": "TASK_STATE_WORKING"}}
        if method == "SendMessage":
            message = payload["params"]["message"]
            self.mid = message["messageId"]
            self.topic = message["parts"][0]["data"]["topic"]
            assert message == {"messageId": self.mid, "role": "ROLE_USER", "parts": [
                {"mediaType": "application/json", "data": {"topic": self.topic}}]}
            assert self.topic in (TOPIC, "after_sale_eligibility")
            assert payload["params"]["configuration"]["returnImmediately"] is True
            result = {"task": task}
        else:
            assert payload["params"] == {"id": self.task_id}
            result = task
            if method == "CancelTask":
                task["status"]["state"] = "TASK_STATE_CANCELED"
            elif method == "GetTask":
                self.started.set()
                if self.fault == "disconnect":
                    raise httpx.ReadError("synthetic account data must stay private")
                if self.fault in ("slow", "late"):
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        if self.fault == "slow":
                            raise
                        await asyncio.sleep(.005)  # return success despite timeout
                if self.fault == "wrong_task":
                    task["id"] = str(uuid4())
                if self.fault == "wrong_context":
                    task["contextId"] = str(uuid4())
                templates = list(TEMPLATES if self.topic == TOPIC else reversed(TEMPLATES))
                if self.fault == "injection":
                    templates[0] = "unchecked raw query"
                mid = str(uuid4()) if self.fault == "replay" else self.mid
                expires = int(time.time()) + {"expired": -1, "future": 600}.get(self.fault, 30)
                msg = [task["id"], task["contextId"], mid, self.topic, templates, expires]
                signature = hmac.new(self.key, json.dumps(msg, separators=(",", ":")).encode(), "sha256").hexdigest()
                data = {"topic": self.topic, "templates": templates, "expires_at": expires,
                        "message_id": mid, "signature": "0"*64 if self.fault == "forged" else signature}
                task["status"]["state"] = "TASK_STATE_COMPLETED"
                task["artifacts"] = [{"artifactId": str(uuid4()), "parts": [
                    {"data": data, "mediaType": "application/json"}]}]
                if self.fault == "duplicate":
                    task["artifacts"] *= 2
            else:
                pytest.fail("unexpected RPC")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": (
            "wrong" if self.fault == "rpc" else payload["id"]), "result": result})

    def planner(self):
        return PolicyPlanner(BASE, self.key, transport=httpx.MockTransport(self.handle),
                             timeout=.12 if self.fault in ("slow", "late") else 1.5)


async def scenario(peer, prompt=PROMPT, *, deadline=None, service=commerce):
    events, queries = [], []

    async def call(name, args):
        if name == "search_policies":
            queries.append(args["query"])
        return await service(name, args)

    def emit(kind, data):
        if kind == "delegation":
            assert set(data) <= {"protocol", "state", "reason", "elapsed_ms"}
            assert data["protocol"] == "a2a/1.0"
            events.append(data)

    engine = Supervisor(prompt, call, emit, planner=peer.planner(), deadline=deadline, live_readback=True)
    result = await engine.run()
    return events, queries, result


@pytest.mark.asyncio
@pytest.mark.parametrize(("fault", "reason"), [
    (None, None), ("identity", "identity"), ("scheme", "identity"), ("forged", "identity"), ("rpc", "invalid"),
    ("wrong_task", "invalid"), ("wrong_context", "invalid"), ("replay", "invalid"),
    ("duplicate", "invalid"), ("injection", "invalid"), ("expired", "expired"),
    ("future", "expired"), ("slow", "timeout"), ("late", "timeout"), ("disconnect", "transport"),
    ("redirect", "identity"),
])
async def test_one_resolution_and_only_host_queries(fault, reason):
    peer = Peer(fault)
    events, queries, result = await asyncio.wait_for(scenario(peer), 2)
    assert result["terminal"] == "COMPLETED" and result["policy_citations"] == ["P5V2C1"]
    assert queries == [TITLE] and result["policy_searches"] == 1
    assert result["tool_counts"]["get_policy_source"] == 2 and result["model_requests"] == 0
    resolutions = [e for e in events if e["state"] in {"accepted", "fallback", "unavailable"}]
    assert [e["state"] for e in resolutions] == ["fallback" if reason else "accepted"]
    assert resolutions[0].get("reason") == reason
    if fault in ("identity", "redirect", "scheme"):
        assert not peer.methods and len(peer.requests) == 1
    if fault in ("slow", "late"):
        assert peer.methods.count("CancelTask") == 1
    assert not any("synthetic" in str(e) or peer.mid in str(e) for e in events if hasattr(peer, "mid"))


@pytest.mark.asyncio
async def test_signed_plan_changes_query_order_but_cannot_create_policy_evidence():
    peer = Peer()
    async def missing(name, args):
        if name == "search_policies":
            return {"evidence": []}
        return await commerce(name, args)
    events, queries, result = await scenario(peer, "查我的订单和售后申请资格", service=missing)
    assert peer.topic == "after_sale_eligibility" and events[-1]["state"] == "accepted"
    assert queries == [RULE, TITLE] and not result["policy_citations"]
    assert "没有核对到有效" in result["answer"]


@pytest.mark.asyncio
async def test_insufficient_parent_budget_never_starts_a_lookup():
    peer = Peer()
    events, queries, result = await scenario(peer, deadline=asyncio.get_running_loop().time() + .1)
    assert not peer.requests and not queries and not result["policy_citations"]
    assert events[-1]["state"] == "unavailable" and events[-1]["reason"] == "budget"


@pytest.mark.asyncio
async def test_cancel_known_task_has_no_local_fallback_or_final_publication(tmp_path, monkeypatch):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    rid, _ = store.create_run(sid, 1, "cancel", PROMPT, "fixture", supervisor=True)
    peer = Peer("slow")
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    monkeypatch.setattr(PolicyPlanner, "configured", staticmethod(peer.planner))
    async def read(session, name, args):
        assert name != "search_policies"
        return await commerce(name, args)
    monkeypatch.setattr(tools, "call", read)
    work = asyncio.create_task(runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant", supervisor=True))
    await asyncio.wait_for(peer.started.wait(), 1)
    store.begin_stop(rid)
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    if store.run_status(rid, 1) == "STOPPING":
        store.state(rid, "STOPPED")
    assert peer.methods.count("CancelTask") == 1
    events = store.events(rid)
    assert [e["data"]["status"] for e in events if e["kind"] == "state"] == ["QUEUED", "RUNNING", "STOPPED"]
    assert not any(e["kind"] in {"assistant", "preview", "citations", "product_sources"} for e in events)
    assert not any(e["data"].get("state") == "fallback" for e in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "late"])
async def test_parent_replays_one_answer_no_business_data_in_rpc(fault, tmp_path, monkeypatch):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    peer = Peer(fault)
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    monkeypatch.setattr(PolicyPlanner, "configured", staticmethod(peer.planner))
    async def read(session, name, args):
        return await commerce(name, args)
    monkeypatch.setattr(tools, "call", read)
    rid, _ = store.create_run(sid, 1, "single", PROMPT, "fixture", supervisor=True)
    await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant", supervisor=True)
    assert store.create_run(sid, 1, "single", PROMPT, "fixture", supervisor=True) == (rid, False)
    await asyncio.sleep(.02)
    events = store.events(rid)
    assert [e["data"]["status"] for e in events if e["kind"] == "state"] == ["QUEUED", "RUNNING", "COMPLETED"]
    for kind in ("assistant", "product_sources", "citations"):
        assert len([e for e in events if e["kind"] == kind]) == 1
    receipt = [e["data"]["state"] for e in events if e["kind"] == "delegation"]
    assert receipt == ["requested", "working", "fallback" if fault else "accepted"]
    assert peer.methods.count("SendMessage") == 1
    for req in peer.requests:
        assert b"synthetic-grant" not in req.content and "synthetic-grant" not in str(req.headers)
        assert "cookie" not in req.headers and PROMPT not in req.content.decode()


@pytest.mark.asyncio
async def test_config_disabled_or_untrusted_target_never_gets_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("SHOP_PLANNER_URL", raising=False)
    assert PolicyPlanner.configured() is None
    key = tmp_path / "key"
    key.write_text(secrets.token_hex(32))
    monkeypatch.setenv("SHOP_PLANNER_KEY_FILE", str(key))
    monkeypatch.setenv("SHOP_PLANNER_URL", "http://untrusted.invalid")
    events = []
    result = await PolicyPlanner.configured().choose(TOPIC, asyncio.get_running_loop().time() + 2,
                                                      lambda *args: events.append(args))
    assert result == TEMPLATES and events[-1] == ("fallback", "configuration")


@pytest.mark.asyncio
async def test_delegation_skips_simple_product_lookups():
    peer = Peer()
    events, queries, result = await scenario(peer, "推荐一款水杯")
    assert not peer.requests and not events and not queries
    assert result["recommend"] == ["G2"] and result["roles"] == []


@pytest.mark.asyncio
async def test_refuses_fallback_when_parent_budget_expires_during_transport():
    peer = Peer("late")
    async def stalled(req):
        if req.method == "POST" and json.loads(req.content)["method"] == "GetTask":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(.15)
                raise httpx.ReadError("late failure")
        return await peer.handle(req)
    planner = PolicyPlanner(BASE, peer.key, transport=httpx.MockTransport(stalled))
    events = []
    result = await planner.choose(TOPIC, asyncio.get_running_loop().time() + .7,
                                  lambda *args: events.append(args))
    assert not result and events[-1] == ("unavailable", "budget")


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["task", "status", "artifact", "working", "partial"])
async def test_reject_surplus_result_fields_and_partial_responses(where):
    peer = Peer()

    async def altered(req):
        reply = await peer.handle(req)
        if req.method != "POST":
            return reply
        body = reply.json()
        if json.loads(req.content)["method"] == "SendMessage" and where == "working":
            body["result"]["task"]["artifacts"] = []
        if json.loads(req.content)["method"] == "GetTask" and where != "working":
            task = body["result"]
            if where == "partial":
                return httpx.Response(206, json=body)
            target = {"task": task, "status": task["status"], "artifact": task["artifacts"][0]}[where]
            target["extra"] = "foreign instruction"
        return httpx.Response(200, json=body)

    planner = PolicyPlanner(BASE, peer.key, transport=httpx.MockTransport(altered))
    events = []
    result = await planner.choose("after_sale_eligibility", asyncio.get_running_loop().time() + 2,
                                  lambda *args: events.append(args))
    assert result == TEMPLATES and events[-1] == ("fallback", "invalid")
    assert ("accepted", None) not in events
    if where == "working":
        assert "GetTask" not in peer.methods


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["card", "poll_error", "poll_late", "poll_invalid", "cancel_error"])
async def test_cancellation_suppressed_by_transport_cannot_continue_or_fall_back(stage):
    peer = Peer()
    pending = asyncio.Event()

    async def stalled(req):
        method = "card" if req.method == "GET" else json.loads(req.content)["method"]
        if stage == "cancel_error" and method == "GetTask":
            raise httpx.ReadError("disconnected")
        if method == {"card": "card", "cancel_error": "CancelTask"}.get(stage, "GetTask"):
            pending.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if stage.endswith("error"):
                    raise httpx.ReadError("disconnected") from None
                if stage == "poll_invalid":
                    return httpx.Response(200, json={})
                # A misbehaving peer still returns a valid response.
        return await peer.handle(req)

    planner = PolicyPlanner(BASE, peer.key, transport=httpx.MockTransport(stalled))
    events = []
    work = asyncio.create_task(planner.choose(TOPIC, asyncio.get_running_loop().time() + 2,
                                              lambda *args: events.append(args)))
    await asyncio.wait_for(pending.wait(), 1)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert events == [("requested", None)] + ([] if stage == "card" else [("working", None)])
    assert peer.methods.count("SendMessage") == int(stage != "card")
    assert peer.methods.count("CancelTask") == int(stage.startswith("poll_"))


@pytest.mark.asyncio
async def test_pending_stop_precedes_local_budget_resolution():
    peer = Peer()
    waiting = asyncio.Event()
    events = []

    async def interrupted():
        waiting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return await peer.planner().choose(TOPIC, asyncio.get_running_loop().time(),
                                               lambda *args: events.append(args))

    work = asyncio.create_task(interrupted())
    await asyncio.wait_for(waiting.wait(), 1)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert not events and not peer.requests


@pytest.mark.asyncio
async def test_expiry_at_transport_close_prevents_acceptance(monkeypatch):
    peer = Peer()
    now = time.time()

    class Closing(httpx.MockTransport):
        async def aclose(self):
            await super().aclose()
            monkeypatch.setattr(time, "time", lambda: now + 31)

    planner = PolicyPlanner(BASE, peer.key, transport=Closing(peer.handle))
    events = []
    result = await planner.choose("after_sale_eligibility", asyncio.get_running_loop().time() + 2,
                                  lambda *args: events.append(args))
    assert result == TEMPLATES
    assert events == [("requested", None), ("working", None), ("fallback", "expired")]


@pytest.mark.asyncio
async def test_discovery_cannot_inject_cookie_into_credentialed_rpc():
    peer = Peer()

    async def cookie(req):
        reply = await peer.handle(req)
        if req.method == "GET":
            reply.headers["set-cookie"] = "untrusted=opaque; Path=/"
        return reply

    planner = PolicyPlanner(BASE, peer.key, transport=httpx.MockTransport(cookie))
    events = []
    await planner.choose(TOPIC, asyncio.get_running_loop().time() + 2, lambda *args: events.append(args))
    assert not peer.methods and events == [("requested", None), ("fallback", "identity")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("fault", "reason"), [("disconnect", "transport"), ("stalled", "timeout")])
async def test_cleanup_failure_has_one_bounded_resolution(fault, reason):
    peer = Peer()

    class Closing(httpx.MockTransport):
        async def aclose(self):
            if fault == "stalled":
                await asyncio.Event().wait()
            raise httpx.CloseError("synthetic transport failure")

    planner = PolicyPlanner(BASE, peer.key, transport=Closing(peer.handle), timeout=.15)
    events = []
    async with asyncio.timeout(1):
        result = await planner.choose("after_sale_eligibility", asyncio.get_running_loop().time() + 2,
                                      lambda *args: events.append(args))
    assert result == TEMPLATES
    assert events == [("requested", None), ("working", None), ("fallback", reason)]
