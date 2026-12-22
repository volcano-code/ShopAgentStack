from dataclasses import replace
import pytest
from shop_agent_stack.task_plan import TaskEvent, change, next_step, parse, TaskState

START = "我有背包，藏蓝晴雨伞必需，营地灯可选，预算300元"


def goal(strategy="fixed"):
    return change(None, parse(START), "task-1", strategy)


def test_control_is_separate_from_the_frozen_goal():
    first = goal()
    assert first.budget == 30000 and first.required == ("晴雨 三折晴雨伞",)
    assert first.color == "藏蓝色" and first.optional == ("暮营 便携营地灯",)
    revised = change(first, parse("预算改为200元"), "turn", "fixed")
    assert revised.budget == 20000 and revised.goal_version == 2
    paused = change(revised, parse("暂停任务"), "turn", "fixed")
    assert paused.status == "waiting"
    resumed = change(TaskState.load(paused.dump()), parse("继续任务"), "turn", "fixed")
    assert resumed.goal_version == 2 and resumed.version == 4
    assert resumed.required == first.required and resumed.optional == first.optional
    mandatory = change(resumed, parse("两件都必需"), "turn", "fixed")
    assert (
        len(mandatory.required) == 2
        and not mandatory.optional
        and mandatory.color == first.color
    )
    stopped = change(mandatory, parse("取消任务"), "turn", "fixed")
    with pytest.raises(ValueError):
        change(stopped, parse("继续任务"), "turn", "fixed")


@pytest.mark.parametrize(
    "q",
    [
        "我有背包，雨具必需，照明可选，预算300元",
        "藏蓝色三折晴雨伞必须，便携营地灯可选，预算228.01元",
        "晴雨伞必选，营地灯必选，预算228元",
        "眼罩必需，U 形旅行枕可选，预算118元",
    ],
)
def test_explicit_roles(q):
    assert parse(q).kind == "start"


@pytest.mark.parametrize(
    "q",
    [
        START + "，发给我手机",
        START + "，下单",
        START + "，不要灯",
        START + "，两把",
        START + "，预算100元",
        START.replace("300", "0"),
        START.replace("300", "-1"),
        START.replace("300", "30.009"),
        START.replace("晴雨伞", "眼镜"),
        START.replace("营地灯", "晴雨伞"),
    ],
)
def test_rejects_unknown_or_ambiguous_requirements(q):
    with pytest.raises(ValueError):
        parse(q)


def test_registration_fencing_and_no_invented_upgrades():
    first = goal()
    result = next_step(first, TaskEvent("begin"))
    assert result.action == "search_first"
    with pytest.raises(ValueError):
        next_step(first, TaskEvent("submit_after_sale"))
    with pytest.raises(ValueError):
        next_step(first, TaskEvent("read_second"))
    with pytest.raises(ValueError):
        TaskState.load({**first.dump(), "authorization": "yes"})
    with pytest.raises(ValueError):
        TaskState.load(dict(first.dump(), budget=True))
    assert first.goal_version == 1 and first.replans == 0
    for strategy, action in [("fixed", "search_second"), ("dynamic", "read_first")]:
        s = replace(first, strategy=strategy)
        d = next_step(
            next_step(s, TaskEvent("begin")).state, TaskEvent("search_first", "ok")
        )
        assert d.action == action
