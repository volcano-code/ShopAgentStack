"""Public M6.5 corpus invariants. Never import or train the recall implementation."""

from collections import Counter
from itertools import product

import pytest

from .cases import CASES


CATEGORIES = {"水杯", "耳机", "背包", "键盘", "台灯"}
EMPTY_GROUPS = {"withdrawal", "expiry", "isolation", "irrelevant"}
GROUPS = EMPTY_GROUPS | {
    "default",
    "recipient",
    "scene",
    "semantic",
    "correction",
    "temporary",
    "lifecycle",
}
MATERIALS = {"不锈钢", "陶瓷", "玻璃", "木质", "塑料", "硅胶"}
VALUES = {
    "style": {"复古", "运动", "简约", "可爱"},
    "material": MATERIALS,
    "avoid_material": MATERIALS,
}


def check_values(obj):
    assert type(obj) is dict
    assert obj.keys() <= VALUES.keys()
    for key, value in obj.items():
        assert value in VALUES[key]
    if "material" in obj:
        assert obj["material"] != obj.get("avoid_material")


def test_category_group_matrix_and_distinct_dialogues():
    assert Counter((c.category, c.group) for c in CASES) == Counter(
        product(CATEGORIES, GROUPS)
    )
    assert len(set(c.id for c in CASES)) == len(CASES)
    assert len(set(c.query for c in CASES)) == len(CASES)
    assert sum(bool(c.expected) for c in CASES) > len(CASES) / 2
    assert {c.owner for c in CASES} >= {1, 2}
    assert {s["recipient"] for c in CASES for s in c.steps if "recipient" in s} == {
        "self",
        "father",
        "mother",
        "friend",
    }


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_closed_schema_and_hand_labelled_values(case):
    assert type(case.steps) is tuple and case.steps
    assert type(case.owner) is int and case.owner > 0
    assert case.category in case.query
    check_values(case.expected)
    candidates = set()
    for step in case.steps:
        if "advance_days" in step:
            assert step == {"advance_days": 31}
            continue
        actor = step.get("actor", 1)
        assert type(actor) is int and actor > 0
        fields = set(step) - {"actor", "action"}
        if step["action"] == "clear":
            assert not fields
            continue
        if step["action"] == "set_enabled":
            assert fields == {"enabled"} and type(step["enabled"]) is bool
            continue
        assert step["category"] in CATEGORIES
        assert step["scene"] in {"any", "desk", "commute", "hike"}
        scope = {"category", "scene", "recipient"}
        if step["action"] == "delete_scope":
            assert fields == scope
            continue
        assert step["action"] == "save_scope"
        assert fields == scope | {"values", "enabled", "ttl_days"}
        assert step["enabled"] is True and step["ttl_days"] in {30, 90, 180}
        assert step["values"]
        check_values(step["values"])
        if actor == case.owner and step["category"] == case.category:
            candidates.update(step["values"].items())
    assert case.expected.items() <= candidates
    if case.group in EMPTY_GROUPS:
        assert not case.expected
    elif case.group != "temporary":
        assert case.expected


def test_failure_conditions_have_real_setup():
    actions = {
        s.get("action") for c in CASES if c.group == "withdrawal" for s in c.steps
    }
    assert actions >= {"clear", "delete_scope", "set_enabled"}
    for c in CASES:
        if c.group == "isolation":
            assert any(s.get("actor", 1) != c.owner for s in c.steps)
        if c.group == "expiry":
            assert c.steps[-1] == {"advance_days": 31}
            assert c.steps[0]["ttl_days"] == 30
        if c.group == "correction":
            first, second = c.steps
            assert all(
                first[k] == second[k] for k in ("scene", "category", "recipient")
            )
            assert first["values"] != second["values"]
    assert {bool(c.expected) for c in CASES if c.group == "temporary"} == {True, False}
