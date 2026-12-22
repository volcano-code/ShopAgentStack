from . import study
import pytest
from .protocol import environment
from .cases import cases


@pytest.mark.asyncio
async def test_changed_seed_rejected():
    from .test_slate import ranking

    async def lookup(_):
        return dict(ranking(), version="0" * 64)

    with environment(), pytest.raises(ValueError, match="version"):
        await study.prepare(cases("dev")[2], lookup)
