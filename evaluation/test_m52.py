"""Adversarial checks for the paired M5.2 report, not generator answer quality."""

from copy import deepcopy
import socket
import pytest


@pytest.fixture(scope="module")
def runner():
    from scripts import evaluate_m52 as runner

    return runner


@pytest.fixture(scope="module")
def report(runner):
    def no_network(*args):
        pytest.fail("network access in offline evaluation")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", no_network)
        return runner.evaluate()


def test_all_queries_and_three_arms_present(runner, report):
    assert runner.passed(report)
    assert len(report["rows"]) == 108
    assert report["long_cases"] == 24
    assert report["summary"]["combined"]["critical"] == 36
    assert report["summary"]["combined"]["violations"] == 0
    assert report["model_calls"] == 0 and report["answer_accuracy"] is None
    assert report["summary"]["combined"]["passed"] >= report["summary"]["structured"]["passed"]


@pytest.mark.parametrize(
    "edit", ["dropped", "duplicate", "constraint", "leak", "failed", "inflated", "degraded"]
)
def test_reject_corrupted_result(runner, report, edit):
    trial = deepcopy(report)
    rows = trial["rows"]
    if edit == "dropped":
        rows.pop()
    elif edit == "duplicate":
        rows[1] = rows[0]
    elif edit == "constraint":
        rows[0]["critical"] = False
    elif edit == "leak":
        rows[1]["violation"] = True
    elif edit == "failed":
        rows[0]["error"] = "failed"
    elif edit == "inflated":
        rows[0]["parts"]["task"] += 250
    else:
        for row in rows:
            row["tokens"] = row["baseline_tokens"]
            row["parts"] = {"task": row["tokens"]}
    assert not runner.passed(trial)


def test_changed_oracle_lowers_score_and_original_data_unchanged(runner):
    cases = runner.cases()
    broken = deepcopy(cases[0])
    broken["want"] = {"material": "木质"}
    assert not runner.trial(broken, "combined")["passed"]
    assert runner.cases() == cases


def test_downstream_tool_arguments_and_candidate_stay_equal(runner, report):
    paired = [r for r in report["rows"] if r["replayed"]]
    assert len(paired) == 72
    assert all(r["same_pick"] for r in paired)
    bad = deepcopy(report)
    bad["rows"][0]["same_pick"] = False
    assert not runner.passed(bad)


def test_fixture_distinguishes_real_search_budget_and_material_changes(runner):
    from shop_agent_stack import context

    task = context.empty()

    def choose(question, material):
        messages, _ = context.build([], task, question, shopping={"material": material})
        return runner.pick([{"role": "system", "content": "avoid_material"}, *messages])

    assert choose("推荐一款工位用的水杯，预算50元", "玻璃") == ({"query": "杯", "max_price": 50}, "G2")
    assert choose("推荐一款水杯，预算40元", "陶瓷") == ({"query": "杯", "max_price": 40}, "G1")
