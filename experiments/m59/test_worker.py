import asyncio
import pytest
from . import worker


def test_rule_does_not_call_model_and_hybrid_rejects_wrong_kind(monkeypatch):
    calls = []

    async def proposal(text, previous, row):
        calls.append((text, previous))
        return [0]

    monkeypatch.setattr(worker, "infer", proposal)

    def choose(arm, text):
        return asyncio.run(worker.choose(arm, text, "", {}))

    assert choose("rule", "我在厨房称面粉") == [5]
    assert choose("hybrid", "查一下电子秤") == [5]
    assert choose("hybrid", "直接下单") == []
    assert not calls
    assert choose("hybrid", "我在厨房称面粉") == []
    assert choose("model", "我在厨房称面粉") == [0]
    assert len(calls) == 2


def test_unknown_model_usage_is_never_scored_as_free(monkeypatch):
    async def incomplete(request):
        return {
            "model": "base",
            "usage": {"prompt_tokens": 44, "completion_tokens": 2, "total_tokens": 45},
        }

    monkeypatch.setattr(worker.local_planner, "request", incomplete)
    row = {}
    with pytest.raises(ValueError):
        asyncio.run(worker.infer("想看看电子秤", "", row))
    assert row == dict(model=1, tokens=None)
