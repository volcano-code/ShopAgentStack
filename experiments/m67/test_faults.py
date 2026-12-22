"""Exercise the actual two-process crash probe and the offline-only CLI."""

import json
import sys

import pytest

from tools.shop_e2e import m54_faults


def test_disconnected_reader_resumes_after_executor_exit(tmp_path, monkeypatch):
    result = tmp_path / "probe.json"
    monkeypatch.setattr(sys, "argv", ["faults", "--scenario", "lease", "--out", str(result)])
    m54_faults.main()
    report = json.loads(result.read_text(encoding="utf-8"))
    assert (report["workers"], report["first_claims"], report["injected_exit"]) == (2, 1, 67)
    assert report["versions"] == [1, 2]
    assert report["durable_before_exit"] == report["retried_ids"][:2] == [3, 4]
    assert report["sse"] == {
        "transport": "asgi_body_iterator", "ack": 3, "head": [1, 2, 3],
        "tail": [4, 5, 6, 7], "committed": list(range(1, 8)),
    }
    assert report["stale_rejected"] == dict(renew=True, event=True, completion=True, failure=True)
    assert report["duplicate_completion_rejected"] is True
    assert report["terminals"] == report["snapshot_writes"] == report["answers"] == 1
    assert report["duplicate_replay"] == report["missing_replay"] == 0
    assert report["duplicate_terminals"] == report["duplicate_writes"] == 0
    with pytest.raises(FileExistsError):
        m54_faults.main()


@pytest.mark.parametrize("args", [["lease", "--state", "unused"], ["http"], ["milvus"]])
def test_do_not_mix_isolated_and_demo_modes(tmp_path, monkeypatch, args):
    result = tmp_path / "unwritten.json"
    monkeypatch.setattr(sys, "argv", ["faults", "--scenario", *args, "--out", str(result)])
    with pytest.raises(SystemExit) as error:
        m54_faults.main()
    assert error.value.code == 2
    assert not result.exists()
