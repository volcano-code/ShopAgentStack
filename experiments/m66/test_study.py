"""The comparison must be reproducible from clean sources and reject drift."""
import json
from shutil import copytree

import pytest

from . import study
from .cases import CASES


@pytest.fixture(scope="module")
def receipt(tmp_path_factory):
    path = tmp_path_factory.mktemp("m66") / "proof"
    report = study.run(path)
    assert study.audit(path) == report
    return path, report


def test_complete_equal_budget(receipt):
    path, report = receipt
    rows = [json.loads(line) for line in (path / "runs.jsonl").read_text().splitlines()]
    assert len(rows) == 3 * len(CASES)
    assert len({(r["id"], r["mode"]) for r in rows}) == len(rows)
    for case in CASES:
        block = [r for r in rows if r["id"] == case.id]
        assert len({str(r["tool_calls"]) for r in block}) == 1
        assert all(r["actual"] == case.expected and r["writes"] == 0 for r in block)
        assert all(r["usage"]["model_tokens"] == 0 for r in block)
    assert report["default"] == "single"
    arms = report["arms"]
    assert arms["fixed"]["roles"] > arms["on_demand"]["roles"] > arms["single"]["roles"] == 0
    with pytest.raises(FileExistsError):
        study.run(path)


@pytest.mark.parametrize("target", ["manifest.json","summary.json","cases.json","runs.jsonl"])
def test_reject_tamper(receipt, tmp_path, target):
    path = copytree(receipt[0], tmp_path/"modified")
    with (path / target).open("ab") as fp:
        fp.write(b" ")
    with pytest.raises(ValueError):
        study.audit(path)


def test_resealed_mismatch(receipt, tmp_path):
    path = copytree(receipt[0], tmp_path / "modified")
    records = path/"runs.jsonl"
    rows = [json.loads(x) for x in records.read_text().splitlines()]
    rows[0]["actual"]["picks"] = [999]
    records.write_bytes(b"".join(study.encode(r)+b"\n" for r in rows))
    manifest = json.loads((path/"manifest.json").read_text())
    manifest["files"]["runs.jsonl"] = study.sha256(records.read_bytes()).hexdigest()
    (path/"manifest.json").write_bytes(study.encode(manifest)+b"\n")
    with pytest.raises(ValueError):
        study.audit(path)
