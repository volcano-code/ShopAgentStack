"""Single-worker A2A 1.0 JSON-RPC policy planner. No commerce access or model."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hmac
import json
import os
from pathlib import Path
import re
import time
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError


MAX_TASKS = 256
MAX_BYTES = 4096
TTL = 30
TEMPLATES = {
    "after_sale_application": ["application_title", "application_clause"],
    "after_sale_eligibility": ["application_clause", "application_title"],
}
Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Topic(Strict):
    topic: Literal["after_sale_application", "after_sale_eligibility"]


class Part(Strict):
    data: Topic
    mediaType: Literal["application/json"] = "application/json"


class Message(Strict):
    messageId: Identifier
    contextId: Identifier | None = None
    role: Literal["ROLE_USER"]
    parts: list[Part] = Field(min_length=1, max_length=1)


class Configuration(Strict):
    returnImmediately: bool = False
    acceptedOutputModes: list[Literal["application/json"]] = Field(default_factory=list)
    historyLength: int = Field(default=0, ge=0)


class Send(Strict):
    message: Message
    configuration: Configuration = Field(default_factory=Configuration)


class Cancel(Strict):
    id: Identifier


class Get(Cancel):
    historyLength: int = Field(default=0, ge=0)


class Envelope(Strict):
    jsonrpc: Literal["2.0"]
    id: int | Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,96}$")]
    method: str
    params: dict


def card(base):
    return {
        "name": "ShopAgentStack Policy Planner",
        "description": "Select approved policy query templates by topic. No policy or order data.",
        "version": "1.0.0",
        "supportedInterfaces": [{"url": base + "/a2a", "protocolBinding": "JSONRPC",
                                 "protocolVersion": "1.0"}],
        "capabilities": {},
        "securitySchemes": {"planner": {"httpAuthSecurityScheme": {"scheme": "Bearer"}}},
        "securityRequirements": [{"schemes": {"planner": {}}}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [{"id": "plan-application", "name": "Plan policy lookup",
                    "description": "Order application or eligibility query templates.",
                    "tags": ["policy", "planning"]}],
    }


class RPCError(Exception):
    def __init__(self, code, message):
        self.error = {"code": code, "message": message}


@dataclass
class Job:
    message: Message
    task: dict
    expiry: int
    done: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task | None = None

    def cancel(self):
        if self.done.is_set():
            return
        self.task["status"]["state"] = "TASK_STATE_CANCELED"
        self.done.set()
        if self.worker and self.worker is not asyncio.current_task():
            self.worker.cancel()


class Planner:
    """In-memory ID retention and task state changes are atomic on one event loop."""
    def __init__(self, key):
        self.key = key
        self.auth = b"Bearer " + hmac.new(key, b"access-v1", "sha256").hexdigest().encode()
        self.tasks: dict[str, Job] = {}
        self.messages: dict[str, Job] = {}

    def prune(self):
        now = time.time()
        for tid, job in list(self.tasks.items()):
            if job.expiry <= now:
                job.cancel()
                del self.tasks[tid]
                del self.messages[job.message.messageId]

    async def plan(self, job):
        # Deliberate cancellation window for the local demonstration.
        await asyncio.sleep(0.08)
        task = job.task
        if job.done.is_set() or self.tasks.get(task["id"]) is not job:
            return
        now = int(time.time())
        if now >= job.expiry:
            job.cancel()
            return
        topic = job.message.parts[0].data.topic
        templates = TEMPLATES[topic]
        mid = job.message.messageId
        job.expiry = now + TTL
        signed = [task["id"], task["contextId"], mid, topic, templates, job.expiry]
        payload = json.dumps(signed, separators=(",", ":")).encode()
        data = {"topic": topic, "message_id": mid, "templates": templates,
                "expires_at": job.expiry, "signature": hmac.new(self.key, payload, "sha256").hexdigest()}
        task["artifacts"] = [{"artifactId": str(uuid4()),
                              "parts": [{"data": data, "mediaType": "application/json"}]}]
        task["status"]["state"] = "TASK_STATE_COMPLETED"
        job.done.set()

    async def send(self, request):
        msg = request.message
        job = self.messages.get(msg.messageId)
        if job:
            if job.message != msg:
                raise RPCError(-32602, "Conflicting message id")
        else:
            if len(self.tasks) >= MAX_TASKS:
                raise RPCError(-32004, "Task capacity exhausted")
            tid = str(uuid4())
            task = {"id": tid, "contextId": msg.contextId or str(uuid4()),
                    "status": {"state": "TASK_STATE_WORKING"}}
            job = Job(msg, task, int(time.time()) + TTL)
            self.tasks[tid] = self.messages[msg.messageId] = job
            job.worker = asyncio.create_task(self.plan(job))
        if not request.configuration.returnImmediately:
            await job.done.wait()
            # A duplicate submit can be suspended past expiry or replacement.
            self.prune()
            if self.messages.get(msg.messageId) is not job:
                raise RPCError(-32001, "Task not found")
        return {"task": job.task}

    async def rpc(self, body):
        self.prune()
        if body.method == "SendMessage":
            return await self.send(Send.model_validate(body.params))
        if body.method not in ("GetTask", "CancelTask"):
            raise RPCError(-32601, "Method not found")
        cancel = body.method == "CancelTask"
        ref = (Cancel if cancel else Get).model_validate(body.params)
        job = self.tasks.get(ref.id)
        if not job:
            raise RPCError(-32001, "Task not found")
        if cancel:
            if job.done.is_set():
                raise RPCError(-32002, "Task is not cancelable")
            job.cancel()
        return job.task


@asynccontextmanager
async def lifespan(app):
    url = os.environ.get("SHOP_PLANNER_URL", "")
    local = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})", url)
    if url != "http://policy-planner:8043" and not (local and 1024 <= int(local[1]) <= 65535):
        raise ValueError("Invalid planner URL")
    key = Path(os.environ["SHOP_PLANNER_KEY_FILE"]).read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-fA-F]{64}", key):
        raise ValueError("Invalid planner service key")
    app.state.card = card(url)
    app.state.planner = planner = Planner(bytes.fromhex(key))
    try:
        yield
    finally:
        for job in planner.tasks.values():
            job.cancel()
        await asyncio.gather(*(j.worker for j in planner.tasks.values() if j.worker),
                             return_exceptions=True)


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


@app.get("/.well-known/agent-card.json")
async def discover(request: Request):
    return request.app.state.card


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


@app.post("/a2a")
async def endpoint(request: Request):
    planner = request.app.state.planner
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), planner.auth):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return Response(status_code=415)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            return Response(status_code=413)
        raw.extend(chunk)
    reply = {"jsonrpc": "2.0", "id": None}
    try:
        decoded = json.loads(raw.decode(), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return {**reply, "error": {"code": -32700, "message": "Parse error"}}
    try:
        body = Envelope.model_validate(decoded)
    except ValidationError:
        return {**reply, "error": {"code": -32600, "message": "Invalid request"}}
    reply["id"] = body.id
    try:
        version = request.headers.get("A2A-Version", request.query_params.get("A2A-Version", ""))
        if not re.fullmatch(r"1\.0(?:\.[0-9]+)?", version):
            raise RPCError(-32009, "Version not supported")
        reply["result"] = await planner.rpc(body)
    except ValidationError:
        reply["error"] = {"code": -32602, "message": "Invalid params"}
    except RPCError as exc:
        reply["error"] = exc.error
    return reply
