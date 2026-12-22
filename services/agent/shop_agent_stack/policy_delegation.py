"""Narrow A2A 1.0 JSON-RPC client. No customer session, tools, provider, or business authority."""
import asyncio
import hmac
import json
import os
from pathlib import Path
import re
import time
from uuid import UUID, uuid4

import httpx

LOCAL = ("application_title", "application_clause")
TOPICS = {"after_sale_application": LOCAL, "after_sale_eligibility": LOCAL[::-1]}
MIN_LOOKUP = .5  # reserve time for actual policy work under the existing parent timeout
CANCEL_GRACE = .1


class Rejected(Exception):
    def __init__(self, reason="invalid"):
        self.reason = reason


def _require(condition, reason="invalid"):
    if not condition:
        raise Rejected(reason)


def _uuid(value):
    _require(isinstance(value, str) and len(value) == 36)
    parsed = UUID(value)
    _require(parsed.version == 4 and str(parsed) == value)
    return value


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


async def _json(client, method, path, **kwargs):
    client.cookies.clear()  # Even a best-effort cancellation must carry no peer cookie.
    async with client.stream(method, path, **kwargs) as response:
        if response.is_redirect or response.status_code in {401, 403} or "set-cookie" in response.headers:
            raise Rejected("identity")
        response.raise_for_status()
        _require(response.status_code == 200)
        _require(response.headers.get("content-type", "").split(";")[0].strip() == "application/json")
        _require(response.headers.get("content-encoding", "identity") == "identity")
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            _require(len(raw) + len(chunk) <= 16384)
            raw.extend(chunk)
        data = json.loads(raw.decode(), object_pairs_hook=_unique)
        _require(type(data) is dict)
        return data


def _plan(task, topic, key, mid):
    """Task coordinates and the new message nonce are covered by the service signature."""
    artifacts = task["artifacts"]
    _require(type(artifacts) is list and len(artifacts) == 1)
    artifact = artifacts[0]
    _require(set(artifact) == {"artifactId", "parts"})
    _uuid(artifact["artifactId"])
    parts = artifact["parts"]
    _require(type(parts) is list and len(parts) == 1)
    part = parts[0]
    _require(set(part) == {"data", "mediaType"} and part["mediaType"] == "application/json")
    data = part["data"]
    _require(set(data) == {"topic", "message_id", "templates", "expires_at", "signature"})
    _require(data["topic"] == topic and data["message_id"] == mid)
    templates = data["templates"]
    _require(templates == list(TOPICS[topic]))
    expires = data["expires_at"]
    now = int(time.time())
    _require(type(expires) is int and now < expires <= now + 30, "expired")
    signed = [task["id"], task["contextId"], mid, topic, templates, expires]
    encoded = json.dumps(signed, separators=(",", ":")).encode()
    expected = hmac.new(key, encoded, "sha256").hexdigest()
    signature = data["signature"]
    _require(isinstance(signature, str) and signature.isascii()
             and hmac.compare_digest(expected, signature), "identity")
    return tuple(templates), expires


def _checkpoint(cut=None):
    # A transport may catch CancelledError and still produce a valid reply.
    if asyncio.current_task().cancelling():
        raise asyncio.CancelledError
    if cut is not None and asyncio.get_running_loop().time() >= cut:
        raise TimeoutError


class _Exchange:
    """Only one in-flight task per call. No background callbacks can publish a result."""
    def __init__(self, client, key):
        self.client = client
        self.key = key
        self.task_id = None

    async def rpc(self, method, params):
        rid = str(uuid4())
        token = hmac.new(self.key, b"access-v1", "sha256").hexdigest()
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        reply = await _json(self.client, "POST", "/a2a", json=body,
                            headers={"Authorization": "Bearer " + token})
        _require(set(reply) == {"jsonrpc", "id", "result"} and
                 reply["jsonrpc"] == "2.0" and reply["id"] == rid)
        return reply["result"]

    async def cancel(self, deadline):
        if self.task_id and deadline > asyncio.get_running_loop().time():
            try:
                async with asyncio.timeout_at(min(deadline, asyncio.get_running_loop().time() + CANCEL_GRACE)):
                    await self.rpc("CancelTask", {"id": self.task_id})
            except (TimeoutError, httpx.HTTPError, Rejected, ValueError, TypeError, RecursionError):
                pass  # Best effort. Never use the cancel reply as evidence.

    async def run(self, topic, notify, cut):
        _checkpoint(cut)
        card = await _json(self.client, "GET", "/.well-known/agent-card.json")
        _checkpoint(cut)
        interface = {"protocolBinding": "JSONRPC", "protocolVersion": "1.0",
                     "url": str(self.client.base_url.join("/a2a"))}
        _require(card.get("name") == "ShopAgentStack Policy Planner" and card.get("version") == "1.0.0"
                 and card.get("supportedInterfaces") == [interface]
                 and card.get("securitySchemes") == {"planner": {"httpAuthSecurityScheme": {"scheme": "Bearer"}}}
                 and card.get("securityRequirements") == [{"schemes": {"planner": {}}}]
                 and [s["id"] for s in card["skills"]] == ["plan-application"], "identity")
        mid = str(uuid4())
        msg = {"messageId": mid, "role": "ROLE_USER",
               "parts": [{"mediaType": "application/json", "data": {"topic": topic}}]}
        sent = await self.rpc("SendMessage", {"message": msg, "configuration": {"returnImmediately": True}})
        _require(isinstance(sent, dict) and set(sent) == {"task"})
        task = sent["task"]
        tid = _uuid(task["id"])
        context = _uuid(task["contextId"])
        self.task_id = tid
        for attempt in range(11):
            _checkpoint(cut)
            _require(task["id"] == tid and task["contextId"] == context)
            _require(set(task["status"]) == {"state"})
            state = task["status"]["state"]
            if state == "TASK_STATE_COMPLETED":
                _require(set(task) == {"id", "contextId", "status", "artifacts"})
                return _plan(task, topic, self.key, mid)
            _require(set(task) == {"id", "contextId", "status"})
            _require(state in ("TASK_STATE_WORKING", "TASK_STATE_SUBMITTED"))
            if not attempt:
                notify("working", None)
            if attempt == 10:
                raise TimeoutError
            await asyncio.sleep(min(.04 * (attempt + 1), .20))
            _checkpoint(cut)
            task = await self.rpc("GetTask", {"id": tid})


class PolicyPlanner:
    def __init__(self, base, key, *, transport=None, timeout=1.5):
        self.base, self.key = base, key
        self.transport, self.timeout = transport, timeout

    @classmethod
    def configured(cls):
        base = os.getenv("SHOP_PLANNER_URL")
        if not base:
            return None
        try:
            key = bytes.fromhex(Path(os.environ["SHOP_PLANNER_KEY_FILE"]).read_text(encoding="ascii").strip())
        except (ValueError, OSError, KeyError):
            key = b""
        return cls(base, key)

    async def _request(self, topic, cut, deadline, notify):
        async with httpx.AsyncClient(base_url=self.base, trust_env=False, follow_redirects=False,
                                     headers={"A2A-Version": "1.0", "Accept-Encoding": "identity"},
                                     timeout=self.timeout, transport=self.transport) as client:
            exchange = _Exchange(client, self.key)
            abort = False
            try:
                async with asyncio.timeout_at(cut):
                    return await exchange.run(topic, notify, cut)
            except (asyncio.CancelledError, TimeoutError, httpx.HTTPError):
                abort = True
                raise
            finally:
                if abort or asyncio.current_task().cancelling():
                    await exchange.cancel(deadline)

    async def choose(self, topic, deadline, notify):
        _checkpoint()
        clock = asyncio.get_running_loop().time
        cut = min(clock() + self.timeout, deadline - MIN_LOOKUP - CANCEL_GRACE)
        if clock() >= cut:
            return self._fallback("budget", deadline, notify)
        local = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})", self.base)
        if (self.base != "http://policy-planner:8043" and not (local and 1024 <= int(local[1]) <= 65535)
                or len(self.key) != 32 or topic not in TOPICS):
            return self._fallback("configuration", deadline, notify)

        notify("requested", None)
        failure = None
        try:
            # Cancellation and closing share the existing grace period. Neither
            # may borrow the remaining lookup budget or extend plan acceptance.
            async with asyncio.timeout_at(cut + CANCEL_GRACE):
                templates, expires = await self._request(topic, cut, deadline, notify)
        except (TimeoutError, httpx.TimeoutException):
            failure = "timeout"
        except httpx.HTTPError:
            failure = "transport"
        except Rejected as exc:
            failure = exc.reason
        except (KeyError, ValueError, TypeError, IndexError, RecursionError):
            failure = "invalid"
        # Close also yields. Commit the sole resolution only after the final await,
        # including when a transport converted an external cancel to a read error.
        _checkpoint()
        if failure:
            return self._fallback(failure, deadline, notify)
        if clock() >= cut:
            return self._fallback("timeout", deadline, notify)
        now = int(time.time())
        if not now < expires <= now + 30:
            return self._fallback("expired", deadline, notify)
        notify("accepted", None)
        return templates

    @staticmethod
    def _fallback(reason, deadline, notify):
        if deadline - asyncio.get_running_loop().time() < MIN_LOOKUP:
            notify("unavailable", "budget")
            return ()
        notify("fallback", reason)
        return LOCAL
