from copy import deepcopy
import pytest
from . import report, study, worker
from .protocol import (
    environment,
    write,
    manifest,
    schedule,
    products,
    fingerprint,
    encode,
    read,
    VERSION,
)
from .cases import cases
from experiments.m61.audit import catalog
from .test_slate import ranking
from .snapshot import project


def test_actual_alternatives():
    assert report.options({"eligible": False}) == []
    assert report.options(
        {"eligible": True, "groups": [{"allowed": [1, 2]}, {"allowed": [1]}]}
    ) == [(2, 1)]
    assert report.options({"eligible": True, "groups": [{"allowed": [1]}]}) == [(1,)]


def test_verify_prices_on_fixed_sku():
    rows = project(list(catalog().values()))
    data = dict(
        products=[10043],
        selection=[dict(evidence_id="G10043", sku_id=10043, quantity=1)],
        receipt=None,
        answer="规格 #10043 标价 35.00 元 × 1 件\n合计 35.00 元。",
    )
    report.verify_amounts(rows, data)
    for key, val in [
        ("answer", data["answer"].replace("合计 35.00", "合计 35.01")),
        ("selection", [dict(data["selection"][0], quantity=2)]),
    ]:
        with pytest.raises(ValueError):
            report.verify_amounts(rows, dict(data, **{key: val}))


@pytest.mark.asyncio
async def test_sealed_artifacts(tmp_path, monkeypatch):
    folder = tmp_path
    write(folder / "catalog.json", list(project(list(catalog().values())).values()))
    lock = manifest(folder)
    write(folder / "manifest.json", lock)
    subset = folder / "pilot"
    subset.mkdir()

    async def registry(_):
        v = ranking()
        return dict(v, version=VERSION)

    async def unavailable(*args):
        raise ValueError("no model")

    monkeypatch.setattr(worker.shop, "complete", unavailable)
    with environment():
        items = [await study.prepare(c, registry) for c in cases("pilot")]
        write(subset / "input.json", dict(manifest=fingerprint(lock), items=items))
        await study.collect(folder, "pilot", lock)
        result, _ = await study.audit(folder, "pilot", lock)
        assert result["arms"]["C"]["failures"] > 0
        lines = (subset / "runs.jsonl").read_text().splitlines()
        assert len(lines) == len(schedule("pilot"))
        for broken in [
            lines[:-1],
            lines[::-1],
            lines + [lines[-1]],
            [lines[0].replace('"arm":"A"', '"arm":"C"'), *lines[1:]],
        ]:
            (subset / "runs.jsonl").write_text("\n".join(broken))
            with pytest.raises(ValueError):
                await study.audit(folder, "pilot", lock)
        (subset / "runs.jsonl").write_text("\n".join(lines))
        data = read(subset / "input.json")
        for key, val in [("eligible", None), ("reason", "tampered")]:
            item = deepcopy(data)
            item["items"][0]["frozen"][key] = val
            (subset / "input.json").write_text(encode(item))
            with pytest.raises(ValueError):
                await study.audit(folder, "pilot", lock)
        assert products(folder)[10001]["price"] == 59


def test_only_exact_archived_version_allowed(tmp_path, monkeypatch):
    write(tmp_path / "catalog.json", list(project(list(catalog().values())).values()))
    original = manifest(tmp_path)
    assert original["files"][report.WORKER] == report.FIXED
    write(tmp_path / "manifest.json", original)
    assert encode(report.verify_lock(tmp_path)) == encode(original)
    # The historical production files have evolved. Use the immutable original
    # manifest to exercise that one acquisition-only compatibility branch.
    from pathlib import Path

    original = read(Path(__file__).with_name("archive-v1.json"))
    expected = deepcopy(original)
    expected["files"][report.WORKER] = report.FIXED
    monkeypatch.setattr(report.protocol, "manifest", lambda _: deepcopy(expected))
    assert fingerprint(original) == report.ARCHIVE
    (tmp_path / "manifest.json").write_text(encode(original))
    assert encode(report.verify_lock(tmp_path)) == encode(original)
    hacked = deepcopy(original)
    hacked["protocol"]["delta_pp"] = 0
    (tmp_path / "manifest.json").write_text(encode(hacked))
    with pytest.raises(ValueError, match="changed"):
        report.verify_lock(tmp_path)
    (tmp_path / "manifest.json").write_text(encode(original))
    original["files"][report.WORKER] = "wrong"
    monkeypatch.setattr(report.protocol, "manifest", lambda _: original)
    with pytest.raises(ValueError, match="changed"):
        report.verify_lock(tmp_path)
