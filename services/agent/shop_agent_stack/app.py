import asyncio
import json
import logging
import os
from time import monotonic
from contextlib import asynccontextmanager
from uuid import UUID
from typing import Literal
from fastapi import FastAPI, Header, HTTPException, Request, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from .business import identity, java, BusinessError
from .store import Store, StoreError
from . import providers, tools, runtime, observability
from .preferences import Preferences
from . import shopping_memory
from fastapi.exceptions import RequestValidationError

tasks: dict[str, asyncio.Task] = {}

# The DB admission lease is longer than this outbound request deadline.
MODEL_PROBE_TIMEOUT_SECONDS = 20


def finish_background_run(rid: str, member: int, completed: asyncio.Task):
    """Consume task failure and recover only QUEUED/RUNNING state.

    Never log exception text, traceback locals, model provider bodies or
    credentials. This callback may run *after* an explicit stop or confirmation;
    the SQLite compare-and-swap leaves those business states intact.
    """
    outcome = "FAILED"
    try:
        error = completed.exception()
    except asyncio.CancelledError:
        outcome = "INTERRUPTED"
    except BaseException as error:
        logging.getLogger(__name__).warning(
            "Unable to inspect completed Agent task type=%s", type(error).__name__)
    else:
        if error is not None:
            logging.getLogger(__name__).warning(
                "Unhandled Agent task failure type=%s", type(error).__name__)
    if rid in tasks and tasks[rid] is not completed:
        return
    try:
        store.close_abandoned_run(rid, member, outcome)
    except Exception as error:
        logging.getLogger(__name__).warning(
            "Agent task state recovery failed type=%s", type(error).__name__)
    finally:
        # Do not remove a replacement mapping in the unlikely event that
        # an older completed task callback fires late.
        if tasks.get(rid) is completed:
            tasks.pop(rid, None)
store: Store
preferences: Preferences


@asynccontextmanager
async def lifespan(app):
    global store, preferences
    observer = observability.Runtime.from_env()
    app.state.shop_observability = observer
    try:
        store=Store()
        preferences=Preferences(store)
        yield
    finally:
        # Snapshot before callbacks remove finished tasks; drain before ending the SDK.
        pending = list(tasks.values())
        for task in pending:
            task.cancel()
        try:
            await asyncio.gather(*pending,return_exceptions=True)
        finally:
            await asyncio.to_thread(observer.shutdown)


app=FastAPI(title="ShopAgentStack Agent",lifespan=lifespan,docs_url=None,redoc_url=None)
app.add_middleware(observability.AgentTraceMiddleware)


@app.exception_handler(RequestValidationError)
async def invalid_input(request, exc):
    # Pydantic error details can echo input, including a submitted API key.
    return JSONResponse({"detail":"输入格式不正确，请检查字段长度和必填项"},status_code=422)


@app.exception_handler(BusinessError)
@app.exception_handler(StoreError)
async def controlled_error(request,exc):
    code=exc.code if exc.code in (400,401,403,404,409,429,503) else 400
    return JSONResponse({"detail":str(exc)},status_code=code)


@app.get("/health")
async def health():
    return {"status":"UP"}


@app.get("/providers")
async def provider_list(authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.catalog(auth["memberId"])


@app.get("/settings")
async def get_settings(authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.get(auth["memberId"])


@app.get("/shopping-memory")
async def get_shopping_memory(authorization: str = Header(default="")):
    auth = await identity(authorization)
    current = await asyncio.to_thread(shopping_memory.snapshot, store, auth["memberId"])
    return JSONResponse(current, headers={"Cache-Control": "no-store"})


@app.post("/shopping-memory")
async def change_shopping_memory(body: dict, authorization: str = Header(default="")):
    auth = await identity(authorization)
    current = await asyncio.to_thread(shopping_memory.change, store, auth["memberId"], body)
    return JSONResponse(current, headers={"Cache-Control": "no-store"})


class MemoryPreview(BaseModel, extra="forbid", strict=True):
    message: str = Field(max_length=2000)


@app.post("/shopping-memory/preview")
async def preview_shopping_memory(body: MemoryPreview, authorization: str = Header(default="")):
    auth = await identity(authorization)
    from .memory_context import propose
    proposed = propose(body.message)
    if not shopping_memory.valid_values(proposed):
        proposed = {}
    current = await asyncio.to_thread(shopping_memory.snapshot, store, auth["memberId"])
    return JSONResponse({**current, "proposed": proposed}, headers={"Cache-Control": "no-store"})


class Profile(BaseModel):
    nickname: str=Field(default="",max_length=40)
    compact: bool=False
    default_provider: str=Field(default="",max_length=30)


@app.post("/settings")
async def save_settings(body: Profile,authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.update(auth["memberId"],body.nickname,body.compact,body.default_provider)


class ProviderConfig(BaseModel):
    model: str=Field(min_length=1,max_length=150)
    base_url: str=Field(default="",max_length=300)
    api_key: str=Field(default="",max_length=4096)


@app.get("/settings/providers/{provider}")
async def provider_config(provider: str,authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.public_config(auth["memberId"],provider)


@app.post("/settings/providers/{provider}")
async def save_provider(provider: str,body: ProviderConfig,authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.save(auth["memberId"],provider,body.model,body.base_url,body.api_key)


@app.delete("/settings/providers/{provider}")
async def remove_provider(provider: str,authorization: str=Header(default="")):
    auth=await identity(authorization)
    return preferences.delete(auth["memberId"],provider)


@app.post("/settings/providers/{provider}/test")
async def test_provider(provider: str,authorization: str=Header(default="")):
    auth=await identity(authorization)
    config=preferences.personal(auth["memberId"],provider)
    if not config:
        raise HTTPException(400,"请先保存个人模型配置")
    # A model connection test can cost real tokens. Admission is an atomic,
    # owner-scoped SQLite write, not an in-memory semaphore. Do not create
    # another probe or retry automatically when a timeout/network error occurs.
    ticket = await asyncio.to_thread(store.begin_provider_test, auth["memberId"])
    try:
        async with asyncio.timeout(MODEL_PROBE_TIMEOUT_SECONDS):
            message, usage = await providers.complete(
                provider, [{"role":"user","content":"Reply with OK."}],
                [{"type":"function","function":{"name":"connection_check",
                  "description":"Connection test only",
                  "parameters":{"type":"object","properties":{}}}}],
                config=config)
            if not message.get("content") and not message.get("tool_calls"):
                raise ValueError()
        return {"ok":True,"message":"基础连接成功；工具调用能力请在对话中进一步验证"}
    except Exception:
        # Includes timeouts and provider bodies; don't echo keys, prompts
        # or transport exception details. CancelledError still propagates.
        raise HTTPException(400,"连接测试失败，请检查地址、模型、密钥及网络；配置仍已保存") from None
    finally:
        await asyncio.to_thread(store.finish_provider_test, ticket, auth["memberId"])


@app.get("/sessions")
async def sessions(authorization: str=Header(default="")):
    auth=await identity(authorization)
    return store.sessions(auth["memberId"])


@app.post("/sessions")
async def create_session(authorization: str=Header(default="")):
    auth=await identity(authorization)
    return store.new_session(auth["memberId"])


@app.get("/sessions/{sid}")
async def get_session(sid: str, authorization: str=Header(default="")):
    auth=await identity(authorization)
    return store.session(sid,auth["memberId"])


@app.get("/sessions/{sid}/history")
async def get_history(sid: str, limit: int=Query(default=12,ge=1,le=50),
                      cursor: str | None=Query(default=None,min_length=1,max_length=512),
                      lane: Literal["history", "attention"]="history",
                      summary_only: bool=Query(default=False),
                      authorization: str=Header(default="")):
    auth=await identity(authorization)
    page=await asyncio.to_thread(store.session_page, sid, auth["memberId"],
                                 limit=limit, cursor=cursor, lane=lane, summary_only=summary_only)
    return JSONResponse(page, headers={"Cache-Control":"no-store"})


@app.delete("/sessions/{sid}")
async def delete_session(sid: str, authorization: str=Header(default="")):
    auth=await identity(authorization)
    return store.delete_session(sid, auth["memberId"])


class Message(BaseModel):
    supervisor: StrictBool = False
    strategy: Literal["fixed", "react", "plan_execute"] = "fixed"
    message: str=Field(min_length=1,max_length=2000)
    provider: str=Field(max_length=30)
    request_id: UUID


@app.post("/sessions/{sid}/runs")
async def create_run(sid: str,body: Message,authorization: str=Header(default="")):
    auth=await identity(authorization)
    if body.strategy != "fixed" and not body.supervisor:
        raise HTTPException(400,"请显式启用只读协作")
    if body.provider == providers.local_shop.PROVIDER:
        if not providers.local_shop.enabled() or body.supervisor or body.strategy != "fixed":
            raise HTTPException(400,"本机选购只能单独进行只读查询")
    elif body.provider == providers.local_planner.PROVIDER:
        if not providers.local_planner.allowed(body.supervisor, body.strategy):
            raise HTTPException(400,"本地模型只开放 ReAct 与先规划后执行两种只读调度")
    elif body.supervisor and body.provider != "fixture" and not runtime.model_planning_enabled(body.strategy):
        raise HTTPException(400,"当前协作策略未开放模型规划")
    if not body.message.strip():
        raise HTTPException(400,"消息不能为空")
    if not any(p["id"]==body.provider and p["configured"] for p in preferences.catalog(auth["memberId"])):
        raise HTTPException(503,"所选模型尚未配置")
    rid,created=store.create_run(sid,auth["memberId"],str(body.request_id),body.message.strip(),body.provider,supervisor=body.supervisor,
                                 **({"strategy":body.strategy} if body.strategy != "fixed" else {}))
    if created:
        admitted_at = monotonic()
        # Persisted QUEUED is a claim of responsibility. If resolution or task
        # creation fails, transition it to FAILED before returning to the caller.
        # Never leak model credentials or silently schedule a replacement run.
        try:
            config = None if body.provider in ("fixture", providers.local_planner.PROVIDER, providers.local_shop.PROVIDER) else preferences.resolve(auth["memberId"],body.provider)
            run = store.run(rid,auth["memberId"])
            task = asyncio.create_task(observability.execute_run(
                runtime.execute,store,run,auth["memberId"],auth["executionToken"],model_config=config,admitted_at=admitted_at,
                **({"supervisor":True} if body.supervisor else {}),
                **({"strategy":body.strategy} if body.strategy != "fixed" else {})))
        except Exception:
            store.fail_unstarted(rid,auth["memberId"])
            # This request has a known, durable run ID and was NOT launched.
            # Return that FAILED (or concurrently STOPPING) run as a normal
            # idempotent response. Returning a transport 503 would leave the
            # browser reusing its old request ID and require another roundtrip
            # before the user can safely submit a fresh request.
            return store.run(rid,auth["memberId"])
        tasks[rid]=task
        task.add_done_callback(lambda done: finish_background_run(rid, auth["memberId"], done))
    return store.run(rid,auth["memberId"])


@app.get("/runs/{rid}")
async def get_run(rid: str,summary_only: bool=Query(default=False),
                  authorization: str=Header(default="")):
    auth=await identity(authorization)
    return (store.run_header(rid,auth["memberId"]) if summary_only
            else store.run(rid,auth["memberId"]))


@app.get("/runs/{rid}/usage")
async def run_usage(rid: str, authorization: str=Header(default="")):
    auth = await identity(authorization)
    result = await asyncio.to_thread(store.usage_summary, rid, auth["memberId"])
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/runs/{rid}/events/page")
async def event_page(rid: str, after: int=Query(default=0,ge=0),
                     limit: int=Query(default=100,ge=1,le=100),
                     authorization: str=Header(default="")):
    auth=await identity(authorization)
    page=await asyncio.to_thread(store.events_page,rid,auth["memberId"],after=after,limit=limit)
    return JSONResponse(page,headers={"Cache-Control":"no-store"})


async def wait_for_progress(worker, interval=.5):
    # The SSE connection never owns the worker. wait() neither cancels nor
    # consumes its result on timeout/disconnect. SQLite remains authoritative.
    if worker is None or os.getenv("SHOP_AGENT_STACK_SSE_WAKE", "false") != "true":
        await asyncio.sleep(interval)
    else:
        await asyncio.wait({worker}, timeout=interval)


@app.get("/runs/{rid}/events")
async def events(rid: str,request: Request,after: int=0,authorization: str=Header(default="")):
    auth=await identity(authorization)
    await asyncio.to_thread(store.run_status, rid, auth["memberId"])
    async def stream():
        cursor=max(after,0)
        for _ in range(240):
            if await request.is_disconnected():
                return
            # Each DB read is bounded; exhaust the tail before interpreting terminal state.
            # The cursor advances only after the event has been yielded.
            while True:
                page = await asyncio.to_thread(store.events_page, rid, auth["memberId"], after=cursor, limit=100)
                for event in page["events"]:
                    if await request.is_disconnected():
                        return
                    yield f"id: {event['id']}\ndata: {json.dumps(event,ensure_ascii=False)}\n\n"
                    cursor=event["id"]
                if not page["has_more"]:
                    break
            worker = tasks.get(rid)
            if await asyncio.to_thread(store.run_status, rid, auth["memberId"]) not in ("RUNNING","QUEUED","CONFIRMING","STOPPING"):
                # One last read covers events committed after the prior page and
                # before the observed terminal status. Do not lose final answer.
                while True:
                    tail = await asyncio.to_thread(store.events_page, rid, auth["memberId"], after=cursor, limit=100)
                    for event in tail["events"]:
                        if await request.is_disconnected():
                            return
                        yield f"id: {event['id']}\ndata: {json.dumps(event,ensure_ascii=False)}\n\n"
                        cursor=event["id"]
                    if not tail["has_more"]:
                        return
            yield ": heartbeat\n\n"
            await wait_for_progress(worker)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


def preview_of(run):
    previews=[e["data"] for e in run["events"] if e["kind"]=="preview"]
    if not previews:
        raise HTTPException(409,"当前执行没有可确认操作")
    return previews[-1]


class Confirm(BaseModel):
    operation_id: UUID
    confirmation_token: str=Field(min_length=10,max_length=200)


REVIEW = "操作结果待核实，请点击核实结果，不要重复提交申请"


async def _read_operation(operation_id, auth):
    return await java(f"/shop_agent_stack/internal/agent/operations/{operation_id}",
                      execution=auth["executionToken"])


def _pending(op, preview):
    if (not isinstance(op, dict) or op.get("id") != preview["id"]
            or op.get("status") not in ("PREVIEW", "CONFIRMED")):
        return False
    if "policy_epoch" not in preview:
        return op.get("expired", False) is False and op.get("policy_changed", False) is False
    return (type(op.get("policy_epoch")) is int and type(preview["policy_epoch"]) is int
            and op["policy_epoch"] == preview["policy_epoch"]
            and op.get("expired") is False and op.get("policy_changed") is False)


def _confirmed(ack, preview):
    if "policy_epoch" not in preview and ack in ({"ok": True}, {"status": "CONFIRMED"}):
        return True
    return _pending(ack, preview) and ack["status"] == "CONFIRMED"


def _record_result(rid, member, phase, cursor, preview, op, *, allow_wait=False, wait=None):
    """Only a matching Java receipt establishes success, even after expiry."""
    operation_id = preview["id"]
    matched = isinstance(op, dict) and op.get("id") == operation_id
    state = op.get("status") if matched else None
    if state == "SUCCEEDED" and type(op.get("case_id")) is int and op["case_id"] > 0:
        store.finish_operation(rid, member, phase, cursor, "COMPLETED",
                               "售后申请已提交，请在售后服务查看进度", operation=op, wait=wait)
    elif state == "CANCELLED":
        store.finish_operation(rid, member, phase, cursor, "STOPPED",
                               "操作已取消", progress="cancelled", wait=wait)
    elif phase != "STOPPING" and state in ("PREVIEW", "CONFIRMED") and (
            op.get("expired") is True or op.get("policy_changed") is True):
        store.finish_operation(rid, member, phase, cursor, "STOPPED",
                               "政策已更新或预览已过期，请重新核实政策、生成新预览并确认",
                               progress="reconfirm")
    elif (allow_wait and _pending(op, preview)
          and not store.operation_recorded(rid, member, operation_id)):
        store.finish_operation(rid, member, phase, cursor, "WAITING_CONFIRMATION",
                               "未查到提交回执。请核对原预览后再决定是否确认")
    else:
        store.finish_operation(rid, member, phase, cursor, "UNCERTAIN",
                               REVIEW, progress="review", wait=wait)


@app.post("/runs/{rid}/confirm")
async def confirm(rid: str,body: Confirm,authorization: str=Header(default="")):
    auth = await identity(authorization)
    member = auth["memberId"]
    run = store.run_header(rid, member)
    preview = store.latest_preview(rid, member)
    operation_id = str(body.operation_id)
    if operation_id != preview["id"]:
        raise HTTPException(400,"确认操作与预览不匹配")
    if run["status"] == "COMPLETED":
        return store.run(rid, member)
    cursor = store.begin_confirm(rid)
    attempted = False
    try:
        # Version-bound previews go back to Java before use. For legacy
        # previews Java itself checks expiry and authority at confirmation.
        recorded = store.operation_recorded(rid, member, operation_id)
        if recorded or "policy_epoch" in preview or preview.get("expired") or preview.get("policy_changed"):
            current = await _read_operation(operation_id, auth)
            if recorded or not _pending(current, preview):
                _record_result(rid, member, "CONFIRMING", cursor, preview, current)
                return store.run(rid, member)
        if store.operation_cursor(rid, member, "CONFIRMING") != cursor:
            raise StoreError("确认状态已变化")
        attempted = True
        ack = await java(f"/shop_agent_stack/agent/operations/{operation_id}/confirm",
                         bearer=authorization, body={"confirmationToken": body.confirmation_token})
        # A concurrent submit may already have consumed the one-time preview.
        # Never repeat that write or submit on an ambiguous acknowledgement.
        if _confirmed(ack, preview):
            if store.operation_cursor(rid, member, "CONFIRMING") != cursor:
                raise StoreError("确认状态已变化")
            async with tools.connect(auth["executionToken"]) as session:
                if store.operation_cursor(rid, member, "CONFIRMING") != cursor:
                    raise StoreError("确认状态已变化")
                result = await tools.call(session, "submit_after_sale", {"operation_id": operation_id})
            ack = result["operation"]
        _record_result(rid, member, "CONFIRMING", cursor, preview, ack)
    except asyncio.CancelledError:
        store.finish_operation(rid, member, "CONFIRMING", cursor, "UNCERTAIN",
                               REVIEW, progress="review")
        raise
    except Exception as exc:
        changed = store.finish_operation(rid, member, "CONFIRMING", cursor, "UNCERTAIN",
                                         REVIEW, progress="review")
        if changed and attempted and ("policy_epoch" in preview or isinstance(exc, BusinessError)):
            # On a version/expiry race, check Java once. A pending result
            # cannot authorize an automatic second confirmation or write.
            try:
                return await reconcile_run(rid, auth, allow_wait=False)
            except (BusinessError, StoreError):
                pass
    return store.run(rid, member)


async def reconcile_run(rid, auth, *, allow_wait=True):
    member = auth["memberId"]
    cursor = store.operation_cursor(rid, member, "UNCERTAIN")
    preview = store.latest_preview(rid, member)
    op = await _read_operation(preview["id"], auth)
    _record_result(rid, member, "UNCERTAIN", cursor, preview, op, allow_wait=allow_wait)
    return store.run(rid, member)


@app.post("/runs/{rid}/reconcile")
async def reconcile(rid: str,authorization: str=Header(default="")):
    return await reconcile_run(rid, await identity(authorization))


@app.post("/runs/{rid}/stop")
async def stop(rid: str,authorization: str=Header(default="")):
    auth = await identity(authorization)
    member = auth["memberId"]
    run = store.run_header(rid, member)
    if run["status"] in ("CONFIRMING","UNCERTAIN"):
        raise HTTPException(409,"业务提交结果需要先核实，停止对话不能撤销业务")
    if run["status"] not in ("RUNNING","QUEUED","WAITING_CONFIRMATION"):
        return run
    wait = store.begin_stop(rid)
    cursor = store.operation_cursor(rid, member, "STOPPING")
    try:
        task = tasks.get(rid)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        previews = store.cancellation_previews(rid, member)
        for preview in previews:
            operation_id = preview["id"]
            await java(f"/shop_agent_stack/agent/operations/{operation_id}/cancel",
                       bearer=authorization, body={})
            # Java cancellation is conditional. A racing submission may have
            # consumed the operation first even when cancel returned HTTP 200.
            if "policy_epoch" in preview:
                op = await _read_operation(operation_id, auth)
                if op.get("id") != operation_id or op.get("status") != "CANCELLED":
                    _record_result(rid, member, "STOPPING", cursor, preview, op, wait=wait)
                    return store.run(rid, member)
    except (Exception, asyncio.CancelledError) as exc:
        store.finish_operation(rid, member, "STOPPING", cursor, "UNCERTAIN",
                               "取消结果待核实，请核实操作状态", progress="review", wait=wait)
        if isinstance(exc, asyncio.CancelledError):
            raise
        # Never materialize a corrupt/oversized preview log.
        return store.run_header(rid, member)
    store.finish_operation(rid, member, "STOPPING", cursor, "STOPPED",
                           "已停止，已提交的业务不会被撤销", progress="cancelled", wait=wait)
    return store.run(rid, member)
