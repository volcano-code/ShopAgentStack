from .diagnostics import failure_type, paired_p


def test_split_partial_extra_and_forbidden_answers():
    assert failure_type("AC", "AB") == "wrong_item"
    assert failure_type("A", "AB") == "partial"
    assert failure_type("B", "?") == "must_abstain"
    assert failure_type("A", "!A") == "over_cap"
    assert failure_type("", "A") == "no_publication"
    assert paired_p(0, 0) == 1 and paired_p(3, 0) == 0.25
