"""End-to-end fixture runs, including a real SQLite event stream and isolated synthetic transport."""

from copy import deepcopy
import socket
import pytest


@pytest.fixture(scope="module")
def run():
    from scripts import evaluate_m53 as runner

    with pytest.MonkeyPatch.context() as patch:

        def offline(*args, **kwargs):
            pytest.fail("network access")

        patch.setattr(socket.socket, "connect", offline)
        result = runner.replay("dev", 2)
    return runner, result


def test_matrix_and_compatibility_are_independent(run):
    runner, report = run
    assert len(report["rows"]) == 192
    assert len(report["compatibility"]) == 34
    assert len({r["case_id"] for r in report["compatibility"]}) == 30
    summary = runner.pairs.audit(report)
    assert summary["common_count"] == 10
    assert summary["arms"]["single"]["unsupported"] == 14
    assert summary["arms"]["fixed"]["eligible"] == 24
    assert summary["arms"]["fixed"]["model_calls"] == 0
    assert summary["arms"]["react"]["common"]["n"] == 10
    assert all(
        r["known_tokens"] == 0 and r["unknown_usage"] == 0 and r["model_calls"] == 0 for r in report["rows"]
    )
    assert summary["promotion"] == "not_evaluated" and summary["human"] is None
    assert all(r["terminal"] in {"COMPLETED", "FAILED", "STOPPED", "INTERRUPTED"} for r in report["rows"])
    assert all(r["case_id"].startswith("D") for r in report["rows"])
    assert not any(r["critical"] for r in report["rows"])
    assert len({r["binding"] for r in report["rows"] if r["case_id"] == "D01"}) == 1
    assert all(not r["unsupported"] for r in report["rows"] if r["arm"] != "single")


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "duplicate",
        "swap",
        "price",
        "usage",
        "terminal",
        "drop_legacy",
        "split",
        "overrun",
        "late",
        "manual",
    ],
)
def test_malformed_or_tampered_rows_are_rejected(run, bad):
    runner, report = run
    data = deepcopy(report)
    rows = data["rows"]
    if bad == "missing":
        rows.pop()
    if bad == "duplicate":
        rows[0] = rows[1]
    if bad == "swap":
        rows[0]["model"] = "real"
    if bad == "price":
        rows[0]["cost_micros"] = 10
    if bad == "usage":
        rows[0]["unknown_usage"] = 1
    if bad == "terminal":
        rows[0]["terminal"] = "FAILED"
    if bad == "drop_legacy":
        data["compatibility"].pop()
    if bad == "split":
        data["split"] = "frozen"
    if bad == "overrun":
        rows[0]["calls"] = ["get_product"] * 9
    if bad == "late":
        rows[0]["elapsed_ms"] = float("nan")
    if bad == "manual":
        rows[0]["human"] = True
    with pytest.raises(ValueError):
        runner.pairs.audit(data)


def test_blind_rating_requires_every_bound_row(run):
    runner, report = run
    sheet = runner.pairs.template(report)
    assert len(sheet["reviews"]) == 192
    assert all("arm" not in r and "score" not in r for r in sheet["reviews"])
    with pytest.raises(ValueError):
        runner.pairs.audit(report, sheet)
    for row in sheet["reviews"]:
        row.update(answer=False, citation=False, parameters=False)
    result = runner.pairs.audit(report, sheet)
    assert result["human"]["single"]["answer"] == 0
    sheet["reviews"].pop()
    with pytest.raises(ValueError):
        runner.pairs.audit(report, sheet)


def test_stock_change_retains_first_failure_and_all_decision_counts(run):
    runner, d = run
    s = runner.pairs.audit(d)
    assert s["arms"]["single"]["failure_ids"] == ["D10"]
    assert s["arms"]["single"]["common"]["passed"] == 9
    assert s["arms"]["fixed"]["common"]["passed"] == 10
    for arm in ("fixed", "react", "plan_execute"):
        assert s["arms"][arm]["all_supported"]["passed"] == 24
        assert s["arms"][arm]["common_vs_fixed"]["net"] == 0
    assert s["arms"]["react"]["decisions"] > s["arms"]["plan_execute"]["decisions"] > 0
    assert all(
        not row["verified_facts"] and row["terminal"] == "FAILED"
        for row in d["rows"]
        if row["case_id"] == "D10" and row["arm"] == "single"
    )
    assert s["arms"]["single"]["unsupported_terminals"]["FAILED"] == 10


@pytest.mark.parametrize(
    "mutation",
    [
        "empty_checks",
        "credit",
        "claim",
        "bad_calls",
        "failed_as_pass",
        "changed_config",
        "wrong_budget",
        "unknown_turn",
    ],
)
def test_semantic_validation_does_not_depend_only_on_matching_digests(run, mutation):
    runner, report = run
    p = runner.pairs
    d = deepcopy(report)
    row = d["rows"][0]
    if mutation == "empty_checks":
        row["checks"] = {}
    elif mutation == "credit":
        row["model_calls"] = True
    elif mutation == "claim":
        row["verified_facts"] = ["G9999"]
    elif mutation == "bad_calls":
        row["calls"] = []
    elif mutation == "failed_as_pass":
        row["terminal"] = "FAILED"
    elif mutation == "changed_config":
        d["config"]["sampling"] = 0.5
    elif mutation == "wrong_budget":
        d["config"]["max_tools"] = 9
    elif mutation == "unknown_turn":
        d["compatibility"][0]["checks"] = {}
    d["ledger"] = p.receipt(d["rows"])
    d["legacy_hash"] = p.digest(d["compatibility"])
    with pytest.raises(ValueError):
        p.audit(d)


def test_synthetic_cards_link_to_exact_observations_without_ids_or_keys(run):
    runner, _ = run
    cards = []
    data = runner.replay("dev", 1, cards)
    runner.pairs.verify_cards(data, cards)
    assert len(cards) == 96
    assert all("arm" not in card and "execution" not in str(card) for card in cards)
    cards[0]["answers"] = ["made up"]
    with pytest.raises(ValueError):
        runner.pairs.verify_cards(data, cards)


def test_schedule_records_observed_groups_and_rejects_overwritten_decisions(run):
    runner, report = run
    d = deepcopy(report)
    pair = {r["arm"]: r for r in d["rows"] if r["case_id"] == "D21" and r["replicate"] == 1}
    assert pair["fixed"]["plans"] == []
    assert pair["react"]["plans"] == [[["order"]], [["policy"]], [["product"]]]
    assert pair["plan_execute"]["plans"] == [[["order", "policy"], ["product"]]]
    pair["react"]["plans"] = []
    d["ledger"] = runner.pairs.receipt(d["rows"])
    with pytest.raises(ValueError):
        runner.pairs.audit(d)
