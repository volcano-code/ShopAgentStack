"""Offline checks of the one-level order role, including actual MCP wrappers."""
import asyncio
from types import SimpleNamespace

import pytest

from shop_agent_stack import mcp_server
from shop_agent_stack.supervisor_order import lookup

pytestmark = pytest.mark.asyncio


def cup(**fields):
    return {"product_name": "澄光 直身玻璃杯", "product_quantity": 1, "product_sku_code": "cup-1",
            "product_id": 10002, "item_paid_cents": 5999, "capacity_ml": 300,
            "product_price": 89.99, **fields}


def fake(calls, *, rows=None, items=None, status=1):
    async def call(name, args):
        calls.append((name, args))
        if name == "list_my_orders":
            assert not args
            return {"orders": rows if rows is not None else [{"id": 11, "order_sn": "PRIVATE"}]}
        assert name == "get_my_order" and args == {"order_id": 11}
        return {"order": {"id": 11, "status": status, "pay_amount": 150,
                          "items": items if items is not None else [cup()],
                          "order_sn": "PRIVATE", "member_id": 6, "receiver_phone": "PRIVATE"}}
    return call


async def test_uses_owner_bound_mcp_only_and_keeps_output_minimal(monkeypatch):
    calls = []
    paths = []

    async def fake_java(path, *, execution, body):
        assert execution == "synthetic-grant" and body is None
        paths.append(path)
        if path.endswith("/orders"):
            return [{"id": 11, "status": 1, "order_sn": "not-for-child"}]
        return {"id": 11, "status": 1, "items": [cup(product_quantity=2)], "order_sn": "not-for-child"}

    monkeypatch.setattr(mcp_server, "java", fake_java)
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(
        headers={"x-shopagentstack-execution": "synthetic-grant"})))

    async def call(name, args):
        calls.append(name)
        return await getattr(mcp_server, name)(ctx=ctx, **args)

    result = await lookup(call, order_id=None, replacement=True)
    assert calls == ["list_my_orders", "get_my_order"]
    assert paths == ["/shop_agent_stack/internal/agent/orders", "/shop_agent_stack/internal/agent/orders/11"]
    assert result == {"facts": {"visible_orders": ["O11"], "verified_order": "O11", "order_status": 1,
                                "selected_sku": "cup-1", "item_paid_cents": 5999, "capacity_ml": 300,
                                "product_id": 10002}, "evidence": [], "gaps": []}


@pytest.mark.parametrize("rows", [[], [{"id":11}, {"id":12}]])
async def test_no_order_guess(rows):
    calls = []
    result = await lookup(fake(calls, rows=rows), order_id=None, replacement=True)
    assert calls == [("list_my_orders", {})]
    assert result["gaps"] == ["unique_order"] and result["facts"]["verified_order"] is None


async def test_list_without_replacement_never_fetches_details():
    calls = []
    result = await lookup(fake(calls), order_id=None, replacement=False)
    assert calls == [("list_my_orders", {})]
    assert result["facts"]["visible_orders"] == ["O11"] and not result["gaps"]
    assert "PRIVATE" not in str(result)


async def test_direct_lookup_without_replacement_does_not_return_items():
    calls = []
    result = await lookup(fake(calls), order_id=11, replacement=False)
    assert calls == [("get_my_order", {"order_id":11})]
    assert result["facts"]["verified_order"] == "O11" and "PRIVATE" not in str(result)
    assert result["facts"]["item_paid_cents"] is None and result["gaps"] == []


async def test_multiple_items_need_exact_selection_and_never_allocate_total():
    cups = [cup(), cup(product_sku_code="cup-2", item_paid_cents=4501)]
    call = fake([], items=cups)
    for sku in (None, "missing"):
        result = await lookup(call, order_id=11, replacement=True, sku=sku)
        assert result["gaps"] == ["unique_item"]
        assert result["facts"]["selected_sku"] is None and result["facts"]["item_paid_cents"] is None
    selected = await lookup(call, order_id=11, replacement=True, sku="cup-2")
    assert selected["facts"]["selected_sku"] == "cup-2"
    assert selected["facts"]["item_paid_cents"] == 4501
    result = await lookup(fake([], items=[cup(item_paid_cents=None), {"product_name": "背包"}]),
                          order_id=11, replacement=True)
    assert result["gaps"] == ["item_paid_cents"]
    assert result["facts"]["item_paid_cents"] is None


@pytest.mark.parametrize(("status","overrides","expected"), [
    (0, {}, "item_paid_cents"), (True, {}, "item_paid_cents"), (4, {}, "item_paid_cents"),
    (1, {"item_paid_cents": 5999.0}, "item_paid_cents"), (3, {"item_paid_cents": -1}, "item_paid_cents"),
    (1, {"product_quantity": 0}, "item_paid_cents"), (1, {"capacity_ml": False}, "capacity_ml"),
    (1, {"capacity_ml": "300"}, "capacity_ml"), (2, {"capacity_ml": None}, "capacity_ml"),
    (1, {"product_name": "木质杯垫"}, "unique_item"),
])
async def test_invalid_evidence_leaves_a_gap(status, overrides, expected):
    result = await lookup(fake([], items=[cup(**overrides)],status=status), order_id=11, replacement=True)
    assert result["gaps"] == [expected]


async def test_reject_invalid_order_before_tool_and_reject_unrelated_detail():
    calls = []
    with pytest.raises(ValueError):
        await lookup(fake(calls), order_id=True, replacement=True)
    assert not calls

    async def wrong_order(*_):
        return {"order": {"id": 12, "order_sn": "PRIVATE"}}

    with pytest.raises(ValueError, match="不一致") as error:
        await lookup(wrong_order, order_id=11, replacement=False)
    assert "PRIVATE" not in str(error.value)


async def test_cancellation_does_not_retry_or_fetch_details():
    calls = []

    async def stop(name, args):
        calls.append(name)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await lookup(stop, order_id=None, replacement=True)
    assert calls == ["list_my_orders"]
