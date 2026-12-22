"""Offline verification uses no model weights, provider or real account."""

from collections import Counter
import json
import sys
import pytest
from . import protocol as p, study


def sample(spec, i):
    model = spec["engine"] == "qwen"
    total = 100 if spec["arm"] == "poll" else 85
    return dict(
        index=i,
        case=i % 4,
        start=100 * (i // spec["concurrency"]),
        total=total,
        retries=0,
        events=10 + int(model),
        outcome="ok",
        metrics=dict(
            admission=1,
            queue=2,
            first=10,
            answer=75,
            model=30 if model else 0,
            model_queue=10 if model else 0,
            inference=15 if model else 0,
            tool=3,
            persist=1,
            commit_at=70,
            tail=total - 70,
        ),
    )


def write_proof(folder, edit=lambda trials: None, change_plan=lambda plan: None):
    from .local_model import MODEL, REVISION, WEIGHT_SHA

    meta = dict(
        model=MODEL,
        revision=REVISION,
        weight_sha256=WEIGHT_SHA,
        torch="2.0",
        transformers="5.0",
        device="cpu",
        dtype="torch.bfloat16",
        threads=2,
        interop_threads=1,
        slots=1,
        max_tokens=16,
        decode="greedy",
        thinking=False,
        warmup_requests=4,
        warmup_peak_rss_kib=1024,
    )
    plan = dict(p.frozen(), hardware=p.system(), model=meta)
    trials = [
        dict(t, rows=[sample(t, i) for i in range(t["count"])]) for t in plan["trials"]
    ]
    edit(trials)
    change_plan(plan)
    (folder / "plan.json").write_text(p.dump(plan))
    (folder / "runs.jsonl").write_text("".join(map(p.dump, trials)))
    (folder / "resources.json").write_text(
        p.dump(
            {
                "driver_peak_rss_kib": 1024,
                "drains": [
                    dict(seq=t["seq"], peak_rss_kib=1025, wait_ms=1)
                    for t in plan["trials"]
                    if t["engine"] == "qwen"
                ],
            }
        )
    )
    (folder / "manifest.json").write_text(
        p.dump({f: p.sha(folder / f) for f in study.FILES})
    )


def test_schedule_has_both_orders_and_complete_pairs():
    trials = p.schedule()
    assert len(trials) == 48 and sum(t["count"] for t in trials) == 384
    assert trials == p.schedule()
    counts = Counter(
        (t["engine"], t["concurrency"], t["repeat"], t["arm"]) for t in trials
    )
    assert set(counts.values()) == {1}
    for engine in p.ENGINES:
        starts = [t for t in trials[::2] if t["engine"] == engine]
        assert Counter(t["arm"] for t in starts) == dict(wake=6, poll=6)
        for n in p.LEVELS:
            assert {t["arm"] for t in starts if t["concurrency"] == n} == set(p.ARMS)


def test_nearest_rank_gate_and_offline_cli(tmp_path, monkeypatch, capsys):
    from tools.shop_observability import m54_report

    write_proof(tmp_path)
    summary = study.audit(tmp_path)
    assert summary["promote"] and len(summary["groups"]) == 8
    assert all(group["reduction_pct"] == 15 for group in summary["groups"])
    assert summary["groups"][0]["poll"]["throughput"] == 10
    assert study.percentiles(list(range(1, 21))) == dict(p50=10, p95=19)
    monkeypatch.setattr(sys, "argv", ["report", "paired", str(tmp_path)])
    m54_report.main()
    assert json.loads(capsys.readouterr().out) == summary


@pytest.mark.parametrize("problem", ["dropped", "slow", "throughput", "both_fail"])
def test_one_missed_gate_keeps_polling(problem, tmp_path):
    def change(trials):
        for trial in trials:
            if trial["engine"] != "fixed" or trial["concurrency"] != 1:
                continue
            row = trial["rows"][-1]
            if problem == "both_fail":
                row.update(outcome="timeout", metrics={})
            elif trial["arm"] == "wake":
                if problem == "dropped":
                    row.update(outcome="replay", metrics={})
                if problem == "slow":
                    row["total"] += 1
                    row["metrics"]["tail"] += 1
                if problem == "throughput":
                    row["start"] += 100

    write_proof(tmp_path, change)
    result = study.audit(tmp_path)
    assert not result["promote"]
    assert sum(g["pass"] for g in result["groups"]) == 7


@pytest.mark.parametrize(
    "edit",
    [
        lambda t: t.pop(),
        lambda t: t.reverse(),
        lambda t: t[0]["rows"].pop(),
        lambda t: t[0]["rows"][0].update(case=1),
        lambda t: t[0]["rows"][0].update(events=9),
        lambda t: t[0]["rows"][0].update(prompt="private"),
        lambda t: t[0]["rows"][0]["metrics"].update(answer=5),
        lambda t: t[0]["rows"][0]["metrics"].update(tail=9),
        lambda t: t[0]["rows"][0]["metrics"].update(queue=-2),
        lambda t: t[0]["rows"][0]["metrics"].update(inference=1),
        lambda t: t[-1]["rows"][0]["metrics"].update(model_queue=200),
        lambda t: t[-1]["rows"][0]["metrics"].update(inference=0),
    ],
)
def test_audit_rejects_bad_trace_even_after_rehash(tmp_path, edit):
    write_proof(tmp_path, edit)
    with pytest.raises(ValueError):
        study.audit(tmp_path)


def test_rejects_plan_drift_or_changed_data(tmp_path):
    write_proof(tmp_path, change_plan=lambda x: x.update(history=2))
    with pytest.raises(ValueError):
        study.audit(tmp_path)
    write_proof(tmp_path)
    with (tmp_path / "runs.jsonl").open("a") as handle:
        handle.write("\n")
    with pytest.raises(ValueError):
        study.audit(tmp_path)


def test_uds_agent_mcp_sse_real_flow_without_model(tmp_path):
    import asyncio
    from .driver import run

    results = []
    spec = dict(seq=1, engine="fixed", concurrency=4, count=4, arm="wake")
    asyncio.run(run([spec], tmp_path, lambda t, rows: results.extend(rows)))
    assert len(results) == 4
    for i, row in enumerate(results):
        assert row["outcome"] == "ok"
        study.validate_row(row, spec, i)


def test_require_worker_idle_after_every_local_trial(tmp_path):
    write_proof(tmp_path)
    path = tmp_path / "resources.json"
    data = json.loads(path.read_text())
    data["drains"].pop()
    path.write_text(p.dump(data))
    (tmp_path / "manifest.json").write_text(
        p.dump({f: p.sha(tmp_path / f) for f in study.FILES})
    )
    with pytest.raises(ValueError, match="drain"):
        study.audit(tmp_path)


def test_timeout_cannot_hide_behind_fast_successes(tmp_path):
    def edit(trials):
        for t in trials:
            if t["engine"] == "qwen" and t["arm"] == "wake":
                t["rows"][-1].update(outcome="timeout", metrics={}, total=30_000)

    write_proof(tmp_path, edit)
    report = study.audit(tmp_path)
    assert not report["promote"]
    for group in report["groups"]:
        a = group["wake"]
        if group["engine"] == "qwen":
            assert a["all_attempts_ms"]["p95"] == 30_000
            assert a["latency"]["total"]["p95"] == 85
            assert a["throughput_with_drain"] < a["throughput"]
        else:
            assert a["throughput_with_drain"] == pytest.approx(a["throughput"])
