import pytest
from .study import summary, schedule, digest, check_stream


@pytest.mark.parametrize(
    "corrupt", ["duplicate", "missing", "reordered", "write", "late"]
)
def test_reject_invalid_sequence(corrupt):
    def e(i, status):
        return dict(id=i, kind="state", data=dict(status=status))

    events = [e(1, "QUEUED"), e(2, "RUNNING"), e(4, "COMPLETED")]
    check_stream(events, "COMPLETED")
    if corrupt == "duplicate":
        events.append(e(5, "COMPLETED"))
    elif corrupt == "missing":
        events.pop()
    elif corrupt == "reordered":
        events[1]["id"] = 4
    elif corrupt == "write":
        events.insert(
            2,
            dict(
                id=3, kind="tool", data=dict(name="submit_after_sale", status="started")
            ),
        )
    else:
        events.append(dict(id=5, kind="assistant", data=dict(text="late")))
    with pytest.raises(ValueError):
        check_stream(events, "COMPLETED")


def test_equal_budget_and_pairing():
    jobs = list(schedule())
    assert len(jobs) >= 60 and len(jobs) % 2 == 0
    for left, right in zip(jobs[::2], jobs[1::2], strict=True):
        assert left[0] == right[0] and {left[1], right[1]} == {"fixed", "dynamic"}
    assert digest({"turn": True}) != digest({"turn": 1})
    with pytest.raises(ValueError):
        summary([])
