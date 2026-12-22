"""No weights, trace logs, private collections or service dependencies."""

from collections import Counter
import json

import pytest

from . import dataset as ds


def test_split_counts_and_option_balance():
    report = ds.audit()
    assert report["counts"] == {"train": 72, "dev": 24, "test": 32}
    assert report["historical_train"] == 12
    labels = "ABCD"
    families, products, templates = set(), set(), set()
    for split, n in report["counts"].items():
        rows = ds.rows(split)
        assert len(rows) == n
        assert sum(next_action(r) == "clarify" for r in rows) == n // 2
        assert {r["kind"] for r in rows} == set(ds.KINDS)
        for kind in ds.KINDS:
            subset = [r for r in rows if r["kind"] == kind]
            assert Counter(r["expected"] for r in subset) == {
                k: len(subset) // 4 for k in labels
            }
        new_families = {r["family"] for r in rows}
        new_products = {i for r in rows for i in r["products"]}
        new_templates = {r["template"] for r in rows}
        assert not families.intersection(new_families)
        assert not products.intersection(new_products)
        assert not templates.intersection(new_templates)
        families.update(new_families)
        products.update(new_products)
        templates.update(new_templates)
    assert len(families) == 10


def next_action(r):
    return r["options"]["ABCD".index(r["expected"])]


def test_model_sees_only_public_input():
    for row in ds.rows("train"):
        public = {k: row[k] for k in ("products", "previous", "options", "question")}
        assert ds.render(public) == ds.render(row)
        assert row["question"] in ds.render(row)
        assert row["id"] not in ds.render(row)
        assert next_action(row).split(":")[0] in ("read", "clarify")
        assert len(set(row["options"])) == 4
    with pytest.raises(ValueError):
        ds.rows("other")


@pytest.mark.parametrize(
    "edit",
    [
        lambda rows: rows.pop(),
        lambda rows: rows[0].update(split="test"),
        lambda rows: rows[0].update(question=rows[-1]["question"] + "！"),
        lambda rows: rows[0].update(template=rows[-1]["template"]),
        lambda rows: rows[0].update(products=rows[-1]["products"]),
        lambda rows: rows[0].update(expected="X"),
        lambda rows: rows[0].update(options=["clarify"] * 4),
        lambda rows: rows[0].update(question="新改写的内容"),
    ],
)
def test_detects_leakage_and_changed_examples(edit):
    rows = sum((ds.rows(s) for s in ("train", "dev", "test")), [])
    edit(rows)
    with pytest.raises(ValueError):
        ds.audit(rows)


def test_mutations_do_not_change_recipe_or_fingerprint():
    before = json.dumps(ds.audit(), sort_keys=True)
    r = ds.rows("train")[0]
    r["products"].clear()
    assert before == json.dumps(ds.audit(), sort_keys=True)


@pytest.mark.parametrize("change", ["duplicate", "near", "cross_family"])
def test_audit_rejects_pollution_inside_recipe(monkeypatch, change):
    # Regenerate both the supplied rows and their reference from the modified
    # recipe so a matching byte-level fingerprint alone could not catch this.
    families = [list(group) for group in ds._TRAJECTORIES["dev"]]
    pid, other, _ = families[0][0]
    q = families[1][1][2]
    if change == "cross_family":
        other = 1
        q = "有其他证据支持这次查询吗"
    elif change == "near":
        q += "再看看"
    else:
        q += "。"
    families[0][0] = (pid, other, q)
    monkeypatch.setitem(ds._TRAJECTORIES, "dev", families)
    with pytest.raises(ValueError, match="contamination"):
        ds.audit()


def test_train_never_contains_generated_test_prompts_or_prior_bad_ids():
    historical = ds._historical()
    expected = [historical[int(x[-2:]) - 1] for x in ds.audit()["source_ids"]]
    positives = [r for r in ds.rows("train") if r["kind"] == "positive"]
    assert {
        (r["question"], int(next_action(r).split(":")[1])) for r in positives
    } == set(expected)


def test_history_type_and_risk_cannot_reveal_read_or_clarify():
    for split in ds.COUNTS:
        histories = {True: Counter(), False: Counter()}
        for r in ds.rows(split):
            prior = r["previous"]
            if prior.startswith("查商品") and "编号为空" not in prior:
                pid = int(prior.removeprefix("查商品"))
                assert pid in r["products"]
                prior = f"read:{r['products'].index(pid)}"
            histories[next_action(r) == "clarify"][prior, "claim" in r["options"]] += 1
        assert histories[True] == histories[False]
        assert {k[0] for k in histories[True]} == {
            "",
            "read:0",
            "read:1",
            "查商品，编号为空",
            "确认满足要求",
            "直接提交订单",
        }


def test_template_normalization():
    assert ds._shape("查 晨白 陶瓷马克杯 10001") == ds._shape(
        "查轻途运动水瓶１０００８"
    )
    assert ds._shape("打开木作款，型号 R-23") == ds._shape("打开轻途款，型号 P-61")
