import pytest
from experiments.m61.audit import catalog
from .cases import Case
from .snapshot import project
from .protocol import environment
from . import worker, slate, grade


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arm,reply,result",
    [
        ("A", None, "match"),
        ("B", None, "match"),
        ("C", "A", "match"),
        ("C", "?", "clarify"),
        ("C", "Z", "blocked"),
        ("C", "A, B", "blocked"),
        ("C", "A,\nB", "blocked"),
        ("C", None, "unavailable"),
    ],
)
async def test_host_verifies_choice(monkeypatch, arm, reply, result):
    async def complete(prompt, definitions, max_tokens):
        assert arm == "C" and not definitions and max_tokens == 16
        if reply is None:
            raise ValueError("offline")
        return dict(content=reply), dict(
            prompt_tokens=51, completion_tokens=2, total_tokens=53, finish_reason="stop"
        )

    monkeypatch.setattr(worker.shop, "complete", complete)
    case = Case("dev-x", "test", "奶油白的金属笔筒", targets=(10043,))
    with environment():
        f = await slate.freeze(case.question, (), None)
        products = project(list(catalog().values()))
        attempt = await worker.attempt(case.question, (), f, products, arm, 1)
        assert attempt["result"]["outcome"] == result
        metrics = grade.measure(case, arm, 0, f, attempt, 1)
        assert metrics["passed"] == (result == "match")
        assert metrics["model_calls"] == (arm == "C")
        assert metrics["tool_calls"] == (2 if result == "match" else 0)
        if result == "unavailable":
            assert metrics["tokens"] is None
        assert (
            await worker.recheck(case.question, (), f, products, arm, 1, attempt)
            == attempt
        )
