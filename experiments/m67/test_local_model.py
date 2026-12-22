import asyncio

import pytest

from shop_agent_stack import local_shop, local_planner, product_recall
from . import local_model


def test_public_menus_match_production_wire_contract(monkeypatch, tmp_path):
    for flag in (
        "LOCAL_PLANNER",
        "LOCAL_SHOPPING",
        "ENABLE_TEST_PROVIDER",
        "PRODUCT_RECALL",
    ):
        monkeypatch.setenv(f"SHOP_AGENT_STACK_{flag}", "true")
    monkeypatch.setattr(product_recall, "SOCKET", str(tmp_path / "products.sock"))
    seen = []

    async def request(data):
        seen.append(data)
        return local_model.result("A", 80, 2, True)

    monkeypatch.setattr(local_planner, "request", request)
    for i, (hint, indices) in enumerate(local_model.MENUS):
        assert hint in product_recall.TITLES[indices[i]]
        slate = product_recall.Slate((((hint,), indices),))
        asyncio.run(local_shop.complete(slate, [], 16))
    assert seen == local_model.bodies()


def test_serial_inference_metadata_and_no_fallback():
    data = local_model.bodies()[0]
    calls = []

    def infer(body):
        calls.append(body)
        return local_model.result("D", 80, 2, True)

    runner = local_model.serial(infer)
    for invalid in (
        dict(data, max_tokens=8),
        dict(
            data, messages=[data["messages"][0], {"role": "user", "content": "other"}]
        ),
        dict(data, credentials="forbidden"),
    ):
        with pytest.raises(ValueError):
            runner(invalid)
    body = runner(data)
    assert calls == [data]
    assert body["choices"][0]["message"]["content"] == "D"
    assert body["usage"] == dict(prompt_tokens=80, completion_tokens=2, total_tokens=82)
    assert set(body["timing"]) == {"queue_ms", "infer_ms"}
    assert all(value >= 0 for value in body["timing"].values())
    assert (
        local_model.result("A", 80, 16, False)["choices"][0]["finish_reason"]
        == "length"
    )


def test_private_paths_only(tmp_path):
    sock = tmp_path / "model.sock"
    info = tmp_path / "metadata.json"
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        local_model.check_paths(sock, info)
    tmp_path.chmod(0o700)
    local_model.check_paths(sock, info)
    info.write_text("keep")
    with pytest.raises(ValueError):
        local_model.check_paths(sock, info)
    assert info.read_text() == "keep"


def test_queue_and_inference_times_are_disjoint(monkeypatch):
    ticks = iter((10_000_000, 14_000_000, 23_000_000))
    monkeypatch.setattr(local_model, "monotonic_ns", lambda: next(ticks))
    runner = local_model.serial(lambda _: local_model.result("A", 100, 2, True))
    assert runner(local_model.bodies()[0])["timing"] == {
        "queue_ms": 4.0,
        "infer_ms": 9.0,
    }


def test_model_failure_propagates_to_transport():
    def fail(_):
        raise RuntimeError("model unavailable")

    runner = local_model.serial(fail)
    with pytest.raises(RuntimeError, match="model unavailable"):
        runner(local_model.bodies()[0])


def test_idle_covers_waiting_disconnected_and_unparsed_connections(tmp_path):
    import socket
    import threading
    import time

    import httpx

    started = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    workers = []

    def infer(data):
        i = len(workers)
        workers.append(threading.get_ident())
        started[i].set()
        assert release[i].wait(5)
        return local_model.result("A", 100, 2, True)

    path = str(tmp_path / "m.sock")
    with local_model.Worker(path, local_model.ModelHandler) as server:
        server.generate = local_model.serial(infer)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            with httpx.Client(
                transport=httpx.HTTPTransport(uds=path),
                base_url="http://localhost",
                trust_env=False,
            ) as client:

                def idle():
                    status = client.get("/idle").json()
                    assert status["peak_rss_kib"] > 0
                    return status["idle"]

                assert idle() is True
                with socket.socket(socket.AF_UNIX) as partial:
                    partial.connect(path)
                    partial.sendall(b"POST /v1/chat/completions")
                    assert idle() is False
                for _ in range(2):
                    with pytest.raises(httpx.ReadTimeout):
                        client.post(
                            "/v1/chat/completions",
                            json=local_model.bodies()[0],
                            timeout=0.05,
                        )
                assert started[0].wait(1)
                assert not started[1].is_set()
                assert idle() is False
                release[0].set()
                assert started[1].wait(1)
                assert idle() is False
                release[1].set()
                deadline = time.monotonic() + 2
                while not idle():
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                assert len(workers) == 2 and workers[0] == workers[1]
        finally:
            for event in release:
                event.set()
            server.shutdown()
            thread.join()
