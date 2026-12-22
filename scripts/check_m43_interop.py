"""Exercise the local planner using the official A2A Python SDK, without shop imports.

Install scripts/requirements-m43-interop.txt in a separate Python 3.12 environment.
Set SHOP_PLANNER_KEY_FILE to the same dedicated test key file as the local planner.
Run python -I scripts/check_m43_interop.py while the standalone service is running.
"""
import asyncio
import hmac
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import UUID, uuid4

from a2a.client import A2ACardResolver, Client, ClientConfig, ClientFactory
from a2a.types import (
    CancelTaskRequest, GetTaskRequest, Message, Part, Role, SendMessageRequest,
    Task, TaskState,
)
from a2a.utils.errors import TaskNotFoundError
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
import httpx


BASE = "http://127.0.0.1:18743"
TOPIC = "after_sale_application"
TEMPLATES = ["application_title", "application_clause"]
ACTIVE = (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)


class ProbeError(ValueError):
    """Only fixed, local diagnostics may be shown to the operator."""


def require(condition, label):
    if not condition:
        raise ProbeError(label)


async def submit(client: Client, message_id: str) -> Task:
    request = SendMessageRequest(message=Message(
        role=Role.ROLE_USER, message_id=message_id,
        parts=[Part(media_type="application/json", data=ParseDict({"topic": TOPIC}, Value()))],
    ))
    events = [event async for event in client.send_message(request)]
    require(len(events) == 1 and events[0].HasField("task"), "expected one task")
    task = events[0].task
    require(UUID(task.id).version == 4 and UUID(task.context_id).version == 4, "task identifiers")
    return task


def check_result(task: Task, message_id: str, key: bytes) -> None:
    require(task.status.state == TaskState.TASK_STATE_COMPLETED, "task incomplete")
    require(len(task.artifacts) == 1 and len(task.artifacts[0].parts) == 1, "artifact count")
    part = task.artifacts[0].parts[0]
    require(part.HasField("data") and part.media_type == "application/json", "expected JSON artifact")
    data = MessageToDict(part.data)
    require(isinstance(data, dict) and set(data) == {
        "message_id", "topic", "templates", "expires_at", "signature"
    }, "artifact fields")
    require(data["topic"] == TOPIC and data["templates"] == TEMPLATES
            and data["message_id"] == message_id, "plan mismatch")
    # Protobuf Value represents JSON numbers as doubles, including epoch seconds.
    expires = data["expires_at"]
    now = int(time.time())
    require(type(expires) in (float, int) and now < expires <= now + 30
            and expires == int(expires), "invalid plan lifetime")
    signed = [task.id, task.context_id, message_id, TOPIC, TEMPLATES, int(expires)]
    payload = json.dumps(signed, separators=(",", ":")).encode()
    expected = hmac.new(key, payload, "sha256").hexdigest()
    require(isinstance(data["signature"], str) and hmac.compare_digest(expected, data["signature"]),
            "invalid plan signature")


def same_task(expected: Task, actual: Task) -> None:
    require((actual.id, actual.context_id) == (expected.id, expected.context_id), "task changed")


async def probe(client: Client, key: bytes) -> None:
    message_id = str(uuid4())
    first = await submit(client, message_id)
    require(first.status.state in ACTIVE, "polling not accepted")
    query = GetTaskRequest(id=first.id)
    while True:
        current = await client.get_task(query)
        same_task(first, current)
        if current.status.state not in ACTIVE:
            break
        await asyncio.sleep(0.02)
    check_result(current, message_id, key)

    replay = await submit(client, message_id)
    same_task(first, replay)
    check_result(replay, message_id, key)
    require(replay.artifacts == current.artifacts, "duplicate changed result")

    try:
        await client.get_task(GetTaskRequest(id=str(uuid4())))
    except TaskNotFoundError:
        pass
    else:
        raise ProbeError("unknown task not rejected by the SDK")

    other = await submit(client, str(uuid4()))
    require(other.id != first.id and other.status.state in ACTIVE, "no fresh task")
    stopped = await client.cancel_task(CancelTaskRequest(id=other.id))
    same_task(other, stopped)
    require(stopped.status.state == TaskState.TASK_STATE_CANCELED, "cancel not acknowledged")
    await asyncio.sleep(0.2)
    final = await client.get_task(GetTaskRequest(id=other.id))
    same_task(other, final)
    require(final.status.state == TaskState.TASK_STATE_CANCELED and not final.artifacts,
            "canceled task published a result")


async def main() -> None:
    sdk = version("a2a-sdk")
    require(sdk == "1.4.1", "install scripts/requirements-m43-interop.txt")
    require(os.environ.get("SHOP_PLANNER_URL", BASE) == BASE, "expected loopback planner on port 18743")
    key_file = os.getenv("SHOP_PLANNER_KEY_FILE")
    require(key_file, "set SHOP_PLANNER_KEY_FILE")
    encoded = Path(key_file).read_text(encoding="ascii").strip()
    require(re.fullmatch(r"[0-9a-fA-F]{64}", encoded), "invalid test key")
    key = bytes.fromhex(encoded)
    async with asyncio.timeout(6), httpx.AsyncClient(
        timeout=2, trust_env=False, follow_redirects=False, headers={"A2A-Version": "1.0"}
    ) as http:
        card = await A2ACardResolver(http, BASE).get_agent_card()
        require(card.name == "ShopAgentStack Policy Planner" and card.version == "1.0.0"
                and [s.id for s in card.skills] == ["plan-application"], "unexpected agent card")
        require(len(card.supported_interfaces) == 1, "expected one interface")
        rpc = card.supported_interfaces[0]
        require(rpc.url == BASE + "/a2a" and rpc.protocol_binding == "JSONRPC"
                and rpc.protocol_version == "1.0" and not rpc.tenant, "unexpected interface")
        require("planner" in card.security_schemes
                and card.security_schemes["planner"].http_auth_security_scheme.scheme == "Bearer"
                and len(card.security_requirements) == 1
                and "planner" in card.security_requirements[0].schemes, "unexpected auth scheme")
        # Never send the dedicated credential to a URL chosen by an untrusted card.
        http.headers["Authorization"] = "Bearer " + hmac.new(key, b"access-v1", "sha256").hexdigest()
        client = ClientFactory(ClientConfig(
            streaming=False, polling=True, httpx_client=http, supported_protocol_bindings=["JSONRPC"],
        )).create(card)
        try:
            await probe(client, key)
        finally:
            await client.close()
    print(json.dumps({"sdk": "a2a-sdk==" + sdk, "binding": "JSONRPC", "protocol": "1.0",
                      "passed": ["AgentCard", "SendMessage", "GetTask", "signed_plan",
                                 "duplicate_message", "TaskNotFoundError", "CancelTask", "canceled_no_artifact"]}))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Avoid logging remote errors, request headers, IDs or filesystem paths.
        detail = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        print(f"A2A interop failed: {detail}", file=sys.stderr)
        sys.exit(1)
