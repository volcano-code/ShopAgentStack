from collections import Counter
from dataclasses import FrozenInstanceError
import re
import unicodedata

import pytest

from experiments.m5116.cases import DEV, FRESH
from experiments.m61.audit import catalog
from experiments.m61.cases import CASES
from experiments.m62.cases import cases
from shop_agent_stack.product_budget import assess
from shop_agent_stack.product_constraints import parse_constraints


def normalize(question):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", question).lower())


def test_no_duplicate_ids_or_recycled_prompts():
    rows = cases("pilot") + cases("history") + cases("dev")
    assert len({c.id for c in rows}) == len(rows) == 130
    questions = {normalize(c.question) for c in rows}
    assert len(questions) == len(rows)
    assert not questions.intersection(normalize(c.question) for c in CASES)
    with pytest.raises(FrozenInstanceError):
        rows[0].group = "changed"
    with pytest.raises(ValueError):
        cases("other")


@pytest.mark.parametrize(("split", "source"), [("pilot", DEV), ("history", FRESH)])
def test_original_order_context_and_signed_labels_preserved(split, source):
    for case, (group, prev, question, labels) in zip(cases(split), source, strict=True):
        assert (case.group, case.question) == (group, question)
        assert tuple(i - 10000 for i in case.previous) == prev
        assert tuple(i - 10000 for i in case.targets) == tuple(
            i for i in labels if i > 0
        )
        assert tuple(10000 - i for i in case.evidence) == tuple(
            i for i in labels if i < 0
        )
        if not labels:
            assert case.expect == "clarify"
        else:
            assert case.expect == ("match" if labels[0] > 0 else "over_budget")


def test_development_strata_and_product_references():
    rows = cases("dev")
    assert Counter(c.group for c in rows) == {
        "use": 24,
        "contrast": 12,
        "pair": 6,
        "constrained": 6,
        "hard": 6,
        "reject": 6,
    }
    products = catalog()
    titles = [p["name"].split(" ", 1)[1] for p in products.values()]
    for c in rows:
        assert set(c.previous + c.targets + c.evidence) <= products.keys()
        assert len(set(c.targets)) == len(c.targets)
        if c.group in ("use", "contrast"):
            assert not any(title in c.question for title in titles), c.id
        if c.group == "reject":
            assert c.expect == "clarify" and not c.targets and not c.evidence
        elif c.group == "hard":
            assert c.expect in ("unknown", "conflict", "over_budget")
            assert not c.targets and c.evidence
        else:
            assert c.expect == "match" and not c.evidence
            assert len(c.targets) == (2 if c.group == "pair" else 1)


def test_frozen_sku_facts_support_labels_without_running_retrieval():
    products = catalog()
    reasons = Counter()
    for c in cases("dev"):
        if c.group == "reject":
            continue
        rules = parse_constraints(c.question)
        if c.group in ("use", "contrast"):
            # M6.2R checks explicit packaging as a property of one SKU.
            # The archived M6.2 checkout retains its original zero-filter test.
            expected = [("pack_size", "3支", True)] if "三支装" in c.question else []
            assert [(r.field, r.value, r.hard) for r in rules] == expected, c.id
        if c.group in ("hard", "constrained"):
            assert rules and all(r.hard for r in rules), c.id
            assert all(
                products[i]["name"].split(" ", 1)[1] in c.question
                for i in c.targets + c.evidence
            ), c.id
        assert all(r.field != "quantity" or r.value == 1 for r in rules)
        rows = [products[i] for i in c.targets + c.evidence]
        status, field, *_ = assess(rows, rules)
        assert status == c.expect, c.id
        if c.group == "hard":
            reasons[status, field] += 1
    assert reasons["over_budget", "price"] and reasons["over_budget", "total"]
    assert {s for s, _ in reasons} == {"conflict", "over_budget", "unknown"}
