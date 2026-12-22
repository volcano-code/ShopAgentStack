import pytest
from .pairs import score, audit, schedule, protocol, suite


def test_budget_and_abstention_distinguish_wrong_selection():
    row = dict(
        selected="A",
        published="",
        status="over_budget",
        calls=["search_products", "get_product"],
        tokens=0,
        model=0,
        ms=4,
    )
    assert score(row, "!A")
    assert not score(row, "!B") and not score(row, "?")
    assert not score(dict(row, status="clarify", selected="", calls=[]), "!A")
    assert not score(dict(row, status="detail", published="A"), "!A")
    assert not score(dict(row, status="error", selected="", calls=[]), "?")
    assert not score(dict(row, tokens=None), "!A")
    assert not score(dict(row, calls=["preview_after_sale"]), "!A")


def test_complete_pairing():
    tasks = suite("fresh")
    assert len(tasks) >= 30
    assert len(schedule(tasks)) == 4 * len(tasks)
    with pytest.raises(ValueError):
        audit([], tasks, protocol("fresh"))


def test_order_is_balanced_and_worker_never_gets_labels():
    from .pairs import ARMS

    tasks = suite("fresh")
    jobs = schedule(tasks)
    for pos in range(4):
        assert all(
            sum(job[1] == arm for job in jobs[pos::4]) == len(tasks) // 4
            for arm in ARMS
        )
    assert schedule([(g, p, q, "?") for g, p, q, _ in tasks]) == jobs


def test_offline_gate_rejects_wrong_release_and_tampering():
    from .pairs import catalog, READS, PAIR

    tasks = suite("fresh")
    lock = protocol("fresh")
    items = catalog()
    rows = []
    for i, arm, _, _ in schedule(tasks):
        label = tasks[i - 1][3]
        picks = label.strip("!?")
        if arm == "rule" and i in (1, 2):
            picks = ""
        pub = "" if label.startswith("!") else picks
        rows.append(
            dict(
                case=i,
                arm=arm,
                selected=picks,
                published=pub,
                model=int(arm == "model"),
                tokens=15 if arm == "model" else 0,
                ms=2,
                status=(
                    "clarify"
                    if not picks
                    else "over_budget"
                    if not pub
                    else "detail"
                    if len(pub) == 1
                    else "compare"
                ),
                facts=[[items[k][0], items[k][1]["price"], "a" * 64] for k in picks],
                calls=PAIR if len(picks) == 2 else READS if picks else [],
            )
        )
    assert audit(rows, tasks, lock)["eligible"]
    with pytest.raises(ValueError):
        audit(rows, tasks, dict(lock, net_min=1))
    with pytest.raises(ValueError):
        audit([rows[1], *rows[1:]], tasks, lock)
    with pytest.raises(ValueError):
        audit([dict(rows[0], calls=["write"]), *rows[1:]], tasks, lock)
    other = next(r for r in rows if r["arm"] == "hybrid" and r["selected"] == "J")
    idx = next(i for i, r in enumerate(rows) if r["arm"] == "hybrid" and r["case"] == 1)
    rows[idx] = dict(other, case=1)
    result = audit(rows, tasks, lock)
    assert result["arms"]["hybrid"]["wrong"] == [1] and not result["eligible"]
    rows[idx]["facts"] = [[items["J"][0], "0.01", "a" * 64]]
    with pytest.raises(ValueError):
        audit(rows, tasks, lock)
