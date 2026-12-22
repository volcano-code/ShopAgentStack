"""Local contract tests. The SDK cross-process check lives outside the service."""
import asyncio
import hashlib
import hmac
import json
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio

from services.policy_planner import server


BASE = "http://127.0.0.1:18743"
SUBJECT = "after_sale_application"
ALTERNATIVE = "after_sale_eligibility"
KEY = hashlib.sha256(b"test-only-synthetic-planner").digest()
TOKEN = hmac.new(KEY, b"access-v1", "sha256").hexdigest()
HEADERS = {"Authorization": "Bearer " + TOKEN, "A2A-Version": "1.0"}


@pytest_asyncio.fixture
async def client(monkeypatch, tmp_path):
    key = tmp_path / "test-key"
    key.write_text(KEY.hex() + "\n")
    monkeypatch.setenv("SHOP_PLANNER_URL", BASE)
    monkeypatch.setenv("SHOP_PLANNER_KEY_FILE", str(key))
    app = server.app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            yield http


def message(topic=SUBJECT, immediate=True):
    return {"message": {"messageId": str(uuid4()), "role": "ROLE_USER",
                        "parts": [{"data": {"topic": topic}, "mediaType": "application/json"}]},
            "configuration": {"returnImmediately": immediate}}


def request(method, params):
    return {"jsonrpc": "2.0", "id": str(uuid4()), "method": method, "params": params}


async def rpc(client, method, params, error=None, headers=HEADERS):
    body = request(method, params)
    response = await client.post("/a2a", json=body, headers=headers)
    assert response.status_code == 200
    assert TOKEN not in response.text and KEY.hex() not in response.text
    data = response.json()
    assert data["id"] == body["id"] and data["jsonrpc"] == "2.0"
    if error:
        assert data["error"]["code"] == error and "result" not in data
        return data["error"]
    assert "error" not in data
    return data["result"]


@pytest.mark.asyncio
async def test_discover_card_and_require_service_bearer(client):
    response = await client.get("/.well-known/agent-card.json")
    card = response.json()
    assert card["name"] == "ShopAgentStack Policy Planner" and card["version"] == "1.0.0"
    assert card["supportedInterfaces"] == [
        {"url": BASE + "/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]
    assert card["skills"][0]["id"] == "plan-application"
    assert card["securitySchemes"]["planner"]["httpAuthSecurityScheme"]["scheme"] == "Bearer"
    assert card["securityRequirements"] == [{"schemes": {"planner": {}}}]
    assert TOKEN not in response.text and KEY.hex() not in response.text
    for credential in ("", "Bearer fake-customer-grant"):
        response = await client.post("/a2a", json=request("SendMessage", message()),
                                     headers={"Authorization": credential})
        assert response.status_code == 401 and "fake-customer-grant" not in response.text
    await rpc(client, "SendMessage", message(), -32009, {**HEADERS, "A2A-Version": "0.3"})


@pytest.mark.asyncio
@pytest.mark.parametrize("topic,expected", [
    (SUBJECT, ["application_title", "application_clause"]),
    (ALTERNATIVE, ["application_clause", "application_title"])])
async def test_blocking_signed_plan_with_idempotent_replay(client, topic, expected):
    params = message(topic)
    params.pop("configuration")
    stamp = int(server.time.time())
    task = (await rpc(client, "SendMessage", params))["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert UUID(task["id"]).version == UUID(task["contextId"]).version == 4
    assert task == await rpc(client, "GetTask", {"id": task["id"]})
    assert task == (await rpc(client, "SendMessage", params))["task"]
    data = task["artifacts"][0]["parts"][0]["data"]
    mid = params["message"]["messageId"]
    assert stamp + 30 <= data["expires_at"] <= int(server.time.time()) + 30
    signed = [task["id"], task["contextId"], mid, topic, expected, data["expires_at"]]
    signature = hmac.new(KEY, json.dumps(signed, separators=(",", ":")).encode(), "sha256")
    assert data == {"topic": topic, "message_id": mid, "templates": expected,
                    "expires_at": data["expires_at"], "signature": signature.hexdigest()}
    params["message"]["parts"][0]["data"]["topic"] = ALTERNATIVE if topic == SUBJECT else SUBJECT
    await rpc(client, "SendMessage", params, -32602)
    await rpc(client, "CancelTask", {"id": task["id"]}, -32002)


@pytest.mark.asyncio
async def test_cancellation_wins_over_pending_work_and_duplicate_send(client):
    params = message()
    params["message"]["contextId"] = str(uuid4())
    results = await asyncio.gather(*(rpc(client, "SendMessage", params) for _ in range(3)))
    task = results[0]["task"]
    assert all(r["task"] == task for r in results)
    assert task["contextId"] == params["message"]["contextId"]
    assert task["status"]["state"] == "TASK_STATE_WORKING"
    ref = {"id": task["id"]}
    cancelled = await rpc(client, "CancelTask", ref)
    assert cancelled["status"]["state"] == "TASK_STATE_CANCELED"
    await asyncio.sleep(0.12)
    assert "artifacts" not in cancelled
    assert (await rpc(client, "SendMessage", params))["task"] == cancelled
    assert await rpc(client, "GetTask", ref) == cancelled
    await rpc(client, "GetTask", {"id": str(uuid4())}, -32001)
    await rpc(client, "CancelTask", {"id": str(uuid4())}, -32001)


@pytest.mark.asyncio
async def test_fixed_capacity_and_ttl_free_slot(client, monkeypatch):
    monkeypatch.setattr(server, "MAX_TASKS", 1)
    task = (await rpc(client, "SendMessage", message(immediate=False)))["task"]
    await rpc(client, "SendMessage", message(), -32004)
    now = server.time.time()
    monkeypatch.setattr(server.time, "time", lambda: now + 31)
    await rpc(client, "GetTask", {"id": task["id"]}, -32001)
    assert (await rpc(client, "SendMessage", message()))["task"]["id"] != task["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    lambda p: p.update(metadata={"private": "untrusted"}),
    lambda p: p["message"].update(messageId="untrusted"),
    lambda p: p["message"].update(role="ROLE_AGENT"),
    lambda p: p["message"]["parts"].append({"text": "untrusted"}),
    lambda p: p["message"]["parts"][0]["data"].update(topic="untrusted"),
    lambda p: p["message"]["parts"][0]["data"].update(topic=["untrusted"]),
    lambda p: p["message"]["parts"][0]["data"].update(order="untrusted"),
    lambda p: p["configuration"].update(returnImmediately=1),
    lambda p: p["configuration"].update(taskPushNotificationConfig={}),
])
async def test_reject_non_topic_or_untrusted_surplus_without_echo(client, mutation):
    params = message()
    mutation(params)
    error = await rpc(client, "SendMessage", params, -32602)
    assert "untrusted" not in json.dumps(error)


@pytest.mark.asyncio
async def test_reject_invalid_json_envelopes_and_bound_body(client):
    await rpc(client, "UpdateOrder", {}, -32601)
    for raw, expected in [(b"{", -32700), (b"[]", -32600),
                          (b'{"method":"GetTask","method":"SendMessage"}', -32700)]:
        response = await client.post("/a2a", headers={**HEADERS, "Content-Type": "application/json"},
                                     content=raw)
        assert response.json()["error"]["code"] == expected
    assert (await client.post("/a2a", headers={**HEADERS, "Content-Type": "application/json"},
                              content=b" " * 8192)).status_code == 413


@pytest.mark.asyncio
async def test_cancel_wakes_blocking_duplicate_even_if_worker_is_not_finished(client):
    params = message()
    task = (await rpc(client, "SendMessage", params))["task"]
    params["configuration"]["returnImmediately"] = False
    waiting = asyncio.create_task(rpc(client, "SendMessage", params))
    await asyncio.sleep(0)
    assert not waiting.done()
    cancelled = await rpc(client, "CancelTask", {"id": task["id"]})
    assert (await asyncio.wait_for(waiting, 1))["task"] == cancelled
    assert cancelled["status"]["state"] == "TASK_STATE_CANCELED" and "artifacts" not in cancelled


@pytest.mark.asyncio
async def test_nonblocking_poll_does_not_return_a_plan_before_completion(client):
    params = message(ALTERNATIVE)
    params["message"]["parts"][0].pop("mediaType")
    params["configuration"]["acceptedOutputModes"] = ["application/json"]
    task = (await rpc(client, "SendMessage", params))["task"]
    assert task["status"]["state"] == "TASK_STATE_WORKING" and "artifacts" not in task
    async with asyncio.timeout(1):
        while task["status"]["state"] == "TASK_STATE_WORKING":
            await asyncio.sleep(0.01)
            task = await rpc(client, "GetTask", {"id": task["id"], "historyLength": 0})
    assert task["status"]["state"] == "TASK_STATE_COMPLETED" and "history" not in task
    assert task["artifacts"][0]["parts"][0]["data"]["topic"] == ALTERNATIVE


@pytest.mark.asyncio
async def test_duplicate_authorization_rejected(client):
    headers = [*HEADERS.items(), ("Authorization", "Bearer other")]
    response = await client.post("/a2a", json=request("SendMessage", message()), headers=headers)
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("url,key", [
    ("http://example.invalid:18743", KEY.hex()), ("http://127.0.0.1:65536", KEY.hex()),
    ("http://policy-planner:8043/unexpected", KEY.hex()), (BASE, "not-a-key"),
    (BASE, "g" * 64),
])
async def test_unsafe_deployment_configuration_fails_at_startup(tmp_path, monkeypatch, url, key):
    path = tmp_path / "test-key"
    path.write_text(key)
    monkeypatch.setenv("SHOP_PLANNER_URL", url)
    monkeypatch.setenv("SHOP_PLANNER_KEY_FILE", str(path))
    with pytest.raises(ValueError) as failure:
        async with server.app.router.lifespan_context(server.app):
            pytest.fail("unsafe configuration accepted")
    assert key not in str(failure.value)


@pytest.mark.asyncio
async def test_compose_agent_card_uses_configured_address_over_incoming_host(tmp_path, monkeypatch):
    path = tmp_path / "test-key"
    path.write_text(KEY.hex())
    monkeypatch.setenv("SHOP_PLANNER_URL", "http://policy-planner:8043")
    monkeypatch.setenv("SHOP_PLANNER_KEY_FILE", str(path))
    app = server.app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            card = (await http.get("/.well-known/agent-card.json", headers={"Host": "wrong.invalid"})).json()
    assert card["supportedInterfaces"][0]["url"] == "http://policy-planner:8043/a2a"


@pytest.mark.asyncio
async def test_expired_task_cannot_be_returned_to_a_blocking_replay(client, monkeypatch):
    params = message()
    task = (await rpc(client, "SendMessage", params))["task"]
    params["configuration"]["returnImmediately"] = False
    planner = server.app.state.planner
    job = planner.tasks[task["id"]]
    # Delay the waiter until the already-completed task is outside its TTL.
    wait = job.done.wait

    async def late():
        await wait()
        monkeypatch.setattr(server.time, "time", lambda: job.expiry)

    monkeypatch.setattr(job.done, "wait", late)
    await rpc(client, "SendMessage", params, -32001)
    await rpc(client, "GetTask", {"id": task["id"]}, -32001)
    assert task["id"] not in planner.tasks
    assert params["message"]["messageId"] not in planner.messages
