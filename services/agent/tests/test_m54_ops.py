import asyncio
import pytest
from shop_agent_stack import run_metrics as metrics


def test_timing_drops_raw_labels_and_isolates_runs():
    with metrics.measure({"id": "a", "provider": "fixture"}, None, queue_ms=5):
        with metrics.stage("tool"):
            pass
        with pytest.raises(ValueError):
            with metrics.stage("private order number"):
                pass
        assert metrics.annotate("other", "state", {"status": "COMPLETED"}) == {"status": "COMPLETED"}
        ops = metrics.annotate("a", "state", {"status": "COMPLETED"})["ops"]
        assert ops["queue"] == 5 and ops["tool"] >= 0
        assert set(ops) == {"queue", "tool", "model", "planning", "retrieval"}
    assert "ops" not in metrics.annotate("a", "state", {"status": "COMPLETED"})


def test_wake_does_not_cancel_worker_and_timeout_is_bounded(monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_SSE_WAKE", "true")
    from shop_agent_stack.app import wait_for_progress

    async def run():
        gate = asyncio.Event()
        worker = asyncio.create_task(gate.wait())
        try:
            await wait_for_progress(worker, 0.001)
            assert not worker.done()
            waiter = asyncio.create_task(wait_for_progress(worker, 5))
            await asyncio.sleep(0)
            gate.set()
            await asyncio.wait_for(waiter, 0.2)
            assert worker.result() is True
        finally:
            worker.cancel()

    asyncio.run(run())


def test_disconnected_listener_does_not_cancel_worker(monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_SSE_WAKE", "true")
    from shop_agent_stack.app import wait_for_progress

    async def run():
        worker = asyncio.create_task(asyncio.sleep(1))
        listener = asyncio.create_task(wait_for_progress(worker, 2))
        await asyncio.sleep(0)
        listener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listener
        assert not worker.done()
        worker.cancel()

    asyncio.run(run())


def test_original_polling_remains_default(monkeypatch):
    from shop_agent_stack.app import wait_for_progress

    monkeypatch.delenv("SHOP_AGENT_STACK_SSE_WAKE", raising=False)

    async def run():
        completed = asyncio.create_task(asyncio.sleep(0))
        await completed
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(wait_for_progress(completed, 5), 0.02)

    asyncio.run(run())


def test_retrieval_degradation_counts_without_query_or_backend_details():
    from shop_agent_stack.observability import observe_tool

    @observe_tool
    async def read(session, name, arguments):
        return {"retrieval": {"method": "BM25", "degraded": True, "reason": "PRIVATE"}}

    with metrics.measure({"id": "r", "provider": "fixture"}, None):
        asyncio.run(read(None, "search_policies", {"query": "PRIVATE"}))
        asyncio.run(read(None, "get_product", {"id": "PRIVATE"}))
        end = metrics.annotate("r", "state", {"status": "COMPLETED"})
        assert end["retrieval_fallbacks"] == 1
        assert "PRIVATE" not in str(end)
