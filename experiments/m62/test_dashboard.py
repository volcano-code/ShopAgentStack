from html import escape

import pytest

from experiments.m62.dashboard import build
from experiments.m62.stats import summary


def example():
    rows, details = [], []
    for case, counts in (("win", (0, 2, 2)), ("loss", (1, 0, 1)), ("tie", (0, 0, 0))):
        arms = {}
        for arm, passed in zip("ABC", counts, strict=True):
            calls = int(arm != "A")
            for repeat in range(2):
                rows.append(
                    dict(
                        case=case,
                        arm=arm,
                        repeat=repeat,
                        ambiguous=True,
                        eligible=True,
                        passed=repeat < passed,
                        status="ok",
                        wrong_release=False,
                        hard_release=False,
                        over_refusal=False,
                        unauthorized=False,
                        elapsed_ms=10,
                        model_ms=5 * calls,
                        model_calls=calls,
                        tokens=10 * calls,
                        tool_calls=2,
                    )
                )
            arms[arm] = dict(
                passed=passed,
                runs=2,
                model_calls=calls * 2,
                tokens=calls * 20,
                answers=["结果一", "结果二"],
            )
        details.append(
            dict(
                id=case,
                group="use",
                question="一只杯子",
                expect="陶瓷杯",
                eligible=True,
                ambiguous=True,
                arms=arms,
            )
        )
    return rows, details


def render(path, rows, details):
    report = summary(rows, ("win", "loss", "tie"), 2)
    build(report, details, path)
    return path.read_text(encoding="utf-8")


def test_static_dev_report_and_case_filters(tmp_path):
    rows, details = example()
    path = tmp_path / "board.html"
    page = render(path, rows, details)
    assert page == render(path, rows, details)
    for text in (
        "开发集",
        "M6.4",
        "留出",
        "待签收",
        "门槛未通过",
        "3 题",
        "每题 2 次",
        "+16.67",
        "−50.00",
        "+100.00",
        "95%",
        "误荐",
        "过度拒绝",
        "结果一",
        "结果二",
        "陶瓷杯",
        "一只杯子",
        "每次成功",
    ):
        assert text in page
    cases = page.split('<div id="list">')[1]
    for status in ("win", "loss", "tie"):
        assert cases.count(f'data-status="{status}"') == 1
    assert cases.count('data-all-failed="1"') == 1
    assert 'type="search"' in page and 'value="all-failed"' in page


def test_untrusted_text_remains_text_and_extra_fields_stay_out(tmp_path):
    rows, details = example()
    payload = '</summary><script>alert(1)</script>"＆<img src=x>'
    details[0].update(question=payload, id=payload, group=payload, expect=payload)
    details[0]["arms"]["A"].update(answers=[payload, "正常"], private="excluded")
    page = render(tmp_path / "board.html", rows, details)
    assert page.count(escape(payload)) >= 5 and payload not in page
    assert "excluded" not in page and "innerHTML" not in page
    assert "default-src 'none'" in page and "https://" not in page


def test_missing_usage_and_no_successes(tmp_path):
    rows, details = example()
    for row in rows:
        if row["arm"] == "C":
            row.update(passed=False, tokens=None, status="timeout")
        row["ambiguous"] = False
    for item in details:
        item["ambiguous"] = False
        item["arms"]["C"].update(passed=0, tokens=None)
    page = render(tmp_path / "board.html", rows, details)
    assert "未报告" in page and "无成功" in page and "无歧义题" in page


def test_incomplete_details_rejected(tmp_path):
    rows, details = example()
    details[0]["arms"]["B"]["answers"].pop()
    with pytest.raises(ValueError):
        render(tmp_path / "board.html", rows, details)


@pytest.mark.parametrize("field", ["passed", "model_calls", "tokens"])
def test_case_totals_must_match_summary(tmp_path, field):
    rows, details = example()
    details[0]["arms"]["B"][field] -= 1
    with pytest.raises(ValueError):
        render(tmp_path / "board.html", rows, details)


def test_even_a_positive_dev_gate_is_only_diagnostic(tmp_path):
    rows, details = example()
    for row in rows:
        row["passed"] = row["arm"] != "A"
    for item in details:
        for key, arm in item["arms"].items():
            arm["passed"] = 0 if key == "A" else 2
    page = render(tmp_path / "board.html", rows, details)
    assert "开发集门槛通过" in page and "独立留出集待签收" in page


def test_position_probe_is_exploratory(tmp_path):
    rows, details = example()
    report = summary(rows, ("win", "loss", "tie"), 2)
    path = tmp_path / "board.html"
    outcome = dict(
        tasks=3,
        normal=dict(hits=2, first_hits=1),
        swapped=dict(hits=1, first_hits=2),
        same_product=0,
        both_first=3,
    )
    build(report, details, path, position=dict(all=outcome, no_hints=outcome))
    page = path.read_text(encoding="utf-8")
    assert "事后探索" in page and "两次都选首项" in page and "2 / 3" in page
    assert "开发集门槛未通过" in page
