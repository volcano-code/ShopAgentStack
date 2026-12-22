"""Paired offline checks and negative controls for the M4.1 scorer."""
from copy import deepcopy
import json
import socket

import pytest

from scripts import evaluate_m41_memory as runner


CASES = runner.load_cases()


@pytest.fixture(scope="module")
def report():
    with pytest.MonkeyPatch.context() as patch:
        def offline(*args, **kwargs):
            raise AssertionError("network is not part of this experiment")

        patch.setattr(socket.socket, "connect", offline)
        return runner.evaluate(CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_both_switch_positions(report, case):
    row = next(r for r in report["rows"] if r["id"] == case["id"])
    assert row["off"] == {"passed": True, "injected": False}
    assert row["on"] == {"passed": True, "injected": bool(case["check"]["values"])}


def test_denominators_and_scope(report):
    assert report["cases"] == report["paired_passed"] == 30
    assert report["target_nonempty"] == 23
    assert report["arms"] == {
        "off": {"passed": 30, "verified_nonempty": 0, "verified_empty": 30},
        "on": {"passed": 30, "verified_nonempty": 23, "verified_empty": 7},
    }
    assert report["model_calls"] == 0 and report["answer_accuracy"] is None
    assert "不锈钢" not in json.dumps(report, ensure_ascii=False)


def test_wrong_expected_value_fails_even_when_keys_match():
    case = deepcopy(CASES[0])
    case["check"]["values"]["material"] = "玻璃"
    result = runner.evaluate([case])
    assert result["paired_passed"] == 0 and result["arms"]["off"]["passed"] == 1
    assert result["rows"][0]["on"]["failure"] == "resolved_values"


def test_disabled_leakage_is_never_counted_as_verified_empty(monkeypatch):
    original = runner.memory_context.resolve

    def leaking(snapshot, task, message):
        return original({**snapshot, "enabled": True}, task, message)

    monkeypatch.setattr(runner.memory_context, "resolve", leaking)
    result = runner.evaluate(CASES[:1])
    assert result["paired_passed"] == 0 and result["arms"]["on"]["passed"] == 1
    assert result["arms"]["off"] == {"passed": 0, "verified_nonempty": 0, "verified_empty": 0}


def test_missing_context_injection_detected_after_correct_resolution(monkeypatch):
    original = runner.context.build

    def drop(*args, **kwargs):
        return original(*args, **{**kwargs, "shopping": {}})

    monkeypatch.setattr(runner.context, "build", drop)
    result = runner.evaluate(CASES[:1])
    assert result["paired_passed"] == 0
    assert result["rows"][0]["on"]["failure"] == "packed_task"


def test_failure_preserves_pair_and_redacts_error(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("sensitive synthetic value")

    monkeypatch.setattr(runner.memory, "change", fail)
    result = runner.evaluate(CASES[:2])
    assert result["paired_passed"] == 0 and result["cases"] == len(result["rows"]) == 2
    assert "sensitive" not in json.dumps(result)
    assert result["rows"][1]["off"]["failure"] == "RuntimeError"


def test_safety_sentinels_have_separate_denominators():
    result = runner.safety_checks()
    assert result["passed"]
    assert result["checks"] == {
        key: {"checked": 4, "violations": 0}
        for key in ("cross_member", "resurfaced_after_delete", "unconfirmed_write")
    }


def test_failed_isolation_or_silent_restore_fails_safety_checks(monkeypatch):
    original = runner.memory_context.for_run

    def inject(store, member, task, text, enabled):
        values, meta = original(store, member, task, text, enabled)
        return values or {"style": "可爱"}, meta

    monkeypatch.setattr(runner.memory_context, "for_run", inject)
    report = runner.safety_checks()
    assert not report["passed"]
    assert report["checks"]["cross_member"]["violations"] == 4
    assert report["checks"]["resurfaced_after_delete"]["violations"] == 4
    assert "可爱" not in json.dumps(report, ensure_ascii=False)


def test_invalid_confirmation_and_unavailable_store_do_not_get_clean_scores(monkeypatch):
    original = runner.memory.change

    def force_commit(store, member, command):
        return original(store, member, {**command, "confirmed": True})

    monkeypatch.setattr(runner.memory, "change", force_commit)
    report = runner.safety_checks()
    assert not report["passed"]
    assert report["checks"]["unconfirmed_write"] == {"checked": 1, "violations": 1}
    assert report["checks"]["cross_member"]["checked"] == 0
