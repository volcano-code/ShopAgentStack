"""Synthetic responses only. No inference server, model or product reads."""

from copy import deepcopy

import pytest

from . import probe, report, study, worker
from .cases import Case
from .protocol import decode, encode, read


def item(
    key, *, category="use", target=10002, hints=(), eligible=True, slots=1, size=3
):
    group = dict(menu=[10001, 10002, 10003][:size], allowed=[10001], hints=list(hints))
    case = Case(key, category, "private question", targets=(target,))
    return case, dict(case=key, frozen=dict(eligible=eligible, groups=[group] * slots))


def test_schedule_ignores_targets_and_authorizations():
    table = dict(
        a=item("a", hints=["浓缩"]),
        b=item("b", category="contrast", target=10003),
        c=item("c", category="pair"),
        d=item("d", eligible=False),
        e=item("e", slots=2),
        f=item("f", size=1),
    )
    original = deepcopy(table)
    jobs = probe.schedule(table)
    assert table == original
    assert [(j["case"], j["order"]) for j in jobs] == [
        ("a", "normal"),
        ("a", "swapped"),
        ("b", "swapped"),
        ("b", "normal"),
    ]
    assert [j["menu"] for j in jobs] == [[10001, 10002], [10002, 10001]] + [
        [10002, 10001],
        [10001, 10002],
    ]
    assert [j["hints"] for j in jobs] == [["浓缩"], ["浓缩"], [], []]
    table["b"] = item("b", category="contrast", target=10001)
    assert probe.schedule(table) == jobs


@pytest.mark.asyncio
async def test_record_and_offline_replay(tmp_path, monkeypatch):
    out = tmp_path / "probe"
    table = dict(
        a=item("a", hints=["浓缩"]),
        b=item("b", category="contrast", target=10003),
        c=item("c", hints=["浓缩"]),
        d=item("d", hints=["浓缩"]),
        e=item("e", hints=["浓缩"]),
    )

    async def inputs(proof, split, lock):
        assert split == "dev"
        return table

    replies = iter(
        ["B", "A", "A", "A", "?", "A,B", "unavailable", "timeout", "length", "Z"]
    )

    async def generate(request, remaining):
        assert read(out / "manifest.json")["output_tokens"] == 16
        assert set(request) == {"eligible", "groups"}
        assert set(request["groups"][0]) == {"hints", "menu"}
        assert remaining == 90
        reply = next(replies)
        if reply in ("timeout", "unavailable"):
            return dict(status=reply, reply=None, prompt=None, completion=None, ms=3)
        if reply == "length":
            return dict(status="length", reply="A", prompt=10, completion=16, ms=2)
        return dict(status="stop", reply=reply, prompt=10, completion=2, ms=1)

    monkeypatch.setattr(report, "verify_lock", lambda _: {})
    monkeypatch.setattr(study, "private", lambda _: None)
    monkeypatch.setattr(study, "inputs", inputs)
    monkeypatch.setattr(worker, "generate", generate)
    monkeypatch.setattr(worker, "host", None)
    await probe.collect(tmp_path, out, tmp_path)
    assert next(replies, None) is None
    monkeypatch.setattr(worker, "generate", None)
    with pytest.raises(FileExistsError):
        await probe.collect(tmp_path, out, tmp_path)
    report_data = await probe.audit(tmp_path, out)
    all_rows, no_hints = report_data["all"], report_data["no_hints"]
    assert all_rows["tasks"] == 5 and all_rows["target_in_menu"] == 4
    assert all_rows["same_product"] == all_rows["both_first"] == 1
    assert all_rows["both_valid"] == 2
    assert no_hints["tasks"] == no_hints["both_first"] == 1
    assert no_hints["target_in_menu"] == no_hints["same_product"] == 0
    n, s = all_rows["normal"], all_rows["swapped"]
    assert n["hits"] == s["hits"] == 1
    assert n["first_hits"] == 0 and s["first_hits"] == 4
    assert n["abstain"] == n["timeout"] == n["length"] == s["unavailable"] == 1
    assert s["invalid"] == 2
    assert report_data["cost"] == dict(
        model_calls=10,
        tokens=None,
        reported_tokens=110,
        unknown_usage=2,
        model_ms=15,
        p95_ms=3,
    )
    path = out / "runs.jsonl"
    lines = path.read_text().splitlines()
    for bad in (lines[:-1], lines[::-1], lines + lines[:1]):
        path.write_text("\n".join(bad))
        with pytest.raises(ValueError):
            await probe.audit(tmp_path, out)
    first = decode(lines[0])
    for key, value in (("completion", 17), ("ms", 1.1)):
        bad = dict(first, model=dict(first["model"], **{key: value}))
        path.write_text("\n".join([encode(bad), *lines[1:]]))
        with pytest.raises(ValueError):
            await probe.audit(tmp_path, out)
    path.write_text("\n".join(lines))
    table["a"][1]["common_ms"] = 123
    with pytest.raises(ValueError, match="plan mismatch"):
        await probe.audit(tmp_path, out)
