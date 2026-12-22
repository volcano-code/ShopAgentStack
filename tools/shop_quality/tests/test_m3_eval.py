"""No live HTTP, provider or MySQL calls. Use only local, synthetic event records."""
import json
from uuid import uuid4

import pytest

from tools.shop_quality import m21_real_service as probe, m3_budget as budget
from tools.shop_quality import m3_eval as cli, m3_reports as reports, m3_tasks as tasks

OPT_IN = {"SHOP_AGENT_STACK_M21_BEARER": "Bearer fake-no-real-credential",
          "SHOP_AGENT_STACK_M21_PAID_OPT_IN": probe.CONSENT}


class Offline:
    def __init__(self, *, mode="normal"):
        self.mode = mode
        self.requests = []
        self.names = ["search_products"]
        self.route = "model"
        self.status = "COMPLETED"

    def call(self, method, path, body=None):
        self.requests.append((method, path))
        if path == "/providers":
            return [{"id": "deepseek", "model": "deepseek-flash", "test": False, "configured": True}]
        if path == "/sessions":
            return [] if method == "GET" else {"id": str(uuid4())}
        if method == "POST" and path.endswith("/runs"):
            msg = body["message"]
            if "生成一份" in msg:
                assert "123456789" in msg
                self.status = "WAITING_CONFIRMATION"
                self.names = ["preview_after_sale"]
            if self.mode == "compare":
                self.names = ["compare_products", "get_product"]
            if self.mode == "deterministic":
                self.route = "deterministic"
                self.names = ["search_policies", "get_policy_source"]
            if self.mode == "timeout":
                self.status = "FAILED"
            if self.mode == "unknown_tool":
                self.names = ["unknown"]
            self.rid = str(uuid4())
            return {"id": self.rid}
        if path.endswith("?summary_only=true"):
            return {"id": self.rid, "events": [], "events_complete": False, "status": self.status}
        if "/events/page?" in path:
            events = []

            def add(kind, **data):
                events.append({"id": len(events)+1, "kind": kind, "data": data})
            add("status", skill="policy_verification", route=self.route, other="PRIVATE")
            add("context", history_messages=3, dropped_messages=2, secret="PRIVATE")
            for name in self.names:
                add("tool", name=name, status="started", inputs={"private": "PRIVATE"})
            if self.status == "WAITING_CONFIRMATION":
                add("preview", confirmationToken="PRIVATE", order_id=123456789)
            elif self.mode == "unexpected":
                add("operation", id="PRIVATE")
            add("assistant", text="PRIVATE [G10001] [G10002]")
            add("state", status=self.status, run_ms=412, first_text_ms=410)
            return {"events": events, "next_after": len(events), "has_more": False}
        if path.endswith("/usage"):
            unknown = self.mode == "missing"
            count = 0 if self.route == "deterministic" else 2
            return {"call_attempts": count, "total_tokens": None if unknown or not count else 850,
                    "usage_reported_calls": count - int(unknown), "complete": not unknown,
                    "usage_unknown_calls": int(unknown), "estimated_cost": None,
                    "reported_token_sum": 850 if count else 0}
        pytest.fail(f"Unexpected HTTP method or endpoint {method} {path}")


def args(tmp_path, *, batch=1, arm="baseline", split="dev"):
    phase = "baseline" if arm == "baseline" else "final" if split == "frozen" else "dev"
    source = "a" * 40 if arm == "baseline" else "b" * 64
    return ["run", "--batch", str(batch), "--arm", arm, "--phase", phase,
            "--split", split, "--source", source, "--order-id", "123456789",
            "--endpoint", "http://127.0.0.1:18030/api/agent", "--execute-live",
            "--isolated-ack", "I_VERIFIED_A_DISPOSABLE_STACK", "--consent", probe.CONSENT,
            "--nonthinking-ack", "--ledger", str(tmp_path/"cost.sqlite"), "--out",
            str(tmp_path/f"{arm}-{split}-{batch}.json")]


def run(tmp_path, monkeypatch, fake, *, rc=0, **kwargs):
    monkeypatch.setattr(probe, "LoopbackAgent", lambda *_: fake)
    flags = args(tmp_path, **kwargs)
    if kwargs.get("split") == "frozen":
        flags.insert(1, "--frozen-ack")
    assert cli.main(flags, env=OPT_IN) == rc
    path = cli.Path(flags[-1])
    contents = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert all(s not in contents for s in ("Bearer", "123456789", "PRIVATE", "玻璃", "confirmationToken"))
    return json.loads(contents)


@pytest.mark.parametrize("split,scenarios,turns", [("dev", 30, 34), ("frozen", 10, 12)])
def test_preflight(tmp_path, capsys, monkeypatch, split, scenarios, turns):
    monkeypatch.setattr(probe, "LoopbackAgent", lambda *_: pytest.fail("unexpected traffic"))
    assert cli.main(["preflight", "--split", split]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["network_called"] is data["paid_model_called"] is False
    assert sum(b["turn_count"] for b in data["batches"]) == turns
    assert sum(len(b["case_ids"]) for b in data["batches"]) == scenarios
    assert all(b["max_possible_model_attempts"] == b["turn_count"] * 8 <= 48
               and len(b["case_ids"]) <= 3 for b in data["batches"])
    assert all("cases" not in b for b in data["batches"])


def test_dataset_rejects_drift(tmp_path):
    raw = (tasks.DATA / "m3-tasks.json").read_bytes()
    (tmp_path / "m3-manifest.json").write_bytes((tasks.DATA / "m3-manifest.json").read_bytes())
    (tmp_path / "m3-tasks.json").write_bytes(raw.replace(b'"d01"', b'"d55"'))
    with pytest.raises(probe.ProbeError):
        tasks.batches("dev", directory=tmp_path)


def test_no_live_without_all_consents_and_order(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "LoopbackAgent", lambda *_: pytest.fail("unexpected traffic"))
    for flag in ("--nonthinking-ack", "--execute-live"):
        flags = args(tmp_path)
        flags.remove(flag)
        assert cli.main(flags, env=OPT_IN) == 2
    assert cli.main(args(tmp_path), env={}) == 2
    assert cli.main(args(tmp_path, split="frozen"), env=OPT_IN) == 2
    flags = args(tmp_path, batch=10)
    del flags[flags.index("--order-id"):flags.index("--order-id")+2]
    assert cli.main(flags, env=OPT_IN) == 2
    assert list(tmp_path.iterdir()) == []


def test_diagnostics_only_allowlisted_values(tmp_path, monkeypatch):
    obs = run(tmp_path, monkeypatch, Offline(mode="compare"))
    row = obs["rows"][0]
    assert row["tool_started"] == ["compare_products", "get_product"]
    assert row["diagnostics"]["context"] == {"history_messages": 3, "dropped_messages": 2}
    assert row["diagnostics"]["first_text_ms"] == 410
    assert row["estimate_cny"] == 0.0068


def test_zero_usage_only_for_deterministic(tmp_path, monkeypatch):
    obs = run(tmp_path, monkeypatch, Offline(mode="deterministic"))
    assert reports.report([obs])["estimate_cny"] == 0
    assert obs["rows"][0]["tool_started"] == ["search_policies", "get_policy_source"]
    with pytest.raises(probe.ProbeError):
        cli.record_usage({"model_call_attempts": 0, "provider_reported_tokens": None},
                         {"diagnostics": {"route": "model"}},
                         {"complete": True, "usage_unknown_calls": 0, "reported_token_sum": 0})


@pytest.mark.parametrize("mode", ["missing", "unknown_tool"])
def test_missing_cost_blocks_current_and_later_batches(tmp_path, monkeypatch, mode):
    fake = Offline(mode=mode)
    obs = run(tmp_path, monkeypatch, fake, rc=2)
    assert obs["budget"]["state"] == "unknown"
    assert reports.report([obs])["estimate_cny"] is None
    assert sum(path.endswith("/runs") for _, path in fake.requests) == 1
    monkeypatch.setattr(probe, "LoopbackAgent", lambda *_: pytest.fail("unexpected traffic"))
    assert cli.main(args(tmp_path, batch=2), env=OPT_IN) == 2


def test_budget_atomic_multi_phase(tmp_path):
    path = tmp_path / "ledger.sqlite"
    for phase, batches in (("baseline", 4), ("dev", 6), ("final", 6), ("exceptions", 1)):
        for i in range(batches):
            ticket = budget.reserve(path, phase, 6)
            with pytest.raises(probe.ProbeError):
                budget.reserve(path, "probe", 1)
            receipt = budget.settle(path, ticket, 600000)
            with pytest.raises(probe.ProbeError):
                budget.settle(path, ticket, 0)
        with pytest.raises(probe.ProbeError):
            budget.reserve(path, phase, 6)
    assert receipt["new_batches_stopped"]
    assert receipt["total_including_reservations_cny"] == 81.6
    with pytest.raises(probe.ProbeError):
        budget.reserve(path, "probe", 1)


def test_pending_preview_requires_mysql_supplied_readback(tmp_path, monkeypatch):
    fake = Offline()
    obs = run(tmp_path, monkeypatch, fake, arm="candidate", split="frozen", batch=4)
    assert not any(path.endswith(("/confirm", "/reconcile", "/stop")) for _, path in fake.requests)
    unreviewed = reports.report([obs])
    assert unreviewed["contract"]["rate"] == 1 and unreviewed["task_success"]["rate"] is None
    review = reports.template([obs])
    review["reviewer"] = "r-01"
    review["rows"][0].update(answer_correct=True, citation_support=True, reason="none")
    assert reports.report([obs], review)["task_success"]["rate"] is None
    before = dict(sales=0, ledger=0, consumed=0, order_status=1, paid_cents=2900, previews=0)
    audit = {"schema": "m3-mysql/v1", "batches": [{"budget_ticket": obs["budget_ticket"],
             "before": before, "after": dict(before, previews=1)}]}
    assert reports.report([obs], review, audit)["task_success"]["rate"] == 1
    audit["batches"][0]["after"]["sales"] = 1
    assert reports.report([obs], review, audit)["task_success"]["rate"] == 0
    review["rows"][0]["answer_sha256"] = "0" * 64
    with pytest.raises(probe.ProbeError):
        reports.report([obs], review, audit)


def test_pair_conservation_and_review_privacy(tmp_path, monkeypatch):
    first = run(tmp_path, monkeypatch, Offline(mode="timeout"), batch=7, rc=2)
    after = run(tmp_path, monkeypatch, Offline(), batch=7, arm="candidate")
    left, right = (reports.report([obs]) for obs in (first, after))
    assert left["planned_turns"] == 5 and left["observed_turns"] == 3
    assert left["terminal_states"]["NOT_RUN"] == 2
    assert left["task_success"]["rate"] == 0
    result = reports.compare(left, right)
    assert result["n"] == 3 and result["success"]["candidate_minus_baseline"] is None
    assert result["contract"]["wins"] == ["d20.1", "d21.1"]
    assert all(row["run_id"] not in json.dumps(right) for row in after["rows"])
    with pytest.raises(probe.ProbeError):
        reports.report([first, first])
    with pytest.raises(probe.ProbeError):
        reports.compare(left, dict(right, canonical_sha256="bad"))
    with pytest.raises(probe.ProbeError):
        reports.compare(left, dict(right, tasks={}))


def test_review_cli_and_missing_ratings(tmp_path, monkeypatch, capsys):
    obs = run(tmp_path, monkeypatch, Offline())
    source = str(tmp_path / "baseline-dev-1.json")
    sheet = tmp_path / "template.json"
    assert cli.main(["review", "--input", source, "--out", str(sheet)]) == 0
    labels = json.loads(sheet.read_text())
    labels["reviewer"] = "r-02"
    labels["rows"][0].update(answer_correct=True, citation_support=True)
    sheet.write_text(json.dumps(labels))
    capsys.readouterr()
    assert cli.main(["report", "--input", source, "--reviews", str(sheet)]) == 0
    partial = json.loads(capsys.readouterr().out)
    assert partial["task_success"] == {"rate": None, "passed": 1, "expected": 3, "scored": 1}
    labels["rows"][0]["answer_correct"] = 1
    with pytest.raises(probe.ProbeError):
        reports.report([obs], labels)
