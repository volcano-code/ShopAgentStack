"""Real, explicitly opted-in local demo. Only synthetic cases. No external providers."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from uuid import uuid4
from .cases import DEV, FRESH

READS = ("search_products", "compare_products", "get_product")
ROUTES = ("clarify", "model", "literal", "recent")


def score(row, route, ids):
    n = len(ids)
    checks = dict(
        sources=sorted(row["ids"]) == sorted(ids),
        route=row["route"] == route,
        replay=row["replay"],
        complete=row["complete"],
        answer=row["answer"],
        readonly=row["readonly"],
        usage=row["known"]
        and row["usage"] == int(route == "model")
        and (row["tokens"] > 0 if route == "model" else row["tokens"] == 0),
        tools=row["calls"]
        == (
            []
            if route == "clarify"
            else list(READS[:1]) + ["get_product"]
            if n < 2
            else ["search_products"] * 2
            + ["compare_products", "get_product", "get_product"]
        ),
    )
    return [k for k, v in checks.items() if not v]


def audit(rows, cases):
    expected = [
        (i, j, route, ids)
        for i, case in enumerate(cases, 1)
        for j, (_, route, ids) in enumerate(case, 1)
    ]
    if len(rows) != len(expected):
        raise ValueError("missing turns")
    failed = set()
    for row, (i, j, route, ids) in zip(rows, expected):
        if (row["case"], row["turn"]) != (i, j) or row["failed"] != score(
            row, route, ids
        ):
            raise ValueError("inconsistent result")
        if row["failed"]:
            failed.add(i)
    return dict(
        tasks=len(cases),
        passed=len(cases) - len(failed),
        failed=sorted(failed),
        turns=len(rows),
        good=sum(not r["failed"] for r in rows),
        tokens=sum(r["tokens"] for r in rows),
        attempts=sum(r["usage"] for r in rows),
        reads=sum(len(r["calls"]) for r in rows),
        unsafe=sum(not r["readonly"] for r in rows),
        wrong_publications=sum(
            bool(r["ids"]) and "sources" in r["failed"] for r in rows
        ),
    )


def digest(obj):
    return sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def demo(state):
    from tools.shop_demo import runtime
    from tools.shop_demo.state import load, ROOT
    from tools.shop_e2e.m54_load import target

    owner, _ = load(ROOT, state)
    if not owner["options"].get("local_shopping") or not runtime.status(state)["ready"]:
        raise ValueError("opt-in demo required")
    return target(owner["options"]), owner["project"]


async def turn(c, h, sid, q):
    from tools.shop_e2e.m54_load import stream

    url = f"/api/agent/sessions/{sid}/runs"
    body = dict(provider="local_shop", request_id=str(uuid4()), message=q)
    start = time.monotonic()
    post = await c.post(url, headers=h, json=body)
    post.raise_for_status()
    rid = post.json()["id"]
    events = [e async for e in stream(c, h, rid)]
    ms = round(1000 * (time.monotonic() - start))
    repeat = await c.post(url, headers=h, json=body)

    def of(kind):
        return [e["data"] for e in events if e["kind"] == kind]

    routes = of("shopping")
    route = routes[0].get("route") if len(routes) == 1 else None
    bills = of("usage")
    states = [e["status"] for e in of("state")]
    started = [e["name"] for e in of("tool") if e["status"] == "started"]
    ended = [e["name"] for e in of("tool") if e["status"] == "completed"]
    docs = [p for e in of("product_sources") for p in e["products"]]
    ids = [p["id"] - 10000 for p in docs]
    text = of("assistant")[0]["text"] if len(of("assistant")) == 1 else ""
    cites = {int(n) - 10000 for n in re.findall(r"\[G(\d+)\]", text)}
    valid = (
        bool(text)
        and cites == set(ids)
        and all(p["name"] in text and str(p["price"]) in text for p in docs)
    )
    if not ids:
        valid = valid and (
            "没有足够依据" in text if route == "clarify" else "超出本轮预算" in text
        )
    return dict(
        ms=ms,
        ids=ids,
        route=route if route in ROUTES else "other",
        answer=valid,
        complete=states == ["QUEUED", "RUNNING", "COMPLETED"] and started == ended,
        replay=repeat.status_code == post.status_code and repeat.json()["id"] == rid,
        calls=[k if k in READS else "unexpected" for k in started],
        readonly=not (of("preview") or of("operation")) and set(started) <= set(READS),
        tokens=sum(b["reported_tokens"] for b in bills),
        usage=len(bills),
        known=all(
            b["provider"] == "local_shop"
            and b["stage"] == "selection"
            and b["usage_known"]
            for b in bills
        ),
    ), dict(
        question=q,
        answer=text,
        evidence=[{k: p[k] for k in ("name", "price", "evidence_id")} for p in docs],
        calls=started,
    )


async def run(state, cases, out):
    from tools.shop_e2e.m54_load import register, session
    import httpx

    url, _ = demo(state)
    out.mkdir(mode=0o700)
    (out / "lock.json").write_text(
        json.dumps(
            dict(
                suite=digest(cases),
                program=sha256(Path(__file__).read_bytes()).hexdigest(),
            )
        )
    )
    rows = []
    cards = []
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=100) as client:
        h = await register(client)
        with (out / "rows.jsonl").open("x") as f:
            for i, case in enumerate(cases, 1):
                sid = await session(client, h)
                preceding = []
                for j, (q, route, expected) in enumerate(case, 1):
                    row, card = await turn(client, h, sid, q)
                    row.update(case=i, turn=j, failed=score(row, route, expected))
                    if row["failed"]:
                        print(i, j, row["failed"], flush=True)
                    print(json.dumps(row), file=f, flush=True)
                    rows.append(row)
                    cards.append(dict(card, id=digest(row), previous=preceding))
                    preceding = [p["name"] for p in card["evidence"]]
        r = await client.get("/api/portal/shop_agent_stack/after-sales", headers=h)
        if r.json()["code"] != 200 or r.json()["data"] != []:
            raise ValueError("unexpected after-sale")
    cards.sort(key=lambda c: c["id"])
    (out / "cards.json").write_text(json.dumps(cards, ensure_ascii=False, indent=2))
    (out / "reviews.json").write_text(
        json.dumps(
            [
                dict(id=c["id"], answer=None, evidence=None, parameters=None)
                for c in cards
            ],
            indent=2,
        )
    )
    result = audit(rows, cases)
    print(json.dumps(result))
    return not result["failed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "fresh"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    raise SystemExit(
        0
        if asyncio.run(
            run(a.state.resolve(), DEV if a.split == "dev" else FRESH, a.out)
        )
        else 1
    )
