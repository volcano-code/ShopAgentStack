"""Label-free, sequential runner. Only shop.complete may access the Qwen socket."""

import asyncio
from copy import deepcopy
import re
from time import monotonic_ns
from types import SimpleNamespace
from unittest.mock import patch

from shop_agent_stack import local_shop as shop, product_recall as pr, tools
from shop_agent_stack.shopping_decision import Decision
from . import slate
from .protocol import BUDGET, DECODE, encode, ms, require


def since(start):
    return (monotonic_ns() - start) / 1e6


def request(f):
    menu = pr.Slate(
        tuple(
            (tuple(g["hints"]), tuple(i - 10001 for i in g["menu"]))
            for g in f["groups"]
        ),
        pr.TITLES,
    )
    require(menu.render() == slate.prompt(f), "menu mismatch")
    return menu


async def generate(f, remaining):
    start = monotonic_ns()
    try:
        async with asyncio.timeout(remaining):
            msg, bill = await shop.complete(request(f), [], DECODE)
        # Keep only the public selection protocol, never arbitrary completions.
        text = msg["content"]
        reply = text.strip() if re.fullmatch(r"[A-Z,?]{1,32}", text.strip()) else ""
        status = "stop" if bill["finish_reason"] == "stop" else "length"
        return dict(
            status=status,
            reply=reply,
            prompt=bill["prompt_tokens"],
            completion=bill["completion_tokens"],
            ms=since(start),
        )
    except (TimeoutError, ValueError, OSError) as err:
        return dict(
            status="timeout" if isinstance(err, TimeoutError) else "unavailable",
            reply=None,
            prompt=None,
            completion=None,
            ms=since(start),
        )


def validate_model(f, arm, model):
    require((model is not None) == slate.wants_model(f, arm), "model routing")
    if model is None:
        return
    require(
        set(model) == {"status", "reply", "prompt", "completion", "ms"}, "model fields"
    )
    ms(model["ms"])
    p, c = model["prompt"], model["completion"]
    if model["status"] in ("timeout", "unavailable"):
        require(p is None and c is None and model["reply"] is None, "bad error")
    else:
        require(
            model["status"] in ("stop", "length")
            and type(p) is int
            and type(c) is int
            and p > 0
            and 1 <= c <= DECODE
            and p + c <= 1024,
            "bad usage",
        )
        require(
            isinstance(model["reply"], str)
            and re.fullmatch(r"[A-Z,?]{0,32}", model["reply"]),
            "bad reply",
        )


def empty(reason):
    return dict(
        outcome=reason,
        products=[],
        selection=[],
        references=[],
        calls=[],
        answer="",
        receipt=None,
    )


async def host(question, previous, products, picks):
    events = {}
    calls = []
    store = SimpleNamespace(
        run_status=lambda *_: "RUNNING", interrupted_shopping=lambda *_: None
    )
    store.emit = lambda *_: None

    def finish(_, member, task, status, message, *, publications):
        require(not events and status == "COMPLETED", "terminal state")
        events.update(publications)
        require(len(events) == len(publications), "duplicate event")
        store.task = task

    store.finish_task = finish

    async def selected(*args, **kwargs):
        return (
            Decision("constraints", tuple(i - 10001 for i in picks))
            if picks
            else Decision()
        )

    async def read(_, name, args):
        require(name in shop.READS and len(calls) < 5, "tool boundary")
        calls.append(dict(name=name, args=args))
        if name == "search_products":
            return dict(
                products=[
                    deepcopy(p) for p in products.values() if args["query"] in p["name"]
                ][:5]
            )
        if name == "compare_products":
            return dict(products=[deepcopy(products[i]) for i in args["product_ids"]])
        return dict(product=deepcopy(products[args["product_id"]]))

    # Only the selector and transport change. The original parser, five-read
    # guard, snapshot checks, SKU calculator and publication logic still run.
    task = dict(
        recent_products=[dict(id=i, name=products[i]["name"]) for i in previous]
    )
    with patch.object(pr, "select", selected), patch.object(tools, "call", read):
        await shop.execute(
            store, dict(id=1, input=question), 1, task, None, sorted(shop.READS), None
        )
    card = events.get("product_sources", {})
    shown = card.get("products", [])
    ids = [p["id"] for p in shown]
    require(
        shown == [products[i] for i in ids]
        and ids == [p["id"] for p in store.task["recent_products"]],
        "invalid card",
    )
    check = events.get("constraint_check", {})
    refs = check.get("references", [])
    outcome = check.get("outcome", "match" if ids else "clarify")
    if not picks and not refs:
        outcome = "clarify"
    return dict(
        outcome=outcome,
        products=ids,
        selection=card.get("selection", []),
        references=refs,
        calls=calls,
        answer=events["assistant"]["text"],
        receipt=events.get("budget_check"),
    )


async def resolve(question, previous, f, products, arm, model):
    validate_model(f, arm, model)
    if model and model["status"] != "stop":
        return empty(model["status"])
    try:
        picks = slate.decide(f, arm, model["reply"] if model else None)
    except ValueError:
        if not model:
            raise
        return empty("blocked")
    return await host(question, previous, products, picks)


async def attempt(question, previous, f, products, arm, common_ms):
    start = monotonic_ns()
    remaining = BUDGET - common_ms / 1000
    require(remaining > 0, "retrieval deadline")
    model = await generate(f, remaining) if slate.wants_model(f, arm) else None
    result = await resolve(question, previous, f, products, arm, model)
    elapsed = since(start)
    if elapsed > remaining * 1000:
        result = dict(empty("timeout"), calls=result["calls"])
    return dict(model=model, result=result, decision_ms=elapsed)


async def recheck(question, previous, f, products, arm, common_ms, attempt):
    model = attempt["model"]
    elapsed = ms(attempt["decision_ms"])
    require(elapsed >= (model["ms"] if model else 0), "timing")
    result = await resolve(question, previous, f, products, arm, model)
    if elapsed + common_ms > BUDGET * 1000:
        result = dict(empty("timeout"), calls=result["calls"])
    replay = dict(model=model, result=result, decision_ms=elapsed)
    require(encode(replay) == encode(attempt), "terminal replay differs")
    return replay
