import asyncio
from copy import deepcopy
import socket

import pytest


def test_matrix_requires_all_arms_and_does_not_hide_failures(monkeypatch):
    from scripts import evaluate_m51 as runner
    def forbidden(*args):
        pytest.fail("network access")
    monkeypatch.setattr(socket.socket,"connect",forbidden)
    report = asyncio.run(runner.evaluate())
    assert runner.passed(report)
    assert report["model_calls"] == 0 and report["answer_accuracy"] is None
    assert len(report["rows"]) == 24
    cases = {r["case"] for r in report["rows"]}
    assert {"supplement","withdrawn","two_orders","stock_changed"} <= cases
    for key in cases:
        assert {r["strategy"] for r in report["rows"] if r["case"]==key} == {"fixed","react","plan_execute"}
    for mutation in ("drop","replace","fail","overrun","write"):
        trial = deepcopy(report)
        rows = trial["rows"]
        if mutation == "drop":
            rows.pop()
        elif mutation == "replace":
            rows[1] = rows[0]
        elif mutation == "fail":
            rows[2]["terminal"]="FAILED"
        elif mutation == "overrun":
            rows[3]["tools"]=["get_product"]*9
        else:
            rows[4]["tools"].append("preview_after_sale")
        assert not runner.passed(trial)
