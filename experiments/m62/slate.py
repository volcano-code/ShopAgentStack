"""Freeze the M6.1 catalogue decision once. No labels, model or business I/O."""

from copy import deepcopy
from dataclasses import asdict
import json
import os
import unicodedata

from shop_agent_stack import local_shop as shop
from shop_agent_stack import product_language as language
from shop_agent_stack import product_recall as pr
from shop_agent_stack.semantic_selection import decode

# As in experiments.m61.audit.catalog, IDs follow seed order, not index order.
SEED = {name: pid for pid, name in enumerate(pr.TITLES, 10001)}


def _seed_name(pid):
    if type(pid) is not int or not 10001 <= pid < 10001 + len(pr.TITLES):
        raise ValueError("invalid seed product")
    return pr.TITLES[pid - 10001]


def _ranking(row):
    try:
        pr.validate(row)
        joint = row.get("joint", [])
        if (
            not isinstance(joint, list)
            or len(set(joint)) != len(joint)
            or any(name not in row["ranked"] for name in joint)
        ):
            raise ValueError("invalid joint evidence")
    except (AttributeError, TypeError, KeyError, OverflowError) as error:
        raise ValueError("invalid ranking") from error
    return deepcopy(row)


def _group(slot, menu, allowed, reason):
    return dict(
        hints=list(pr.hints(slot)),
        menu=menu,
        allowed=allowed,
        reason=reason,
        ambiguous=reason == "ambiguous",
    )


def _retrieved(slot, known, excluded, row):
    """M6.1 adaptive cutoffs, independent of which arm will see this group."""
    ranked = [SEED[n] for n in row["ranked"]]
    top = ranked[0]
    dense = SEED[row["dense"][0]]
    strength = row["cosine"][0]
    first, second = row["scores"][:2]
    menu = [pid for pid in ranked if pid not in excluded]
    if top in excluded:
        return _group(slot, menu, [], "negative")
    if language.WEAK.search(slot):
        if (
            row.get("joint") != [row["ranked"][0]]
            or (known and top not in known)
            or top != dense
            or strength < 0.47
        ):
            return _group(slot, menu, [], "mismatch")
        return _group(slot, menu, [top], "joint")
    if strength < 0.47 or first < 0.18:
        return _group(slot, menu, [], "low_confidence")
    confident = (first >= 0.78 and first - second >= 0.18) or (
        top == dense and strength >= 0.56 and first >= 0.35 and first - second >= 0.12
    )
    allowed = [
        pid
        for pid, score in zip(ranked, row["scores"], strict=True)
        if pid not in excluded and score >= max(0.18, first - 0.13)
    ]
    return _group(slot, menu, allowed, "confident" if confident else "ambiguous")


async def freeze(question: str, previous: tuple[int, ...], lookup) -> dict:
    """Use the seed catalogue only. Store ranking rows in lookup order for replay."""
    if not pr.enabled():
        raise ValueError("M6.2 requires product recall")
    titles, version = pr.catalogue()
    if sorted(titles) != sorted(pr.TITLES):
        raise ValueError("M6.2 requires the seed catalogue")
    recent = [dict(name=_seed_name(i)) for i in previous]
    text = "".join(unicodedata.normalize("NFKC", question).split())
    frozen = dict(
        eligible=False,
        ambiguous=False,
        reason="scope",
        filters=[],
        locked=[],
        excluded=[],
        groups=[],
        rankings=[],
    )
    try:
        query, filters, locked = shop.prepare(text, dict(recent_products=recent))
    except shop.NeedClarification:
        return frozen
    frozen["filters"] = [asdict(c) for c in filters]
    frozen["locked"] = [SEED[n] for n in locked]
    slots, excluded = pr.split(query, recent, shop.CUES)
    frozen["excluded"] = sorted(i + 10001 for i in excluded)
    if not slots:
        return frozen
    if any(c.slot >= len(slots) for c in filters) or (
        filters
        and len(slots) > 1
        and os.getenv("SHOP_AGENT_STACK_PRODUCT_BASKET", "true") != "true"
    ):
        return dict(frozen, reason="pair")

    groups = frozen["groups"]
    rows = frozen["rankings"]
    for slot in slots:
        known = [k + 10001 for k in pr.direct(slot, shop.CUES)]
        if len(known) > 1 or set(known).intersection(frozen["excluded"]):
            return dict(frozen, reason="negative")
        if known and not language.WEAK.search(slot):
            group = _group(slot, known, known, "direct")
        else:
            row = _ranking(await lookup(slot))
            if (version != pr.VERSION and row["version"] != version) or (
                rows and row["version"] != rows[0]["version"]
            ):
                raise ValueError("product index changed")
            rows.append(row)
            group = _retrieved(slot, known, frozen["excluded"], row)
        groups.append(group)
        if not group["allowed"]:
            return dict(frozen, reason=group["reason"])

    if frozen["locked"] and [g["allowed"] for g in groups] != [
        [i] for i in frozen["locked"]
    ]:
        return dict(frozen, reason="pair")
    if len({i for g in groups for i in g["allowed"]}) < len(groups):
        return dict(frozen, reason="pair")
    pr.current_catalogue((titles, version))
    ambiguous = any(g["ambiguous"] for g in groups)
    return dict(
        frozen,
        eligible=True,
        ambiguous=ambiguous,
        reason="ambiguous" if ambiguous else "catalogue",
    )


async def replay(question: str, previous: tuple[int, ...], frozen: dict) -> dict:
    """Rebuild before using archived menus or authorizations. No live lookup."""
    rows = iter(frozen["rankings"])

    async def recorded(slot):
        row = next(rows, None)
        if row is None:
            raise ValueError("missing ranking")
        return row

    rebuilt = await freeze(question, previous, recorded)
    if json.dumps(rebuilt, sort_keys=True, allow_nan=False) != json.dumps(
        frozen, sort_keys=True, allow_nan=False
    ):
        raise ValueError("slate replay mismatch")
    return rebuilt


def prompt(frozen: dict) -> str:
    if not frozen["eligible"]:
        raise ValueError("no eligible slate")
    titles, _ = pr.catalogue()
    groups = tuple(
        (
            tuple(g["hints"]),
            tuple(titles.index(_seed_name(i)) for i in g["menu"]),
        )
        for g in frozen["groups"]
    )
    return pr.Slate(groups, titles).render()


def wants_model(frozen: dict, arm: str) -> bool:
    if arm not in ("A", "B", "C"):
        raise ValueError("unknown arm")
    return frozen["eligible"] and (arm == "C" or (arm == "B" and frozen["ambiguous"]))


def decide(frozen: dict, arm: str, reply: str | None = None) -> tuple[int, ...]:
    """A valid abstention is distinct from a missing or unauthorized model output."""
    groups = frozen["groups"]
    if not wants_model(frozen, arm):
        if reply is not None:
            raise ValueError("unexpected model output")
        if not frozen["eligible"]:
            return ()
        picks = tuple(g["allowed"][0] for g in groups)
        return picks if len(set(picks)) == len(picks) else ()

    if type(reply) is not str or reply != reply.upper() or len(reply) > 32:
        raise ValueError("invalid model output")
    offsets = decode(reply, sum(len(g["menu"]) for g in groups))
    if not offsets:
        return ()
    if len(offsets) != len(groups):
        raise ValueError("missing group")
    start = 0
    chosen = []
    for g, index in zip(groups, offsets, strict=True):
        if not start <= index < start + len(g["menu"]):
            raise ValueError("wrong group")
        pid = g["menu"][index - start]
        if pid not in g["allowed"] or pid in chosen:
            raise ValueError("unauthorized choice")
        chosen.append(pid)
        start += len(g["menu"])
    return tuple(chosen)
