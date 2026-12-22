import pytest
from . import protocol as p


def test_training_view_is_exactly_the_training_partition():
    rows = [
        dict(
            split="train",
            question="q",
            products=[10, 11],
            previous="",
            options=["a", "b", "c", "d"],
            expected="A",
            id="0",
        )
    ]
    assert list(p.public(rows[0])) == ["question", "products", "previous", "options"]
    for split in ("dev", "test", "other"):
        with pytest.raises(ValueError):
            p.train_only([dict(rows[0], split=split)], rows)
    with pytest.raises(ValueError):
        p.train_only([dict(rows[0], expected="D")], rows)
    assert p.train_only(rows, rows) == rows


def test_lora_and_prompt_use_the_same_text():
    assert p.ARMS == ("base", "prompt", *(f"lora-{s}" for s in p.SEEDS))
    assert len(set(p.SEEDS)) == 3
    assert p.prompt("base") != p.prompt("prompt")
    assert {p.prompt(a) for a in p.ARMS[1:]} == {p.prompt("prompt")}
    with pytest.raises(ValueError):
        p.prompt("other")


def test_multi_seed_comparison_balances_round_robin():
    for split in ("dev", "test"):
        plan = p.schedule(split, 24)
        assert len(plan) == 30
        for batch in range(6):
            assert {x["arm"] for x in plan[batch * 5 : batch * 5 + 5]} == set(p.ARMS)
        assert {plan[j]["arm"] for j in range(0, 25, 5)} == set(p.ARMS)
        assert plan == p.schedule(split, 24)
