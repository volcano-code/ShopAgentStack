"""Loopback-free, opt-in Qwen scheduler. No dialogue, personal settings or business payloads."""

import json
import os

import httpx

from .harness import INSTRUCTIONS, STRATEGIES, _definition, _unique

PROVIDER = "local_qwen"
SOCKET = "/run/shop-local/vllm.sock"
INVALID = "本机规划不可用或计划格式错误，未切换至其他模型。"


def instruction(strategy, *, replan=False):
    if replan:
        if strategy == "react":
            return '政策检索缺少证据。只决定下一步。补查仅输出 {"batches":[["supplement"]]}，放弃仅输出 {"batches":[["abstain"]]}。'
        return '政策查询缺少依据。只输出 JSON 对象，唯一字段 batches 为二维数组。先选择 supplement 换关键词补查，或者 abstain 放弃。第一批只能有该选择。剩余 required 中每个技能按顺序各占后面单独一批。不要重复已完成的技能。如 required 只有 product，补查的输出为 {"batches":[["supplement"],["product"]]}，放弃为 {"batches":[["abstain"],["product"]]}。'
    common = """你是只读任务调度器。只输出 JSON 对象，唯一字段是 batches，值为二维字符串数组。
required 是剩余技能，只能使用其中的英文名称，不能添加工具参数。不要输出解释、注释和代码块。
"""
    if strategy == "react":
        return (
            common
            + """你只决定下一步。必须恰好输出一个技能，不能并行，不能给出后续步骤。
若 choose_one 非空，只从 supplement 或 abstain 中选一个。否则只从 required 中选一个。
若还有其他技能则不要选 product。例：剩余 order, policy, product 时只输出 {"batches":[["order"]]}。
剩余 policy, product 时只输出 {"batches":[["policy"]]}。剩余 product 时只输出 {"batches":[["product"]]}。"""
        )
    return (
        common
        + """一次安排全部 required，每个恰好一次，绝不增加额外技能。
order 与 policy 可以并行，product 必须最后单独执行。三项都在时示例 {"batches":[["order","policy"],["product"]]}。
只剩 order 和 product 时输出 {"batches":[["order"],["product"]]}。只剩 order 和 policy 时可以同批。
只剩 product 时输出 {"batches":[["product"]]}。如果 choose_one 非空，则先单独安排 supplement 补查或 abstain 放弃，
再安排 required。"""
    )


def enabled():
    return os.getenv("SHOP_AGENT_STACK_LOCAL_PLANNER") == "true"


def allowed(supervisor, strategy):
    return enabled() and supervisor is True and strategy in STRATEGIES


def project(messages, definitions):
    if (
        len(messages) != 2
        or messages[0] != {"role": "system", "content": INSTRUCTIONS}
        or messages[1]["role"] != "user"
    ):
        raise ValueError(INVALID)
    state = json.loads(messages[1]["content"], object_pairs_hook=_unique)
    pending, choices = state["required"], state["choose_one"]
    observed = state["observations"]
    if (
        state["strategy"] not in STRATEGIES
        or state["intent"]
        not in ("parallel_then_dependent", "parallel", "dependent", "direct")
        or type(pending) is not list
        or len(pending) > 3
        or any(s not in ("order", "policy", "product") for s in pending)
        or choices not in ([], ["supplement", "abstain"])
        or not (pending or choices)
        or definitions != [_definition(pending + choices)]
        or type(observed) is not dict
        or any(
            k not in ("order", "policy", "supplement", "abstain")
            or v not in ("gap", "ok", "skipped")
            for k, v in observed.items()
        )
    ):
        raise ValueError(INVALID)
    # Rebuild from finite enums. Never relay a message body, even from a trusted caller.
    return {
        k: state[k]
        for k in ("strategy", "intent", "observations", "required", "choose_one")
    }


async def request(body):
    async with httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=SOCKET),
        trust_env=False,
        follow_redirects=False,
        timeout=30,
    ) as client:
        async with client.stream(
            "POST", "http://localhost/v1/chat/completions", json=body
        ) as response:
            if response.status_code != 200:
                raise ValueError(INVALID)
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > 32768:
                    raise ValueError(INVALID)
                data.extend(chunk)
            return json.loads(data, object_pairs_hook=_unique)


async def complete(messages, definitions, limit):
    try:
        if not enabled() or type(limit) is not int or not 1 <= limit <= 4096:
            raise ValueError(INVALID)
        state = project(messages, definitions)
        body = dict(
            model="base",
            temperature=0,
            top_p=1,
            seed=5517,
            max_tokens=min(limit, 128),
            chat_template_kwargs={"enable_thinking": False},
            messages=[
                dict(
                    role="system",
                    content=instruction(
                        state["strategy"], replan=bool(state["choose_one"])
                    ),
                ),
                dict(role="user", content=json.dumps(state, ensure_ascii=False)),
            ],
        )
        data = await request(body)
        (choice,) = data["choices"]
        msg = choice["message"]
        usage = {
            k: data["usage"][k]
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        if (
            data["model"] != "base"
            or msg["role"] != "assistant"
            or msg.get("tool_calls")
            or not all(type(v) is int and v > 0 for v in usage.values())
            or usage["total_tokens"]
            != usage["prompt_tokens"] + usage["completion_tokens"]
            or usage["completion_tokens"] > body["max_tokens"]
            or usage["total_tokens"] > 1024
        ):
            raise ValueError(INVALID)
        # Preserve valid usage even if downstream schedule validation rejects the payload.
        content = msg.get("content")
        if (
            choice["finish_reason"] != "stop"
            or type(content) is not str
            or len(content) > 1024
        ):
            return {"role": "assistant", "content": None}, dict(
                usage, finish_reason="length"
            )
        call = dict(
            type="function", function=dict(name="submit_schedule", arguments=content)
        )
        return dict(role="assistant", tool_calls=[call]), dict(
            usage, finish_reason="tool_calls"
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        httpx.HTTPError,
        OSError,
    ):
        raise ValueError(INVALID) from None
