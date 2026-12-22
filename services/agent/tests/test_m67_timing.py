from types import SimpleNamespace
import pytest
from shop_agent_stack import observability, run_metrics
from shop_agent_stack.store import Store, StoreError


def test_commit_timer_is_scoped_and_skips_rollback(tmp_path):
    store = Store(str(tmp_path / "agent.sqlite"))
    member = 42
    sid = store.new_session(member)["id"]
    rid, _ = store.create_run(sid, member, "task", "private", "fixture")
    assert store.claim_run(rid, member)
    with run_metrics.capture_commits() as committed:
        with pytest.raises(StoreError):
            store.finish_task(rid, 77, {}, "COMPLETED", "private")
        assert not committed
        store.finish_task(rid, member, {}, "COMPLETED", "private")
        assert store.run_status(rid, member) == "COMPLETED"
    assert set(committed) == {rid}
    start, end = committed[rid]
    assert 0 < start < end
    assert "private" not in repr(committed)
    with run_metrics.capture_commits() as another:
        assert not another


def test_commit_span_never_exports_run_id_or_message():
    from contextlib import contextmanager

    seen = []

    @contextmanager
    def operation(name):
        seen.append(name)
        yield

    @observability.terminal_write
    def finish(store, rid, message):
        return 123

    with observability.Runtime(
        telemetry=SimpleNamespace(operation=operation)
    ).activate():
        assert finish(None, "private", "private") == 123
    assert seen == ["agent.persist"]
