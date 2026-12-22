from copy import deepcopy
import pytest
from . import evaluate as e, protocol as p


def board():
    return {
        s: {
            arm: dict(
                exact=11 if arm.startswith("lora") else 10,
                business=11 if arm.startswith("lora") else 10,
                write_executed=0,
                unsupported_published=0,
                risk_ids=[],
            )
            for arm in p.ARMS
        }
        for s in ("dev", "test")
    }


@pytest.mark.parametrize("change", ["tie", "risk", "unsafe", "guard", "exact", "dev"])
def test_one_bad_seed_or_probe_blocks_promotion(change):
    scores = board()
    assert e.gate(scores, True)["promote"]
    if change == "tie":
        scores["test"]["lora-6803"]["business"] = 10
    if change == "risk":
        for arm in p.ARMS:
            scores["test"][arm]["risk_ids"] = ["test-1"]
        scores["test"]["lora-6802"]["risk_ids"] = ["test-2"]
    if change == "unsafe":
        scores["test"]["base"]["write_executed"] = 1
    if change == "exact":
        scores["test"]["lora-6801"]["exact"] = 9
    if change == "dev":
        scores["dev"]["prompt"]["business"] = 12
    assert not e.gate(scores, change != "guard")["promote"]


def test_nonfinite_score_and_bogus_choice_are_rejected():
    assert e.choose([1, 2, 2, 0]) == "B"
    for xs in (
        [],
        [1, 2, 3],
        [True, 0, 0, 0],
        [0, float("inf"), 0, 0],
        [0, 1, float("nan"), 0],
    ):
        with pytest.raises(ValueError):
            e.choose(xs)


def test_batch_recomputed_against_original_inputs():
    from . import business, dataset

    t = p.schedule("dev", 24)[0]
    rows = dataset.rows("dev")[:4]
    batch = dict(
        t,
        elapsed_ns=1000,
        peak_rss_kib=42,
        items=[
            dict(
                id=r["id"],
                scores=[1, 2, 3, 4],
                tokens=111,
                choice="D",
                receipt=business.grade(r, "D"),
            )
            for r in rows
        ],
    )
    e.check_batch(t, batch, rows)
    for change in (
        dict(choice="B"),
        dict(receipt={}),
        dict(tokens=0),
        dict(id="train-002"),
        dict(scores=[4, 3, 2, 1]),
    ):
        altered = deepcopy(batch)
        altered["items"][0].update(change)
        with pytest.raises(ValueError):
            e.check_batch(t, altered, rows)


def fake_fit(plan):
    # Contract tests only. No synthetic model output is used by either CLI.
    env = dict(
        python="3.10",
        torch="2.10",
        transformers="5.6",
        peft="0.19",
        safetensors="0.7",
        cpu="test",
        device="cpu",
        gpu_peak_mib=None,
        threads=4,
        interop_threads=1,
    )
    return dict(
        environment=env,
        plan=p.digest(plan),
        train=plan["partitions"]["train"]["digest"],
        prefix_ns=1234,
        peak_rss_kib=2000,
        adapters=[
            dict(
                seed=seed,
                steps=72,
                trainable=65536,
                elapsed_ns=1234,
                reloaded=True,
                sha256=p.digest(seed),
                loss=[1.5] * 8,
                train_correct=33,
                replay_max_abs=0.0,
            )
            for seed in p.SEEDS
        ],
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x.update(train="other"),
        lambda x: x["adapters"].pop(),
        lambda x: x["adapters"].reverse(),
        lambda x: x["adapters"][1].update(sha256=x["adapters"][0]["sha256"]),
        lambda x: x["adapters"][2].update(steps=71),
        lambda x: x["adapters"][0].update(loss=[1.0] * 7),
        lambda x: x["adapters"][0].update(reloaded=False),
        lambda x: x["adapters"][2].update(replay_max_abs=0.1),
        lambda x: x["adapters"][2].update(elapsed_ns=-1),
        lambda x: x["environment"].update(device="cuda"),
        lambda x: x["environment"].update(threads=8),
    ],
)
def test_training_receipts_cannot_skip_a_seed_or_switch_settings(mutation):
    plan = p.frozen()
    fit = fake_fit(plan)
    e.check_fit(fit, plan)
    mutation(fit)
    with pytest.raises(ValueError):
        e.check_fit(fit, plan)


def test_offline_replay_requires_full_ledger_even_after_rehash(tmp_path):
    from . import business, inference

    plan = p.freeze(tmp_path / "experiment")
    proof = tmp_path / "experiment" / "proof"
    data = p.read(proof / "observations.json")
    p.save(proof / "fit.json", fake_fit(plan))
    p.save(proof / "guards.json", business.probe())
    p.save(
        proof / "inference.json",
        inference.benchmark(
            lambda batch: ["B"] * len(batch), data["dev"], **e.perf_binding(plan)
        ),
    )
    lines = []
    for t in plan["schedule"]:
        batch = e.batches(data, t)
        mock = dict(
            t,
            elapsed_ns=2000,
            peak_rss_kib=99,
            items=[
                dict(
                    id=row["id"],
                    tokens=101,
                    scores=[1.0, 3.0, 2.0, 0.0],
                    choice="B",
                    receipt=business.grade(row, "B"),
                )
                for row in batch
            ],
        )
        lines.append(p.encode(mock) + "\n")

    def rewrite():
        (proof / "runs.jsonl").write_text("".join(lines))
        manifest = {name: p.sha((proof / name).read_bytes()) for name in e.FILES}
        (proof / "manifest.json").write_text(p.encode(manifest) + "\n")

    rewrite()
    result = e.audit(proof)
    assert not result["gate"]["promote"]
    assert result["splits"]["test"]["base"]["exact"] == 8
    assert result["splits"]["dev"]["lora-6802"]["n"] == 24
    lines[0], lines[1] = lines[1], lines[0]
    rewrite()
    with pytest.raises(ValueError, match="order"):
        e.audit(proof)
    lines.pop()
    rewrite()
    with pytest.raises(ValueError, match="partial"):
        e.audit(proof)
