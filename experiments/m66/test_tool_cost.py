"""Estimate only model-visible catalogue and comparison guidance, entirely offline."""
import pytest

from shop_agent_stack import product_comparison, tools
from .tool_cost import tool_prompt_costs


@pytest.mark.asyncio
async def test_local_tool_costs_count_only_model_tools_and_charge_for_guidance(monkeypatch):
    costs = await tool_prompt_costs()
    assert costs["full_tools"] == 9
    assert costs["guided_tools"] == 2
    assert costs["full_estimated_tokens"] > costs["guided_estimated_tokens"] > costs["guidance_estimated_tokens"] > 0
    monkeypatch.setattr(product_comparison, "INSTRUCTIONS", product_comparison.INSTRUCTIONS + "单价分")
    revised = await tool_prompt_costs()
    assert revised["full_estimated_tokens"] == costs["full_estimated_tokens"]
    assert revised["guided_estimated_tokens"] == costs["guided_estimated_tokens"] + 3
    assert revised["guidance_estimated_tokens"] == costs["guidance_estimated_tokens"] + 3


@pytest.mark.asyncio
async def test_incomplete_local_catalogue_cannot_be_reported_as_savings(monkeypatch):
    monkeypatch.setattr(tools, "MODEL_TOOLS", tools.MODEL_TOOLS | {"missing_tool"})
    with pytest.raises(ValueError):
        await tool_prompt_costs()
