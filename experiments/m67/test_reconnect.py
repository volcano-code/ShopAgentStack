"""Real UDS reconnect with interleaved owner IDs and a paged tail."""

import asyncio
import pytest
from . import reconnect


def test_http_disconnect_before_takeover_and_paged_resume():
    report = asyncio.run(reconnect.run())
    assert report["disconnect_observed"] is True
    assert report["versions"] == [1, 2]
    assert report["foreign_excluded"] == 3
    assert (report["ack"], report["first_resumed"]) == (3, 7)
    assert (report["head"], report["tail"], report["committed"]) == (3, 205, 208)
    assert report["pages"] == [100, 100, 5]
    assert report["duplicate_replay"] == report["missing_replay"] == 0
    assert report["wire_sha256"] == report["committed_sha256"]


@pytest.mark.parametrize(
    "lines",
    [
        ['data: {"id": 1}'],
        ["id: 1", 'data: {"id": 2}'],
        ["id: 1", 'data: {"id": true}'],
    ],
)
def test_malformed_wire_cursor_is_never_acknowledged(lines):
    with pytest.raises(ValueError):
        reconnect._frame(lines)
