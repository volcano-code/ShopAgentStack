"""A committed read-only task may be resumed, never a Java mutation."""

from dataclasses import replace
import sqlite3
import pytest

from shop_agent_stack.run_lease import LeasedStore, LostLease
from shop_agent_stack.store import Store, StoreError


@pytest.fixture
def job(tmp_path, monkeypatch):
    now = [50_000]
    monkeypatch.setattr(LeasedStore, "_now_ms", staticmethod(lambda: now[0]))
    store = LeasedStore(tmp_path / "shared.sqlite")
    sid = store.new_session(1)["id"]
    rid, _ = store.create_run(sid, 1, "request", "查商品", "fixture")
    return store, sid, rid, now


def test_expiry_is_exclusive_and_reuse_of_worker_name_does_not_bypass_fencing(job):
    store, sid, rid, now = job
    token = store.claim(rid, 1, "worker", ttl_ms=100)
    now[0] += 80
    store.renew(token, ttl_ms=100)
    other = LeasedStore(store.path)
    assert other.run_status(rid, 1) == "RUNNING"
    now[0] += 99
    assert other.claim(rid, 1, "worker") is None
    now[0] += 1
    with pytest.raises(LostLease):
        store.renew(token)
    with pytest.raises(LostLease):
        store.publish_once(token, 1, "status", {"message": "stale"})
    successor = other.claim(rid, 1, "worker")
    assert (token.version, successor.version) == (1, 2)
    for invalid in (token, replace(successor, worker="wrong")):
        with pytest.raises(LostLease):
            store.complete(invalid, "stale", {})
        with pytest.raises(LostLease):
            store.fail(invalid)
        with pytest.raises(LostLease):
            store.renew(invalid)
    other.complete(successor, "ok", {"step": 2})
    assert store.run_status(rid, 1) == "COMPLETED"
    assert store.task_context(sid, 1) == {"step": 2}
    assert store.claim(rid, 1, "worker") is None
    with pytest.raises(LostLease):
        other.complete(successor, "duplicate", {})
    assert [e["kind"] for e in store.events(rid)] == ["state", "state", "assistant", "state"]


def test_stable_sequence_and_owner_scoped_replay(job):
    store, sid, rid, now = job
    with pytest.raises(StoreError) as exc:
        store.claim(rid, 2, "worker")
    assert exc.value.code == 404
    token = store.claim(rid, 1, "first", ttl_ms=100)
    with pytest.raises(StoreError):
        store.publish_once(replace(token, member=2), 1, "status", {})
    event = store.publish_once(token, 1, "status", {"a": 1, "b": "ok"})
    now[0] += 101
    new = store.claim(rid, 1, "second")
    assert store.publish_once(new, 1, "status", {"b": "ok", "a": 1}) == event
    for seq, kind, payload in (
        (1, "tool", {"a": 1, "b": "ok"}), (1, "status", {"a": True, "b": "ok"}),
        (3, "status", {}), (True, "status", {}), (2, "operation", {}), (2, "preview", {}),
        (2, "state", {"status": "COMPLETED"}), (2, "assistant", {"text": "too early"}),
    ):
        with pytest.raises(StoreError):
            store.publish_once(new, seq, kind, payload)
    store.publish_once(new, 2, "tool", {"name": "get_product"})
    with pytest.raises(StoreError):
        store.events_page(rid, 2, after=event)
    assert [e["kind"] for e in store.events_page(rid, 1, after=event)["events"]] == ["tool"]
    store.fail(new)
    assert store.run_status(rid, 1) == "FAILED"
    store.delete_session(sid, 1)
    with store.db() as db:
        for table in ("run_leases", "run_publications", "events"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("ttl", [True, 0, -1, 1.5, 3_600_001, float("inf")])
def test_invalid_lease_duration_does_not_claim(job, ttl):
    store, _, rid, _ = job
    with pytest.raises(StoreError):
        store.claim(rid, 1, "worker", ttl_ms=ttl)
    assert store.run_status(rid, 1) == "QUEUED"


def test_no_mixed_startup_or_unfenced_writes(job, tmp_path):
    store, _, rid, _ = job
    single = Store(tmp_path / "single.sqlite")
    with pytest.raises(StoreError):
        LeasedStore(single.path)
    with pytest.raises(StoreError):
        Store(store.path)
    for method in ("begin_confirm", "begin_stop", "close_abandoned_run", "fail_unstarted",
                   "finish_task", "claim_run", "state", "emit", "finish_operation"):
        with pytest.raises(StoreError):
            getattr(store, method)(rid)
    assert store.run_status(rid, 1) == "QUEUED"
    assert LeasedStore(store.path).claim(rid, 1, "ok").version == 1


def test_expiry_before_commit_rolls_back_answer_and_snapshot(job, monkeypatch):
    store, sid, rid, now = job
    token = store.claim(rid, 1, "first", ttl_ms=10)
    initial = store.task_context(sid, 1)
    original = store._event

    def delay(*args):
        event = original(*args)
        now[0] += 10
        return event

    monkeypatch.setattr(store, "_event", delay)
    with pytest.raises(LostLease):
        store.complete(token, "uncommitted", {"step": 1})
    assert store.run_status(rid, 1) == "RUNNING"
    assert store.task_context(sid, 1) == initial
    assert len(store.events(rid)) == 2
    assert store.claim(rid, 1, "second").version == 2


def test_simultaneous_empty_file_bootstrap_and_identical_retries(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(2, timeout=10)

    def open_store(_):
        ready.wait()
        return LeasedStore(tmp_path / "new.sqlite")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(open_store, range(2))
        sid = first.new_session(1)["id"]
        rid, _ = second.create_run(sid, 1, "request", "查商品", "fixture")
        worker = first.claim(rid, 1, "worker")

        def publish(store):
            ready.wait()
            return store.publish_once(worker, 1, "status", {"step": 1})

        assert len(set(pool.map(publish, [first, second]))) == 1
        assert len(first.events(rid)) == 3


@pytest.mark.parametrize("code", [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY])
def test_only_transient_startup_errors_retry(tmp_path, monkeypatch, code):
    attempts = []
    original = Store.__init__

    def initial_failure(self, path):
        attempts.append(path)
        if len(attempts) == 1:
            error = sqlite3.OperationalError("injected")
            error.sqlite_errorcode = code
            raise error
        original(self, path)

    monkeypatch.setattr(Store, "__init__", initial_failure)
    if code == sqlite3.SQLITE_READONLY:
        with pytest.raises(sqlite3.OperationalError):
            LeasedStore(tmp_path / "locked.sqlite")
        assert len(attempts) == 1
    else:
        LeasedStore(tmp_path / "locked.sqlite")
        assert len(attempts) == 2
