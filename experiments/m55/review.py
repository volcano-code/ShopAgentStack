"""Run in the Agent environment. Check the actual advertised schema, never invoke a tool."""

import asyncio
import json
from .dataset import checked, validate, training
from .protocol import TOOLS, digest


def review():
    from shop_agent_stack.mcp_server import mcp
    from jsonschema import Draft202012Validator

    rows = checked()
    schemas = {t.name: t.inputSchema for t in asyncio.run(mcp.list_tools()) if t.name in TOOLS}
    if set(schemas) != set(TOOLS) - {"no_call"}:
        raise ValueError("tool drift")
    validators = {name: Draft202012Validator(schema) for name, schema in schemas.items()}
    expanded = training("focused")
    for row in rows + expanded[240:]:
        expected = row["expected"]
        if expected["name"] != "no_call":
            validators[expected["name"]].validate(expected["arguments"])
    return dict(
        focused=digest(expanded),
        data=digest(rows),
        schemas=digest(schemas),
        tools=sorted(schemas),
        counts=validate(rows),
    )


if __name__ == "__main__":
    print(json.dumps(review(), indent=2))
