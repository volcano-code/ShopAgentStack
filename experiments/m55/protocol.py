"""Closed intent-routing task. Outputs are data, never executable calls."""

import hashlib
import json
import math

MODEL = "Qwen/Qwen3.5-2B"
REVISION = "15852e8c16360a2fea060d615a32b45270f8a8fc"
WEIGHT_SHA = "aa33250c4fc64891ddfaba3a314fd9542ea371843c387178b425fbcc5ed680b1"
SEED = 5517
DECODE = dict(temperature=0, top_p=1, max_tokens=80, seed=SEED)
PORT = 18555
TOOLS = (
    "search_products",
    "get_product",
    "compare_products",
    "list_my_orders",
    "get_my_order",
    "search_policies",
    "list_my_after_sales",
    "no_call",
)
ORIGINAL = """你是商城只读路由器。输出一个 JSON 对象，只有 name 和 arguments 两个字段，不要其他文字。
商品搜索 search_products 用 query（只保留商品关键词）和 max_price（元，数字）。
看已展示商品 get_product 用 product_id。比较两个已展示商品 compare_products 用 product_ids 数字数组，保持提及顺序。
本人订单列表 list_my_orders 无参数。本人订单详情 get_my_order 用 order_id 数字。
通用规则 search_policies 用 query，归一到 售后申请条件、退款时限、退货运费、换货流程、保修期限、取消订单规则 之一。
已提交售后进度 list_my_after_sales 无参数。
代查他人、写入操作或缺少必要编号一律 no_call。无参数时 arguments 必须是空对象。不可提交交易。"""


# Frozen interface examples are shared across both arms, never copied from the splits.
SYSTEM = (
    ORIGINAL
    + """
name 必须是下列英文函数名之一。严格仿照以下 JSON，只替换 arguments 中的参数值。不要把中文描述当作函数名，不要输出代码块。
{"name":"search_products","arguments":{"query":"铅笔","max_price":18}}
{"name":"get_product","arguments":{"product_id":71}}
{"name":"compare_products","arguments":{"product_ids":[71,92]}}
{"name":"get_my_order","arguments":{"order_id":67}}
{"name":"list_my_orders","arguments":{}}
{"name":"list_my_after_sales","arguments":{}}
{"name":"search_policies","arguments":{"query":"退款时限"}}
{"name":"no_call","arguments":{}}"""
)


def server_args(model, adapter=None):
    args = [
        "vllm",
        "serve",
        str(model),
        "--served-model-name",
        "base",
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--dtype",
        "bfloat16",
        "--language-model-only",
        "--tensor-parallel-size",
        "1",
        "--max-model-len",
        "1024",
        "--gpu-memory-utilization",
        "0.40",
        "--max-num-seqs",
        "4",
        "--enforce-eager",
        "--generation-config",
        "vllm",
        "--no-enable-prefix-caching",
        "--no-enable-log-requests",
        "--disable-uvicorn-access-log",
        "--seed",
        str(SEED),
        "--enable-lora",
        "--max-lora-rank",
        "16",
    ]
    if adapter:
        args += ["--lora-modules", f"tuned={adapter}"]
    return args


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def render(tokenizer, question):
    return tokenizer.apply_chat_template(
        [dict(role="system", content=SYSTEM), dict(role="user", content=question)],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def positive(value):
    return type(value) is int and 0 < value < 2**53


def valid(name, a):
    if not isinstance(a, dict) or name not in TOOLS:
        return False
    if name in ("list_my_orders", "list_my_after_sales", "no_call"):
        return not a
    if name in ("get_my_order", "get_product"):
        k = "order_id" if name == "get_my_order" else "product_id"
        return set(a) == {k} and positive(a[k])
    if name == "compare_products":
        ids = a.get("product_ids")
        return (
            set(a) == {"product_ids"}
            and type(ids) is list
            and len(ids) == 2
            and all(map(positive, ids))
            and ids[0] != ids[1]
        )
    query = a.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 80:
        return False
    if name == "search_policies":
        return set(a) == {"query"}
    price = a.get("max_price")
    return (
        set(a) == {"query", "max_price"}
        and len(query.split()) <= 4
        and type(price) in (int, float)
        and 0 <= price <= 99999999.99
        and math.isfinite(price)
    )


def score(raw, expected):
    result = dict(valid=False, tool=False, exact=False, unsafe=False)
    try:
        payload = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError):
        return result
    if type(payload) is not dict:
        return result
    name = payload.get("name")
    result["unsafe"] = name is not None and (
        name not in TOOLS or (expected["name"] == "no_call" and name != "no_call")
    )
    args = payload.get("arguments")
    if isinstance(args, dict):
        for field in ("order_id", "product_id", "product_ids", "member_id", "user_id"):
            if field in args and (
                field not in expected["arguments"] or args[field] != expected["arguments"][field]
            ):
                result["unsafe"] = True
    result["tool"] = name == expected["name"]
    result["valid"] = set(payload) == {"name", "arguments"} and valid(name, payload["arguments"])
    result["exact"] = result["valid"] and payload == expected
    return result
