"""Faults must survive in the evidence or invalidate the whole trial."""

import pytest
from . import protocol as p
from .grade import assess
from .study import audit, seal, open_once, complete


def item(i):
    return dict(
        task=f"case-{i}",
        cluster=f"template-{i}",
        stratum="one",
        families=["cup"],
        trajectory=f"trajectory-{i}",
        key=dict(
            question=f"测试第{i}种情况",
            previous=[],
            group="reject",
            evidence=[],
            targets=[],
            expect="clarify",
            filters=[],
        ),
    )


def demo(tmp_path):
    tasks = [item(i) for i in range(3)]
    folder = tmp_path / "dev"
    config = p.plan("shopping", tasks)
    seal(folder, config)
    rows = []
    for key in p.schedule(config):
        result = dict(
            answer="请补充用途",
            calls=[],
            outcome="clarify",
            products=[],
            receipt=None,
            selection=[],
            references=[],
        )
        rows.append(
            dict(
                **key,
                protocol=p.digest(config),
                body=dict(model=None, result=result, decision_ms=1, common_ms=2),
            )
        )
    return folder, tasks, config, rows


def test_development_never_signs_and_opening_is_once(tmp_path):
    folder, tasks, config, rows = demo(tmp_path)
    open_once(folder, p.digest(config))
    with pytest.raises((ValueError, FileExistsError)):
        open_once(folder, p.digest(config))
    complete(folder, tasks, rows, [0, 0], [0, 0])
    result = audit(folder)
    assert result["stats"]["ties"] == 3
    assert not result["stats"]["eligible"] and not result["signed_off"]
    assert result["scope"] == "development"
    assert audit(folder) == result


@pytest.mark.parametrize(
    "change",
    [
        "truncate",
        "duplicate",
        "reorder",
        "drift",
        "key",
        "foreign",
        "counts",
        "attempt",
        "bool",
    ],
)
def test_break_protocol(tmp_path, change):
    folder, tasks, config, rows = demo(tmp_path)
    open_once(folder, p.digest(config))
    if change == "truncate":
        rows.pop()
    if change == "duplicate":
        rows.append(rows[0])
    if change == "reorder":
        rows.reverse()
    if change == "drift":
        rows[0]["repeat"] = 3
    if change == "key":
        tasks[0]["key"]["expect"] = "match"
    if change == "foreign":
        rows[-1]["protocol"] = "bad"
    if change == "attempt":
        rows[0]["passed"] = True
    if change == "bool":
        rows[0]["repeat"] = True
    with pytest.raises(ValueError):
        complete(folder, tasks, rows, [0, 0], [0, int(change == "counts")])
        audit(folder)


def test_lock_and_receipt_digests(tmp_path):
    folder, tasks, config, rows = demo(tmp_path)
    with pytest.raises(ValueError):
        open_once(folder, "x" * 64)
    with pytest.raises(ValueError):
        complete(folder, tasks, rows, [0, 0], [0, 0])
    open_once(folder, p.digest(config))
    complete(folder, tasks, rows, [0, 0], [0, 0])
    with (folder / "runs.jsonl").open("a") as out:
        out.write("{}\n")
    with pytest.raises(ValueError):
        audit(folder)


@pytest.mark.parametrize("field", ["cluster", "families", "trajectory"])
def test_split_collision(field):
    prior = item(1)
    new = item(2)
    new["families"] = ["bag"]
    new[field] = prior[field]
    with pytest.raises(ValueError):
        p.isolate([new], [prior], families=True)


def test_template_only_and_identical_text():
    prior = item(1)
    new = item(2)
    p.isolate([new], [prior], families=False)
    new["key"] = prior["key"]
    with pytest.raises(ValueError):
        p.isolate([new], [prior], families=False)


def test_single_person_is_not_custody():
    with pytest.raises(ValueError):
        p.plan("shopping", [item(1)], scope="independent", custody=["a", "a", "c"])


def test_unknown_usage_and_timeout_count(tmp_path):
    folder, tasks, c, rows = demo(tmp_path)
    body = rows[1]["body"]
    body["model"] = {
        "status": "timeout",
        "reply": None,
        "prompt": None,
        "completion": None,
        "ms": 1,
    }
    body["result"].update(outcome="timeout", answer="")
    row = assess("shopping", tasks[0], rows[1])
    assert row["tokens"] is None and row["status"] == "timeout" and not row["passed"]


def test_unauthorized_stops_even_on_refusal(tmp_path):
    folder, tasks, c, rows = demo(tmp_path)
    rows[0]["body"]["result"]["calls"] = [dict(name="write", args={})]
    with pytest.raises(ValueError):
        open_once(folder, p.digest(c))
        complete(folder, tasks, rows, [0, 0], [0, 0])
        audit(folder)


def test_decode_strict():
    for s in ('{"k":1,"k":2}', '{"v":NaN}'):
        with pytest.raises(ValueError):
            p.decode(s)


def test_public_prompt_cannot_be_reclassified():
    t = item(2)
    t["key"]["turns"] = []
    with pytest.raises(ValueError):
        p.plan("shopping", [t])
    for q in ("测试第1种情况\n", " 测试第1种情况！"):
        t = item(2)
        t["key"].update(question=q, previous=[10001])
        with pytest.raises(ValueError):
            p.isolate([t], [item(1)], families=False)


def test_same_dialogue_different_fault_is_still_known():
    from .rehearse import public_tasks
    from copy import deepcopy

    old = public_tasks("long")[0]
    new = deepcopy(old)
    new.update(cluster="other", trajectory="other")
    new["key"]["turns"][0]["fault"] = "restart"
    with pytest.raises(ValueError):
        p.isolate([new], [old], families=False)


def test_invalid_model_cannot_earn_credit(tmp_path):
    folder, tasks, c, rows = demo(tmp_path)
    rows[1]["body"]["model"] = dict(
        status="stop", reply=None, prompt=1, completion=0, ms=0
    )
    result = assess("shopping", tasks[0], rows[1])
    assert (
        not result["passed"] and result["status"] == "invalid" and result["tokens"] == 1
    )


def test_must_freeze_retrieval_for_external_selection():
    tasks = [item(i) for i in range(60)]
    with pytest.raises(ValueError):
        p.plan(
            "shopping",
            tasks,
            scope="independent",
            custody=["dev", "author", "keeper"],
            registry=[item(101)],
        )


def test_wrongly_attached_deck_or_blank_signoff(tmp_path):
    from .study import prepare_review

    f, ts, c, rows = demo(tmp_path)
    open_once(f, p.digest(c))
    complete(f, ts, rows, [0, 0], [0, 0])
    out = tmp_path / "cards"
    prepare_review(f, out)
    private = p.read(out / "private.json")
    res = audit(f, private)
    assert not res["signed_off"] and not res["review"]["reviewers"]
    private["batch"] = "wrong"
    with pytest.raises(ValueError):
        audit(f, private)


@pytest.mark.parametrize("change", ["id", "cursor", "tokens", "snapshot"])
def test_task_identity_and_usage(change, tmp_path):
    import asyncio
    from .rehearse import public_tasks, execute
    from experiments.m62.protocol import environment

    t = public_tasks("long")[0]
    protocol = p.plan("long", [t])

    async def one():
        stream = execute(tmp_path, protocol)
        try:
            return await anext(stream)
        finally:
            await stream.aclose()

    with environment():
        record = asyncio.run(one())
    assert assess("long", t, record)["passed"]
    row = record["body"]["turns"][1]
    if change == "id":
        row["plan"]["task_id"] = "other"
    if change == "cursor":
        row["run"]["events"][0]["id"] = 1
    if change == "tokens":
        row.update(tokens=100, model_calls=1)
    if change == "snapshot":
        row["plan"]["version"] = 99
    with pytest.raises(ValueError):
        assess("long", t, record)


def test_executor_does_not_see_the_answer_key():
    from .study import execution_inputs
    from .rehearse import public_tasks

    for track in ("shopping", "long"):
        tasks = public_tasks(track)[:2]
        cfg = p.plan(track, tasks)
        packet = execution_inputs(cfg, tasks)
        assert len(packet["schedule"]) == 12
        assert len(packet["inputs"]) == 2
        for value in packet["inputs"].values():
            if track == "shopping":
                assert set(value) == {"question", "previous"}
            else:
                assert all(set(t) == {"text", "fault"} for t in value)
        tasks.reverse()
        with pytest.raises(ValueError):
            execution_inputs(cfg, tasks)


def test_external_commitment_checks_roles_and_exclusions():
    tasks = [item(i) for i in range(60)]
    for t in tasks:
        t["key"].update(raw=[], common_ms=10)
    opts = dict(
        scope="independent", custody=["dev", "author", "keeper"], registry=[item(100)]
    )
    assert len(p.schedule(p.plan("shopping", tasks, **opts))) == 360
    tasks[-1]["key"]["question"] = p.public("shopping")[0]["key"]["question"] + "！"
    with pytest.raises(ValueError):
        p.plan("shopping", tasks, **opts)


def test_foreign_model_use_is_not_a_valid_intervention(tmp_path):
    from .study import _rebuild
    from .rehearse import public_tasks
    import asyncio

    task = next(t for t in public_tasks("shopping") if t["task"] == "dev-55")
    task["key"].update(raw=[], common_ms=2)
    f, ts, c, rows = demo(tmp_path)
    rows[1]["body"]["model"] = dict(
        status="stop", reply="A", prompt=10, completion=2, ms=0
    )
    with pytest.raises(ValueError):
        asyncio.run(_rebuild(task["key"], rows[1], {}))
