import json
import pytest


def test_projection_never_keeps_raw_data_or_unbounded_dimensions():
    from tools.shop_observability.m54 import observe

    events = [
        dict(id=1, kind="usage", data=dict(usage_known=False, secret="PRIVATE", reported_tokens=51)),
        dict(id=2, kind="delegation", data=dict(state="fallback", reason="PRIVATE")),
        dict(
            id=3,
            kind="state",
            data=dict(
                status="COMPLETED",
                text="PRIVATE",
                order_id=88888,
                trace_id="PRIVATE",
                run_ms=12,
                ops={"queue": 3, "tool": 7, "model": 0, "PRIVATE": 88888},
            ),
        ),
    ]
    row = observe(events, first=8, total=18)
    assert "PRIVATE" not in json.dumps(row) and "88888" not in json.dumps(row)
    assert row["unknown"] == 1 and row["fallback"] == 1 and row["tool"] == 7 and row["queue"] == 3
    assert row["result"] == "completed"


@pytest.mark.parametrize(
    "status,outcome",
    [
        ("STOPPED", "cancelled"),
        ("FAILED", "failed"),
        ("INTERRUPTED", "interrupted"),
        ("WAITING_CONFIRMATION", "invalid"),
    ],
)
def test_state_is_not_credited_as_completion(status, outcome):
    from tools.shop_observability.m54 import observe

    assert observe([dict(id=1, kind="state", data={"status": status})], first=1, total=5)["result"] == outcome


def test_terminal_must_be_unique_and_ids_monotonic():
    from tools.shop_observability.m54 import observe

    e = dict(id=3, kind="state", data={"status": "COMPLETED"})
    for events in [[], [e, e], [e, dict(e, id=4)], [dict(e, id=4, kind="tool"), e]]:
        assert observe(events, first=3, total=12)["result"] == "invalid"


def test_admission_and_end_to_end_denominators_are_separate():
    from tools.shop_observability.m54 import observe, failure, summary

    one = observe([dict(id=3, kind="state", data={"status": "COMPLETED"})], first=2, total=4)
    s = summary(
        [one, failure("rejected", 1, False), failure("timeout", 100, True), failure("transport", 1, False)],
        seconds=10,
    )
    assert (s["accepted"], s["submitted"], s["completion"], s["throughput"]) == (2, 4, 0.5, 0.1)
    assert s["latency"]["total"]["p95"] == pytest.approx(95.2)
    assert s["latency"]["queue"]["p95"] is None
    assert s["outcomes"]["rejected"] == 1


def test_release_gate_counts_rejections_and_refuses_incomplete_measurement():
    from tools.shop_observability.m54 import gate, summary, observe, failure

    def batch(n, r, ms):
        row = observe([dict(id=1, kind="state", data={"status": "COMPLETED"})], first=20, total=ms)
        stats = summary([row] * 40 + [failure("rejected", 5, False)], seconds=300)
        return dict(
            version=1,
            concurrency=n,
            repeat=r,
            smoke=False,
            strategy="plan_execute",
            warmup=dict(stats, seconds=60, throughput=40 / 60),
            measured=stats,
        )

    baseline = [batch(4, r, 100) for r in [1, 2, 3]]
    current = [batch(n, r, 80) for n in [1, 4, 8, 16] for r in [1, 2, 3]]
    result = gate(baseline, current, active_after_60s=0)
    assert result["qualified"] and result["optimized"]
    assert result["reduction"] == pytest.approx(0.20)
    for rows in [
        current[1:],
        current + [current[0]],
        [dict(current[0], smoke=True)] + current[1:],
        [dict(current[0], strategy="react")] + current[1:],
    ]:
        with pytest.raises(ValueError):
            gate(baseline, rows, active_after_60s=0)
    assert not gate(baseline, current, active_after_60s=1)["qualified"]
    assert not gate(baseline, current, active_after_60s=None)["qualified"]
    current[3]["measured"]["duplicate"] = 1
    assert not gate(baseline, current, active_after_60s=0)["qualified"]


def test_strict_ledger_readback_detects_added_business_rows():
    from tools.shop_e2e.m54_refund import confirmed

    assert confirmed(dict(ack=1, ready=0, pending=0, parked=0), dict(ack=2, ready=0, pending=0, parked=0))
    for metric in ["ack", "pending", "ready", "parked"]:
        before = dict(ack=1, ready=0, pending=0, parked=0)
        after = dict(before, ack=2)
        after[metric] += 1
        assert not confirmed(before, after)


def test_dashboard_projection_is_numeric_and_omits_raw_customer_fields():
    from tools.shop_observability.m54 import observe, summary
    from tools.shop_observability.m54_report import public_row

    row = observe([dict(id=1, kind="state", data={"status": "COMPLETED"})], first=8, total=15)
    metrics = summary([row], seconds=300)
    trial = dict(measured=metrics, concurrency=4, repeat=1, username="PRIVATE")
    metrics["latency"]["raw"] = "PRIVATE"
    assert "PRIVATE" not in json.dumps(public_row(trial))
    metrics["latency"]["queue"]["p95"] = "PRIVATE"
    with pytest.raises(ValueError):
        public_row(trial)


def test_combined_fallback_counts_do_not_duplicate_a2a():
    from tools.shop_observability.m54 import observe

    events = [
        dict(id=2, kind="delegation", data={"state": "fallback"}),
        dict(id=3, kind="state", data={"status": "COMPLETED", "retrieval_fallbacks": 2}),
    ]
    assert observe(events, first=5, total=60)["fallback"] == 3
