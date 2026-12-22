"""Collect only the seeded demo catalogue, never customer state or access grants."""

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
from experiments.m61.audit import catalog
from shop_agent_stack.catalog import with_snapshot


def project(rows):
    """Only retain allowlisted, independently reconstructable public fields."""
    seed = catalog()
    if [p["id"] for p in rows] != list(seed):
        raise ValueError("expected complete ordered public seed")
    safe = {}
    for p in rows:
        i = p["id"]
        sample = seed[i]
        if with_snapshot(p) != p:
            raise ValueError("bad live snapshot")
        fields = {
            k: p[k]
            for k in (
                "id",
                "name",
                "sub_title",
                "price",
                "evidence_id",
                "currency",
                "price_kind",
            )
        }
        if fields != {k: sample[k] for k in fields}:
            raise ValueError("catalogue mismatch")
        (sku,) = p["skus"]
        expected = sample["skus"][0]
        if any(
            sku[k] != expected[k] for k in ("id", "available_stock", "price")
        ) or json.loads(sku["sp_data"]) != json.loads(expected["sp_data"]):
            raise ValueError("not the seeded SKU")
        # Structured material supersedes the product-level fallback. Avoid retaining prose.
        safe[i] = with_snapshot(dict(fields, skus=sample["skus"]))
    return safe


async def capture(state):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register
    from experiments.m58.evaluate import demo

    url, project_name = demo(state.resolve())
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        auth = await register(client)
    proc = subprocess.run(
        [
            *runtime.DOCKER,
            "exec",
            "-i",
            project_name + "-agent-1",
            "python",
            "-B",
            "-c",
            Path(__file__).with_name("export.py").read_text(),
        ],
        input=auth["Authorization"].encode(),
        capture_output=True,
        env=runtime.environment(),
        timeout=180,
    )
    if proc.returncode:
        raise RuntimeError("public seed read failed")
    rows = json.loads(proc.stdout)
    return list(project(rows).values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    products = asyncio.run(capture(args.state))
    with args.path.open("x") as f:
        json.dump(products, f, ensure_ascii=False, sort_keys=True)
