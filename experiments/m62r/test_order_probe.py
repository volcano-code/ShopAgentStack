"""Synthetic schedules and responses only. No model, host or private archive."""

from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from experiments.m62 import probe, slate, study, worker
from experiments.m62.cases import Case
from experiments.m62.protocol import decode, encode, fingerprint, read, write

from . import order_probe as op, selector


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Stand in for the pinned dev files, with a raw hit outside authorization."""
    cases = tuple(
        Case(f"dev-{n}", "use", "private", targets=(10002 if n == 0 else 10001,))
        for n in range(29)
    )
    table = {}
    for i, case in enumerate(cases):
        group = dict(
            hints=[] if i < 17 else ["咖啡"],
            allowed=[10001],
            menu=[10001, 10002, 10003],
        )
        frozen = dict(eligible=True, groups=[group])
        table[case.id] = case, dict(case=case.id, frozen=frozen)
    proof = tmp_path / "proof"
    (proof / "dev").mkdir(parents=True)
    lock = dict(
        labels=dict(dev=fingerprint([asdict(c) for c in cases])),
        model="test",
        weights="synthetic",
        device="none",
        seed=5801,
        generation=dict(output_tokens=16),
    )
    write(proof / "manifest.json", lock)
    path = proof / "dev" / "input.json"
    write(
        path,
        dict(manifest=fingerprint(lock), items=[entry for _, entry in table.values()]),
    )
    monkeypatch.setattr(op, "ARCHIVE", fingerprint(lock))
    monkeypatch.setattr(op, "DEV_SHA", sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(op, "SCHEDULE_SHA", fingerprint(probe.schedule(table)))
    monkeypatch.setattr(
        op, "cases", lambda split: cases if split == "dev" else pytest.fail("dev only")
    )
    monkeypatch.setattr(selector, "public_hints", lambda case: (("外套",),))
    monkeypatch.setattr(slate, "replay", None)
    monkeypatch.setattr(study, "inputs", None)
    monkeypatch.setattr(worker, "host", None)
    return proof


def test_schedule_balances_conditions_and_uses_raw_two(archive):
    table, plan = op.design(archive)
    jobs = plan["schedule"]
    assert len(jobs) == 29 * 7
    for offset in range(7):
        assert sorted(Counter(j["condition"] for j in jobs[offset::7]).values()) == [
            4
        ] * 6 + [5]
    for key, (_, entry) in table.items():
        old = entry["frozen"]["groups"][0]["hints"]
        group = [j for j in jobs if j["case"] == key]
        assert len({j["condition"] for j in group}) == 7
        for j in group:
            assert set(j) == {"case", "condition", "hints", "menu", "labels", "ordered"}
        assert {
            (j["labels"], tuple(j["menu"]), j["ordered"], tuple(j["hints"]))
            for j in group
        } == {
            (labels, menu, False, tuple(old))
            for labels in ("AB", "BA")
            for menu in ((10001, 10002), (10002, 10001))
        } | {
            ("AB", (10001, 10002), True, tuple(old)),
            ("AB", (10001, 10002), False, ("外套",)),
            ("AB", (10002, 10001), False, ("外套",)),
        }
    cells = {j["condition"]: selector.basket(*op.request(j)) for j in jobs[:7]}
    base = cells["normal_ab"]
    assert base.render() == cells["ranked"].render()
    assert base.instruction() == cells["ranked"].instruction().replace(
        "候选已按相关性排序。", ""
    )
    assert (
        base.render().splitlines()[1:]
        == cells["swapped_ba"].render().splitlines()[2:0:-1]
    )
    for k, (c, entry) in table.items():
        entry["frozen"]["groups"][0]["allowed"] = []
        table[k] = (replace(c, targets=()), entry)
    assert op.schedule(table) == jobs


def test_overdue_reply_cannot_score():
    job = dict(menu=[10001, 10002], labels="BA", hints=[])
    late = dict(status="stop", reply="B", ms=90001)
    row = op.proposal(job, late, 10001, [10001])
    assert row["status"] == "timeout" and row["pick"] is None and not row["hit"]


def test_rejects_archive_drift(archive, monkeypatch):
    source = archive / "dev" / "input.json"
    data = source.read_bytes()
    source.write_bytes(data + b" ")
    with pytest.raises(ValueError, match="input"):
        op.design(archive)
    source.write_bytes(data)
    with monkeypatch.context() as m:
        m.setattr(op, "SCHEDULE_SHA", "0" * 64)
        with pytest.raises(ValueError, match="schedule"):
            op.design(archive)
    with monkeypatch.context() as m:
        original = op.cases("dev")
        m.setattr(op, "cases", lambda _: original[:-1])
        with pytest.raises(ValueError, match="labels"):
            op.design(archive)
    (archive / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        op.design(archive)


@pytest.mark.asyncio
async def test_collect_and_replay(archive, tmp_path, monkeypatch):
    out = tmp_path / "position"
    jobs = op.design(archive)[1]["schedule"]
    expected = iter(jobs)
    errors = iter(["?", "A,B", "timeout", "unavailable", "length"])

    async def generate(groups, labels, ordered, remaining):
        j = next(expected)
        assert (out / "manifest.json").exists()
        assert groups == ((tuple(j["hints"]), tuple(j["menu"])),)
        assert (labels, ordered, remaining) == (j["labels"], j["ordered"], 90)
        # Always choose letter A on old words and the same product on new words.
        reply = "A"
        if j["condition"] == "ranked":
            reply = next(errors, "B")
        elif j["hints"] == ["外套"]:
            reply = labels[j["menu"].index(10001)]
        if reply in ("timeout", "unavailable"):
            return dict(status=reply, reply=None, prompt=None, completion=None, ms=3)
        if reply == "length":
            return dict(status="length", reply="B", prompt=10, completion=16, ms=2)
        return dict(status="stop", reply=reply, prompt=10, completion=2, ms=1)

    monkeypatch.setattr(study, "private", lambda _: None)
    monkeypatch.setattr(selector, "generate", generate)
    await op.collect(archive, out, tmp_path)
    assert next(expected, None) is None
    monkeypatch.setattr(selector, "generate", None)
    with pytest.raises(FileExistsError):
        await op.collect(archive, out, tmp_path)
    result = op.audit(archive, out)
    assert result["no_hints"]["tasks"] == 17
    assert result["no_new_hints"]["tasks"] == 0
    all_rows = result["all"]
    assert all_rows["tasks"] == all_rows["target_in_menu"] == 29
    cells = all_rows["conditions"]
    assert cells["normal_ab"]["first"] == cells["normal_ab"]["letter_a"] == 29
    assert cells["normal_ba"]["first"] == 0
    assert cells["normal_ba"]["letter_a"] == cells["normal_ba"]["unauthorized"] == 29
    assert cells["normal_ba"]["hits"] == cells["normal_ba"]["unauthorized_hits"] == 1
    assert all(
        cells["ranked"][k] == 1
        for k in ("invalid", "abstain", "timeout", "unavailable", "length")
    )
    assert cells["ranked"]["valid"] == 24
    pairs = all_rows["pairs"]
    assert pairs["order_ab"]["both_first"] == pairs["order_ab"]["both_valid"] == 29
    assert pairs["order_ab"]["same_product"] == pairs["order_ba"]["both_first"] == 0
    assert pairs["labels_normal"]["same_letter"] == 29
    assert pairs["position_ab"]["same_product"] == 29
    assert pairs["order_new"]["both_hits"] == 28
    assert pairs["ranking_prompt"]["both_valid"] == 24
    assert result["cost"] == dict(
        model_calls=203,
        tokens=None,
        reported_tokens=2426,
        unknown_usage=2,
        model_ms=208,
        p95_ms=1,
    )

    path = out / "runs.jsonl"
    lines = path.read_text().splitlines()
    first = decode(lines[0])
    for bad in (lines[:-1], lines[::-1], lines + lines[:1], [lines[0], *lines[:-1]]):
        path.write_text("\n".join(bad))
        with pytest.raises(ValueError):
            op.audit(archive, out)
    for field, value in (("completion", 17), ("ms", 1.2)):
        changed = dict(first, model=dict(first["model"], **{field: value}))
        path.write_text("\n".join([encode(changed), *lines[1:]]))
        with pytest.raises(ValueError):
            op.audit(archive, out)
    path.write_text("\n".join(lines))
    plan = read(out / "manifest.json")
    plan["files"].clear()
    (out / "manifest.json").write_text(encode(plan))
    with pytest.raises(ValueError, match="plan"):
        op.audit(archive, out)
