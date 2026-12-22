from itertools import permutations
import pytest
from .protocol import schedule, products, read, fingerprint
from .snapshot import project
from experiments.m61.audit import catalog


def test_balanced_order():
    jobs = schedule("dev")
    assert len(jobs) == 540
    assert len(set(jobs)) == 540
    assert set(
        "".join(a for i, r, a in jobs[j : j + 3]) for j in range(0, 18, 3)
    ) == set(map("".join, permutations("ABC")))
    for case in {i for i, r, a in jobs}:
        assert {a for i, r, a in jobs[::3] if i == case} == set("ABC")


def test_forged_snapshot(tmp_path):
    import json

    f = tmp_path / "catalog.json"
    rows = list(project(list(catalog().values())).values())
    f.write_text(json.dumps(rows))
    assert len(products(tmp_path)) == 100
    rows[2]["price"] = 0
    f.write_text(json.dumps(rows))
    with pytest.raises(ValueError):
        products(tmp_path)


def test_strict_read(tmp_path):
    f = tmp_path / "row"
    for text in ['{"a":0,"a":1}', "[NaN]", "[Infinity]"]:
        f.write_text(text)
        with pytest.raises(ValueError):
            read(f)
    assert fingerprint({"a": True}) != fingerprint({"a": 1})
