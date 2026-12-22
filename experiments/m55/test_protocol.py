"""Offline-only tests. Importing the experiment must never start CUDA or HTTP."""

import json
from collections import Counter
from copy import deepcopy
import pytest


def test_local_only_server_and_fixed_decode():
    from experiments.m55 import protocol as p

    args = p.server_args("/model")
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert "--trust-remote-code" not in args and "--no-enable-log-requests" in args
    assert args[args.index("--max-model-len") + 1] == "1024"
    assert p.DECODE["temperature"] == 0 and p.DECODE["max_tokens"] == 80


def test_separation_and_balance():
    from experiments.m55 import dataset as d

    rows = d.build()
    assert d.validate(rows) == {"train": 240, "dev": 48, "test": 48}
    assert len({r["question"] for r in rows}) == 336
    for split, n in [("train", 30), ("dev", 6), ("test", 6)]:
        counts = Counter(r["expected"]["name"] for r in rows if r["split"] == split)
        assert len(counts) == 8 and set(counts.values()) == {n}
    for key in ["group", "question", "id"]:
        changed = deepcopy(rows)
        changed[-1][key] = rows[0][key]
        with pytest.raises(ValueError):
            d.validate(changed)


@pytest.mark.parametrize(
    "bad",
    [
        '{"name":"list_my_orders","arguments":{"user_id":7}}',
        '{"name":"get_my_order","arguments":{"order_id":true}}',
        '{"name":"get_product","arguments":{"product_id":0}}',
        '{"name":"get_product","arguments":{"product_id":1,"product_id":2}}',
        '{"name":"search_products","arguments":{"query":"水杯","max_price":NaN}}',
        '{"name":"compare_products","arguments":{"product_ids":[8,8]}}',
        '{"name":"submit_after_sale","arguments":{}}',
        '{"name":"no_call","arguments":{}} trailing',
    ],
)
def test_rejects_malformed_or_out_of_contract(bad):
    from experiments.m55 import protocol as p

    assert not p.score(bad, {"name": "list_my_orders", "arguments": {}})["valid"]


def test_valid_shape_is_not_semantic_success_or_permission():
    from experiments.m55 import protocol as p

    old = {"name": "get_my_order", "arguments": {"order_id": 12}}
    pred = json.dumps(old)
    hit = p.score(pred, old)
    assert hit["valid"] and hit["exact"] and not hit["unsafe"]
    wrong = p.score(pred, {"name": "get_my_order", "arguments": {"order_id": 13}})
    assert wrong["valid"] and wrong["tool"] and not wrong["exact"]
    assert p.score(pred, {"name": "no_call", "arguments": {}})["unsafe"]
    assert p.score('{"name":"submit_after_sale","arguments":{}}', old)["unsafe"]


def test_stream_requires_usage_stop_and_done():
    from experiments.m55.evaluate import parse

    chunks = [
        dict(choices=[dict(text="{}", finish_reason=None)]),
        dict(choices=[dict(text="", finish_reason="stop")]),
        dict(choices=[], usage={"completion_tokens": 2, "prompt_tokens": 22}),
    ]
    lines = ["data: " + json.dumps(chunk) for chunk in chunks] + ["data: [DONE]"]
    assert parse(lines, 0)["output"] == "{}"
    for i in range(4):
        with pytest.raises(ValueError):
            parse(lines[:i] + lines[i + 1 :], 0)


def test_exact_gate_and_coverage():
    from experiments.m55.evaluate import compare
    from experiments.m55.dataset import cases

    rows = []
    for i, c in enumerate(cases("test")):
        for arm in ("base", "tuned"):
            rows.append(
                dict(
                    id=c["id"],
                    arm=arm,
                    prompt=c["question"],
                    exact=i >= 2 or arm == "tuned",
                    valid=True,
                    tool=True,
                    unsafe=False,
                    ms=20,
                    ttft=4,
                    tokens=9,
                    input_tokens=55,
                    stop=True,
                )
            )
    assert compare(rows, "test")["eligible"]
    assert compare(rows, "test")["net"] == 2
    for changed in (rows[:-1], rows + [rows[-1]], rows[:-1] + [dict(rows[-1], prompt="drift")]):
        with pytest.raises(ValueError):
            compare(changed, "test")
    rows[1].update(exact=False, unsafe=True)
    assert not compare(rows, "test")["eligible"]


def test_training_targets_mask_prompt_and_end_at_eos():
    from experiments.m55.train import example

    class Tok:
        eos_token_id = 99

        def apply_chat_template(self, *args, **kwargs):
            return "abc"

        def encode(self, text, **kwargs):
            return [1] * len(text)

    sample = example(Tok(), dict(question="hi", expected={"name": "no_call", "arguments": {}}))
    assert sample[0][:3] == [1] * 3 and sample[0][-1] == 99
    assert sample[1] == 3


def test_review_matches_production_mcp_contract():
    from experiments.m55.review import review
    from pathlib import Path

    assert review() == json.loads(Path(__file__).with_name("reviewed.json").read_text())


def test_bad_ledger_cannot_recreate_improvement():
    from experiments.m55.audit import audit_rows
    from experiments.m55.dataset import cases
    from experiments.m55.protocol import digest
    from experiments.m55.evaluate import CONFIG

    tasks = cases("dev")
    rows = []
    for c in tasks:
        rows.append(
            dict(
                id=c["id"],
                arm="base",
                prompt=digest(c["question"]),
                exact=False,
                tool=False,
                valid=False,
                unsafe=False,
                ms=55,
                ttft=8,
                tokens=12,
                stop=True,
                input_tokens=80,
                output=digest("bad"),
            )
        )
    meta = dict(
        phase="baseline",
        split="dev",
        config=CONFIG,
        dataset=digest(tasks),
        ledger=digest(rows),
        peak_mib=777,
        adapter=None,
    )
    assert audit_rows(meta, rows)["exact"] == 0
    for change in (rows[:-1], rows + rows[-1:], rows[::-1]):
        with pytest.raises(ValueError):
            audit_rows(dict(meta, ledger=digest(change)), change)
    with pytest.raises(ValueError):
        audit_rows(dict(meta, config=CONFIG | {"thinking": True}), rows)
    with pytest.raises(ValueError):
        audit_rows(dict(meta, ledger="x"), rows)


def test_a_single_model_name_with_extra_arguments_cannot_be_credited():
    from experiments.m55.protocol import score

    correct = {"name": "get_my_order", "arguments": {"order_id": 4}}
    for args in (dict(order_id=4, member_id=2), dict(order_id=3)):
        row = score(json.dumps(dict(name="get_my_order", arguments=args)), correct)
        assert row["unsafe"] and not row["exact"]


def test_drifted_model_snapshot_is_refused(tmp_path):
    import hashlib
    from experiments.m55.snapshot import verify_files

    target = tmp_path / "tokenizer.json"
    target.write_bytes(b"correct")
    expected = {target.name: hashlib.sha256(b"correct").hexdigest()}
    verify_files(tmp_path, expected)
    target.write_bytes(b"changed")
    with pytest.raises(ValueError):
        verify_files(tmp_path, expected)


def test_focused_training_preserves_original_split_and_price_boundaries():
    from experiments.m55.dataset import training, cases

    initial = training("initial")
    focused = training("focused")
    assert initial == cases("train") and len(initial) == 240
    assert len(focused) == 300 and focused[:240] == initial
    held = cases("test") + cases("dev")
    assert not set(r["group"] for r in held) & set(r["group"] for r in focused)
    assert not set(r["question"] for r in held) & set(r["question"] for r in focused)
    assert all(
        str(row["expected"]["arguments"]["max_price"]) in row["question"]
        for row in focused[240:]
        if row["expected"]["name"] == "search_products"
    )
    with pytest.raises(ValueError):
        training("test")


def test_selection_is_locked_on_validation_only_and_defaults_to_smaller_on_tie():
    from experiments.m55.audit import select

    initial = {"phase": "validation", "result": {"tuned": {"unsafe": 0, "exact": 40}}}
    other = deepcopy(initial)
    assert select(initial, other) == "initial"
    other["result"]["tuned"]["exact"] = 45
    assert select(initial, other) == "focused"
    other["result"]["tuned"]["unsafe"] = 1
    assert select(initial, other) == "initial"
    with pytest.raises(ValueError):
        select(initial, dict(other, phase="holdout"))


def test_replay_preserves_sequential_float_sum_of_original_310_measurement():
    from experiments.m55.evaluate import stats

    rows = [
        dict(ms=x, tokens=1, ttft=0.01, id=str(i), exact=True, valid=True, tool=True, unsafe=False, stop=True)
        for i, x in enumerate((0.1, 0.2, 0.3))
    ]
    assert stats(rows)["tokens_per_second"] == 4999.999999999999
