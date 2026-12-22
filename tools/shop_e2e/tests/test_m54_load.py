import pytest


def test_only_disposable_fixture_on_localhost():
    from tools.shop_e2e.m54_load import target

    options = dict(fixture=True, model_network=False, port=18054)
    assert target(options) == "http://127.0.0.1:18054"
    for change in [
        dict(fixture=False),
        dict(port=True),
        dict(port=0),
        dict(port="80@example.org"),
        dict(model_network=True),
    ]:
        with pytest.raises(ValueError):
            target(options | change)


def test_load_plan_preserves_duration_and_replicates():
    from tools.shop_e2e.m54_load import schedule

    jobs = list(schedule())
    assert len(jobs) == 12
    assert {(c, r) for c, r, w, m in jobs} == {(c, r) for c in [1, 4, 8, 16] for r in [1, 2, 3]}
    assert all(w == 60 and m == 300 for c, r, w, m in jobs)


def test_resume_uses_full_history_and_requires_one_terminal():
    from tools.shop_e2e.m54_faults import verify_resume

    e = [
        dict(id=1, kind="state", data={"status": "QUEUED"}),
        dict(id=4, kind="state", data={"status": "COMPLETED"}),
    ]
    assert verify_resume(e[:1], e[1:], e) == 2
    for rest in [e, [], [dict(e[1], id=7)], [dict(e[1], data={"status": "FAILED"})]]:
        with pytest.raises(ValueError):
            verify_resume(e[:1], rest, e)


def test_outage_always_attempts_restoration_even_on_probe_failure():
    from tools.shop_e2e.m54_faults import disruption

    commands = []

    def execute(*args):
        commands.append(args)

    with pytest.raises(TimeoutError):
        with disruption(execute, "policy-planner"):
            raise TimeoutError()
    assert commands == [("stop", "policy-planner"), ("start", "policy-planner")]
    with pytest.raises(ValueError):
        with disruption(execute, "other-service"):
            pass
    assert len(commands) == 2


def test_drain_readback_uses_real_store_states(tmp_path):
    import sqlite3
    from tools.shop_e2e.m54_load import DRAIN_QUERY

    with sqlite3.connect(tmp_path / "active.sqlite") as db:
        db.execute("create table runs(status text)")
        db.executemany(
            "insert into runs values(?)",
            [
                (s,)
                for s in [
                    "QUEUED",
                    "STOPPING",
                    "RUNNING",
                    "CONFIRMING",
                    "STOPPED",
                    "COMPLETED",
                    "FAILED",
                    "WAITING_CONFIRMATION",
                ]
            ],
        )
        assert db.execute(DRAIN_QUERY).fetchone() == (4,)


def test_m512_refund_replay_only_on_named_local_demo():
    from tools.shop_e2e.m54_refund import disposable

    flags = dict(local_shopping=True, local_planner=True, product_recall=True,
                 fixture=True, model_network=False)
    assert disposable("m512-demo", flags)
    assert not disposable("m512-existing", flags)
    for key in flags:
        assert not disposable("m512-demo", flags | {key: not flags[key]})
        assert not disposable("m512-demo", {k: v for k, v in flags.items() if k != key})
