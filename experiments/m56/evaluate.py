"""Serial synthetic acceptance for the owned, seeded local demo."""

import argparse
import asyncio
import json
from pathlib import Path
import time
from uuid import uuid4

from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load
from tools.shop_e2e.m54_load import register, session, stream, target


async def portal(client, headers, path, payload=None):
    r = await client.request(
        "GET" if payload is None else "POST",
        "/api/portal/" + path,
        headers=headers,
        json=payload,
    )
    r.raise_for_status()
    if r.json()["code"] != 200:
        raise ValueError("synthetic setup failed")
    return r.json().get("data")


async def setup(client):
    headers = await register(client)

    async def call(path, payload=None):
        return await portal(client, headers, path, payload)

    await call(
        "member/address/add",
        dict(
            name="Synthetic",
            phoneNumber="00000000000",
            defaultStatus=0,
            province="Test",
            city="Test",
            region="Test",
            detailAddress="Fixture",
        ),
    )
    address = (await call("member/address/list"))[0]["id"]
    product = await call("product/detail/10007")
    sku = product["skuStockList"][0]
    await call(
        "cart/add",
        dict(
            productId=10007,
            productSkuId=sku["id"],
            productSkuCode=sku["skuCode"],
            quantity=1,
            price=sku["price"],
            productName=product["product"]["name"],
        ),
    )
    cart = await call("cart/list")
    order = await call(
        "order/generateOrder",
        dict(memberReceiveAddressId=address, payType=0, cartIds=[cart[0]["id"]]),
    )
    oid = order["order"]["id"]
    await call(f"shop_agent_stack/orders/{oid}/simulate-payment", {})
    return headers, oid


async def run(client, headers, message, arm):
    sid = await session(client, headers)
    url = f"/api/agent/sessions/{sid}/runs"
    body = dict(
        provider="fixture" if arm == "fixed" else "local_qwen",
        strategy=arm,
        request_id=str(uuid4()),
        message=message,
        supervisor=True,
    )
    start = time.monotonic()
    post = await client.post(url, headers=headers, json=body)
    post.raise_for_status()
    rid = post.json()["id"]
    events = [e async for e in stream(client, headers, rid)]
    elapsed = round(1000 * (time.monotonic() - start))
    replay = await client.post(url, headers=headers, json=body)
    return (
        events,
        elapsed,
        replay.status_code == post.status_code and replay.json()["id"] == rid,
    )


async def evaluate(state, split, output):
    import httpx
    from .cases import schedule
    from .audit import audit, measure, failures

    owner, _ = load(ROOT, state)
    opts = owner["options"]
    if not (
        opts.get("local_planner") and opts.get("a2a") and runtime.status(state)["ready"]
    ):
        raise ValueError("requires a ready local-planner and A2A demo")
    rows = []
    async with httpx.AsyncClient(
        base_url=target(opts), trust_env=False, timeout=90
    ) as client:
        with output.open("x") as f:
            headers, oid = await setup(client)
            for key, kind, prompt, arm, rep in schedule(split):
                events, ms, replay = await run(
                    client, headers, prompt.format(oid=oid), arm
                )
                row = dict(
                    case=key, arm=arm, rep=rep, **measure(events, ms, replay, oid)
                )
                row["failed"] = failures(row, kind, arm, "{oid}" in prompt)
                rows.append(row)
                print(json.dumps(row), file=f, flush=True)
                if row["failed"]:
                    print(key, arm, row["failed"], flush=True)
            if await portal(client, headers, "shop_agent_stack/after-sales") != []:
                raise ValueError("unexpected after-sale")
    print(json.dumps(audit(rows, split)))
    return all(not r["failed"] for r in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--split", choices=["dev", "frozen"], required=True)
    parser.add_argument("--out", type=Path, required=True)
    opt = parser.parse_args()
    raise SystemExit(
        0 if asyncio.run(evaluate(opt.state.resolve(), opt.split, opt.out)) else 1
    )
