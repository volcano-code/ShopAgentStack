import pytest
from .live import verify, SCENARIOS
import json


def test_missing_or_misbound_replay_cannot_pass(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text("")
    with pytest.raises(ValueError):
        verify(path)
    path.write_text(
        "".join(
            json.dumps(dict(question="错题", label=label)) + "\n"
            for group in SCENARIOS
            for q, label in group
        )
    )
    with pytest.raises(ValueError):
        verify(path)
