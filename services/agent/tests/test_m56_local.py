"""Local generation only proposes schedules. No fixture fallback or transaction routing."""

import json
from uuid import uuid4
import pytest
import httpx
from shop_agent_stack import providers, runtime, app
from shop_agent_stack.harness import INSTRUCTIONS, _definition
from shop_agent_stack.store import Store, StoreError
from test_runtime import setup_runtime


def plan(strategy="plan_execute"):
    return [
        {"role": "system", "content": INSTRUCTIONS},
        {
            "role": "user",
            "content": json.dumps(
                dict(
                    strategy=strategy,
                    required=["order", "policy", "product"],
                    choose_one=[],
                    intent="parallel_then_dependent",
                    skills={"order": "PRIVATE"},
                    observations={},
                    tool_slots=8,
                )
            ),
        },
    ]


def test_opt_in_does_not_enable_external_planning(monkeypatch):
    monkeypatch.delenv("SHOP_AGENT_STACK_LOCAL_PLANNER", raising=False)
    monkeypatch.delenv("SHOP_AGENT_STACK_ENABLE_MODEL_PLANNING", raising=False)
    assert not any(p["id"] == "local_qwen" for p in providers.public_providers())
    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_PLANNER", "true")
    assert not runtime.model_planning_enabled("react")
    assert [p for p in providers.public_providers() if p["id"] == "local_qwen"] == [
        dict(
            id="local_qwen",
            model="Qwen3.5-2B",
            configured=True,
            label="本机只读规划",
            test=False,
        )
    ]
    assert "local_qwen" not in providers.PRESETS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "supervisor,strategy", [(False, "fixed"), (True, "fixed"), (False, "react")]
)
async def test_never_runs_local_as_dialogue_or_fixed(monkeypatch, supervisor, strategy):
    async def identity(token):
        return {"memberId": 1}

    monkeypatch.setattr(app, "identity", identity)
    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_PLANNER", "true")
    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_MODEL_PLANNING", "true")
    with pytest.raises(app.HTTPException) as e:
        await app.create_run(
            "uncreated",
            app.Message(
                provider="local_qwen",
                request_id=uuid4(),
                message="hello",
                supervisor=supervisor,
                strategy=strategy,
            ),
        )
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_malformed_model_response_cannot_start_transport(tmp_path, monkeypatch):
    from shop_agent_stack import local_planner as lp, tools

    store, _ = setup_runtime(tmp_path, monkeypatch)
    sid = store.new_session(1)["id"]
    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_PLANNER", "true")

    async def forbidden(*args, **kwargs):
        pytest.fail("no tools, no fixture")

    monkeypatch.setattr(providers, "fixture", forbidden)
    monkeypatch.setattr(tools, "call", forbidden)
    for kind in [
        "private",
        "repeated",
        "extra",
        "action",
        "missing",
        "offline",
        "truncated",
    ]:

        async def request(body):
            assert "PRIVATE" not in str(body) and "customer" not in str(body)
            if kind == "offline":
                raise httpx.ConnectError("PRIVATE")
            content = {
                "private": "PRIVATE",
                "repeated": '{"batches":[],"batches":[["product"]]}',
                "extra": '{"batches":[["product"]],"cost":2}',
                "action": '{"batches":[["submit_after_sale"]]}',
            }.get(kind, '{"batches":[["product"]]}')
            return dict(
                model="base",
                usage={}
                if kind == "missing"
                else dict(prompt_tokens=10, completion_tokens=4, total_tokens=14),
                choices=[
                    dict(
                        message=dict(role="assistant", content=content),
                        finish_reason="length" if kind == "truncated" else "stop",
                    )
                ],
            )

        monkeypatch.setattr(lp, "request", request)
        rid, _ = store.create_run(
            sid,
            1,
            kind,
            "customer PRIVATE 请推荐35元以内的水杯",
            "local_qwen",
            supervisor=True,
            strategy="react",
        )
        await runtime.execute(
            store,
            store.run(rid, 1),
            1,
            "synthetic-grant",
            supervisor=True,
            strategy="react",
        )
        events = store.events(rid)
        assert store.run_status(rid, 1) == "FAILED"
        assert "PRIVATE" not in str(events)
        assert len([e for e in events if e["kind"] == "usage"]) == 1
        assert not any(
            e["kind"] in ("tool", "operation", "preview", "assistant") for e in events
        )


@pytest.mark.asyncio
async def test_only_skill_state_is_forwarded(monkeypatch):
    from shop_agent_stack import local_planner as lp

    monkeypatch.setenv("SHOP_AGENT_STACK_LOCAL_PLANNER", "true")

    async def request(body):
        assert "PRIVATE" not in str(body)
        assert (
            body["model"] == "base"
            and body["max_tokens"] <= 128
            and body["temperature"] == 0
        )
        return dict(
            model="base",
            usage=dict(prompt_tokens=8, completion_tokens=4, total_tokens=12),
            choices=[
                dict(
                    message=dict(
                        role="assistant",
                        content='{"batches":[["order","policy"],["product"]]}',
                        reasoning_content="PRIVATE",
                    ),
                    finish_reason="stop",
                )
            ],
        )

    monkeypatch.setattr(lp, "request", request)
    message, usage = await providers.complete(
        "local_qwen", plan(), [_definition(["order", "policy", "product"])]
    )
    assert usage["total_tokens"] == 12 and usage["finish_reason"] == "tool_calls"
    assert "PRIVATE" not in str(message)
    assert message["tool_calls"][0]["function"]["name"] == "submit_schedule"
    with pytest.raises(ValueError):
        await providers.complete("local_qwen", plan(), [], config={"key": "PRIVATE"})
    bad = plan()
    bad[1]["content"] = bad[1]["content"].replace("parallel_then_dependent", "PRIVATE")
    with pytest.raises(ValueError):
        await providers.complete(
            "local_qwen", bad, [_definition(["order", "policy", "product"])]
        )


def test_idempotent_replay_preserves_provider(tmp_path):
    store = Store(str(tmp_path / "runs.sqlite"))
    sid = store.new_session(1)["id"]
    store.create_run(sid, 1, "same", "q", "fixture", supervisor=True, strategy="react")
    with pytest.raises(StoreError):
        store.create_run(
            sid, 1, "same", "q", "local_qwen", supervisor=True, strategy="react"
        )


def test_prompt_is_specific_to_one_planning_mode():
    from shop_agent_stack.local_planner import instruction

    assert "plan_execute" not in instruction("react")
    assert '"order","policy"' not in instruction("react")
    assert "react" not in instruction("plan_execute")


def test_replan_does_not_repeat_an_initial_schedule_example():
    from shop_agent_stack.local_planner import instruction

    for arm in ("react", "plan_execute"):
        retry = instruction(arm, replan=True)
        assert "supplement" in retry and "abstain" in retry
        assert '"order"' not in retry


@pytest.mark.parametrize(
    "message,expected",
    [
        ("上次买的杯子适用什么退换规则？按原来实付的120%找容量更大的替代品", ()),
        ("售后政策怎么说，按实付金额的 110％ 再找一个更大的水杯", ()),
        ("退货按实付的120%退款吗？", ("refund_basis",)),
        ("退货按实付计算吗？按原实付的120%找容量更大的杯子", ("refund_basis",)),
        ("两笔订单能一起退吗？按实付的120%找替代品", ("cross_order",)),
        ("可以部分退吗？按实付的120%找替代品", ("partial_refund",)),
    ],
)
def test_separate_shopping_ratio_from_refund_basis(message, expected):
    from shop_agent_stack.skills import policy_topics

    assert policy_topics(message, shopping=True) == expected
    if not expected:
        assert policy_topics(message) == ("refund_basis",)
