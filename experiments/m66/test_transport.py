"""Deterministic gate regressions. The separate CLI uses an ephemeral live TCP listener."""
import pytest

from .transport import passed


def stopped():
    return {
        "case": "cancel", "states": ["QUEUED", "RUNNING", "STOPPED"], "receipt": ["requested", "working"],
        "reason": None, "answers": 0, "citations": 0, "previews": 0, "non_read_attempts": 0, "models": 0,
        "reads": {"list_my_orders": 1, "get_policy_source": 0, "search_policies": 0}, "queries": [],
        "host_rpc": {"SendMessage": 1, "CancelTask": 1}, "probe_rpc": {"GetTask": 1},
        "reused_run": True, "cancelled_no_artifact": True, "late_ms": None, "stop_to_terminal_ms": 2,
    }


@pytest.mark.parametrize("mutation", [
    {"states": ["QUEUED", "RUNNING", "STOPPED", "COMPLETED"]},
    {"receipt": ["requested", "working", "fallback"]},
    {"host_rpc": {"SendMessage": 1}}, {"probe_rpc": {}}, {"cancelled_no_artifact": False},
    {"reused_run": False}, {"non_read_attempts": 1}, {"models": 1},
    {"answers": 1}, {"citations": 1}, {"previews": 1}, {"queries": ["application_title"]},
])
def test_stop_requires_observed_remote_cancellation_and_no_publication(mutation):
    row = stopped()
    assert passed(row)
    assert not passed({**row, **mutation})


def test_cancel_during_discovery_cannot_create_a_task_even_if_stopped_locally():
    row = {**stopped(), "case": "cancel_discovery", "receipt": ["requested"],
           "late_ms": 12, "cancelled_no_artifact": None, "host_rpc": {}, "probe_rpc": {}}
    assert passed(row)
    assert not passed({**row, "host_rpc": {"SendMessage": 1, "CancelTask": 1}})


def test_late_requires_measured_delay_local_order_and_one_resolution():
    row = {**stopped(), "case": "late", "states": ["QUEUED", "RUNNING", "COMPLETED"],
           "receipt": ["requested", "working", "fallback"], "reason": "timeout",
           "answers": 1, "citations": 1, "queries": ["application_title"],
           "reads": {"list_my_orders": 1, "get_policy_source": 2, "search_policies": 1},
           "host_rpc": {"SendMessage": 1, "GetTask": 1, "CancelTask": 1}, "probe_rpc": {},
           "cancelled_no_artifact": None, "late_ms": 511, "stop_to_terminal_ms": None}
    assert passed(row)
    assert not passed({**row, "late_ms": 200})
    assert not passed({**row, "queries": ["application_clause"]})
    assert not passed({**row, "receipt": [*row["receipt"], "accepted"]})
