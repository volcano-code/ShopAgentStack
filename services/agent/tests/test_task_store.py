"""SQLite checkpoints, operation acknowledgements and read-only recovery."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from shop_agent_stack import app as api, context
from shop_agent_stack.store import Store, StoreError, MAX_EVENT_BYTES
from shop_agent_stack.task_plan import change, parse

START = "晴雨伞必需，营地灯可选，预算300元"


def start(store, sid, message):
    rid, created = store.create_run(sid, 1, str(uuid4()), message, "local_shop")
    assert created
    store.state(rid, "RUNNING")
    return rid


def save(store, rid, plan, version=0, **kwargs):
    store.finish_task(rid, 1, {"owner": rid}, "COMPLETED", "ok",
                      plan=plan, expected_version=version, **kwargs)


@pytest.fixture
def db(tmp_path):
    store = Store(str(tmp_path / "tasks.sqlite"))
    sid = store.new_session(1)["id"]
    rid = start(store, sid, START)
    return store, sid, rid, change(None, parse(START), rid, "fixed")


def test_commit_once_with_cursor_and_prevent_cross_owner_reads(db):
    store, sid, rid, state = db
    assert store.plan_context(sid, 1) is None
    with pytest.raises(StoreError) as err:
        store.plan_context(sid, 2)
    assert err.value.code == 404
    cursor = store.events(rid)[-1]["id"]

    def publish(_):
        try:
            save(store, rid, state.dump(), publications=[("assistant", {"text": "ok"})])
            return 1
        except StoreError:
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(publish, range(2))) == 1
    tail = store.events_page(rid, 1, after=cursor)
    assert [e["kind"] for e in tail["events"]] == ["assistant", "state"]
    assert tail["events"][-1]["data"]["task_version"] == 1
    assert not store.events_page(rid, 1, after=tail["next_after"])["events"]
    assert Store(store.path).plan_context(sid, 1) == state.dump()
    store.delete_session(sid, 1)
    with store.db() as conn:
        assert not conn.execute("SELECT 1 FROM task_plans").fetchone()


def test_no_promotion_on_rollback_stop_or_restart(db):
    store, sid, first, state = db
    save(store, first, state.dump())
    rid = start(store, sid, "预算改为200元")
    plan = change(state, parse("预算改为200元"), rid, "fixed").dump()
    before = store.events(rid)
    for version in (0, 2, True):
        with pytest.raises(StoreError):
            save(store, rid, plan, version)
    with pytest.raises(StoreError):
        save(store, rid, plan, 1, publications=[
            ("assistant", {"text": "never"}), ("assistant", {"text": "x" * MAX_EVENT_BYTES})])
    assert store.events(rid) == before
    assert store.task_context(sid, 1) == {"owner": first}
    assert store.plan_context(sid, 1) == state.dump()
    recovered = Store(store.path)
    assert recovered.run_status(rid, 1) == "INTERRUPTED"
    request = recovered.run_header(rid, 1)["request_id"]
    assert recovered.create_run(sid, 1, request, "预算改为200元", "local_shop") == (rid, False)
    with pytest.raises(StoreError):
        save(store, rid, plan, 1)
    again = start(recovered, sid, "预算改为200元")
    recovered.begin_stop(again)
    with pytest.raises(StoreError):
        save(recovered, again, plan, 1)
    recovered.state(again, "STOPPED")
    assert recovered.task_context(sid, 1) == {"owner": first}
    assert recovered.plan_context(sid, 1) == state.dump()


@pytest.mark.parametrize("extra", [
    {"confirmationToken": "sensitive"}, {"facts": ["price=89"]},
    {"completed": ["submit_after_sale"], "cursor": 1}, {"version": 2},
    {"task_id": "another-task"}, {"budget": True},
])
def test_reject_non_plan_fields_and_impossible_versions(db, extra):
    store, sid, rid, state = db
    with pytest.raises(StoreError):
        save(store, rid, {**state.dump(), **extra})
    assert store.run_status(rid, 1) == "RUNNING"
    assert store.plan_context(sid, 1) is None
    assert store.task_context(sid, 1) == context.empty()


def test_event_tail_cannot_be_detached_from_completed_actions(db):
    store, sid, rid, state = db
    plan = dict(state.dump(), completed=["search_first", "read_first"], cursor=2)
    save(store, rid, plan)
    assert store.plan_context(sid, 1)["completed"] == plan["completed"]
    with store.db() as conn:
        conn.execute("DELETE FROM events WHERE id=(SELECT MAX(id) FROM events WHERE run_id=?)",
                     (rid,))
    with pytest.raises(StoreError):
        store.plan_context(sid, 1)


def test_wait_is_separate_survives_reopen_and_does_not_leak_between_topics(db, monkeypatch):
    store, sid, rid, state = db
    save(store, rid, state.dump())
    now = [1000.0]
    monkeypatch.setattr("shop_agent_stack.store.time.time", lambda: now[0])
    pause = start(store, sid, "暂停任务")
    paused = change(state, parse("暂停任务"), pause, "fixed")
    save(store, pause, paused.dump(), 1)
    now[0] += 13
    store = Store(store.path)
    clarification = start(store, sid, "预算改为200元")
    assert store.events(clarification)[0]["data"]["user_wait_ms"] == 13000
    store.finish_task(clarification, 1, {}, "COMPLETED", "", expected_version=2)
    assert store.plan_context(sid, 1) == paused.dump()
    now[0] += 5
    stop = start(store, sid, "取消任务")
    assert store.events(stop)[0]["data"]["user_wait_ms"] == 5000
    cancelled = change(paused, parse("取消任务"), stop, "fixed")
    save(store, stop, cancelled.dump(), 2)
    assert store.plan_context(sid, 1)["status"] == "cancelled"
    other = start(store, sid, "另一个主题")
    assert "user_wait_ms" not in store.events(other)[0]["data"]
    store.finish_task(other, 1, {}, "COMPLETED", "")
    assert store.plan_context(sid, 1) is None


@pytest.fixture
def operation(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "business.sqlite"))
    sid = store.new_session(1)["id"]
    rid, _ = store.create_run(sid, 1, "first", "售后", "fixture")
    op = str(uuid4())
    store.emit(rid, "preview", {"id": op, "status": "PREVIEW", "policy_epoch": 3})
    store.state(rid, "WAITING_CONFIRMATION")

    async def auth(_):
        return {"memberId": 1, "executionToken": "synthetic"}

    monkeypatch.setattr(api, "identity", auth)
    monkeypatch.setattr(api, "store", store, raising=False)
    return store, rid, op


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["expired", "policy_changed"])
async def test_reconcile_expiry_and_policy_change_require_new_preview(operation, monkeypatch, flag):
    store, rid, op = operation
    store.begin_confirm(rid)
    store = Store(store.path)
    monkeypatch.setattr(api, "store", store)
    reads = []

    async def java(path, **kwargs):
        assert path.endswith("/operations/" + op) and "body" not in kwargs
        reads.append(path)
        return {"id": op, "status": "CONFIRMED", flag: True}

    monkeypatch.setattr(api, "java", java)
    run = await api.reconcile(rid, "owner")
    assert run["status"] == "STOPPED"
    assert [e["data"]["status"] for e in run["events"] if e["kind"] == "task_progress"][-1] == "reconfirm"
    with pytest.raises(StoreError):
        await api.confirm(rid, api.Confirm(operation_id=op, confirmation_token="test-private"), "owner")
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_confirm_with_recorded_write_only_queries_and_never_reuses_authority(operation, monkeypatch):
    store, rid, op = operation
    receipt = {"id": op, "status": "SUCCEEDED", "case_id": 9}
    store.emit(rid, "operation", receipt)
    paths = []

    async def java(path, **kwargs):
        paths.append(path)
        return {**receipt, "expired": True, "policy_changed": True}

    monkeypatch.setattr(api, "java", java)
    monkeypatch.setattr(api.tools, "connect", lambda *_: pytest.fail("submit"))
    run = await api.confirm(rid, api.Confirm(operation_id=op, confirmation_token="test-private"), "owner")
    assert run["status"] == "COMPLETED" and len(paths) == 1
    assert paths[0].endswith("/operations/" + op)
    assert len([e for e in run["events"] if e["kind"] == "operation"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["UNKNOWN", "wrong_id"])
async def test_unknown_or_mismatched_business_result_stays_in_review(operation, monkeypatch, result):
    store, rid, op = operation
    store.begin_confirm(rid)
    store = Store(store.path)
    monkeypatch.setattr(api, "store", store)

    async def java(path, **kwargs):
        if result == "wrong_id":
            return {"id": str(uuid4()), "status": "SUCCEEDED", "case_id": 9}
        return {"id": op, "status": result}

    monkeypatch.setattr(api, "java", java)
    run = await api.reconcile(rid, "owner")
    assert run["status"] == "UNCERTAIN"
    assert not [e for e in run["events"] if e["kind"] == "operation"]
    with pytest.raises(StoreError):
        store.begin_confirm(rid)


@pytest.mark.asyncio
async def test_late_reconcile_cannot_reopen_completed_write(operation, monkeypatch):
    store, rid, op = operation
    store.begin_confirm(rid)
    store = Store(store.path)
    monkeypatch.setattr(api, "store", store)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def java(path, **kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
            return {"id": op, "status": "PREVIEW"}
        return {"id": op, "status": "SUCCEEDED", "case_id": 9}

    monkeypatch.setattr(api, "java", java)
    pending = asyncio.create_task(api.reconcile(rid, "owner"))
    await entered.wait()
    try:
        assert (await api.reconcile(rid, "owner"))["status"] == "COMPLETED"
    finally:
        release.set()
        await pending
    assert store.run_status(rid, 1) == "COMPLETED"
    assert [e["data"]["status"] for e in store.events(rid) if e["kind"] == "state"].count("COMPLETED") == 1


def evidence(op, status):
    return dict(id=op, status=status, policy_epoch=3, expired=False, policy_changed=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["no_id", "no_expiry", "epoch", "restart"])
async def test_incomplete_or_stale_ack_cannot_trigger_submit(operation, monkeypatch, fault):
    store, rid, op = operation

    async def java(path, **kwargs):
        if path.endswith("/confirm"):
            ack = evidence(op, "CONFIRMED")
            if fault == "no_id":
                del ack["id"]
            elif fault == "no_expiry":
                del ack["expired"]
            elif fault == "epoch":
                ack["policy_epoch"] += 1
            else:
                Store(store.path)
            return ack
        return evidence(op, "PREVIEW")

    monkeypatch.setattr(api, "java", java)
    monkeypatch.setattr(api.tools, "connect", lambda *_: pytest.fail("submit"))
    run = await api.confirm(rid, api.Confirm(operation_id=op, confirmation_token="test-private"), "owner")
    assert run["status"] == "UNCERTAIN"


@pytest.mark.asyncio
@pytest.mark.parametrize("result, expected", [
    ("CANCELLED", "STOPPED"), ("SUCCEEDED", "COMPLETED"), ("CONFIRMED", "UNCERTAIN")])
async def test_cancel_reads_back_inflight_operation(operation, monkeypatch, result, expected):
    store, rid, op = operation
    calls = []

    async def java(path, **kwargs):
        calls.append(path)
        if path.endswith("/cancel"):
            return None
        return {**evidence(op, result), "case_id": 84}

    monkeypatch.setattr(api, "java", java)
    run = await api.stop(rid, "owner")
    assert run["status"] == expected
    assert len(calls) == 2 and calls[-1].endswith("/operations/" + op)
    assert len([e for e in store.events(rid) if e["kind"] == "operation"]) == int(result == "SUCCEEDED")


def test_preview_never_promotes_unfinished_snapshot(db):
    store, sid, rid, _ = db
    store.finish_task(rid, 1, {"case": 10}, "WAITING_CONFIRMATION", "")
    assert store.task_context(sid, 1) == context.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none", "lost", "revised", "expired"])
async def test_one_submit_or_read_only_reconciliation(operation, monkeypatch, fault):
    store, rid, op = operation
    paths = []
    submitted = []
    receipt = {**evidence(op, "SUCCEEDED"), "case_id": 44}
    body = api.Confirm(operation_id=op, confirmation_token="synthetic-token")

    async def java(path, **kwargs):
        paths.append(path)
        if path.endswith("/confirm"):
            assert kwargs["body"] == {"confirmationToken": "synthetic-token"}
            if fault == "revised":
                raise api.BusinessError("policy changed", 409)
            return evidence(op, "CONFIRMED")
        assert path.endswith("/operations/" + op) and "body" not in kwargs
        if len(paths) == 1:
            return evidence(op, "PREVIEW")
        if fault == "lost":
            return receipt
        return {**evidence(op, "CONFIRMED"), "policy_changed": fault == "revised",
                "expired": fault == "expired"}

    @asynccontextmanager
    async def connect(token):
        assert token == "synthetic"
        yield object()

    async def call(session, name, args):
        assert name == "submit_after_sale" and args == {"operation_id": op}
        submitted.append(op)
        if fault in ("lost", "expired"):
            raise OSError("private-error")
        return {"operation": receipt}

    monkeypatch.setattr(api, "java", java)
    monkeypatch.setattr(api.tools, "connect", connect)
    monkeypatch.setattr(api.tools, "call", call)
    result = await api.confirm(rid, body, "owner")
    if fault in ("revised", "expired"):
        assert result["status"] == "STOPPED"
        assert result["events"][-2]["data"]["status"] == "reconfirm"
        with pytest.raises(StoreError):
            await api.confirm(rid, body, "owner")
    else:
        assert result["status"] == "COMPLETED"
        assert [e["data"] for e in result["events"] if e["kind"] == "operation"] == [receipt]
        assert (await api.confirm(rid, body, "owner")) == result
    assert len(paths) == (2 if fault == "none" else 3)
    assert submitted == ([] if fault == "revised" else [op])
    assert "synthetic-token" not in str(result) and "private-error" not in str(result)
    assert store.events(rid) == result["events"]


@pytest.mark.asyncio
async def test_reconcile_cursor_rejects_old_response_even_if_status_repeats(operation, monkeypatch):
    store, rid, op = operation
    store.begin_confirm(rid)
    store = Store(store.path)
    monkeypatch.setattr(api, "store", store)
    old_cursor = store.operation_cursor(rid, 1, "UNCERTAIN")

    async def java(path, **kwargs):
        assert "body" not in kwargs
        return evidence(op, "CONFIRMED")

    monkeypatch.setattr(api, "java", java)
    assert (await api.reconcile(rid, "owner"))["status"] == "WAITING_CONFIRMATION"
    store.begin_confirm(rid)
    store = Store(store.path)
    assert store.operation_cursor(rid, 1, "UNCERTAIN") > old_cursor
    assert not store.finish_operation(rid, 1, "UNCERTAIN", old_cursor, "STOPPED", "stale")
    assert store.run_status(rid, 1) == "UNCERTAIN"


@pytest.mark.asyncio
async def test_stream_disconnect_and_resume_only_replay_committed_events(db, monkeypatch):
    import json

    store, sid, rid, state = db

    async def auth(_):
        return {"memberId": 1}

    class Request:
        async def is_disconnected(self):
            return False

    monkeypatch.setattr(api, "identity", auth)
    monkeypatch.setattr(api, "store", store, raising=False)
    stream = (await api.events(rid, Request(), 0, "owner")).body_iterator
    first = json.loads((await anext(stream)).split("data: ", 1)[1])
    await stream.aclose()
    assert store.run_status(rid, 1) == "RUNNING"
    save(store, rid, state.dump(), publications=[("assistant", {"text": "ok"})])
    before = store.events(rid)
    replay = (await api.events(rid, Request(), first["id"], "owner")).body_iterator
    tail = [json.loads(frame.split("data: ", 1)[1]) async for frame in replay]
    assert [first, *tail] == before
    assert store.events(rid) == before
    assert store.plan_context(sid, 1) == state.dump()


def test_wait_timing_survives_restart_and_replay_without_including_submission(operation, monkeypatch):
    store, rid, op = operation
    since = store.events(rid)[-1]["data"]["waiting_since"]
    now = [since + 12]
    monkeypatch.setattr("shop_agent_stack.store.time.time", lambda: now[0])
    recovered = Store(store.path)
    cursor = recovered.begin_confirm(rid)
    now[0] += 30
    recovered.finish_operation(rid, 1, "CONFIRMING", cursor, "COMPLETED", "ok",
                               operation={**evidence(op, "SUCCEEDED"), "case_id": 22})
    assert [e["data"]["user_wait_ms"] for e in recovered.events(rid)
            if "user_wait_ms" in e["data"]] == [12000]
