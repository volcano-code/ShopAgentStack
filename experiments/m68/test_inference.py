"""Synthetic calls only. No model downloads or training in CI."""

from collections import Counter
from copy import deepcopy

import pytest

from . import inference as perf


VERSIONS = dict(model_version="a" * 64, prompt_version="b" * 64)


@pytest.fixture
def dev():
    from .dataset import rows

    return rows("dev")


def single_choice(batch):
    for item in batch:
        assert set(item) == {"question", "products", "previous", "options"}
    return ["C"] * len(batch)


def test_balanced_interleaved_cold_trials(dev):
    calls = []

    def spy(batch):
        calls.append(len(batch))
        return single_choice(batch)

    report = perf.benchmark(spy, dev, **VERSIONS)
    assert calls[:2] == [1, 4]
    assert Counter(calls[2:]) == {1: 36, 4: 6}
    summary = perf.audit(report, dev, **VERSIONS)
    assert summary == report["summary"]
    assert len(report["trials"]) == 9
    for i in range(3):
        assert {t["arm"] for t in report["trials"][i::3]} == {
            "single",
            "cache",
            "batch4",
        }
    for arm, count, n, hits in [
        ("single", 24, 24, 0),
        ("cache", 12, 12, 12),
        ("batch4", 6, 24, 0),
    ]:
        a = summary[arm]
        assert a["requests"] == 24
        assert a["forward_calls"] == count
        assert a["model_rows"] == n
        assert a["hits"] == hits and a["hit_rate"] == hits / 24
        assert a["mismatches"] == 0 and a["equivalent"]
        assert 0 < a["p50_ms"] <= a["p95_ms"]
        assert a["throughput"] > 0 and a["peak_rss_kib"] > 0


def test_batched_disagreement_is_visible(dev):
    def unstable(batch):
        return ["A"] if len(batch) == 1 else ["B"] * len(batch)

    result = perf.benchmark(unstable, dev, **VERSIONS)["summary"]
    assert result["batch4"]["mismatches"] == 24 and not result["batch4"]["equivalent"]
    assert result["cache"]["equivalent"]


def test_exact_cache_key_excludes_grading_fields_and_tracks_prompt_and_options(dev):
    row = dev[0]
    key = perf.cache_key(row, **VERSIONS)
    assert (
        perf.cache_key(
            dict(
                row,
                id="other",
                family="other",
                kind="other",
                template="other",
                expected="X",
            ),
            **VERSIONS,
        )
        == key
    )
    assert perf.cache_key(row, **dict(VERSIONS, prompt_version="c" * 64)) != key
    assert perf.cache_key(row, **dict(VERSIONS, model_version="c" * 64)) != key
    for changes in (
        dict(question="改问其他商品"),
        dict(previous="旧建议"),
        dict(options=row["options"][::-1]),
        dict(products=row["products"][::-1]),
    ):
        assert perf.cache_key(dict(row, **changes), **VERSIONS) != key


@pytest.mark.parametrize(
    "answer", [["A", "B"], [""], [], ["AB"], ["private"], ["a"], [1]]
)
def test_malformed_choice_never_yields_measurement(dev, answer):
    with pytest.raises(ValueError):
        perf.benchmark(lambda batch: answer, dev, **VERSIONS)


def test_reject_wrong_split_or_duplicate_before_inference(dev):
    def forbidden(_):
        pytest.fail("attempted inference")

    for invalid in (dev[:11], dev + [dev[0]], [dict(dev[0], split="test")] + dev[1:]):
        with pytest.raises(ValueError):
            perf.benchmark(forbidden, invalid, **VERSIONS)


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda r: r.update(model_version="d" * 64),
        lambda r: r.update(prompt_version="d" * 64),
        lambda r: r["trials"].pop(),
        lambda r: r["trials"].reverse(),
        lambda r: r["trials"][0]["elapsed_ns"].__setitem__(0, -1),
        lambda r: r["trials"][0]["choices"].__setitem__(0, "private"),
        lambda r: r["summary"]["cache"].update(hits=24),
        lambda r: r["trials"][0].update(text="secret"),
        lambda r: r["trials"][0].update(peak_rss_kib=True),
    ],
)
def test_audit_rejects_drift(dev, corrupt):
    report = deepcopy(perf.benchmark(single_choice, dev, **VERSIONS))
    corrupt(report)
    with pytest.raises(ValueError):
        perf.audit(report, dev, **VERSIONS)


def test_cache_receipt_requires_identical_letter_on_repeat(dev):
    report = perf.benchmark(single_choice, dev, **VERSIONS)
    trial = next(t for t in report["trials"] if t["arm"] == "cache")
    trial["choices"][-1] = "B"
    with pytest.raises(ValueError, match="cache"):
        perf.audit(report, dev, **VERSIONS)


def test_expired_requests_are_not_started_and_late_output_is_dropped(dev):
    clock = [0]
    calls = []

    def slow(batch):
        calls.append(len(batch))
        clock[0] += 11
        return ["A"] * len(batch)

    result = perf.burst(
        slow,
        dev[:3],
        "single",
        **VERSIONS,
        capacity=2,
        timeout_ns=10,
        clock=lambda: clock[0],
    )
    assert calls == [1]
    assert result["states"] == ["late", "expired", "rejected"]
    assert result["choices"] == [None, None, None]


def test_cache_keeps_only_a_letter_and_requires_fresh_product_checks(dev, monkeypatch):
    from shop_agent_stack.catalog import with_snapshot
    from . import business

    row = next(
        row
        for row in dev
        if row["options"]["ABCD".index(row["expected"])].startswith("read:")
    )
    result = perf.burst(
        lambda batch: [row["expected"]], [row, row], "cache", **VERSIONS
    )
    assert result["cache_hits"] == [False, True]
    assert result["forward_sizes"] == [1]
    first, second = result["choices"]
    assert business.grade(row, first)["published"]
    original = business.get_product
    calls = []

    def changed(pid):
        calls.append(pid)
        fresh = original(pid)
        if len(calls) == 2:
            return with_snapshot(dict(fresh, price=fresh["price"] + 1))
        return fresh

    monkeypatch.setattr(business, "get_product", changed)
    receipt = business.grade(row, second)
    assert receipt["read_count"] == len(calls) == 2
    assert receipt["exact"] and receipt["blocked"]
    assert not receipt["published"] and not receipt["business"]


@pytest.mark.parametrize("field", ["cache_hits", "forward_sizes"])
def test_observed_routes_are_recalculated(dev, field):
    report = perf.benchmark(single_choice, dev, **VERSIONS)
    report["trials"][0][field].pop()
    with pytest.raises(ValueError, match="routing"):
        perf.audit(report, dev, **VERSIONS)
