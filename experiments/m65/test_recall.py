"""M6.5 deterministic replay and integrity contracts. No provider or external fixture."""
import json

import pytest

from . import study
from .cases import CASES


@pytest.fixture(scope="module")
def receipt(tmp_path_factory):
    root = tmp_path_factory.mktemp("receipt") / "proof"
    report = study.run(root)
    assert report == study.audit(root)
    return root, report


def test_frozen_arms_and_gates(receipt):
    root, report = receipt
    assert len((root / "runs.jsonl").read_text().splitlines()) == 3 * len(CASES)
    assert report["arms"]["none"]["injected"] == 0
    for stats in report["arms"].values():
        assert stats["isolation_injections"] == stats["withdrawal_injections"] == 0
        assert stats["expiry_injections"] == stats["temporary_writes"] == 0
        assert stats["profile_changes"] == stats["task_changes"] == 0
        assert stats["irrelevant_injections"] == stats["wrong"] == 0
        assert stats["max_tokens"] <= 6000
    assert report["arms"]["combined"]["correct"] >= report["arms"]["structured"]["correct"] > 0
    with pytest.raises(FileExistsError):
        study.run(root)


@pytest.mark.parametrize("name", ["cases.json", "runs.jsonl", "summary.json", "manifest.json"])
def test_drift_fails_closed(receipt, tmp_path, name):
    from shutil import copytree
    root = copytree(receipt[0], tmp_path / "drift")
    target = root / name
    target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(ValueError):
        study.audit(root)


def test_missed_and_wrong_are_separate():
    row = {"actual":{"material":"玻璃"}, "expected":{"material":"玻璃","style":"简约"}}
    assert study.classify(**row) == "partial"
    assert study.classify({}, row["expected"]) == "missed"
    assert study.classify({"material":"陶瓷"}, row["expected"]) == "wrong"
    assert study.classify({}, {}) == "abstained"
    assert study.classify({"style":"简约"}, {}) == "irrelevant"
    assert study.classify(row["expected"], row["expected"]) == "correct"


def test_never_trust_resealed_results(receipt, tmp_path):
    from shutil import copytree
    import hashlib
    root = copytree(receipt[0], tmp_path / "drift")
    rows = [json.loads(line) for line in (root / "runs.jsonl").read_text().splitlines()]
    rows[0]["actual"] = {"style":"运动"}
    raw = b"".join(study.encode(row) + b"\n" for row in rows)
    (root / "runs.jsonl").write_bytes(raw)
    manifest = json.loads((root / "manifest.json").read_bytes())
    manifest["files"]["runs.jsonl"] = hashlib.sha256(raw).hexdigest()
    (root / "manifest.json").write_bytes(study.encode(manifest) + b"\n")
    with pytest.raises(ValueError):
        study.audit(root)
