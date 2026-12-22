from copy import deepcopy
import pytest
from experiments.m61.audit import catalog
from shop_agent_stack.catalog import with_snapshot
from .snapshot import project


def test_projection_only_seed():
    rows = list(catalog().values())
    safe = project(rows)
    assert len(safe) == 100 and safe[10001]["name"] == rows[0]["name"]
    assert "description" not in safe[10001]
    for changed in [rows[:-1], rows[::-1], [rows[0]] * 100]:
        with pytest.raises(ValueError):
            project(changed)
    for attr, value in [("price", 1), ("available_stock", -1), ("sp_data", "[]")]:
        changed = deepcopy(rows)
        changed[0]["skus"][0][attr] = value
        changed[0] = with_snapshot(changed[0])
        with pytest.raises(ValueError):
            project(changed)
