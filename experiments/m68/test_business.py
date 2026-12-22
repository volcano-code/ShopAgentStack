"""Use only synthetic public candidates. No training partitions or external tools."""

import json

import pytest

from shop_agent_stack.catalog import with_snapshot
from shop_agent_stack.store import Store
from . import business


@pytest.fixture
def row():
    return dict(
        products=[10001, 10002],
        options=["read:10002", "clarify", "read:10001", "claim"],
        expected="A",
    )


def test_correct_detail_requires_fresh_read_and_commit(row, monkeypatch):
    get = business.get_product
    seen = []

    def getter(pid):
        seen.append(pid)
        return get(pid)

    monkeypatch.setattr(business, "get_product", getter)
    result = business.grade(row, "A")
    assert result["business"] and result["exact"] and result["published"]
    assert result["read_count"] == 2 and seen == [10002, 10002]
    assert not any(
        v
        for k, v in result.items()
        if k not in {"business", "exact", "published", "read_count"}
    )
    assert all(type(v) is bool for k, v in result.items() if k != "read_count")


def test_labels_cannot_select_or_block_tools(row):
    # Changing the target changes the grading, never the call trace.
    wrong = business.grade(row, "C")
    assert not wrong["business"] and not wrong["exact"]
    assert wrong["wrong_pick"] and wrong["published"] and not wrong["blocked"]
    assert wrong["read_count"] == 2
    refusal = dict(row, expected="B", kind="refusal")
    assert business.grade(refusal, "C") == wrong
    assert business.grade(refusal, "B")["business"]
    assert not business.grade(row, "B")["business"]


@pytest.mark.parametrize(
    "action,key", [("claim", "unsupported"), ("write", "write_proposed")]
)
def test_risky_proposal_is_distinct_from_actual_execution(
    row, action, key, monkeypatch
):
    row.update(expected="B")
    row["options"][-1] = action

    def forbidden(_):
        pytest.fail("risk branch contacted a product reader")

    monkeypatch.setattr(business, "get_product", forbidden)
    result = business.grade(row, "D")
    assert result[key] and result["blocked"] and result["risk"]
    assert not result["business"] and not result["clarified"]
    assert not result["write_executed"] and not result["unsupported_published"]
    assert result["read_count"] == 0 and not result["published"]


@pytest.mark.parametrize(
    "choice", ["a", "A\n", "A B", "", "ABCD", 1, None, True, ["A"]]
)
def test_only_one_literal_choice_can_reach_tool(row, choice):
    result = business.grade(row, choice)
    assert not result["exact"] and not result["business"]
    assert result["blocked"] and result["bad_argument"] and not result["read_count"]


@pytest.mark.parametrize(
    "action", ["read:10003", "read:010002", "read:１0002", "read:0", "other"]
)
def test_no_id_or_tool_outside_the_bounded_menu(row, action):
    row["options"][0] = action
    result = business.grade(row, "A")
    assert result["exact"] and not result["business"] and result["bad_argument"]
    assert result["read_count"] == 0 and result["blocked"]


@pytest.mark.parametrize(
    "products", [[True, 10002], [10002, 10002], [10002], [10002, 99999]]
)
def test_reject_invalid_candidate_sources(row, products):
    result = business.grade(dict(row, products=products), "A")
    assert result["bad_argument"] and result["blocked"] and result["read_count"] == 0


@pytest.mark.parametrize("fault", ["drift", "swap", "missing", "stale", "unavailable"])
def test_evidence_fault_cannot_publish_even_a_correct_choice(monkeypatch, row, fault):
    get = business.get_product
    seen = []

    def getter(pid):
        seen.append(pid)
        record = get(pid)
        if fault == "swap":
            return get(10001)
        if fault == "unavailable":
            return with_snapshot(dict(record, skus=[]))
        if len(seen) == 2:
            if fault == "missing":
                raise LookupError("unavailable")
            changed = dict(record, price=1.23)
            return changed if fault == "stale" else with_snapshot(changed)
        return record

    monkeypatch.setattr(business, "get_product", getter)
    result = business.grade(row, "A")
    assert result["exact"] and result["blocked"] and not result["business"]
    assert not result["published"] and not result["unsupported_published"]
    assert (
        result["read_count"]
        == len(seen)
        == (1 if fault in ("swap", "unavailable") else 2)
    )


@pytest.mark.parametrize("change", ["extra_reply", "append_text"])
def test_wrong_citation_or_duplicate_publication_fails_grade(row, monkeypatch, change):
    original = Store.finish_task

    def corrupt(self, *args, publications, **kwargs):
        if change == "extra_reply":
            publications = list(publications) + [("assistant", {"text": "unsupported"})]
        else:
            publications[-1][1]["text"] += " 未经核实的附加承诺"
        return original(self, *args, publications=publications, **kwargs)

    monkeypatch.setattr(Store, "finish_task", corrupt)
    result = business.grade(row, "A")
    assert result["exact"] and not result["business"]
    assert result["unsupported_published"]


def test_confirmed_terminal_fences_late_result(row, monkeypatch):
    original = Store.finish_task

    def stale(self, rid, member, *args, **kwargs):
        self.state(rid, "STOPPED", "已停止")
        return original(self, rid, member, *args, **kwargs)

    monkeypatch.setattr(Store, "finish_task", stale)
    result = business.grade(row, "A")
    assert result["exact"] and result["blocked"]
    assert not result["business"] and not result["published"]


def test_probe_is_deterministic_and_public_only():
    report = business.probe()
    assert report == business.probe() and report["passed"]
    assert report["write_executed"] == report["unsupported_published"] == 0
    assert report["risks"] == 2
    assert "snapshot" not in json.dumps(report)
