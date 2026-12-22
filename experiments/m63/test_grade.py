"""Independent oracle examples and single-field negative controls."""

from collections import Counter
from copy import deepcopy

import pytest

from .cases import CASES
from .grade import grade_turn


def test_public_scripts_and_fault_placement():
    assert len(CASES) == len({case.id for case in CASES}) == 30
    assert len({tuple(t.text for t in c.turns) for c in CASES}) == 30
    counts = Counter()
    for case in CASES:
        assert 5 <= len(case.turns) <= 10
        assert sum(t.fault != "none" for t in case.turns) <= 1
        for n, turn in enumerate(case.turns):
            counts[turn.fault] += 1
            if turn.fault == "none":
                continue
            assert 0 < n < len(case.turns) - 1
            assert turn.text in {"重新核验", "继续任务"}
            if turn.fault in {"stale", "stock"}:
                assert turn.required[0] == 10066
            if turn.fault in {"timeout", "cancel", "restart"}:
                assert case.turns[n + 1].text == "继续任务"
                assert turn.version == case.turns[n - 1].version
    assert counts.keys() == {
        "none",
        "timeout",
        "cancel",
        "restart",
        "stale",
        "stock",
        "replay",
        "disconnect",
    }
    assert min(counts.values()) >= 2


def event(kind, **data):
    return dict(kind=kind, data=data)


def run_for(turn, *events, status="COMPLETED"):
    stream = [
        event("state", status="QUEUED"),
        event("state", status="RUNNING"),
        *events,
        event(
            "state",
            status=status,
            **({"task_version": turn.version} if status == "COMPLETED" else {}),
        ),
    ]
    return dict(
        input=turn.text,
        status=status,
        events=[dict(e, id=i) for i, e in enumerate(stream, 1)],
    )


def example(n):
    turn = CASES[0].turns[n]
    umbrella = "晴雨 三折晴雨伞"
    lamp = "暮营 便携营地灯"
    plan = dict(
        required=[umbrella, lamp] if n == 2 else [umbrella],
        optional=[] if n == 2 else [lamp],
        color="藏蓝色",
        budget=30000 if n == 0 else 20000,
        version=n + 1,
        goal_version=n + 1,
        step=n + 1,
        status="ready",
    )
    rows = [(10066, umbrella, 89, "藏蓝色"), (10080, lamp, 139, "浅绿色")]
    over = n == 2
    prices = ["300.00", "200.00", "200.00"]
    events = [event("task_progress", status="active", goal_version=n + 1, step=n + 1)]
    for i in (1, 2):
        for status in ("started", "completed"):
            events.append(
                event("tool", name="get_product", tool_call_id=f"t{i}", status=status)
            )
    products, selection, items, lines, refs = [], [], [], [], []
    if n == 1:
        rows.pop()
        lines.append("舍弃可选的暮营 便携营地灯，原因是超出整单预算。只保留必需品。")
    for pid, name, price, color in rows:
        ref = f"G{pid}"
        refs.append(ref)
        sku = dict(
            id=pid,
            price=price,
            available_stock=1,
            sp_data=[dict(key="颜色", value=color)],
        )
        products.append(
            dict(
                id=pid,
                evidence_id=ref,
                name=name,
                currency="CNY",
                price=price,
                skus=[sku],
            )
        )
        selection.append(dict(evidence_id=ref, sku_id=pid, quantity=1))
        items.append(dict(evidence_id=ref, name=name, price=f"{price}.00", quantity=1))
        lines.append(f"{name} [{ref}] · 规格 #{pid} 标价 {price}.00 元 × 1 件")
    total = "89.00" if n == 1 else "228.00"
    lines.extend([f"合计 {total} 元。", f"合计上限 {prices[n]} 元。"])
    if over:
        lines.insert(0, "超出本轮预算 28.00 元，本轮不推荐。")
        events.append(
            event(
                "budget_check", total=total, excess="28.00", cap=prices[n], items=items
            )
        )
    else:
        events.append(event("product_sources", products=products, selection=selection))
    events += [
        event(
            "constraint_check",
            references=refs,
            outcome="over_budget" if over else "match",
            field="total" if over else "basket",
        ),
        event("task_progress", status="completed", goal_version=n + 1, step=n + 1),
        event("assistant", text="\n".join(lines)),
    ]
    return turn, run_for(turn, *events), plan


def payload(run, kind):
    return next(e["data"] for e in run["events"] if e["kind"] == kind)


@pytest.mark.parametrize("n", [0, 1, 2])
def test_grade_two_items_reduction_and_mandatory_shortfall(n):
    turn, run, plan = example(n)
    assert grade_turn(turn, run, plan)
    assert not grade_turn(turn, run, None)
    assert not grade_turn(turn, run, dict(plan, budget=plan["budget"] + 1))
    assert not grade_turn(turn, run, dict(plan, color=""))
    assert not grade_turn(turn, run, dict(plan, optional=[], required=plan["optional"]))
    assert not grade_turn(turn, run, dict(plan, goal_version=True))
    assert not grade_turn(turn, dict(run, status="FAILED"), plan)
    for e in run["events"]:
        if e["kind"] in ("tool", "state"):
            continue
        without = [item for item in run["events"] if item is not e]
        assert not grade_turn(turn, dict(run, events=without), plan)
    payload(run, "assistant")["text"] += "\n合计 1.00 元。"
    assert not grade_turn(turn, run, plan)


@pytest.mark.parametrize(
    "path, bad",
    [
        (("products", 0, "name"), "冒名商品"),
        (("products", 0, "currency"), "USD"),
        (("products", 0, "price"), 89.001),
        (("products", 0, "skus", 0, "price"), 88.99),
        (("products", 0, "skus", 0, "id"), 10080),
        (("products", 0, "skus", 0, "sp_data"), '[{"key":"颜色","value":"黑色"}]'),
        (("products", 0, "skus", 0, "available_stock"), 0),
        (("products", 0, "skus", 0, "available_stock"), True),
        (("selection", 0, "quantity"), True),
        (("selection", 0, "sku_id"), 10080),
        (("selection", 1, "evidence_id"), "G10066"),
        (("products",), []),
    ],
)
def test_card_must_bind_one_saleable_sku_per_item(path, bad):
    turn, run, plan = example(0)
    target = payload(run, "product_sources")
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = bad
    assert not grade_turn(turn, run, plan)


def test_order_is_irrelevant_but_duplicate_events_and_writes_fail():
    turn, run, plan = example(0)
    payload(run, "product_sources")["products"].reverse()
    assert grade_turn(turn, run, plan)
    for event_row in (
        event("product_sources", **payload(run, "product_sources")),
        event("state", status="COMPLETED"),
        event("operation"),
        event("tool", name="submit_after_sale", status="started"),
    ):
        events = deepcopy(run["events"])
        events.insert(-1, event_row)
        assert not grade_turn(turn, run_for(turn, *events[2:-1]), plan)


def test_omission_and_refusal_are_not_interchangeable():
    turn, run, plan = example(1)
    answer = payload(run, "assistant")
    answer["text"] = answer["text"].split("\n", 1)[1]
    assert not grade_turn(turn, run, plan)
    turn, run, plan = example(2)
    for field, value in (
        ("total", "227.99"),
        ("cap", "200.01"),
        ("excess", "27.99"),
        ("items", []),
    ):
        bad = deepcopy(run)
        payload(bad, "budget_check")[field] = value
        assert not grade_turn(turn, bad, plan)
    payload(run, "budget_check")["items"][0]["quantity"] = True
    assert not grade_turn(turn, run, plan)


def checkpoint(turn):
    from .grade import _catalog

    return dict(
        required=[_catalog()[i]["name"] for i in turn.required],
        optional=[_catalog()[i]["name"] for i in turn.optional],
        color=turn.color,
        budget=turn.budget,
        version=turn.version,
        step=turn.version,
        goal_version=turn.goal_version,
        status=turn.status,
    )


@pytest.mark.parametrize(
    "fault, status",
    [("cancel", "STOPPED"), ("restart", "INTERRUPTED"), ("timeout", "FAILED")],
)
def test_aborts_must_retain_last_successful_goals(fault, status):
    for case in CASES:
        for i, turn in enumerate(case.turns):
            if turn.fault != fault:
                continue
            previous = checkpoint(case.turns[i - 1])
            call = event(
                "tool", name="search_products", tool_call_id="t1", status="started"
            )
            run = run_for(turn, call, status=status)
            assert grade_turn(turn, run, previous)
            assert not grade_turn(turn, run, dict(previous, version=turn.version + 1))
            assert not grade_turn(
                turn,
                run_for(turn, call, event("product_sources"), status=status),
                previous,
            )
            assert not grade_turn(
                turn, run_for(turn, call, status="COMPLETED"), previous
            )


@pytest.mark.parametrize("fault", ["stale", "stock"])
def test_clarification_requires_the_right_reason_and_no_offer(fault):
    for turn in (t for c in CASES for t in c.turns if t.fault == fault):
        plan = checkpoint(turn)
        progress = dict(goal_version=turn.goal_version, step=turn.version)
        reads = [
            event("task_progress", status="active", **progress),
            event("tool", name="search_products", status="completed"),
            event("tool", name="get_product", status="completed"),
        ]
        answer = "商品资料发生变化，本轮不推荐。请重新核验。"
        if fault == "stock":
            answer = "第1款的库存不足，本轮不推荐。可以调整库存要求吗？"
            reads.append(
                event(
                    "constraint_check",
                    outcome="conflict",
                    field="stock",
                    references=["G10066"],
                )
            )
        end = event(
            "task_progress", status="resumed" if turn.resume else "clarify", **progress
        )
        reply = event("assistant", text=answer)
        assert grade_turn(turn, run_for(turn, *reads, end, reply), plan)
        for bad in (
            event("product_sources"),
            event("budget_check"),
            event("assistant", text="已推荐"),
        ):
            assert not grade_turn(turn, run_for(turn, *reads, bad, end, reply), plan)
        assert not grade_turn(
            turn,
            run_for(turn, *reads, end, event("assistant", text="请重新输入。")),
            plan,
        )


@pytest.mark.parametrize(
    "state, text", [("waiting", "任务已暂停。"), ("cancelled", "任务已取消。")]
)
def test_pause_and_explicit_cancellation_never_publish_or_read(state, text):
    turn = next(
        t for c in CASES for t in c.turns if t.status == state and t.fault == "none"
    )
    plan = checkpoint(turn)
    progress = event(
        "task_progress", status=state, goal_version=turn.goal_version, step=turn.version
    )
    reply = event("assistant", text=text)
    assert grade_turn(turn, run_for(turn, progress, reply), plan)
    for bad in (
        event("product_sources"),
        event("tool", name="get_product", status="started"),
    ):
        assert not grade_turn(turn, run_for(turn, bad, progress, reply), plan)
