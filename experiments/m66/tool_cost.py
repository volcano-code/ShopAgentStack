"""Offline estimate of tool schema exposure on the existing comparison route."""
import json

from shop_agent_stack import context, mcp_server, product_comparison, skills, tools


def _cost(definitions):
    text = json.dumps(definitions, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return context.estimate_tokens(text)


async def tool_prompt_costs() -> dict[str, int]:
    """Count compact tool JSON and charge the narrow route for its extra guidance.

    Both omit common conversation context and provider framing. This measures
    neither usage reported by a model nor a change in its task performance.
    """
    # Read the in-process registry without opening a connection or invoking a tool.
    catalogue = await mcp_server.mcp.list_tools()
    full = [
        {"type": "function", "function": {
            "name": t.name, "description": t.description or "", "parameters": t.inputSchema,
        }}
        for t in catalogue if t.name in tools.MODEL_TOOLS
    ]
    # As in product_comparison.compare, the host alone makes the final readback.
    exposed = skills.PRODUCT_COMPARISON.allowed_tools - {"get_product"}
    if (len(full) != len(tools.MODEL_TOOLS)
            or {d["function"]["name"] for d in full} != tools.MODEL_TOOLS
            or not exposed <= tools.MODEL_TOOLS):
        raise ValueError("incomplete_tool_catalogue")
    guided = [d for d in full if d["function"]["name"] in exposed]
    guidance = context.estimate_tokens(product_comparison.INSTRUCTIONS)
    return {
        "full_tools": len(full),
        "full_estimated_tokens": _cost(full),
        "guided_tools": len(guided),
        "guided_estimated_tokens": _cost(guided) + guidance,
        "guidance_estimated_tokens": guidance,
    }
