"""Only the approved wording and the authorized menu cross the model boundary."""

import asyncio
import re
import unicodedata
from time import monotonic_ns

from shop_agent_stack import local_shop as shop, product_recall as pr
from shop_agent_stack.product_choices import Basket, alternatives, signal
from experiments.m62.protocol import DECODE, require
from experiments.m62.worker import since


def public_hints(case):
    recent = [dict(name=pr.TITLES[i - 10001]) for i in case.previous]
    text = "".join(unicodedata.normalize("NFKC", case.question).split())
    try:
        query, _, _ = shop.prepare(text, dict(recent_products=recent))
    except shop.NeedClarification:
        return ()
    slots, _ = pr.split(query, recent, shop.CUES)
    return tuple(signal(q) for q in slots)


def menu(slate):
    return tuple((tuple(g["hints"]), tuple(g["allowed"])) for g in slate["groups"])


def basket(groups, labels="", ordered=False):
    return Basket(
        tuple((h, tuple(i - 10001 for i in ids)) for h, ids in groups), labels, ordered
    )


def requested(slate, arm):
    require(arm in ("A", "B", "C"), "arm")
    if not slate["eligible"] or arm == "A":
        return False
    groups = menu(slate)
    return arm == "C" or (
        slate["ambiguous"]
        and len(alternatives(tuple(ids for _, ids in groups))) > 1
        and all(h or len(ids) == 1 for h, ids in groups)
    )


def select(slate: dict, strategy: str, reply=None) -> tuple[int, ...]:
    if requested(slate, strategy):
        return tuple(i + 10001 for i in basket(menu(slate)).decode(reply))
    require(reply is None, "unsolicited answer")
    if not slate["eligible"]:
        return ()
    return next(iter(alternatives(tuple(ids for _, ids in menu(slate)))), ())


async def generate(groups, labels, ordered, remaining):
    prompt = basket(groups, labels, ordered)
    prompt.render()
    start = monotonic_ns()
    try:
        async with asyncio.timeout(remaining):
            msg, bill = await shop.complete(prompt, [], DECODE)
        text = msg["content"].strip()
        reply = text if re.fullmatch(r"[A-Z,?]{1,32}", text) else ""
        return dict(
            status="stop" if bill["finish_reason"] == "stop" else "length",
            reply=reply,
            prompt=bill["prompt_tokens"],
            completion=bill["completion_tokens"],
            ms=since(start),
        )
    except (TimeoutError, ValueError, OSError) as exc:
        return dict(
            status="timeout" if isinstance(exc, TimeoutError) else "unavailable",
            reply=None,
            prompt=None,
            completion=None,
            ms=since(start),
        )
