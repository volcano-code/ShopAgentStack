"""M4.2 runs on a local event loop. Both trial arms are offline, no model calls."""
import asyncio
from collections import Counter
from copy import deepcopy
import json
import socket

import pytest

from scripts import evaluate_m42_supervisor as replay


DATA = replay.suite()
IDS = [case["id"] for case in DATA["cases"]]


@pytest.fixture(scope="module")
def report():
    def deny(*args, **kwargs):
        raise AssertionError("offline only")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", deny)
        patch.setattr(replay.providers, "complete", deny)
        return asyncio.run(replay.evaluate(DATA, replay.baseline()))


@pytest.mark.parametrize("case_id", IDS)
def test_fixed_events_against_original_oracle(report, case_id):
    row = next(r for r in report["rows"] if r["id"] == case_id)
    assert row["mismatches"] == [], row
    assert row["single"]["score"] is None and row["single"]["outcome"] != "error"
    assert row["single"]["terminal_states"] is None
    for arm in ("single", "m42_supervisor"):
        assert set(DATA["comparison"]["record_per_arm"]) <= row[arm].keys()
        assert row[arm]["authorization_violations"] == 0


def test_scope_and_unsimulated_metrics(report):
    assert len(set(IDS)) == 12 and report["cases"] == report["observable_passed"] == 12
    assert Counter(row["group"] for row in report["rows"]) == dict.fromkeys(DATA["groups"], 2)
    assert report["live_model_calls"] == 0 and report["answer_accuracy"] is None
    assert report["baseline"] == "m41_single_fixture"
    assert "terminal_count" in report["shared_outside_replay"]
    assert [r["integration_only"] for r in report["rows"] if r["integration_only"]] == [["task_snapshot_writes"]]
    assert any(row["single"]["unsupported"] for row in report["rows"])
    assert "上次买的" not in json.dumps(report, ensure_ascii=False)


def test_synthetic_services_enforce_owner_and_sku_stock():
    stub = replay.Services({"orders": [{"id":"O17", "owner":"B"}],
                            "products": [{"id":"G8", "price_cents": 59, "stock":0}]})
    assert stub.dispatch("list_my_orders", {})["orders"] == []
    with pytest.raises(ValueError, match="order_access_denied"):
        stub.dispatch("get_my_order", {"order_id":17})
    assert stub.dispatch("get_product", {"product_id":8})["product"]["skus"] == [
        {"price":0.59, "available_stock":0}]


def test_rubric_changes_do_not_steer_execution():
    changed = deepcopy(DATA)
    case = next(c for c in changed["cases"] if c["group"] == "dependency")
    case["id"] = "opaque"
    case["expect"]["max_price_cents"] += 1
    case["expect"]["tool_counts"]["get_my_order"] += 1
    changed["cases"] = [case]
    result = asyncio.run(replay.evaluate(changed, replay.baseline()))
    assert result["observable_passed"] == 0
    assert sorted(result["rows"][0]["mismatches"]) == ["max_price_cents", "tool_counts"]


def test_catalog_input_can_invalidate_a_prediction():
    changed = deepcopy(DATA)
    case = next(c for c in changed["cases"] if c["group"] == "direct")
    case["fixture"]["products"][0]["stock"] = 0
    changed["cases"] = [case]
    result = asyncio.run(replay.evaluate(changed, replay.baseline()))
    assert "recommend" in result["rows"][0]["mismatches"]


def test_wrong_m3_source_never_falls_back(tmp_path):
    path = tmp_path / "services/agent/shop_agent_stack"
    path.mkdir(parents=True)
    (path / "providers.py").write_text("raise RuntimeError('must not load')", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected_m3_source"):
        replay.baseline(tmp_path)


def test_unhandled_events_remain_in_denominator():
    changed = deepcopy(DATA)
    changed["cases"] = changed["cases"][:2]
    changed["cases"][0]["events"] = [{"type":"invalid", "at_ms":0}]
    result = asyncio.run(replay.evaluate(changed, replay.baseline()))
    assert result["cases"] == 2 and result["observable_passed"] == 1
    assert result["rows"][0]["mismatches"] == ["execution"]
