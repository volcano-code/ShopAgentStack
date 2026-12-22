"""Read two copies through the isolated MCP endpoint. Output products only."""

import asyncio
import json
import sys
from shop_agent_stack import tools, business


async def main():
    token = (await business.identity(sys.stdin.read()))["executionToken"]
    async with tools.connect(token) as session:
        rows = []
        for _ in range(20):
            result = await tools.call(
                session, "search_products", {"after": rows[-1]["id"] if rows else 10000}
            )
            rows.extend(result["products"])
            if not result["has_more"]:
                break
        if len(rows) != 100 or result["has_more"]:
            raise ValueError("seed only")
        for row in rows:
            if (await tools.call(session, "get_product", {"product_id": row["id"]}))[
                "product"
            ] != row:
                raise ValueError("candidate changed")
        print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    asyncio.run(main())
