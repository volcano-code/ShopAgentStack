"""Closed, deterministic advice on already projected catalogue and policy records."""
from dataclasses import FrozenInstanceError

import pytest

from shop_agent_stack import skills
from shop_agent_stack.specialists import advise


def test_host_manifest_keeps_existing_routes_and_allows_only_tool_free_advisors():
    assert set(skills.MANIFEST) == {
        "policy_verification", "product_comparison", "candidate", "budget", "policy",
    }
    assert skills.MANIFEST["policy_verification"] is skills.POLICY_VERIFICATION
    assert skills.MANIFEST["product_comparison"] is skills.PRODUCT_COMPARISON
    for name, spec in skills.MANIFEST.items():
        assert spec.name == name and spec.version and spec.inputs and spec.outputs and spec.dependencies
    for role in ("candidate", "budget", "policy"):
        spec = skills.specialist(role)
        assert spec is skills.MANIFEST[role]
        assert not spec.allowed_tools and spec.max_calls == spec.max_searches == spec.max_rounds == 0
        with pytest.raises(FrozenInstanceError):
            spec.max_calls = 9
    with pytest.raises(TypeError):
        skills.MANIFEST["submit"] = skills.POLICY_VERIFICATION


@pytest.mark.parametrize("role", ["policy_verification", "product_comparison", "submit", "Policy", [], None])
def test_host_rejects_non_advisor_roles(role):
    with pytest.raises(ValueError):
        skills.specialist(role)


def sku(number=11, unit=5, stock=3):
    return {"sku": number, "unit": unit, "stock": stock}


def test_candidate_optimizes_total_across_slots_before_tie_breaking():
    # Both lines can use #11, but not simultaneously. Paying the extra cent
    # on the single unit line is cheaper. Equal totals use slot-ordered IDs.
    options = [sku(13, 6), sku(12, 6), sku()]
    payload = {"groups": [options, options], "quantities": [3, 1]}
    assert advise("candidate", payload) == {"picks": [11, 12]}
    assert advise("candidate", {**payload, "quantities": [1, 3]}) == {"picks": [12, 11]}
    assert advise("candidate", {**payload, "quantities": [2, 2]}) == {"picks": [11, 12]}
    assert advise("candidate", {**payload, "quantities": [1, 2]}) == {"picks": [11, 11]}
    assert options == [sku(13, 6), sku(12, 6), sku()]


@pytest.mark.parametrize(("groups", "quantities", "expected"), [
    ([[]], [1], []),
    ([[sku(stock=0)]], [1], []),
    ([[sku()], [sku()]], [3, 3], []),
    ([[sku(), sku(12, 0, 99)]], [99], [12]),
    ([[sku(n, 20 - n) for n in range(1, 21)]], [1], [20]),
])
def test_candidate_includes_empty_results_and_valid_limits(groups, quantities, expected):
    assert advise("candidate", {"groups": groups, "quantities": quantities}) == {"picks": expected}


@pytest.mark.parametrize(("lines", "cap", "status", "total"), [
    ([dict(sku(), qty=2), dict(sku(), qty=1)], 15, "ok", 15),
    ([dict(sku(), qty=2), dict(sku(), qty=1)], 14, "over", 15),
    ([dict(sku(), qty=2), dict(sku(), qty=2)], 1, "stock", 20),
    ([dict(sku(stock=0), qty=1)], None, "stock", 5),
    ([dict(sku(), qty=2), dict(sku(12, 4), qty=3)], None, "ok", 22),
    ([dict(sku(unit=0, stock=99), qty=99)], 0, "ok", 0),
])
def test_budget_recomputes_stock_and_total_without_picker(lines, cap, status, total):
    assert advise("budget", {"lines": lines, "cap": cap}) == {"status": status, "total": total}


@pytest.mark.parametrize("change", [{"unit": 4}, {"stock": 4}])
def test_same_sku_cannot_have_two_different_snapshots(change):
    old, new = sku(), sku(**change)
    with pytest.raises(ValueError):
        advise("candidate", {"groups": [[old], [new]], "quantities": [1, 1]})
    with pytest.raises(ValueError):
        advise("budget", {"lines": [dict(old, qty=1), dict(new, qty=1)], "cap": None})


def claim(topic="refund_basis", **fields):
    return {"topic": topic, "id": 11, "version": 1, "clause": 1, "matches": True, **fields}


def test_policy_does_not_turn_empty_or_repeated_evidence_into_conflict_or_approval():
    for claims in ([], [claim()] * 10, [claim(), claim("after_sale_eligibility", version=7)]):
        assert advise("policy", {"claims": claims}) == {"conflicts": []}


def test_policy_reports_mismatches_and_divergent_sources_per_topic_in_stable_order():
    claims = [
        claim(), claim(id=12), claim(id=12), claim("partial_refund", matches=False),
        claim("cross_order", clause=2), claim("after_sale_eligibility", version=3),
        claim("after_sale_eligibility", version=4),
    ]
    for rows in (claims, claims[::-1]):
        assert advise("policy", {"claims": rows}) == {"conflicts": [
            "after_sale_eligibility", "cross_order", "partial_refund", "refund_basis",
        ]}
    assert advise("policy", {"claims": [claim(version=2), claim("after_sale_eligibility", clause=2)]}) == {
        "conflicts": ["after_sale_eligibility", "refund_basis"],
    }


@pytest.mark.parametrize(("role", "payload"), [
    ("submit_after_sale", {"claims": []}),
    ("policy_verification", {"claims": []}),
    ("candidate", {"groups": [], "quantities": []}),
    ("candidate", {"groups": [[sku()]] * 3, "quantities": [1] * 3}),
    ("candidate", {"groups": [[sku()] * 21], "quantities": [1]}),
    ("candidate", {"groups": [[sku()]], "quantities": [1, 2]}),
    ("candidate", {"groups": [[sku()]], "quantities": [True]}),
    ("candidate", {"groups": [[sku()]], "quantities": [100]}),
    ("candidate", {"groups": [[sku()]], "quantities": [1], "order": 7}),
    ("candidate", {"groups": [[], [dict(sku(), token="private")]], "quantities": [1, 1]}),
    ("candidate", {"groups": [[sku(0)]], "quantities": [1]}),
    ("candidate", {"groups": [[sku(unit=-1)]], "quantities": [1]}),
    ("candidate", {"groups": [[sku(stock=False)]], "quantities": [1]}),
    ("budget", {"lines": [dict(sku(), qty=1)], "cap": False}),
    ("budget", {"lines": [dict(sku(), qty=1)], "cap": -1}),
    ("budget", {"lines": [dict(sku(), qty=1)], "cap": 2.5}),
    ("budget", {"lines": [dict(sku(), qty=1, member=1)], "cap": 5}),
    ("budget", {"lines": [dict(sku(), qty=1)] * 3, "cap": 5}),
    ("budget", {"lines": [dict(sku(), qty=0)], "cap": 5}),
    ("budget", {"lines": [dict(sku(), qty=100)], "cap": 5}),
    ("budget", {"lines": [dict(sku(), qty=True)], "cap": 5}),
    ("budget", {"lines": [dict(sku(), qty=1)]}),
    ("budget", {"lines": [], "cap": None}),
    ("policy", {"claims": [claim(topic="private")]}),
    ("policy", {"claims": [claim(matches=1)]}),
    ("policy", {"claims": [claim(version=0)]}),
    ("policy", {"claims": [claim(clause=True)]}),
    ("policy", {"claims": [claim(id="1")]}),
    ("policy", {"claims": [claim(text="private")]}),
    ("policy", {"claims": [claim()] * 11}),
    ("policy", {"claims": [], "call": pytest.fail}),
    ("policy", {"claims": ()}),
    ("policy", None),
])
def test_rejects_unapproved_fields_types_and_overflow_without_echo(role, payload):
    with pytest.raises(ValueError) as exc:
        advise(role, payload)
    assert "private" not in str(exc.value)
