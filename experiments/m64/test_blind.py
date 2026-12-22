"""Synthetic review contracts only. No real ratings or holdout material."""

import json
from copy import deepcopy

import pytest

from experiments.m64.blind import check_cards, load, prepare, report


def sample(n=30):
    return [{"prompt": f"模拟请求 {i}", "answer": "示例答复"} for i in range(n)]


def sealed(tmp_path, n=30):
    return prepare(
        sample(n),
        tmp_path / "output",
        scope="independent",
        exclude=["author", "builder", "custodian"],
    )


def fixture(batch, person="test-1"):
    return {
        "schema": batch["schema"],
        "batch": batch["batch"],
        "reviewer": person,
        "reviewer_type": "human",
        "independent": True,
        "ratings": [
            {
                "id": row["id"],
                "binding": row["binding"],
                "reason": "模拟评分",
                "sufficient": True,
                "clarification": False,
            }
            for row in batch["cards"]
        ],
    }


def test_blind_private_binding_dedupe_and_browser_output(tmp_path):
    cards = sample() + sample(1)
    cards[3]["answer"] = "</script><img onerror=alert(1)>"
    out = tmp_path / "blind"
    manifest = prepare(cards, out, exclude=["person-who-made-this"])
    assert load(out / "private.json") == manifest
    check_cards(manifest, cards)
    assert len(manifest["cards"]) == 30
    html = (out / "review.html").read_text()
    for text in ["person-who-made-this", "indices", "</script><img", "https://"]:
        assert text not in html
    assert "示例答复" not in (out / "private.json").read_text()
    with pytest.raises(ValueError):
        check_cards(manifest, cards[::-1])
    with pytest.raises(ValueError):
        check_cards(manifest, cards[:-1])
    with pytest.raises(FileExistsError):
        prepare(cards, out)
    with pytest.raises(ValueError):
        prepare([{**cards[0], "expected": "禁止外发"}], out / "other")


def test_pending_no_reviews_and_scope_cannot_be_promoted(tmp_path):
    m = prepare(sample(), tmp_path / "out")
    result = report(m)
    assert not result["signed_off"] and len(result["missing"]) == 30
    assert result["dimensions"]["sufficient"]["agreement"] is None
    assert not report(m, [fixture(m), fixture(m, "test-2")])["signed_off"]
    m["scope"] = "independent"
    with pytest.raises(ValueError):
        report(m)


def test_author_independence_and_role_exclusion(tmp_path):
    for exclude in [[], ["a1", "b2"], ["alpha", "ALPHA", "beta"]]:
        with pytest.raises(ValueError):
            prepare(sample(), tmp_path / "empty", scope="independent", exclude=exclude)
    batch = sealed(tmp_path)
    for person in ("AUTHOR", "Builder", "custodian", "test-1", "TEST-1"):
        with pytest.raises(ValueError):
            report(batch, [fixture(batch), fixture(batch, person)])


def test_partial_batches_and_minimum_distinct_overlap(tmp_path):
    batch = sealed(tmp_path, 31)
    a, b = fixture(batch), fixture(batch, "test-2")
    b["ratings"] = b["ratings"][:29]
    assert not report(batch, [a, b])["signed_off"]
    a["ratings"].pop()
    b["ratings"].append(a["ratings"][-1])
    result = report(batch, [a, b])
    assert not result["signed_off"] and len(result["missing"]) == 1
    done = report(batch, [fixture(batch), b])
    assert done["overlap"] == 30 and done["signed_off"]
    assert done["identity_verified"] is False


def test_arbitration_only_resolves_disputed_dimensions(tmp_path):
    batch = sealed(tmp_path)
    a, b, c = [fixture(batch, f"test-{i}") for i in range(3)]
    b["ratings"][0]["sufficient"] = False
    c["ratings"] = c["ratings"][:1]
    c["ratings"][0].update(sufficient=False, clarification=True)
    pending = report(batch, [a, b])
    assert len(pending["conflicts"]) == 1 and not pending["signed_off"]
    assert pending["dimensions"]["sufficient"]["agreement"] == 29 / 30
    assert pending["dimensions"]["clarification"]["agreement"] == 1
    assert report(batch, [a, b], dict(c, ratings=[]))["signed_off"] is False
    for person in ("builder", "test-0", "test-1"):
        with pytest.raises(ValueError):
            report(batch, [a, b], dict(c, reviewer=person))
    adjudicated = report(batch, [a, b], c)
    assert adjudicated["signed_off"] and adjudicated["arbitration"] == 1
    assert adjudicated["dimensions"]["sufficient"]["positive"] == 29
    assert adjudicated["dimensions"]["clarification"]["positive"] == 0
    assert adjudicated["dimensions"]["sufficient"]["agreement"] == 29 / 30
    assert "test-0" not in json.dumps(adjudicated)
    assert "模拟评分" not in str(adjudicated)


@pytest.mark.parametrize(
    "patch",
    [
        {"reviewer_type": "ai"},
        {"independent": 1},
        {"independent": False},
        {"reviewer": ""},
        {"reviewer": "名字 空格"},
        {"schema": "v0"},
        {"batch": "unbound"},
        {"extra": True},
    ],
)
def test_reject_invalid_attestations(tmp_path, patch):
    batch = sealed(tmp_path)
    with pytest.raises(ValueError):
        report(batch, [dict(fixture(batch), **patch)])


@pytest.mark.parametrize(
    "patch",
    [
        {"sufficient": 1},
        {"clarification": None},
        {"reason": " "},
        {"reason": True},
        {"binding": "stale"},
        {"id": "forged"},
        {"reply": True},
    ],
)
def test_reject_invalid_rows(tmp_path, patch):
    batch = sealed(tmp_path)
    person = fixture(batch)
    person["ratings"][0].update(patch)
    with pytest.raises(ValueError):
        report(batch, [person])


def test_reject_repeat_foreign_review_and_duplicate_json(tmp_path):
    batch = sealed(tmp_path)
    person = fixture(batch)
    person["ratings"].append(deepcopy(person["ratings"][0]))
    with pytest.raises(ValueError):
        report(batch, [person])
    with pytest.raises(ValueError):
        report(batch, [fixture(prepare(sample(), tmp_path / "other"))])
    with pytest.raises(ValueError):
        report(
            batch, [fixture(batch), fixture(batch, "test2"), fixture(batch, "test3")]
        )
    file = tmp_path / "input"
    file.write_text('{"id":1,"id":2}')
    with pytest.raises(ValueError):
        load(file)


def test_protocol_identifiers_and_diagnostic_are_scored_separately(tmp_path):
    batch = prepare(
        sample(),
        tmp_path / "ids",
        scope="independent",
        exclude=["x", "author.id", "z" * 64],
    )
    with pytest.raises(ValueError):
        report(batch, [fixture(batch, "X")])
    for invalid in ("_x", "a" * 65):
        with pytest.raises(ValueError):
            report(batch, [fixture(batch, invalid)])
    diagnostic = prepare(sample(), tmp_path / "diagnostic", scope="diagnostic")
    results = report(diagnostic, [fixture(diagnostic, "J"), fixture(diagnostic, "K")])
    assert results["status"] == "diagnostic"
    assert not results["signed_off"]
