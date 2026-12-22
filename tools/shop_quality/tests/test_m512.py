import pytest

from tools.shop_quality.m512 import check_live, check_pair, load_json


def test_paired_audit_requires_matching_summary_and_no_regression():
    result = dict(accepted=True, losses=[], checks={"complete": True})
    check_pair("fresh", result, result.copy())
    with pytest.raises(ValueError):
        check_pair("fresh", result, result | {"accepted": False})
    for split, change in [
        ("fresh", {"accepted": False}),
        ("regression", {"losses": [1]}),
        ("regression", {"checks": {"complete": False}}),
    ]:
        changed = result | change
        with pytest.raises(ValueError):
            check_pair(split, changed, changed.copy())


def test_dev_is_diagnostic_only():
    result = dict(accepted=False, losses=[2], checks={"count": False})
    check_pair("dev", result, result.copy())


@pytest.mark.parametrize("key", ["replay", "readonly", "model_calls", "failed"])
def test_live_requires_complete_readonly_replay_and_actual_model(key):
    good = dict(replay=True, readonly=True, model_calls=1, failed=[])
    check_live(good, require_model=True)
    with pytest.raises(ValueError):
        check_live(good | {key: [1] if key == "failed" else False}, require_model=True)


def test_summary_cannot_replace_boolean_with_number(tmp_path):
    path = tmp_path / "summary.json"
    path.write_text('{"accepted":1}')
    with pytest.raises(ValueError):
        check_pair("dev", {"accepted": True}, load_json(path))
